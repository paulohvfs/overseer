"""SIGTERM, SIGHUP and SIGQUIT (Ctrl+\\) end Overseer like an error does: what it was running stops, and the lock goes."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from typing import List, Tuple
from unittest import mock

import overseer
from overseer import cli, providers
from overseer.state import OverseerStore

from tests.helpers import Sandbox, alive, is_running, wait_for

SRC_DIR = str(pathlib.Path(overseer.__file__).resolve().parents[1])
# The handlers are set first: a test run started with `&` or `nohup` hands down ignored signals.
LAUNCHER = """
import signal, sys
for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
    signal.signal(signum, signal.SIG_DFL)
signal.signal(signal.SIGINT, signal.default_int_handler)
from overseer.cli import main
sys.exit(main())
"""
SLEEPS = "exec sleep 60"
IGNORES_SIGTERM = "trap '' TERM\nn=0\nwhile [ $n -lt 60 ]; do n=$((n+1)); sleep 1; done"  # not for ever: nobody ends it when the test is killed


class RunningCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.sb = Sandbox(pathlib.Path(td.name))
        self.sb.reply("codex", "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", touch=True)
        self.pidfile = self.sb.root / "child.pid"

    def _script(self, path: pathlib.Path, body: str) -> pathlib.Path:
        path.write_text(f"#!/bin/sh\necho $$ > {shlex.quote(str(self.pidfile))}\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def _until_the_child_runs(self) -> Tuple["subprocess.Popen[bytes]", int]:
        """Runs `overseer continue` until what `_script` wrote is running, and returns that one's pid too."""
        log_path = self.sb.root / "overseer.log"
        with log_path.open("w", encoding="utf-8") as log:
            proc = subprocess.Popen(
                [sys.executable, "-c", LAUNCHER, "--no-review", "continue", "goal", "--max-steps", "1"],
                cwd=self.sb.repo,
                env={**self.sb.env(), "PYTHONPATH": SRC_DIR, "PYTHONDONTWRITEBYTECODE": "1"},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.addCleanup(self._kill_group, proc.pid)
        started = wait_for(lambda: self.pidfile.exists() and bool(self.pidfile.read_text().strip()) or proc.poll() is not None)
        self.assertTrue(started and proc.poll() is None, log_path.read_text(encoding="utf-8"))
        child = int(self.pidfile.read_text())
        self.addCleanup(self._kill_group, os.getpgid(child))
        self.assertTrue((self.sb.repo / ".overseer" / "lock.json").exists())
        return proc, child

    def _signal_while_the_child_runs(self, *signals: int, gap: float = 0.5) -> Tuple[int, int]:
        """Sends the signals once the child is there: (exit code, child's pid)."""
        proc, child = self._until_the_child_runs()
        for signum in signals:
            os.kill(proc.pid, signum)
            time.sleep(gap)
        return proc.wait(timeout=15), child

    @staticmethod
    def _kill_group(pgid: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)


@unittest.skipUnless(os.name == "posix", "POSIX signals")
class TestSignalsStopWhatIsRunning(RunningCase):
    def _assert_nothing_is_left(self, child: int) -> None:
        self.assertTrue(wait_for(lambda: not alive(child), 3.0), "the child outlived Overseer")
        self.assertFalse((self.sb.repo / ".overseer" / "lock.json").exists(), "the repository is still locked")

    def test_git_command_in_progress(self) -> None:
        self._script(self.sb.repo / ".git" / "hooks" / "pre-commit", SLEEPS)
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            with self.subTest(signal=signum.name):
                self.pidfile.unlink(missing_ok=True)
                code, child = self._signal_while_the_child_runs(signum)
                self.assertEqual(code, 128 + signum)
                self._assert_nothing_is_left(child)
                self.assertFalse((self.sb.repo / ".git" / "index.lock").exists(), "git was not left to clean up")

    def test_verify_command_in_progress(self) -> None:
        self.sb.write_config({"verify_command": shlex.quote(str(self._script(self.sb.root / "verify", SLEEPS)))})
        code, child = self._signal_while_the_child_runs(signal.SIGTERM)
        self.assertEqual(code, 128 + signal.SIGTERM)
        self._assert_nothing_is_left(child)

    def test_command_that_the_verify_command_started_in_a_session_of_its_own(self) -> None:
        self._script(self.sb.root / "server", SLEEPS)
        detached = "import subprocess, sys; subprocess.Popen(sys.argv[1], start_new_session=True).wait()"
        self.sb.write_config({"verify_command": shlex.join([sys.executable, "-c", detached, str(self.sb.root / "server")])})
        _code, child = self._signal_while_the_child_runs(signal.SIGTERM)
        self._assert_nothing_is_left(child)

    def test_more_signals_do_not_cut_the_cleanup_short(self) -> None:
        verify = self._script(self.sb.root / "verify", IGNORES_SIGTERM)
        self.sb.write_config({"verify_command": shlex.quote(str(verify))})
        cases = (
            ((signal.SIGTERM, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGINT), 128 + signal.SIGTERM),
            ((signal.SIGINT, signal.SIGTERM), 128 + signal.SIGTERM),
            ((signal.SIGINT, signal.SIGINT), cli.EXIT_INTERRUPTED),
        )
        for signals, expected in cases:
            with self.subTest(signals=[s.name for s in signals]):
                self.pidfile.unlink(missing_ok=True)
                code, child = self._signal_while_the_child_runs(*signals)
                self.assertEqual(code, expected)
                self._assert_nothing_is_left(child)


@unittest.skipUnless(os.name == "posix", "POSIX signals")
class TestAgentOfAnOverseerThatWasKilled(RunningCase):
    """SIGKILL gives Overseer no chance to stop it: the next run does, before a second agent works beside it."""

    NOTICE = "still worked for an earlier run, which was killed"

    def _next_run(self) -> str:
        code, out, err = self.sb.run_cli(["--no-review", "continue", "goal", "--max-steps", "1"])
        self.assertEqual(code, 0, out + err)
        return out

    def test_the_next_run_stops_it_and_what_it_started(self) -> None:
        tool = self.sb.root / "tool.pid"
        detached = f"import os, subprocess; p = subprocess.Popen(['sleep', '60'], start_new_session=True); open({str(tool)!r}, 'w').write(str(p.pid)); p.wait()"
        self._script(self.sb.bin / "codex", f"echo half > half.txt\n{shlex.quote(sys.executable)} -c {shlex.quote(detached)} &\nwait")
        proc, agent = self._until_the_child_runs()
        store = OverseerStore(self.sb.repo)
        self.assertTrue(wait_for(lambda: tool.exists() and bool(tool.read_text()) and bool((store.get_open_turn() or {}).get("agent"))))
        started = int(tool.read_text())
        self.addCleanup(self._kill_group, started)
        proc.kill()
        proc.wait(timeout=15)
        self.assertTrue(is_running(agent) and is_running(started))

        self.sb.add_bin("codex")
        self.assertIn(f"Codex {self.NOTICE} (PID {agent})", self._next_run())
        self.assertFalse(is_running(agent) or is_running(started))
        committed = subprocess.run(["git", "-C", str(self.sb.repo), "show", "--name-only", "--format=", "HEAD"], capture_output=True, text=True, check=True)
        self.assertIn("half.txt", committed.stdout.split())
        self.assertNotIn(self.NOTICE, self._next_run())

    def test_another_process_with_its_number_is_left_alone(self) -> None:
        with subprocess.Popen(["sleep", "60"], start_new_session=True) as other:
            self.addCleanup(self._kill_group, other.pid)
            turn = {"head": "", "branches": None, "tree": None, "authors": ["codex"], "writes": True}
            OverseerStore(self.sb.repo).set_open_turn({**turn, "agent": {"pid": other.pid, "start": "at another time"}})
            self.assertNotIn(self.NOTICE, self._next_run())
            self.assertIsNone(other.poll())
            other.kill()


@unittest.skipUnless(os.name == "posix", "POSIX signals")
class TestTerminationHandlers(unittest.TestCase):
    SIGNALS = (signal.SIGINT, signal.SIGTERM, *(getattr(signal, name, signal.SIGTERM) for name in ("SIGHUP", "SIGQUIT")))

    def setUp(self) -> None:
        for signum in self.SIGNALS:
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
            signal.signal(signum, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.default_int_handler)

    def _handlers(self) -> List[object]:
        return [signal.getsignal(signum) for signum in self.SIGNALS]

    def test_terminal_is_restored_and_the_previous_handlers_come_back(self) -> None:
        before = self._handlers()
        restore = mock.Mock()
        with self.assertRaises(SystemExit) as ctx:
            with providers.exit_on_termination(restore):
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(1)
        self.assertEqual(ctx.exception.code, 128 + signal.SIGTERM)
        restore.assert_called_once_with()
        self.assertEqual(self._handlers(), before)

    def test_signals_ignored_by_whoever_started_overseer_stay_ignored(self) -> None:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # nohup
        with providers.exit_on_termination():
            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)
            self.assertNotEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_process_that_lost_the_first_exception_can_still_be_ended(self) -> None:
        def send() -> None:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.05)

        with providers.exit_on_termination():
            with self.assertRaises(SystemExit):
                send()
            send()  # ignored: the cleanup may be running
            with mock.patch.object(providers, "TERMINATION_GRACE_SECONDS", 0.0), self.assertRaises(SystemExit):
                send()

    def test_waiting_at_the_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sb = Sandbox(pathlib.Path(td))
            out = io.StringIO()

            def prompt(_text: str) -> str:
                os.kill(os.getpid(), signal.SIGHUP)
                time.sleep(1)
                return ""

            repl = cli.Overseer.run_repl
            with mock.patch.object(cli.Overseer, "run_repl", lambda ov: repl(ov, prompt)), contextlib.redirect_stdout(out):
                code, _out, _err = sb.run_cli(["chat"])
        self.assertEqual(code, 128 + signal.SIGHUP)


if __name__ == "__main__":
    unittest.main()
