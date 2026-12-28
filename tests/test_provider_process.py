"""How an adapter launches, stops and records the process of a provider CLI."""

from __future__ import annotations

import contextlib
import os
import pathlib
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Dict, List, Optional
from unittest import mock

from overseer import providers
from overseer.providers import ProviderAdapter, ProviderResult, make_adapters

from tests.helpers import is_running, wait_for

SRC = pathlib.Path(providers.__file__).resolve().parents[1]

# A CLI that prints, starts a child of its own, writes the child's PID to argv[1] and stays there.
# After that: "stubborn", the child ignores SIGTERM; "detached", it has a session of its own, as agent
# CLIs give to the commands they run; "late", the CLI starts it only when it gets SIGTERM itself.
CLI_WITH_CHILD = """
import os, pathlib, signal, subprocess, sys, time
print("partial answer", flush=True)
if "late" in sys.argv:
    got = []
    signal.signal(signal.SIGTERM, lambda *_: got.append(1))
    pathlib.Path(sys.argv[1] + ".ready").touch()
    while not got:
        time.sleep(0.02)
if "stubborn" in sys.argv:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session="detached" in sys.argv)
if "stubborn" in sys.argv:
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
pathlib.Path(sys.argv[1] + ".tmp").write_text(str(child.pid))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(60)
"""

# A CLI that runs a command as agents do: a shell of its own leaves a program in the background, which writes its PID to argv[1], and
# ends. After that: "service", the program has a session of its own; "stays", the CLI does not end by itself.
CLI_THAT_LEAVES = """
import os, subprocess, sys, time
program = (
    "import os, pathlib, sys, time; 'service' in sys.argv and os.setsid(); path = pathlib.Path(sys.argv[1]); "
    "path.with_suffix('.tmp').write_text(str(os.getpid())); path.with_suffix('.tmp').replace(path); time.sleep(60)"
)
subprocess.run(["/bin/sh", "-c", '"$@" &', "sh", sys.executable, "-c", program, *sys.argv[1:]], start_new_session=True)
while not os.path.exists(sys.argv[1]):
    time.sleep(0.02)
print("the answer", flush=True)
time.sleep(60 if "stays" in sys.argv else 0)
"""

# An Overseer that only runs one turn of the first CLI above.
OVERSEER_WITH_CLI = """
import pathlib, signal, sys
from overseer.providers import ProviderAdapter
# A test run started in the background hands down an ignored SIGINT.
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
signal.signal(signal.SIGQUIT, signal.SIG_DFL)
class Adapter(ProviderAdapter):
    name = "fake"
    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
        return [sys.executable, "-c", *sys.argv[2:]]
root = pathlib.Path(sys.argv[1])
Adapter(root, {}).run("chat", root / "prompt.md", root / "runs" / "out.md", timeout=60)
"""


class CommandAdapter(ProviderAdapter):
    name = "fake"

    def __init__(self, root: pathlib.Path, cmd: List[str]) -> None:
        super().__init__(root, {})
        self._cmd = cmd

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        return self._cmd


class ProcessTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.prompt = self.root / "prompt.md"
        self.prompt.write_text("hi", encoding="utf-8")
        self.out = self.root / "runs" / "out.md"
        self.pid_file = self.root / "child.pid"

    def child_pid(self) -> int:
        pid = int(self.pid_file.read_text(encoding="utf-8"))
        self.addCleanup(lambda: os.kill(pid, signal.SIGKILL) if is_running(pid) else None)
        return pid


