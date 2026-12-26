"""The command line and the prompt: what is a command, what is sent to an agent, and the exit codes."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Callable, Dict, List, Optional, Tuple
from unittest import mock

from overseer import cli
from overseer.config import OverseerConfig
from overseer.decisions import DecisionStore
from overseer.orchestrator import Overseer, TurnOutcome
from overseer.providers import ProviderAdapter, ProviderResult
from overseer.state import LockHeldError

from tests.helpers import CliCase, Sandbox


class ScriptedAdapter(ProviderAdapter):
    """Notes the instruction it got, and answers with what a function returns."""

    def __init__(self, name: str, repo_root: pathlib.Path, on_turn: Callable[[str, pathlib.Path], str]) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._on_turn = on_turn
        self.instructions: List[str] = []

    def run(  # type: ignore[override]
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        prompt = prompt_path.read_text(encoding="utf-8")
        self.instructions.append(prompt.split("## Current instruction")[-1].strip())
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(self._on_turn(prompt, out_path), encoding="utf-8")
        return ProviderResult(self.name, role, "DONE", 0, out_path, pathlib.Path(f"{out_path}.log"))


def _overseer_with_fake_codex(sb: Sandbox, on_turn: Callable[[str, pathlib.Path], str]) -> Tuple[Overseer, ScriptedAdapter, io.StringIO]:
    out = io.StringIO()
    adapter = ScriptedAdapter("codex", sb.repo, on_turn)
    ov = Overseer(
        OverseerConfig(repo_root=sb.repo),
        out_stream=out,
        home_dir=sb.home,
        base_env={"PATH": str(sb.bin), "HOME": str(sb.home), "FAKE_AGENT_DIR": str(sb.agent_dir)},
        adapters={"codex": adapter},
        agy_usage_runner=lambda _env: (1, ""),
    )
    return ov, adapter, out


class TestTextThatLooksLikeACommand(CliCase):
    def test_mistyped_subcommand_is_not_sent_to_an_agent(self) -> None:
        for word in ("statu", "quota", "docter", "continu", "decision"):
            with self.subTest(word=word):
                before = len(self.sb.agent_runs())
                rc, _out, _err = self.sb.run_cli([word])
                self.assertEqual(len(self.sb.agent_runs()), before)
                self.assertNotEqual(rc, 0)

    def test_unknown_slash_command_in_idle_repl_is_not_sent_to_an_agent(self) -> None:
        """A command that only works during a turn (/stop, /pause) or a mistyped one (/quota)."""
        with mock.patch.object(sys, "stdin", io.StringIO("")):
            for line in ("/stop", "/pause", "/queue", "/quota", "/QUOTAS", "/statsu"):
                with self.subTest(line=line), tempfile.TemporaryDirectory() as td:
                    sb = Sandbox(pathlib.Path(td))
                    ov, adapter, _out = _overseer_with_fake_codex(sb, lambda _p, _o: "ok\n")
                    feed = iter([line])

                    def input_fn(_prompt: str, feed: object = feed) -> str:
                        try:
                            return next(feed)  # type: ignore[call-overload]
                        except StopIteration:
                            raise EOFError from None

                    ov.run_repl(input_fn=input_fn)
                    self.assertEqual(adapter.instructions, [])

    def test_repl_command_typed_during_a_turn_is_not_queued_for_the_agent(self) -> None:
        """A command that only works at the idle prompt (/exit, /new, /clear) is not queued as an
        instruction."""
        with mock.patch.object(sys, "stdin", io.StringIO("")):
            for line in ("/exit", "/new", "/clear"):
                with self.subTest(line=line), tempfile.TemporaryDirectory() as td:
                    sb = Sandbox(pathlib.Path(td))
                    holder: Dict[str, Overseer] = {}
                    typed: List[str] = []

                    def on_turn(_prompt: str, _out: pathlib.Path, line: str = line) -> str:
                        if not typed:
                            typed.append(line)
                            holder["ov"].handle_live_line(line)  # typed by the user during step 1
                            return "step 1\nOVERSEER_NEXT: CONTINUE\n"
                        return "step 2\nOVERSEER_NEXT: DONE\n"

                    ov, adapter, _out = _overseer_with_fake_codex(sb, on_turn)
                    holder["ov"] = ov
                    ov.run_autonomous_loop("goal", max_steps=2, auto_cross_review=False)
                    leaked = [text for text in adapter.instructions if f"- {line}" in text]
                    self.assertEqual(leaked, [])


class TestExitCodes(CliCase):
    def test_continue_exits_nonzero_when_the_loop_pauses_for_the_user(self) -> None:
        self.sb.reply("codex", "I need a decision.\nOVERSEER_NEXT: PAUSE_FOR_USER: choose the database\n")
        rc, out, _err = self.sb.run_cli(["continue", "--max-steps", "3"])
        self.assertEqual(len(self.sb.agent_runs()), 1, out[-300:])
        self.assertIn("Paused: choose the database", out)
        self.assertNotEqual(rc, 0)

    def test_blocked_with_a_reason_and_no_separator_is_not_committed(self) -> None:
        self.sb.reply("codex", "I left a stub.\nSTATUS: BLOCKED needs the production API key\nSuggested commit: feat: stub\n", touch=True)
        rc, out, _err = self.sb.run_cli(["continue", "--no-review"])
        self.assertEqual(rc, 1)
        self.assertIn("BLOCKED: needs the production API key", out)
        self.assertNotIn("Committed", out)

    def test_continue_exits_nonzero_when_the_push_fails(self) -> None:
        """There is no `origin` to push to."""
        self.sb.reply("codex", "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", touch=True)
        rc, out, _err = self.sb.run_cli(["--auto-push", "--no-review", "continue", "--max-steps", "1"])
        self.assertIn("Not pushed", out)
        self.assertNotEqual(rc, 0)


class TestCliRoughEdges(CliCase):
    def test_global_flags_are_accepted_after_the_subcommand(self) -> None:
        for argv in (["status", "--json"], ["decisions", "--json"]):
            with self.subTest(argv=argv):
                rc, out, err = self.sb.run_cli(argv)
                last = (err.strip().splitlines() or [""])[-1]
                self.assertEqual(rc, 0, f"`overseer {' '.join(argv)}` returned {rc!r}: {last}")
                self.assertIsInstance(json.loads(out), dict)

    def test_direct_prompt_reports_a_held_lock_without_a_traceback(self) -> None:
        (self.sb.repo / ".overseer").mkdir()
        lock = {"pid": os.getppid(), "hostname": "other", "acquired_at": time.time()}
        (self.sb.repo / ".overseer" / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
        rc, _out, _err = self.sb.run_cli(["fix", "the", "bug"])
        self.assertEqual(self.sb.agent_runs(), [])
        self.assertIsInstance(rc, int)
        self.assertNotEqual(rc, 0)

    def test_direct_prompt_handles_ctrl_c_without_a_traceback(self) -> None:
        class Interrupted(ProviderAdapter):
            name = "codex"

            def run(self, *_args: object, **_kwargs: object) -> ProviderResult:  # type: ignore[override]
                raise KeyboardInterrupt

        real_overseer = cli.Overseer

        def factory(cfg: OverseerConfig) -> Overseer:
            return real_overseer(cfg, adapters={"codex": Interrupted(cfg.repo_root, {})})

        with mock.patch.object(cli, "Overseer", side_effect=factory):
            rc, _out, _err = self.sb.run_cli(["fix", "the", "bug"])
        self.assertIsInstance(rc, int)
        self.assertNotEqual(rc, 0)


class TestGlobalFlagPosition(unittest.TestCase):
    def test_flag_before_the_subcommand_survives_the_subcommand_parser(self) -> None:
        args = cli.build_parser().parse_args(["--json", "--auto-push", "--no-verify", "continue", "goal"])
        self.assertEqual((args.json, args.auto_push, args.no_verify, args.goal), (True, True, True, ["goal"]))

    def test_flag_after_the_subcommand_is_applied(self) -> None:
        args = cli.build_parser().parse_args(["continue", "--no-push", "goal", "--no-commit", "--no-review"])
        self.assertEqual((args.auto_push, args.auto_commit, args.no_review, args.goal), (False, False, True, ["goal"]))

    def test_last_flag_wins_when_given_on_both_sides(self) -> None:
        args = cli.build_parser().parse_args(["--auto-push", "continue", "--no-push"])
        self.assertIs(args.auto_push, False)

    def test_absent_flags_leave_the_configuration_alone(self) -> None:
        args = cli.build_parser().parse_args(["continue"])
        self.assertEqual((args.json, args.auto_commit, args.auto_push, args.no_verify, args.no_review), (False, None, None, False, False))


class TestMistypedSubcommand(CliCase):
    def test_error_names_the_similar_subcommand(self) -> None:
        for argv in (["statu"], ["STATUS"], ["--json", "statu"], ["statu", "--json"]):
            with self.subTest(argv=argv):
                rc, _out, err = self.sb.run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertIn("did you mean `status`?", err)

    def test_other_words_and_sentences_are_still_prompts(self) -> None:
        for prompt in ("hello", "statu of the build", "Continue the migration", "fix --no-push bug", ""):
            with self.subTest(prompt=prompt):
                self.assertEqual(cli._mistyped_subcommand(prompt), "")


class TestSlashCommandInTheShell(CliCase):
    def test_it_is_refused_and_not_sent_to_an_agent(self) -> None:
        for argv, hint in (
            (["/pause"], "inside a session"),
            (["/switch", "claude"], "inside a session"),
            (["--no-review", "/nope"], "inside a session"),
            (["/etc/hosts what is this"], "inside a session"),
            (["/continue", "do", "it"], "`overseer continue`"),
            (["/quotas"], "did you mean `quotas`?"),
        ):
            with self.subTest(argv=argv):
                code, _out, err = self.sb.run_cli(argv)
                self.assertEqual((code, self.sb.agent_runs()), (2, []))
                self.assertIn(hint, err)

    def test_slash_later_in_the_prompt_is_text(self) -> None:
        self.assertEqual(self.sb.run_cli(["explain", "/etc/hosts"])[0], 0)
        self.assertEqual(len(self.sb.agent_runs()), 1)


class TestClosedStandardStreams(CliCase):
    def run_with(self, redirections: str, *argv: str) -> "subprocess.CompletedProcess[str]":
        env = {**self.sb.env(), "PYTHONPATH": str(pathlib.Path(cli.__file__).resolve().parents[1]), "PYTHONDONTWRITEBYTECODE": "1"}
        command = shlex.join([sys.executable, "-m", "overseer.cli", *argv])
        return subprocess.run(
            ["/bin/sh", "-c", f"{command} {redirections}"], cwd=self.sb.repo, env=env, capture_output=True, text=True, timeout=60, check=False
        )

    def test_loop_runs_as_it_does_without_a_terminal(self) -> None:
        self.sb.reply("codex", "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", touch=True)
        for runs, redirections in enumerate(("</dev/null", "<&-", "<&- >&-", "<&- >&- 2>&-"), 1):
            with self.subTest(redirections):
                proc = self.run_with(redirections, "--no-review", "continue", "goal", "--max-steps", "1")
                self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                self.assertEqual(len(self.sb.agent_runs()), runs)

    def test_prompt_ends_at_once(self) -> None:
        proc = self.run_with("<&-")
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertIn("Closed", proc.stdout)


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class TestContinueExitCode(CliCase):
    DONE = TurnOutcome(ok=True, provider="codex", response_text="", status="DONE", control_signal="DONE")
    PAUSED = TurnOutcome(ok=True, provider="codex", response_text="", status="PAUSED", control_signal="PAUSE_FOR_USER")
    ERROR = TurnOutcome(ok=False, provider="codex", response_text="", status="ERROR")

    def _continue(
        self,
        outcomes: List[TurnOutcome],
        *,
        tty: bool = False,
        raises: Optional[BaseException] = None,
        repl_code: int = 0,
        **flags: bool,
    ) -> Tuple[object, str, bool]:
        """Runs `overseer continue` over a loop that ends as described: (exit code, stderr, REPL opened)."""

        def loop(ov: Overseer, _goal: str, *, max_steps: int = 10, always: bool = False, stories: bool = False) -> List[TurnOutcome]:
            for name, value in flags.items():
                self.assertTrue(hasattr(ov, name), name)
                setattr(ov, name, value)
            if raises is not None:
                raise raises
            return outcomes

        stream = _Tty if tty else io.StringIO
        err = io.StringIO()
        old_cwd = os.getcwd()
        os.chdir(self.sb.repo)
        try:
            with mock.patch.dict(os.environ, self.sb.env(), clear=True), \
                    mock.patch.object(Overseer, "run_autonomous_loop", loop), \
                    mock.patch.object(Overseer, "run_repl", return_value=repl_code) as repl, \
                    mock.patch.object(sys, "stdin", stream()), \
                    contextlib.redirect_stdout(stream()), contextlib.redirect_stderr(err):
                rc = cli.main(["continue", "goal"])
        finally:
            os.chdir(old_cwd)
        return rc, err.getvalue(), repl.called

    def test_exit_code_reports_how_the_loop_ended_with_and_without_a_terminal(self) -> None:
        cases: List[Tuple[str, List[TurnOutcome], Dict[str, bool], int]] = [
            ("goal completed", [self.DONE], {}, 0),
            ("paused for the user", [self.DONE, self.PAUSED], {}, 1),
            ("turn failed", [self.ERROR], {}, 1),
            ("no turn ran", [], {}, 1),
            ("gate failed", [self.DONE], {"loop_failed": True}, 1),
            ("/pause between turns", [self.DONE], {"_pause_requested": True}, 1),
            ("/stop between turns", [self.DONE], {"_stop_requested": True}, 1),
        ]
        for tty in (False, True):
            for label, outcomes, flags, expected in cases:
                with self.subTest(case=label, tty=tty):
                    rc, _err, repl_opened = self._continue(outcomes, tty=tty, **flags)
                    self.assertEqual(rc, expected)
                    self.assertEqual(repl_opened, tty)

    def test_repl_failure_is_not_hidden_by_a_completed_loop(self) -> None:
        rc, _err, _repl = self._continue([self.DONE], tty=True, repl_code=1)
        self.assertEqual(rc, 1)

    def test_ctrl_c_is_reported_with_and_without_a_terminal(self) -> None:
        rc, err, repl_opened = self._continue([], raises=KeyboardInterrupt())
        self.assertEqual((rc, repl_opened), (130, False))
        self.assertIn("interrupted", err)
        rc, _err, repl_opened = self._continue([], raises=KeyboardInterrupt(), tty=True)
        self.assertEqual((rc, repl_opened), (130, True))

    def test_lock_held_by_another_process_ends_with_a_message(self) -> None:
        rc, err, repl_opened = self._continue([], raises=LockHeldError("Overseer is already running"), tty=True)
        self.assertEqual((rc, repl_opened), (1, False))
        self.assertEqual(err, "[overseer] Overseer is already running\n")


class TestSubcommandInterrupt(CliCase):
    def test_ctrl_c_in_a_subcommand_ends_without_a_traceback(self) -> None:
        with mock.patch.object(Overseer, "preflight", side_effect=KeyboardInterrupt):
            for command in ("doctor", "quotas"):
                with self.subTest(command=command):
                    rc, _out, err = self.sb.run_cli([command])
                    self.assertEqual(rc, 130)
                    self.assertIn("interrupted", err)


class TestDecisionCommands(CliCase):
    def _write_items(self, items: object, answers: Optional[object] = None) -> None:
        root = self.sb.repo / ".overseer"
        root.mkdir(exist_ok=True)
        (root / "decisions.json").write_text(json.dumps(items), encoding="utf-8")
        if answers is not None:
            (root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")

    def test_answer_rejects_an_option_that_is_not_in_the_list(self) -> None:
        self._write_items([{"id": "theme", "title": "Pick theme", "options": [{"id": "a", "text": "Dark"}, {"id": "b", "text": "Light"}]}])
        rc, out, _err = self.sb.run_cli(["answer", "theme", "zzz"])
        answers_path = self.sb.repo / ".overseer" / "answers.json"
        recorded = json.loads(answers_path.read_text(encoding="utf-8")) if answers_path.exists() else {}
        self.assertNotIn("theme", recorded, out)
        self.assertNotEqual(rc, 0)

    def test_answer_reports_what_the_store_refuses(self) -> None:
        for error in (KeyError("Decision not found: theme"), ValueError("Decision not found: theme")):
            with self.subTest(error=type(error).__name__), mock.patch.object(DecisionStore, "answer", side_effect=error):
                rc, out, err = self.sb.run_cli(["answer", "theme", "zzz"])
                self.assertEqual((rc, out), (2, ""))
                self.assertEqual(err, "[overseer] Decision not found: theme\n")

    def test_malformed_decision_files_do_not_crash_every_command(self) -> None:
        """The agents edit both files."""
        cases = {
            "item that is text": (["oops"], None),
            "null item": ([None], None),
            "answer that is text": ([{"id": "db", "title": "DB"}], {"db": "a"}),
            "null answer": ([{"id": "db", "title": "DB"}], {"db": None}),
        }
        for label, (items, answers) in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                self.sb = Sandbox(pathlib.Path(td))
                self._write_items(items, answers)
                self.sb.reply("codex", "ok\n")
                rc, _out, _err = self.sb.run_cli(["decisions"])
                self.assertIsInstance(rc, int, f"`overseer decisions`: {rc}")
                rc, _out, _err = self.sb.run_cli(["say", "hi"])
                self.assertIsInstance(rc, int, f"prompt direto: {rc}")


if __name__ == "__main__":
    unittest.main()
