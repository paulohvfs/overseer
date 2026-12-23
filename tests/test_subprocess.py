"""How the processes are run: their stdin, their process group, the timeout, and a program that cannot start.

The adapters run `python -c ...` or fake CLIs. Whatever a test starts is ended by its PID.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest
from typing import Iterator, List
from unittest import mock

from overseer.providers import ClaudeAdapter, ProviderAdapter, ProviderResult

from tests.helpers import LoopHarness, git, is_running, make_overseer, wait_for


class CmdAdapter(ProviderAdapter):
    """A real adapter, with ProviderAdapter.run, whose CLI is the command that the test gives."""

    name = "fake"

    def __init__(self, root: pathlib.Path, cmd: List[str]) -> None:
        super().__init__(root, dict(os.environ))
        self._cmd = list(cmd)

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
        return list(self._cmd)


def _py(code: str, *args: str) -> List[str]:
    return [sys.executable, "-c", code, *args]


def _kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)
    wait_for(lambda: not is_running(pid), 3.0)


@contextlib.contextmanager
def _stdin_is_pipe(data: bytes) -> Iterator[None]:
    """Makes descriptor 0 of this process an open pipe (as under ssh without a tty, CI or a supervisor) with
    `data` ready to be read, and puts the original back at the end."""
    read_fd, write_fd = os.pipe()
    if data:
        os.write(write_fd, data)
    saved = os.dup(0)
    try:
        os.dup2(read_fd, 0)
        yield
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_fd, write_fd):
            os.close(fd)


class TestProviderStdin(unittest.TestCase):
    def test_cli_cannot_read_overseers_stdin(self) -> None:
        """Keys that the user typed, or the data of a pipe."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = root / "prompt.md"
            prompt.write_text("hi", encoding="utf-8")
            out = root / "runs" / "turn-1-fake-out.md"
            child = _py("import os, sys; sys.stdout.write('child read: [' + os.read(0, 6).decode('utf-8', 'replace') + ']')")
            with _stdin_is_pipe(b"SECRET\n"):
                result = CmdAdapter(root, child).run("chat", prompt, out, timeout=10)
            self.assertEqual(result.status, "DONE")
            self.assertNotIn("SECRET", out.read_text(encoding="utf-8"))

    def test_cli_reading_stdin_to_eof_does_not_hang_on_an_open_pipe(self) -> None:
        """`codex exec` does read stdin to the end: with an open pipe it would hang until the timeout."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = root / "prompt.md"
            prompt.write_text("hi", encoding="utf-8")
            out = root / "runs" / "turn-1-fake-out.md"
            child = _py("import sys; sys.stdin.read(); print('answer')")
            with _stdin_is_pipe(b""):
                result = CmdAdapter(root, child).run("chat", prompt, out, timeout=10)
            self.assertEqual(result.status, "DONE")


# The fake CLI starts a grandchild that would live for 20 s, writes down its PID and waits.
_SPAWNS_GRANDCHILD = (
    "import pathlib, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
    "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
    "time.sleep(20)\n"
)


class TestProcessTree(unittest.TestCase):
    def _run_and_get_grandchild(self, *, timeout: int, steer: bool) -> tuple[ProviderResult, int]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = pathlib.Path(td.name)
        prompt = root / "prompt.md"
        prompt.write_text("hi", encoding="utf-8")
        pid_file = root / "grandchild.pid"
        cancel = threading.Event()

        def steer_when_started() -> None:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and not (pid_file.is_file() and pid_file.read_text().strip()):
                time.sleep(0.02)
            cancel.set()

        if steer:
            threading.Thread(target=steer_when_started, daemon=True).start()
        adapter = CmdAdapter(root, _py(_SPAWNS_GRANDCHILD, str(pid_file)))
        result = adapter.run("chat", prompt, root / "runs" / "turn-1-fake-out.md", timeout=timeout, cancel_event=cancel)
        self.assertTrue(pid_file.is_file(), "the fake CLI did not start the grandchild")
        pid = int(pid_file.read_text().strip())
        self.addCleanup(_kill, pid)
        return result, pid

    def test_steer_stops_everything_the_cli_started(self) -> None:
        result, pid = self._run_and_get_grandchild(timeout=15, steer=True)
        self.assertEqual(result.status, "STEERED")
        self.assertTrue(wait_for(lambda: not is_running(pid), 2.0), f"grandchild {pid}")

    def test_timeout_stops_everything_the_cli_started(self) -> None:
        result, pid = self._run_and_get_grandchild(timeout=2, steer=False)
        self.assertEqual(result.status, "TIMEOUT")
        self.assertTrue(wait_for(lambda: not is_running(pid), 2.0), f"grandchild {pid}")


class TestTimeoutKeepsPartialOutput(unittest.TestCase):
    def test_output_printed_before_the_timeout_is_kept(self) -> None:
        """In the answer file or in the log of the turn."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = root / "prompt.md"
            prompt.write_text("hi", encoding="utf-8")
            out = root / "runs" / "turn-1-fake-out.md"
            child = _py("import time; print('PARTIAL ANSWER: step 1 done', flush=True); time.sleep(20)")
            result = CmdAdapter(root, child).run("chat", prompt, out, timeout=2)
            self.assertEqual(result.status, "TIMEOUT")
            kept = ""
            for path in (result.out_path, result.log_path):
                if path.is_file():
                    kept += path.read_text(encoding="utf-8", errors="ignore")
            self.assertIn("PARTIAL ANSWER", kept)


