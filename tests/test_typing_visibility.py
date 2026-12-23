"""What the user types while Overseer works stays visible, and does not go away without a word.

A pseudo-terminal stands for stdin, and for the output where a test says so. The providers are short Python scripts
that the real ProviderAdapter.run() executes.
"""

from __future__ import annotations

import io
import os
import pathlib
import re
import select
import sys
import tempfile
import threading
import time
import unittest
from typing import Callable, Dict, List
from unittest import mock

try:
    import pty
    import termios
except ImportError:  # pragma: no cover
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter

from tests.helpers import NOW, agy_json, setup_repo, wait_for


class ScriptAdapter(ProviderAdapter):
    """The real run(), with a short Python script for a CLI."""

    def __init__(self, name: str, repo_root: pathlib.Path, code_fn: Callable[[int, pathlib.Path, pathlib.Path], str], seen_prompts: List[str]) -> None:
        super().__init__(repo_root, dict(os.environ))
        self.name = name
        self._code_fn = code_fn
        self._seen_prompts = seen_prompts

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[override]
        self._seen_prompts.append(pathlib.Path(prompt_path).read_text(encoding="utf-8"))
        return [sys.executable, "-c", self._code_fn(len(self._seen_prompts), pathlib.Path(prompt_path), pathlib.Path(out_path))]


class _Pump(threading.Thread):
    """Reads all that arrives at the master side of the ptys, so that nothing blocks and it can be looked at
    later."""

    def __init__(self, fds: List[int]) -> None:
        super().__init__(daemon=True)
        self.fds = list(fds)
        self.data: Dict[int, bytes] = {fd: b"" for fd in fds}
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.is_set():
            try:
                ready, _, _ = select.select(self.fds, [], [], 0.05)
            except (OSError, ValueError):
                return
            for fd in ready:
                try:
                    self.data[fd] += os.read(fd, 65536)
                except OSError:
                    pass

    def text(self, fd: int) -> str:
        return self.data[fd].decode("utf-8", "replace")

    def stop(self) -> None:
        self._halt.set()
        self.join(timeout=1)


_CTRL_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\r|\n|\x1b|[^\x1b\r\n]+")


def _scrollback(data: str) -> List[str]:
    """A minimal terminal: returns the lines left on the screen. What `\\r` and erase-line overwrite, as a
    frame of the spinner, does not count."""
    lines: List[str] = []
    cur: List[str] = []
    col = 0
    for m in _CTRL_RE.finditer(data):
        tok = m.group(0)
        if tok == "\n":
            lines.append("".join(cur))
            cur, col = [], 0
        elif tok == "\r":
            col = 0
        elif tok.startswith("\x1b["):
            if tok.endswith("K"):
                mode = tok[2:-1]
                if mode == "2":
                    cur = []
                elif mode in ("", "0"):
                    del cur[col:]
        elif tok.startswith("\x1b"):
            continue
        else:
            for ch in tok:
                if col < len(cur):
                    cur[col] = ch
                else:
                    cur.extend(" " * (col - len(cur)))
                    cur.append(ch)
                col += 1
    if cur:
        lines.append("".join(cur))
    return lines


