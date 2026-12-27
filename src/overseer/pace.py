"""How fast an account uses its quota, and when it reaches the limit if it goes on like that.

A reading says only how much of a window is used, so the readings of an account are kept, next to what else is known of it.
What counts is what was used lately: an agent that worked all morning and rests now does not run out. Before there are
readings from that far back, it is the average since the window began, when nothing of it was used.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import pathlib
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .live import keep_json, read_json, user_state_dir
from .state import finite_number

HOUR = 3600.0
# Two readings of one window may tell its end with a few seconds between them.
SAME_WINDOW_SECONDS = 600.0
# A reading that says the same as the last one is kept this often: it tells that nothing was used in between.
STILL_SECONDS = 600.0
MAX_READINGS = 400
GIVEN_BACK_PCT = 2.0

Reading = Tuple[float, float]  # when, and the percentage used


@dataclasses.dataclass(frozen=True)
class Pace:
    per_hour: float
    limit_at: Optional[float]  # None when it lasts until the window begins again


def lookback(length: float) -> float:
    """How far back "lately" goes: an hour for the window of 5 hours, and a day, with its night, for longer ones."""
    return HOUR if length <= 12 * HOUR else 24 * HOUR


def too_early(length: float) -> float:
    """How long nothing is said of a pace: a single turn looks like a rush in a window that has just begun."""
    return lookback(length) / 6


def _path(account: str) -> Optional[pathlib.Path]:
    base = user_state_dir()
    return base / "usage" / f"{hashlib.sha256(account.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}.pace.json" if base else None


def _kept(data: Any, name: str, resets_at: Optional[float] = None) -> List[Reading]:
    """The readings of this same window, or of the last one that is known, the oldest first."""
    window = data.get(name) if isinstance(data, dict) else None
    ends = finite_number(window.get("resets_at")) if isinstance(window, dict) else None
    if not isinstance(window, dict) or ends is None or (resets_at is not None and abs(ends - resets_at) > SAME_WINDOW_SECONDS) or not isinstance(window.get("seen"), list):
        return []
    pairs = [(finite_number(item[0]), finite_number(item[1])) for item in window["seen"] if isinstance(item, list) and len(item) == 2]
    return sorted((at, used) for at, used in pairs if at is not None and used is not None)


def note(account: str, windows: Mapping[str, Tuple[float, float]], *, now: Optional[float] = None, read_at: Optional[float] = None) -> None:
    """Keeps a reading of each window, given by name as the percentage used and when the window begins again. `read_at`
    is when the numbers were read, when that is known."""
    path, at = _path(account), time.time() if now is None else now
    read = at if read_at is None else read_at
    if path is None:
        return
    data = read_json(path)
    told: Dict[str, Any] = {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
    changed = False
    for name, (used, resets_at) in windows.items():
        used = round(used, 2)
        if resets_at <= at:  # nothing is known of the window that began since
            continue
        if any(read < t <= at for t, _ in _kept(told, name)):  # more is known since, maybe of a window that began earlier than told
            continue
        seen = [r for r in _kept(told, name, resets_at) if r[0] <= at]
        if seen and seen[-1][1] == used and read - seen[-1][0] < STILL_SECONDS:
            continue
        if seen and used < seen[-1][1]:
            if seen[-1][1] - used < GIVEN_BACK_PCT:  # rounded in another way
                continue
            seen = []  # use only grows in a window, so the provider gave it back
        told[name] = {"resets_at": resets_at, "seen": [[round(t), u] for t, u in [*seen, (read, used)][-MAX_READINGS:]]}
        changed = True
    if changed:
        with contextlib.suppress(OSError):  # a forecast is no reason to stop anything
            keep_json(path, told)


def even_use(resets_at: float, length: float, limit: float, *, now: Optional[float] = None) -> Optional[float]:
    """The percentage that would be used by now if the quota were spent evenly, to reach the limit when the window begins
    again. None when nothing is known of the window of now, or it has just begun. That is also what it looks like when a
    provider doesn't tell the end of a window, and a whole one is taken."""
    at = time.time() if now is None else now
    began = resets_at - length
    if not began + too_early(length) <= at < resets_at:
        return None
    return (at - began) / length * limit


def pace(account: str, name: str, used: float, resets_at: float, length: float, limit: float, *, now: Optional[float] = None) -> Optional[Pace]:
    """None when there is too little to tell, nothing was used lately, or the limit was reached already."""
    at = time.time() if now is None else now
    back, began = lookback(length), resets_at - length
    if resets_at <= at or used >= limit:
        return None
    path = _path(account)
    readings: List[Reading] = [(began, 0.0), *(r for r in _kept(read_json(path) if path else None, name, resets_at) if began < r[0] <= at)]
    since, before = next((r for r in reversed(readings) if r[0] <= at - back), readings[0])
    hours = (at - since) / HOUR
    if hours < too_early(length) / HOUR or used <= before:
        return None
    per_hour = (used - before) / hours
    limit_at = at + (limit - used) / per_hour * HOUR
    return Pace(per_hour, limit_at if limit_at < resets_at else None)
