"""What reaches the agent, and what the terminal is left like, when a person types at a real terminal.

Overseer runs as the job of a pseudo-terminal, which it controls, with a fake `codex` first in the PATH.
"""

from __future__ import annotations

import codecs
import json
import os
import pathlib
import re
import select
import shlex
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from typing import List, Optional

try:
    import fcntl
    import pty
    import termios
except ImportError:  # pragma: no cover
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

import overseer

from tests.helpers import Sandbox, wait_for

SRC_DIR = str(pathlib.Path(overseer.__file__).resolve().parents[1])
OVERSEER = "import sys; from overseer.cli import main; sys.exit(main())"
# A test run started in the background hands down ignored signals.
TAKE_THE_TERMINAL = """
import fcntl, os, signal, sys, termios
for signum in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
    signal.signal(signum, signal.SIG_DFL)
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
os.execv(sys.argv[1], sys.argv[1:])
"""
MARKS_ON, MARKS_OFF = "\x1b[?2004h", "\x1b[?2004l"
TRACE = "why does this fail?\nTraceback (most recent call last):\n  File x\n/usr/lib/x.py\nValueError: bad"

# Records its instruction and changes a file. While `hold` exists it goes on working.
FAKE_CODEX = """#!{python}
import json, os, pathlib, sys, time
base = pathlib.Path(os.environ["FAKE_AGENT_DIR"])
instruction = " ".join(sys.argv).split("## Current instruction")[-1].strip()
with (base / "asked.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(instruction) + "\\n")
while (base / "hold").exists():
    time.sleep(0.02)
open("made.txt", "a").write("x")
pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).write_text("Suggested commit: feat: x\\nOVERSEER_NEXT: DONE\\n")
"""


class Terminal:
    """A program that controls a pseudo-terminal of its own. What it writes there is recorded."""

    def __init__(self, sb: Sandbox, argv: List[str], cols: int = 100, lines: int = 24) -> None:
        env = {**sb.env(), "PYTHONPATH": SRC_DIR, "PYTHONDONTWRITEBYTECODE": "1", "TERM": "xterm", "LANG": "en_US.UTF-8"}
        self.fd, program_side = pty.openpty()
        self.resize(cols, lines)
        streams = {name: program_side for name in ("stdin", "stdout", "stderr")}
        self._proc = subprocess.Popen(
            [sys.executable, "-c", TAKE_THE_TERMINAL, *argv], cwd=sb.repo, env=env, start_new_session=True, **streams
        )
        os.close(program_side)
        self.pid = self._proc.pid
        self._data = b""
        self._halt = threading.Event()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        while not self._halt.is_set():
            if select.select([self.fd], [], [], 0.02)[0]:
                try:
                    self._data += os.read(self.fd, 65536)
                except OSError:
                    return

    def resize(self, cols: int, lines: int) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", lines, cols, 0, 0))

    def output(self) -> bytes:
        return self._data

    def type(self, text: str) -> None:
        data = text.encode()
        while data:  # the terminal takes only so much at a time
            select.select([], [self.fd], [], 10)
            data = data[os.write(self.fd, data[:512]) :]

    def screen(self) -> str:
        return self._data.decode("utf-8", "replace")

    def line_editing_and_echo(self) -> bool:
        flags = termios.tcgetattr(self.fd)[3]
        return bool(flags & termios.ICANON) and bool(flags & termios.ECHO)

    def exit_code(self, seconds: float = 20.0) -> Optional[int]:
        """None while it runs."""
        wait_for(lambda: self._proc.poll() is not None, seconds)
        return self._proc.returncode

    def close(self) -> None:
        self._proc.kill()
        self._proc.wait()
        self._halt.set()
        self._reader.join(timeout=2)
        os.close(self.fd)


