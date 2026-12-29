"""How the terminal says things to a person: names, times, amounts, and what an agent does. In the words of the panel."""

from __future__ import annotations

import re
import time
from typing import Collection, List, Optional, Sequence, Tuple

SOON_SECONDS = 12 * 3600.0
_EFFORT_RE = re.compile(r"^(?:(?P<model>.*)/|effort=)(?P<effort>low|medium|high|xhigh|max)$")
# From what the router says to why this agent has the turn.
_WHY: Tuple[Tuple[str, str], ...] = (
    (r"pinned by user", "you pinned it"),
    (r"the prompt is for", "your message was for it"),
    (r"author of the work", "it wrote this, so it finishes it"),
    (r"no part in the story", "it neither built this nor reviewed it"),
    (r"vision-capable", "it can look at pictures"),
    (r".*its model is free", "its model is free"),
    (r".*does not tell what its plan has left", "its plan has room, as far as it tells"),
    (r"5h\+weekly balanced.*build=", "it has quota left for the most builds"),
    (r"5h\+weekly balanced", "it has the most quota left"),
    (r"5h\+weekly shared", "each gets a part of the work, and it is its turn"),
    (r"no quota telemetry", "it is free, though its quota is not known"),
)


_NAMES = {"opencode": "OpenCode", "devin_plan": "Devin Plan"}
_SAME_CLI = {"devin_plan": "devin"}


def name_of(provider: str) -> str:
    return _NAMES.get(provider) or provider[:1].upper() + provider[1:]


def runs_on(provider: str) -> str:
    """The agent whose CLI this one uses, with its login, settings and services: itself, for nearly all of them."""
    return _SAME_CLI.get(provider, provider)


def plural(number: int, one: str, many: str = "") -> str:
    return f"{number} {one if number == 1 else many or one + 's'}"


def listed(names: Sequence[str], limit: int = 3) -> str:
    shown = list(names[:limit])
    if len(names) > limit:
        return f"{', '.join(shown)} and {len(names) - limit} more"
    return " and ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


def span(seconds: float) -> str:
    s = max(0, round(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min{f' {s % 60} s' if s < 600 else ''}"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return plural(s // 86400, "day")


def clock(at: float, now: Optional[float] = None, *, brief: bool = False) -> str:
    """The time, with its day only when the time alone could mean another one: "00:20" is clear at 22:00. `brief` tells
    only the day of what is more than one away."""
    ts = time.time() if now is None else now
    there, today = time.localtime(at), time.localtime(ts)
    hour = time.strftime("%H:%M", there)
    if 0 < at - ts < SOON_SECONDS or there[:3] == today[:3]:
        return hour
    day = f"{time.strftime('%a', there)} {there.tm_mday} {time.strftime('%b', there)}"
    return day if brief and at - ts > 86400 else f"{day} {hour}"


def when(at: float, now: Optional[float] = None, *, brief: bool = False, about: bool = False) -> str:
    """The same inside a sentence: "at 00:20", or "on Wed 30 Dec 03:08"."""
    said = clock(at, now, brief=brief)
    return f"at {'~' if about else ''}{said}" if said[0].isdigit() else f"on {said}"


def effort_of(detail: str) -> str:
    """`sonnet/medium` and `effort=high` are how a turn notes its model and its effort."""
    found = _EFFORT_RE.match(detail)
    if not found:
        return detail
    model, effort = found.group("model"), found.group("effort").replace("xhigh", "extra high")
    return f"{f'{model}, ' if model else ''}{effort} effort"


def why(reason: str) -> str:
    return next((words for form, words in _WHY if re.match(form, reason)), "")


def doing(provider: str, role: str, *, gate: str = "", authors: Collection[str] = ()) -> str:
    """What an agent does in this turn, to follow its name."""
    writers: List[str] = [name_of(a) for a in authors if a != provider]
    whose = f"{listed(writers)}'s" if writers else "its own" if any(authors) else "the"
    too = " and its own" if writers and provider in authors else ""
    if gate == "fix":
        return "is fixing it"
    return {
        "chat": "is answering",
        "review": f"is reviewing {whose} work{too}",
        "re_review": f"is checking {whose} fixes{too}",
        "final_review": "is doing the final review",
        "visual": "is checking how it looks",
        "explore": "is looking around, and changes nothing",
        "investigate": "is tracking down a problem",
        "plan": "is planning the next stories",
        "mediate": "is looking at why it keeps coming back",
        "product_owner": "is making stories of what you want",
    }.get(role, "is building")


def sentence(text: str) -> str:
    """With a capital, unless it begins with the name of a file or a command."""
    first = text.split(" ", 1)[0]
    return text if re.search(r"[./_`\d]|[A-Z]", first.rstrip(".:,")) else text[:1].upper() + text[1:]
