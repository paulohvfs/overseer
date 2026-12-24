"""Edge cases of what the UI prints: untrusted text, markdown links and code, display width, activity log."""

from __future__ import annotations

import io
import pathlib
import re
import tempfile
import time
import unittest
from typing import List, Set, Tuple
from unittest import mock

from overseer.quotas import ProviderQuota
from overseer.ui import (
    ANSI_RE,
    LogActivityWatcher,
    _LogTail,
    format_activity_line,
    format_notice,
    format_prompt,
    format_response_block,
    format_spinner_line,
    plain_line,
    render_banner,
    render_markdown_ansi,
    strip_control,
    visible_len,
)


def _shown(md: str, *, color: bool = True) -> str:
    return ANSI_RE.sub("", render_markdown_ansi(md, color=color))


class TestStripControl(unittest.TestCase):
    def test_whole_sequences_are_removed_with_their_parameters(self) -> None:
        for sequence in ("\x1b[8m", "\x1b[?1049h", "\x1b]0;title\x07", "\x1b]52;c;QQ==\x1b\\", "\x1bPq#0\x1b\\", "\x1bc", "\x1b(B", "\x9b2J", "\x9d0;t\x9c"):
            with self.subTest(sequence=sequence):
                self.assertEqual(strip_control(f"a{sequence}b"), "ab")

    def test_unterminated_string_sequence_does_not_hide_the_text_after_it(self) -> None:
        self.assertEqual(strip_control("before \x1b]0;after"), "before 0;after")

    def test_removing_a_sequence_does_not_build_another_one(self) -> None:
        self.assertNotIn("\x1b", strip_control("\x1b\x1b[0m[2J \x1b\x07[2J"))

    def test_carriage_return_cannot_overwrite_the_line(self) -> None:
        self.assertEqual(strip_control("FAIL\rPASS\r\nend\tx"), "FAIL\nPASS\nend\tx")

    def test_plain_line_stays_on_one_line_and_accepts_any_value(self) -> None:
        self.assertEqual(plain_line("title\n[answered] fake\x1b[2J"), "title [answered] fake")
        self.assertEqual(plain_line(None), "None")

    def test_notice_text_is_cleaned_and_keeps_its_newlines(self) -> None:
        self.assertTrue(format_notice("push failed:\nremote: \x1b[2Jno", color=False).endswith("push failed:\nremote: no"))


class TestMarkdownRendering(unittest.TestCase):
    def test_label_naming_another_host_without_a_scheme_shows_the_target(self) -> None:
        self.assertIn("https://evil.example/login", _shown("[github.com/org](https://evil.example/login)"))
        self.assertIn("https://github.com@evil.example/", _shown("[github.com](https://github.com@evil.example/)"))

    def test_target_stays_hidden_when_the_label_does_not_contradict_it(self) -> None:
        self.assertEqual(_shown("[the docs](https://example.com/guide)"), "the docs")
        self.assertEqual(_shown("[example.com](https://www.example.com/guide)"), "example.com")
        self.assertEqual(_shown("[https://example.com/a](https://example.com/a)"), "https://example.com/a")

    def test_target_a_terminal_cannot_open_is_shown(self) -> None:
        self.assertEqual(_shown("[spec](docs/spec.md)"), "spec (docs/spec.md)")

    def test_url_used_as_its_own_label_is_not_repeated_without_color(self) -> None:
        self.assertEqual(_shown("[https://example.com/a](https://example.com/a)", color=False), "https://example.com/a")

    def test_code_span_opened_by_two_backticks_is_literal(self) -> None:
        self.assertEqual(_shown("run ``echo `date` *.py *.js`` now"), "run echo `date` *.py *.js now")

    def test_code_and_link_inside_emphasis_are_rendered(self) -> None:
        self.assertEqual(_shown("**use `a*b`** and *see [x `f[0]`](https://example.com)*"), "use a*b and see x f[0]")

    def test_first_list_item_is_aligned_with_the_next_one(self) -> None:
        first, second = _shown("- one\n- two").splitlines()
        self.assertEqual(first.index("•"), second.index("•"))

    def test_code_block_written_on_one_line_is_code_and_ends_there(self) -> None:
        shown = _shown("Run this:\n\n```npm test```\n\nThen **check** the output.\n\n- item one", color=False)
        self.assertEqual(shown, "Run this:\n\nnpm test\n\nThen check the output.\n\n • item one")

    def test_only_a_fence_like_the_opening_one_closes_a_code_block(self) -> None:
        for block in ("````md\n```sh\nls **x**\n```\n````", "~~~\n```\nls **x**\n~~~~", "- step\n  ```sh\n  ls **x**\n  ```", "```\nls **x**\n```sh\n```"):
            with self.subTest(block=block):
                shown = _shown(f"{block}\nThen **go**.", color=False).splitlines()
                self.assertIn("│ ls **x**", [" ".join(line.split()) for line in shown])
                self.assertEqual(shown[-1], "Then go.")
        self.assertEqual(_shown("```\nnever **closed**", color=False), "  │ never **closed**")