class Display:
    """What a person sees of the output: rows, wrapped at the last column and, when the width changes, wrapped
    again. It knows only the sequences that Overseer uses at the prompt; another one fails the test."""

    _TOKEN = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])|([^\x1b])", re.S)

    def __init__(self, cols: int, lines: int) -> None:
        self.cols, self.lines = cols, lines
        self._rows: List[List[str]] = [[]]  # cells, with "" after a wide character; rows that scrolled away stay
        self._goes_on = [False]  # whether the row is the rest of the one before, which had no room for it
        self._row = self._col = self._top = 0  # a column equal to `cols`: the next character wraps first
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._unread = ""

    def rows(self) -> List[str]:
        rows = ["".join(row) for row in self._rows]
        while len(rows) > self._row + 1 and not rows[-1]:
            rows.pop()
        return rows

    def visible_rows(self) -> List[str]:
        return self.rows()[self._top :]

    def feed(self, data: bytes) -> None:
        self._unread += self._decoder.decode(data)
        pos = 0
        for token in iter(lambda: self._TOKEN.match(self._unread, pos), None):
            pos = token.end()
            if token[3]:
                self._show(token[3])
            else:
                self._obey(token[1], token[2])
        self._unread = self._unread[pos:]

    def _obey(self, parameters: str, name: str) -> None:
        if name == "A":
            self._row = max(self._top, self._row - int(parameters or 1))
        elif name == "K" and parameters == "2":
            self._rows[self._row] = []
            self._goes_on[self._row : self._row + 2] = [False] * len(self._goes_on[self._row : self._row + 2])
        elif name == "J" and parameters in ("", "0"):
            del self._rows[self._row][self._col :], self._rows[self._row + 1 :], self._goes_on[self._row + 1 :]
        elif name != "m" and parameters not in ("?2004", "?1034"):  # bash sets the last one
            raise AssertionError(f"the display does not know ESC [ {parameters} {name}")

    def _show(self, ch: str) -> None:
        if ch == "\r":
            self._col = 0
        elif ch == "\n":
            self._down(goes_on=False)
        elif unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            wide = self._rows[self._row][self._col - 1] == ""
            self._rows[self._row][self._col - 1 - wide] += ch
            if ch == "\ufe0f" and not wide and self._col < self.cols:  # now an emoji, which takes two columns
                self._put(self._col, "")
        else:
            cells = [ch, ""] if unicodedata.east_asian_width(ch) in ("W", "F") else [ch]
            if self._col + len(cells) > self.cols:
                self._down(goes_on=True)
                self._col = 0
            for cell in cells:
                self._put(self._col, cell)

    def _put(self, col: int, cell: str) -> None:
        row = self._rows[self._row]
        row.extend(" " * (col - len(row)))
        row[col : col + 1] = [cell]
        self._col = col + 1

    def _down(self, *, goes_on: bool) -> None:
        self._row += 1
        if self._row == len(self._rows):
            self._rows.append([])
            self._goes_on.append(goes_on)
        self._goes_on[self._row] = goes_on
        self._top = max(self._top, self._row - self.lines + 1)

    def resize(self, cols: int, lines: int) -> None:
        rows, goes_on = self._rows[: len(self.rows())], self._goes_on
        assert (self._row, self._col) == (len(rows) - 1, len(rows[-1])), "the cursor is not after the last character"
        self._rows, self._goes_on, self._row, self._col, self._top = [[]], [False], 0, 0, 0
        self.cols, self.lines = cols, lines
        for number, row in enumerate(rows):
            if number and not goes_on[number]:
                self._down(goes_on=False)
                self._col = 0
            for col, cell in enumerate(row):
                if cell and self._col + (2 if row[col + 1 : col + 2] == [""] else 1) > cols:
                    self._down(goes_on=True)
                    self._col = 0
                self._put(self._col, cell)


