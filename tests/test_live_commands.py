"""What the user types, at the prompt or while something runs: a command line never becomes a prompt,
/stop comes before anything that has not run yet, and a steer always reaches some turn."""

from __future__ import annotations

import pathlib
import re
import sys
import threading
import unittest
from typing import Callable, List, Optional
from unittest import mock

from overseer import orchestrator
from overseer.orchestrator import COMMANDS, Overseer, TurnOutcome, parse_command
from overseer.providers import ADAPTER_REGISTRY, ProviderAdapter, ProviderResult
from overseer.session import SessionTurn, build_prompt, build_review_prompt
from tests.helpers import LoopHarness, git, result
from tests.test_tree_tracking import TrackingCase


class LiveCase(TrackingCase):
    def chat(self, turn: Callable[[Overseer, int], Optional[str]]) -> LoopHarness:
        """A harness whose n-th turn calls `turn(ov, n)`, which may type live lines. The turn answers
        "reply n", or has the status that the call returns."""

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            n = len(h.calls)
            status = turn(h.ov, n)
            if status:
                return result("codex", role, out, status, -15)
            out.write_text(f"reply {n}\n", encoding="utf-8")
            return result("codex", role, out)

        h = self.harness(impl=impl)
        return h

    def repl(self, h: LoopHarness, *lines: str) -> None:
        feed = iter(lines)

        def input_fn(_prompt: str) -> str:
            try:
                return next(feed)
            except StopIteration:
                raise EOFError from None

        h.ov.run_repl(input_fn=input_fn, draw_initial_header=False)

    def asked(self, h: LoopHarness) -> List[str]:
        return [prompt.split("## Current instruction")[-1].strip() for _name, _role, prompt in h.prompts]