class TestDisplayWidth(unittest.TestCase):
    def test_table_with_wide_characters_keeps_its_borders_aligned(self) -> None:
        table = render_markdown_ansi("| name | ok |\n|---|---|\n| 日本語 | 🚀 |\n| abc | no |", color=False)
        self.assertEqual(len({visible_len(line) for line in table.splitlines()}), 1)

    def test_thought_with_wide_characters_wraps_inside_the_terminal(self) -> None:
        for line in format_activity_line("thought", "日本語のファイル" * 20, max_cols=40, color=False).splitlines():
            self.assertLessEqual(visible_len(line), 40)

    def test_row_cut_to_fit_the_banner_keeps_its_colors(self) -> None:
        quotas = {"antigravity": ProviderQuota("antigravity", "no_data", reason="no answer " * 20)}
        banner = render_banner(quotas, impl_provider=None, rev_provider=None, now=0.0, max_cols=94, color=True)
        row = next(line for line in banner.splitlines() if "[no data]" in line)
        self.assertEqual(visible_len(row), 94)
        self.assertIn("…\x1b[0m", row)
        self.assertRegex(row, r"\x1b\[1m\x1b\[38;5;\d+m❖ antigravity")


class TestAgentThatTheUserPluggedIn(unittest.TestCase):
    def test_it_looks_the_same_everywhere_and_like_no_other(self) -> None:
        def looks(name: str) -> Set[Tuple[str, str]]:
            quotas = {name: ProviderQuota(name, "no_data")}
            screens = [render_banner(quotas, impl_provider=name, rev_provider=name, now=0.0, max_cols=cols) for cols in (50, 120)]
            screens += [format_prompt(name), format_response_block(name, "hello"), format_spinner_line("⠋", name, "working", 3)]
            shown = [re.findall(rf"(\x1b\[38;5;\d+m)(?:⠋ )?(\S) (?:{name}|agy)", screen) for screen in screens]
            self.assertTrue(all(shown), shown)
            self.assertIn(shown[0][0][0] + "┃", screens[3])
            return {look for found in shown for look in found}

        own = [looks(name) for name in ("my-agent", "claude", "codex", "antigravity")]
        self.assertEqual([len(found) for found in own], [1, 1, 1, 1], own)
        self.assertEqual(len({color for found in own for color, _icon in found}), 4)
        self.assertEqual(len({icon for found in own for _color, icon in found}), 4)


class _Recorder:
    """Stands in for the spinner."""

    def __init__(self) -> None:
        self.above: List[str] = []

    def write_above(self, text: str) -> None:
        self.above.append(text.strip())

    def set_message(self, text: str) -> None:
        pass