@unittest.skipIf(pty is None, "needs pty")
class TerminalCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.sb = Sandbox(pathlib.Path(td.name))
        (self.sb.bin / "codex").write_text(FAKE_CODEX.format(python=sys.executable), encoding="utf-8")
        self.hold = self.sb.agent_dir / "hold"
        self.addCleanup(self.hold.unlink, missing_ok=True)

    def open(self, argv: List[str], **size: int) -> Terminal:
        self.term = Terminal(self.sb, argv, **size)
        self.addCleanup(self.term.close)
        return self.term

    def start(self, *args: str) -> Terminal:
        return self.open([sys.executable, "-c", OVERSEER, *args])

    def start_at_the_prompt(self) -> Terminal:
        term = self.start()
        self.wait_for("› ")
        return term

    def wait_for(self, text: str, times: int = 1) -> None:
        self.assertTrue(wait_for(lambda: self.term.screen().count(text) >= times), f"no {text!r} in {self.term.screen()[-1500:]!r}")

    def asked(self) -> List[str]:
        log = self.sb.agent_dir / "asked.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def assert_asked(self, *instructions: str, stopped: int = 0) -> None:
        """These turns ran, and no other before Overseer was back at the prompt. A `stopped` one has no answer."""
        self.assertTrue(wait_for(lambda: len(self.asked()) >= len(instructions)), self.term.screen()[-1500:])
        self.wait_for("  ┃ ", times=len(instructions) - stopped)
        self.assertTrue(wait_for(lambda: self.term.screen().endswith("\x1b[2K› ")), self.term.screen()[-1500:])
        self.term.type("\x04")
        self.assertEqual(self.term.exit_code(), 0, self.term.screen()[-1500:])
        self.assertEqual(self.asked(), list(instructions))


