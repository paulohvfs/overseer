"""How the control line and the review verdict are read, and what a fix round does with them."""

from __future__ import annotations

import unittest
from typing import Optional

from overseer.orchestrator import parse_control_signal, parse_review_verdict
from overseer.ui import format_response_block
from tests.helpers import LoopHarness, git
from tests.test_tree_tracking import TrackingCase

CONTINUE = "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"


class TestControlLine(unittest.TestCase):
    def test_note_after_the_signal_is_accepted_behind_punctuation(self) -> None:
        cases = {
            "OVERSEER_NEXT: DONE (goal completed)": "DONE",
            "- `OVERSEER_NEXT: CONTINUE` (more steps remain)": "CONTINUE",
            "OVERSEER_NEXT: CONTINUE - next is the parser": "CONTINUE",
            "OVERSEER_NEXT: DONE — all tasks finished.": "DONE",
            "OVERSEER_NEXT: DONE: all tasks finished": "DONE",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_control_signal(text)[0], expected)

    def test_markdown_around_the_label_or_the_token_is_accepted(self) -> None:
        for text in ("**OVERSEER_NEXT:** DONE", "**OVERSEER_NEXT**: DONE", "_OVERSEER_NEXT: DONE_", "OVERSEER_NEXT: `DONE`\r\n"):
            with self.subTest(text=text):
                self.assertEqual(parse_control_signal(text), ("DONE", ""))

    def test_sentence_that_starts_like_a_signal_is_not_one(self) -> None:
        for text in ("OVERSEER_NEXT: DONE when the tests pass", "OVERSEER_NEXT: CONTINUE or DONE", "OVERSEER_NEXT: DONEISH"):
            with self.subTest(text=text):
                self.assertEqual(parse_control_signal(text), ("", ""))

    def test_pause_keeps_its_reason_whatever_the_separator(self) -> None:
        for text in (
            "OVERSEER_NEXT: PAUSE_FOR_USER: need the API key",
            "OVERSEER_NEXT: PAUSE_FOR_USER need the API key",
            "**OVERSEER_NEXT: PAUSE_FOR_USER** - need the API key.",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_control_signal(text), ("PAUSE_FOR_USER", "need the API key"))

    def test_last_signal_wins(self) -> None:
        self.assertEqual(parse_control_signal("OVERSEER_NEXT: CONTINUE\nall done now\nOVERSEER_NEXT: DONE\n")[0], "DONE")


    def test_line_is_left_out_of_the_screen_exactly_when_it_is_a_signal(self) -> None:
        for line in (
            "OVERSEER_NEXT: DONE",
            "**OVERSEER_NEXT:** DONE",
            "- `OVERSEER_NEXT: CONTINUE` (more steps remain)",
            "> _overseer_next: continue_",
            "### OVERSEER_NEXT: PAUSE_FOR_USER: need the API key",
            "OVERSEER_NEXT: DONE when the tests pass",
            "The reply ends with OVERSEER_NEXT: DONE",
        ):
            with self.subTest(line=line):
                shown = format_response_block("codex", f"Before.\n{line}\nAfter.", color=False)
                self.assertEqual("OVERSEER_NEXT" not in shown.upper(), bool(parse_control_signal(line)[0]), shown)
                self.assertIn("Before.", shown)
                self.assertIn("After.", shown)


    def test_what_is_for_the_stories_is_not_shown(self) -> None:
        shown = format_response_block("codex", "Before.\n- `OVERSEER_IDEA: Paint it`\nOVERSEER_DONE_WHEN: it rings\nIt writes OVERSEER_IDEA: in its answer.", color=False)
        self.assertEqual(shown.splitlines(), ["  ┃ Before.", "  ┃ It writes OVERSEER_IDEA: in its answer."])


