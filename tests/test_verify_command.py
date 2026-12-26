"""verify_command and the git calls of the loop: {plan} quoted, output that is not UTF-8, a verify that never ends,
and a push that asks for a password.

The processes that a verify command starts here (sleep, cat) are ended by their PID.
"""

from __future__ import annotations

import os
import pathlib
import threading
import unittest
from typing import Callable, List, Optional

from overseer.providers import ProviderResult


import shlex
import signal
import time

from tests.helpers import LoopCase, LoopHarness, git, install_hook, result


def _wait_for(predicate: Callable[[], bool], timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _recorded_pids(pidfile: pathlib.Path) -> List[int]:
    if not pidfile.is_file():
        return []
    return [int(tok) for tok in pidfile.read_text(encoding="utf-8").split() if tok.isdigit()]


def _kill_recorded(pidfile: pathlib.Path) -> None:
    """Ends, by PID, the processes that the test told the verify command or the hook to start."""
    for pid in _recorded_pids(pidfile):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _run_loop_in_thread(h: LoopHarness, **kwargs: object) -> threading.Thread:
    thread = threading.Thread(target=lambda: h.ov.run_autonomous_loop("Build feature", **kwargs), daemon=True)  # type: ignore[arg-type]
    thread.start()
    return thread


class TestPlanPlaceholderQuoting(LoopCase):
    def test_plan_path_is_never_interpreted_as_shell_syntax(self) -> None:
        """The path comes from the goal and goes in the place of `{plan}`."""
        cases = {
            "docs/plans/x;touch${IFS}INJECTED_SEMI;.md": "INJECTED_SEMI",
            "docs/plans/x|touch${IFS}INJECTED_PIPE|.md": "INJECTED_PIPE",
            "docs/plans/x&touch${IFS}INJECTED_AMP&.md": "INJECTED_AMP",
            "docs/plans/x>INJECTED_REDIRECT.md": "INJECTED_REDIRECT.md",
        }
        for index, (plan, marker) in enumerate(cases.items()):
            with self.subTest(plan=plan):
                holder = {}

                def add_plan(repo: pathlib.Path, plan: str = plan) -> None:
                    (repo / "docs" / "plans").mkdir(parents=True)
                    (repo / plan).write_text("# plan\n", encoding="utf-8")
                    git(repo, "add", "-A")
                    git(repo, "commit", "-q", "-m", "docs: plan")

                def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                    (holder["h"].repo / "feature.txt").write_text("v1\n", encoding="utf-8")
                    out.write_text("Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
                    return result("codex", role, out)

                h = holder["h"] = LoopHarness(
                    self.tmp / f"w{index}",
                    pre=add_plan,
                    impl=impl,
                    verify_command="echo checking {plan}",
                    cross_review=False,
                    auto_push=False,
                    max_consecutive_failures=1,
                )
                h.ov.run_autonomous_loop(f"Work on {plan}", max_steps=1)
                self.assertIn("The checks passed", h.out.getvalue())
                self.assertFalse((h.repo / marker).exists(), f"o shell executou o trecho injetado e criou {marker}")


class TestVerifyGateFailsClosed(LoopCase):
    def test_verify_that_cannot_run_is_not_a_pass(self) -> None:
        h = self.harness(verify_command="echo checking {plan}; exit 1", cross_review=False)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)

    def test_verify_output_that_is_not_utf8_does_not_crash_the_loop(self) -> None:
        """It exits with 0, so it passed."""
        h = self.harness(verify_command="printf 'caf\\351 ok\\n'", cross_review=False, auto_push=False)
        try:
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
        except UnicodeDecodeError as exc:
            self.fail(repr(exc))
        self.assertIn("The checks passed", h.out.getvalue())


class TestVerifyCannotHangTheLoop(LoopCase):
    def test_stop_interrupts_a_running_verify_command(self) -> None:
        pidfile = self.tmp / "verify.pids"
        command = f"echo $$ >> {shlex.quote(str(pidfile))}; exec sleep 30"
        h = self.harness(verify_command=command, cross_review=False, auto_push=False, max_consecutive_failures=1)
        thread = _run_loop_in_thread(h, max_steps=1)
        try:
            self.assertTrue(_wait_for(lambda: bool(_recorded_pids(pidfile)), 10.0), "the verify command did not start")
            h.ov.handle_live_line("/stop")
            thread.join(10.0)
            still_blocked = thread.is_alive()
        finally:
            for _ in range(20):  # clean-up: kill what the verify command started until the loop returns
                _kill_recorded(pidfile)
                thread.join(0.5)
                if not thread.is_alive():
                    break
        self.assertFalse(thread.is_alive(), "clean-up: the loop did not return even after the verify command was killed")
        self.assertFalse(still_blocked, "10 s after the /stop the loop was still held by the verify command")

    def test_stop_during_verify_does_not_dispatch_another_agent_turn(self) -> None:
        started = self.tmp / "verify.started"
        release = self.tmp / "verify.release"
        command = (
            f"touch {shlex.quote(str(started))}; "
            f"while [ ! -f {shlex.quote(str(release))} ]; do sleep 0.05; done; exit 1"
        )
        h = self.harness(verify_command=command, cross_review=False, auto_push=False)
        thread = _run_loop_in_thread(h, max_steps=1)
        try:
            self.assertTrue(_wait_for(started.is_file, 10.0), "the verify command did not start")
            h.ov.handle_live_line("/stop")
        finally:
            release.write_text("", encoding="utf-8")  # let the verify command go (it exits with 1)
            thread.join(15.0)
        self.assertFalse(thread.is_alive(), "clean-up: the loop did not return")
        self.assertEqual(h.calls, [("codex", "implement")])

    def test_verify_command_does_not_read_the_terminal_stdin(self) -> None:
        """A command that reads its input gets an end of file, instead of waiting for what the user types."""
        try:
            saved_stdin = os.dup(0)
        except OSError:
            self.skipTest("stdin is closed here")
        read_fd, write_fd = os.pipe()
        os.dup2(read_fd, 0)  # the "terminal" of the test: a pipe that never gets anything
        os.close(read_fd)
        thread: Optional[threading.Thread] = None
        blocked = False
        try:
            h = self.harness(verify_command="cat >/dev/null", cross_review=False, auto_push=False, max_consecutive_failures=1)
            thread = _run_loop_in_thread(h, max_steps=1)
            thread.join(20.0)  # the whole step, with its git calls, fits here even on a busy machine
            blocked = thread.is_alive()
        finally:
            os.close(write_fd)  # end of file: lets the `cat` go if it reads the inherited stdin
            if thread is not None:
                thread.join(15.0)
            os.dup2(saved_stdin, 0)
            os.close(saved_stdin)
        self.assertFalse(thread is not None and thread.is_alive(), "clean-up: the loop did not return")
        self.assertFalse(blocked, "the verify command was held, reading Overseer's stdin")


class TestGitCallsCannotPrompt(LoopCase):
    def test_push_runs_with_terminal_credential_prompts_disabled(self) -> None:
        """GIT_TERMINAL_PROMPT=0, a GIT_ASKPASS that asks nobody, or credential.interactive off."""
        envfile = self.tmp / "push.env"
        h = self.harness(pre=lambda repo: install_hook(repo, "pre-push", f"env > {shlex.quote(str(envfile))}\nexit 0"))
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertTrue(envfile.is_file())
        env = dict(line.split("=", 1) for line in envfile.read_text(encoding="utf-8", errors="replace").splitlines() if "=" in line)
        prompts_disabled = (
            env.get("GIT_TERMINAL_PROMPT") == "0"
            or bool(env.get("GIT_ASKPASS"))
            or "credential.interactive" in env.get("GIT_CONFIG_PARAMETERS", "")
        )
        self.assertTrue(prompts_disabled)


if __name__ == "__main__":
    unittest.main()