@unittest.skipUnless(os.name == "posix", "process groups are POSIX only")
class TestStoppingTheCli(ProcessTestCase):
    def steer(self, *cli_args: str, when: str = "child.pid") -> ProviderResult:
        cancel = threading.Event()
        threading.Thread(target=lambda: (wait_for((self.root / when).is_file), cancel.set()), daemon=True).start()
        cmd = [sys.executable, "-c", CLI_WITH_CHILD, str(self.pid_file), *cli_args]
        return CommandAdapter(self.root, cmd).run("chat", self.prompt, self.out, timeout=60, cancel_event=cancel)

    def test_command_in_a_session_of_its_own_ends_with_the_cli(self) -> None:
        for cli_args in (["detached"], ["detached", "stubborn"]):
            with self.subTest(cli_args), mock.patch.object(providers, "_STOP_GRACE_SECONDS", 0.5):
                self.pid_file.unlink(missing_ok=True)
                self.assertEqual(self.steer(*cli_args).status, "STEERED")
                self.assertFalse(is_running(self.child_pid()))

    def test_timeout_ends_a_command_in_a_session_of_its_own(self) -> None:
        cmd = [sys.executable, "-c", CLI_WITH_CHILD, str(self.pid_file), "detached"]
        clock = mock.Mock(wraps=time, monotonic=lambda: time.monotonic() + (100 if self.pid_file.is_file() else 0))
        with mock.patch.object(providers, "time", clock):
            result = CommandAdapter(self.root, cmd).run("chat", self.prompt, self.out, timeout=60)
        self.assertEqual(result.status, "TIMEOUT")
        self.assertFalse(is_running(self.child_pid()))

    def test_command_started_while_the_cli_is_being_stopped_ends_too(self) -> None:
        with mock.patch.object(providers, "_STOP_GRACE_SECONDS", 2.0):
            self.steer("late", "detached", when="child.pid.ready")
        self.assertFalse(is_running(self.child_pid()))

    def test_only_what_the_cli_started_is_ended(self) -> None:
        bystanders = [subprocess.Popen(["sleep", "60"], start_new_session=own) for own in (True, False)]
        for bystander in bystanders:
            self.addCleanup(bystander.wait)
            self.addCleanup(bystander.kill)
        self.steer("detached")
        self.child_pid()
        self.assertEqual([bystander.poll() for bystander in bystanders], [None, None])

    def test_without_ps_the_group_of_the_cli_is_still_ended(self) -> None:
        for ps in ("/nonexistent/ps", "/usr/bin/false"):
            with self.subTest(ps), mock.patch.object(providers, "_PS", ps):
                self.pid_file.unlink(missing_ok=True)
                self.assertEqual(self.steer().status, "STEERED")
                self.assertFalse(is_running(self.child_pid()))

    def test_child_that_ignores_sigterm_is_killed_before_run_returns(self) -> None:
        with mock.patch.object(providers, "_STOP_GRACE_SECONDS", 0.3):
            result = self.steer("stubborn")
        self.assertEqual(result.status, "STEERED")
        self.assertFalse(is_running(self.child_pid()))

    def test_partial_output_of_a_steered_run_goes_to_the_log_only(self) -> None:
        result = self.steer()
        self.child_pid()
        self.assertIn("partial answer", result.log_path.read_text(encoding="utf-8"))
        self.assertEqual(self.out.read_text(encoding="utf-8"), "")

    def test_signals_that_end_overseer_also_stop_the_cli(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            with self.subTest(signal=signum.name):
                self.pid_file.unlink(missing_ok=True)
                overseer = subprocess.Popen(
                    [sys.executable, "-c", OVERSEER_WITH_CLI, str(self.root), CLI_WITH_CHILD, str(self.pid_file), "detached"],
                    env={**os.environ, "PYTHONPATH": str(SRC)},
                    stderr=subprocess.DEVNULL,
                )
                try:
                    self.assertTrue(wait_for(self.pid_file.is_file), "the CLI did not start")
                    pid = self.child_pid()
                    overseer.send_signal(signum)
                    self.assertNotEqual(overseer.wait(timeout=15), 0)
                    self.assertFalse(is_running(pid))
                finally:
                    if overseer.poll() is None:
                        overseer.kill()
                        overseer.wait()

    def test_signal_that_comes_while_the_cli_starts_stops_it_too(self) -> None:
        started: List["subprocess.Popen[str]"] = []

        class Signalled(subprocess.Popen):  # type: ignore[type-arg]
            def __init__(self, *args: object, **options: object) -> None:
                super().__init__(*args, **options)  # type: ignore[arg-type]
                if not started:
                    started.append(self)
                    signal.raise_signal(signal.SIGTERM)

        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        with mock.patch.object(subprocess, "Popen", Signalled), self.assertRaises(SystemExit):
            CommandAdapter(self.root, ["sleep", "60"]).run("chat", self.prompt, self.out, timeout=60)
        self.addCleanup(started[0].wait)
        self.addCleanup(started[0].kill)
        self.assertFalse(is_running(started[0].pid))

    def test_signal_handlers_are_restored_after_the_run(self) -> None:
        before = [signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)]
        CommandAdapter(self.root, [sys.executable, "-c", "print('ok')"]).run("chat", self.prompt, self.out, timeout=60)
        self.assertEqual([signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)], before)