class TestPrompt(TerminalCase):
    def test_line_longer_than_what_the_terminal_edits_is_sent_whole(self) -> None:
        for size in (1100, 5000):
            with self.subTest(size=size):
                (self.sb.agent_dir / "asked.jsonl").unlink(missing_ok=True)
                self.start_at_the_prompt()
                line = "explain " + "x" * size
                self.term.type(line + "\r")
                self.assert_asked(line)

    def test_marked_paste_waits_for_enter_and_is_one_prompt(self) -> None:
        self.start_at_the_prompt()
        text = f"{TRACE}\n/stop\n!go left\n\tindented"
        self.term.type("look:\x1b[200~" + text.replace("\n", "\r") + "\x1b[201~")
        self.wait_for("indented")
        self.term.type(" ok?")
        self.wait_for("ok?")
        self.assertEqual(self.asked(), [])
        self.term.type("\r")
        self.assert_asked(f"look:{text} ok?")

    def test_paste_without_marks_is_one_prompt(self) -> None:
        self.start_at_the_prompt()
        self.term.type(TRACE + "\r")
        self.assert_asked(TRACE)

    def test_command_is_never_joined_to_what_comes_with_it(self) -> None:
        for typed, asked in (("fix it\rand test\r/pause\r", "fix it\nand test"), ("/switch codex\rfix it\r/pause\r", "fix it")):
            with self.subTest(typed=typed):
                (self.sb.agent_dir / "asked.jsonl").unlink(missing_ok=True)
                self.start_at_the_prompt()
                self.term.type(typed)
                self.wait_for("Pausing after this step")
                self.assert_asked(asked)

    def test_line_typed_after_enter_is_another_prompt(self) -> None:
        self.hold.touch()
        self.start_at_the_prompt()
        self.term.type("one\r")
        self.assertTrue(wait_for(lambda: self.asked() == ["one"]))
        self.term.type("two\r")
        self.wait_for('Queued: it runs after this turn')
        self.hold.unlink()
        self.assert_asked("one", "two")

    def test_paste_while_an_agent_works_is_one_queued_prompt(self) -> None:
        self.hold.touch()
        self.start_at_the_prompt()
        self.term.type("one\r")
        self.assertTrue(wait_for(lambda: self.asked() == ["one"]))
        self.wait_for(MARKS_ON, times=2)
        self.term.type("\x1b[200~" + TRACE.replace("\n", "\r") + "\x1b[201~\r")
        self.wait_for("Queued: it runs after this turn")
        self.hold.unlink()
        self.assert_asked("one", TRACE)

    def slow_agy(self) -> pathlib.Path:
        """A file. While it exists, `agy` does not answer, and whatever asks for the quotas waits."""
        slow = self.sb.agent_dir / "slow"
        self.addCleanup(slow.unlink, missing_ok=True)
        agy = self.sb.bin / "agy"
        agy.write_text(f"#!/bin/sh\nwhile [ -e {shlex.quote(str(slow))} ]; do sleep 0.05; done\nexit 1\n", encoding="utf-8")
        agy.chmod(0o755)
        return slow

    def forget_the_last_quotas(self) -> None:
        (self.sb.repo / ".overseer" / "agy_usage_cache.json").unlink()

    def type_while_busy(self, *keys: str) -> None:
        """Between two prompts, when nothing reads the keyboard."""
        slow = self.slow_agy()
        self.start_at_the_prompt()
        slow.touch()
        self.forget_the_last_quotas()
        self.term.type("/quotas\r")
        self.assertTrue(wait_for(self.term.line_editing_and_echo))
        for number, text in enumerate(keys):
            self.term.type(text)
            self.wait_for(f"end {number}")  # the terminal echoes it: it has it
        slow.unlink()

    def test_lines_typed_while_nothing_reads_them_are_separate_prompts(self) -> None:
        self.type_while_busy("fix the parser, end 0\r", "then add a test, end 1\r")
        self.assert_asked("fix the parser, end 0", "then add a test, end 1")

    def test_paste_without_marks_after_such_lines_is_still_one_prompt(self) -> None:
        self.hold.touch()
        self.type_while_busy("fix the parser, end 0\r", "then add a test, end 1\r")
        self.wait_for("Queued: it runs after this turn")
        self.term.type(TRACE + "\r")
        self.wait_for("number 2")
        self.hold.unlink()
        self.assert_asked("fix the parser, end 0", "then add a test, end 1", TRACE)

    def test_marked_paste_while_nothing_reads_it_is_one_prompt(self) -> None:
        self.type_while_busy("\x1b[200~fix the parser\rthen add a test, end 0\x1b[201~")
        self.wait_for("then add a test, end 0", times=2)
        self.term.type("\r")
        self.assert_asked("fix the parser\nthen add a test, end 0")

    def test_paste_without_marks_after_text_typed_while_busy_is_one_prompt(self) -> None:
        self.type_while_busy("look, end 0")
        self.wait_for("look, end 0", times=2)
        self.term.type(": " + TRACE + "\r")
        self.assert_asked("look, end 0: " + TRACE)

    def test_quotas_that_take_long_hold_back_neither_stop_nor_the_prompt(self) -> None:
        slow = self.slow_agy()
        self.hold.touch()
        self.start_at_the_prompt()
        self.term.type("one\r")
        self.assertTrue(wait_for(lambda: self.asked() == ["one"]))
        slow.touch()
        self.forget_the_last_quotas()
        self.term.type("/quotas\r/stop\r")
        self.wait_for("Stopped, as you asked")
        self.wait_for(MARKS_ON, times=3)
        self.term.type("half")
        self.wait_for("half")
        slow.unlink()
        self.wait_for("builds next", times=2)  # the first is from the start
        self.term.type(" done\r")
        self.hold.unlink()
        self.assert_asked("one", "half done", stopped=1)
        self.assertRegex(self.term.screen(), r"\r\x1b\[2K[^\x1b]*✦ Claude[^\x1b]*builds next[^\x1b]*\r\n› half")

    def test_editing_keys(self) -> None:
        self.start_at_the_prompt()
        self.term.type("drop this\x15fix the parzer\x7f\x7f\x7fser wrong word\x17\x17café\x1b[D\x1b[A\r")
        self.assert_asked("fix the parser café")
        self.assertIn("› fix the parser café", self.term.screen())


# Prints two lines, then asks again and again. SIGUSR1 stands for a message from another part of Overseer.
ASK = """
import signal
from overseer.ui import read_prompt, write_above_typing
signal.signal(signal.SIGUSR1, lambda *_: write_above_typing("a message"))
print("first line\\nsecond line", flush=True)
while True:
    try:
        entry = read_prompt("\x1b[1mask\x1b[0m \x1b[38;5;45m›\x1b[0m ")
    except EOFError:
        break
    print("got", len(entry), flush=True)
"""
PROMPT = "ask › "
SENTENCE = (
    "Refactor the parser so that it reads the file in chunks, do not touch the public API, keep the tests "
    "green, and explain in the end why each change was needed"
)


