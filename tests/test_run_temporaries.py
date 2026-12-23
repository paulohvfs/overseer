"""The temporary files of a turn never outlive `run()`, however it ends."""

from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import List, Optional
from unittest import mock

from overseer import providers
from overseer.providers import ProviderAdapter

SRC = pathlib.Path(providers.__file__).resolve().parents[1]

# Prints on both streams, creates the file argv[1] and stays there.
WAITING_CLI = """
import pathlib, sys, time
print("partial answer", flush=True)
print("partial diagnostics", file=sys.stderr, flush=True)
pathlib.Path(sys.argv[1]).touch()
time.sleep(60)
"""

# An Overseer that only runs one turn of the CLI above.
OVERSEER = """
import pathlib, signal, sys
from overseer.providers import ProviderAdapter
# A test run started in the background hands down an ignored SIGINT.
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
class Adapter(ProviderAdapter):
    name = "fake"
    cli_writes_log = True
    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
        return [sys.executable, "-c", sys.argv[2], sys.argv[3]]
root = pathlib.Path(sys.argv[1])
Adapter(root, {}).run("chat", root / "prompt.md", root / "runs" / "out.md", timeout=60)
"""


class Adapter(ProviderAdapter):
    name = "fake"

    def __init__(self, root: pathlib.Path, cmd: List[str], *, cli_writes_log: bool) -> None:
        super().__init__(root, {})
        self._cmd = cmd
        self.cli_writes_log = cli_writes_log

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        return self._cmd


class CtrlCOnceReady(threading.Event):
    """Stands for the user: presses Ctrl+C in the middle of the turn, once the CLI has printed."""

    def __init__(self, ready: pathlib.Path) -> None:
        super().__init__()
        self._ready = ready

    def is_set(self) -> bool:
        if self._ready.exists():
            raise KeyboardInterrupt
        return False


class TestRunTemporaries(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.prompt = self.root / "prompt.md"
        self.prompt.write_text("hi", encoding="utf-8")
        self.out = self.root / "runs" / "out.md"
        self.log = pathlib.Path(f"{self.out}.log")
        self.ready = self.root / "ready"

    def files(self) -> List[str]:
        return sorted(p.name for p in self.out.parent.iterdir())

    def interrupt(self, *, cli_writes_log: bool) -> None:
        self.ready.unlink(missing_ok=True)
        cmd = [sys.executable, "-c", WAITING_CLI, str(self.ready)]
        with self.assertRaises(KeyboardInterrupt):
            Adapter(self.root, cmd, cli_writes_log=cli_writes_log).run(
                "chat", self.prompt, self.out, timeout=60, cancel_event=CtrlCOnceReady(self.ready)
            )

    def test_ctrl_c_leaves_only_the_answer_file_and_the_log(self) -> None:
        for cli_writes_log in (False, True):
            with self.subTest(cli_writes_log=cli_writes_log):
                self.interrupt(cli_writes_log=cli_writes_log)
                self.assertEqual(self.files(), ["out.md", "out.md.log"])

    def test_ctrl_c_keeps_the_partial_output_in_the_log(self) -> None:
        for cli_writes_log in (False, True):
            with self.subTest(cli_writes_log=cli_writes_log):
                self.interrupt(cli_writes_log=cli_writes_log)
                log = self.log.read_text(encoding="utf-8")
                self.assertIn("partial answer", log)
                self.assertIn("partial diagnostics", log)
                self.assertEqual(self.out.read_text(encoding="utf-8"), "")

    def test_second_ctrl_c_while_the_cli_is_being_stopped(self) -> None:
        stop = providers.stop_process_tree

        def interrupted_stop(proc: "subprocess.Popen[str]") -> None:
            stop(proc)
            raise KeyboardInterrupt

        with mock.patch.object(providers, "stop_process_tree", interrupted_stop):
            self.interrupt(cli_writes_log=True)
        self.assertEqual(self.files(), ["out.md", "out.md.log"])

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_signals_that_end_overseer(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                self.ready.unlink(missing_ok=True)
                overseer = subprocess.Popen(
                    [sys.executable, "-c", OVERSEER, str(self.root), WAITING_CLI, str(self.ready)],
                    env={**os.environ, "PYTHONPATH": str(SRC)},
                    stderr=subprocess.DEVNULL,
                )
                try:
                    deadline = time.monotonic() + 15
                    while not self.ready.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(self.ready.exists(), "the CLI did not start")
                    overseer.send_signal(signum)
                    self.assertNotEqual(overseer.wait(timeout=15), 0)
                finally:
                    if overseer.poll() is None:
                        overseer.kill()
                        overseer.wait()
                self.assertEqual(self.files(), ["out.md", "out.md.log"])

    def test_unexpected_error_when_launching(self) -> None:
        adapter = Adapter(self.root, [sys.executable, "-c", "pass"], cli_writes_log=True)
        with mock.patch.object(providers.subprocess, "Popen", side_effect=RuntimeError("no more threads")):
            with self.assertRaises(RuntimeError):
                adapter.run("chat", self.prompt, self.out, timeout=60)
        self.assertEqual(self.files(), ["out.md", "out.md.log"])

    @unittest.skipUnless(os.name == "posix", "an open file cannot be replaced on Windows")
    def test_error_when_recording_the_output(self) -> None:
        code = "import os, sys; print('answer'); os.remove(sys.argv[1]); os.mkdir(sys.argv[1])"
        for cli_writes_log in (False, True):
            with self.subTest(cli_writes_log=cli_writes_log):
                adapter = Adapter(self.root, [sys.executable, "-c", code, str(self.log)], cli_writes_log=cli_writes_log)
                with self.assertRaises(OSError):
                    adapter.run("chat", self.prompt, self.out, timeout=60)
                self.assertEqual(self.files(), ["out.md", "out.md.log"])
                self.log.rmdir()


if __name__ == "__main__":
    unittest.main()
