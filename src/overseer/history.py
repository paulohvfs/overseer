"""What was done in a repository, read from what the turns leave in `.overseer/runs` and from its commits: for somebody who
comes back, in the panel and in the terminal, and for the end of a run.
"""

from __future__ import annotations

import contextlib
import math
import pathlib
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .about import read_text
from .live import keep_json, project_dir, read_json
from .providers import parse_review_verdict
from .specialists import SPECIALISTS
from .state import finite_number
from .stories import SECONDS_FOR_ALL

MOST_MISSED = 1000  # turns and commits that are told to somebody who comes back
COMMIT_SECONDS = 600.0  # after a turn, for a slow commit hook
AWAY_SECONDS = 600.0  # without a word from the user
REVIEWS = ("review", "re_review", "final_review")
_HAND_RE = re.compile(r"^hand-(\d+)$")
_LOG_RE = re.compile(r"^turn-(\d+)-([\w.-]+)-out\.md\.log$")
_LABELS = {profile.label: role for role, profile in SPECIALISTS.items()}
_STATUS_RE = re.compile(r"^(?:status|spec|verdict|quality|review|OVERSEER_REVIEW)\b[\s:]*(?:DONE_WITH_CONCERNS|DONE|BLOCKED|NEEDS_CONTEXT|APPROVED|REJECTED|[\W_]+)?[\s.:;,-]*", re.IGNORECASE)
_REPORT_RE = re.compile(r"^\W*status\b\W*(?:DONE_WITH_CONCERNS|DONE|BLOCKED|NEEDS_CONTEXT)\b", re.IGNORECASE | re.MULTILINE)
_FOR_OVERSEER_RE = re.compile(r"^\W*(?:OVERSEER_(?:NEXT|STATUS|REVIEW|IDEA|DONE_WHEN|REPLY|LATER|NOTE|FINDING|FIXED|LEFT)|suggested commit)\b\W*:.*$", re.IGNORECASE | re.MULTILINE)
_JSON_RE = re.compile(r"^```json[ \t]*\n\s*[\[{].*?^```[ \t]*$", re.MULTILINE | re.DOTALL)
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)")
_BLOCK_RE = re.compile(r"\s*(?:[-*+] |\d+[.)] |[#|>]|\*\*|```)")


def turns_of(state_dir: pathlib.Path, provider: str = "", limit: int = 60) -> List[Dict[str, Any]]:
    """The turns whose logs are still kept, the last one first."""
    runs = state_dir / "runs"
    found: List[Tuple[float, str, int, str]] = []
    for folder in (runs, *(path for path in _in(runs) if _HAND_RE.match(path.name))):  # with those of the agents that build next to each other
        for path in _in(folder):
            named = _LOG_RE.match(path.name)
            if named and (not provider or named.group(2) == provider):
                prompt = path.with_name(path.name.replace("-out.md.log", "-prompt.md"))
                with contextlib.suppress(OSError):
                    found.append(((prompt if prompt.exists() else path).stat().st_mtime, path.relative_to(runs).as_posix(), int(named.group(1)), named.group(2)))
    return [_turn(runs, *item) for item in sorted(found, reverse=True)[:limit]]


def _in(folder: pathlib.Path) -> List[pathlib.Path]:
    try:
        return list(folder.iterdir())
    except OSError:
        return []


def _turn(runs: pathlib.Path, began: float, log: str, number: int, provider: str) -> Dict[str, Any]:
    out = runs / log.removesuffix(".log")
    about = read_json(out.with_suffix(".turn.json"))
    if not isinstance(about, dict):
        about = _guess_role(out)
    answer = read_text(out).strip()
    ended = None
    with contextlib.suppress(OSError):
        ended = out.stat().st_mtime if answer else None
    verdict = parse_review_verdict(answer) if about["role"] in REVIEWS else ""
    named = _HAND_RE.match(out.parent.name)
    hand = int(named.group(1)) if named else 0
    return {
        "turn": number, "hand": hand, "own_second": about.get("own_second", hand), "provider": provider, "log": log, "began": began, "ended": ended, "verdict": verdict, "first": opening_of(answer),
        **{k: about.get(k) for k in ("role", "detail", "gate", "authors", "step", "story")},
    }


def _guess_role(out: pathlib.Path) -> Dict[str, Any]:
    """For a turn of an older version: the prompt tells the role to the agent."""
    stem = out.name.removesuffix(".md")
    opening = read_text(out.with_name(f"{stem}.role-prompt.md"))[:200]
    named = re.match(r"^Overseer · (.+) \((?:effort=)?([^)]+)\)\s*$", opening.split("\n", 1)[0])
    if named and named.group(1) in _LABELS:
        return {"role": _LABELS[named.group(1)], "detail": named.group(2), "authors": []}
    prompt = read_text(out.with_name(f"{stem.removesuffix('-out')}-prompt.md"))[:4000]
    return {"role": "review" if "Overseer Cross-Review" in prompt else "implement", "detail": "", "authors": []}


def closing_of(answer: str, role: str) -> str:
    """An answer for the user to read: without the lines that are for Overseer, and without the block that a planner
    writes for it. The page of the plan shows that."""
    answer = _JSON_RE.sub("", answer) if role == "plan" else answer
    return re.sub(r"\n{3,}", "\n\n", _FOR_OVERSEER_RE.sub("", answer)).strip()