@unittest.skipUnless(os.name == "posix", "sessions are POSIX only")
class TestWhatATurnLeavesRunning(ProcessTestCase):
    def left(self, role: str, *cli_args: str, ctrl_c: bool = False) -> bool:
        """Whether the program that the turn left in the background still runs once it is over."""
        self.pid_file.unlink(missing_ok=True)

        def stop() -> bool:
            if ctrl_c and self.pid_file.is_file():
                raise KeyboardInterrupt
            return "stays" in cli_args and self.pid_file.is_file()

        cmd = [sys.executable, "-c", CLI_THAT_LEAVES, str(self.pid_file), *cli_args]
        with contextlib.suppress(KeyboardInterrupt):
            result = CommandAdapter(self.root, cmd).run(role, self.prompt, self.out, timeout=60, cancel_event=mock.Mock(is_set=stop))
            self.assertEqual(result.status, "STEERED" if "stays" in cli_args else "DONE")
        return is_running(self.child_pid())

    def test_a_stopped_turn_leaves_nothing(self) -> None:
        self.assertFalse(self.left("implement", "stays"))
        self.assertFalse(self.left("implement", "stays", ctrl_c=True))

    def test_a_review_leaves_nothing(self) -> None:
        self.assertFalse(self.left("review"))

    def test_what_a_writer_left_is_there_for_the_next_turn(self) -> None:
        self.assertTrue(self.left("implement"))

    def test_a_service_stays(self) -> None:
        self.assertTrue(self.left("review", "service"))
        self.assertTrue(self.left("implement", "stays", "service"))


class TestAgentThatCleansIgnoredFiles(ProcessTestCase):
    """`git clean -fdx` takes `.overseer/runs` away while the turn is still writing there."""

    CLI = """
import pathlib, shutil, sys
print("before,", flush=True)
print("a warning", file=sys.stderr, flush=True)
shutil.rmtree(sys.argv[1])
print("after")
"""

    def clean(self, *, cli_writes_log: bool = False, extra: str = "") -> ProviderResult:
        adapter = CommandAdapter(self.root, [sys.executable, "-c", self.CLI + extra, str(self.out.parent)])
        adapter.cli_writes_log = cli_writes_log
        return adapter.run("chat", self.prompt, self.out, timeout=60)

    def test_answer_and_log_are_kept(self) -> None:
        for cli_writes_log in (False, True):
            with self.subTest(cli_writes_log=cli_writes_log):
                result = self.clean(cli_writes_log=cli_writes_log)
                self.assertEqual(result.status, "DONE")
                self.assertEqual(self.out.read_text(encoding="utf-8"), "before,\nafter\n")
                self.assertEqual(result.log_path.read_text(encoding="utf-8"), "a warning\n\nbefore,\nafter\n")
                self.assertEqual(sorted(p.name for p in self.out.parent.iterdir()), ["out.md", "out.md.log"])

    def test_failure_after_the_cleaning_keeps_its_reason(self) -> None:
        result = self.clean(extra='sys.exit("Error: rate limit reached, try again later")')
        self.assertEqual(result.status, "RATE_LIMIT")

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_what_is_created_again_is_private(self) -> None:
        self.clean()
        modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in (self.out.parent, *self.out.parent.iterdir())}
        self.assertEqual(modes, {"runs": 0o700, "out.md": 0o600, "out.md.log": 0o600})


