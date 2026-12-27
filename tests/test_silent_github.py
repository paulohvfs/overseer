"""GitHub or the network that is away for a while: a story that is done stays in the line, and is merged when it is back."""

from __future__ import annotations

import subprocess
import unittest
from typing import Any, List
from unittest import mock

from overseer import pull_watch
from overseer.forge import Check, ForgeError, Pull
from overseer.pull_watch import ASIDE, PASSED, PullWatch

from .helpers import git
from .test_story_run import StoryCase, a_plan

AWAY = "GitHub does not show pull request 1: error connecting to api.github.com"


class TestTheRun(StoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.book.choose(deliver="pr", merge="overseer")
        self.plans = [a_plan("Light the pier")]
        self.look, self.merge = self.github.look, self.github.merge
        self.away = 0  # how many looks from here on get no answer
        self.merges: List[int] = []
        self.github.look = self.looks  # type: ignore[method-assign]
        for name, value in (("SILENT_LOOK_SECONDS", 0.01), ("SILENT_LOOKS", 5)):
            patched = mock.patch.object(pull_watch, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def looks(self, number: int) -> Pull:
        if self.away:
            self.away -= 1
            raise ForgeError(AWAY)
        return self.look(number)

    def is_merged(self) -> None:
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())
        self.assertEqual((len(self.built()), len(self.github.merged_heads)), (1, 1))
        self.assertEqual(self.h.origin_ref(), self.h.head())

    def test_a_merge_that_did_not_get_through_once_is_tried_again(self) -> None:
        def merges(number: int, sha: str, said: Any = None) -> None:
            self.merges.append(number)
            if len(self.merges) == 1:
                raise ForgeError("Pull request 1 was not merged: GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)")
            self.merge(number, sha, said)

        self.github.merge = merges  # type: ignore[method-assign]
        self.go(always=True)
        self.is_merged()
        self.assertEqual(self.merges, [1, 1])

    def test_a_merge_without_an_answer_is_looked_at_again(self) -> None:
        for got_through in (True, False):
            with self.subTest(got_through=got_through):
                self.setUp()

                def merges(number: int, sha: str, said: Any = None, there: bool = got_through) -> None:
                    self.merges.append(number)
                    if len(self.merges) > 1 or there:
                        self.merge(number, sha, said)
                    if len(self.merges) == 1:
                        self.away = 2
                        raise ForgeError("Pull request 1 was not merged: error connecting to api.github.com")

                self.github.merge = merges  # type: ignore[method-assign]
                self.go(always=True)
                self.is_merged()
                self.assertEqual((len(self.merges), self.h.notices().count("CI passed on pull request 1")), (1 if got_through else 2, 1))
                self.assertNotIn("GitHub does not answer", self.h.notices())

    def test_a_long_silence_is_told_once_and_waited_out(self) -> None:
        self.away = 40
        self.go(always=True)
        self.is_merged()
        self.assertEqual(self.h.notices().count("GitHub does not answer: "), 1)
        self.assertIn(AWAY, self.h.notices())
        self.assertEqual(self.h.notices().count("GitHub answers again"), 1)

    def test_what_is_merged_at_that_moment_may_leave_a_conflict_for_an_agent(self) -> None:
        def merges(number: int, sha: str, said: Any = None) -> None:
            self.merges.append(number)
            if len(self.merges) == 1:  # somebody else was faster
                blob = subprocess.run(["git", "-C", str(self.h.repo), "hash-object", "-w", "--stdin"], input="other\n", capture_output=True, text=True, check=True).stdout.strip()
                listing = f"{git(self.h.repo, 'ls-tree', 'origin/main^{tree}')}\n100644 blob {blob}\tlight-the-pier.txt\n"
                made = subprocess.run(["git", "-C", str(self.h.repo), "mktree"], input=listing, capture_output=True, text=True, check=True).stdout.strip()
                git(self.h.repo, "push", "-q", "origin", f"{git(self.h.repo, 'commit-tree', made, '-p', 'origin/main', '-m', 'Other work')}:refs/heads/main")
            self.merge(number, sha, said)

        self.github.merge = merges  # type: ignore[method-assign]
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())
        self.assertIn("The pull request has a conflict with main", self.h.notices())
        self.assertEqual(self.merges, [1, 1])


class TestTheWatch(unittest.TestCase):
    def setUp(self) -> None:
        self.now, self.looks, self.told = 1000.0, [], []  # type: float, List[float], List[str]
        self.seen: Any = None
        clock = mock.patch.object(pull_watch.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def look(self, _number: int) -> Pull:
        self.looks.append(self.now - 1000.0)
        if self.seen is None:
            raise ForgeError(AWAY)
        return self.seen

    def watch(self, *, goes_on: bool) -> PullWatch:
        watch = PullWatch(self, 7, "abc", story=1, upon=0, has_ci=True, needs_ci=True, commented=lambda: False, told=lambda: self.told.append(watch.silent), goes_on=lambda: goes_on)  # type: ignore[arg-type]
        return watch

    def after(self, watch: PullWatch, seconds: int) -> bool:
        for _ in range(seconds):
            self.now += 1
            if watch.judged():
                return True
        return False

    def test_it_is_asked_less_often_after_some_time(self) -> None:
        watch = self.watch(goes_on=True)
        self.assertFalse(self.after(watch, 1000))
        self.assertEqual([b - a for a, b in zip(self.looks, self.looks[1:])][:18], [20.0] * 14 + [120.0] * 4)
        self.assertEqual(self.told[0], AWAY)

    def test_that_time_is_not_the_one_that_ci_takes(self) -> None:
        watch = self.watch(goes_on=True)
        self.assertFalse(self.after(watch, 4 * 3600))
        self.seen = Pull(7, "u", head="abc", checks=(Check("tests", "running", "https://github.com/a/b/actions/runs/1/job/2"),))
        self.assertFalse(self.after(watch, 600))
        self.assertEqual(self.told[-1], "")
        self.seen = Pull(7, "u", head="abc", checks=(Check("tests", "passed", "https://github.com/a/b/actions/runs/1/job/2"),))
        self.assertTrue(self.after(watch, 30))
        assert watch.verdict is not None
        self.assertEqual(watch.verdict.result, PASSED)

    def test_a_run_that_is_not_nonstop_ends_with_what_github_said(self) -> None:
        watch = self.watch(goes_on=False)
        self.assertFalse(self.after(watch, 7100))
        self.assertTrue(self.after(watch, 400))
        assert watch.verdict is not None
        self.assertEqual((watch.verdict.result, watch.verdict.why), (ASIDE, AWAY))


if __name__ == "__main__":
    unittest.main()
