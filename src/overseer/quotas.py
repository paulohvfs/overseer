"""Unified 5-hour + weekly quota collection across Claude Code, Codex, Antigravity, OpenCode, which has a month too, and Devin, which has a day and tells it only on its own screen."""

from __future__ import annotations

import atexit
import calendar
import contextlib
import dataclasses
import datetime
import functools
import glob
import json
import math
import os
import pathlib
import queue
import re
import select
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Collection, Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from .accounts import keep_told, keep_usage, measured_as, told_usage
from .config import OverseerConfig
from .costs import Cost
from .live import load_tuning, read_json, user_state_dir
from .preflight import build_provider_env, inside_repo, inspection_binary, inspection_env
from .providers import signals_held, start_process, stop_process_tree
from .specialists import SPECIALISTS
from .state import finite_number, make_state_dir
from .words import name_of, runs_on

DEFAULT_FIVE_HOUR_LIMIT_PCT = 80.0
DEFAULT_WEEKLY_LIMIT_PCT = 90.0
CLAUDE_STALE_SECONDS = 900.0
AGY_CACHE_TTL_SECONDS = 60.0
AGY_LAST_READING_SECONDS = 600.0  # how long the last one serves while the next is on its way, or fails
ASK_TIMEOUT_SECONDS = 20
FRESH_WINDOW_PCT = 10.0  # up to here a build is started whatever it takes: one that takes a whole window has to run in some
ASK_AGAIN_SECONDS = 300.0  # between two questions to Claude or Codex about a quota that is out
MOST_RESETS = 20
OPENCODE_GO = "opencode-go/"  # how the models of its subscription begin
FIVE_HOUR_MINUTES = 300
WEEKLY_MINUTES = 10080
DAY_MINUTES = 1440
MONTHLY_MINUTES = 30 * DAY_MINUTES
SCREEN_AGAIN_SECONDS = 600.0  # until a screen that did not tell it is opened again: it may have taken all of ASK_TIMEOUT_SECONDS
UNTOLD_PAUSE_SECONDS = 7200.0  # until a plan that is used up is tried again, when nobody told when it begins again
WEEKS_OF_A_MONTH = 2.0  # OpenCode Go lets a week take half of what the month has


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
    status: str  # available | limit_reached | cooldown | login_failed | left_out | unpaid | unavailable | no_data
    five_hour: Optional[WindowQuota] = None
    weekly: Optional[WindowQuota] = None
    monthly: Optional[WindowQuota] = None  # up to the same limit as the week
    stale: bool = False
    cooldown_until: Optional[float] = None
    reason: str = ""
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT
    read_at: Optional[float] = None  # when the CLI told these numbers
    costs: Dict[str, Cost] = dataclasses.field(default_factory=dict)  # by job, once some turns were measured
    lately: Dict[str, List[float]] = dataclasses.field(default_factory=dict)  # by job, when its last turns ended
    seconds: Dict[str, float] = dataclasses.field(default_factory=dict)  # by job, how long a turn usually takes
    account: str = ""  # where its CLI keeps the login
    free: bool = False  # what it works with here takes nothing of a quota
    untold: bool = False  # it takes from a plan that does not tell what it has left

    @property
    def measured_as(self) -> str:
        return measured_as(self.provider, self.account)

    @property
    def unmeasured(self) -> bool:
        """It has room as long as it does not say otherwise."""
        return self.free or self.untold

    def windows(self) -> Dict[str, Tuple[float, float]]:
        """By name, those that are known: the percentage used, and when it begins again."""
        return {name: (w.used_pct, w.resets_at) for name, w in (("five_hour", self.five_hour), ("weekly", self.weekly), ("monthly", self.monthly)) if w is not None}

    def reviews_only_until(self) -> Optional[float]:
        """When a build fits again, if one usually takes more than what is left up to a limit. It would go past the limit, or
        be cut in the middle by the provider, and the same room is enough for reviews."""
        cost = self.costs.get("build")
        if cost is None or not self.eligible:
            return None
        ends = [
            window.resets_at
            for window, takes, limit in ((self.five_hour, cost.five_hour, self.five_hour_limit_pct), (self.weekly, cost.weekly, self.weekly_limit_pct))
            if window is not None and takes and window.used_pct > FRESH_WINDOW_PCT and window.used_pct + takes > limit
        ]
        return max(ends) if ends else None

    def headroom_per_hour(self, now: Optional[float] = None) -> float:
        """Remaining weekly budget divided by hours left until weekly reset. With a month that has less left than that, it
        is what the month has for each hour, in percent of a week."""
        if self.weekly is None:
            return -1.0
        ts = time.time() if now is None else now

        def left(window: WindowQuota) -> float:
            hours = (window.resets_at - ts) / 3600.0
            if hours <= 0.0:
                # The window reset after this reading, so nothing is known about the new one except its
                # length. Counting the past reset as "about to reset" would give the most outdated
                # reading the best score of all.
                hours = (window.window_minutes or WEEKLY_MINUTES) / 60.0
            return (100.0 - window.used_pct) / max(hours, 1.0)

        return min(left(self.weekly), WEEKS_OF_A_MONTH * left(self.monthly) if self.monthly else float("inf"))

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

    def back_at(self, now: Optional[float] = None) -> Optional[float]:
        """When nothing holds it back any more: a short cooldown does not end a 5h window that is full."""
        ts = time.time() if now is None else now
        candidates = []
        if self.cooldown_until and self.cooldown_until > ts:
            candidates.append(self.cooldown_until)
        if self.five_hour and self.five_hour.used_pct >= self.five_hour_limit_pct and self.five_hour.resets_at > ts:
            candidates.append(self.five_hour.resets_at)
        if self.weekly and self.weekly.used_pct >= self.weekly_limit_pct and self.weekly.resets_at > ts:
            candidates.append(self.weekly.resets_at)
        if self.monthly and self.monthly.used_pct >= self.weekly_limit_pct and self.monthly.resets_at > ts:
            candidates.append(self.monthly.resets_at)
        return max(candidates) if candidates else None

    def to_dict(self, now: Optional[float] = None) -> Dict[str, object]:
        return {
            "provider": self.provider,
            "status": self.status,
            "eligible": self.eligible,
            "stale": self.stale,
            "headroom_pct_per_h": round(self.headroom_per_hour(now), 3) if self.weekly else None,
            "balance_score": round(self.balance_score(now), 3) if self.weekly else None,
            "five_hour": dataclasses.asdict(self.five_hour) if self.five_hour else None,
            "free": self.free,
            "untold": self.untold,
            "weekly": dataclasses.asdict(self.weekly) if self.weekly else None,
            **({"monthly": dataclasses.asdict(self.monthly)} if self.monthly else {}),
            "cooldown_until": self.cooldown_until,
            "costs": {job: dataclasses.asdict(cost) for job, cost in sorted(self.costs.items())},
            "reviews_only_until": self.reviews_only_until(),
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
    if not minutes or minutes in (FIVE_HOUR_MINUTES, WEEKLY_MINUTES) or default in ("monthly", "mo"):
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
    read_at: Optional[float] = None,
    monthly: Optional[WindowQuota] = None,
    free: bool = False,
    untold: bool = False,
) -> ProviderQuota:
    common: Dict[str, Any] = dict(
        read_at=read_at,
        five_hour=five_hour,
        weekly=weekly,
        monthly=monthly,
        stale=stale,
        cooldown_until=cooldown_until,
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
        free=free,
        untold=untold,
    )
    if not preflight_ok:
        return ProviderQuota(provider=provider, status="unavailable", reason=preflight_reason or "preflight failed", **common)
    if cooldown_until and cooldown_until > now:
        return ProviderQuota(provider=provider, status="cooldown", reason="in rate-limit cooldown", **common)
    if free:
        return ProviderQuota(provider=provider, status="available", reason="its model is free", **common)
    if untold:
        return ProviderQuota(provider=provider, status="available", reason="it does not tell what its plan has left", **common)
    if five_hour is None and weekly is None:
        return ProviderQuota(provider=provider, status="no_data", reason=no_data_reason, **common)
    reported = []
    for window, default_label, limit_pct in (
        (five_hour, "5h", five_hour_limit_pct),
        (weekly, "weekly", weekly_limit_pct),
        (monthly, "monthly", weekly_limit_pct),
    ):
        if window is None:
            continue
        usage = f"{_window_label(window, default_label)} window at {window.used_pct:.0f}%"
        if window.used_pct >= limit_pct:
            return ProviderQuota(
                provider=provider, status="limit_reached", reason=f"{usage} (>= {limit_pct:.0f}%)", **common
            )
        reported.append(usage)
    reason = "available" if len(reported) >= 2 else f"{reported[0]}, the only window reported"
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
    """From usage.json, which a status line of the user may write, or from what the CLI said in its last turn here: the
    newer one counts, and the other fills in a window that it does not have. A status line that is drawn again may repeat
    what it was given long ago, so it does not lower what the CLI said of the same window."""
    ts = time.time() if now is None else now
    try:
        written = json.loads((config_dir / "usage.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        written = None
    told = told_usage(str(config_dir))
    readings = [written if isinstance(written, dict) else {}, told]
    readings.sort(key=lambda reading: finite_number(reading.get("updated_at")) or 0.0)
    data = {name: value for reading in readings for name, value in reading.items() if value is not None}
    for name in ("five_hour", "seven_day"):
        shown, said = _claude_window(data.get(name), ts), _claude_window(told.get(name), ts)
        if shown and said and abs(shown.resets_at - said.resets_at) < 60 and shown.used_pct < said.used_pct:
            data[name] = told[name]
    updated_at = finite_number(data.get("updated_at"))
    return _classify(
        "claude",
        _claude_window(data.get("five_hour"), ts),
        _claude_window(data.get("seven_day"), ts),
        ts,
        stale=updated_at is None or ts - updated_at > CLAUDE_STALE_SECONDS,
        read_at=updated_at,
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


def _latest_codex_rate_limits(codex_home: pathlib.Path) -> Tuple[Optional[Dict[str, Any]], float]:
    """The newest `rate_limits` record that reports at least one window, and when it was written.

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
                event = json.loads(line)
                rate = event["payload"]["rate_limits"]
            except Exception:
                continue
            if isinstance(rate, dict) and (rate.get("primary") or rate.get("secondary")):
                return rate, _parse_iso_epoch(str(event.get("timestamp") or ""), _mtime(path))
    return None, 0.0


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
    """From what Codex wrote in its last turn, in any repository, or from what it answered since: see `ask_limits`."""
    ts = time.time() if now is None else now
    rate, written_at = _latest_codex_rate_limits(codex_home)
    told = told_usage(str(codex_home))
    told_at = finite_number(told.get("updated_at")) or 0.0
    if isinstance(told.get("limits"), dict) and told_at > written_at:
        rate, written_at = told["limits"], told_at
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
        read_at=written_at if rate else None,
        five_hour_limit_pct=five_hour_limit_pct,
        weekly_limit_pct=weekly_limit_pct,
    )


UsageRunner = Callable[[Dict[str, str]], Tuple[int, str]]
Windows = Tuple[Optional[WindowQuota], Optional[WindowQuota], Optional[WindowQuota]]  # of 5 hours, of a week and of a month

_asking_lock = threading.Lock()  # for the three below, and for writing the cache
_asking: Set["subprocess.Popen[Any]"] = set()
_refreshes: Dict[pathlib.Path, threading.Thread] = {}
_leaving = False
LEAVE_SECONDS = 1.0


@atexit.register
def end_queries() -> None:
    """In sessions of their own, they would outlive Overseer. What a query that is cut short answers is no reading.
    Nothing of `atexit` runs when this process becomes another program, so whoever does that calls this first."""
    global _leaving
    # One more Ctrl+C has nothing left to end but this, and would leave them running.
    with contextlib.suppress(KeyboardInterrupt), signals_held():
        with _asking_lock:
            _leaving = True
            running, waiting = list(_asking), list(_refreshes.values())
        for proc in running:
            stop_process_tree(proc)
        for thread in waiting:  # each deletes the folder that it made
            if thread.is_alive():
                thread.join(LEAVE_SECONDS)


def ask_cli(env: Dict[str, str], binary: str, *words: str) -> Tuple[int, str]:
    """What agy or opencode answers to a command that only reads."""
    # A file, not a pipe: a process that it leaves in the background would keep a pipe open.
    with tempfile.TemporaryFile() as out:
        with _asking_lock:
            if _leaving:
                raise OSError("Overseer is closing")
            # In a session of its own: a Ctrl+C meant for the turn, or for the line being typed, does not end it.
            proc = start_process(
                [binary, *words],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.DEVNULL,
                env=env,
                # Away from the repository: with a configured binary such as `sh` or `make`, the first
                # word would be looked up in the working directory and a file of the repository would run.
                cwd=os.path.abspath(os.sep),
            )
            _asking.add(proc)
        try:
            proc.wait(ASK_TIMEOUT_SECONDS)
        except BaseException:
            stop_process_tree(proc)
            raise
        finally:
            _asking.discard(proc)
        out.seek(0)
        return proc.returncode, out.read().decode("utf-8", "replace")


_SIGNS_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<=>]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[78=>]")
_WHERE_IS_THE_CURSOR = b"\x1b[6n"
_DEVIN_READY_RE = re.compile("[\u276d\u276f]")  # where the user types
_DEVIN_MENU_RE = re.compile(r"/usage {2,}[A-Z]")  # the command and what it does. Without that, Enter would send the text to the model
_DEVIN_WINDOW_RE = re.compile(r"\b(Daily|Weekly)\b[^\w%]*(\d+)% used\W+resets in ((?:\d+[dhm]\s*)+)")


def ask_devin_usage(env: Dict[str, str], binary: str) -> Tuple[int, str]:
    """What the screen of Devin shows after `/usage`: none of its commands tells it. Nothing goes to a model, so it costs no quota.
    It opens in an empty folder with settings of its own: no hook or service of the user runs, and no session stays."""
    import fcntl  # not on Windows, where it stays unknown
    import struct
    import termios

    with tempfile.TemporaryDirectory(prefix="overseer-") as name:
        folder = pathlib.Path(name)
        settings, empty = folder / "config.json", folder / "empty"
        empty.mkdir()
        settings.write_text(json.dumps({**_devin_account(env), "version": 1, "shell": {"setup_complete": True}, "auto_update": False, "notify": "never", "show_hints": False, "theme_mode": "nocolor", "read_config_from": {"claude": False}}), encoding="utf-8")
        ours, theirs = os.openpty()
        try:
            try:
                fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 140, 0, 0))
                with _asking_lock:
                    if _leaving:
                        raise OSError("Overseer is closing")
                    proc = start_process(
                        [binary, "--process-model=in-process", "--respect-workspace-trust=false", "--config", str(settings)],
                        stdin=theirs, stdout=theirs, stderr=theirs, cwd=str(empty), env={**env, "TERM": "xterm-256color", "DEVIN_SESSIONS_DIR": str(folder / "sessions")},
                    )
                    _asking.add(proc)
            finally:
                os.close(theirs)
            try:
                return 0, _type_usage(ours)
            finally:
                stop_process_tree(proc)
                _asking.discard(proc)
        finally:
            os.close(ours)


def _devin_account(env: Dict[str, str]) -> Dict[str, Any]:
    """Which organization of the login the user works in."""
    home = env.get("HOME") or str(pathlib.Path.home())
    chosen = read_json(pathlib.Path(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")) / "devin" / "config.json")
    ours = _part(chosen, "devin").get("org_id")
    return {"devin": {"org_id": ours}} if isinstance(ours, str) else {}


def _type_usage(terminal: int) -> str:
    """Types the command once the screen is ready, and Enter once the menu has it. Returns what comes after that, or "" when it did not come."""
    said, at, places = b"", 0, 0
    to_type = [(_DEVIN_READY_RE, b"/usage"), (_DEVIN_MENU_RE, b"\r")]
    deadline = time.monotonic() + ASK_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        there = _SIGNS_RE.sub("", said[at:].decode("utf-8", "replace"))
        if to_type and to_type[0][0].search(there):
            os.write(terminal, to_type.pop(0)[1])
            at = len(said)
            continue
        told = not to_type and _DEVIN_WINDOW_RE.search(there)
        if not select.select([terminal], [], [], 0.5)[0]:
            if told:  # and nothing more comes
                return there
            continue
        try:
            more = os.read(terminal, 65536)
        except OSError:  # Linux says so when the other side is closed
            more = b""
        if not more:
            return there if told else ""
        said += more
        while said.count(_WHERE_IS_THE_CURSOR) > places:  # it waits for the answer
            places += 1
            os.write(terminal, b"\x1b[1;1R")
    return ""


class Question(NamedTuple):
    """What a CLI is asked about its account, in lines of JSON. It costs no quota."""

    words: Tuple[str, ...]
    lines: Tuple[Dict[str, Any], ...]
    answer: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]  # None for a line that is not the answer


def _part(data: Any, *names: str) -> Dict[str, Any]:
    for name in names:
        data = data.get(name) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def _keep_codex_limits(account: str, said: Dict[str, Any], now: float) -> None:
    """In the form of the records that `_latest_codex_rate_limits` reads, and the free resets that it has: see `resets`."""
    limits, free = _part(said, "rateLimits"), _part(said, "rateLimitResetCredits")
    listed = free.get("credits")
    if isinstance(listed, list):
        resets = [{"id": str(r.get("id") or ""), "until": finite_number(r.get("expiresAt"))} for r in listed if isinstance(r, dict) and r.get("status") == "available"]
    else:  # only how many there are
        resets = [{"id": "", "until": None}] * min(int(finite_number(free.get("availableCount")) or 0), MOST_RESETS)
    if limits:
        keep_told(account, resets=resets[:MOST_RESETS])
    names = {"used_percent": "usedPercent", "window_minutes": "windowDurationMins", "resets_at": "resetsAt"}
    windows = {position: {ours: _part(limits, position).get(theirs) for ours, theirs in names.items()} for position in ("primary", "secondary") if _part(limits, position)}
    if any(_codex_windows(windows, now)):
        keep_told(account, limits=windows, updated_at=now)


def _keep_claude_limits(account: str, limits: Dict[str, Any], now: float) -> None:
    """A window that nobody used yet has no end."""
    windows = {}
    for name, minutes in (("five_hour", FIVE_HOUR_MINUTES), ("seven_day", WEEKLY_MINUTES)):
        used = finite_number(_part(limits, name).get("utilization"))
        if used is not None:
            windows[name] = {"utilization": used / 100.0, "resetsAt": _parse_iso_epoch(str(_part(limits, name).get("resets_at") or ""), now + minutes * 60.0)}
    keep_usage(account, windows, now=now)


CODEX_HELLO: Tuple[Dict[str, Any], ...] = ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "overseer", "version": "1"}}}, {"method": "initialized"})
# What says which account it is, how it is asked for its limits, and how the answer is kept.
_LIMITS: Dict[str, Tuple[str, Question, Callable[[str, Dict[str, Any], float], None]]] = {
    "codex": ("CODEX_HOME", Question(("app-server",), (*CODEX_HELLO, {"id": 2, "method": "account/rateLimits/read"}), lambda said: _part(said, "result") if said.get("id") == 2 else None), _keep_codex_limits),
    "claude": ("CLAUDE_CONFIG_DIR", Question(
        # Nothing of the user's setup runs for this: no hook, no MCP server.
        ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--no-session-persistence", "--strict-mcp-config", "--settings", '{"disableAllHooks": true}'),
        tuple({"type": "control_request", "request_id": name, "request": {"subtype": name}} for name in ("initialize", "get_usage")),
        lambda said: _part(said, "response", "response", "rate_limits") if _part(said, "response").get("request_id") == "get_usage" else None,
    ), _keep_claude_limits),
}


def converse(env: Dict[str, str], binary: str, question: Question) -> Dict[str, Any]:
    """The answer, or {} when none came. The stdin stays open until then: these CLIs leave when it ends, with the
    answer still on its way."""
    with _asking_lock:
        if _leaving:
            return {}
        proc = start_process([binary, *question.words], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=os.path.abspath(os.sep))
        _asking.add(proc)
    lines: "queue.Queue[bytes]" = queue.Queue()

    def listen() -> None:
        with contextlib.suppress(OSError, ValueError), proc.stdout:
            for line in proc.stdout:
                lines.put(line)
        lines.put(b"")

    # In a thread, since a process that the CLI leaves behind could keep the pipe open without a word.
    listener = threading.Thread(target=listen, name="overseer-limits", daemon=True)
    try:
        listener.start()
        with contextlib.suppress(OSError):  # it ended already
            proc.stdin.write("".join(json.dumps(line) + "\n" for line in question.lines).encode("utf-8"))
            proc.stdin.flush()
        deadline = time.monotonic() + ASK_TIMEOUT_SECONDS
        while True:
            line = lines.get(timeout=max(0.0, deadline - time.monotonic()))
            if not line:
                return {}
            try:
                said = json.loads(line)
            except (ValueError, RecursionError):
                continue
            found = question.answer(said) if isinstance(said, dict) else None
            if found is not None:
                return found
    except queue.Empty:
        return {}
    finally:
        stop_process_tree(proc)
        _asking.discard(proc)
        with contextlib.suppress(OSError):
            proc.stdin.close()


def who_answers(provider: str, config: OverseerConfig, turn_env: Dict[str, str], account: str) -> Optional[Tuple[Dict[str, str], str]]:
    """The environment and the executable to ask about the account of the turns, or None when it may not be asked."""
    env, variable = inspection_env(provider, config, turn_env), _LIMITS[provider][0]
    if turn_env.get(variable):
        env[variable] = turn_env[variable]
    binary = inspection_binary(provider, config, env)
    return None if not binary or inside_repo(os.path.join(account, "file"), config.repo_root) else (env, binary)


def ask_limits(provider: str, config: OverseerConfig, turn_env: Dict[str, str], account: str, *, now: float, wait: bool, every: float = ASK_AGAIN_SECONDS) -> None:
    """Asks the CLI itself, as when the last reading says that the quota is out. Claude and Codex tell their limits in each
    turn, and an agent without quota gets none: when the provider gives the quota back before the time that it had told,
    nobody would hear of it. Without `wait`, the answer is there for a later look."""
    asked_at = finite_number(told_usage(account).get("asked_at"))
    if user_state_dir() is None or (asked_at is not None and 0.0 <= now - asked_at < every):
        return
    cli = who_answers(provider, config, turn_env, account)
    if cli is None:
        return
    _, question, keep = _LIMITS[provider]
    keep_told(account, asked_at=now)  # first, so that the loop and the panel do not both ask

    def ask() -> None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):  # then what was known stays
            keep(account, converse(*cli, question), now)

    if wait:
        ask()
    else:
        _in_background(pathlib.Path(account), ask)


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


class NoPlan(Exception):
    """The CLI answered, and its account has nothing to work with. The words are for the user."""


def _month_before(at: float) -> float:
    end = datetime.datetime.fromtimestamp(at, datetime.timezone.utc)
    year, month = (end.year, end.month - 1) if end.month > 1 else (end.year - 1, 12)
    return end.replace(year=year, month=month, day=min(end.day, calendar.monthrange(year, month)[1])).timestamp()


def parse_opencode_usage(raw_json: str, now: float) -> Windows:
    data = json.loads(raw_json)["data"]
    if data is None:
        raise NoPlan("it is not logged in: run `opencode auth login opencode`")
    if not data.get("go"):
        raise NoPlan("its account has no OpenCode Go plan, which is what it works with here")
    found: List[Optional[WindowQuota]] = []
    for name in ("rolling", "weekly", "monthly"):
        meter = data["go"].get(name) or {}
        used, ends = finite_number(meter.get("percent")), finite_number(meter.get("resetsAt"))
        if used is None or ends is None:
            found.append(None)
            continue
        ends /= 1000.0
        found.append(_normalize_window(100.0 if meter.get("limited") else used, ends, now, round((ends - _month_before(ends)) / 60.0) if name == "monthly" else None))
    return found[0], found[1], found[2]


def parse_devin_models(raw_json: str, now: float) -> Windows:
    """What it lists are its models, and which of them are free. What the others leave of the plan is another question."""
    free_models(raw_json)
    return None, None, None


def devin_windows(screen: str, now: float) -> str:
    """When the windows end, from how long they go on. It leaves out what is less than a minute, and with days what is less than an
    hour, so the end is the next whole one: otherwise it would be another one in each reading."""
    told = {}
    for name, used, goes_on in _DEVIN_WINDOW_RE.findall(screen):  # the last one counts, if it drew them twice
        parts = {unit: int(n) for n, unit in re.findall(r"(\d+)([dhm])", goes_on)}
        whole = 3600 if "d" in parts else 60
        told[name] = {"used": float(used), "ends": math.ceil((now + sum(n * {"d": 86400, "h": 3600, "m": 60}[unit] for unit, n in parts.items())) / whole) * whole}
    if not told:
        raise ValueError("its screen did not show it")
    return json.dumps(told)


def parse_devin_windows(raw_json: str, now: float) -> Windows:
    told = json.loads(raw_json)
    day, week = (_normalize_window(told[name]["used"], told[name]["ends"], now, minutes) if name in told else None for name, minutes in (("Daily", DAY_MINUTES), ("Weekly", WEEKLY_MINUTES)))
    return day, week, None


def free_models(raw_json: str) -> FrozenSet[str]:
    variants = [variant for family in json.loads(raw_json)["families"] for variant in family.get("variants") or ()]
    return frozenset(str(v.get("model_uid")) for v in variants if str(v.get("cost_tier")).lower() == "free")


def only_the_free_ones(raw_json: str, now: float) -> str:
    """The same list without the rest, which is a megabyte for each copy of a project."""
    return json.dumps({"families": [{"variants": [{"model_uid": name, "cost_tier": "free"} for name in sorted(free_models(raw_json))]}]})


class Asked(NamedTuple):
    """A CLI that tells its usage when it is asked, and not in its turns."""

    called: str
    words: Tuple[str, ...]
    parse: Callable[[str, float], Windows]
    keep: Callable[[str, float], str] = lambda raw, now: raw  # what of its answer is written down, for `parse`
    ask: Optional[Callable[[Dict[str, str], str], Tuple[int, str]]] = None  # when no command tells it
    again: float = AGY_CACHE_TTL_SECONDS  # after a failure


_ASKED = {
    "antigravity": Asked("agy", ("usage", "--json"), lambda raw, now: (*parse_agy_usage_json(raw, now), None)),
    "opencode": Asked("opencode", ("api", "--standalone", "get", "/api/experimental/usage/limits"), parse_opencode_usage),
    "devin": Asked("devin", ("models", "list", "--format", "json"), parse_devin_models, only_the_free_ones),
    "devin_plan": Asked("devin", (), parse_devin_windows, devin_windows, ask_devin_usage, SCREEN_AGAIN_SECONDS),
}


def _cached_usage(path: pathlib.Path, account: str, now: float) -> Dict[str, Any]:
    """What the last query for this account left, or {}: `error` when it failed, and the last reading in `raw`,
    of `raw_at`. A negative age means that the clock went back since it was written."""
    try:
        if not path.is_file():  # a named pipe would never end
            return {}
        entry = json.loads(path.read_text(encoding="utf-8"))
        fetched_at = float(entry["fetched_at"])
        if entry["home"] != account or not fetched_at <= now:
            return {}
        return {**entry, "fetched_at": fetched_at, "raw_at": float(entry.get("raw_at", fetched_at))}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return {}


def _query_usage(
    asked: Asked, env: Dict[str, str], binary: str, runner: Optional[UsageRunner], cache_path: Optional[pathlib.Path], now: float, last: Dict[str, Any]
) -> Dict[str, Any]:
    """Asks the CLI for the usage and returns the new cache entry. A failure is one too: a query that hangs would
    hold up every turn, whoever takes it. It keeps the reading of the `last` entry."""
    entry = {"fetched_at": now, "home": env.get("HOME", ""), "raw": last.get("raw", ""), "raw_at": last.get("raw_at", now), "error": ""}
    try:
        rc, out = runner(env) if runner else asked.ask(env, binary) if asked.ask else ask_cli(env, binary, *asked.words)
        if rc != 0 or not out.strip():
            entry["error"] = f"{asked.called} usage returned exit {rc}"
    except Exception as exc:
        entry["error"] = f"failed to query {asked.called} usage: {exc}"
    if not entry["error"]:
        try:
            kept = asked.keep(out, now)
            with contextlib.suppress(NoPlan):
                asked.parse(kept, now)
            entry.update(raw=kept, raw_at=now)
        except Exception as exc:
            entry["error"] = f"failed to parse {asked.called} usage: {exc}"
    if cache_path:
        with _asking_lock, contextlib.suppress(OSError, ValueError):
            # One that began later may have been faster: this one says less of the usage of now.
            latest = _cached_usage(cache_path, entry["home"], max(time.time(), now + ASK_TIMEOUT_SECONDS))
            if not _leaving and latest.get("fetched_at", now) <= now:
                make_state_dir(cache_path.parent)
                tmp = cache_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(entry), encoding="utf-8")
                os.replace(tmp, cache_path)
    return entry


def _in_background(kept_in: pathlib.Path, query: Callable[[], object]) -> None:
    """Runs a query that writes down its answer. One at a time for each place where that is kept."""

    def run() -> None:
        with contextlib.suppress(Exception):  # nobody waits for it: who needs the state directory reports it
            query()

    with _asking_lock:
        running = _refreshes.get(kept_in)
        if running is None or not running.is_alive():
            _refreshes[kept_in] = threading.Thread(target=run, name="overseer-usage", daemon=True)
            with contextlib.suppress(RuntimeError):  # no more threads: the next turn tries again
                _refreshes[kept_in].start()


def read_asked_quota(
    provider: str,
    *,
    env: Optional[Dict[str, str]] = None,
    cache_path: Optional[pathlib.Path] = None,
    now: Optional[float] = None,
    cooldown_until: Optional[float] = None,
    preflight_ok: bool = True,
    preflight_reason: str = "",
    five_hour_limit_pct: float = DEFAULT_FIVE_HOUR_LIMIT_PCT,
    weekly_limit_pct: float = DEFAULT_WEEKLY_LIMIT_PCT,
    runner: Optional[UsageRunner] = None,
    binary: str = "",
    unreadable: str = "",
    models: Collection[str] = (),
    wait: bool = True,
    question: str = "",
) -> ProviderQuota:
    """Of a CLI that is in `_ASKED`, under its own name or under `question`. `unreadable` is why the usage may not be asked for, when it may not. `models` are those that it
    works with, for one that tells which are free. Without `wait`, a reading of up to
    AGY_LAST_READING_SECONDS serves, and one older than AGY_CACHE_TTL_SECONDS is renewed in the background."""
    ts = time.time() if now is None else now
    asked = _ASKED[question or runs_on(provider)]

    def classify(
        five_hour: Optional[WindowQuota] = None, weekly: Optional[WindowQuota] = None, monthly: Optional[WindowQuota] = None, **details: Any
    ) -> ProviderQuota:
        # Every path goes through _classify, failed readings included: a provider in cooldown
        # stays in cooldown when its telemetry cannot be read.
        return _classify(
            provider,
            five_hour,
            weekly,
            ts,
            monthly=monthly,
            cooldown_until=cooldown_until,
            five_hour_limit_pct=five_hour_limit_pct,
            weekly_limit_pct=weekly_limit_pct,
            **details,
        )

    if not preflight_ok:
        return classify(preflight_ok=False, preflight_reason=preflight_reason)
    if unreadable:
        return classify(no_data_reason=unreadable)

    run_env = dict(os.environ if env is None else env)
    entry = _cached_usage(cache_path, run_env.get("HOME", ""), ts) if cache_path else {}
    age = ts - entry["fetched_at"] if entry else float("inf")
    if age > (asked.again if entry.get("error") else AGY_CACHE_TTL_SECONDS):
        query = functools.partial(_query_usage, asked, run_env, binary or asked.called, runner, cache_path, ts, entry)
        if cache_path and not wait and age <= AGY_LAST_READING_SECONDS:
            _in_background(cache_path, query)
        else:
            entry = query()
    failed = str(entry.get("error", ""))
    if failed and not (entry.get("raw") and 0.0 <= ts - entry["raw_at"] <= AGY_LAST_READING_SECONDS):
        return classify(no_data_reason=failed)
    try:
        windows = asked.parse(str(entry.get("raw", "")), ts)
        free = bool(models) and set(models) <= free_models(str(entry.get("raw", "")))
    except NoPlan as exc:
        return classify(preflight_ok=False, preflight_reason=str(exc))
    except Exception as exc:  # the cache is a file, which anything may have written
        return classify(no_data_reason=f"failed to parse {asked.called} usage: {exc}")
    return classify(*windows, stale=bool(failed), read_at=entry["raw_at"], free=free, untold=bool(models) and not free)


def _devin_models(name: str, config: OverseerConfig, env: Dict[str, str]) -> FrozenSet[str]:
    """All that it may work with here, whatever its next turn is."""
    if chosen := env.get(f"OVERSEER_{name.upper()}_MODEL"):
        return frozenset((chosen,))
    tuning = load_tuning(config.repo_root).get(name, {})
    return frozenset(getattr(profile.tuned_for(name, tuning.get(role, {})), f"{name}_model") for role, profile in SPECIALISTS.items())


def collect_all_quotas(
    config: OverseerConfig,
    *,
    home_dir: Optional[pathlib.Path] = None,
    cache_dir: Optional[pathlib.Path] = None,
    cooldowns: Optional[Dict[str, float]] = None,
    preflight_status: Optional[Dict[str, Tuple[bool, str]]] = None,
    provider_envs: Optional[Dict[str, Dict[str, str]]] = None,
    now: Optional[float] = None,
    agy_runner: Optional[UsageRunner] = None,
    opencode_runner: Optional[UsageRunner] = None,
    devin_runner: Optional[UsageRunner] = None,
    devin_usage_runner: Optional[UsageRunner] = None,
    wait: bool = True,
) -> Dict[str, ProviderQuota]:
    """`wait` is for the answers of the CLIs, which may take ASK_TIMEOUT_SECONDS: see `read_asked_quota` and
    `ask_limits`."""
    ts = time.time() if now is None else now
    cd = cooldowns or {}
    pf = preflight_status or {}
    envs = provider_envs or {}

    c_ok, c_reason = pf.get("claude", (True, ""))
    x_ok, x_reason = pf.get("codex", (True, ""))

    def asked(name: str, runner: Optional[UsageRunner], question: str = "") -> ProviderQuota:
        called, (ok, reason) = _ASKED[runs_on(name)].called, pf.get(name, (True, ""))
        env = inspection_env(name, config, envs.get(name) or build_provider_env(name, config))
        binary, home, unreadable = inspection_binary(name, config, env), env.get("HOME", ""), ""
        if home and inside_repo(os.path.join(home, "file"), config.repo_root):
            unreadable = f"its HOME is inside the repository, and a file there could choose what `{called} usage` runs"
        elif not binary and runner is None:
            unreadable = f"the usage is asked only of an {called} in your PATH, not of one inside the repository or in the PATH of extra_env"
        elif name == "opencode" and not env.get("OVERSEER_OPENCODE_MODEL", OPENCODE_GO).startswith(OPENCODE_GO):
            unreadable = "the model that you chose for it is not one of OpenCode Go"
        return read_asked_quota(
            name,
            env=env,
            cache_path=(cache_dir / f"{question or called}_usage_cache.json") if cache_dir else None,
            now=ts,
            cooldown_until=cd.get(name),
            preflight_ok=ok,
            preflight_reason=reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
            runner=runner,
            binary=binary,
            unreadable=unreadable,
            models=_devin_models(name, config, env) if called == "devin" and not question else (),
            wait=wait,
            question=question,
        )

    claude_dir, codex_home = config.claude_config_dir(home_dir=home_dir, env=envs.get("claude")), config.codex_home_dir(home_dir=home_dir, env=envs.get("codex"))
    told = {
        "claude": lambda: read_claude_quota(
            claude_dir,
            now=ts,
            cooldown_until=cd.get("claude"),
            preflight_ok=c_ok,
            preflight_reason=c_reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
        ),
        "codex": lambda: read_codex_quota(
            codex_home,
            now=ts,
            cooldown_until=cd.get("codex"),
            preflight_ok=x_ok,
            preflight_reason=x_reason,
            five_hour_limit_pct=config.five_hour_limit_pct,
            weekly_limit_pct=config.weekly_limit_pct,
        ),
    }
    quotas = {name: read() for name, read in told.items()}
    for name, account in (("claude", claude_dir), ("codex", codex_home)):
        if quotas[name].status == "limit_reached" and envs.get(name):
            ask_limits(name, config, envs[name], str(account), now=ts, wait=wait)
            quotas[name] = told[name]()
    quotas["antigravity"] = asked("antigravity", agy_runner)
    if "opencode" in envs or "opencode" in pf:  # the preflight leaves it out where it is not installed
        quotas["opencode"] = asked("opencode", opencode_runner)
    for name in ("devin", "devin_plan"):  # one answer serves both
        if name in envs or name in pf:
            quotas[name] = asked(name, devin_runner)
            if quotas[name].untold and (told := asked(name, devin_usage_runner, "devin_plan")).windows():
                quotas[name] = told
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
