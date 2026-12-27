"""A file that two stories changed in the same place, where no judgement is needed to have the changes of both: the list of
decisions, whose entries have a name, and notes to which both only added lines. Git sees a conflict there too, and an agent that
resolves it costs a turn and another review of work that was approved. Everything else is for an agent."""

from __future__ import annotations

import json
import pathlib
import re
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple

NOTES = (".md", ".markdown")
_SIGNS = 23  # of a marker, so that no line of the file is taken for one
_MARKER_RE = re.compile(rf"(?m)^([<|=>])\1{{{_SIGNS - 1}}}(?: .*)?$")

Named = Dict[str, Any]


def _named(text: str) -> Optional[Tuple[Named, Optional[type]]]:
    """The entries by their name, and whether it is a list or an object. None when it is neither, or not all of them have one."""
    if not text.strip():
        return {}, None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict):
        return data, dict
    if not isinstance(data, list) or not all(isinstance(one, dict) and isinstance(one.get("id"), (str, int)) for one in data):
        return None
    found = {str(one["id"]): one for one in data}
    return (found, list) if len(found) == len(data) else None


def _written_as(text: str, data: Any) -> str:
    """In the form that the file has, or each line of it would be another one."""
    ways: List[Dict[str, Any]] = [{"indent": indent, "ensure_ascii": plain} for plain in (False, True) for indent in (2, 4, "\t", None)]
    end = "\n" if text.endswith("\n") or not text.strip() else ""
    there = json.loads(text) if text.strip() else None
    way = next((way for way in ways if there is not None and json.dumps(there, **way) == text.rstrip("\n")), ways[0])
    return json.dumps(data, **way) + end


def entries(base: str, ours: str, theirs: str) -> Optional[str]:
    """What both made of a JSON list whose entries have an `id`, or of an object. None when both changed the same entry."""
    sides = [_named(text) for text in (base, ours, theirs)]
    if any(side is None for side in sides) or len({side[1] for side in sides if side and side[1]}) != 1:
        return None
    before, mine, other = (side[0] for side in sides if side is not None)
    whole: Named = {}
    for name in [*other, *(name for name in mine if name not in other), *(name for name in before if name not in mine and name not in other)]:
        was, here, there = (side.get(name) for side in (before, mine, other))
        if here != there and was not in (here, there):
            return None
        kept = there if here == was else here
        if kept is not None:
            whole[name] = kept
    return _written_as(theirs if theirs.strip() else ours, list(whole.values()) if sides[2] and list in (sides[1][1] if sides[1] else None, sides[2][1]) else whole)


def notes(base: str, ours: str, theirs: str, git: Callable[..., Tuple[int, str]]) -> Optional[str]:
    """The lines of both, first theirs, when each side only added some. None when one changed or removed a line there."""
    if any(_MARKER_RE.search(text) for text in (base, ours, theirs)):
        return None
    with tempfile.TemporaryDirectory() as folder:
        places = [pathlib.Path(folder) / name for name in ("ours", "base", "theirs")]
        for place, text in zip(places, (ours, base, theirs)):
            place.write_bytes((text if text.endswith("\n") or not text else f"{text}\n").encode("utf-8"))
        code, both = git("merge-file", "-p", "--diff3", f"--marker-size={_SIGNS}", *map(str, places))
    if not 0 <= code < 128:
        return None
    parts = _MARKER_RE.split(both)  # what is between two markers, and before each the sign of the marker
    made, at = [parts[0]], 1
    while at < len(parts):
        signs, (here, was, there, after) = parts[at : at + 8 : 2], (part[1:] for part in parts[at + 1 : at + 9 : 2])
        if signs != ["<", "|", "=", ">"] or was:
            return None
        made += [*_after_each_other(there, here), after]
        at += 8
    return "".join(made)


def _after_each_other(first: str, second: str) -> List[str]:
    """What both begin or end with is there once, such as the heading of the day or the line after a list."""
    one, two = first.splitlines(keepends=True), second.splitlines(keepends=True)
    head = _same(one, two)
    if any(line.strip() for line in one[:head]):
        one, two, begins = one[head:], two[head:], one[:head]
    else:
        begins = []
    tail = _same(one[::-1], two[::-1])
    ends = one[len(one) - tail :]
    rest = [*one[: len(one) - tail], *two[: len(two) - tail]]
    if tail and (any(line.strip() for line in ends) or all(line.strip() for line in rest)):
        return [*begins, *rest, *ends]
    return [*begins, *one, *two]


def _same(one: List[str], two: List[str]) -> int:
    return next((n for n, (a, b) in enumerate(zip(one, two)) if a != b), min(len(one), len(two)))
