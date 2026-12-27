"""When a pull request is looked at, and how long one waits for a CI that may not be there."""

from __future__ import annotations

import unittest
from typing import List
from unittest import mock

from overseer import pull_watch
from overseer.forge import Check, Pull
from overseer.pull_watch import PASSED, PullWatch


class TestHowLongItWaits(unittest.TestCase):
    def setUp(self) -> None:
        self.now, self.looks = 1000.0, []  # type: float, List[float]
        self.seen = Pull(7, "u", head="abc")
        clock = mock.patch.object(pull_watch.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def look(self, _number: int) -> Pull:
        self.looks.append(self.now - 1000.0)
        return self.seen

    def judged_after(self, *, has_ci: bool = False, had_none: bool = False, sure_after: float = 0.0, checks_after: float = 1e9) -> float:
        """Looks each second, as the run does. Returns when it was known what became of it."""
        self.now, self.looks = 1000.0, []
        watch = PullWatch(self, 7, "abc", story=1, upon=0, has_ci=has_ci, needs_ci=False, had_none=had_none, commented=lambda: False, told=lambda: None)  # type: ignore[arg-type]
        for second in range(400):
            self.now = 1000.0 + second
            self.seen = Pull(7, "u", head="abc", unsure=second < sure_after, checks=(Check("tests", "passed", "https://github.com/a/b/actions/runs/1/job/2"),) if second >= checks_after else ())
            if watch.judged():
                assert watch.verdict is not None
                self.assertEqual((watch.verdict.result, watch.verdict.no_ci), (PASSED, second < checks_after))
                return float(second)
        self.fail("nothing became of it")

    def test_the_first_one_of_a_run_waits_no_longer_than_it_has_to(self) -> None:
        self.assertEqual(self.judged_after(), 45.0)
        self.assertEqual(self.looks, [0.0, 20.0, 40.0, 45.0])

    def test_the_ones_after_it_do_not_wait_for_what_is_not_there(self) -> None:
        self.assertEqual(self.judged_after(had_none=True), 5.0)
        self.assertEqual(self.looks, [0.0, 5.0])

    def test_nothing_is_merged_before_github_knows_whether_it_can_be(self) -> None:
        self.assertEqual(self.judged_after(had_none=True, sure_after=12), 15.0)
        self.assertEqual(self.judged_after(had_none=True, sure_after=300), 45.0)  # then the merge itself shows it

    def test_where_there_is_ci_it_is_waited_for_as_before(self) -> None:
        self.assertEqual(self.judged_after(has_ci=True, had_none=True, checks_after=90), 100.0)
        self.assertEqual(self.judged_after(has_ci=True, had_none=True), 180.0)


if __name__ == "__main__":
    unittest.main()
