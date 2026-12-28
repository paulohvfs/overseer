"""What goes from the terminal that Overseer was started in to the agents, the checks and all else that it starts.

All of it, as when somebody starts an agent there by hand, but for two things. What is of the Claude Code session that Overseer may
have been started in stays there. So does what the user hides: the panel is open for days and for every project, also when its terminal
has the keys of other work. That is no lock: an agent runs as the user, and can read the files that such keys come from.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Collection, Iterable, List, MutableMapping

from .live import keep_json, read_json, user_state_dir

HIDDEN_NAME = "hidden.json"
# An agent that has these takes itself for a part of that session, and can write to it.
OF_A_SESSION = (
    "AI_AGENT", "CLAUDECODE", "CLAUDE_EFFORT", "CLAUDE_PID", "CLAUDE_REMOTE_CONTROL_*", "CLAUDE_CODE_BRIDGE_*", "CLAUDE_CODE_CHILD_*", "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_ENVIRONMENT_KIND", "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_MESSAGING_*", "CLAUDE_CODE_SESSION_*", "CLAUDE_CODE_STARTER_*", "CLAUDE_CODE_WORKER_*",
)  # fmt: skip
NEEDED = ("HOME", "PATH")
_NAME_RE = re.compile(r"[A-Za-z_*][A-Za-z0-9_*]*")


def those_like(patterns: Collection[str], names: Iterable[str]) -> List[str]:
    """`*` stands for any letters, and large and small ones are the same, as on Windows."""
    return sorted(name for name in names if any(fnmatch.fnmatchcase(name.upper(), pattern.upper()) for pattern in patterns))


def hidden() -> List[str]:
    """What the user hides. OSError when the list cannot be read: nobody would notice that its keys go along again."""
    base = user_state_dir()
    path = base / HIDDEN_NAME if base else None
    names = read_json(path)
    if path and path.exists() and not (isinstance(names, list) and all(isinstance(name, str) for name in names)):
        raise OSError(f"{path} does not say which variables are hidden from the agents. Delete it, and hide them again with `overseer variables hide`")
    return names or []


def hide(names: Collection[str]) -> None:
    """ValueError for one that is no name, or without which nothing runs."""
    for name in names:
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"“{name}” is not the name of a variable")
        if those_like([name], NEEDED):
            raise ValueError(f"“{name}” would hide {' and '.join(those_like([name], NEEDED))} too, and nothing runs without that")
    known = hidden()
    _keep([*known, *(name for name in dict.fromkeys(names) if name not in known)])


def unhide(names: Collection[str]) -> None:
    unknown = [name for name in names if name not in hidden()]
    if unknown:
        raise ValueError(f"“{unknown[0]}” is not hidden")
    _keep([name for name in hidden() if name not in names])


def _keep(names: List[str]) -> None:
    base = user_state_dir()
    keep_json(base / HIDDEN_NAME if base else None, names)


def clean(env: MutableMapping[str, str]) -> None:
    for name in those_like([*OF_A_SESSION, *hidden()], list(env)):
        del env[name]