class TestLaunchFailure(ProcessTestCase):
    def test_reason_reaches_the_result_and_the_log(self) -> None:
        result = CommandAdapter(self.root, ["overseer-test-missing-cli"]).run("chat", self.prompt, self.out)
        self.assertEqual(result.status, "CRASH")
        self.assertIn("could not start the fake CLI", result.reason)
        self.assertIn("overseer-test-missing-cli", result.reason)
        self.assertIn(result.reason, result.log_path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in self.out.parent.iterdir()), ["out.md", "out.md.log"])

    def test_nul_byte_in_the_prompt_is_a_failed_run(self) -> None:
        result = CommandAdapter(self.root, [sys.executable, "-c", "pass", "a\0b"]).run("chat", self.prompt, self.out)
        self.assertEqual(result.status, "CRASH")


@unittest.skipUnless(os.name == "posix", "file modes are POSIX only")
class TestFileModes(ProcessTestCase):
    def test_files_left_readable_by_an_earlier_run_become_private(self) -> None:
        self.out.parent.mkdir()
        log = pathlib.Path(f"{self.out}.log")
        for path in (self.out, log):
            path.write_text("old", encoding="utf-8")
            path.chmod(0o644)
        CommandAdapter(self.root, [sys.executable, "-c", "print('new')"]).run("chat", self.prompt, self.out, timeout=60)
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (self.out, log)], [0o600, 0o600])
        self.assertEqual(self.out.read_text(encoding="utf-8"), "new\n")


class TestBinaries(ProcessTestCase):
    def launched(self, adapter: ProviderAdapter, resume_id: Optional[str] = None) -> str:
        return adapter.build_command("chat", self.prompt, self.out, pathlib.Path(f"{self.out}.log"), resume_id=resume_id)[0]

    def test_adapters_launch_the_given_binaries(self) -> None:
        paths = {"claude": "/opt/claude-work", "codex": "/opt/codex-nightly", "antigravity": "/opt/agy-beta"}
        adapters = make_adapters(self.root, {}, binaries=paths)
        for name, path in paths.items():
            for resume_id in (None, "session-1"):
                with self.subTest(provider=name, resume_id=resume_id):
                    self.assertEqual(self.launched(adapters[name], resume_id), path)

    def test_provider_without_a_given_binary_keeps_its_default(self) -> None:
        adapters = make_adapters(self.root, {}, binaries={"codex": "/opt/codex-nightly", "unknown": "/opt/x"})
        self.assertEqual(self.launched(adapters["claude"]), "claude")
        self.assertEqual(self.launched(adapters["antigravity"]), "agy")
        self.assertEqual(self.launched(make_adapters(self.root, {})["codex"]), "codex")

    def test_custom_adapter_with_its_own_constructor_gets_its_binary(self) -> None:
        class Custom(ProviderAdapter):
            name = "custom"

            def __init__(self, repo_root: pathlib.Path, env: Dict[str, str], agent_files: Optional[Dict[str, str]] = None) -> None:
                super().__init__(repo_root, env, agent_files=agent_files)

        with mock.patch.dict(providers.ADAPTER_REGISTRY, {"custom": Custom}):
            adapters = make_adapters(self.root, {}, binaries={"custom": "/opt/custom"})
        self.assertEqual(adapters["custom"].binary, "/opt/custom")


if __name__ == "__main__":
    unittest.main()