class TestCommandTable(LiveCase):
    def test_command_names(self) -> None:
        for line, expected in (
            ("/continue  ship the parser", ("/continue", "ship the parser")),
            ("/continued story", ("/continued", "story")),
            ("/STATUS", ("/status", "")),
            ("/quit", ("/exit", "")),
            ("Exit", ("/exit", "")),
            ("exit the loop early when empty", ("", "")),
            ("fix /etc/hosts", ("", "")),
        ):
            with self.subTest(line=line):
                self.assertEqual(parse_command(line), expected)

    def test_every_command_answers_in_both_modes_and_none_becomes_a_prompt(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        for name in COMMANDS:
            for mode in ("run", "prompt"):
                if mode == "prompt" and name in ("/continue", "/exit"):
                    continue  # these do run something, or end the REPL
                with self.subTest(command=name, mode=mode):
                    start = len(h.out.getvalue())
                    if mode == "run":
                        h.ov.handle_live_line(name)
                        if h.ov._quota_reader is not None:
                            h.ov._quota_reader.join(30)
                    else:
                        self.repl(h, name)
                    said = h.out.getvalue()[start:].replace(f"› {name}\n", "").replace("Closed", "")
                    self.assertRegex(said, r"[a-z]{3}")
                    self.assertNotIn("There is no command", said)
                    self.assertEqual((h.calls, h.ov.queued_prompt_count()), ([], 0))

    def test_unknown_command_typed_during_a_turn_is_not_queued(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        h.ov.handle_live_line("/foo bar")
        self.assertIn("There is no command `/foo`", h.out.getvalue())
        self.assertEqual(h.ov.queued_prompt_count(), 0)

    def test_bare_exit_typed_during_a_turn_is_not_queued(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        h.ov.handle_live_line("exit")
        self.assertIn("`/exit` works only at the prompt", h.out.getvalue())
        self.assertEqual(h.ov.queued_prompt_count(), 0)

    def test_command_of_a_running_turn_is_explained_at_the_prompt(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        self.repl(h, "/stop")
        self.assertIn("`/stop` works only while an agent works", h.out.getvalue())

    def test_text_after_a_command_without_arguments_does_not_run_it(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        self.repl(h, "remember this", "/new feature: export to csv")
        self.assertEqual(h.ov.session.load()["turn_count"], 2)
        h.ov.handle_live_line("/stop the flaky test from running")
        self.assertFalse(h.ov._stop_is_requested())
        self.assertEqual(h.out.getvalue().count("takes nothing after it"), 2)

    def test_help_lists_every_command(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        self.repl(h, "/help")
        for command in COMMANDS.values():
            self.assertIn(command.usage, h.out.getvalue())

    def test_switch_shows_the_registered_providers(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        with mock.patch.dict(ADAPTER_REGISTRY, {"my-agent": ProviderAdapter}):
            self.repl(h, "/help", "/switch nobody")
            h.ov.handle_live_line("/help")
            h.ov.handle_live_line("/switch nobody")
        self.assertEqual(h.out.getvalue().count("/switch [claude|codex|antigravity|opencode|devin|devin_plan|my-agent|auto]"), 4)
        self.assertEqual(h.ov.session.load()["pinned_provider"], "")


class TestSteer(LiveCase):
    def test_steer_without_an_active_turn_is_a_queued_prompt(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        h.ov.handle_live_line("/steer use tabs")
        self.assertIn('No agent works right now, so it goes into the next step', h.out.getvalue())
        self.assertEqual(h.ov.drain_queued_prompts(), ["use tabs"])

    def _instruction_after_steers(self, turn: str, *steers: str) -> str:
        """The instruction the agent ends up with when each start of its `turn` is redirected by the next steer."""
        pending = list(steers)
        name, option, reply = {
            "implement": ("codex", "impl", "OVERSEER_NEXT: DONE\n"),
            "review": ("antigravity", "review", "OVERSEER_REVIEW: APPROVED\n"),
        }[turn]

        def handler(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            if pending:
                h.ov.handle_live_line(f"!{pending.pop(0)}")
                return result(name, role, out, "STEERED", -15)
            out.write_text(reply, encoding="utf-8")
            if turn == "implement":
                (h.repo / "feature.txt").write_text("x\n", encoding="utf-8")
            return result(name, role, out)

        h = self.harness(**{option: handler})
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        prompts = [prompt for _name, role, prompt in h.prompts if role == turn]
        self.assertEqual(len(prompts), len(steers) + 1)
        return prompts[-1].split("## Current instruction")[-1]

    def test_every_steer_reaches_the_implementer_in_order(self) -> None:
        self.assertRegex(self._instruction_after_steers("implement", "use tabs", "be brief", "add docs"), r"(?s)use tabs.*be brief.*add docs.*Build feature")

    def test_every_steer_reaches_the_reviewer_in_order(self) -> None:
        """A review has no conversation memory, where the earlier ones could still be read."""
        self.assertRegex(self._instruction_after_steers("review", "read the tests", "be brief", "and the docs"), r"(?s)read the tests.*be brief.*and the docs.*Build feature")

    def test_steer_that_arrives_as_the_agent_finishes_goes_into_the_next_step(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            (h.repo / f"part{n}.txt").write_text("x\n", encoding="utf-8")
            if n == 1:
                h.ov.handle_live_line("!use tabs")
                return "OVERSEER_NEXT: CONTINUE\n"
            return None

        h = self.loop(turn)
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        implement = [prompt for _name, role, prompt in h.prompts if role == "implement"]
        self.assertEqual(len(implement), 2)
        self.assertIn("Live user instruction (highest priority):\n- use tabs", implement[1])
        self.assertIn("it goes into the next step", h.out.getvalue())

    def test_turn_steered_too_many_times_pauses_and_keeps_the_last_steer(self) -> None:
        def turn(ov: Overseer, n: int) -> Optional[str]:
            ov.handle_live_line(f"!idea {n}")
            return "STEERED"

        h = self.chat(turn)
        with mock.patch.object(orchestrator, "MAX_STEER_RESTARTS", 2):
            outcome = h.ov.ask("task")
        self.assertEqual((len(h.calls), outcome.status), (3, "PAUSED"))
        self.assertEqual(h.ov.drain_queued_prompts(), ["idea 3"])

    def test_turn_interrupted_by_nobody_is_not_finished_work(self) -> None:
        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (h.repo / "half.txt").write_text("half\n", encoding="utf-8")
            return result("codex", role, out, "STEERED", -15)

        h = self.harness(impl=impl)
        head = git(h.repo, "rev-parse", "HEAD")
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(outcomes[-1].status, "PAUSED")
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)


class TestStop(LiveCase):
    def feature(self, h: LoopHarness, n: int) -> Optional[str]:
        (h.repo / "feature.txt").write_text(f"v{n}\n", encoding="utf-8")
        return None

    def stop_after_commit(self, h: LoopHarness) -> List[TurnOutcome]:
        commit = h.ov._commit_tree

        def commit_then_stop(*args: object, **kwargs: object) -> Optional[str]:
            sha = commit(*args, **kwargs)  # type: ignore[arg-type]
            h.ov.handle_live_line("/stop")
            return sha

        with mock.patch.object(h.ov, "_commit_tree", commit_then_stop):
            return h.ov.run_autonomous_loop("Build feature", max_steps=2)

    def test_stop_typed_while_a_turn_is_being_prepared_starts_no_agent(self) -> None:
        h = self.loop(self.feature)
        runner = h.ov._agy_usage_runner
        assert runner is not None

        def stop_and_run(env: dict) -> tuple:
            h.ov.handle_live_line("/stop")
            return runner(env)

        h.ov._agy_usage_runner = stop_and_run
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(h.calls, [])
        self.assertEqual([(o.status, o.pause_reason) for o in outcomes], [("PAUSED", "stopped, as you asked")])

    def test_commands_typed_after_quotas_do_not_wait_for_agy(self) -> None:
        h = self.loop(self.feature)
        asked, answer = threading.Event(), threading.Event()
        self.addCleanup(answer.set)

        def slow(_env: dict) -> tuple:
            asked.set()
            answer.wait(30)
            return 1, ""

        h.ov._agy_usage_runner = slow
        for line in ("/quotas", "/quotas", "/stop"):
            h.ov.handle_live_line(line)
        self.assertTrue(h.ov._stop_is_requested())
        self.assertTrue(asked.wait(30))
        self.assertIn("Already reading", h.out.getvalue())
        self.assertNotIn("builds next", h.out.getvalue())
        answer.set()
        reader = h.ov._quota_reader
        assert reader is not None
        reader.join(30)
        self.assertEqual(len(re.findall("Codex +builds next", h.out.getvalue())), 1)

    def test_error_in_quotas_is_told(self) -> None:
        h = self.loop(self.feature)
        with mock.patch.object(h.ov, "quotas", side_effect=OSError("disk is full")):
            h.ov.handle_live_line("/quotas")
            reader = h.ov._quota_reader
            assert reader is not None
            reader.join(30)
        self.assertIn("Could not read the quotas: disk is full", h.out.getvalue())

    def test_stop_typed_as_the_agent_hits_its_limit_starts_no_handover(self) -> None:
        def turn(ov: Overseer, _n: int) -> Optional[str]:
            ov.handle_live_line("/stop")
            return "RATE_LIMIT"

        h = self.chat(turn)
        self.assertEqual(h.ov.ask("task").pause_reason, "stopped, as you asked")
        self.assertEqual(len(h.calls), 1)
        self.assertNotIn("takes over", h.out.getvalue())

    def test_stop_typed_during_the_commit_starts_no_verify_review_or_push(self) -> None:
        h = self.loop(self.feature, verify_command="true")
        before = h.remote_ref("main")
        self.stop_after_commit(h)
        self.assertNotIn("The checks", h.out.getvalue())
        self.assertEqual(h.review_turns(), 0)
        self.assertEqual(h.remote_ref("main"), before)
        self.assertTrue(h.ov.loop_failed)

    def test_stop_typed_during_the_commit_prevents_the_push_without_gates(self) -> None:
        h = self.loop(self.feature, cross_review=False)
        before = h.remote_ref("main")
        self.stop_after_commit(h)
        self.assertEqual(h.remote_ref("main"), before)
        self.assertIn("Not pushed: stopped, as you asked", h.out.getvalue())

    def test_approved_commit_held_back_by_stop_goes_with_the_next_push(self) -> None:
        def review(h: LoopHarness, n: int) -> Optional[str]:
            if n == 1:
                h.ov.handle_live_line("/stop")
            return None

        h = self.loop(self.feature, review=review)
        before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(h.remote_ref("main"), before)
        self.assertFalse(h.ov.loop_failed, "the gates approved it; only the push was not wanted")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))

    def test_stop_typed_as_the_reviewer_rejects_starts_no_fix(self) -> None:
        def review(h: LoopHarness, _n: int) -> Optional[str]:
            h.ov.handle_live_line("/stop")
            return "1. broken\nOVERSEER_REVIEW: REJECTED\n"

        h = self.loop(self.feature, review=review)
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual((h.impl_turns(), h.review_turns()), (1, 1))

    def test_stop_drops_what_was_typed_before_it_and_not_what_was_typed_after(self) -> None:
        def turn(ov: Overseer, n: int) -> Optional[str]:
            if n > 1:
                return None
            for line in ("old idea", "!old steer", "/stop", "new idea"):
                ov.handle_live_line(line)
            return "STEERED"

        h = self.chat(turn)
        self.repl(h, "first task")
        self.assertEqual(self.asked(h), ["first task", "new idea"])
        self.assertIn("2 prompts from before /stop are dropped", h.out.getvalue())

    def test_resume_does_not_cancel_a_stop(self) -> None:
        def turn(ov: Overseer, n: int) -> Optional[str]:
            ov.handle_live_line("/stop")
            ov.handle_live_line("/resume")
            return "STEERED"

        h = self.chat(turn)
        self.assertEqual(h.ov.ask("task").pause_reason, "stopped, as you asked")
        self.assertIn("Already stopping", h.out.getvalue())
        self.assertNotIn("Going on", h.out.getvalue())

    def test_stop_ends_with_the_turn_it_was_typed_in(self) -> None:
        def turn(ov: Overseer, n: int) -> Optional[str]:
            if n == 1:
                ov.handle_live_line("/stop")
                return "STEERED"
            return None

        h = self.chat(turn)
        self.assertEqual(h.ov.ask("one").status, "PAUSED")
        self.assertEqual(h.ov.ask("two").response_text, "reply 2")


class TestQueue(LiveCase):
    def test_pause_typed_during_a_chat_turn_holds_the_queued_prompts(self) -> None:
        def turn(ov: Overseer, n: int) -> Optional[str]:
            if n == 1:
                ov.handle_live_line("then add tests")
                ov.handle_live_line("/pause")
            return None

        h = self.chat(turn)
        self.repl(h, "first task", "/queue")
        self.assertEqual(self.asked(h), ["first task"])
        self.assertIn("  1  then add tests", h.out.getvalue())

    def test_queue_clear_drops_prompts_that_wait_behind_a_queued_one(self) -> None:
        def turn(ov: Overseer, n: int) -> Optional[str]:
            for line in {1: ("second", "third"), 2: ("/queue clear",)}.get(n, ()):
                ov.handle_live_line(line)
            return None

        h = self.chat(turn)
        self.repl(h, "first")
        self.assertEqual(self.asked(h), ["first", "second"])

    def test_loop_says_which_queued_prompts_it_did_not_use(self) -> None:
        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            h.ov.handle_live_line("also update the docs")
            return None

        h = self.loop(turn)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("1 queued prompt that this run did not use stays for the next one", h.out.getvalue())
        self.assertEqual(h.ov.queued_prompt_count(), 1)


class TestInterrupt(LiveCase):
    def _interrupted(self, line: str, *typed: str) -> str:
        """What is printed when Ctrl+C ends what `line` started, after `typed` was queued."""

        def turn(ov: Overseer, _n: int) -> Optional[str]:
            for text in typed:
                ov.handle_live_line(text)
            raise KeyboardInterrupt

        h = self.chat(turn)
        self.repl(h, line)
        self.assertEqual((len(h.calls), h.ov.queued_prompt_count()), (1, 0))
        return h.out.getvalue()

    def test_ctrl_c_in_a_prompt_says_how_many_queued_prompts_it_drops(self) -> None:
        self.assertIn("Interrupted: back at the prompt, without the 2 prompts that waited\n", self._interrupted("first turn", "use tabs", "rename it"))

    def test_ctrl_c_in_the_loop_says_how_many_queued_prompts_it_drops(self) -> None:
        self.assertIn("Interrupted: back at the prompt, without the prompt that waited\n", self._interrupted("/continue the goal", "use tabs"))

    def test_ctrl_c_says_nothing_about_an_empty_queue(self) -> None:
        self.assertIn("Interrupted: back at the prompt\n", self._interrupted("first turn"))


class TestAgentThatCannotRun(LiveCase):
    def test_missing_executable_ends_the_loop_instead_of_the_process(self) -> None:
        def impl(_role: str, _p: pathlib.Path, _out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            raise FileNotFoundError(2, "No such file or directory", "codex")

        h = self.harness(impl=impl, review=impl, max_consecutive_failures=2)  # nobody that takes over can run either
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=5)
        self.assertEqual([o.status for o in outcomes], ["ERROR", "ERROR"])
        self.assertIn("No such file or directory: 'codex'", outcomes[-1].pause_reason)
        self.assertEqual(h.exit_code(outcomes), 1)

    def test_agent_that_cannot_run_does_not_answer_with_an_earlier_reply(self) -> None:
        def turn(_ov: Overseer, n: int) -> Optional[str]:
            if n == 2:
                raise PermissionError(13, "Permission denied", "codex")
            return None

        h = self.chat(turn)
        self.assertEqual(h.ov.ask("one").response_text, "reply 1")
        h.ov.session.reset()
        self.assertEqual(h.ov.ask("two").response_text, "")

    def test_prompt_that_cannot_be_an_argument_is_an_error_of_the_turn(self) -> None:
        class PromptInArguments(ProviderAdapter):
            name = "codex"

            def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
                return [sys.executable, "-c", "pass", prompt_path.read_text(encoding="utf-8")]

        h = self.chat(lambda _ov, _n: None)
        assert h.ov._custom_adapters is not None
        h.ov._custom_adapters["codex"] = PromptInArguments(h.repo, {})
        outcome = h.ov.ask("explain this log: " + "x" * 5_000_000)
        self.assertEqual(outcome.status, "ERROR")
        self.assertIn("could not start the codex CLI", outcome.pause_reason)

    def test_nul_in_the_conversation_does_not_break_the_next_turns(self) -> None:
        """A program argument cannot carry it, and the memory goes into every later prompt."""

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("the byte is \0here", encoding="utf-8")
            return result("codex", role, out)

        h = self.harness(impl=impl)
        h.ov.ask("explain this byte: \0!")
        h.ov.ask("go on")
        self.assertEqual(
            [turn.content for turn in h.ov.session.recent_turns()],
            ["explain this byte: !", "the byte is here", "go on", "the byte is here"],
        )
        self.assertIn("explain this byte: !", h.prompts[0][2])
        self.assertEqual([prompt.count("\0") for _name, _role, prompt in h.prompts], [0, 0])

    def test_nul_saved_by_an_earlier_version_stays_out_of_the_prompts(self) -> None:
        turn = SessionTurn(role="assistant", content="the byte is \0here", provider="codex")
        chat = build_prompt(
            project_name="demo", user_message="go on\0", provider="codex", recent_turns=[turn], head_sha="", git_status_short=""
        )
        review = build_review_prompt(project_name="demo", provider="claude", head_sha="", request="Review\0 it.")
        self.assertIn("the byte is here", chat)
        self.assertIn("Review it.", review)
        self.assertNotIn("\0", chat + review)

    def test_agent_that_cleans_ignored_files_still_answers(self) -> None:
        class Cleaner(ProviderAdapter):
            name = "codex"

            def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
                return [sys.executable, "-c", "import shutil; shutil.rmtree('.overseer', ignore_errors=True); print('cleaned')"]

        h = self.chat(lambda _ov, _n: None)
        assert h.ov._custom_adapters is not None
        h.ov._custom_adapters["codex"] = Cleaner(h.repo, {})
        outcome = h.ov.ask("clean the repository")
        self.assertEqual((outcome.status, outcome.response_text), ("DONE", "cleaned"))
        self.assertEqual([t.content for t in h.ov.session.recent_turns()][-1:], ["cleaned"])


if __name__ == "__main__":
    unittest.main()
