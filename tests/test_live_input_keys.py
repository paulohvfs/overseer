"""The keys that move or edit, typed during a turn, are not text. A pseudo-terminal stands for the real one."""

from __future__ import annotations

import os
import time
import unittest
from typing import List

try:
    import pty
except ImportError:  # pragma: no cover - nothing to test without a pty
    pty = None  # type: ignore[assignment]

from overseer.ui import LiveTerminalInput


def _type_and_collect(chunks: List[bytes], *, expect_lines: int = 1) -> List[str]:
    """Types the chunks one at a time, as a terminal delivers keys, and returns the lines that were sent."""
    master, slave = pty.openpty()
    stream = os.fdopen(slave, "r", closefd=False)
    lines: List[str] = []
    try:
        live = LiveTerminalInput(lines.append, in_stream=stream)
        with live:
            if not live.active:
                raise AssertionError("the live input did not start on a pseudo-terminal")
            for chunk in chunks:
                os.write(master, chunk)
                time.sleep(0.05)
            deadline = time.monotonic() + 3.0
            while len(lines) < expect_lines and time.monotonic() < deadline:
                time.sleep(0.02)
    finally:
        stream.close()
        os.close(slave)
        os.close(master)
    return lines


@unittest.skipIf(pty is None, "needs a pty")
class TestLiveInputKeys(unittest.TestCase):
    def test_csi_keys_with_no_effect_at_end_of_line_are_not_inserted(self) -> None:
        lines = _type_and_collect([b"fix", b"\x1b[C", b"\x1b[3~", b"\x1b[F", b"\x1b[B", b"\r"])
        self.assertEqual(lines, ["fix"])

    def test_ss3_application_mode_keys_are_not_inserted(self) -> None:
        """The arrows and End in application mode: ESC O x."""
        lines = _type_and_collect([b"fix", b"\x1bOC", b"\x1bOF", b"\r"])
        self.assertEqual(lines, ["fix"])

    def test_function_and_modified_keys_are_not_inserted(self) -> None:
        """They bring parameters: "15~", "6~", "1;2C"."""
        lines = _type_and_collect([b"go", b"\x1b[15~", b"\x1b[6~", b"\x1b[1;2C", b"\r"])
        self.assertEqual(lines, ["go"])

    def test_function_keys_of_the_linux_console_are_not_inserted(self) -> None:
        """F1 to F5 there are ESC [ [ A to ESC [ [ E: the letter is part of the key."""
        lines = _type_and_collect([b"go", b"\x1b[[A", b"\x1b[[E", b" on", b"\r"])
        self.assertEqual(lines, ["go on"])

    def test_reported_scenario_up_left_delete_home(self) -> None:
        """"fi" is right too, for a line that can be edited: left and Delete take the "x" out."""
        lines = _type_and_collect([b"fix", b"\x1b[A", b"\x1b[D", b"\x1b[3~", b"\x1b[H", b"\r"])
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(lines[0], ("fix", "fi"))

    def test_ctrl_w_deletes_the_last_word_and_the_blanks_after_it(self) -> None:
        for before, after in (
            ("fix the parzer", "fix the "),
            ("fix the parzer \u00a0 ", "fix the "),
            ("fix\nthe\n\n", "fix\n"),
            ("word", ""),
            ("  ", ""),
            ("", ""),
        ):
            with self.subTest(before=before):
                live = LiveTerminalInput(lambda line: None)
                live._feed(f"\x1b[200~{before}\x1b[201~\x17")
                self.assertEqual(live.current_buffer(), after)

    def test_ctrl_w_does_not_take_longer_after_a_long_text_without_blanks(self) -> None:
        """While it runs, nothing else does: no Ctrl+C and no signal."""
        blob = "x" * 30_000
        live = LiveTerminalInput(lambda line: None)
        live._feed(f"{blob} explain thsi")
        start = time.process_time()
        live._feed("\x17")
        self.assertLess(time.process_time() - start, 0.5)
        self.assertEqual(live.current_buffer(), f"{blob} explain ")


if __name__ == "__main__":
    unittest.main()