class _Session:
    """An Overseer whose stdin is a pty, and whose output is a pty (out_tty=True) or a StringIO (redirected
    stdout)."""

    def __init__(self, td: str, code_fn, *, out_tty: bool, no_color: bool, **cfg) -> None:
        self.root = pathlib.Path(td)
        self.repo, self.home, self.env = setup_repo(self.root)
        self.m_in, self.s_in = pty.openpty()
        self.fds = [self.m_in]
        self._to_close = [self.m_in, self.s_in]
        if out_tty:
            self.m_out, s_out = pty.openpty()
            self.out = os.fdopen(s_out, "w", closefd=False)
            self.fds.append(self.m_out)
            self._to_close += [self.m_out, s_out]
        else:
            self.m_out = -1
            self.out = io.StringIO()
        self.out_tty = out_tty
        self.stdin_stream = os.fdopen(self.s_in, "r", closefd=False)
        self.provider_prompts: List[str] = []
        adapters = {n: ScriptAdapter(n, self.repo, code_fn, self.provider_prompts) for n in ("claude", "codex", "antigravity")}
        self.ov = Overseer(
            OverseerConfig(repo_root=self.repo, **cfg),
            out_stream=self.out,
            home_dir=self.home,
            base_env=self.env,
            adapters=adapters,
            agy_usage_runner=lambda _e: (0, agy_json(90.0, 95.0)),
            now_fn=lambda: NOW,
        )
        env = dict(os.environ)
        env.pop("NO_COLOR", None)
        if no_color:
            env["NO_COLOR"] = "1"
        self._patches = [mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stdin", self.stdin_stream)]
        self.pump = _Pump(self.fds)

    def __enter__(self) -> "_Session":
        for p in self._patches:
            p.start()
        self.pump.start()
        return self

    def __exit__(self, *exc) -> None:
        time.sleep(0.15)
        self.pump.stop()
        for p in reversed(self._patches):
            p.stop()
        try:
            self.stdin_stream.close()
        except OSError:
            pass
        if self.out_tty:
            try:
                self.out.close()
            except OSError:
                pass
        for fd in self._to_close:
            try:
                os.close(fd)
            except OSError:
                pass

    def echoed(self) -> str:
        """What the terminal itself (the kernel) echoed for the keys that were typed."""
        return self.pump.text(self.m_in)

    def screen(self) -> str:
        return self.pump.text(self.m_out) if self.out_tty else self.out.getvalue()


def _provider_waits(marker: pathlib.Path, release: pathlib.Path) -> str:
    """The code of the fake provider: it says that the turn began, and ends it only when the test lets it."""
    return (
        "import time, pathlib\n"
        f"pathlib.Path({str(marker)!r}).write_text('x')\n"
        "deadline = time.monotonic() + 10\n"
        f"while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline: time.sleep(0.02)\n"
    )


@unittest.skipIf(pty is None, "needs a pty")
class TestTypingVisibility(unittest.TestCase):
    def _type_during_turn(self, *, out_tty: bool, no_color: bool) -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as td:
            marker = pathlib.Path(td) / "turn_started"
            release = pathlib.Path(td) / "turn_may_end"

            def code(_n: int, _prompt: pathlib.Path, outp: pathlib.Path) -> str:
                return (
                    _provider_waits(marker, release)
                    + f"pathlib.Path({str(outp)!r}).write_text('done\\nOVERSEER_NEXT: DONE\\n')\n"
                )

            with _Session(td, code, out_tty=out_tty, no_color=no_color, auto_commit=False, cross_review=False, run_verify=False) as s:

                def typist() -> None:
                    try:
                        if wait_for(marker.exists, 8.0):
                            os.write(s.m_in, b"abc def")
                            wait_for(lambda: "abc def" in s.echoed() or "abc def" in s.screen(), 3.0)
                    finally:
                        release.touch()

                th = threading.Thread(target=typist, daemon=True)
                th.start()
                outcomes = s.ov.run_autonomous_loop("goal", max_steps=1, draw_header=False)
                th.join(timeout=3)
                time.sleep(0.2)
                self.assertTrue(outcomes and outcomes[0].ok)
                self.assertTrue(marker.exists())
                return s.echoed(), s.screen()

    def test_typing_is_visible_on_tty_with_no_color(self) -> None:
        """In the preview or by the echo of the terminal."""
        echoed, screen = self._type_during_turn(out_tty=True, no_color=True)
        self.assertTrue(
            "abc def" in echoed or "abc def" in screen,
            f"echo of the terminal={echoed!r}; preview={'abc def' in screen}",
        )

    def test_typing_is_visible_when_stdout_is_redirected(self) -> None:
        """With nowhere to draw a preview, the echo of the terminal stays on."""
        echoed, screen = self._type_during_turn(out_tty=False, no_color=False)
        self.assertTrue(
            "abc def" in echoed or "abc def" in screen,
            f"echo of the terminal={echoed!r}; preview={'abc def' in screen}",
        )

    def test_typing_is_visible_while_no_spinner_is_running(self) -> None:
        """Here during the query of the usage, before the turn: the echo is off already, and no spinner is
        drawn. The text appears within 1 s."""
        with tempfile.TemporaryDirectory() as td:

            def code(_n: int, _prompt: pathlib.Path, outp: pathlib.Path) -> str:
                return f"import pathlib\npathlib.Path({str(outp)!r}).write_text('done\\nOVERSEER_NEXT: DONE\\n')\n"

            with _Session(td, code, out_tty=True, no_color=False, auto_commit=False, cross_review=False, run_verify=False) as s:
                in_probe = threading.Event()
                release = threading.Event()
                seen = {"visible": False, "typed": False}

                def slow_agy(_env: Dict[str, str]) -> tuple[int, str]:
                    in_probe.set()
                    release.wait(timeout=2.5)  # a slow `agy usage --json` (Overseer waits for the real one for up to 20 s)
                    return 0, agy_json(90.0, 95.0)

                s.ov._agy_usage_runner = slow_agy  # where the constructor takes it: agy_usage_runner=

                def typist() -> None:
                    try:
                        if not in_probe.wait(timeout=8):
                            return
                        time.sleep(0.2)
                        os.write(s.m_in, b"abc def")
                        seen["typed"] = True
                        seen["visible"] = wait_for(lambda: "abc def" in s.echoed() or "abc def" in s.screen(), 1.0)
                    finally:
                        release.set()

                th = threading.Thread(target=typist, daemon=True)
                th.start()
                s.ov.run_autonomous_loop("goal", max_steps=1, draw_header=False)
                th.join(timeout=4)
                self.assertTrue(seen["typed"], "the slow query of the usage did not run")
                self.assertTrue(seen["visible"], "the text typed while there was no spinner stayed invisible for more than 1 s")

    def test_unsent_text_is_not_silently_dropped_when_turn_ends(self) -> None:
        """It is at the next prompt, or in a later prompt of the provider, or a notice on the screen quotes
        it."""
        with tempfile.TemporaryDirectory() as td:
            marker = pathlib.Path(td) / "turn_started"
            release = pathlib.Path(td) / "turn_may_end"

            def code(n: int, _prompt: pathlib.Path, outp: pathlib.Path) -> str:
                if n == 1:
                    return (
                        _provider_waits(marker, release)
                        + f"pathlib.Path({str(outp)!r}).write_text('RESPONSE-ONE\\n')\n"
                    )
                return f"import pathlib\npathlib.Path({str(outp)!r}).write_text('RESPONSE-LATER\\n')\n"

            with _Session(td, code, out_tty=True, no_color=False, auto_commit=False, cross_review=False, run_verify=False) as s:
                asked: List[str] = []

                def input_fn(prompt: str) -> str:
                    asked.append(prompt)
                    if len(asked) > 6:
                        raise EOFError
                    return "first task" if len(asked) == 1 else "/exit"

                def typist() -> None:
                    try:
                        if wait_for(marker.exists, 8.0):
                            os.write(s.m_in, b"zzunsent words")
                            wait_for(lambda: "zzunsent words" in s.screen(), 3.0)
                    finally:
                        release.touch()

                th = threading.Thread(target=typist, daemon=True)
                th.start()
                rc = s.ov.run_repl(input_fn, draw_initial_header=False)
                th.join(timeout=3)
                time.sleep(0.2)
                screen = s.screen()

            self.assertEqual(rc, 0)
            self.assertIn("RESPONSE-ONE", screen)
            self.assertIn("zzunsent", screen)
            carried_to_prompt = any("zzunsent" in p for p in asked[1:])
            carried_to_provider = any("zzunsent" in p for p in s.provider_prompts[1:])
            left_on_screen = any("zzunsent" in line for line in _scrollback(screen))
            self.assertTrue(
                carried_to_prompt or carried_to_provider or left_on_screen,
                "the text that was typed and not sent went away with the turn",
            )


if __name__ == "__main__":
    unittest.main()
