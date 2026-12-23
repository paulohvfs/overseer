"""Inline code, and the loose asterisks of prose, reach the screen as the agent wrote them."""

from __future__ import annotations

import re
import unittest

from overseer.ui import format_response_block

_INVISIBLE_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x07\x1b]*(?:\x1b\\|\x07)")


def _shown(md: str, *, color: bool) -> str:
    return _INVISIBLE_RE.sub("", format_response_block("codex", md, color=color, max_cols=200))


class TestInlineCodeIsLiteral(unittest.TestCase):
    def test_asterisks_inside_inline_code_are_kept(self) -> None:
        """Globs, multiplications, **kwargs."""
        cases = {
            "Use `a*b` and `c*d` here": ["a*b", "c*d"],
            "Pass `**kwargs` and `**opts` through": ["**kwargs", "**opts"],
            "Then run `rm *.pyc && ls *.py` in the repo": ["rm *.pyc && ls *.py"],
            "Query: `SELECT * FROM t WHERE n = COUNT(*)`": ["SELECT * FROM t WHERE n = COUNT(*)"],
        }
        for md, expected in cases.items():
            for color in (False, True):
                with self.subTest(md=md, color=color):
                    shown = _shown(md, color=color)
                    for code in expected:
                        self.assertIn(code, shown, repr(shown))

    def test_index_call_syntax_inside_inline_code_is_not_a_link(self) -> None:
        for color in (False, True):
            with self.subTest(color=color):
                shown = _shown("Now call `handlers[name](event)` once.", color=color)
                self.assertIn("handlers[name](event)", shown, repr(shown))

    def test_spaced_asterisks_in_prose_are_not_emphasis(self) -> None:
        shown = _shown("The total is 2 * 3 and 4 * 5 items.", color=False)
        self.assertIn("2 * 3 and 4 * 5", shown, f"asteriscos da prosa sumiram: {shown!r}")


if __name__ == "__main__":
    unittest.main()
