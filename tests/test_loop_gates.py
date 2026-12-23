"""What has to be true before the autonomous loop pushes: the step ended, the verify passed, another provider approved."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import Callable, Dict

from overseer.providers import ProviderResult

from tests.helpers import (
    Behaviour,
    Harness,
    REVIEW_ROLES,
    git,
    implement_then_approve,
    reply,
    reply_approved,
    reply_implemented,
    reply_rejected,
    result,
)


# behaviour(harness, provider, role, prompt_text, out_path) -> ProviderResult


def _with_review(review: Callable[[Harness, str, str, pathlib.Path], ProviderResult]) -> Behaviour:
    def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
        if role in REVIEW_ROLES:
            return review(h, provider, role, out)
        return reply_implemented(h, provider, role, out)

    return behaviour


class TestControl(unittest.TestCase):
    def test_verified_and_approved_commit_is_pushed(self) -> None:
        """The control case: with everything right, the commit gets to origin."""
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), implement_then_approve, verify_command="true")
            h.run()
            self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review")])
            self.assertEqual(h.origin_ref(), h.head())
            self.assertFalse(h.ov.loop_failed)


class TestPausedOrStoppedStepIsNotPushed(unittest.TestCase):

    def _assert_nothing_published(self, h: Harness, main_before: str, marker: pathlib.Path) -> None:
        self.assertEqual(h.origin_ref(), main_before, h.notices())
        self.assertEqual(h.review_calls(), [])
        self.assertFalse(marker.exists())

    def test_blocked_needs_context_and_pause_for_user_are_not_pushed(self) -> None:
        """Nor does it run the verify command or a review."""
        cases = {
            "BLOCKED": ("I am BLOCKED: need a product decision\n", "BLOCKED"),
            "NEEDS_CONTEXT": ("NEEDS_CONTEXT\n", "NEEDS_CONTEXT"),
            "PAUSE_FOR_USER": ("Half done.\nOVERSEER_NEXT: PAUSE_FOR_USER: need a decision\n", "DONE"),
        }
        for label, (text, status) in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                marker = pathlib.Path(td) / "verify_ran"

                def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path, text: str = text, status: str = status) -> ProviderResult:
                    if role in REVIEW_ROLES:
                        return reply_approved(provider, role, out)
                    (h.repo / "half.txt").write_text("half\n", encoding="utf-8")
                    out.write_text(text, encoding="utf-8")
                    return result(provider, role, out, status=status)

                h = Harness(pathlib.Path(td), behaviour, verify_command=f'touch "{marker}"')
                main_before = h.origin_ref()
                h.run(max_steps=2)
                self.assertEqual(h.calls, [("codex", "implement")])
                self._assert_nothing_published(h, main_before, marker)

    def test_stop_during_implementation_is_not_pushed(self) -> None:
        """Whether the agent is killed or ends at the same moment."""
        for worker_finishes in (False, True):
            with self.subTest(agent_ends=worker_finishes), tempfile.TemporaryDirectory() as td:
                marker = pathlib.Path(td) / "verify_ran"

                def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path, worker_finishes: bool = worker_finishes) -> ProviderResult:
                    if role in REVIEW_ROLES:
                        return reply_approved(provider, role, out)
                    (h.repo / "half.py").write_text("def broken(:\n", encoding="utf-8")
                    h.ov.handle_live_line("/stop")
                    if worker_finishes:
                        return reply(provider, role, out, "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n")
                    return result(provider, role, out, status="STEERED", code=-15, reason="interrupted by live user steer")

                h = Harness(pathlib.Path(td), behaviour, verify_command=f'touch "{marker}"')
                main_before = h.origin_ref()
                h.run(max_steps=3)
                self.assertEqual(h.calls, [("codex", "implement")])
                self._assert_nothing_published(h, main_before, marker)

    def test_stop_that_kills_the_fix_worker_is_not_pushed(self) -> None:
        with tempfile.TemporaryDirectory() as td:

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                if role == "implement_strong":
                    (h.repo / "partial_fix.txt").write_text("partial\n", encoding="utf-8")
                    h.ov.handle_live_line("/stop")
                    return result(provider, role, out, status="STEERED", code=-15, reason="interrupted by live user steer")
                return reply_implemented(h, provider, role, out)

            h = Harness(pathlib.Path(td), behaviour, verify_command="exit 1")
            main_before = h.origin_ref()
            h.run(max_steps=2)
            self.assertEqual(h.calls, [("codex", "implement"), ("codex", "implement_strong")])
            self.assertEqual(h.origin_ref(), main_before)
            self.assertTrue(h.ov.loop_failed)


class TestVerifyIsIndependentOfReview(unittest.TestCase):

    def test_verify_runs_and_blocks_the_push_with_review_off(self) -> None:
        """`cross_review` off in the configuration, or by the argument of the loop."""
        for label in ("config", "argument"):
            with self.subTest(review_off_by=label), tempfile.TemporaryDirectory() as td:
                marker = pathlib.Path(td) / "verify_ran"
                config: Dict[str, object] = {"verify_command": f'touch "{marker}"; exit 1'}
                if label == "config":
                    config["cross_review"] = False
                h = Harness(pathlib.Path(td), implement_then_approve, **config)
                main_before = h.origin_ref()
                if label == "config":
                    h.run()
                else:
                    h.ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False, auto_cross_review=False)
                self.assertTrue(marker.exists())
                self.assertEqual(h.review_calls(), [])
                self.assertEqual(h.origin_ref(), main_before)
                self.assertTrue(h.ov.loop_failed)

    def test_non_positive_max_consecutive_failures_still_runs_the_gates(self) -> None:
        """Once, with and without a review."""
        for value in (0, -1):
            for cross_review in (True, False):
                with self.subTest(max_consecutive_failures=value, cross_review=cross_review), tempfile.TemporaryDirectory() as td:
                    marker = pathlib.Path(td) / "verify_ran"
                    h = Harness(
                        pathlib.Path(td),
                        implement_then_approve,
                        verify_command=f'touch "{marker}"; exit 1',
                        cross_review=cross_review,
                        max_consecutive_failures=value,
                    )
                    main_before = h.origin_ref()
                    h.run()
                    self.assertTrue(marker.exists())
                    self.assertEqual(h.origin_ref(), main_before)

    def test_zero_rounds_still_require_review_approval(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(
                pathlib.Path(td),
                _with_review(lambda _h, p, r, o: reply_rejected(p, r, o)),
                verify_command="true",
                max_consecutive_failures=0,
            )
            main_before = h.origin_ref()
            h.run()
            self.assertEqual(h.review_calls(), [("antigravity", "review")])
            self.assertEqual(h.origin_ref(), main_before)


class TestReviewFailsClosed(unittest.TestCase):
    """Only the explicit approval of a review that ended allows a push."""

    def _assert_never_pushes(self, cases: Dict[str, Callable[[Harness, str, str, pathlib.Path], ProviderResult]]) -> None:
        for label, review in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), _with_review(review), verify_command="true")
                main_before = h.origin_ref()
                h.run()
                self.assertTrue(h.review_calls())
                self.assertEqual(h.origin_ref(), main_before, h.notices())
                self.assertTrue(h.ov.loop_failed)

    def test_review_turn_that_does_not_complete_never_pushes(self) -> None:
        """Even when the output that it left has an approval line."""

        def crash_with_approval(_h: Harness, p: str, r: str, o: pathlib.Path) -> ProviderResult:
            o.write_text("OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result(p, r, o, status="CRASH", code=1, reason="boom")

        def timeout_with_approval(_h: Harness, p: str, r: str, o: pathlib.Path) -> ProviderResult:
            o.write_text("OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result(p, r, o, status="TIMEOUT", code=-9, reason="execution timed out")

        def blocked_with_approval(_h: Harness, p: str, r: str, o: pathlib.Path) -> ProviderResult:
            o.write_text("OVERSEER_REVIEW: APPROVED\nSTATUS: BLOCKED\n", encoding="utf-8")
            return result(p, r, o, status="BLOCKED")

        self._assert_never_pushes(
            {
                "crash without output": lambda _h, p, r, o: result(p, r, o, status="CRASH", code=1, reason="boom"),
                "crash with an approval line": crash_with_approval,
                "timeout with an approval line": timeout_with_approval,
                "blocked with an approval line": blocked_with_approval,
                "approval followed by PAUSE_FOR_USER": lambda _h, p, r, o: reply(
                    p, r, o, "OVERSEER_REVIEW: APPROVED\nOVERSEER_NEXT: PAUSE_FOR_USER: a human must check prod\n"
                ),
                "authentication error": lambda _h, p, r, o: result(p, r, o, status="AUTH_ERROR", code=1, reason="not logged in"),
            }
        )

    def test_completed_review_without_explicit_approval_never_pushes(self) -> None:
        """An empty answer, a rejection in other words, an approval with a condition on its line, both lines,
        or a verdict quoted inside a sentence."""
        self._assert_never_pushes(
            {
                "empty answer": lambda _h, p, r, o: reply(p, r, o, ""),
                "no output file": lambda _h, p, r, o: result(p, r, o),
                "NOT APPROVED in prose": lambda _h, p, r, o: reply(
                    p, r, o, "Verdict: NOT APPROVED. Reject this commit. Critical: SQL injection\n"
                ),
                "Changes requested": lambda _h, p, r, o: reply(p, r, o, "Changes requested. Critical: breaks the build\n"),
                "APPROVED with a condition on the same line": lambda _h, p, r, o: reply(
                    p, r, o, "OVERSEER_REVIEW: APPROVED with required changes\n"
                ),
                "both lines": lambda _h, p, r, o: reply(p, r, o, "OVERSEER_REVIEW: APPROVED\nOVERSEER_REVIEW: REJECTED\n"),
                "verdict inside a sentence": lambda _h, p, r, o: reply(
                    p, r, o, "I would write OVERSEER_REVIEW: APPROVED if there were tests.\n"
                ),
            }
        )


class TestReviewerFailoverSkipsImplementer(unittest.TestCase):
    """The implementer never reviews, not even in a failover."""

    @staticmethod
    def _first_reviewer_limited(status: str) -> Behaviour:
        seen = {"review": 0}

        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                seen["review"] += 1
                if seen["review"] == 1:
                    return result(provider, role, out, status=status, code=1, reason="limit")
                return reply_approved(provider, role, out)
            return reply_implemented(h, provider, role, out)

        return behaviour

    def test_failover_goes_to_the_third_provider_never_the_implementer(self) -> None:
        """With three providers and a RATE_LIMIT or an AUTH_ERROR of the chosen reviewer, with or without
        codex pinned by /switch."""
        for status in ("RATE_LIMIT", "AUTH_ERROR"):
            for pinned in ("", "codex"):
                with self.subTest(status=status, pinned=pinned), tempfile.TemporaryDirectory() as td:
                    h = Harness(pathlib.Path(td), self._first_reviewer_limited(status), claude_5h=20.0, verify_command="true")
                    if pinned:
                        h.ov.session.set_pinned_provider(pinned)
                    h.run()
                    reviewers = [c[0] for c in h.review_calls()]
                    self.assertEqual(len(reviewers), 2, f"turns: {h.calls}")
                    self.assertNotIn("codex", reviewers)
                    self.assertEqual(h.origin_ref(), h.head())

    def test_failover_with_only_the_implementer_left_pauses(self) -> None:
        for pinned in ("", "codex"):
            with self.subTest(pinned=pinned), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), self._first_reviewer_limited("RATE_LIMIT"), verify_command="true")
                if pinned:
                    h.ov.session.set_pinned_provider(pinned)
                main_before = h.origin_ref()
                h.run()
                self.assertEqual(h.review_calls(), [("antigravity", "review")])
                self.assertEqual(h.origin_ref(), main_before)
                self.assertTrue(h.ov.loop_failed)


class TestAutoCommitOffAndDetachedHead(unittest.TestCase):

    def test_auto_commit_off_reviews_the_working_tree_and_never_pushes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), implement_then_approve, verify_command="true", auto_commit=False)
            main_before = h.origin_ref()
            head_before = h.head()
            h.run()
            self.assertEqual(h.review_calls(), [("antigravity", "review")])
            instruction = h.review_prompts()[0].split("## Current instruction", 1)[-1]
            self.assertRegex(instruction, r"(?i)working tree|uncommitted|git diff")
            self.assertEqual(h.head(), head_before)
            self.assertIn("feature.txt", git(h.repo, "status", "--short"))
            self.assertEqual(h.origin_ref(), main_before)

    def test_detached_head_is_never_pushed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), implement_then_approve, verify_command="true")
            git(h.repo, "checkout", "-q", "--detach")
            refs_before = git(h.origin, "for-each-ref")
            head_before = h.head()
            h.run()
            self.assertEqual(h.review_calls(), [("antigravity", "review")])
            self.assertNotEqual(h.head(), head_before)
            self.assertEqual(git(h.origin, "for-each-ref"), refs_before)


class TestSingleProvider(unittest.TestCase):

    def test_single_eligible_provider_pauses_at_review_with_a_reason(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), implement_then_approve, verify_command="true", agy=(95.0, 75.0))
            main_before = h.origin_ref()
            h.run(max_steps=3)
            self.assertEqual(h.calls, [("codex", "implement")])
            self.assertEqual(h.origin_ref(), main_before)
            self.assertTrue(h.ov.loop_failed)
            self.assertRegex(h.notices(), r"paused: .*cross-review.*codex")

    def test_single_provider_with_review_off_still_needs_a_green_verify(self) -> None:
        for command, pushed in (("true", True), ("exit 1", False)):
            with self.subTest(verify_command=command), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), implement_then_approve, verify_command=command, cross_review=False, agy=(95.0, 75.0))
                main_before = h.origin_ref()
                h.run()
                self.assertEqual(h.review_calls(), [])
                self.assertEqual(h.origin_ref() != main_before, pushed, h.notices())


if __name__ == "__main__":
    unittest.main()
