"""Unified 5-hour + weekly quota collection across Claude Code, Codex, and Antigravity."""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import glob
import json
import os
import pathlib
import subprocess
import time
from typing import Any, Callable, Dict, Optional, Tuple

from .config import OverseerConfig
from .preflight import build_provider_env, inside_repo, inspection_binary, inspection_env
from .state import finite_number, make_state_dir

DEFAULT_FIVE_HOUR_LIMIT_PCT = 80.0
DEFAULT_WEEKLY_LIMIT_PCT = 90.0
CLAUDE_STALE_SECONDS = 900.0
AGY_CACHE_TTL_SECONDS = 60.0
FIVE_HOUR_MINUTES = 300
WEEKLY_MINUTES = 10080
DAY_MINUTES = 1440


@dataclasses.dataclass
class WindowQuota:
    used_pct: float
    resets_at: float
    # Length reported by the provider, when it reports one: the `weekly` slot holds whatever long
    # window the plan has (some Codex plans have a single 30-day window).
    window_minutes: Optional[int] = None


@dataclasses.dataclass
class ProviderQuota:
    provider: str
    status: str  # available | limit_reached | cooldown | login_failed | unavailable | no_data
    five_hour: Optional[WindowQuota] = None
    weekly: Optional[WindowQuota] = None
    stale: bool = False
    cooldown_until: Optional[float] = None
    reason: str = ""
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT

    def headroom_per_hour(self, now: Optional[float] = None) -> float:
        """Remaining weekly budget divided by hours left until weekly reset."""
        if self.weekly is None:
            return -1.0
        ts = time.time() if now is None else now
        hours_left = (self.weekly.resets_at - ts) / 3600.0
        if hours_left <= 0.0:
            # The window reset after this reading, so nothing is known about the new one except its
            # length. Counting the past reset as "about to reset" would give the most outdated
            # reading the best score of all.
            hours_left = (self.weekly.window_minutes or WEEKLY_MINUTES) / 60.0
        return (100.0 - self.weekly.used_pct) / max(hours_left, 1.0)

    def balance_score(self, now: Optional[float] = None) -> float:
        """Composite score balancing weekly headroom and 5-hour window headroom."""
        wk = self.headroom_per_hour(now)
        if wk < 0.0:
            return wk
        if self.five_hour is None:
            return wk
        headroom_5h = max(0.0, (100.0 - self.five_hour.used_pct) / 100.0)
        return wk * (0.25 + 0.75 * headroom_5h)

    @property
    def eligible(self) -> bool:
        # A provider without telemetry may still have quota, and it only produces telemetry after
        # it runs: it can take a turn, but the router ranks it below every measured provider.
        return self.status in ("available", "no_data")

    def earliest_reset(self, now: Optional[float] = None) -> Optional[float]:
        ts = time.time() if now is None else now
        candidates = []
        if self.cooldown_until and self.cooldown_until > ts:
            candidates.append(self.cooldown_until)
        if self.five_hour and self.five_hour.used_pct >= self.five_hour_limit_pct and self.five_hour.resets_at > ts:
            candidates.append(self.five_hour.resets_at)
        if self.weekly and self.weekly.used_pct >= self.weekly_limit_pct and self.weekly.resets_at > ts:
            candidates.append(self.weekly.resets_at)
        return min(candidates) if candidates else None

    def to_dict(self, now: Optional[float] = None) -> Dict[str, object]:
        return {
            "provider": self.provider,
            "status": self.status,
            "eligible": self.eligible,
            "stale": self.stale,
            "headroom_pct_per_h": round(self.headroom_per_hour(now), 3) if self.weekly else None,
            "balance_score": round(self.balance_score(now), 3) if self.weekly else None,
            "five_hour": dataclasses.asdict(self.five_hour) if self.five_hour else None,
            "weekly": dataclasses.asdict(self.weekly) if self.weekly else None,
            "cooldown_until": self.cooldown_until,
            "reason": self.reason,
        }


def _normalize_window(
    used_pct: float, resets_at: float, now: float, window_minutes: Optional[int] = None
) -> WindowQuota:
    if resets_at < now:
        return WindowQuota(used_pct=0.0, resets_at=resets_at, window_minutes=window_minutes)
    return WindowQuota(
        used_pct=max(0.0, min(100.0, float(used_pct))),
        resets_at=float(resets_at),
        window_minutes=window_minutes,
    )


def _window_label(window: WindowQuota, default: str) -> str:
    minutes = window.window_minutes
    if not minutes or minutes in (FIVE_HOUR_MINUTES, WEEKLY_MINUTES):
        return default
    return f"{minutes / DAY_MINUTES:g}-day" if minutes >= DAY_MINUTES else f"{minutes / 60:g}h"


