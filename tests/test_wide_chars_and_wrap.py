"""The width of the spinner line with wide characters (CJK, emoji), and the indentation of nested items that wrap."""

from __future__ import annotations

import re
import unicodedata
import unittest

from overseer.ui import format_response_block, format_spinner_line

_INVISIBLE_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x07\x1b]*(?:\x1b\\|\x07)")


def _display_width(text: str) -> int:
    """The columns that the text takes on a terminal: Wide and Fullwidth characters (CJK, emoji) take 2."""
    width = 0
    for ch in _INVISIBLE_RE.sub("", text):
        if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _indent(line: str) -> int:
    """The column of the first character of the content, after the side bar of the answer block."""
    return len(line) - len(line.lstrip("┃ "))


class TestWideCharacters(unittest.TestCase):
    def test_spinner_line_with_cjk_message_fits_the_terminal(self) -> None:
        """Otherwise the terminal wraps it, and each frame of the spinner leaves a line of rubbish behind."""
        messages = {
            "cjk": "検索中: 日本語のファイルを読み込んでいます、少々お待ちください" * 3,
            "emoji": "Running tests " + "🚀" * 40,
        }
        for label, message in messages.items():
            for cols in (40, 60, 80):
                with self.subTest(kind=label, cols=cols):
                    line = format_spinner_line("⠋", "codex", message, 12, max_cols=cols, color=False)
                    self.assertLessEqual(_display_width(line), cols)

    def test_spinner_input_preview_with_cjk_text_fits_the_terminal(self) -> None:
        preview = "请修复登录页面的错误并且添加测试用例" * 4
        for cols in (40, 60, 80):
            with self.subTest(cols=cols):
                line = format_spinner_line("⠋", "codex", "", 12, max_cols=cols, color=False, input_preview=preview)
                self.assertLessEqual(_display_width(line), cols)


class TestWrapKeepsIndent(unittest.TestCase):
    def test_wrapped_nested_list_item_keeps_its_indent(self) -> None:
        md = (
            "- top level\n"
            "  - short nested\n"
            "  - nested item that is long enough to need wrapping on a narrow terminal width for sure\n"
        )
        block = format_response_block("codex", md, color=False, max_cols=44)
        lines = block.strip("\n").splitlines()
        top = next(ln for ln in lines if "top level" in ln)
        short = next(ln for ln in lines if "short nested" in ln)
        long_first = next(ln for ln in lines if "nested item that" in ln)
        self.assertGreater(_indent(short), _indent(top))
        self.assertEqual(
            _indent(long_first),
            _indent(short),
            f"\n{block}",
        )


if __name__ == "__main__":
    unittest.main()
