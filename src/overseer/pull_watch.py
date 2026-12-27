"""The pull requests while CI has them, and the stories that get theirs once their checks passed in the copy. The run waits for one, or
an agent builds the next story meanwhile and they are looked at in the background. Nothing in here touches the checkout."""

from __future__ import annotations

import threading
import time
from typing import Callable, Collection, List, NamedTuple, Optional

from .copy_checks import FAILED as NOT_PASSED, STOPPED, CheckRun
from .forge import Check, ForgeError, GitHub, Pull
from .words import span

CI_LOOK_SECONDS = 20.0
CI_LIMIT_SECONDS = 2 * 3600.0
CI_STARTS_SECONDS = 180.0  # how long the first check may take to show up, where the repository has workflows for it
NO_CI_SECONDS = 45.0  # how long that takes at most where there are none
NO_CI_AGAIN_SECONDS = 5.0  # once the run merged one that had no check
HEAD_SECONDS = 60.0  # GitHub may show the commit from before a push for a while
MAX_ERRORS = 15  # in a row

MERGED, CLOSED, PASSED, ASIDE = "merged", "closed", "passed", "aside"
FAILED, CONFLICTS, COMMENTS = "failed", "conflicts", "comments"
CHANGED = "changed"  # the one under it was not merged, or not as this one has it
GOES_BACK = (FAILED, CONFLICTS, COMMENTS, CHANGED)  # the run takes the story up again


class Verdict(NamedTuple):
    result: str
    why: str = ""  # when it needs the user
    check: Optional[Check] = None  # the one that failed
    pull: Optional[Pull] = None
    no_ci: bool = False
    never_began: bool = False  # GitHub ran no CI on it, though there is one
    said: Optional[str] = None  # what the checks printed that failed in the copy, before CI had it


class PullWatch:
    """What becomes of one commit of a pull request. Without a number there is none yet: it waits for its checks in the copy."""

    def __init__(
        self, github: GitHub, number: int, sha: str, *, story: int, upon: int, has_ci: bool, needs_ci: bool, commented: Callable[[], bool], told: Callable[[], None], checks: Optional[CheckRun] = None,
        had_none: bool = False,
    ) -> None:
        self.number, self.sha, self.story, self.checks = number, sha, story, checks
        self.upon = upon  # the story that this one was built on top of, or 0
        self.done = self.of = 0  # how many checks have finished, and of how many
        self.others = False  # whether another service than GitHub Actions has some
        self.told = told  # after each look
        self.verdict: Optional[Verdict] = None
        self.alone = False  # looked at since the one under it is merged
        self.landed = ""  # what became of the story, when the run has not to take it up again
        self.held = False  # CI cannot begin before the one under it is merged
        self.back, self.to_agent = "", True  # why it has to, and whether an agent is needed for that
        self.stuck = False  # it waits for the run to do so
        self.fixes = 0  # how often an agent went back to it already
        self._github, self._has_ci, self._needs_ci, self._commented = github, has_ci, needs_ci, commented
        self._starts_in = CI_STARTS_SECONDS if has_ci else NO_CI_AGAIN_SECONDS if had_none else NO_CI_SECONDS
        self._began, self._looked, self._errors = time.monotonic(), float("-inf"), 0

    def left(self) -> float:
        return max(0.0, self._began + CI_LIMIT_SECONDS - time.monotonic())

    def judged(self) -> bool:
        """Looks at it when it is time to. True once it is known what became of it."""
        if self.verdict is None:
            self.verdict = self._look() if self.number else self._before_ci()
        return self.verdict is not None

    def look_again(self) -> None:
        """What was seen may not hold any more."""
        self.verdict, self._looked = None, float("-inf")

    def _before_ci(self) -> Optional[Verdict]:
        """Only what sends it back. When the checks passed, the run opens its pull request."""
        if self._commented():
            return Verdict(COMMENTS)
        if self.checks and self.checks.state == NOT_PASSED:
            return Verdict(FAILED, said=self.checks.said)
        return Verdict(CHANGED) if self.checks and self.checks.state == STOPPED else None

    def _look(self) -> Optional[Verdict]:
        # The user wrote something, so this commit may not be the last one. Unless it was merged before that.
        commented, now = self._commented(), time.monotonic()
        first = self._began + self._starts_in  # when a check would be there, so it is not looked at much later than that
        if not commented and now - self._looked < min(CI_LOOK_SECONDS, self._starts_in) and not self._looked < first <= now:
            return None
        self._looked = now
        try:
            seen = self._github.look(self.number)
        except ForgeError as exc:
            self._errors += 1
            return Verdict(COMMENTS) if commented else Verdict(ASIDE, str(exc)) if self._errors >= MAX_ERRORS else None
        self._errors, waited = 0, now - self._began
        if seen.state == "MERGED":
            return Verdict(MERGED, pull=seen)
        if commented:
            return Verdict(COMMENTS)
        running = sum(check.state == "running" for check in seen.checks)
        self.done, self.of = len(seen.checks) - running, len(seen.checks)
        self.others = any("/actions/runs/" not in check.url for check in seen.checks)
        self.held = bool(self._has_ci and self.upon and seen.conflicts and not seen.checks)
        self.told()
        if seen.state != "OPEN":
            return Verdict(CLOSED, pull=seen)
        if seen.head and seen.head != self.sha:
            return Verdict(ASIDE, "Somebody pushed to its branch since it was approved") if waited >= HEAD_SECONDS else None
        if seen.conflicts and not (self.upon and (seen.checks or not self._has_ci)):  # with what was merged under it that is only how it looks, until both are together
            return Verdict(CONFLICTS, pull=seen)
        if seen.checks and not running:
            return self._of(seen)
        if not seen.checks and waited >= (max(self._starts_in, NO_CI_SECONDS) if seen.unsure else self._starts_in):
            if self._has_ci and self._needs_ci:
                return Verdict(ASIDE, f"CI did not start on pull request {self.number}, and nothing is merged without it", never_began=True)
            return Verdict(PASSED, pull=seen, no_ci=True)
        return self.too_long() if waited >= CI_LIMIT_SECONDS else None

    def _of(self, seen: Pull) -> Verdict:
        """All of its checks are over."""
        failed, stopped = (next((check for check in seen.checks if check.state == state), None) for state in ("failed", "stopped"))
        if failed:
            why = self._github.not_started(failed)
            return Verdict(ASIDE, f"GitHub did not run CI ({failed.name}): {why}") if why else Verdict(FAILED, check=failed, pull=seen)
        return Verdict(ASIDE, f"CI was stopped before it ended: {stopped.name}") if stopped else Verdict(PASSED, pull=seen)

    @staticmethod
    def too_long() -> Verdict:
        return Verdict(ASIDE, f"CI did not finish in {span(CI_LIMIT_SECONDS)}")


