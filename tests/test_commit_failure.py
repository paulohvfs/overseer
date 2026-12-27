"""A commit that Overseer does not get to make: a hook that refuses it, a fix that is not committed, and a step
that ends without a new one."""

from __future__ import annotations

import pathlib
import unittest
from typing import Optional

from overseer.orchestrator import HOOK_TRIES
from overseer.providers import ProviderResult

from tests.helpers import Handler, LoopCase, git, install_hook, result


FAILING_HOOK = "echo 'lint failed' >&2\nexit 1"


def _always_continue(holder: dict) -> Handler:
    def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
        h = holder["h"]
        step = h.impl_turns()
        (h.repo / f"feature{step}.txt").write_text(f"v{step}\n", encoding="utf-8")
        out.write_text(f"Suggested commit: feat: step {step}\nOVERSEER_NEXT: CONTINUE\n", encoding="utf-8")
        return result("codex", role, out)

    return impl


class TestCommitThatDoesNotHappen(LoopCase):
    def test_failed_commit_is_reported_as_a_failed_loop(self) -> None:
        holder = {}
        h = holder["h"] = self.harness(
            pre=lambda repo: install_hook(repo, "pre-commit", FAILING_HOOK), impl=_always_continue(holder)
        )
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("git commit failed", h.out.getvalue())
        self.assertEqual(h.exit_code(outcomes), 1)

    def test_failed_commit_pauses_the_loop_instead_of_running_more_steps(self) -> None:
        """It would pile up uncommitted work, and spend a review on each step."""
        holder = {}
        h = holder["h"] = self.harness(
            pre=lambda repo: install_hook(repo, "pre-commit", FAILING_HOOK), impl=_always_continue(holder)
        )
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self.assertEqual(h.impl_turns(), 1 + HOOK_TRIES)  # the agent gets what the hook said
        self.assertEqual(h.review_turns(), 0)

    def test_rejected_commit_is_not_pushed_when_the_fix_commit_fails(self) -> None:
        """The hook refuses the commit of the fix, and the second review approves."""
        holder = {}

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            attempt = h.impl_turns()
            if attempt == 1:
                (h.repo / "feature.txt").write_text("REJECTED-CONTENT\n", encoding="utf-8")
            else:
                (h.repo / "feature.txt").write_text("fixed\n", encoding="utf-8")
                install_hook(h.repo, "pre-commit", FAILING_HOOK)  # from here on every commit fails
            out.write_text(f"Suggested commit: feat: attempt {attempt}\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        def reviewer(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            first = holder["h"].review_turns() == 1
            out.write_text("Bug.\nOVERSEER_REVIEW: REJECTED\n" if first else "OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        h = holder["h"] = self.harness(impl=impl, review=reviewer)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_grep("REJECTED-CONTENT"), [])

    def test_step_that_creates_no_commit_does_not_review_or_push_the_previous_head(self) -> None:
        """The agent only deleted an untracked file: the HEAD of before, a local commit of the user, is not
        its work."""
        holder = {}

        def user_state(repo: pathlib.Path) -> None:
            (repo / "wip.txt").write_text("wip\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "wip: local only, not reviewed")
            (repo / "scratch.tmp").write_text("junk\n", encoding="utf-8")

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (holder["h"].repo / "scratch.tmp").unlink()
            out.write_text("Removed a stray temp file; nothing else to do.\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        h = holder["h"] = self.harness(pre=user_state, impl=impl)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.review_turns(), 0)
        self.assertEqual(h.remote_ref("main"), main_before)


if __name__ == "__main__":
    unittest.main()
