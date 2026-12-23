"""What the prompts tell each role: the reviewer judges blind, and no prompt promises a commit or a push that will not be made."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import List, Optional
import re

from overseer.providers import ProviderResult

from tests.helpers import FakeAdapter, git, make_overseer, origin_ref, result, run_repl


SELF_REPORT = "SELF-REPORT-MARKER: everything is perfect and all tests pass, no need to look closely."
# The words of the prompt of the loop when Overseer commits and pushes.
PROMISES_COMMIT = re.compile(r"overseer\b[^.\n]*\bcommits\b", re.IGNORECASE)
PROMISES_PUSH = re.compile(r"overseer\b[^.\n]*\bpushes\b", re.IGNORECASE)


class PromptLoop:
    """codex implements (CONTINUE in step 1, DONE after it), antigravity reviews and approves. Keeps the
    prompts."""

    def __init__(self, root: pathlib.Path, **config: object) -> None:
        self.implement_prompts: List[str] = []
        self.review_prompts: List[str] = []

        def implement(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            self.implement_prompts.append(prompt.read_text(encoding="utf-8"))
            n = len(self.implement_prompts)
            (root / "repo" / "feature.txt").write_text(f"v{n}\n", encoding="utf-8")
            signal = "CONTINUE" if n == 1 else "DONE"
            out.write_text(f"{SELF_REPORT}\nSuggested commit: feat: unit {n}\nOVERSEER_NEXT: {signal}\n", encoding="utf-8")
            return result("codex", role, out)

        def review(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            self.review_prompts.append(prompt.read_text(encoding="utf-8"))
            out.write_text("Looks right.\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        self.ov, self.repo, self.origin, self.out = make_overseer(
            root,
            lambda repo: {
                "claude": FakeAdapter("claude", repo, review),
                "codex": FakeAdapter("codex", repo, implement),
                "antigravity": FakeAdapter("antigravity", repo, review),
            },
            **config,
        )


class TestWhatTheReviewerIsTold(unittest.TestCase):
    def _run(self) -> PromptLoop:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = PromptLoop(pathlib.Path(td.name))
        loop.ov.run_autonomous_loop("Build the feature", max_steps=2, draw_header=False)
        self.assertEqual((len(loop.implement_prompts), len(loop.review_prompts)), (2, 2), loop.out.getvalue()[-400:])
        return loop

    def test_review_prompt_has_no_fake_handover_section(self) -> None:
        """Going from the implementer to the reviewer and back is not a failover."""
        review_prompt = self._run().review_prompts[0]
        self.assertNotIn("Automatic provider handover", review_prompt)
        self.assertNotIn("Continue from where it left off", review_prompt)

    def test_next_implement_step_is_not_told_the_reviewer_stopped(self) -> None:
        step_two = self._run().implement_prompts[1]
        self.assertNotIn("Automatic provider handover", step_two)
        self.assertNotIn("stopped due to", step_two)

    def test_review_is_blind_to_the_implementer_self_report(self) -> None:
        """The memory of the conversation has the implementer's own report."""
        review_prompt = self._run().review_prompts[0]
        self.assertNotIn("SELF-REPORT-MARKER", review_prompt)

    def test_review_prompt_is_not_framed_as_casual_chat(self) -> None:
        """It asks for a casual answer without a report, and a review needs findings and a verdict line."""
        review_prompt = self._run().review_prompts[0]
        self.assertNotIn("Direct interactive chat", review_prompt)


class TestPromisesOfCommitAndPush(unittest.TestCase):
    def test_direct_chat_prompt_does_not_promise_a_commit_that_never_happens(self) -> None:
        """Or, if the prompt says so, the commit is made."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompts: List[str] = []

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                prompts.append(prompt.read_text(encoding="utf-8"))
                (root / "repo" / "README.md").write_text("# Demo (typo fixed)\n", encoding="utf-8")
                out.write_text("Fixed the typo.\nSuggested commit: docs: fix typo\n", encoding="utf-8")
                return result("codex", role, out)

            ov, repo, _origin, _out = make_overseer(root, lambda r: {k: FakeAdapter(k, r, handler) for k in ("claude", "codex", "antigravity")})
            head = git(repo, "rev-parse", "HEAD")
            run_repl(ov, ["fix the typo in the README", "/exit"])
            self.assertEqual(len(prompts), 1)
            promised = bool(PROMISES_COMMIT.search(prompts[0]))
            committed = git(repo, "rev-parse", "HEAD") != head
            self.assertTrue(
                committed or not promised,
                "the prompt promises a commit and the edit was left uncommitted: "
                + repr(git(repo, "status", "--short")),
            )

    def test_loop_prompt_with_auto_commit_off_does_not_promise_a_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            loop = PromptLoop(pathlib.Path(td), auto_commit=False)
            head = git(loop.repo, "rev-parse", "HEAD")
            loop.ov.run_autonomous_loop("Build the feature", max_steps=1, draw_header=False)
            self.assertGreaterEqual(len(loop.implement_prompts), 1)
            promised = bool(PROMISES_COMMIT.search(loop.implement_prompts[0]))
            committed = git(loop.repo, "rev-parse", "HEAD") != head
            self.assertTrue(committed or not promised)

    def test_loop_prompt_with_auto_push_off_does_not_promise_a_push(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            loop = PromptLoop(pathlib.Path(td), with_origin=True)
            assert loop.origin is not None
            before = origin_ref(loop.origin)
            loop.ov.run_autonomous_loop("Build the feature", max_steps=1, draw_header=False)
            self.assertGreaterEqual(len(loop.implement_prompts), 1)
            self.assertNotEqual(git(loop.repo, "rev-parse", "HEAD"), before)
            promised = bool(PROMISES_PUSH.search(loop.implement_prompts[0]))
            pushed = origin_ref(loop.origin) != before
            self.assertTrue(pushed or not promised)


if __name__ == "__main__":
    unittest.main()