class Line:
    """The pull requests that CI has while something else is done, in the order in which they are merged. They are looked at in
    the background, where `land` does what comes of one when it is time to. It is only changed while nothing happens there."""

    def __init__(self, land: Callable[[PullWatch], None]) -> None:
        self._land = land
        self._all: List[PullWatch] = []
        self._over = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def all(self) -> List[PullWatch]:
        return list(self._all)

    @property
    def open(self) -> List[PullWatch]:
        return [watch for watch in self._all if not watch.landed]

    @property
    def stuck(self) -> Optional[PullWatch]:
        return next((watch for watch in self.open if watch.stuck), None)

    def and_also(self, *more: PullWatch) -> List[PullWatch]:
        """Those that are open, and `more` where they would be: at the end, or before the one that was built on top of them."""
        found = self.open
        for watch in more:
            found.insert(next((n for n, other in enumerate(found) if other.upon == watch.story), len(found)), watch)
        return found

    def add(self, watch: PullWatch) -> None:
        self.stop()
        self._all = [*(other for other in self._all if other.landed), *self.and_also(watch)]
        self._go_on()

    def take_out(self, watches: Collection[PullWatch]) -> None:
        self.stop()
        self._all = [watch for watch in self._all if watch not in watches]
        self._go_on()

    def stop(self) -> None:
        """Nothing happens in the background after this. What it was in the middle of is done first."""
        self._over.set()
        if self._thread:
            self._thread.join()
            self._thread = None

    def _go_on(self) -> None:
        if self.open:
            self._over = threading.Event()
            self._thread = threading.Thread(target=self._look, args=(self._over,), name="overseer-ci", daemon=True)
            self._thread.start()

    def _look(self, over: threading.Event) -> None:
        while not over.wait(min(1.0, CI_LOOK_SECONDS)):
            left = [watch for watch in self.open if not watch.stuck]
            if not left:
                return
            for watch in left:
                if over.is_set():
                    return
                try:
                    self._land(watch)
                except Exception:  # the run comes to it, and does what is left of it where the user sees what is wrong
                    watch.stuck = True
