"""A pull request while CI has it. The run waits for it, or an agent builds the next story meanwhile and it is looked at in the
background. Nothing in here touches the checkout."""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Callable, NamedTuple, Optional

from .forge import Check, ForgeError, GitHub, Pull
from .words import span

CI_LOOK_SECONDS = 20.0
CI_LIMIT_SECONDS = 2 * 3600.0
CI_STARTS_SECONDS = 180.0  # how long the first check may take to show up, where the repository has workflows for it
NO_CI_SECONDS = 45.0
HEAD_SECONDS = 60.0  # GitHub may show the commit from before a push for a while
MAX_ERRORS = 15  # in a row

MERGED, CLOSED, PASSED, ASIDE = "merged", "closed", "passed", "aside"
FAILED, CONFLICTS, COMMENTS = "failed", "conflicts", "comments"
GOES_BACK = (FAILED, CONFLICTS, COMMENTS)  # to an agent


class Verdict(NamedTuple):
    result: str
    why: str = ""  # when it needs the user
    check: Optional[Check] = None  # the one that failed
    pull: Optional[Pull] = None
    no_ci: bool = False


class PullWatch:
    """What becomes of one commit of a pull request."""

    def __init__(self, github: GitHub, number: int, sha: str, *, story: int, has_ci: bool, needs_ci: bool, commented: Callable[[], bool], told: Callable[[int, int], None]) -> None:
        self.number, self.sha, self.story = number, sha, story
        self.told = told  # how many checks have finished, and of how many
        self.verdict: Optional[Verdict] = None
        self.landed = ""  # what became of the story, when no agent has to go back to it
        self.fixes = 0  # how often one went back to it already
        self._github, self._has_ci, self._needs_ci, self._commented = github, has_ci, needs_ci, commented
        self._began, self._looked, self._errors = time.monotonic(), float("-inf"), 0
        self._over = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def left(self) -> float:
        return max(0.0, self._began + CI_LIMIT_SECONDS - time.monotonic())

    def judged(self) -> bool:
        """Looks at it when it is time to. True once it is known what became of it."""
        if self.verdict is None:
            self.verdict = self._look()
        return self.verdict is not None

    def _look(self) -> Optional[Verdict]:
        # The user wrote something, so this commit may not be the last one. Unless it was merged before that.
        commented, now = self._commented(), time.monotonic()
        if not commented and now - self._looked < CI_LOOK_SECONDS:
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
        self.told(len(seen.checks) - running, len(seen.checks))
        if seen.state != "OPEN":
            return Verdict(CLOSED, pull=seen)
        if seen.head and seen.head != self.sha:
            return Verdict(ASIDE, "Somebody pushed to its branch since it was approved") if waited >= HEAD_SECONDS else None
        if seen.conflicts:
            return Verdict(CONFLICTS, pull=seen)
        if seen.checks and not running:
            return self._of(seen)
        if not seen.checks and waited >= (CI_STARTS_SECONDS if self._has_ci else NO_CI_SECONDS):
            if self._has_ci and self._needs_ci:
                return Verdict(ASIDE, f"CI did not start on pull request {self.number}, and nothing is merged without it")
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

    # --- In the background

    def behind(self, then: Callable[[], None]) -> None:
        """Goes on looking while something else is done, and calls `then` once it is judged."""

        def look() -> None:
            while not self._over.wait(min(1.0, CI_LOOK_SECONDS)):
                if self.judged():
                    with contextlib.suppress(Exception):  # the run does what is left of it when it comes back to this story
                        then()
                    return

        self._thread = threading.Thread(target=look, name="overseer-ci", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Nothing happens in the background after this. What it was in the middle of is done first."""
        self._over.set()
        if self._thread:
            self._thread.join()
            self._thread = None