class TestVerdict(unittest.TestCase):
    def test_closing_line_with_markdown_is_an_approval(self) -> None:
        for line in (
            "OVERSEER_REVIEW: APPROVED",
            "**OVERSEER_REVIEW:** APPROVED",
            "**OVERSEER_REVIEW**: `APPROVED`",
            "__OVERSEER_REVIEW: APPROVED__",
            "## OVERSEER_REVIEW: APPROVED.",
        ):
            with self.subTest(line=line):
                self.assertEqual(parse_review_verdict(f"```\ncode\n```\nSpec ok.\n\n{line}\r\n\n"), "APPROVED")

    def test_approval_that_may_be_quoted_or_qualified_is_not_a_verdict(self) -> None:
        for text in (
            "OVERSEER_REVIEW: APPROVED\nThat is what the report says. Not approved.",
            "Not approved. The report ends with:\n> OVERSEER_REVIEW: APPROVED",
            "Not approved. The report says:\n- OVERSEER_REVIEW: APPROVED",
            "The commit removes:\n-OVERSEER_REVIEW: APPROVED",
            "The commit adds:\n+OVERSEER_REVIEW: APPROVED",
            "The file has:\n\n    OVERSEER_REVIEW: APPROVED",
            "Cut short:\n```diff\n+x = 1\nOVERSEER_REVIEW: APPROVED",
            "Cut short:\n````\n```\nx\n```\nOVERSEER_REVIEW: APPROVED",
            "OVERSEER_REVIEW: APPROVED (after the SQL injection is fixed)",
            "OVERSEER_REVIEW: NOT APPROVED",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_review_verdict(text), "")

    def test_rejection_line_wins_over_a_closing_approval(self) -> None:
        for line in ("OVERSEER_REVIEW: REJECTED", "> **OVERSEER_REVIEW:** REJECTED", "OVERSEER_REVIEW: REJECTED (2 critical issues)"):
            with self.subTest(line=line):
                self.assertEqual(parse_review_verdict(f"{line}\nOnce fixed:\nOVERSEER_REVIEW: APPROVED\n"), "REJECTED")


class TestFixRound(TrackingCase):
    def write(self, h: LoopHarness, n: int) -> None:
        (h.repo / "feature.txt").write_text(f"v{n}\n", encoding="utf-8")

    def test_signal_of_the_fix_turn_does_not_replace_the_one_of_the_step(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            self.write(h, n)
            return CONTINUE if n == 1 else None  # the fix, turn 2, says DONE

        h = self.loop(turn, review=lambda _h, n: "Bug.\nOVERSEER_REVIEW: REJECTED\n" if n == 1 else None)
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self.assertEqual(h.impl_turns(), 3)
        self.assertEqual([o.control_signal for o in outcomes], ["CONTINUE", "DONE"])

    def test_rejection_with_a_note_on_its_line_still_gets_a_fix_round(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            return self.write(h, n)

        h = self.loop(turn, review=lambda _h, n: "Bug.\nOVERSEER_REVIEW: REJECTED (1 critical)\n" if n == 1 else None)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual((h.impl_turns(), h.review_turns()), (2, 2))
        self.assertFalse(h.ov.loop_failed)

    def test_verify_failures_are_not_counted_as_rejections(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            self.write(h, n)
            if n == 2:
                (h.repo / "ok.flag").write_text("ok\n", encoding="utf-8")
            return None

        h = self.loop(
            turn,
            review=lambda _h, _n: "Bug.\nOVERSEER_REVIEW: REJECTED\n",
            verify_command="test -f ok.flag",
            max_consecutive_failures=2,
        )
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("Sent back by Antigravity, so the run stops here", h.out.getvalue())

    def test_pause_without_the_colon_is_not_finished_work(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            self.write(h, n)
            return "Half done.\nOVERSEER_NEXT: PAUSE_FOR_USER which database?\n"

        h = self.loop(turn)
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertEqual((h.impl_turns(), h.review_turns()), (1, 0))
        self.assertIn("Paused: which database?", h.out.getvalue())


if __name__ == "__main__":
    unittest.main()
