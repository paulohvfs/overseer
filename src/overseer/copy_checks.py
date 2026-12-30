"""The checks of a story in a copy of the project, while the agents go on in the checkout.

The copy is a worktree of the commit, with what git ignores as it is in the checkout: installed packages, caches, local settings. It
is outside the repository, and gone when the checks are over. One that failed stays until the story has new checks, with all that they
printed beside it: an agent looks there for the reason. Nothing in here changes the checkout.

The user may have them run on another computer, or on all of them. The copy is made all the same: when one does not answer, or the
user takes the checks back, they begin here at once.

Each computer does one check after the other. A story that is built on top of others has their work too, so when some wait, the last
one is checked for all of them. Only when that fails is each looked at by itself.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Collection, Dict, Iterable, List, Optional, Set, Tuple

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
PRINTED_NAME = "printed.txt"  # all of it, beside the copy
CLONE_NOFOLLOW = 1
GIT_TRIES = 3
_ONE_WENT_RE = re.compile(rb"^fatal: [^\n]*[\\/]worktrees(?:[\\/]|')", re.M)  # what git keeps of each worktree, and reads for many commands. The last one takes the folder with it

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
        self.not_on: Set[str] = set()  # the computers that could not run them
        self.doubted: Optional[Place] = None  # they failed there, and never passed there before: it may be about the computer

    @property
    def over(self) -> bool:
        return self.state in (PASSED, FAILED, STOPPED)

    @property
    def printed(self) -> pathlib.Path:
        return self.place.parent / PRINTED_NAME

    @property
    def left(self) -> Tuple[str, str]:
        """Where all is that they printed, and the copy as they left it. On another computer there is none that an agent could read."""
        return str(self.printed), "" if self.on else str(self.place)


class _Job:
    """One check on one computer. It is for all of `runs`, and looks at the last one of them."""

    def __init__(self, runs: List[CheckRun], place: Optional[Place]) -> None:
        self.runs, self.place = runs, place
        self.name = _name(place)
        self.thread: Optional[threading.Thread] = None
        self.over = False
        self.took = 0.0
        self.came: Optional[Tuple[str, str]] = None  # why they failed or "", and what they said. None when they were stopped
        self.silent = self.problem = ""  # why that computer, or no computer, could run them


def _name(place: Optional[Place]) -> str:
    return place.computer.name if place else ""


class CopyChecks:
    """`told` is called from the background with those that begin, or end, together. `failed` did so before a newer version took the
    place of the run, and an agent still looks at what they left: the story, the commit, all that they printed, and the copy or ""."""

    def __init__(
        self, repo_root: pathlib.Path, place: pathlib.Path, git: Git, told: Callable[[List[CheckRun]], None], chosen: Optional[Chosen] = None, *,
        failed: Iterable[Tuple[int, str, str, str]] = (),
    ) -> None:  # fmt: skip
        self._repo, self._place, self._git, self._told, self._chosen = repo_root, place, git, told, chosen
        self._runs: List[CheckRun] = []
        for story, sha, printed, copy in failed:
            run = CheckRun(story, sha, pathlib.Path(printed).parent / repo_root.name, "", 0.0)
            run.state, run.there = FAILED, bool(copy)
            self._runs.append(run)
        self._changed = threading.Condition(threading.RLock())
        self._thread: Optional[threading.Thread] = None
        self._over = self._cleaned = self._news = self._no_more = False
        self._made = 0
        self._jobs: List[_Job] = []
        self._took: Dict[str, float] = {}  # by computer, the last ones that passed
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
            self._tell_all()
        return run

    def _tell_all(self) -> None:
        with self._changed:
            self._news = True
            self._changed.notify_all()

    def forget(self, story: int) -> None:
        with self._changed:
            for run in self._runs:
                if run.story == story:
                    run.unwanted = True
            self._tell_all()

    def wait(self, seconds: float) -> None:
        """Until something changes, or that long."""
        with self._changed:
            self._changed.wait(seconds)

    def run_out(self) -> bool:
        """None begins any more. Returns whether those that run are over."""
        with self._changed:
            self._no_more = True
            return not self._jobs

    def stop(self, but: Collection[int] = ()) -> None:
        """Ends what runs, and leaves nothing behind but what failed of these stories."""
        with self._changed:
            self._over = True
            self._tell_all()
        if self._thread:
            self._thread.join()
            self._thread = None
        for run in self._runs:
            if not run.over:
                run.state = STOPPED
            if run.state != FAILED or run.story not in but:
                self._remove(run)

    # --- The copy

    def _run_git(self, *args: str, timeout: Optional[float] = None) -> Tuple[bool, str]:
        return without_hooks(self._git, *args, timeout=timeout)

    def _copy(self, sha: str) -> pathlib.Path:
        try:
            if not self._cleaned:  # what a run left that was killed
                kept = [run.place.parent for run in self._runs]
                for left in self._place.iterdir() if self._place.is_dir() else ():
                    if left not in kept:
                        shutil.rmtree(left, ignore_errors=True)
                self._run_git("worktree", "prune")
                self._made = max([int(one.name) for one in kept if one.name.isdigit()], default=0)
                self._cleaned = True
            private_dir(self._place)
            self._made += 1
            place = self._place / str(self._made) / self._repo.name
        except OSError as exc:
            raise CopyProblem(str(exc)) from exc
        make_copy(self._git, self._repo, place, sha)
        return place

    def _remove(self, run: CheckRun, *, but_what_it_printed: bool = False) -> None:
        if run.there:
            run.there = False
            self._run_git("worktree", "remove", "--force", str(run.place))
            shutil.rmtree(run.place, ignore_errors=True)
            self._run_git("worktree", "prune")
        if not but_what_it_printed:
            shutil.rmtree(run.place.parent, ignore_errors=True)

    # --- In the background

    def _work(self) -> None:
        """Only this one says what becomes of a check. Each job just runs."""
        while not self._over:
            self._tidy()
            ended = [job for job in self._jobs if job.over]
            for job in ended:
                self._jobs.remove(job)
                self._judge(job)
            if ended or self._begin_next():
                continue
            with self._changed:
                if not (self._news or self._over):
                    self._changed.wait(LOOK_SECONDS if self._waiting() else None)  # the user may choose another computer for them
                self._news = False
        for job in self._jobs:
            if job.thread:
                job.thread.join()
        self._jobs = []

    def _waiting(self) -> List[CheckRun]:
        return [run for run in self._runs if run.state == WAITING and not run.unwanted]

    def _tidy(self) -> None:
        with self._changed:
            busy = [run for job in self._jobs for run in job.runs]
            done = [run for run in self._runs if (run.over or run.unwanted) and run not in busy]
            self._runs = [run for run in self._runs if not run.unwanted or run in busy]
        for run in done:
            failed = run.state == FAILED and not run.unwanted
            if not failed or run.on:
                self._remove(run, but_what_it_printed=failed)

    def _has(self, sha: str, other: str) -> bool:
        return self._run_git("merge-base", "--is-ancestor", other, sha)[0]

    def _open(self, *, under: Optional[CheckRun] = None, on_top_of: Optional[CheckRun] = None) -> List[CheckRun]:
        """Those that nobody knows yet, and that this one has, or that have it."""
        found = [run for run in self._runs if not run.over and not run.unwanted and run is not under and run is not on_top_of]
        return [run for run in found if (self._has(under.sha, run.sha) if under else on_top_of is not None and self._has(run.sha, on_top_of.sha))]

    def _pick(self, waiting: List[CheckRun]) -> List[CheckRun]:
        """Those that one check is for, which is the last one of them. One that failed already waits for those under it, and so does
        what is on top of it."""
        failed = [run for run in waiting if run.failure]
        alone = next((run for run in waiting if run.by_itself and not (run.failure and self._open(under=run))), None)
        if alone:
            return [alone]
        waiting = [run for run in waiting if not run.by_itself and not any(self._has(run.sha, one.sha) for one in failed)]
        for last in range(len(waiting) - 1, 0, -1):
            if all(self._has(waiting[last].sha, run.sha) for run in waiting[:last]):
                return waiting[: last + 1]
        return waiting[:1]

    def _places(self, run: CheckRun) -> List[Optional[Place]]:
        """Where the user wants them, without the computers that cannot run them. None is this one."""
        wanted = self._chosen.places(run.command) if self._chosen else [None]
        return [place for place in wanted if _name(place) not in run.not_on] or [None]

    def _begin_next(self) -> bool:
        waiting = self._waiting()
        runs = self._pick(waiting) if waiting else []
        if not runs:
            return False
        if runs[-1].failure:  # and those under it did not fail
            self._fail(runs[-1])
            return True
        busy = [job.name for job in self._jobs]
        free = [place for place in self._places(runs[-1]) if _name(place) not in busy]
        if not free:
            return False
        job = _Job(runs, min(free, key=lambda place: self._took.get(_name(place), float("inf"))))  # the quickest one
        with self._changed:
            if self._no_more:
                return False
            self._jobs.append(job)
        self._become(RUNNING, runs, job.name)
        job.thread = threading.Thread(target=self._do, args=(job,), name=f"overseer-checks-{job.name or 'here'}", daemon=True)
        job.thread.start()
        return True

    def _become(self, state: str, runs: List[CheckRun], on: Optional[str] = None) -> None:
        with self._changed:
            for run in runs:
                run.state, run.on = state, run.on if on is None else on
                run.began = time.time() if state == RUNNING else run.began
            self._tell_all()
        self._told([run for run in runs if not run.unwanted])

    def _do(self, job: _Job) -> None:
        run, began = job.runs[-1], time.monotonic()

        def stop() -> bool:
            return self._over or all(one.over or one.unwanted for one in job.runs) or job.name not in map(_name, self._places(run))

        try:
            job.came = self._there(run, job.place, stop) if job.place else self._here(run, stop)
        except Unreachable as exc:
            job.silent = str(exc)
        except (OSError, CopyProblem) as exc:
            job.problem = str(exc)
        finally:
            job.took, job.over = time.monotonic() - began, True
            self._tell_all()

    def _judge(self, job: _Job) -> None:
        """What comes of a job that ended."""
        last, runs = job.runs[-1], [run for run in job.runs if not run.over]
        if all(run.unwanted for run in runs):
            for run in runs:
                run.state = STOPPED
            return
        if job.problem:
            self.problem = job.problem
            self._become(STOPPED, runs)
            return
        if job.silent or job.came is None or last.over:  # they begin again, maybe somewhere else
            if job.silent and job.place and self._chosen:
                self._chosen.silent(job.place, job.silent)
                for run in runs:
                    run.not_on.add(job.name)
            self._become(WAITING, runs, "")
            return
        failure, said = job.came
        if job.place and self._chosen:
            if failure and not self._chosen.knows(job.place, last.command):
                for run in runs:
                    run.doubted = job.place
                    run.not_on.add(job.name)
                self._become(WAITING, runs, "")
                return
            self._chosen.answered(job.place, last.command)
        elif last.doubted and self._chosen and not failure:
            self._chosen.fails(last.doubted, last.command)
        last.failure, last.said = failure, said
        if not failure:
            self._took[job.name] = job.took
            runs = [*self._open(under=last), last]  # also what another computer still looks at
            for run in runs:
                run.took, run.together, run.failure, run.said = job.took, run is not last, "", ""
            self._become(PASSED, runs)
        elif self._open(under=last):
            for run in runs:
                run.by_itself = True
            self._become(WAITING, runs)
        else:
            last.took = job.took
            self._fail(last)

    def _fail(self, run: CheckRun) -> None:
        self._become(FAILED, [run])
        on_top = self._open(on_top_of=run)
        if on_top:
            self._become(STOPPED, on_top)

    @staticmethod
    def _late(run: CheckRun) -> str:
        return f"they did not end in {span(run.limit)}"

    def _there(self, run: CheckRun, place: Place, stop: Callable[[], bool]) -> Optional[Tuple[str, str]]:
        came = place.run(run.sha, run.limit, stop) if place.send(run.sha, run.command, stop) else None
        if came and came[0]:
            run.printed.write_text(came[1], encoding="utf-8")
        return came and (self._late(run) if came[0] == LATE else came[0], came[1][-MAX_SAID:])

    def _here(self, run: CheckRun, stop: Callable[[], bool]) -> Optional[Tuple[str, str]]:
        """Why they failed or "", and the end of what they printed. None when they were stopped."""
        went, said = self._run_git("-C", str(run.place), "reset", "--hard", "--quiet", run.sha, timeout=COPY_SECONDS)
        if not went:
            raise CopyProblem(said or "git did not fill the copy")
        with run.printed.open("w+", encoding="utf-8", errors="replace") as out:  # no pipe: a process that they leave behind would hold it open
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


def steady(git: Git) -> Git:
    """Git that runs again when it stumbled over a worktree that goes away at that moment, such as a copy that is removed in the
    background. It had done nothing then."""

    def runs(*args: str, **more: Any) -> "subprocess.CompletedProcess[bytes]":
        for _ in range(GIT_TRIES):
            done = git(*args, **more)
            if done.returncode == 0 or not _ONE_WENT_RE.search(done.stderr):
                break
        return done

    return runs


def without_hooks(git: Git, *args: str, timeout: Optional[float] = None) -> Tuple[bool, str]:
    done = git("-c", f"core.hooksPath={os.devnull}", *args, timeout=timeout)
    return done.returncode == 0, (done.stdout if done.returncode == 0 else done.stderr).decode("utf-8", "replace").strip()


def make_copy(git: Git, repo: pathlib.Path, place: pathlib.Path, sha: str) -> None:
    """A worktree of the commit, whose files are not there yet, with what git ignores. When it fails nothing is left of the folder
    that `place` is in."""
    until = time.monotonic() + COPY_SECONDS
    try:
        place.parent.mkdir(mode=0o700, exist_ok=True)
        went, said = without_hooks(git, "worktree", "add", "--detach", "--no-checkout", str(place), sha)
        if not went:
            raise CopyProblem(said)
        for name in _ignored(git, repo):
            if time.monotonic() > until:
                raise CopyProblem("what git ignores takes too long to copy")
            target = place / name
            target.parent.mkdir(parents=True, exist_ok=True)
            _clone(repo / name, target, until - time.monotonic())
    except (OSError, CopyProblem, subprocess.TimeoutExpired) as exc:
        shutil.rmtree(place.parent, ignore_errors=True)
        without_hooks(git, "worktree", "prune")
        raise CopyProblem("what git ignores takes too long to copy" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)) from exc


def _ignored(git: Git, repo: pathlib.Path) -> List[str]:
    """What git ignores, a folder as one. Not another worktree or repository, which git would take for the original, nor what Overseer
    keeps there: git names the files of that folder one by one, and with its lock nothing could run in the copy."""
    listing = git("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z").stdout
    others = [os.path.realpath(line[len("worktree ") :]) for line in without_hooks(git, "worktree", "list", "--porcelain")[1].splitlines() if line.startswith("worktree ")]
    found = []
    for name in (os.fsdecode(raw).rstrip("/") for raw in listing.split(b"\0") if raw):
        here = os.path.join(os.path.realpath(repo), name)
        if name.split("/", 1)[0] != STATE_DIR_NAME and not os.path.exists(os.path.join(here, ".git")) and not any(other == here or other.startswith(here + os.sep) for other in others):
            found.append(name)
    return found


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