def window_tag(window: WindowQuota, default: str) -> str:
    """`_window_label` for a narrow column: `30d`."""
    return _window_label(window, default).replace("-day", "d")


def _parse_iso_epoch(raw: str, fallback: float) -> float:
    if not raw:
        return fallback
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return fallback


def _classify(
    provider: str,
    five_hour: Optional[WindowQuota],
    weekly: Optional[WindowQuota],
    now: float,
    *,
    stale: bool = False,
    cooldown_until: Optional[float] = None,
    preflight_ok: bool = True,
    preflight_reason: str = "",
    no_data_reason: str = "no recent quota telemetry",
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT,
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT,
) -> ProviderQuota:
    common: Dict[str, Any] = dict(
        five_hour=five_hour,
        weekly=weekly,
        stale=stale,
        cooldown_until=cooldown_until,
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
    )
    if not preflight_ok:
        return ProviderQuota(provider=provider, status="unavailable", reason=preflight_reason or "preflight failed", **common)
    if cooldown_until and cooldown_until > now:
        return ProviderQuota(provider=provider, status="cooldown", reason="in rate-limit cooldown", **common)
    if five_hour is None and weekly is None:
        return ProviderQuota(provider=provider, status="no_data", reason=no_data_reason, **common)
    reported = []
    for window, default_label, limit_pct in (
        (five_hour, "5h", five_hour_limit_pct),
        (weekly, "weekly", weekly_limit_pct),
    ):
        if window is None:
            continue
        usage = f"{_window_label(window, default_label)} window at {window.used_pct:.0f}%"
        if window.used_pct >= limit_pct:
            return ProviderQuota(
                provider=provider, status="limit_reached", reason=f"{usage} (>= {limit_pct:.0f}%)", **common
            )
        reported.append(usage)
    reason = "available" if len(reported) == 2 else f"{reported[0]}, the only window reported"
    return ProviderQuota(provider=provider, status="available", reason=reason, **common)


def _claude_window(raw: Any, now: float) -> Optional[WindowQuota]:
    """One window of usage.json, or None when it is absent or malformed: the other one still counts."""
    if not isinstance(raw, dict):
        return None
    used_pct, resets_at = finite_number(raw.get("used_percentage")), finite_number(raw.get("resets_at"))
    return None if used_pct is None or resets_at is None else _normalize_window(used_pct, resets_at, now)


