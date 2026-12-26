"""What a turn of an agent takes from its quota, learnt from the turns that it did.

A build may take 3% of the 5 hours of one subscription and nearly all of them of another, so what two agents have left says
who has room for more work only when it is counted in turns. Building and reviewing are measured apart. The CLIs round
what they tell, some to a whole percent, which is more than most turns take of a week: so it is the average that counts,
and the week is worked out from the 5 hours, by how much of one goes with the other over all the turns that are kept.
"""

from __future__ import annotations

import contextlib
import dataclasses
import pathlib
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .accounts import kept_usage_path
from .live import read_json
from .state import atomic_write_json, finite_number, private_dir

WINDOWS = ("five_hour", "weekly")
KEPT_TURNS = 20  # of each job: a new model or effort shows in the average within a day
SAME_WINDOW_SECONDS = 600.0
# The CLI tells its usage with its last answers, and closes a moment later.
JUST_BEFORE_SECONDS = 60.0

Windows = Mapping[str, Tuple[float, float]]  # by name: the percentage used, and when the window begins again


@dataclasses.dataclass(frozen=True)
class Cost:
    """In percent of each window. None when that is not known."""

    five_hour: Optional[float] = None
    weekly: Optional[float] = None


@dataclasses.dataclass(frozen=True)
class Turn:
    """One that ended, until its agent tells what it has left."""

    job: str
    before: Windows
    began: float
    ended: float


def _taken(turn: Turn, after: Windows) -> Dict[str, float]:
    """What the turn took of each window. Nothing for one that began again, or was given back, in between."""
    taken = {}
    for name, (used, resets_at) in after.items():
        if name not in turn.before:
            continue
        before, ended = turn.before[name]
        if ended <= turn.began:  # over before the turn: it began with a new window
            before, ended = 0.0, resets_at
        if abs(resets_at - ended) <= SAME_WINDOW_SECONDS and used >= before:
            taken[name] = round(used - before, 2)
    return taken


def _path(account: str) -> Optional[pathlib.Path]:
    return kept_usage_path(account, ".costs.json")


def _turns(account: str) -> List[Dict[str, Any]]:
    data = read_json(_path(account))
    kept = data.get("turns") if isinstance(data, dict) else None
    return [t for t in kept if isinstance(t, dict)] if isinstance(kept, list) else []


def learn(account: str, turn: Turn, after: Windows) -> None:
    path, taken = _path(account), _taken(turn, after)
    if path is None or not taken:
        return
    turns = [*_turns(account), {"job": turn.job, "at": round(turn.ended), **taken}]
    same = [t for t in turns if t.get("job") == turn.job][-KEPT_TURNS:]
    with contextlib.suppress(OSError):  # no reason to stop the agent
        private_dir(path.parent.parent)
        private_dir(path.parent)
        atomic_write_json(path, {"turns": [t for t in turns if t.get("job") != turn.job or t in same]})


def usual(account: str) -> Dict[str, Cost]:
    """What a turn takes on average, by job. Only what was measured is there."""
    turns = _turns(account)

    def told(name: str, among: List[Dict[str, Any]]) -> List[float]:
        return [value for t in among if (value := finite_number(t.get(name))) is not None]

    def average(values: List[float]) -> Optional[float]:
        return sum(values) / len(values) if any(value > 0 for value in values) else None

    both = [t for t in turns if all(finite_number(t.get(name)) is not None for name in WINDOWS)]
    hours, weeks = (sum(told(name, both)) for name in WINDOWS)
    found = {}
    for job in {str(t.get("job")) for t in turns}:
        of_job = [t for t in turns if t.get("job") == job]
        five_hour, weekly = (average(told(name, of_job)) for name in WINDOWS)
        if five_hour is not None and hours and weeks:
            weekly = five_hour * weeks / hours
        if five_hour is not None or weekly is not None:
            found[job] = Cost(five_hour, weekly)
    return found
