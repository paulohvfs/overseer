"""An agent whose program ends without an answer, such as after a bad update: who goes on, and what a night still gets done."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import Any, Set

from overseer.orchestrator import BROKEN_SECONDS
from overseer.providers import ProviderResult

from .helpers import REVIEW_ROLES, Harness, implement_then_approve, reply_approved, result, wait_for
from .test_hands import HandCase
from .test_story_run import StoryCase, a_plan


def broken(provider: str, role: str, out: pathlib.Path) -> ProviderResult:
    return result(provider, role, out, status="CRASH", code=1, reason="its program ended with code 1")


class TestATurn(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.broken: Set[str] = set()

    def harness(self, **settings: Any) -> Harness:
        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if provider in self.broken:
                if role not in REVIEW_ROLES:
                    (h.repo / "half.txt").write_text("half\n", encoding="utf-8")
                return broken(provider, role, out)
            return implement_then_approve(h, provider, role, prompt, out)

        return Harness(self.root, turn, **settings)

    def test_another_agent_takes_the_turn_over(self) -> None:
        self.broken = {"codex"}
        h = self.harness(claude_5h=60.0)
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("claude", "implement"), ("antigravity", "review")])
        self.assertFalse(h.ov.loop_failed)
        self.assertIn("Codex failed: its program ended with code 1. Claude takes over", h.notices())
        self.assertIn("Previous provider (`codex`) stopped due to: its program ended with code 1.", h.prompts[1][2])

    def test_it_goes_last_for_a_while(self) -> None:
        self.broken = {"codex"}
        h = self.harness()
        h.run()
        self.broken = set()
        del h.calls[:]
        h.run()
        self.assertEqual(h.calls[0], ("antigravity", "implement"))
        h.clock += BROKEN_SECONDS + 1
        del h.calls[:]
        h.run()
        self.assertEqual(h.calls[0], ("codex", "implement"))

    def test_an_answer_makes_up_for_it(self) -> None:
        self.broken = {"codex"}
        h = self.harness()
        h.run()
        self.broken = {"antigravity"}
        del h.calls[:]
        h.run()  # nobody else is left, so it is tried again
        self.assertEqual([who for who, role in h.calls if role == "implement"], ["antigravity"])
        h.run()
        h.run()
        self.assertEqual([who for who, role in h.calls if role == "implement"][1:], ["codex", "codex"])

    def test_another_one_reviews_but_not_the_one_that_wrote_it(self) -> None:
        self.broken = {"claude"}
        h = self.harness(claude_5h=60.0)
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("claude", "review"), ("antigravity", "review")])
        self.assertFalse(h.ov.loop_failed)

    def test_nobody_reviews_its_own_work_because_of_it(self) -> None:
        self.broken = {"antigravity"}
        h = self.harness()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review")])
        self.assertTrue(h.ov.loop_failed)


class TestStories(StoryCase):
    breaks: Set[str] = {"codex"}

    def turn(self, h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
        if provider in self.breaks:
            return broken(provider, role, out)
        return reply_approved(provider, role, out) if role in REVIEW_ROLES and self.breaks else super().turn(h, provider, role, prompt, out)

    def test_a_night_with_a_broken_agent(self) -> None:
        titles = ["Light the pier", "Ring the bell", "Paint the lamp"]
        self.plans = [a_plan(*titles)]
        write = self.h.home / ".claude" / "usage.json"
        write.write_text(write.read_text(encoding="utf-8").replace("95.0", "60.0"), encoding="utf-8")
        self.go(always=True)
        self.assertEqual(self.status(), dict.fromkeys(titles, "done"), self.h.notices())
        self.assertEqual(sum(who == "codex" for who, _ in self.h.calls), 1)

    def test_a_story_says_what_went_wrong(self) -> None:
        self.breaks = set()
        self.plans = [a_plan("Light the pier")]
        self.go()
        self.book.approve()
        self.breaks = {"codex", "antigravity"}
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting"}, 60.0), self.h.notices())
        self.assertIn("its program ended with code 1", self.book.read()["stories"][0]["why"])
        self.assertNotIn("in a row", self.book.read()["stories"][0]["why"])


class TestThePlan(StoryCase):
    fails = 0

    def turn(self, h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
        if role == "plan" and "### The epics to write" not in prompt and self.fails:
            self.fails -= 1
            return broken(provider, role, out)
        return super().turn(h, provider, role, prompt, out)

    def test_it_is_asked_for_once_more(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.fails = 2  # both agents
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "proposed"})
        self.assertIn("so it is asked for once more", self.h.notices())

    def test_a_nonstop_run_rests_and_tries_again(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.fails = 3
        thread = self.in_background()
        self.assertTrue(wait_for(lambda: self.phase() == "waiting", 60.0), self.h.notices())
        self.assertIn("The epic was not divided into stories: Codex: its program ended with code 1. Next try at", self.h.notices())
        self.assertFalse(self.h.ov.loop_failed)
        self.h.ov.handle_live_line("/resume")
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done"}, 60.0), self.h.notices())
        self.assertTrue(thread.is_alive() or not self.h.ov.loop_failed)

    def test_a_plan_that_cannot_be_used_does_not_end_it_either(self) -> None:
        self.plans = ["No", "Still no", a_plan("Light the pier")]
        self.in_background()
        self.assertTrue(wait_for(lambda: "The plan could not be used" in self.h.notices() and self.phase() == "waiting", 60.0), self.h.notices())
        self.h.ov.handle_live_line("/resume")
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done"}, 60.0), self.h.notices())

    def test_without_nonstop_it_ends(self) -> None:
        self.fails = 3
        self.go()
        self.assertTrue(self.h.ov.loop_failed)
        self.assertIn("The epic was not divided into stories: Codex: its program ended with code 1", self.h.notices())


TITLES = [f"Row number {n}" for n in range(1, 7)]


class TestTheRest(StoryCase):
    """After three stories that nobody can finish something is wrong with more than these. A question is no such thing."""

    def go_on(self) -> None:
        self.book.choose(deliver="pr", merge="overseer")  # so that one that is not finished has a place of its own
        self.plans = [a_plan(*TITLES)]
        self.in_background()

    def waiting(self) -> int:
        return sum(status == "waiting" for status in self.status().values())

    def test_questions_do_not_stop_it(self) -> None:
        self.answers = {title: ["only:OVERSEER_NEXT: PAUSE_FOR_USER: which color?"] * 2 for title in TITLES[:4]}
        self.go_on()
        self.assertTrue(wait_for(lambda: self.status().get(TITLES[-1]) == "done", 90.0), self.h.notices())
        self.assertEqual(self.waiting(), 4)
        self.assertNotIn("in a row", self.h.notices())

    def test_failures_do(self) -> None:
        self.verdicts = ["REJECTED"] * 40
        self.go_on()
        self.assertTrue(wait_for(lambda: "3 stories in a row could not be finished. Next try at" in self.h.notices(), 90.0), self.h.notices())
        self.assertEqual(self.waiting(), 3)


class TestTheRestWithTwo(HandCase):
    def test_no_more_are_given_out(self) -> None:
        self.plans = [a_plan(*TITLES)]
        self.verdicts = ["REJECTED"] * 40
        self.in_background()
        self.assertTrue(wait_for(lambda: "3 stories in a row could not be finished. Next try at" in self.h.notices(), 90.0), self.h.notices())
        waiting = [title for title, status in self.status().items() if status == "waiting"]
        self.assertIn(len(waiting), (3, 4))  # the other one was at work already
        self.assertEqual(self.phase(), "waiting")

    def test_questions_do_not_stop_them(self) -> None:
        self.plans = [a_plan(*TITLES)]
        self.answers = {title: ["only:OVERSEER_NEXT: PAUSE_FOR_USER: which color?"] * 2 for title in TITLES[:4]}
        self.in_background()
        self.assertTrue(wait_for(lambda: all(self.status().get(title) == "done" for title in TITLES[4:]), 90.0), self.h.notices())
        self.assertNotIn("in a row", self.h.notices())