# A fake CLI that answers after it has emptied stdin, when that is a pipe or a file, and never waits more
# than 0.3 s for data.
_DRAINING_CLI = r"""
import os, select, stat, sys
mode = os.fstat(0).st_mode
if stat.S_ISFIFO(mode) or stat.S_ISREG(mode):
    while select.select([0], [], [], 0.3)[0]:
        if not os.read(0, 65536):
            break
print("answer")
"""


class TestLaunchErrors(unittest.TestCase):
    def test_missing_executable_is_a_result_not_an_exception(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = root / "prompt.md"
            prompt.write_text("hi", encoding="utf-8")
            adapter = CmdAdapter(root, ["overseer-test-cli-that-does-not-exist", "-p", "hi"])
            try:
                result = adapter.run("chat", prompt, root / "runs" / "turn-1-fake-out.md", timeout=5)
            except OSError as exc:
                self.fail(f"run() raised {type(exc).__name__}: {exc}")
            self.assertNotEqual(result.status, "DONE")

    def test_cli_that_cannot_be_executed_does_not_crash_the_turn(self) -> None:
        """The preflight finds `claude`, and its interpreter does not exist."""
        with tempfile.TemporaryDirectory() as td:
            ov, repo, _origin, _out = make_overseer(pathlib.Path(td), lambda _repo: {})
            broken = repo.parent / "bin" / "claude"
            broken.write_text("#!/nonexistent/overseer-test-interpreter\n", encoding="utf-8")
            broken.chmod(0o755)
            try:
                outcome = ov.ask("Do the task", forced_provider="claude")
            except OSError as exc:
                self.fail(f"ask() raised {type(exc).__name__}: {exc}")
            self.assertTrue((not outcome.ok) or outcome.provider != "claude")

    def test_prompt_larger_than_the_argv_limit_does_not_crash_the_turn(self) -> None:
        """1.2 MB: "Argument list too long"."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            (fake_bin / "_cli.py").write_text(_DRAINING_CLI, encoding="utf-8")
            cli = fake_bin / "claude"
            cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_bin / "_cli.py"}" "$@"\n', encoding="utf-8")
            cli.chmod(0o755)
            prompt = root / "prompt.md"
            prompt.write_text("x" * 1_200_000, encoding="utf-8")
            adapter = ClaudeAdapter(root, {"PATH": str(fake_bin)})
            try:
                result = adapter.run("chat", prompt, root / "runs" / "turn-1-claude-out.md", timeout=10)
            except OSError as exc:
                self.fail(f"run() raised {type(exc).__name__}: {str(exc)[:80]}")
            self.assertIsInstance(result, ProviderResult)


class TestOverseerOwnSubprocesses(unittest.TestCase):
    def test_verify_command_cannot_read_overseers_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            seen = root / "verify-stdin.txt"
            h = LoopHarness(root, cross_review=False, verify_command=f"head -c 6 > {shlex.quote(str(seen))}")
            with _stdin_is_pipe(b"SECRET\n"):
                h.ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertTrue(seen.is_file())
            self.assertNotIn("SECRET", seen.read_text(encoding="utf-8", errors="ignore"))

    def test_overseers_own_git_push_never_prompts_on_the_terminal(self) -> None:
        """GIT_TERMINAL_PROMPT=0, as in the environment of the providers."""
        real_git = shutil.which("git")
        self.assertIsNotNone(real_git)
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            h = LoopHarness(root, cross_review=False)
            # A `git` first on the PATH: it writes down the environment of each `push` and calls the real one.
            wrap_dir = root / "gitwrap"
            wrap_dir.mkdir()
            seen = root / "git-push-env.txt"
            wrapper = wrap_dir / "git"
            wrapper.write_text(
                "#!/bin/sh\n"
                'case " $* " in *" push "*) echo "GIT_TERMINAL_PROMPT=${GIT_TERMINAL_PROMPT-unset}" >> '
                f"{shlex.quote(str(seen))} ;; esac\n"
                f'exec {shlex.quote(str(real_git))} "$@"\n',
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{wrap_dir}{os.pathsep}{os.environ.get('PATH', '')}"}):
                os.environ.pop("GIT_TERMINAL_PROMPT", None)
                h.ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))
            self.assertTrue(seen.is_file())
            self.assertEqual(set(seen.read_text(encoding="utf-8").split()), {"GIT_TERMINAL_PROMPT=0"})


if __name__ == "__main__":
    unittest.main()