class TestPromptDrawing(TerminalCase):
    """At the prompt the whole text is in sight while it is typed, and there is one copy of it afterwards."""

    def ask(self, cols: int, lines: int = 24) -> None:
        self.open([sys.executable, "-c", ASK], cols=cols, lines=lines)
        self.display, self.fed = Display(cols, lines), 0
        self.sent = "first line\r\nsecond line\r\n"
        self.assert_shown("")

    def rows(self) -> List[str]:
        data = self.term.output()
        self.display.feed(data[self.fed :])
        self.fed = len(data)
        return self.display.rows()

    def assert_shown(self, typed: str) -> None:
        """Nothing but the earlier output, untouched, and the prompt with the text, wherever its rows end."""
        before = Display(self.display.cols, self.display.lines)
        before.feed(self.sent.encode())
        earlier = before.rows()[:-1]

        def shown() -> List[str]:
            rows = self.rows()
            return [*rows[: len(earlier)], "".join(rows[len(earlier) :])]

        wait_for(lambda: shown() == [*earlier, PROMPT + typed])
        self.assertEqual(shown(), [*earlier, PROMPT + typed])

    def send(self, text: str) -> None:
        """Enter leaves on the screen what a plain print of the text would."""
        self.term.type("\r")
        self.sent += f"{PROMPT}{text}\ngot {len(text)}\n".replace("\n", "\r\n")
        self.assert_transcript(self.sent + PROMPT)

    def assert_transcript(self, printed: str) -> None:
        expected = Display(self.display.cols, self.display.lines)
        expected.feed(printed.encode())
        wait_for(lambda: self.rows() == expected.rows())
        self.assertEqual(self.rows(), expected.rows())

    def test_text_longer_than_a_row(self) -> None:
        for cols in (80, 40):
            for text in (
                SENTENCE,
                "修复解析器，使其分块读取文件。" * 8,
                "naïve cafe\u0301 e\u0301\u0323 " * 12,
                "ship it 👍🏽 👩‍💻 ❤\ufe0f" * 12,
                "❤\ufe0f" * 60,
            ):
                with self.subTest(cols=cols, text=text):
                    self.ask(cols)
                    self.term.type(text)
                    self.assert_shown(text)
                    self.term.type("!")
                    self.assert_shown(text + "!")
                    self.send(text + "!")
                    self.term.type("next")
                    self.assert_shown("next")

    def test_every_length_around_the_last_column(self) -> None:
        for cols in (80, 40):
            for ch in ("x", "界"):
                with self.subTest(cols=cols, ch=ch):
                    self.ask(cols)
                    fits = (cols - len(PROMPT)) // (1 if ch == "x" else 2)
                    typed = ch * (fits - 3)
                    self.term.type(typed)
                    self.assert_shown(typed)
                    for _ in range(6):
                        self.term.type(ch)
                        typed += ch
                        self.assert_shown(typed)
                    self.term.type("\x7f" * 3)
                    self.assert_shown(typed[:-3])
                    self.send(typed[:-3])

    def test_text_that_gets_shorter(self) -> None:
        for cols in (80, 40):
            with self.subTest(cols=cols):
                self.ask(cols)
                self.term.type(SENTENCE)
                self.assert_shown(SENTENCE)
                self.term.type("\x7f" * 80)
                self.assert_shown(SENTENCE[:-80])
                self.term.type("\x17")
                self.assert_shown(SENTENCE[:-80].rpartition(" ")[0] + " ")
                self.term.type("\x15")
                self.assert_shown("")
                self.term.type("short")
                self.assert_shown("short")
                self.send("short")

    def test_pasted_lines(self) -> None:
        text = "why does this fail?\n\nTraceback:\n" + "  File parser.py " * 6 + "\nend"
        for cols in (80, 40):
            with self.subTest(cols=cols):
                self.ask(cols)
                self.term.type("\x1b[200~" + text.replace("\n", "\r") + "\x1b[201~")
                self.assert_shown(text.replace("\n", ""))
                self.assertEqual(self.rows()[2:5], [PROMPT + "why does this fail?", "", "Traceback:"])
                self.assertEqual(self.rows()[-1], "end")
                self.send(text)

    def test_text_taller_than_the_screen(self) -> None:
        for cols in (80, 40):
            with self.subTest(cols=cols):
                self.ask(cols, lines=8)
                text = " ".join(f"word{n}" for n in range(400))
                self.term.type(text)
                self.assertTrue(wait_for(lambda: self.rows()[-1].endswith("word399")), self.rows()[-8:])
                for key in "abc":
                    self.term.type(key)
                    text += key
                    self.assertTrue(wait_for(lambda: "".join(self.rows()).endswith(text[-20:])), self.rows()[-8:])
                    first, *others = self.display.visible_rows()
                    self.assertEqual((len(others), first), (7, PROMPT + "…"))
                    self.assertTrue(text.endswith("".join(others)))
                self.assertEqual(self.rows()[:2], ["first line", "second line"])
                self.assertEqual("".join(self.rows()).count("word399"), 1)
                self.send(text)

    def test_window_that_changes_its_width_between_two_keys(self) -> None:
        for text in (SENTENCE, "修复解析器，使其分块读取文件。" * 5):
            for before, after in ((80, 47), (47, 80), (40, 20)):
                with self.subTest(text=text, before=before, after=after):
                    self.ask(before)
                    self.term.type(text)
                    self.assert_shown(text)
                    self.term.resize(after, 24)
                    self.display.resize(after, 24)
                    self.term.type("!")
                    self.assert_shown(text + "!")
                    self.send(text + "!")

    def test_message_above_a_text_of_several_rows(self) -> None:
        self.ask(40)
        self.term.type(SENTENCE)
        self.assert_shown(SENTENCE)
        os.kill(self.term.pid, signal.SIGUSR1)
        self.sent += "a message\r\n"
        self.assert_shown(SENTENCE)
        self.send(SENTENCE)

    def test_leaving_keeps_the_text_on_the_screen(self) -> None:
        self.ask(40)
        self.term.type(SENTENCE)
        self.assert_shown(SENTENCE)
        self.term.type("\x03")
        self.assertIsNotNone(self.term.exit_code())
        self.assertEqual("".join(self.rows()).count("Refactor the parser"), 1)


