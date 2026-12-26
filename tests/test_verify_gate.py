"""The three results of `verify_command` (passed, failed, no result), what the shell sees in place of
{plan} and {task}, and how a command that does not end by itself is ended."""

from __future__ import annotations

import os
import pathlib
import shlex
import subprocess
import threading
import time
import unittest
from typing import Any, List, Optional
from unittest import mock

from overseer import orchestrator
from overseer.providers import ProviderResult
from tests.helpers import LoopHarness, git, is_running, result, wait_for
from tests.test_tree_tracking import TrackingCase


class VerifyCase(TrackingCase):
    def feature(self, h: LoopHarness, n: int) -> Optional[str]:
        (h.repo / "feature.txt").write_text(f"v{n}\n", encoding="utf-8")
        return None

    def assert_paused_without_verdict(self, h: LoopHarness, before: str) -> None:
        self.assertEqual(h.calls, [("codex", "implement")], "neither a fix nor a review has anything to work on")
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.remote_ref("main"), before)
        self.assertIn("Nothing is approved, and the run stops here", h.out.getvalue())


class TestVerifyWithoutResult(VerifyCase):
    def _run(self, command: str) -> LoopHarness:
        h = self.loop(self.feature, verify_command=command)
        before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assert_paused_without_verdict(h, before)
        return h

    def test_unknown_plan_pauses_the_loop(self) -> None:
        self.assertIn("there is no {plan}", self._run("echo {plan}").out.getvalue())

    def test_unknown_task_pauses_the_loop(self) -> None:
        self.assertIn("there is no {task}", self._run("echo {task}").out.getvalue())

    def test_command_that_cannot_start_pauses_the_loop(self) -> None:
        real = subprocess.Popen

        def popen(args: object, **kwargs: object) -> "subprocess.Popen[str]":
            if kwargs.get("shell"):
                raise OSError("Argument list too long")
            return real(args, **kwargs)  # type: ignore[call-overload]

        with mock.patch.object(orchestrator.subprocess, "Popen", popen):
            h = self._run("true")
        self.assertIn("Argument list too long", h.out.getvalue())


@unittest.skipUnless(os.name == "posix", "POSIX shell quoting")
class TestPlaceholders(VerifyCase):
    PLAN = "docs/plans/ação;touch${IFS}INJECTED;&$HOME|#.md"

    def test_value_reaches_the_command_literally_whatever_the_quotes_around_it(self) -> None:
        for argument in (
            "{plan}",
            "'{plan}'",
            '"{plan}"',
            "--plan={plan}",
            "'--plan={plan}'",
            '"--plan={plan}"',
            "it\\'s={plan}",
            "'a\\'{plan}'b'",
            "\"it's \\\" {plan}\"",
        ):
            with self.subTest(argument=argument):
                h = LoopHarness(self.tmp / f"w{len(list(self.tmp.iterdir()))}", verify_command=f"printf '%s\\n' {argument}")
                # The same command line with a plain word in place of the plan tells what surrounds it.
                plain = subprocess.run(["sh", "-c", f"printf '%s\\n' {argument}".replace("{plan}", "PLAN")], capture_output=True, text=True, check=True).stdout
                state, output = h.ov._run_verify(plan_file=self.PLAN, color=False)
                self.assertEqual((state, output), ("PASSED", plain.strip().replace("PLAN", self.PLAN)))
                self.assertFalse((h.repo / "INJECTED").exists())

    def test_task_is_quoted_and_a_plan_name_is_not_expanded_again(self) -> None:
        h = self.harness(verify_command="printf '%s\\n' {plan} {task}")
        state, output = h.ov._run_verify(plan_file="docs/plans/{task}.md", task_id="3;touch INJECTED", color=False)
        self.assertEqual((state, output), ("PASSED", "docs/plans/{task}.md\n3;touch INJECTED"))


