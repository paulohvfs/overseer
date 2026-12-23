"""How a markdown link of an answer reaches the screen, through the function that prints answers."""

from __future__ import annotations

import re
import unittest

from overseer.ui import format_response_block

# What a terminal does not show: colours, and the OSC 8 escape around a link, ended by ST or by BEL.
_INVISIBLE_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x07\x1b]*(?:\x1b\\|\x07)")


def _visible(text: str) -> str:
    return _INVISIBLE_RE.sub("", text)


class TestMarkdownLinks(unittest.TestCase):
    def test_link_whose_label_is_another_url_shows_the_real_target(self) -> None:
        md = "Open [https://github.com/org/repo](https://evil.example/login) to continue."
        block = format_response_block("claude", md, color=True, max_cols=200)
        self.assertIn("evil.example", _visible(block))

    def test_label_that_reads_like_another_address_shows_the_real_target(self) -> None:
        for label in (
            "github.com/login",
            "127.0.0.1:4789/decisions",
            "127.0.0.1",
            "localhost:4789/decisions",
            "Localhost",
            "devbox:8080",
            "evil.example:8443",
            "github\u200b.com/login",
            "git\u00adhub.com",
            "github\ufe0f.com",
            "\uff47ithub.com",
        ):
            with self.subTest(label=label):
                block = format_response_block("claude", f"Open [{label}](https://evil.example/x).", color=True, max_cols=200)
                self.assertIn("https://evil.example/x", _visible(block))

    def test_target_is_not_repeated_after_a_label_that_agrees_or_is_no_address(self) -> None:
        for label, url in (
            ("localhost:3000", "http://localhost:3000/"),
            ("127.0.0.1:3000/x", "http://127.0.0.1:3000/x"),
            ("localhost", "http://localhost:3000/"),
            ("example.com:443", "https://www.example.com/"),
            ("the 12:30 build of version 1.2.3", "https://ci.example/7"),
            ("app.py:42", "file:///repo/app.py"),
        ):
            with self.subTest(label=label):
                block = format_response_block("claude", f"Open [{label}]({url}) now.", color=True, max_cols=200)
                self.assertNotIn(f"({url})", _visible(block))

    def test_links_keep_their_url_without_color(self) -> None:
        md = "See [the docs](https://example.com/guide) and [spec](docs/spec.md)."
        block = format_response_block("claude", md, color=False, max_cols=200)
        self.assertIn("https://example.com/guide", block)
        self.assertIn("docs/spec.md", block)

    def test_url_with_markdown_characters_is_not_restyled(self) -> None:
        for url in ("https://example.com/a*b*c", "https://example.com/**a**/x"):
            with self.subTest(url=url):
                block = format_response_block("claude", f"see [x]({url}) now", color=True, max_cols=200)
                self.assertIn(url, block)

    def test_url_with_parentheses_is_kept_whole(self) -> None:
        """As in the addresses of Wikipedia."""
        url = "https://en.wikipedia.org/wiki/Foo_(bar)"
        block = format_response_block("claude", f"Read [Foo]({url}) first.", color=True, max_cols=200)
        self.assertIn(url, block)


if __name__ == "__main__":
    unittest.main()