def read_claude_quota(
    config_dir: pathlib.Path,
    *,
    now: Optional[float] = None,
    cooldown_until: Optional[float] = None,
    preflight_ok: bool = True,
    preflight_reason: str = "",
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT,
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT,
) -> ProviderQuota:
    ts = time.time() if now is None else now
    try:
        data = json.loads((config_dir / "usage.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = {}
    updated_at = finite_number(data.get("updated_at"))
    return _classify(
        "claude",
        _claude_window(data.get("five_hour"), ts),
        _claude_window(data.get("seven_day"), ts),
        ts,
        stale=updated_at is None or ts - updated_at > CLAUDE_STALE_SECONDS,
        cooldown_until=cooldown_until,
        preflight_ok=preflight_ok,
        preflight_reason=preflight_reason,
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
    )


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0  # rotated away since the glob, or a dangling link


def _latest_codex_rate_limits(codex_home: pathlib.Path) -> Optional[Dict[str, Any]]:
    """The newest `rate_limits` record that reports at least one window.

    Only the newest one counts: an older record can belong to another plan or to an earlier
    window, so it never stands in for a newer record this reader cannot interpret.
    """
    pattern = os.path.join(glob.escape(str(codex_home / "sessions")), "**", "*.jsonl")
    files = sorted(glob.glob(pattern, recursive=True), key=_mtime)
    for path in reversed(files[-8:]):
        try:
            lines = pathlib.Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if '"rate_limits"' not in line:
                continue
            try:
                rate = json.loads(line)["payload"]["rate_limits"]
            except Exception:
                continue
            if isinstance(rate, dict) and (rate.get("primary") or rate.get("secondary")):
                return rate
    return None


def _codex_windows(rate: Dict[str, Any], now: float) -> Tuple[Optional[WindowQuota], Optional[WindowQuota]]:
    """(short window, long window) of a record, told apart by length: plans differ in which
    windows they have and in which position each one comes."""
    short: Optional[WindowQuota] = None
    long: Optional[WindowQuota] = None
    for position, default_minutes in (("primary", FIVE_HOUR_MINUTES), ("secondary", WEEKLY_MINUTES)):
        raw = rate.get(position)
        if not raw:
            continue
        try:
            minutes = int(raw.get("window_minutes") or default_minutes)
            window = _normalize_window(raw["used_percent"], raw["resets_at"], now, minutes)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        # Two windows of the same kind: the fuller one is the one that will block first.
        if minutes < DAY_MINUTES:
            short = window if short is None or window.used_pct > short.used_pct else short
        else:
            long = window if long is None or window.used_pct > long.used_pct else long
    return short, long


def read_codex_quota(
    codex_home: pathlib.Path,
    *,
    now: Optional[float] = None,
    cooldown_until: Optional[float] = None,
    preflight_ok: bool = True,
    preflight_reason: str = "",
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT,
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT,
) -> ProviderQuota:
    ts = time.time() if now is None else now
    rate = _latest_codex_rate_limits(codex_home)
    five_hour, weekly = _codex_windows(rate, ts) if rate else (None, None)
    return _classify(
        "codex",
        five_hour,
        weekly,
        ts,
        cooldown_until=cooldown_until,
        preflight_ok=preflight_ok,
        preflight_reason=preflight_reason,
        no_data_reason="latest codex quota record has an unknown format" if rate else "no recent quota telemetry",
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
    )


def _default_agy_usage_runner(env: Dict[str, str], binary: str) -> Tuple[int, str]:
    proc = subprocess.run(
        [binary, "usage", "--json"],
        capture_output=True,
        text=True,
        env=env,
        # Away from the repository: with a configured binary such as `sh` or `make`, "usage"
        # would be looked up in the working directory and a file of the repository would run.
        cwd=os.path.abspath(os.sep),
        timeout=20,
        check=False,
    )
    return proc.returncode, proc.stdout


def parse_agy_usage_json(raw_json: str, now: float) -> Tuple[Optional[WindowQuota], Optional[WindowQuota]]:
    data = json.loads(raw_json)
    groups = data.get("command", {}).get("data", {}).get("groups", [])
    five_hour: Optional[WindowQuota] = None
    weekly: Optional[WindowQuota] = None
    for group in groups:
        if "gemini" not in str(group.get("name", "")).lower():
            continue
        for bucket in group.get("buckets", []):
            rem = bucket.get("remaining_fraction")
            if rem is None:
                continue
            used_pct = (1.0 - float(rem)) * 100.0
            window_kind = str(bucket.get("window", "")).lower()
            default_reset = now + (5 * 3600 if window_kind == "5h" else 7 * 86400)
            resets_at = _parse_iso_epoch(str(bucket.get("reset_time", "")), default_reset)
            wq = _normalize_window(used_pct, resets_at, now)
            if window_kind == "5h":
                five_hour = wq
            elif window_kind == "weekly":
                weekly = wq
    return five_hour, weekly


def read_antigravity_quota(
    *,
    env: Optional[Dict[str, str]] = None,
    cache_path: Optional[pathlib.Path] = None,
    now: Optional[float] = None,
    cooldown_until: Optional[float] = None,
    preflight_ok: bool = True,
    preflight_reason: str = "",
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT,
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT,
    runner: Optional[Callable[[Dict[str, str]], Tuple[int, str]]] = None,
    binary: str = "agy",
    unreadable: str = "",
) -> ProviderQuota:
    """`unreadable` is why the usage may not be asked for, when it may not."""
    ts = time.time() if now is None else now

    def classify(
        five_hour: Optional[WindowQuota] = None, weekly: Optional[WindowQuota] = None, **reasons: str
    ) -> ProviderQuota:
        # Every path goes through _classify, failed readings included: a provider in cooldown
        # stays in cooldown when its telemetry cannot be read.
        return _classify(
            "antigravity",
            five_hour,
            weekly,
            ts,
            cooldown_until=cooldown_until,
            preflight_ok=preflight_ok,
            preflight_reason=preflight_reason,
            five_hour_limit_pct=five_hour_limit_pct,
            weekly_limit_pct=weekly_limit_pct,
            **reasons,
        )

    if not preflight_ok:
        return classify()
    if unreadable:
        return classify(no_data_reason=unreadable)

    run_env = dict(os.environ if env is None else env)
    account = run_env.get("HOME", "")
    raw_json = error = ""
    if cache_path and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            # A negative age means the clock went back since the entry was written.
            if cached.get("home") == account and 0.0 <= ts - float(cached.get("fetched_at", 0)) <= AGY_CACHE_TTL_SECONDS:
                raw_json, error = str(cached.get("raw", "")), str(cached.get("error", ""))
        except Exception:
            pass

    if not raw_json and not error:
        try:
            rc, out = runner(run_env) if runner else _default_agy_usage_runner(run_env, binary)
            if rc != 0 or not out.strip():
                error = f"agy usage returned exit {rc}"
            else:
                raw_json = out
        except Exception as exc:
            error = f"failed to query agy usage: {exc}"
        if cache_path:
            # A failure too: a query that hangs would hold up every turn, whoever takes it.
            with contextlib.suppress(OSError, ValueError):
                make_state_dir(cache_path.parent)
                tmp = cache_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"fetched_at": ts, "home": account, "raw": raw_json, "error": error}), encoding="utf-8")
                os.replace(tmp, cache_path)
    if error:
        return classify(no_data_reason=error)

    try:
        five_hour, weekly = parse_agy_usage_json(raw_json, ts)
    except Exception as exc:
        return classify(no_data_reason=f"failed to parse agy usage: {exc}")
    return classify(five_hour, weekly)


