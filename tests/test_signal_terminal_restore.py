"""What is left after Overseer gets a SIGTERM or a SIGHUP in the middle of a turn.

`python -m overseer.cli continue` runs on a pseudo-terminal, with fake `claude`/`codex`/`agy` (shell scripts that
only sleep) first on the PATH. Everything that a test starts is ended by its PID, in a process group of its own.
"""

from __future__ import annotations

import os
import pathlib
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Dict, Optional

try:
    import pty
    import termios
except ImportError:  # pragma: no cover
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

import overseer

from tests.helpers import alive, init_repo, write_claude_quota, write_codex_quota

SRC_DIR = str(pathlib.Path(overseer.__file__).resolve().parents[1])


def _setup_repo(root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    repo, home, fake_bin = init_repo(root), root / "home", root / "bin"
    write_claude_quota(home, 95.0, 30.0)
    write_codex_quota(home, 15.0, 20.0)
    fake_bin.mkdir()
    return repo, home, fake_bin


def _tty_flags(fd: int) -> Dict[str, bool]:
    lflag = termios.tcgetattr(fd)[3]
    return {"ECHO": bool(lflag & termios.ECHO), "ICANON": bool(lflag & termios.ICANON)}


def _run_cli_and_signal(sig: int, *, provider_grace: float = 0.0) -> Dict[str, object]:
    """Starts `overseer continue` on a pty, waits for the fake provider to begin, sends `sig` to Overseer, and
    returns the state of the terminal and of the provider's process after it (this one, up to `provider_grace`
    s later)."""
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        repo, home, fake_bin = _setup_repo(root)
        pidfile = root / "provider.pid"
        for name in ("claude", "codex"):
            p = fake_bin / name
            p.write_text(f"#!/bin/sh\necho $$ > {pidfile}\nexec sleep 30\n", encoding="utf-8")
            p.chmod(0o755)
        agy = fake_bin / "agy"
        agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        agy.chmod(0o755)

        git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
        env = {
            "PATH": os.pathsep.join([str(fake_bin), git_dir, "/usr/bin", "/bin"]),
            "HOME": str(home),
            "PYTHONPATH": SRC_DIR,
            "PYTHONDONTWRITEBYTECODE": "1",
            "TERM": "xterm-256color",
            "COLUMNS": "100",
            "LINES": "30",
            "LANG": "en_US.UTF-8",
            "TMPDIR": td,
        }
        master, slave = pty.openpty()
        result: Dict[str, object] = {"before": _tty_flags(master), "signal_sent": False}
        proc = subprocess.Popen(
            [sys.executable, "-m", "overseer.cli", "--no-commit", "--no-push", "--no-review", "continue", "goal", "--max-steps", "1"],
            cwd=str(repo),
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        provider_pid: Optional[int] = None
        output = b""

        def pump(seconds: float) -> None:
            nonlocal output
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                ready, _, _ = select.select([master], [], [], 0.05)
                if ready:
                    try:
                        output += os.read(master, 65536)
                    except OSError:
                        return

        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and proc.poll() is None and not (pidfile.exists() and pidfile.read_text().strip()):
                pump(0.05)
            if pidfile.exists() and pidfile.read_text().strip():
                provider_pid = int(pidfile.read_text().strip())
                pump(0.5)  # let the live input and the spinner settle
                result["during"] = _tty_flags(master)
                os.kill(proc.pid, sig)
                result["signal_sent"] = True
                # wait for the process to end or, at least, for the terminal to be normal again
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    pump(0.05)
                    flags = _tty_flags(master)
                    if proc.poll() is not None or (flags["ECHO"] and flags["ICANON"]):
                        break
                pump(0.2)
                result["after"] = _tty_flags(master)
                deadline = time.monotonic() + provider_grace
                while time.monotonic() < deadline and alive(provider_pid):
                    pump(0.05)
                result["provider_alive_after"] = alive(provider_pid)
            result["output_tail"] = output.decode("utf-8", "replace")[-400:]
        finally:
            for target in (proc.pid,):
                try:
                    os.killpg(target, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            if provider_pid is not None and alive(provider_pid):
                try:
                    os.kill(provider_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            os.close(slave)
            os.close(master)
        return result


@unittest.skipIf(pty is None, "needs a pty")
class TestSignalsDuringTurn(unittest.TestCase):
    def _assert_terminal_restored(self, sig: int) -> None:
        res = _run_cli_and_signal(sig)
        self.assertTrue(res["signal_sent"], repr(res.get("output_tail")))
        self.assertEqual(res["before"], {"ECHO": True, "ICANON": True})
        self.assertEqual(
            res["after"],
            {"ECHO": True, "ICANON": True},
            f"after {signal.Signals(sig).name}; during the turn: {res.get('during')}",
        )

    def test_sigterm_during_turn_restores_terminal(self) -> None:
        self._assert_terminal_restored(signal.SIGTERM)

    def test_sighup_during_turn_restores_terminal(self) -> None:
        self._assert_terminal_restored(signal.SIGHUP)

    def test_sigterm_does_not_leave_provider_cli_running(self) -> None:
        """It would go on without supervision, still attached to the terminal."""
        res = _run_cli_and_signal(signal.SIGTERM, provider_grace=3.0)
        self.assertTrue(res["signal_sent"], repr(res.get("output_tail")))
        self.assertFalse(res["provider_alive_after"])


if __name__ == "__main__":
    unittest.main()