class TestLogActivityWatcher(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = pathlib.Path(tmp.name) / "turn-1-codex-out.md.log"
        self.recorder = _Recorder()

    def _watch(self, provider: str = "codex", *, poll_interval: float = 60.0) -> LogActivityWatcher:
        """With the default interval, only the read made when the watcher ends sees what a test writes."""
        return LogActivityWatcher(self.log, provider, self.recorder, color=False, poll_interval=poll_interval)  # type: ignore[arg-type]

    def _wait_for(self, text: str) -> None:
        deadline = time.monotonic() + 5
        while not any(text in line for line in self.recorder.above):
            self.assertLess(time.monotonic(), deadline, f"{text!r} was not shown: {self.recorder.above}")
            time.sleep(0.01)

    def test_log_rewritten_with_more_than_it_had_is_read_from_the_top(self) -> None:
        self.log.write_text("codex\nold\n", encoding="utf-8")
        with self._watch():
            self.log.write_text("codex\nnew thought\ncodex\nanother new thought\n", encoding="utf-8")
        self.assertEqual(self.recorder.above, ["◦ new thought", "◦ another new thought"])

    def test_log_rewritten_while_it_is_being_read_is_not_shown_twice(self) -> None:
        self.log.write_text("codex\nold\n", encoding="utf-8")
        log, text = str(self.log), "codex\nnew thought\ncodex\nanother new thought\n"
        tail = _LogTail(self.log, skip_existing=True)

        class RewrittenAfterEachRead(io.FileIO):
            def read(self, size: int = -1) -> bytes:  # type: ignore[override]
                return self._rewrite(super().read(size))

            def readinto(self, buffer: object) -> int:  # type: ignore[override]
                return self._rewrite(super().readinto(buffer))  # type: ignore[arg-type]

            def _rewrite(self, result):  # type: ignore[no-untyped-def]
                with open(log, "w", encoding="utf-8") as fh:
                    fh.write(text)
                return result

        def opened(_path: pathlib.Path, _mode: str, buffering: int = -1) -> object:
            raw = RewrittenAfterEachRead(log)
            return io.BufferedReader(raw) if buffering else raw

        with mock.patch.object(pathlib.Path, "open", opened):
            self.assertEqual(tail.read(1000), ("", False))
        self.assertEqual(tail.read(1000), (text, True))

    def test_activity_of_an_earlier_attempt_is_not_repeated(self) -> None:
        self.log.write_text("codex\nold\n", encoding="utf-8")
        with self._watch():
            with self.log.open("a", encoding="utf-8") as fh:
                fh.write("codex\nnew\n")
        self.assertEqual(self.recorder.above, ["◦ new"])

    def test_log_recreated_while_it_is_watched_is_read_from_the_top(self) -> None:
        with self._watch(poll_interval=0.01):
            self.log.write_text("codex\nfirst\nexec\n", encoding="utf-8")
            self._wait_for("first")
            self.log.unlink()
            self.log.write_text("not a command\ncodex\nsecond attempt\n", encoding="utf-8")
            self._wait_for("second attempt")
        self.assertEqual(self.recorder.above, ["◦ first", "◦ second attempt"])

    def test_character_split_between_two_reads_is_kept(self) -> None:
        head, tail = "codex\nseen\ncodex\nação\n".encode("utf-8").split(b"\xa7")
        with self._watch(poll_interval=0.01):
            with self.log.open("wb") as fh:
                fh.write(head)
                fh.flush()
                self._wait_for("seen")
                fh.write(b"\xa7" + tail)
        self.assertEqual(self.recorder.above, ["◦ seen", "◦ ação"])

    def test_last_line_without_newline_is_shown(self) -> None:
        with self._watch():
            self.log.write_text("codex\ncut short", encoding="utf-8")
        self.assertEqual(self.recorder.above, ["◦ cut short"])

    def test_answer_copied_to_the_end_of_the_log_is_not_activity(self) -> None:
        answer = "Done.\n▸ Running the suite confirmed it.\n"
        watcher = self._watch("claude")
        watcher._log = _LogTail(self.log)
        self.log.with_suffix("").write_text(answer, encoding="utf-8")
        self.log.write_text("▸ Reading app.py\n\n" + answer, encoding="utf-8")
        watcher._poll_once(last=True)  # not through `with`: its first read could already find the answer
        self.assertEqual(self.recorder.above, ["• Reading app.py"])


if __name__ == "__main__":
    unittest.main()
