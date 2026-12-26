"""Nobody reviews their own work while another provider can, whatever the quotas, the pins and the failovers do."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer.providers import ProviderResult

from tests.helpers import Harness, REVIEW_ROLES, reply, reply_approved, reply_implemented, reply_rejected, result, write_codex_quota


# behaviour(harness, provider, role, prompt_text, out_path) -> ProviderResult


class TestFixTurnDoesNotLaunderAuthorship(unittest.TestCase):

    def _assert_never_reviews(self, h: Harness, author: str) -> None:
        own_reviews = [c for c in h.review_calls() if c[0] == author]
        self.assertEqual(
            own_reviews,
            [],
            f"`{author}` wrote the commit of the step and got a review turn on it.\n"
            f"turns: {h.calls}\n" + h.notices(),
        )

    def test_quota_drift_does_not_let_the_implementer_approve_its_own_rejected_commit(self) -> None:
        """codex implements and uses up its 5h window; antigravity rejects, gets the fix turn and changes
        nothing; the window of codex starts again before the second review."""
        with tempfile.TemporaryDirectory() as td:
            turns = {"review": 0, "implement": 0}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    turns["review"] += 1
                    return reply_rejected(provider, role, out) if turns["review"] == 1 else reply_approved(provider, role, out)
                turns["implement"] += 1
                if turns["implement"] == 1:
                    write_codex_quota(h.home, 99.0, 20.0)
                    return reply_implemented(h, provider, role, out)
                write_codex_quota(h.home, 1.0, 20.0)
                return reply(provider, role, out, "Nothing to change.\nOVERSEER_NEXT: DONE\n")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true", agy=(10.0, 30.0))
            h.run()
            self.assertEqual(h.calls[0], ("codex", "implement"))
            self.assertEqual(h.calls[2], ("antigravity", "implement"))
            self._assert_never_reviews(h, "codex")

    def test_visual_step_fixed_by_another_provider_is_reviewed_by_its_author_when_nobody_else_is_left(self) -> None:
        """antigravity implements a visual step, the verify fails, and the fix goes to codex, which the user
        pinned. Both wrote, so the one that did not write last reviews, and the screen says it."""
        with tempfile.TemporaryDirectory() as td:

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                if role == "implement_strong":  # the fix after the verify
                    (h.repo / "ok.flag").write_text("ok\n", encoding="utf-8")
                    return reply(provider, role, out, "Suggested commit: fix: make verify pass\nOVERSEER_NEXT: DONE\n")
                return reply_implemented(h, provider, role, out, name="page.css")

            h = Harness(pathlib.Path(td), behaviour, verify_command="test -f ok.flag")
            h.ov.session.set_pinned_role("visual")  # the goal never makes the step a visual one; the user does
            h.ov.session.set_pinned_provider("codex")
            h.run("Polish the layout of the settings page")
            self.assertEqual(h.calls[0][0], "antigravity")
            self.assertEqual(h.calls[1], ("codex", "implement_strong"))
            self.assertEqual(h.review_calls(), [("antigravity", "review")], h.notices())
            self.assertIn("Approved by Antigravity, which wrote part of it", h.notices())

    def test_pinning_another_provider_mid_step_does_not_let_the_implementer_re_review(self) -> None:
        """The user pins antigravity during the review; it gets the fix turn and changes nothing."""
        with tempfile.TemporaryDirectory() as td:
            turns = {"review": 0, "implement": 0}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    turns["review"] += 1
                    if turns["review"] == 1:
                        h.ov.handle_live_line("/switch antigravity")
                        return reply_rejected(provider, role, out)
                    return reply_approved(provider, role, out)
                turns["implement"] += 1
                if turns["implement"] == 1:
                    return reply_implemented(h, provider, role, out)
                return reply(provider, role, out, "Nothing to change.\nOVERSEER_NEXT: DONE\n")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            h.run()
            self.assertEqual(h.calls[0], ("codex", "implement"))
            self._assert_never_reviews(h, "codex")


class TestCoAuthorByFailover(unittest.TestCase):

    def test_provider_that_started_the_step_before_failing_over_reviews_it_when_nobody_else_is_left(self) -> None:
        """codex begins the step, leaves work in the tree and hits its limit; antigravity ends it, and codex
        is available again when the review begins. Both wrote, so the one that did not write last reviews, and
        the screen says it."""
        with tempfile.TemporaryDirectory() as td:

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                if provider == "codex":
                    (h.repo / "codex_wip.txt").write_text("partial work by codex\n", encoding="utf-8")
                    return result(provider, role, out, status="RATE_LIMIT", code=1, reason="usage limit reached")
                h.clock += 600  # the second implementer takes 10 minutes; the cooldown lasts 1 minute
                return reply_implemented(h, provider, role, out, name="finish.txt")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true", rate_limit_cooldown_seconds=60.0)
            h.run()
            self.assertEqual(
                h.calls[:2],
                [("codex", "implement"), ("antigravity", "implement")],
            )
            self.assertEqual(h.review_calls(), [("codex", "review")], h.notices())
            self.assertIn("Approved by Codex, which wrote part of it", h.notices())


if __name__ == "__main__":
    unittest.main()
