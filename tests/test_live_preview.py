"""What is typed while Overseer works: where it is drawn, what happens to it, and the terminal mode around it.

Everything runs on pseudo-terminals created here; the real terminal is never touched.
"""

from __future__ import annotations

import contextlib
import io
import os
import select
import signal
import sys
import threading
import time
import types
import unittest
from typing import List
from unittest import mock

try:
    import pty
    import termios
except ImportError:  # pragma: no cover
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

from overseer import cli, ui
from overseer.ui import LiveTerminalInput, ThinkingSpinner, restore_terminal

from tests.helpers import wait_for


class _Terminal:
    """A pseudo-terminal used for both keyboard and screen, with everything written to it recorded."""

    def __enter__(self) -> "_Terminal":
        self.master, self.slave = pty.openpty()
        self.stdin = os.fdopen(self.slave, "r", closefd=False)
        self.stdout = os.fdopen(self.slave, "w", encoding="utf-8", closefd=False)
        self._data = b""
        self._halt = threading.Event()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        return self

    def _read(self) -> None:
        while not self._halt.is_set():
            ready, _, _ = select.select([self.master], [], [], 0.02)
            if ready:
                try:
                    self._data += os.read(self.master, 65536)
                except OSError:
                    return

    def __exit__(self, *exc: object) -> None:
        self.stdin.close()
        self.stdout.close()
        os.close(self.slave)
        self._halt.set()
        self._reader.join(timeout=1)
        os.close(self.master)

    def type(self, keys: bytes) -> None:
        os.write(self.master, keys)

    def screen(self) -> str:
        return self._data.decode("utf-8", "replace")

    def line_editing_and_echo(self) -> bool:
        flags = termios.tcgetattr(self.slave)[3]
        return bool(flags & termios.ICANON) and bool(flags & termios.ECHO)


