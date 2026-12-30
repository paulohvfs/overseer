"""More agents that build at the same time, on the side of the run.

Each one is a hand: a worktree of the project that stays, and a program in it (see `hand_loop`) that builds one story there, has it
reviewed, and leaves its branch. The run itself builds nothing meanwhile. It gives each hand a story, takes what is built into the
line of what is checked and merged, and merges that in order. So there is still only one that pushes and merges.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, Optional, Protocol, Set, Tuple

from .copy_checks import CopyProblem, Git, make_copy, without_hooks
from .live import LIVE_NAME, project_dir, read_json, send_request, take_requests, works_for
from .providers import start_process, stop_orphan, stop_process_tree
from .state import STATE_DIR_NAME, atomic_write_json, owner_is_running, private_dir
from .stories import SECONDS_FOR_ALL
from .team import job_of
from .ui import plain_line

HANDS_DIR = "hands"
TURNS_NAME = "hand-{}"  # the folder with the files of the turns of a hand, next to those of the run
LOG_NAME = "said.log"
SETTINGS_NAME = "settings.json"  # those of the run, which may have keys of the user in them, so no other user may read them
DID_NAME = "did.json"  # how many turns each agent had there, for what the run says at its end
STARTS_SECONDS = 60.0  # until it is known which agent works there: the next hand takes another one
STOPS_SECONDS = 30.0  # after a /stop
WRITES_AT_ONCE = 2  # stories of one agent, while another one can write the next
MAX_FAILED = 2  # times in a row that a hand ended without an end for its story
_BEGIN = "import sys; sys.path.insert(0, sys.argv.pop(1)); from overseer.hand_loop import main; raise SystemExit(main())"


class Program(Protocol):
    """What builds the story in the worktree."""

    def poll(self) -> Optional[int]: ...

    def end(self) -> None:
        """At once, with whatever it started."""

    def stays(self) -> Dict[str, int]:
        """It works on when this process becomes another program, which gets it as `_Left` with this."""


class _Process:
    def __init__(self, root: pathlib.Path, work: Dict[str, Any]) -> None:
        self._log = open(root.parent / LOG_NAME, "w", encoding="utf-8", errors="replace")
        # It ends too when this end of the pipe is gone, so nothing is left behind by a run that was killed. `-I`, because the folder has files of the project.
        self._proc = start_process(
            [sys.executable, "-I", "-c", _BEGIN, str(pathlib.Path(__file__).resolve().parent.parent), json.dumps(work)], cwd=str(root), stdin=subprocess.PIPE, stdout=self._log, stderr=subprocess.STDOUT,
        )  # fmt: skip

    def poll(self) -> Optional[int]:
        code = self._proc.poll()
        if code is not None:
            self._close()
        return code

    def end(self) -> None:
        if self._proc.poll() is None:
            stop_process_tree(self._proc)
        self._close()

    def stays(self) -> Dict[str, int]:
        assert self._proc.stdin is not None
        pipe = os.dup(self._proc.stdin.fileno())  # which nothing closes when this object is gone
        os.set_inheritable(pipe, True)
        return {"pid": self._proc.pid, "pipe": pipe}

    def _close(self) -> None:
        with contextlib.suppress(OSError):
            if self._proc.stdin:
                self._proc.stdin.close()
        self._log.close()


class _Left:
    """One that this process began as the program that it was before. So it is a child of this process, and its pipe is still open."""

    def __init__(self, pid: int, pipe: int) -> None:
        self._pid, self._pipe = pid, pipe
        self._code: Optional[int] = None
        self._lock = threading.Lock()
        os.set_inheritable(pipe, False)

    def poll(self) -> Optional[int]:
        with self._lock:
            if self._code is None:
                try:
                    ended, status = os.waitpid(self._pid, os.WNOHANG)
                    self._code = os.waitstatus_to_exitcode(status) if ended else None
                except ChildProcessError:  # it was over before, and its exit code was taken then
                    self._code = 1
                if self._code is not None:
                    os.close(self._pipe)
            return self._code

    def end(self) -> None:
        if self.poll() is None:
            stop_orphan(self._pid, lambda: self.poll() is None)

    def stays(self) -> Dict[str, int]:
        os.set_inheritable(self._pipe, True)
        return {"pid": self._pid, "pipe": self._pipe}


def hand_root(project: pathlib.Path, number: int) -> Optional[pathlib.Path]:
    """The worktree of a hand. Its name is that of the project, because an agent may take it for that."""
    directory = project_dir(project)
    return directory / HANDS_DIR / str(number) / project.resolve().name if directory else None


def hand_roots(project: pathlib.Path) -> Dict[int, pathlib.Path]:
    """Those that are there."""
    directory = project_dir(project)
    found = {}
    with contextlib.suppress(OSError):
        for path in (directory / HANDS_DIR).iterdir() if directory else ():
            root = path / project.resolve().name
            if path.name.isdigit() and root.is_dir():
                found[int(path.name)] = root
    return dict(sorted(found.items()))


def live_of(root: pathlib.Path) -> Dict[str, Any]:
    """What an Overseer tells that works there now, or nothing."""
    told = read_json(root / STATE_DIR_NAME / LIVE_NAME)
    return told if isinstance(told, dict) and told.get("phase") != "idle" and (told.get("pid") == os.getpid() or owner_is_running(told)) else {}


def told_by(project: pathlib.Path, live: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """What each hand that the run tells of in `live` tells now, with its number as `hand` and with its story."""
    found = []
    for one in live.get("hands") or ():
        root = hand_root(project, one["hand"])
        told = read_json(root / STATE_DIR_NAME / LIVE_NAME) if root else None
        # Until it begins there is only what the one before it said
        is_now = isinstance(told, dict) and told.get("phase") != "idle" and (told.get("updated_at") or 0) >= one["since"]
        found.append({**(told if is_now else {"phase": "starting", "since": one["since"]}), "hand": one["hand"], "story": one["story"]})
    return found


def stories_at_work(project: pathlib.Path, but: pathlib.Path) -> Set[int]:
    """The stories that the run and its hands are at now, except for the one `but` there."""
    return {told["story"] for root in (project, *hand_roots(project).values()) if root.resolve() != but.resolve() for told in [live_of(root)] if told.get("story")}


def at_work(project: pathlib.Path, but: Optional[pathlib.Path] = None) -> Dict[str, int]:
    """The agents that work now for the run or one of its hands, except for those `but` there, and in how many places each one writes."""
    found: Dict[str, int] = {}
    for root in (project, *hand_roots(project).values()):
        told = live_of(root) if but is None or root.resolve() != but.resolve() else {}
        if told.get("phase") == "turn" and told.get("provider"):
            found[told["provider"]] = found.get(told["provider"], 0) + (job_of(str(told.get("role") or "")) == "build")
    return found


class Hand:
    def __init__(self, number: int, root: pathlib.Path) -> None:
        self.number, self.root = number, root
        self.story = 0
        self.program: Optional[Program] = None
        self.failed = 0
        self.own_second = 0  # in which it commits, from 1 to `SECONDS_FOR_ALL`: no other one that works now has the same
        self.is_older = False  # its program is of the version before, and ends after its turn
        self.began = 0.0
        self.begun_at = self.since = 0.0  # what it told until `since` was passed on

    @property
    def busy(self) -> bool:
        return self.program is not None

    @property
    def is_over(self) -> bool:
        return self.program is not None and self.program.poll() is not None

    def last_words(self) -> str:
        """Why its program ended, as it said it: the last thing before the summary of a run, or before it broke off."""
        with contextlib.suppress(OSError):
            lines = [line.strip() for line in (self.root.parent / LOG_NAME).read_text(encoding="utf-8", errors="replace").splitlines()]
            summary = next((n for n, line in enumerate(lines) if re.match(r"── (?:Done|Paused|Stopped) ─", line)), len(lines))
            return re.sub(r"^[!✓↑↩◷↻] ", "", plain_line(next((line for line in reversed(lines[:summary]) if line), "")))[:300]
        return ""

    def did(self) -> Dict[str, Any]:
        """What was done there since this was asked the last time."""
        path = self.root.parent / DID_NAME
        told = read_json(path)
        path.unlink(missing_ok=True)
        return told if isinstance(told, dict) else {}

    def is_starting(self) -> bool:
        return self.busy and not self.is_over and time.monotonic() - self.began < STARTS_SECONDS and not live_of(self.root).get("provider")


class Hands:
    def __init__(self, project: pathlib.Path, git: Git, begin: Optional[Callable[[pathlib.Path, Dict[str, Any]], Program]] = None) -> None:
        self._project, self._git, self._begin = project, git, begin or _Process
        self._all: Dict[int, Hand] = {}
        self.problem = ""  # why no story is given to one any more

    @property
    def busy(self) -> List[Hand]:
        return [hand for hand in self._all.values() if hand.busy]

    @property
    def stories(self) -> List[int]:
        return [hand.story for hand in self.busy]

    def starting(self) -> bool:
        return any(hand.is_starting() for hand in self.busy)

    def any_over(self) -> bool:
        return any(hand.is_over for hand in self.busy)

    def free(self, taken: Collection[int] = ()) -> int:
        """The number of one that has nothing to do. Not of one with work in it that is not committed: the next story would end there."""
        busy, roots = [*(hand.number for hand in self.busy), *taken], hand_roots(self._project)
        return next(n for n in range(1, len(busy) + len(roots) + 2) if n not in busy and not (n in roots and self._run(roots[n], "status", "--porcelain")[1]))

    def begin(self, number: int, story: int, sha: str, *, of: int, settings: Mapping[str, Any], **work: Any) -> None:
        """`sha` is what the files are when a worktree has to be made. That is done for all `of` them before the first one begins:
        what is committed in a worktree that was there already is not taken for the work of another one. The `settings` are those
        of the run, because the file in the checkout is that of the branch that it happens to be on. Raises CopyProblem."""
        for each in sorted({number, *range(1, of + 1)}):
            if each not in self._all:
                root = hand_root(self._project, each)
                if root is None:
                    raise CopyProblem("there is no home directory to work in")
                self._make(root, sha)
                works_for(root, self._project)
                self._all[each] = Hand(each, root)
        hand = self._all[number]
        self._make(hand.root, sha)  # somebody may have taken it away since
        take_requests(hand.root)  # what the last one did not hear is not for this one
        hand.story, hand.began, hand.begun_at = story, time.monotonic(), time.time()
        hand.since = hand.begun_at
        hand.own_second = min({*range(1, SECONDS_FOR_ALL + 1)}.difference(other.own_second for other in self.busy))
        try:
            atomic_write_json(hand.root.parent / SETTINGS_NAME, dict(settings))
            hand.program = self._begin(hand.root, {"project": str(self._project), "worktree": str(hand.root), "hand": number, "own_second": hand.own_second, "story": story, **work})
        except OSError as exc:
            raise CopyProblem(f"it does not start: {exc}") from exc

    def leave(self) -> List[Dict[str, Any]]:
        """This process becomes another program, and these work on: what that one has to know of them, for `take_over`."""
        return [{"hand": hand.number, "story": hand.story, "begun_at": hand.begun_at, "since": hand.since, "failed": hand.failed, "own_second": hand.own_second, **hand.program.stays()} for hand in self.busy if hand.program]

    def take_over(self, left: Iterable[Mapping[str, Any]]) -> None:
        for one in left:
            root = hand_root(self._project, one["hand"])
            if root is not None:
                works_for(root, self._project)
                hand = self._all[one["hand"]] = Hand(one["hand"], root)
                hand.story, hand.begun_at, hand.since, hand.failed, hand.own_second, hand.is_older = one["story"], one["begun_at"], one["since"], one["failed"], one["own_second"], True
                hand.began = time.monotonic() - (time.time() - hand.begun_at)
                hand.program = _Left(one["pid"], one["pipe"])

    def _make(self, root: pathlib.Path, sha: str) -> None:
        if (root / ".git").exists() and self._run(root, "rev-parse", "--verify", "--quiet", "HEAD")[0]:
            return
        shutil.rmtree(root.parent, ignore_errors=True)
        without_hooks(self._git, "worktree", "prune")
        try:
            private_dir(root.parent.parent)
        except OSError as exc:
            raise CopyProblem(str(exc)) from exc
        make_copy(self._git, self._project, root, sha)
        went, said = self._run(root, "reset", "--hard", "--quiet", sha)
        if not went:
            raise CopyProblem(said or "git did not fill the worktree")

    def _run(self, root: pathlib.Path, *args: str) -> Tuple[bool, str]:
        return without_hooks(self._git, "-C", str(root), *args)

    def take(self) -> Iterator[Hand]:
        """Those that are through. They are free again, and keep the number of their story until the next one."""
        for hand in self.busy:
            if hand.is_over:
                hand.program = None
                yield hand
                hand.is_older = False

    def news(self) -> List[Tuple[Hand, Dict[str, Any]]]:
        """What they told since this was asked the last time, oldest first."""
        found = []
        for hand in self.busy:
            told = read_json(hand.root / STATE_DIR_NAME / LIVE_NAME)
            for event in told.get("events") or [] if isinstance(told, dict) else ():
                if isinstance(event, dict) and isinstance(event.get("at"), (int, float)) and event["at"] > hand.since:
                    hand.since = event["at"]
                    found.append((hand, event))
        return sorted(found, key=lambda one: float(one[1]["at"]))

    def working(self, provider: str = "") -> Optional[Hand]:
        """The one where this agent works now, or any agent."""
        for hand in self.busy:
            live = live_of(hand.root)
            if live.get("phase") == "turn" and (not provider or live.get("provider") == provider):
                return hand
        return None

    def ask(self, kind: str, *to: Hand, **what: str) -> None:
        for hand in to or self.busy:
            with contextlib.suppress(OSError, ValueError):
                send_request(hand.root, kind, **what)

    def stop(self) -> None:
        """They stop what they do. Those that do not are ended. What they built is still to be taken."""
        if self.busy:
            self.ask("stop")
            until = time.monotonic() + STOPS_SECONDS
            while time.monotonic() < until and not all(hand.is_over for hand in self.busy):
                time.sleep(0.05)
        for hand in self.busy:
            if hand.program:
                hand.program.end()

    def clean(self, kept: Set[int]) -> None:
        """Takes the worktrees away that nothing is left in. `kept` are those that a story still has its branch in."""
        for number, root in hand_roots(self._project).items():
            if number in kept or any(hand.number == number for hand in self.busy) or self._run(root, "status", "--porcelain")[1]:
                continue
            self._all.pop(number, None)
            without_hooks(self._git, "worktree", "remove", "--force", str(root))
            shutil.rmtree(root.parent, ignore_errors=True)
            without_hooks(self._git, "worktree", "prune")