class TestWhereTheValuesComeFrom(VerifyCase):
    """The goal decides what {plan} and {task} are. The reply may only fill in a task that the goal leaves open."""

    @staticmethod
    def _files(repo: pathlib.Path) -> None:
        """In the repository, besides README.md, and one next to it."""
        for name in ("PLAN.md", "docs/plan.md", "docs/plans/b-plan.md", "docs/project-state.md", "plans/x.md", "../outside.md"):
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text("# Plan\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "plans")
        git(repo, "push", "-q", "origin", "main")

    def _commands_of(self, h: LoopHarness) -> List[str]:
        """The verify commands that this run starts, as they are filled in."""
        commands: List[str] = []
        tell = h.ov.live.tell

        def told(**what: Any) -> None:
            if "command" in what:
                commands.append(what["command"])
            tell(**what)

        h.ov.live.tell = told  # type: ignore[method-assign]
        return commands

    def _run(self, goal: str, reply: str = "", *, command: str = "echo checking {task}", steer: str = "") -> str:
        """Runs one step and returns what was printed."""

        def turn(h: LoopHarness, n: int) -> str:
            self.feature(h, n)
            if steer and n == 1:
                h.ov.handle_live_line(steer)
            return f"{reply}\nSuggested commit: feat: x\nOVERSEER_NEXT: DONE\n"

        h = self.loop(turn, root=f"run{len(list(self.tmp.iterdir()))}", pre=self._files, verify_command=command)
        self.before = h.remote_ref("main")
        self.checked = self._commands_of(h)
        h.ov.run_autonomous_loop(goal, max_steps=2 if steer else 1)
        self.pushed = h.remote_ref("main") != self.before
        return h.out.getvalue()

    def _assert_paused(self, printed: str, why: str) -> None:
        self.assertIn(why, printed)
        self.assertEqual(self.checked, [])
        self.assertFalse(self.pushed)

    def test_task_of_the_goal_wins_over_the_ones_in_the_reply(self) -> None:
        for reply in ("Reused the helper that task 1 added.", "Implemented task 2.", ""):
            with self.subTest(reply=reply):
                printed = self._run("Implement task 2 of docs/plans/b-plan.md", reply, command="echo checking {task}; test {task} != 2")
                self.assertEqual(set(self.checked), {"echo checking 2; test 2 != 2"})
                self.assertIn("checking 2", printed)  # what a check that failed printed
                self.assertFalse(self.pushed)

    def test_reply_supplies_the_single_task_it_names_and_that_is_told(self) -> None:
        printed = self._run("Work through docs/plan.md task by task", "Task 3 is done: task 3 needed a helper.")
        self.assertEqual(self.checked, ["echo checking 3"])
        self.assertIn("{task} is 3, from the agent's reply", printed)
        self.assertTrue(self.pushed)

    def test_reply_that_names_several_or_none_does_not_tell_the_task(self) -> None:
        for reply, why in (
            ("Implemented task 2 with the helper of task 1.", "The agent's reply names more than one task (2, 1)"),
            ("Implemented task 2.1 and task 2.2.", "The agent's reply names more than one task (2.1, 2.2)"),
            ("Implemented the next one.", "there is no {task}"),
        ):
            with self.subTest(reply=reply):
                self._assert_paused(self._run("Work through docs/plan.md task by task", reply), why)

    def test_goal_with_several_tasks_does_not_tell_which_one_the_step_did(self) -> None:
        for goal in ("Do task 2 and then task 3", "Do tasks 2 and 3", "Do task 2 and 3", "Faça as tarefas 2 e 3"):
            with self.subTest(goal=goal):
                self._assert_paused(self._run(goal, "Implemented task 2."), "The goal names more than one task (2, 3)")

    def test_numbers_that_are_tasks(self) -> None:
        for text, tasks in (
            ("Implement tasks 1, 2 and 3 from docs/plan.md", ["1", "2", "3"]),
            ("Do tasks 1, 2, and 3", ["1", "2", "3"]),
            ("Tasks: 2, 3", ["2", "3"]),
            ("Do tasks #2 and #3", ["2", "3"]),
            ("Do tasks 3a & 3b", ["3a", "3b"]),
            ("Do tasks 1.2/1.3", ["1.2", "1.3"]),
            ("Do task 2-4", ["2", "4"]),
            ("Do tasks 2 – 4 of the plan", ["2", "4"]),
            ("Do task 2 to 4", ["2", "4"]),
            ("Do task 2, then 3", ["2", "3"]),
            ("Do task 2 and 3 as described in docs/plan.md", ["2", "3"]),
            ("Do task 2 or 3, whichever is easier", ["2", "3"]),
            ("Implemente as tarefas 1 a 3", ["1", "3"]),
            ("Faça a tarefa 2 e a tarefa 3", ["2", "3"]),
            ("Faça a tarefa 2 e 3 do plano", ["2", "3"]),
            # It names several, and there is no telling which.
            ("Do tasks 2 besides 3", ["2", "…"]),
            ("Task #7", ["7"]),
            ("task 1.2", ["1.2"]),
            ("Task 2.", ["2"]),
            ("task 2 of 5", ["2"]),
            ("Task 2/5 is done", ["2"]),
            ("tarefa 2 de 5", ["2"]),
            ("Do task 2 and 3 tests", ["2"]),
            ("Task 2, 3 files changed", ["2"]),
            ("Task 2, 1 file changed", ["2"]),
            ("Task 2 - 14 new tests, 200 passed", ["2"]),
            ("Task 2, 14 passed", ["2"]),
            ("Task 2 and 100% of the coverage", ["2"]),
            ("Tarefa 2 e 3 testes novos", ["2"]),
            ("Task 2\n- 3 is still open", ["2"]),
            ("Task 2 is done. Remaining tasks: 5", ["2"]),
            ("Task 2 is done, all 5 tasks pass", ["2"]),
            ("The next one of the tasks", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(orchestrator._named_tasks(text), tasks)

    def test_newer_instruction_of_the_user_wins_over_the_goal(self) -> None:
        self._run("Implement task 2", "Done.", steer="Now implement task 5")
        self.assertEqual(self.checked, ["echo checking 2", "echo checking 5"])

    def test_steer_of_the_turn_wins_over_the_goal(self) -> None:
        turns: List[str] = []

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            turns.append(role)
            (h.repo / "feature.txt").write_text("x\n", encoding="utf-8")
            if len(turns) == 1:
                h.ov.handle_live_line("!Implement task 5 instead")
                return result("codex", role, out, status="STEERED")
            out.write_text("Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        h = self.harness(impl=impl, verify_command="echo checking {task}")
        checked = self._commands_of(h)
        h.ov.run_autonomous_loop("Implement task 2", max_steps=1)
        self.assertEqual((len(turns), checked), (2, ["echo checking 5"]))

    def test_plan_of_the_goal_in_the_readme(self) -> None:
        self._run("Work through docs/plan.md task by task", "See docs/plans/b-plan.md.", command="test -f {plan}")
        self.assertEqual(self.checked, ["test -f docs/plan.md"])
        self.assertTrue(self.pushed)

    def test_plan_is_any_markdown_file_of_the_repository_that_the_goal_names(self) -> None:
        h = self.harness(pre=self._files, state_file="docs/project-state.md")
        for goal, plan in (
            ("Work through PLAN.md", "PLAN.md"),
            ("Do plans/x.md.", "plans/x.md"),
            ("Follow @docs/plan.md, please", "docs/plan.md"),
            ("Follow **./docs/plan.md** and [this](plans/x.md)", "docs/plan.md"),
            ("Update README.md as docs/plans/b-plan.md says", "docs/plans/b-plan.md"),
            ("Update README.md as docs/plan.md says", "docs/plan.md"),
            ("Go on from docs/project-state.md with plans/x.md", "plans/x.md"),
            (f"Follow {h.repo}/docs/plan.md", "docs/plan.md"),
            ("Do ../outside.md", ""),
            ("Do docs/missing.md", ""),
            ("Do docs/plan.mdx", ""),
        ):
            with self.subTest(goal=goal):
                self.assertEqual(h.ov._verify_values([goal], "Followed docs/plans/b-plan.md.", color=False), (plan, ""))

    def test_long_text_without_a_plan_is_read_quickly(self) -> None:
        h = self.harness()
        start = time.perf_counter()
        for text in ("x" * 200_000, "a/" * 100_000 + "x.md", "task" + " " * 200_000 + "x", "\0/a.md"):
            self.assertEqual(h.ov._verify_values([text], text, color=False), ("", ""))
        self.assertLess(time.perf_counter() - start, 5.0)

    def test_plan_that_the_goal_does_not_name_pauses_the_loop(self) -> None:
        printed = self._run("Do the next item", "Followed docs/plans/b-plan.md.", command="test -f {plan}")
        self._assert_paused(printed, "there is no {plan}")


@unittest.skipUnless(os.name == "posix", "process groups")
class TestVerifyThatDoesNotEnd(VerifyCase):
    def setUp(self) -> None:
        super().setUp()
        self.pidfile = self.tmp / "child.pid"
        self.addCleanup(self._kill_child)
        # The shell starts a child: ending only the shell would leave the child running.
        self.child = f"sleep 60 & echo $! > {shlex.quote(str(self.pidfile))}.new; mv {shlex.quote(str(self.pidfile))}.new {shlex.quote(str(self.pidfile))}"

    def _kill_child(self) -> None:
        if self.pidfile.is_file() and is_running(self._pid()):
            os.kill(self._pid(), 9)

    def _pid(self) -> int:
        return int(self.pidfile.read_text(encoding="utf-8"))

    def test_timeout_ends_the_command_and_is_a_failure_the_agent_is_told_about(self) -> None:
        h = self.loop(self.feature, verify_command=f"echo collecting; {self.child}; wait", verify_timeout_seconds=1, max_consecutive_failures=2)
        before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("The checks failed: timed out after 1 s and was ended", h.out.getvalue())
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "implement_strong")])
        self.assertIn("collecting", h.prompts[1][2])
        self.assertIn("timed out after 1 s", h.prompts[1][2])
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.remote_ref("main"), before)
        self.assertTrue(wait_for(lambda: not is_running(self._pid())), "the child is still running")

    def test_stop_ends_the_command_with_its_children_and_gives_no_result(self) -> None:
        h = self.harness(verify_command=f"{self.child}; wait")

        def stop() -> None:
            if wait_for(self.pidfile.is_file):
                h.ov.handle_live_line("/stop")

        typist = threading.Thread(target=stop)
        typist.start()
        state, _ = h.ov._run_verify(color=False)
        typist.join()
        self.assertEqual(state, "NO_RESULT")
        self.assertTrue(wait_for(lambda: not is_running(self._pid())), "the child is still running")

    def test_ctrl_c_ends_the_command(self) -> None:
        started: List["subprocess.Popen[str]"] = []

        class Interrupted(subprocess.Popen):  # type: ignore[type-arg]
            def wait(self, timeout: Optional[float] = None) -> int:
                if self not in started:
                    started.append(self)
                    raise KeyboardInterrupt
                return super().wait(timeout)

        h = self.harness(verify_command="exec sleep 60")
        with mock.patch.object(orchestrator.subprocess, "Popen", Interrupted):
            with self.assertRaises(KeyboardInterrupt):
                h.ov._run_verify(color=False)
        self.assertIsNotNone(started[0].returncode)

    def test_process_left_in_the_background_does_not_hold_the_result(self) -> None:
        h = self.harness(verify_command=f"{self.child}; echo ok", verify_timeout_seconds=20)
        self.assertEqual(h.ov._run_verify(color=False), ("PASSED", "ok"))
        self.assertTrue(is_running(self._pid()), "it is not Overseer's to end")


if __name__ == "__main__":
    unittest.main()
