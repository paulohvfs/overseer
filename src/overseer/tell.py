"""What the user starts in the panel, when no Overseer runs in the repository: one turn of an agent, or the loop.

It is a process of its own (`python -m overseer.tell <repository> <provider> [<role> [<message>]]`, the prompt in stdin), so that closing
the panel does not end the work. The turn is the same as for `overseer "<prompt>"`: what it changes stays uncommitted. With
`--loop [<steps>|always]` in place of the provider, it is the same as `overseer continue "<goal>"`, and with
`--stories [always]` the same as `overseer continue --stories`.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import threading
from typing import List, Optional

from .config import ConfigError, load_config
from .live import QueuedPrompt
from .orchestrator import Overseer
from .providers import exit_on_termination
from .state import LockHeldError, StateDirError
from .ui import restore_terminal


def start(repo_root: pathlib.Path, provider: str, role: str, prompt: str, *, message: str = "") -> None:
    """`message` is the id that the prompt has among the messages of the user, if it is there."""
    _run([str(repo_root), provider, role, message], prompt)


def start_loop(repo_root: pathlib.Path, goal: str, max_steps: Optional[int], always: bool) -> None:
    _run([str(repo_root), "--loop", "always" if always else str(max_steps or "")], goal)


def start_stories(repo_root: pathlib.Path, always: bool) -> None:
    _run([str(repo_root), "--stories", "always" if always else ""], "")


def _run(arguments: List[str], prompt: str) -> None:
    process = subprocess.Popen(
        [sys.executable, "-m", "overseer.tell", *arguments],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # Python imports from the directory that `-m` starts in. In the repository, a sandboxed agent could have left a
        # `json.py` there, and this process has no sandbox.
        cwd=str(pathlib.Path(__file__).resolve().parents[1]),
        start_new_session=True,
    )
    assert process.stdin is not None
    with process.stdin as pipe:
        pipe.write(prompt.encode("utf-8", "replace"))
    # Until somebody asks how it ended, a process that died still has its number, and would count as one that runs.
    threading.Thread(target=process.wait, daemon=True).start()


def main(argv: Optional[List[str]] = None) -> int:
    root, provider, role, message = [*(sys.argv[1:] if argv is None else argv), "", "", ""][:4]
    prompt = sys.stdin.buffer.read().decode("utf-8", "replace").strip()
    try:
        overseer = Overseer(load_config(pathlib.Path(root)))
        if provider in ("--loop", "--stories"):
            always = role == "always"
            overseer.run_autonomous_loop(*([prompt] if prompt else []), max_steps=int(role) if role and not always else None, always=always, stories=provider == "--stories")
            return 1 if overseer.loop_failed else 0
        outcome = overseer.ask(QueuedPrompt.of(prompt, id=message), role=role, forced_provider=provider, forced_reason=f"the prompt is for {provider}")
    except (ConfigError, LockHeldError, StateDirError, OSError):
        return 1
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    with exit_on_termination(restore_terminal):
        raise SystemExit(main())