class TestTerminalIsGivenBack(TerminalCase):
    def assert_given_back(self) -> None:
        self.assertTrue(self.term.line_editing_and_echo())
        self.assertGreater(self.term.screen().rfind(MARKS_OFF), self.term.screen().rfind(MARKS_ON))

    def test_every_way_out_of_the_prompt(self) -> None:
        for keys, signum, code in (
            ("\x04", None, 0),
            ("half a line\x03", None, 0),
            ("/exit\r", None, 0),
            ("half a line", signal.SIGTERM, 128 + signal.SIGTERM),
            ("", signal.SIGHUP, 128 + signal.SIGHUP),
        ):
            with self.subTest(keys=keys, signal=signum):
                self.start_at_the_prompt()
                self.assertFalse(self.term.line_editing_and_echo())
                self.term.type(keys)
                if signum:
                    if keys:
                        self.wait_for(keys)
                    os.kill(self.term.pid, signum)
                self.assertEqual(self.term.exit_code(), code)
                self.assert_given_back()
        self.assertEqual(self.asked(), [])

    def test_after_a_turn_and_in_the_middle_of_one(self) -> None:
        self.hold.touch()
        for signum, code in ((signal.SIGINT, 0), (signal.SIGTERM, 128 + signal.SIGTERM)):
            with self.subTest(signal=signum):
                self.start_at_the_prompt()
                self.term.type("one\r")
                self.wait_for(MARKS_ON, times=2)
                os.kill(self.term.pid, signum)
                if signum == signal.SIGINT:  # back to the prompt
                    self.wait_for("Interrupted")
                    self.wait_for(MARKS_ON, times=3)
                    self.term.type("\x04")
                self.assertEqual(self.term.exit_code(), code)
                self.assert_given_back()