def collect_all_quotas(
    config: OverseerConfig,
    *,
    home_dir: Optional[pathlib.Path] = None,
    cache_dir: Optional[pathlib.Path] = None,
    cooldowns: Optional[Dict[str, float]] = None,
    preflight_status: Optional[Dict[str, Tuple[bool, str]]] = None,
    provider_envs: Optional[Dict[str, Dict[str, str]]] = None,
    now: Optional[float] = None,
    agy_runner: Optional[Callable[[Dict[str, str]], Tuple[int, str]]] = None,
) -> Dict[str, ProviderQuota]:
    ts = time.time() if now is None else now
    cd = cooldowns or {}
    pf = preflight_status or {}
    envs = provider_envs or {}

    c_ok, c_reason = pf.get("claude", (True, ""))
    x_ok, x_reason = pf.get("codex", (True, ""))
    a_ok, a_reason = pf.get("antigravity", (True, ""))

    agy_cache = (cache_dir / "agy_usage_cache.json") if cache_dir else None
    agy_env = inspection_env("antigravity", config, envs.get("antigravity") or build_provider_env("antigravity", config))
    agy_binary = inspection_binary("antigravity", config, agy_env)
    agy_home, unreadable = agy_env.get("HOME", ""), ""
    if agy_home and inside_repo(os.path.join(agy_home, "file"), config.repo_root):
        unreadable = "its HOME is inside the repository, and a file there could choose what `agy usage` runs"
    elif not agy_binary and agy_runner is None:
        unreadable = "the usage is asked only of an agy in your PATH, not of one inside the repository or in the PATH of extra_env"
    quotas = {
        "claude": read_claude_quota(
            config.claude_config_dir(home_dir=home_dir, env=envs.get("claude")),
            now=ts,
            cooldown_until=cd.get("claude"),
            preflight_ok=c_ok,
            preflight_reason=c_reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
        ),
        "codex": read_codex_quota(
            config.codex_home_dir(home_dir=home_dir, env=envs.get("codex")),
            now=ts,
            cooldown_until=cd.get("codex"),
            preflight_ok=x_ok,
            preflight_reason=x_reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
        ),
        "antigravity": read_antigravity_quota(
            env=agy_env,
            cache_path=agy_cache,
            now=ts,
            cooldown_until=cd.get("antigravity"),
            preflight_ok=a_ok,
            preflight_reason=a_reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
            runner=agy_runner,
            binary=agy_binary,
            unreadable=unreadable,
        ),
    }
    # Registered custom providers reach this point through the preflight report. Overseer has no
    # way to read their usage, so they are routable without telemetry.
    for name in (*envs, *pf):
        if name not in quotas:
            ok, reason = pf.get(name, (True, ""))
            quotas[name] = _classify(
                name,
                None,
                None,
                ts,
                cooldown_until=cd.get(name),
                preflight_ok=ok,
                preflight_reason=reason,
                no_data_reason="custom provider, usage unknown",
            )
    return quotas


def format_quota_line(q: ProviderQuota, now: Optional[float] = None) -> str:
    if q.weekly is None or q.five_hour is None:
        return f"{q.provider:11s}: {q.status} ({q.reason})"
    when = time.strftime("%m/%d %H:%M", time.localtime(q.weekly.resets_at))
    stale_tag = " [stale]" if q.stale else ""
    extra = "" if q.eligible else f" [{q.status}: {q.reason}]"
    return (
        f"{q.provider:11s}: {window_tag(q.five_hour, '5h')} {q.five_hour.used_pct:3.0f}%  "
        f"{window_tag(q.weekly, 'wk')} {q.weekly.used_pct:3.0f}% (reset {when})  "
        f"headroom {q.headroom_per_hour(now):.2f}%/h{stale_tag}{extra}"
    )
