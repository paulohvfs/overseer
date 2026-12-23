"""The commit message that the agent suggests, and the names of files in the recovery patch."""

from __future__ import annotations

import pathlib
import unittest
from typing import Optional

from overseer.providers import ProviderResult

from tests.helpers import LoopCase, LoopHarness, git, result


class TestSuggestedCommitMessage(LoopCase):
    def _subject_for(self, index: int, reply: str) -> str:
        holder = {}

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (holder["h"].repo / "feature.txt").write_text("v1\n", encoding="utf-8")
            out.write_text(f"Done.\n\n{reply}\n\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        h = holder["h"] = LoopHarness(self.tmp / f"w{index}", impl=impl, auto_push=False, cross_review=False)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        return git(h.repo, "log", "-1", "--format=%s")

    def test_markdown_decoration_does_not_leak_into_the_commit_subject(self) -> None:
        replies = [
            "**Suggested commit:** feat: add x",
            "**Suggested commit:** `feat: add x`",
            "Suggested commit: **feat: add x**",
            "**Commit sugerido:** `feat: add x`",
        ]
        for index, reply in enumerate(replies):
            with self.subTest(reply=reply):
                self.assertEqual(self._subject_for(index, reply), "feat: add x")

    def test_list_marker_before_the_label_is_accepted(self) -> None:
        replies = [
            "- Suggested commit: feat: add x",
            "* Suggested commit: feat: add x",
            "- **Suggested commit:** `feat: add x`",
        ]
        for index, reply in enumerate(replies):
            with self.subTest(reply=reply):
                self.assertEqual(self._subject_for(index, reply), "feat: add x")

    def test_inline_code_inside_the_message_does_not_truncate_it(self) -> None:
        subject = self._subject_for(0, "Suggested commit: feat: add `foo()` helper to parser")
        self.assertIn("foo()", subject)
        self.assertTrue(subject.endswith("helper to parser"), subject)


class TestRecoveryPatchNames(LoopCase):
    def test_untracked_file_whose_name_starts_with_a_space_is_in_the_recovery_patch(self) -> None:
        """The untracked file goes in the recovery patch of a failover like any other."""
        holder = {}

        def limited(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (holder["h"].repo / " notes.txt").write_text("PARTIAL-WORK\n", encoding="utf-8")
            return ProviderResult("codex", role, "RATE_LIMIT", 1, out, pathlib.Path(f"{out}.log"), reason="limit")

        def takeover(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("Took over.\n", encoding="utf-8")
            return result("antigravity", role, out)

        h = holder["h"] = self.harness(impl=limited, review=takeover, auto_push=False)
        outcome = h.ov.ask("Write the notes file", role="implement")
        self.assertIsNotNone(outcome.recovery_patch)
        assert outcome.recovery_patch is not None
        self.assertIn(b"PARTIAL-WORK", outcome.recovery_patch.read_bytes())


if __name__ == "__main__":
    unittest.main()