class TestJobControl(TerminalCase):
    def start_shell(self) -> Terminal:
        term = self.open(["/bin/bash", "--norc", "--noprofile", "-i"])
        term.type("bind 'set enable-bracketed-paste off'\r")  # a new bash has marks of its own, which are not those of Overseer
        term.type("PS1='shell'$((40+2))'> '\r")
        self.wait_for("shell42> ")
        return term

    def overseer_command(self, *args: str) -> str:
        return shlex.join([sys.executable, "-c", OVERSEER, *args])

    def job_pid(self) -> int:
        pid_file = self.sb.root / "pid"
        self.assertTrue(wait_for(lambda: pid_file.exists() and pid_file.read_text().strip() != ""), self.term.screen())
        return int(pid_file.read_text())

    def state(self, pid: int) -> str:
        return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()

    def commits(self) -> int:
        return int(subprocess.run(["git", "-C", str(self.sb.repo), "rev-list", "--count", "HEAD"], capture_output=True, text=True, check=True).stdout)

    def test_loop_in_the_background_goes_on_while_the_shell_is_used(self) -> None:
        log = shlex.quote(str(self.sb.root / "log"))
        # With the terminal as its output, it goes on to the prompt at the end, and stops because it asks there.
        for redirection, end in ((f"> {log} 2>&1", ""), ("", "T")):
            with self.subTest(redirection=redirection):
                (self.sb.agent_dir / "asked.jsonl").unlink(missing_ok=True)
                before = self.commits()
                self.hold.touch()
                self.start_shell()
                loop = self.overseer_command("--no-review", "--no-push", "continue", "goal")
                self.term.type(f"{loop} {redirection} & echo $! > {shlex.quote(str(self.sb.root / 'pid'))}\r")
                self.assertTrue(wait_for(lambda: len(self.asked()) == 1), self.term.screen()[-1500:])
                pid = self.job_pid()
                self.addCleanup(self.end, pid)
                self.term.type("echo typed$((40+2))\r")
                self.wait_for("typed42")  # the shell got the line, and Overseer nothing
                time.sleep(0.5)
                self.assertNotIn("T", self.state(pid))
                self.hold.unlink()
                self.assertTrue(wait_for(lambda: self.state(pid)[:1] == end), self.term.screen()[-1500:])
                self.assertEqual(self.commits(), before + 1)

    def end(self, pid: int) -> None:
        if self.state(pid):
            os.kill(pid, signal.SIGKILL)
            wait_for(lambda: self.state(pid)[:1] in ("", "Z"))

    def test_ctrl_z_gives_the_terminal_to_the_shell_and_fg_takes_it_again(self) -> None:
        self.start_shell()
        self.term.type(self.overseer_command() + "\r")
        self.wait_for("› ")
        self.term.type("half")
        self.wait_for("half")
        shells = self.term.screen().count("shell42> ")
        self.term.type("\x1a")
        self.wait_for("shell42> ", times=shells + 1)
        self.assertGreater(self.term.screen().rfind(MARKS_OFF), self.term.screen().rfind(MARKS_ON))
        prompts, marks = self.term.screen().count("› half"), self.term.screen().count(MARKS_ON)
        self.term.type("fg\r")
        self.wait_for("› half", times=prompts + 1)
        self.wait_for(MARKS_ON, times=marks + 1)
        self.term.type(" done\r")
        self.wait_for("  ┃ ")
        self.assertEqual(self.asked(), ["half done"])

    def test_what_the_shell_wrote_in_between_is_not_erased(self) -> None:
        self.start_shell()
        self.term.type(self.overseer_command() + "\r")
        self.wait_for("› ")
        self.term.type(SENTENCE)
        self.wait_for("change was needed")
        shells = self.term.screen().count("shell42> ")
        self.term.type("\x1a")
        self.wait_for("shell42> ", times=shells + 1)
        self.term.type("echo one$((1+1))\r")
        self.wait_for("shell42> ", times=shells + 2)
        self.term.type("fg\r")
        self.wait_for("change was needed", times=2)
        display = Display(100, 24)
        display.feed(re.sub(rb"\x1b\[H|\x1b\[2J|\x1b\][^\x07]*\x07", b"", self.term.output()))
        rows = display.rows()
        typed = "› " + SENTENCE
        back = rows.index("shell42> fg")
        self.assertIn(typed, "".join(rows[:back]))
        self.assertEqual(rows[back - 2 : back], ["shell42> echo one$((1+1))", "one2"])
        self.assertEqual("".join(rows[back + 1 :]), self.overseer_command() + typed)


if __name__ == "__main__":
    unittest.main()
