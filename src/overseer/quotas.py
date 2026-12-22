"""Unified 5-hour + weekly quota collection across Claude Code, Codex, and Antigravity."""

from __future__ import annotations

import dataclasses
import datetime
import glob
import json
import os
import pathlib
import subprocess
import time
from typing import Callable, Dict, Optional, Tuple

from .config import OverseerConfig

DEFAULT_FIVE_HOUR_LIMIT_PCT = 80.0
DEFAULT_WEEKLY_LIMIT_PCT = 90.0
CLAUDE_STALE_SECONDS = 900.0
AGY_CACHE_TTL_SECONDS = 60.0


@dataclasses.dataclass
class WindowQuota:
    used_pct: float
    resets_at: float


@dataclasses.dataclass
class ProviderQuota:
    provider: str
    status: str  # available | limit_reached | cooldown | unavailable | no_data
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
        hours_left = max((self.weekly.resets_at - ts) / 3600.0, 1.0)
        return (100.0 - self.weekly.used_pct) / hours_left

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
        return self.status == "available"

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


def _normalize_window(used_pct: float, resets_at: float, now: float) -> WindowQuota:
    if resets_at < now:
        return WindowQuota(used_pct=0.0, resets_at=resets_at)
    return WindowQuota(used_pct=max(0.0, min(100.0, float(used_pct))), resets_at=float(resets_at))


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
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT,
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT,
) -> ProviderQuota:
    common = dict(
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
    if five_hour is None or weekly is None:
        return ProviderQuota(provider=provider, status="no_data", reason="no recent quota telemetry", **common)
    if five_hour.used_pct >= five_hour_limit_pct:
        return ProviderQuota(
            provider=provider,
            status="limit_reached",
            reason=f"5h window at {five_hour.used_pct:.0f}% (>= {five_hour_limit_pct:.0f}%)",
            **common,
        )
    if weekly.used_pct >= weekly_limit_pct:
        return ProviderQuota(
            provider=provider,
            status="limit_reached",
            reason=f"weekly window at {weekly.used_pct:.0f}% (>= {weekly_limit_pct:.0f}%)",
            **common,
        )
    return ProviderQuota(provider=provider, status="available", reason="available", **common)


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
    usage_path = config_dir / "usage.json"
    try:
        data = json.loads(usage_path.read_text(encoding="utf-8"))
        f = data["five_hour"]
        s = data["seven_day"]
        stale = (ts - float(data.get("updated_at", 0))) > CLAUDE_STALE_SECONDS
        five_hour = _normalize_window(f["used_percentage"], f["resets_at"], ts)
        weekly = _normalize_window(s["used_percentage"], s["resets_at"], ts)
    except Exception:
        return _classify(
            "claude",
            None,
            None,
            ts,
            cooldown_until=cooldown_until,
            preflight_ok=preflight_ok,
            preflight_reason=preflight_reason,
            five_hour_limit_pct=five_hour_limit_pct,
            weekly_limit_pct=weekly_limit_pct,
        )
    return _classify(
        "claude",
        five_hour,
        weekly,
        ts,
        stale=stale,
        cooldown_until=cooldown_until,
        preflight_ok=preflight_ok,
        preflight_reason=preflight_reason,
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
    )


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
    pattern = str(codex_home / "sessions" / "**" / "*.jsonl")
    files = sorted(glob.glob(pattern, recursive=True), key=os.path.getmtime)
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
            if rate and rate.get("primary") and rate.get("secondary"):
                p, s = rate["primary"], rate["secondary"]
                five_hour = _normalize_window(p["used_percent"], p["resets_at"], ts)
                weekly = _normalize_window(s["used_percent"], s["resets_at"], ts)
                return _classify(
                    "codex",
                    five_hour,
                    weekly,
                    ts,
                    cooldown_until=cooldown_until,
                    preflight_ok=preflight_ok,
                    preflight_reason=preflight_reason,
                    five_hour_limit_pct=five_hour_limit_pct,
                    weekly_limit_pct=weekly_limit_pct,
                )
    return _classify(
        "codex",
        None,
        None,
        ts,
        cooldown_until=cooldown_until,
        preflight_ok=preflight_ok,
        preflight_reason=preflight_reason,
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
    )


def _default_agy_usage_runner(env: Dict[str, str]) -> Tuple[int, str]:
    proc = subprocess.run(
        ["agy", "usage", "--json"],
        capture_output=True,
        text=True,
        env=env,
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
) -> ProviderQuota:
    ts = time.time() if now is None else now
    if not preflight_ok:
        return _classify(
            "antigravity",
            None,
            None,
            ts,
            cooldown_until=cooldown_until,
            preflight_ok=False,
            preflight_reason=preflight_reason,
            five_hour_limit_pct=five_hour_limit_pct,
            weekly_limit_pct=weekly_limit_pct,
        )

    raw_json: Optional[str] = None
    if cache_path and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if ts - float(cached.get("fetched_at", 0)) <= AGY_CACHE_TTL_SECONDS:
                raw_json = str(cached.get("raw", ""))
        except Exception:
            raw_json = None

    if not raw_json:
        exec_runner = runner or _default_agy_usage_runner
        try:
            rc, out = exec_runner(dict(os.environ if env is None else env))
        except Exception as exc:
            return ProviderQuota(
                provider="antigravity",
                status="no_data",
                cooldown_until=cooldown_until,
                reason=f"failed to query agy usage: {exc}",
            )
        if rc != 0 or not out.strip():
            return ProviderQuota(
                provider="antigravity",
                status="no_data",
                cooldown_until=cooldown_until,
                reason=f"agy usage returned exit {rc}",
            )
        raw_json = out
        if cache_path:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"fetched_at": ts, "raw": raw_json}), encoding="utf-8")
                os.replace(tmp, cache_path)
            except OSError:
                pass

    try:
        five_hour, weekly = parse_agy_usage_json(raw_json, ts)
    except Exception as exc:
        return ProviderQuota(
            provider="antigravity",
            status="no_data",
            cooldown_until=cooldown_until,
            reason=f"failed to parse agy usage: {exc}",
        )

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
    )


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
    return {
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
            env=envs.get("antigravity"),
            cache_path=agy_cache,
            now=ts,
            cooldown_until=cd.get("antigravity"),
            preflight_ok=a_ok,
            preflight_reason=a_reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
            runner=agy_runner,
        ),
    }


def format_quota_line(q: ProviderQuota, now: Optional[float] = None) -> str:
    if q.weekly is None or q.five_hour is None:
        return f"{q.provider:11s}: {q.status} ({q.reason})"
    when = time.strftime("%m/%d %H:%M", time.localtime(q.weekly.resets_at))
    stale_tag = " [stale]" if q.stale else ""
    extra = "" if q.eligible else f" [{q.status}: {q.reason}]"
    return (
        f"{q.provider:11s}: 5h {q.five_hour.used_pct:3.0f}%  "
        f"wk {q.weekly.used_pct:3.0f}% (reset {when})  "
        f"headroom {q.headroom_per_hour(now):.2f}%/h{stale_tag}{extra}"
    )
