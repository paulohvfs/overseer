"""The checks of a story in a copy of the project, while the agents go on in the checkout.

The copy is a worktree of the commit, with what git ignores as it is in the checkout: installed packages, caches, local settings. It
is outside the repository, and gone when the checks are over. Nothing in here changes the checkout.

The user may have them run on another computer. The copy is made all the same: when that one does not answer, or the user takes the
checks back, they begin here at once.

They run one after the other. A story that is built on top of others has their work too, so when some wait, the last one is checked
for all of them. Only when that fails is each looked at by itself.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, List, Optional, Tuple

from .elsewhere import LATE, Chosen, Place, Unreachable
from .providers import start_process, stop_process_tree
from .state import STATE_DIR_NAME, private_dir
from .words import span

WAITING, RUNNING, PASSED, FAILED = "waiting", "running", "passed", "failed"
STOPPED = "stopped"  # nobody knows: one under it failed, or they could not run
POLL_SECONDS = 0.2
LOOK_SECONDS = 1.0
COPY_SECONDS = 120.0
MAX_SAID = 2000
CLONE_NOFOLLOW = 1

Git = Callable[..., "subprocess.CompletedProcess[bytes]"]


class CopyProblem(Exception):
    """There is no copy to run the checks in."""


class CheckRun:
    """The checks of one commit of a story."""

    def __init__(self, story: int, sha: str, place: pathlib.Path, command: str, limit: float) -> None:
        self.story, self.sha, self.place, self.command, self.limit = story, sha, place, command, limit
        self.state = WAITING
        self.failure = ""  # in a few words
        self.said = ""  # the end of what they printed
        self.began = self.took = 0.0
        self.on = ""  # the other computer that they run on, or ran
        self.by_itself = False  # it failed together with others
        self.together = False  # it passed as a part of one that is on top of it
        self.unwanted = False  # the story has another commit by now
        self.there = True  # its copy

    @property
    def over(self) -> bool:
        return self.state in (PASSED, FAILED, STOPPED)


class CopyChecks:
    """`told` is called from the background with those that begin, or end, together."""

    def __init__(self, repo_root: pathlib.Path, place: pathlib.Path, git: Git, told: Callable[[List[CheckRun]], None], chosen: Optional[Chosen] = None) -> None:
        self._repo, self._place, self._git, self._told, self._chosen = repo_root, place, git, told, chosen
        self._runs: List[CheckRun] = []
        self._changed = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._over = self._cleaned = False
        self._made = 0
        self.problem = ""  # why nothing can run in a copy any more

    @property
    def runs(self) -> List[CheckRun]:
        with self._changed:
            return [run for run in self._runs if not run.unwanted]

    def of(self, story: int) -> Optional[CheckRun]:
        return next((run for run in self.runs if run.story == story), None)

    def begin(self, story: int, sha: str, command: str, limit: float) -> CheckRun:
        """The copy is made now, while nobody works in the checkout: what git ignores is as the agent left it. The checks run in the
        background as soon as it is their turn. Those of an older commit of the story do not count any more."""
        self.forget(story)
        run = CheckRun(story, sha, self._copy(sha), command, limit)
        with self._changed:
            self._runs.append(run)
            if self._thread is None:
                self._over = False
                self._thread = threading.Thread(target=self._work, name="overseer-checks", daemon=True)
                self._thread.start()
            self._changed.notify_all()
        return run

    def forget(self, story: int) -> None:
        with self._changed:
            for run in self._runs:
                if run.story == story:
                    run.unwanted = True
            self._changed.notify_all()

    def wait(self, seconds: float) -> None:
        """Until something changes, or that long."""
        with self._changed:
            self._changed.wait(seconds)

    def stop(self) -> None:
        """Ends what runs, and leaves nothing behind."""
        with self._changed:
            self._over = True
            self._changed.notify_all()
        if self._thread:
            self._thread.join()
            self._thread = None
        for run in self._runs:
            if not run.over:
                run.state = STOPPED
            self._remove(run)

    # --- The copy

    def _run_git(self, *args: str, timeout: Optional[float] = None) -> Tuple[bool, str]:
        done = self._git("-c", f"core.hooksPath={os.devnull}", *args, timeout=timeout)
        return done.returncode == 0, (done.stdout if done.returncode == 0 else done.stderr).decode("utf-8", "replace").strip()

    def _copy(self, sha: str) -> pathlib.Path:
        until = time.monotonic() + COPY_SECONDS
        try:
            if not self._cleaned:  # what a run left that was killed
                shutil.rmtree(self._place, ignore_errors=True)
                self._run_git("worktree", "prune")
                self._cleaned = True
            private_dir(self._place)
            self._made += 1
            place = self._place / str(self._made) / self._repo.name
            place.parent.mkdir(mode=0o700)
            went, said = self._run_git("worktree", "add", "--detach", "--no-checkout", str(place), sha)
            if not went:
                raise CopyProblem(said)
            for name in self._ignored():
                if time.monotonic() > until:
                    raise CopyProblem("what git ignores takes too long to copy")
                target = place / name
                target.parent.mkdir(parents=True, exist_ok=True)
                _clone(self._repo / name, target, until - time.monotonic())
        except (OSError, CopyProblem, subprocess.TimeoutExpired) as exc:
            shutil.rmtree(self._place / str(self._made), ignore_errors=True)
            self._run_git("worktree", "prune")
            raise CopyProblem("what git ignores takes too long to copy" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)) from exc
        return place

    def _ignored(self) -> List[str]:
        """What git ignores, a folder as one. Not another worktree or repository, which git would take for the original."""
        listing = self._git("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z").stdout
        others = [os.path.realpath(line[len("worktree ") :]) for line in self._run_git("worktree", "list", "--porcelain")[1].splitlines() if line.startswith("worktree ")]
        found = []
        for name in (os.fsdecode(raw).rstrip("/") for raw in listing.split(b"\0") if raw):
            here = os.path.join(os.path.realpath(self._repo), name)
            if name != STATE_DIR_NAME and not os.path.exists(os.path.join(here, ".git")) and not any(other == here or other.startswith(here + os.sep) for other in others):
                found.append(name)
        return found

    def _remove(self, run: CheckRun) -> None:
        if run.there:
            run.there = False
            self._run_git("worktree", "remove", "--force", str(run.place))
            shutil.rmtree(run.place.parent, ignore_errors=True)
            self._run_git("worktree", "prune")

    # --- In the background

    def _work(self) -> None:
        while True:
            self._tidy()
            with self._changed:
                while not self._over and not self._waiting() and not any(run.unwanted for run in self._runs):
                    self._changed.wait()
                if self._over:
                    return
                waiting = self._waiting()
            if waiting:
                self._check(self._pick(waiting))

    def _waiting(self) -> List[CheckRun]:
        return [run for run in self._runs if run.state == WAITING and not run.unwanted]

    def _tidy(self) -> None:
        with self._changed:
            done = [run for run in self._runs if run.over or run.unwanted]
            self._runs = [run for run in self._runs if not run.unwanted]
        for run in done:
            self._remove(run)

    def _has(self, sha: str, other: str) -> bool:
        return self._run_git("merge-base", "--is-ancestor", other, sha)[0]

    def _pick(self, waiting: List[CheckRun]) -> List[CheckRun]:
        """Those that one check is for, which is the last one of them."""
        alone = next((run for run in waiting if run.by_itself), None)
        if alone:
            return [alone]
        for last in range(len(waiting) - 1, 0, -1):
            if all(self._has(waiting[last].sha, run.sha) for run in waiting[:last]):
                return waiting[: last + 1]
        return waiting[:1]

    def _become(self, state: str, runs: List[CheckRun], on: Optional[str] = None) -> None:
        with self._changed:
            for run in runs:
                run.state, run.on = state, run.on if on is None else on
                run.began = time.time() if state == RUNNING else run.began
            self._changed.notify_all()
        self._told([run for run in runs if not run.unwanted])

    def _check(self, runs: List[CheckRun]) -> None:
        last, under = runs[-1], runs[:-1]
        if not last.failure:  # or it failed already, and those under it did not
            try:
                ended = self._run(runs)
            except (OSError, CopyProblem) as exc:
                self.problem = str(exc)
                self._become(STOPPED, runs)
                return
            if not ended:
                self._become(STOPPED, runs)
                return
        if not last.failure:
            for run in under:
                run.together = True
            self._become(PASSED, runs)
        elif under:
            for run in runs:
                run.by_itself = True
            self._become(WAITING, runs)
        else:
            self._become(FAILED, runs)
            on_top = [run for run in self._waiting() if self._has(run.sha, last.sha)]
            if on_top:
                self._become(STOPPED, on_top)

    def _run(self, runs: List[CheckRun]) -> bool:
        """Those of the last one, where the user wants them. False when they were stopped. Otherwise `failure` and `said` have what
        came of them."""
        run, not_there = runs[-1], False
        doubted: Optional[Place] = None  # they failed there, and never passed there before: it may be about the computer

        def unwanted() -> bool:
            return self._over or all(one.unwanted for one in runs)

        def wanted_at() -> Optional[Place]:
            return self._chosen.place(run.command) if self._chosen and not not_there else None

        while not unwanted():
            place = wanted_at()
            self._become(RUNNING, runs, place.computer.name if place else "")
            began = time.monotonic()

            def stop(at: Optional[Place] = place) -> bool:
                return unwanted() or wanted_at() is not at

            try:
                came = self._there(run, place, stop) if place else self._here(run, stop)
            except Unreachable as exc:
                assert place and self._chosen
                self._chosen.silent(place, str(exc))
                not_there = True
                continue
            if came is None:  # stopped, or the user wants them somewhere else
                continue
            for one in runs:
                one.took = time.monotonic() - began
            run.failure, run.said = came
            if place and self._chosen:
                if run.failure and not self._chosen.knows(place, run.command):
                    doubted, not_there = place, True
                    continue
                self._chosen.answered(place, run.command)
            elif doubted and self._chosen and not run.failure:
                self._chosen.fails(doubted, run.command)
            return True
        run.failure = run.said = ""
        return False

    @staticmethod
    def _late(run: CheckRun) -> str:
        return f"they did not end in {span(run.limit)}"

    def _there(self, run: CheckRun, place: Place, stop: Callable[[], bool]) -> Optional[Tuple[str, str]]:
        came = place.run(run.sha, run.limit, stop) if place.send(run.sha, run.command, stop) else None
        return came and (self._late(run) if came[0] == LATE else came[0], came[1])

    def _here(self, run: CheckRun, stop: Callable[[], bool]) -> Optional[Tuple[str, str]]:
        """Why they failed or "", and the end of what they printed. None when they were stopped."""
        went, said = self._run_git("-C", str(run.place), "reset", "--hard", "--quiet", run.sha, timeout=COPY_SECONDS)
        if not went:
            raise CopyProblem(said or "git did not fill the copy")
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:  # no pipe: a process that they leave behind would hold it open
            proc = start_process(run.command, shell=True, cwd=str(run.place), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            deadline, late, look, stopped = time.monotonic() + run.limit, False, 0.0, False
            try:
                while proc.poll() is None and not late and not self._over and not stopped:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=POLL_SECONDS)
                    if time.monotonic() - look >= LOOK_SECONDS:
                        look, stopped = time.monotonic(), stop()
                    late = proc.returncode is None and time.monotonic() >= deadline
            finally:
                running = proc.returncode is None
                if running:
                    stop_process_tree(proc)
            if running and not late:
                return None
            if not late and not proc.returncode:
                return "", ""
            out.seek(0)
            return self._late(run) if late else f"exit {proc.returncode}", out.read().strip()[-MAX_SAID:]


def _clone(source: pathlib.Path, target: pathlib.Path, seconds: float) -> None:
    """Shares the blocks with the original where the file system can, so that it takes neither time nor space."""
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, AttributeError):
            if ctypes.CDLL(None).clonefile(os.fsencode(source), os.fsencode(target), CLONE_NOFOLLOW) == 0:
                return
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
    if os.name == "posix":
        how = ["-Rc"] if sys.platform == "darwin" else ["-a", "--reflink=auto"]
        # What it cannot copy, such as a socket, the checks hardly need. When they do, they say so.
        if shutil.which("cp") and subprocess.run(["cp", *how, "--", str(source), str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=max(1.0, seconds), check=False).returncode == 0 or os.path.lexists(target):
            return
    if source.is_dir() and not source.is_symlink():
        with contextlib.suppress(shutil.Error):
            shutil.copytree(source, target, symlinks=True)
    else:
        with contextlib.suppress(OSError):
            shutil.copy2(source, target, follow_symlinks=False)
