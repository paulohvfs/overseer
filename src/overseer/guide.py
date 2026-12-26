"""The guide of a project: the document that tells the agents what is done and what comes next.

`state_file` in overseer.json names it. Without that, the first file with one of the usual names is taken, and whoever
reads about it is told which one. Each turn gets its beginning.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import re
from typing import List, Optional

from .config import OverseerConfig
from .live import project_dir, read_json
from .state import atomic_write_json, encodable, private_dir

DEFAULT_GOAL = "Continue the project following the current plan."
NEW_GUIDE = "PLAN.md"
# The likeliest first. The case of the letters does not count, nor `_` or a space in place of `-`.
USUAL_NAMES = ("plan.md", "project-state.md", "todo.md", "roadmap.md", "next-steps.md", "tasks.md", "plano.md", "estado-do-projeto.md")
USUAL_FOLDERS = ("", "docs")
MAX_SHOWN_TASKS = 3
MAX_READ = 200_000
_OPEN_BOX_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[ \]\s+(.+)$")
_ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?!\[[xX]\])(.+)$")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
# What stands over the list of what to do now
_NEXT_RE = re.compile(r"\b(?:now|next|to.?do|tasks?|in progress|current|agora|pr[óo]xim\w*|a fazer|tarefas?)\b", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class Guide:
    path: str  # in the repository, or "" when there is none
    configured: bool = False


def find_guide(config: OverseerConfig) -> Guide:
    if config.state_file.strip():
        return Guide(config.state_file, True)
    root = config.repo_root.resolve()
    for folder in USUAL_FOLDERS:
        try:
            there = {re.sub(r"[_ ]", "-", name.lower()): name for name in sorted(os.listdir(root / folder), reverse=True)}
        except OSError:
            continue
        for usual in USUAL_NAMES:
            path = root / folder / there.get(usual, "")
            # A link may lead out of the repository, and what is there must not go to a provider.
            if usual in there and path.is_file() and root in path.resolve().parents:
                return Guide(path.relative_to(root).as_posix())
    return Guide("")


def _plain(text: str) -> str:
    """A line of Markdown as somebody reads it, up to the end of its first sentence when it is long."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = " ".join(re.sub(r"[*`~]+|(?<!\w)_+|_+(?!\w)", "", text).split())
    if len(text) <= 140:
        return text
    end = re.search(r"(?<=.{40})[.;:](?=\s)", text[:140])
    return text[: end.start()] if end else f"{text[:139].rsplit(' ', 1)[0].rstrip(' ,;:(')}…"


def next_tasks(text: str) -> List[str]:
    """What the guide says to do first: its open boxes, or the list under a heading such as "Next"."""
    lines = text.splitlines()
    boxes = [found.group(1) for found in map(_OPEN_BOX_RE.match, lines) if found]
    if boxes:
        return [_plain(box) for box in boxes]
    lists: List[List[str]] = []
    under, fenced = False, False
    for line in lines:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        heading = None if fenced else _HEADING_RE.match(line)
        if heading:
            under = bool(_NEXT_RE.search(heading.group(1)))
            if under:
                lists.append([])
        item = _ITEM_RE.match(line) if under and not fenced else None
        if item:
            lists[-1].append(_plain(item.group(1)))
    return next(filter(None, lists), [])


def read_guide(root: pathlib.Path, path: str) -> Optional[str]:
    try:
        with open(root / path, encoding="utf-8", errors="replace") as fh:
            return fh.read(MAX_READ)
    except OSError:
        return None


def says_what_to_build(root: pathlib.Path, guide: Guide) -> bool:
    return bool(guide.path and (read_guide(root, guide.path) or "").strip())


# --- The goal that the user keeps for the project ------------------------------------------------------------------


def load_goal(repo_root: pathlib.Path) -> str:
    directory = project_dir(repo_root)
    data = read_json(directory / "goal.json" if directory else None)
    goal = data.get("goal") if isinstance(data, dict) else None
    return goal.strip() if isinstance(goal, str) else ""


def save_goal(repo_root: pathlib.Path, goal: str) -> None:
    """Keeps it for the next runs that are started without one. An empty goal forgets the one that was kept."""
    directory = project_dir(repo_root)
    if directory is None:
        raise OSError("there is no home directory to keep this in")
    if goal.strip() or (directory / "goal.json").is_file():
        private_dir(directory)
        atomic_write_json(directory / "goal.json", {"goal": encodable(goal.strip())})


def writing_request(about: str) -> str:
    """What an agent is asked when the project has no guide."""
    said = f"\n\nWhat the user says about it:\n\n{about.strip()}" if about.strip() else ""
    return f"""Write the guide of this project in `{NEW_GUIDE}`, at the top of the repository. The agents that work here one after the other read its beginning in every turn, to know what is done and what to do next.{said}

First read what is there: the README, the code, the tests, the open notes, and the last commits. Then write, in the language of the project's own documents and in at most one page:

- `# ` and the name of the project, then two or three sentences: what it is, for whom, and what counts as finished.
- `## Now`: the tasks in the order to do them, as open boxes (`- [ ] …`). Each is small enough for one step of an agent, and says how to tell that it is done. The first 3500 characters of the file are what every turn gets, so this comes early.
- `## Later`: what can wait, in a line each.
- `## Rules`: how to run the tests, and what must not be changed, only where the repository says so.

Do not invent what the user wants: a choice that only they can make goes under `## Questions for the user`, not in the tasks. Create or change no other file. End with a short summary of what you wrote."""