@unittest.skipIf(pty is None, "needs pty")
class TestLivePreview(unittest.TestCase):
    def setUp(self) -> None:
        self.lines: List[str] = []
        terminal = _Terminal()
        self.term = terminal.__enter__()
        self.addCleanup(terminal.__exit__)
        self.live = LiveTerminalInput(self.lines.append, in_stream=self.term.stdin)

    def _spinner(self) -> ThinkingSpinner:
        return ThinkingSpinner(self.term.stdout, "codex", input_preview_fn=self.live.current_buffer)

    def _typed(self, text: str) -> bool:
        return wait_for(lambda: self.live.current_buffer() == text)

    def test_terminal_echoes_by_itself_until_a_spinner_shows_the_text(self) -> None:
        with self.live:
            self.assertTrue(self.term.line_editing_and_echo())
            with self._spinner():
                self.assertFalse(self.term.line_editing_and_echo())
        self.assertTrue(self.term.line_editing_and_echo())

    def test_spinner_that_cannot_draw_leaves_the_echo_on(self) -> None:
        with self.live, open(os.devnull, "w", encoding="utf-8") as redirected:
            with ThinkingSpinner(redirected, "codex", input_preview_fn=self.live.current_buffer):
                self.assertTrue(self.term.line_editing_and_echo())

    def test_text_typed_before_the_spinner_is_kept(self) -> None:
        with self.live:
            self.term.type(b"early ")
            self.assertTrue(wait_for(lambda: "early" in self.term.screen()))
            with self._spinner():
                self.term.type(b"bird")
                self.assertTrue(self._typed("early bird"), self.live.current_buffer())

    def test_navigation_keys_during_a_spinner_are_not_inserted(self) -> None:
        with self.live, self._spinner():
            for keys in (b"fix", b"\x1b[A", b"\x1b[3~", b"\x1b[1;2C", b"\x1bOF", b"\x1bb", b" it", b"\r"):
                self.term.type(keys)
            self.assertTrue(wait_for(lambda: bool(self.lines)))
        self.assertEqual(self.lines, ["fix it"])

    def test_escape_sequence_split_between_reads_is_not_inserted(self) -> None:
        for part in ("fix\x1b", "[1;", "5", "C", " it\r"):
            self.live._feed(part)
        self.assertEqual(self.lines, ["fix it"])

    def test_enter_right_after_a_lone_escape_still_sends(self) -> None:
        self.live._feed("fix\x1b\r")
        self.assertEqual(self.lines, ["fix"])

    def test_escape_key_alone_does_not_swallow_the_next_key(self) -> None:
        with self.live, self._spinner():
            self.term.type(b"\x1b")
            self.assertTrue(wait_for(lambda: self.live._escape == "\x1b"))
            self.assertTrue(wait_for(lambda: self.live._escape == ""))
            self.term.type(b"go")
            self.assertTrue(self._typed("go"), self.live.current_buffer())

    def test_ctrl_d_before_the_first_spinner_does_not_end_the_input(self) -> None:
        with self.live:
            self.term.type(b"\x04")
            time.sleep(0.15)
            self.term.type(b"go\n")
            self.assertTrue(wait_for(lambda: self.lines == ["go"]), self.lines)

    def test_text_typed_between_two_spinners_is_drawn_and_reaches_the_second(self) -> None:
        with self.live:
            with self._spinner():
                pass
            self.term.type(b"mid gap")
            self.assertTrue(wait_for(lambda: "mid gap" in self.term.screen()), self.term.screen())
            with self._spinner():
                self.assertEqual(self.live.current_buffer(), "mid gap")

    def test_message_between_spinners_is_not_glued_to_the_typed_text(self) -> None:
        with self.live:
            with self._spinner():
                self.assertFalse(self.live.write_above("spinner prints it"))
                self.term.type(b"half")
                self.assertTrue(self._typed("half"))
            self.assertTrue(self.live.write_above("committed"))
            self.assertTrue(wait_for(lambda: "\r\x1b[2Kcommitted\r\n" in self.term.screen()), self.term.screen())
            self.assertTrue(wait_for(lambda: "half" in self.term.screen().rsplit("committed", 1)[1]))

    def test_message_before_the_first_spinner_is_left_to_the_caller(self) -> None:
        with self.live:
            self.assertFalse(self.live.write_above("hello"))

    def _live_with_a_command_that_fails(self) -> None:
        def on_line(line: str) -> None:
            if line == "/quotas":
                raise OSError("disk\x1b[2J\nis full")
            self.lines.append(line)

        self.live = LiveTerminalInput(on_line, in_stream=self.term.stdin)

    def test_error_of_a_live_command_is_shown_and_the_next_line_still_works(self) -> None:
        self._live_with_a_command_that_fails()
        with self.live:
            with self._spinner():
                self.term.type(b"/quotas\r")
                shown = "`/quotas` failed: OSError: disk is full"
                self.assertTrue(wait_for(lambda: shown in self.term.screen()), self.term.screen())
                self.term.type(b"next\r")
                self.assertTrue(wait_for(lambda: self.lines == ["next"]))
            self.term.type(b"/quotas\r")
            self.assertTrue(wait_for(lambda: self.term.screen().count(shown) == 2), self.term.screen())
            self.term.type(b"last\r")
            self.assertTrue(wait_for(lambda: self.lines == ["next", "last"]))

    def test_error_of_a_live_command_goes_to_stderr_when_nothing_is_drawn(self) -> None:
        self._live_with_a_command_that_fails()
        with contextlib.redirect_stderr(io.StringIO()) as err, self.live:
            self.term.type(b"/quotas\nnext\n")
            self.assertTrue(wait_for(lambda: self.lines == ["next"]))
        self.assertIn("`/quotas` failed: OSError: disk is full\n", err.getvalue())

    def test_unsent_text_is_quoted_when_the_input_closes(self) -> None:
        with self.live, self._spinner():
            self.term.type(b"half a thought")
            self.assertTrue(self._typed("half a thought"))
        self.assertTrue(wait_for(lambda: "Not sent: half a thought" in self.term.screen()), self.term.screen())
        self.assertEqual(self.lines, [])

    def test_a_wait_shows_what_is_typed_and_goes_on_counting(self) -> None:
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), self.live:
            with ThinkingSpinner(self.term.stdout, "", "Waiting", input_preview_fn=self.live.current_buffer, waits_since=time.monotonic() - 3600):
                self.term.type(b"/resu")
                self.assertTrue(wait_for(lambda: "◷ Waiting  1 h 0 min\r\n› /resu" in self.term.screen()), self.term.screen())
        self.assertNotIn("⠋", self.term.screen())

    def test_no_color_still_draws_the_text_but_without_color_codes(self) -> None:
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            with self.live:
                with self._spinner():
                    self.term.type(b"plain")
                    self.assertTrue(wait_for(lambda: "plain" in self.term.screen()))
            self.assertTrue(wait_for(lambda: "Not sent: plain" in self.term.screen()))
        self.assertNotRegex(self.term.screen(), r"\x1b\[[0-9;]*m")

    def test_restore_terminal_works_at_any_time_and_more_than_once(self) -> None:
        restore_terminal()
        with self.live, self._spinner():
            restore_terminal()
            restore_terminal()
            self.assertTrue(self.term.line_editing_and_echo())
        restore_terminal()
        self.assertTrue(self.term.line_editing_and_echo())

    def test_background_job_leaves_the_terminal_to_the_shell(self) -> None:
        with self.live, self._spinner():
            with mock.patch("os.tcgetpgrp", return_value=os.getpgrp() + 1):
                restore_terminal()
            self.assertFalse(self.term.line_editing_and_echo())

    def test_signal_handlers_are_removed_with_the_live_input(self) -> None:
        before = signal.getsignal(signal.SIGHUP)
        self.addCleanup(signal.signal, signal.SIGHUP, before)
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        with self.live, self._spinner():
            self.assertNotEqual(signal.getsignal(signal.SIGHUP), signal.SIG_DFL)
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_DFL)

    def test_signal_handler_of_the_program_is_not_replaced(self) -> None:
        before = signal.getsignal(signal.SIGHUP)
        self.addCleanup(signal.signal, signal.SIGHUP, before)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        with self.live, self._spinner():
            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_ctrl_c_at_any_point_of_the_prompt_gives_the_terminal_back(self) -> None:
        """At each step that ui.py makes on the main thread, from the first of read_prompt to its last: once,
        and once more at the next step."""
        for name in ui._GUARDS:  # a second one can cut short what takes the guards away
            self.addCleanup(signal.signal, getattr(signal, name), signal.getsignal(getattr(signal, name)))
        self.addCleanup(sys.settrace, sys.gettrace())
        threads = threading.active_count()
        for presses in (1, 2):
            step = ran = 0
            while ran >= step:
                step, ran = step + 1, 0

                def trace(frame: types.FrameType, _event: str, _arg: object) -> object:
                    nonlocal ran
                    if frame.f_code.co_filename != ui.__file__:
                        return None
                    ran += 1
                    if step <= ran < step + presses:
                        signal.raise_signal(signal.SIGINT)
                    return trace

                signal.signal(signal.SIGINT, signal.default_int_handler)
                self.term.type(b"go\r")
                with mock.patch.object(sys, "stdin", self.term.stdin), mock.patch.object(sys, "stdout", self.term.stdout):
                    sys.settrace(trace)
                    try:
                        entry = ui.read_prompt("ask> ")
                    except KeyboardInterrupt:
                        entry = ""
                    finally:
                        sys.settrace(None)
                with self.subTest(step=step, presses=presses):
                    self.assertEqual(entry, "go" if ran < step else "")
                    self.assertTrue(self.term.line_editing_and_echo())
                    self.assertTrue(wait_for(lambda: self.term.screen().rfind("\x1b[?2004l") >= self.term.screen().rfind("\x1b[?2004h")))
                self.assertTrue(wait_for(lambda: threading.active_count() <= threads), "the reader of the prompt goes on")
                termios.tcflush(self.term.slave, termios.TCIFLUSH)
            self.assertGreater(step, 50)

    def test_ctrl_c_that_cuts_short_the_end_of_a_turn_gives_the_terminal_back(self) -> None:
        def turn(_argv: List[str]) -> int:
            self.live.__enter__()
            with self._spinner():
                self.assertFalse(self.term.line_editing_and_echo())
            raise KeyboardInterrupt  # before the first step of __exit__

        self.addCleanup(self.live.__exit__, None, None, None)
        with mock.patch.object(cli, "_run", turn), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main([]), 130)
        self.assertTrue(self.term.line_editing_and_echo())


if __name__ == "__main__":
    unittest.main()
