"""What a turn of an agent takes from its quota, learnt from the turns that it did, and when it did the last ones.

A build may take 3% of the 5 hours of one subscription and nearly all of them of another, so what two agents have left says
who has room for more work only when it is counted in turns. Building and reviewing are measured apart. The CLIs round
what they tell, some to a whole percent, which is more than most turns take of a week: so it is the average that counts,
and the week is worked out from the 5 hours, by how much of one goes with the other over all the turns that are kept.
"""

from __future__ import annotations

import contextlib
import dataclasses
import pathlib
import statistics
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from .accounts import kept_usage_path
from .live import keep_json, read_json
from .state import finite_number

WINDOWS = ("five_hour", "weekly")
KEPT_TURNS = 20  # of each job: a new model or effort shows in the average within a day
# Among those that an older version kept are turns that did nothing. From this many new ones on, those are left out.
ENOUGH_TURNS = 5
ENOUGH_TO_TELL = 3  # how long the turns of an agent take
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


def _kept(account: str, what: str) -> List[Dict[str, Any]]:
    data = read_json(_path(account))
    kept = data.get(what) if isinstance(data, dict) else None
    return [t for t in kept if isinstance(t, dict)] if isinstance(kept, list) else []


def _turns(account: str) -> List[Dict[str, Any]]:
    return _kept(account, "turns")


def _span(turn: Dict[str, Any]) -> Optional[Tuple[str, float, float]]:
    began, at = (finite_number(turn.get(name)) for name in ("began", "at"))
    if began is None or at is None or at <= began:
        return None
    return str(turn.get("job")), began, at


def _shared(turns: List[Dict[str, Any]], ended: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The measured turns, with each moment divided among those at work in it. One without a beginning, kept by an older version, stays whole and counts for nobody."""
    at_work, measured = [], {}
    for turn in turns:
        if (span := _span(turn)) is not None:
            at_work.append(span[1:])
            measured[span] = measured.get(span, 0) + 1
    for turn in ended:
        if (span := _span(turn)) is None:
            continue
        if measured.get(span, 0):
            measured[span] -= 1
        else:
            at_work.append(span[1:])
    shared = []
    for turn in turns:
        if (span := _span(turn)) is None:
            shared.append(turn)
            continue
        _, began, at = span
        points = {began, at}
        for start, end in at_work:
            points.update(t for t in (start, end) if began < t < at)
        times = sorted(points)
        counted = 0.0
        for start, end in zip(times, times[1:]):
            middle = (start + end) / 2
            counted += (end - start) / sum(began_at < middle < ended_at for began_at, ended_at in at_work)
        part = counted / (at - began)
        one = dict(turn)
        for name in WINDOWS:
            if (value := finite_number(one.get(name))) is not None:
                one[name] = value * part
        shared.append(one)
    return shared


def _keep(account: str, what: str, turn: Dict[str, Any]) -> None:
    """Adds this turn to the last ones of its job."""
    path = _path(account)
    if path is None:
        return
    turns = [*_kept(account, what), turn]
    same = [t for t in turns if t.get("job") == turn["job"]][-KEPT_TURNS:]
    others = {name: _kept(account, name) for name in ("turns", "ended") if name != what}
    with contextlib.suppress(OSError):  # no reason to stop the agent
        keep_json(path, {**others, what: [t for t in turns if t.get("job") != turn["job"] or t in same]})


def learn(account: str, turn: Turn, after: Windows) -> None:
    taken = _taken(turn, after)
    if taken:
        _keep(account, "turns", {"job": turn.job, "at": round(turn.ended), "began": round(turn.began), "did": True, **taken})


def ended(account: str, job: str, at: float, began: Optional[float] = None) -> None:
    """One more turn is done, whether or not its agent tells what it took."""
    _keep(account, "ended", {"job": job, "at": round(at), **({"began": round(began)} if began is not None else {})})


def lately(account: str) -> Dict[str, List[float]]:
    """When the last turns of each job ended."""
    found: Dict[str, Set[float]] = {}
    for turn in (*_turns(account), *_kept(account, "ended")):
        if (at := finite_number(turn.get("at"))) is not None:
            found.setdefault(str(turn.get("job")), set()).add(at)
    return {job: sorted(times)[-KEPT_TURNS:] for job, times in found.items()}


def seconds(account: str) -> Dict[str, float]:
    """How long a turn usually takes, by job, once there are enough of them. It is the middle one: a single turn that went on for an hour says little about the next."""
    found: Dict[str, Set[Tuple[float, float]]] = {}
    for turn in (*_turns(account), *_kept(account, "ended")):
        if (span := _span(turn)) is not None:
            found.setdefault(span[0], set()).add(span[1:])
    return {job: statistics.median(at - began for began, at in spans) for job, spans in found.items() if len(spans) >= ENOUGH_TO_TELL}


def usual(account: str) -> Dict[str, Cost]:
    """What a turn takes on average, by job. Only what was measured is there."""
    measured = _turns(account)
    turns = _shared(measured, _kept(account, "ended"))

    def told(name: str, among: List[Dict[str, Any]]) -> List[float]:
        return [value for t in among if (value := finite_number(t.get(name))) is not None]

    def average(values: List[float]) -> Optional[float]:
        return sum(values) / len(values) if any(value > 0 for value in values) else None

    both = [t for t in measured if all(finite_number(t.get(name)) is not None for name in WINDOWS)]
    hours, weeks = (sum(told(name, both)) for name in WINDOWS)
    found = {}
    for job in {str(t.get("job")) for t in turns}:
        of_job = [t for t in turns if t.get("job") == job]
        known = [t for t in of_job if t.get("did")]
        of_job = known if len(known) >= ENOUGH_TURNS else of_job
        five_hour, weekly = (average(told(name, of_job)) for name in WINDOWS)
        if five_hour is not None and hours and weeks:
            weekly = five_hour * weeks / hours
        if five_hour is not None or weekly is not None:
            found[job] = Cost(five_hour, weekly)
    return found