def opening_of(answer: str) -> str:
    """The first paragraph of an answer that tells something, whole. The state that some skills ask for on top does not
    tell anything, but the report begins there: what comes before it was said on the way."""
    answer = _FOR_OVERSEER_RE.sub("", answer)
    report = _REPORT_RE.search(answer)
    for text in (answer[report.start() :], answer) if report else (answer,):
        lines = [re.sub(r"[*#`>]+|(?<!\w)_+|_+(?!\w)", "", _LINK_RE.sub(r"\1", raw)).strip() for raw in text.splitlines()]
        starts = [bool(_BLOCK_RE.match(raw)) for raw in text.splitlines()]
        for n, line in enumerate(lines):
            told = _STATUS_RE.sub("", line).strip()
            if len(told) > 12 and " " in told:
                # A line that ends in the middle of a sentence goes on in the next one.
                while n + 1 < len(lines) and lines[n + 1] and not starts[n + 1] and lines[n][-1:] not in ".!?:;…":
                    n += 1
                    told = f"{told} {lines[n]}"
                return told
    return ""


def commits_of(git: Callable[..., "subprocess.CompletedProcess[bytes]"], most: int) -> List[Dict[str, Any]]:
    """The last commits of this branch, the newest first."""

    def lines(*args: str) -> List[str]:
        proc = git("--no-optional-locks", *args)
        return proc.stdout.decode("utf-8", "replace").split("\n") if proc.returncode == 0 else []

    listed = [line.split("\0", 3) for line in lines("log", f"--max-count={most}", "--format=%H%x00%ct%x00%an%x00%s", "HEAD")]
    has_remote = any(lines("for-each-ref", "--count=1", "--format=%(refname)", "refs/remotes"))
    here = set(lines("rev-list", f"--max-count={most * 5}", "HEAD", "--not", "--remotes")) if has_remote else set()
    return [{"sha": c[0], "at": int(c[1]), "by": c[2], "subject": c[3], "pushed": c[0] not in here if has_remote else None} for c in listed if len(c) == 4]


def done_since(at: float, state_dir: pathlib.Path, git: Callable[..., "subprocess.CompletedProcess[bytes]"]) -> Dict[str, Any]:
    """What was done from then until now."""
    now = time.time()
    turns = [t for t in turns_of(state_dir, limit=MOST_MISSED) if (t["ended"] or now) > at]
    reviews = [t["verdict"] for t in turns if t["role"] in REVIEWS]
    commits = [c for c in commits_of(git, MOST_MISSED) if c["at"] > at]
    return {
        "at": at, "built": sum(t["role"] not in (*REVIEWS, "mediate") for t in turns), "approved": reviews.count("APPROVED"), "rejected": reviews.count("REJECTED"),
        "agents": {name: sum(t["provider"] == name for t in turns) for name in dict.fromkeys(t["provider"] for t in turns)},
        "seconds": sum(max(0.0, (t["ended"] or t["began"]) - max(at, t["began"])) for t in turns), "commits": commits, "work": work_of(turns, commits),
    }


def work_of(turns: List[Dict[str, Any]], commits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What was done, the newest first: each turn with what its agent said of it and with its commits, why a review
    sent something back, and the commits that no turn made."""
    found, left = [], sorted(commits, key=lambda c: c["at"])
    turns = sorted(turns, key=lambda t: t["began"])
    made: Dict[int, List[Dict[str, Any]]] = {}
    # Of two agents that worked at the same time, what Overseer committed after the turn of one is not what the other did meanwhile
    for after_the_turn in (True, False):
        for n, turn in enumerate(turns):
            if turn["role"] in REVIEWS or not turn["ended"]:
                continue
            # Git counts in whole seconds. Overseer commits once, as soon as the turn is over; what comes later is not of the turn.
            own, ended = turn.get("own_second", 0), int(turn["ended"])
            until = next((t["began"] for t in turns[n + 1 :] if t.get("own_second", 0) == own), math.inf)
            if after_the_turn:
                mine = [c for c in left if ended <= c["at"] < until and (not own or c["at"] % SECONDS_FOR_ALL == own % SECONDS_FOR_ALL)][:1]
                mine = [c for c in mine if c["at"] - turn["ended"] < COMMIT_SECONDS]
            else:
                mine = [c for c in left if int(turn["began"]) <= c["at"] < min(ended, until)]
            made[n] = [*mine, *made.get(n, [])]
            left = [c for c in left if c not in mine]
    for n, turn in enumerate(turns):
        mine = made.get(n, [])
        if mine or (turn["first"] and (turn["role"] not in REVIEWS or turn["verdict"] == "REJECTED")):
            found.append({"at": turn["ended"], "agent": turn["provider"], "rejected": turn["verdict"] == "REJECTED", "said": turn["first"], "commits": [c["subject"] for c in mine]})
    found += [{"at": c["at"], "agent": "", "rejected": False, "said": "", "commits": [c["subject"]]} for c in left]
    return sorted(found, key=lambda item: item["at"], reverse=True)


class Presence:
    """Since when the user has not typed anything in a repository, for what to tell when they come back."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        directory = project_dir(repo_root)
        self._path = directory / "seen.json" if directory else None

    def _kept(self) -> Dict[str, Optional[float]]:
        data = read_json(self._path)
        return {name: finite_number(data.get(name)) for name in ("typed_at", "away_since")} if isinstance(data, dict) else {}

    def typed(self, now: float) -> None:
        away = self.away_since(now)
        with contextlib.suppress(OSError):  # only for what is told later
            keep_json(self._path, {"typed_at": now, "away_since": away})

    def gone_since(self, now: float) -> Optional[float]:
        """When the user left, if they were gone for a while and typed nothing since."""
        last = self._kept().get("typed_at")
        return last if last is not None and now - last >= AWAY_SECONDS else None

    def away_since(self, now: float) -> Optional[float]:
        """The same, also for somebody who came back and typed something: when they left the last time."""
        return self.gone_since(now) or self._kept().get("away_since")
