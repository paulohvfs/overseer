"""The fix turns of the autonomous loop: after a failed verify and after a rejection."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer.providers import ProviderResult

from tests.helpers import Harness, REVIEW_ROLES, git, reply, reply_approved, reply_implemented, reply_rejected, result


# behaviour(harness, provider, role, prompt_text, out_path) -> ProviderResult


class TestFirstReviewAfterVerifyFix(unittest.TestCase):
    """Failed verifies and rejected reviews share one count of rounds."""

    def test_first_review_of_a_step_is_a_full_review_even_after_a_verify_fix(self) -> None:
        """The role is `review`, not the shorter `re_review`."""
        with tempfile.TemporaryDirectory() as td:

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                if role == "implement_strong":  # the fix after the verify
                    (h.repo / "ok.flag").write_text("ok\n", encoding="utf-8")
                return reply_implemented(h, provider, role, out)

            h = Harness(pathlib.Path(td), behaviour, verify_command="test -f ok.flag")
            h.run()
            reviews = h.review_calls()
            self.assertTrue(reviews, h.notices())
            self.assertEqual(
                reviews[0][1],
                "review",
                f"turns: {h.calls}",
            )


class TestFixTurnThatDidNotFinish(unittest.TestCase):
    """Half a fix is neither committed nor judged, and what the agent asks reaches the user."""

    def _run(self, *, blocked: bool, verify: str) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return (reply_approved if h.review_calls()[1:] else reply_rejected)(provider, role, out)
                if len(h.calls) == 1:
                    return reply_implemented(h, provider, role, out)
                (h.repo / "half.txt").write_text("half a fix\n", encoding="utf-8")
                if blocked:
                    out.write_text("STATUS: BLOCKED - which database?\n", encoding="utf-8")
                    return result(provider, role, out, "BLOCKED", reason="which database?")
                return reply(provider, role, out, "OVERSEER_NEXT: PAUSE_FOR_USER: which database?\n")

            # The verify command can pass from the second time on, so that only the pause stops the step.
            h = Harness(root, behaviour, verify_command=f"echo x >> '{root}/verified'; {verify}")
            base = h.head()
            h.run()
            self.assertEqual(git(h.repo, "rev-list", "--count", f"{base}..HEAD"), "1")
            self.assertEqual(git(h.repo, "status", "--porcelain"), "?? half.txt")
            self.assertEqual((root / "verified").read_text(encoding="utf-8"), "x\n")
            self.assertEqual(len(h.review_calls()), 0 if "test" in verify else 1)
            self.assertEqual(h.origin_ref(), base)
            self.assertTrue(h.ov.loop_failed)
            self.assertIn("which database?", h.notices())

    def test_after_a_rejection(self) -> None:
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                self._run(blocked=blocked, verify="true")

    def test_after_a_failed_verify(self) -> None:
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                self._run(blocked=blocked, verify="test -f half.txt")


class TestLoopContinuesAfterFixRound(unittest.TestCase):

    def test_step_that_needed_a_fix_round_still_continues_to_the_next_step(self) -> None:
        """A fix turn is not asked for a control line, and this agent only writes one when the prompt asks for
        it."""
        with tempfile.TemporaryDirectory() as td:
            turns = {"review": 0, "implement": 0}

            def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    turns["review"] += 1
                    return reply_rejected(provider, role, out) if turns["review"] == 1 else reply_approved(provider, role, out)
                turns["implement"] += 1
                (h.repo / f"part{turns['implement']}.txt").write_text("x\n", encoding="utf-8")
                instruction = prompt.split("## Current instruction", 1)[-1]
                asked_for_signal = "## Autonomous loop mode" in prompt or "OVERSEER_NEXT" in instruction
                signal = ""
                if asked_for_signal:
                    signal = "OVERSEER_NEXT: CONTINUE\n" if turns["implement"] <= 2 else "OVERSEER_NEXT: DONE\n"
                return reply(provider, role, out, f"Suggested commit: feat: part {turns['implement']}\n{signal}")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            h.run(max_steps=3)
            self.assertGreaterEqual(turns["review"], 2, "turns: " + repr(h.calls))
            self.assertEqual(h.origin_ref(), h.head(), h.notices())
            self.assertGreaterEqual(
                turns["implement"],
                3,
                "the loop stopped after the fix round.\n"
                f"turns: {h.calls}\n" + h.notices(),
            )


if __name__ == "__main__":
    unittest.main()
