"""Parsing of the `Suggested commit: <message>` line an agent ends its answer with."""

from __future__ import annotations

import unittest

from overseer.providers import extract_suggested_commit


class TestSuggestedCommitParser(unittest.TestCase):
    def _assert_all(self, expected: str, replies: "tuple[str, ...]") -> None:
        for reply in replies:
            with self.subTest(reply=reply):
                self.assertEqual(extract_suggested_commit(f"Done.\n\n{reply}\n\nOVERSEER_NEXT: DONE\n"), expected)

    def test_plain_labels(self) -> None:
        self._assert_all(
            "feat: add x",
            (
                "Suggested commit: feat: add x",
                "suggested commit:feat: add x",
                "Suggested commit message: feat: add x",
                "Commit message: feat: add x",
                "Commit sugerido: feat: add x",
                "Commit: feat: add x",
            ),
        )

    def test_decoration_around_label_and_message_is_removed(self) -> None:
        self._assert_all(
            "feat: add x",
            (
                "**Suggested commit:** feat: add x",
                "**Suggested commit**: feat: add x",
                "**Suggested commit: feat: add x**",
                "**Suggested commit:** `feat: add x`",
                "**Suggested commit: `feat: add x`**",
                "**Suggested commit:** **feat: add x**",
                "Suggested commit: **`feat: add x`**",
                "`Suggested commit: feat: add x`",
                "`Suggested commit:` feat: add x",
                "*Suggested commit:* feat: add x",
                "__Suggested commit:__ ``feat: add x``",
                'Suggested commit: "feat: add x"',
                "Suggested commit: `feat: add x` (docs only)",
            ),
        )

    def test_list_marker_or_heading_before_the_label(self) -> None:
        self._assert_all(
            "feat: add x",
            (
                "- Suggested commit: feat: add x",
                "* Suggested commit: feat: add x",
                "  - **Suggested commit:** `feat: add x`",
                "3. Suggested commit: feat: add x",
                "### Suggested commit: feat: add x",
            ),
        )

    def test_message_below_the_label(self) -> None:
        self._assert_all(
            "feat: add x",
            (
                "Suggested commit:\nfeat: add x",
                "**Suggested commit:**\n\n`feat: add x`",
                "Suggested commit:\n\n```text\nfeat: add x\n\nLonger body.\n```",
                "Suggested commit:\n- feat: add x",
            ),
        )

    def test_markdown_characters_inside_the_message_are_kept(self) -> None:
        for message in (
            "feat: add `foo()` helper to parser",
            "fix: call `foo()`",
            "`foo()` and `bar()`",
            "chore: ignore **/*.pyc",
            "refactor: rename __init__ helper",
        ):
            with self.subTest(message=message):
                self.assertEqual(extract_suggested_commit(f"Suggested commit: {message}"), message)
                self.assertEqual(extract_suggested_commit(f"- **Suggested commit:** {message}"), message)

    def test_prose_that_only_mentions_a_commit_is_not_a_message(self) -> None:
        self._assert_all(
            "",
            (
                "I left the commit: Overseer owns git.",
                "The suggested commit: see above.",
                "Commit hooks: all green.",
                "Commit: 2a82561",
                "- Commit: left to Overseer",
                "Commits: none were created.",
                "Reviewed commit abc1234: looks good.",
            ),
        )

    def test_label_without_a_message_does_not_take_the_control_line(self) -> None:
        self._assert_all("", ("Suggested commit:", "**Suggested commit:**", "Suggested commit:\n```\n```"))

    def test_first_usable_line_wins(self) -> None:
        text = "Commit: 2a82561\nSuggested commit: feat: add x\nCommit message: fix: other\n"
        self.assertEqual(extract_suggested_commit(text), "feat: add x")


if __name__ == "__main__":
    unittest.main()
