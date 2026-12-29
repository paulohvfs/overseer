"""`always`: the loop waits for quota and begins again by itself, until nothing is left to do or the user ends it."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Callable, Iterator, List
from unittest import mock

from overseer import live, orchestrator
from overseer.cli import main
from overseer.decisions import DecisionStore
from overseer.team import Team, save_team

from .helpers import REVIEW_ROLES, Harness, ProviderResult, implement_then_approve, reply, reply_implemented, reply_rejected, wait_for, write_codex_quota


def one_commit(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
    """The first turn has something to do, and the next ones find nothing."""
    if role in REVIEW_ROLES or not (h.repo / "feature.txt").exists():
        return implement_then_approve(h, provider, role, prompt, out)
    return reply(provider, role, out, "Nothing is left.\nOVERSEER_NEXT: DONE\n")


def asks_the_user(_h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
    return reply(provider, role, out, "OVERSEER_NEXT: PAUSE_FOR_USER: which database?\n")


class TestAlways(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        state = mock.patch.dict("os.environ", {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)

    @contextlib.contextmanager
    def running(self, h: Harness, **how: object) -> Iterator[threading.Thread]:
        """The loop in the background. It ends with the test, whatever happens in between."""
        thread = threading.Thread(target=lambda: h.ov.run_autonomous_loop("Build", draw_header=False, **{"always": True, **how}), daemon=True)  # type: ignore[arg-type]
        thread.start()
        try:
            yield thread
        finally:
            h.ov.handle_live_line("/stop")
            thread.join(15)
            self.assertFalse(thread.is_alive())

    def ends(self, thread: threading.Thread) -> None:
        thread.join(15)
        self.assertFalse(thread.is_alive())

    def told(self, h: Harness, name: str) -> object:
        return (live.read_json(h.repo / ".overseer" / live.LIVE_NAME) or {}).get(name)

    def waits(self, h: Harness, times: int = 1) -> None:
        self.assertTrue(wait_for(lambda: len(re.findall(r"Everyone is out of quota|Next try at", h.notices())) == times and self.told(h, "phase") == "waiting"), h.notices())

    @unittest.skipUnless(sys.platform == "darwin", "only a Mac has caffeinate")
    def test_the_mac_stays_awake_only_while_the_loop_runs(self) -> None:
        def held() -> bool:
            listed = subprocess.run(["/bin/ps", "-axo", "ppid=,command="], capture_output=True, text=True, check=True).stdout
            return any(line.split()[0] == str(os.getpid()) and "caffeinate -i" in line for line in listed.splitlines())

        self.assertFalse(held())
        with self.running(Harness(self.root, asks_the_user)):
            self.assertTrue(wait_for(held))
        self.assertFalse(held())

    def test_a_stop_in_the_first_moment_counts(self) -> None:
        for stories in (False, True):
            with self.subTest(stories=stories):
                h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), one_commit)

                @contextlib.contextmanager
                def stopped_at_once() -> Iterator[None]:
                    h.ov.handle_live_line("/stop")  # the panel shows the run already, and the first round has not begun
                    yield

                with mock.patch("overseer.orchestrator.stay_awake", stopped_at_once):
                    h.ov.run_autonomous_loop("" if stories else "Build", draw_header=False, always=True, stories=stories)
                self.assertEqual(h.calls, [])
                h.ov.run_autonomous_loop("Build", draw_header=False)  # and it is not about the next run
                self.assertTrue(h.calls)

    def test_it_begins_again_until_a_round_finds_nothing_to_do(self) -> None:
        for always, rounds in ((True, 2), (False, 1)):
            with self.subTest(always=always):
                h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), one_commit)
                h.ov.run_autonomous_loop("Build", draw_header=False, always=always)
                self.assertEqual(sum(role not in REVIEW_ROLES for _, role in h.calls), rounds)
                self.assertEqual("Nothing is left to do" in h.notices(), always)
                self.assertFalse(h.ov.loop_failed)
                self.assertIsNone(h.ov.store.read_lock())

    def test_without_quota_it_waits_and_goes_on_when_there_is_some(self) -> None:
        h = Harness(self.root, one_commit, codex_5h=95.0, agy=(99.0, 99.0))
        with self.running(h) as thread:
            self.waits(h)
            self.assertRegex(h.notices(), r"Everyone is out of quota\. \w+ is back (at|on) ")
            self.assertEqual(h.calls, [])
            self.assertIsNotNone(h.ov.store.read_lock())  # nobody else gets into the repository meanwhile
            h.ov.enqueue_prompt("draw a cat")  # nobody can take it: it must not start a round
            self.assertFalse(wait_for(lambda: bool(h.calls) or h.notices().count("Everyone is out of quota") > 1, timeout=0.4))
            live.send_request(h.repo, "resume")
            self.waits(h, times=2)
            write_codex_quota(h.home, 15.0, 20.0)
            with mock.patch.object(orchestrator, "QUOTA_LOOK_SECONDS", 0.05):  # from now on, by itself
                live.send_request(h.repo, "resume")
                self.ends(thread)
        self.assertIn("draw a cat", h.prompts[0][2])
        self.assertIn("Nothing is left to do", h.notices())

    def test_the_wait_names_who_builds_when_another_one_has_quota(self) -> None:
        h = Harness(self.root, one_commit, claude_5h=95.0, codex_5h=15.0)
        save_team(h.repo, Team(spared={"codex": frozenset({"build"}), "antigravity": frozenset({"build"})}))
        with self.running(h):
            self.assertTrue(wait_for(lambda: self.told(h, "phase") == "waiting"), h.notices())
            self.assertRegex(h.notices(), r"Claude is out of quota, and nobody else builds\. Claude is back (at|on) ")
        self.assertEqual(h.calls, [])

    def test_it_looks_for_quota_from_time_to_time(self) -> None:
        h = Harness(self.root, one_commit, codex_5h=95.0, agy=(99.0, 99.0))
        with mock.patch.object(orchestrator, "QUOTA_LOOK_SECONDS", 0.05), self.running(h) as thread:
            looks = mock.Mock(side_effect=h.ov._somebody_can_build)
            with mock.patch.object(h.ov, "_somebody_can_build", looks):
                self.assertTrue(wait_for(lambda: looks.call_count >= 7))
            self.assertEqual(h.notices().count("Everyone is out of quota"), 1, "it is told once, and not at each look")
            self.assertNotIn("Paused", h.notices())
            write_codex_quota(h.home, 15.0, 20.0)
            self.ends(thread)
        self.assertTrue((h.repo / "feature.txt").exists())

    def test_it_goes_on_as_soon_as_the_first_limit_starts_again(self) -> None:
        h = Harness(self.root, one_commit, codex_5h=95.0, agy=(99.0, 99.0))
        first = min(h.ov._back().values())
        with self.running(h) as thread:
            self.waits(h)
            looks_at = self.told(h, "until")
            assert isinstance(looks_at, float)
            self.assertLessEqual(looks_at - time.time(), orchestrator.QUOTA_LOOK_SECONDS)
            with mock.patch.object(h.ov, "_now", lambda: first - 1.0):
                live.send_request(h.repo, "resume")
                self.assertTrue(wait_for(lambda: self.told(h, "until") != looks_at))
                soon = self.told(h, "until")
            assert isinstance(soon, float)
            self.assertLess(soon - time.time(), 1.0 + orchestrator.BACK_MARGIN_SECONDS)
            live.send_request(h.repo, "stop")
            self.ends(thread)

    def without_a_reviewer(self, turn: Callable[..., ProviderResult] = one_commit, *, yet: bool = True) -> Harness:
        """Codex only builds, and nobody else has quota."""
        h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), turn)
        save_team(h.repo, Team(None, {"codex": frozenset({"review"})}))
        if yet:
            h.ov.store.set_cooldown("antigravity", h.clock + 3600)
        return h

    def waits_for_a_reviewer(self, h: Harness) -> None:
        self.assertTrue(wait_for(lambda: self.told(h, "cause") == "review" and self.told(h, "phase") == "waiting"), h.notices())
        self.assertRegex(h.notices(), r"Nobody can review now\. (Claude|Antigravity) is back (at|on) ")
        self.assertRegex(str(self.told(h, "detail")), r"^Nobody can review before (Claude|Antigravity) is back$")

    def test_what_is_built_waits_for_a_reviewer_and_not_for_the_user(self) -> None:
        h = self.without_a_reviewer()
        with mock.patch.object(orchestrator, "QUOTA_LOOK_SECONDS", 0.02), mock.patch.object(orchestrator, "WAIT_TICK_SECONDS", 0.01), self.running(h) as thread:
            self.waits_for_a_reviewer(h)
            self.assertFalse(wait_for(lambda: len(h.calls) > 1, timeout=0.4), h.calls)
            self.assertEqual(h.calls, [("codex", "implement")])
            self.assertNotIn("feature.txt", h.origin_files())
            self.assertEqual(h.notices().count("Nobody can review now"), 1, "it is told once, and not at each look")
            self.assertNotIn("Paused", h.notices())
            until = self.told(h, "until")
            assert isinstance(until, float)
            self.assertGreater(until - time.time(), 3000, "when the first one is back, and not when it looks again")
            h.clock += 3600 + 1
            self.ends(thread)
        self.assertEqual([role for _, role in h.calls], ["implement", "review", "implement"], "the last one finds nothing left to do")
        self.assertNotEqual(h.calls[1][0], "codex")
        self.assertIn("feature.txt", h.origin_files())

    def test_the_choices_of_the_user_end_the_wait_for_a_reviewer(self) -> None:
        for team, reviewers in ((Team(), ["codex"]), (Team(False, {"codex": frozenset({"review"})}), [])):
            with self.subTest(team=team):
                h = self.without_a_reviewer()
                with mock.patch.object(orchestrator, "WAIT_TICK_SECONDS", 0.01), self.running(h) as thread:
                    self.waits_for_a_reviewer(h)
                    save_team(h.repo, team)
                    self.ends(thread)
                self.assertEqual([name for name, role in h.calls if role in REVIEW_ROLES], reviewers)
                self.assertIn("feature.txt", h.origin_files())
                self.assertEqual("No other agent reviewed it" in h.notices(), bool(reviewers))

    def test_a_reviewer_that_reaches_its_limit_is_waited_for(self) -> None:
        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES and not limits:
                limits.append(provider)
                return ProviderResult(provider=provider, role=role, status="RATE_LIMIT", exit_code=1, out_path=out, log_path=out)
            return one_commit(h, provider, role, prompt, out)

        limits: List[str] = []
        h = self.without_a_reviewer(turn, yet=False)
        with mock.patch.object(orchestrator, "QUOTA_LOOK_SECONDS", 0.02), mock.patch.object(orchestrator, "WAIT_TICK_SECONDS", 0.01), self.running(h) as thread:
            self.waits_for_a_reviewer(h)
            self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review")])
            h.clock += 86400
            self.ends(thread)
        self.assertEqual([role for _, role in h.calls], ["implement", "review", "review", "implement"])
        self.assertNotIn("was not finished", h.notices())

    def test_a_fix_waits_for_an_agent_and_gets_what_was_found(self) -> None:
        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "review":
                for name in ("codex", "antigravity"):
                    h.ov.store.set_cooldown(name, h.clock + 3600)
                return reply_rejected(provider, role, out, "It is dark.")
            if role == "implement" and len(h.calls) == 3:
                (h.repo / "feature.txt").write_text("It is lit now\n", encoding="utf-8")
                return reply(provider, role, out, "Suggested commit: fix: light it\n")
            return one_commit(h, provider, role, prompt, out)

        h = Harness(self.root, turn)
        with mock.patch.object(orchestrator, "WAIT_TICK_SECONDS", 0.01), self.running(h) as thread:
            self.waits(h)
            self.assertEqual([role for _, role in h.calls], ["implement", "review"])
            self.assertNotIn("Paused", h.notices())
            h.clock += 3600 + 1
            live.send_request(h.repo, "resume")
            self.ends(thread)
        self.assertEqual([role for _, role in h.calls][:4], ["implement", "review", "implement", "re_review"])
        self.assertIn("It is dark.", h.prompts[2][2])
        self.assertNotIn("not finished", h.notices())
        self.assertIn("feature.txt", h.origin_files())

    def test_a_run_that_does_not_go_on_says_who_could_review_first(self) -> None:
        h = self.without_a_reviewer()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertRegex(h.notices(), r"! Paused: .+Codex: you chose in the panel that it does not review\. \w+ is back (at|on) ")
        self.assertTrue(h.ov.loop_failed)

    def test_what_ends_the_wait_ends_the_loop(self) -> None:
        ways: List[Callable[[Harness], object]] = [
            lambda h: h.ov.handle_live_line("/stop"),
            lambda h: h.ov.handle_live_line("/pause"),
            lambda h: live.send_request(h.repo, "stop"),
            lambda h: live.send_request(h.repo, "always", text="off"),
        ]
        for number, end in enumerate(ways):
            with self.subTest(way=number):
                h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), one_commit, codex_5h=95.0, agy=(99.0, 99.0))
                with self.running(h) as thread:
                    self.waits(h)
                    end(h)
                    self.ends(thread)
                self.assertEqual(h.calls, [])
                self.assertIsNone(h.ov.store.read_lock())

    def test_a_loop_that_needs_the_user_tries_once_more_and_then_rests(self) -> None:
        h = Harness(self.root, asks_the_user)
        with self.running(h):
            self.waits(h)
            self.assertEqual(len(h.calls), 2)
            h.ov.enqueue_prompt("use sqlite")  # this may be what it needs
            self.waits(h, times=2)
            self.assertEqual(len(h.calls), 3)
            self.assertIn("use sqlite", h.prompts[2][2])

    def test_it_asks_less_and_less_often_while_the_user_says_nothing(self) -> None:
        h = Harness(self.root, asks_the_user)
        with self.running(h):
            for n, minutes in enumerate((30, 60, 120, 120), 1):
                self.waits(h, times=n)
                self.assertAlmostEqual((float(str(self.told(h, "until"))) - time.time()) / 60, minutes, delta=0.5)
                self.assertEqual(len(h.calls), n + 1)
                h.ov.handle_live_line("/resume")

    def prompts(self, provide: Callable[[int, str], str], *, always: bool = True, before: Callable[[Harness, int], None] = lambda _h, _n: None) -> List[str]:
        """What each turn was told, until the loop rests or ends. `provide` gives the answer to the turn of that number."""
        told: List[str] = []

        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            told.append(prompt)
            before(h, len(told))
            return reply(provider, role, out, provide(len(told), prompt))

        h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), turn)
        self.last = h
        with self.running(h, always=always) as thread:
            self.assertTrue(wait_for(lambda: self.told(h, "phase") == "waiting" or not thread.is_alive()), h.notices())
        return told

    def test_an_open_decision_is_no_reason_to_stop(self) -> None:
        nonstop, stopped = "This run is nonstop", 'stopped for the user: "which database?"'
        told = self.prompts(lambda _n, _p: "OVERSEER_NEXT: PAUSE_FOR_USER: which database?\n")
        self.assertEqual([(nonstop in prompt, stopped in prompt) for prompt in told], [(True, False), (True, True)])
        told = self.prompts(lambda _n, _p: "OVERSEER_NEXT: PAUSE_FOR_USER: which database?\n", always=False)
        self.assertEqual([nonstop in prompt for prompt in told], [False])

    def test_a_new_motion_is_drafted_before_it_is_built(self) -> None:
        for always in (True, False):
            [told, *_] = self.prompts(lambda _n, _p: "OVERSEER_NEXT: PAUSE_FOR_USER: does it move well?\n", always=always)
            self.assertIn("is not built before the user approved a draft of it", told)

    def test_only_the_first_step_is_told_why_the_last_round_stopped(self) -> None:
        answers = ["PAUSE_FOR_USER: which database?", "CONTINUE", "PAUSE_FOR_USER: which color?"]
        told = self.prompts(lambda n, _p: f"OVERSEER_NEXT: {answers[min(n, 3) - 1]}\n")
        self.assertEqual(["stopped for the user" in prompt for prompt in told], [False, True, False])

    def test_an_answer_during_the_round_is_not_left_for_after_the_rest(self) -> None:
        def answer(h: Harness, turn: int) -> None:
            if turn == 1:
                h.ov.decisions.items_path.write_text(json.dumps([{"id": "db", "title": "Which?", "options": [{"id": "a", "text": "A"}]}]), encoding="utf-8")
            if turn == 2:
                h.ov.decisions.answer("db", "a")

        told = self.prompts(lambda _n, _p: "OVERSEER_NEXT: PAUSE_FOR_USER: which database?\n", before=answer)
        self.assertEqual(["stopped for the user" in prompt for prompt in told], [False, True, False, True])

    def test_an_answer_ends_the_rest(self) -> None:
        h = Harness(self.root, asks_the_user)
        with mock.patch.object(orchestrator, "WAIT_TICK_SECONDS", 0.02), self.running(h):
            self.waits(h)
            asked = [{"id": "db", "title": "Which database?", "options": [{"id": "sqlite", "text": "SQLite"}]}]
            (h.repo / ".overseer" / "decisions.json").write_text(json.dumps(asked), encoding="utf-8")
            self.assertFalse(wait_for(lambda: len(h.calls) > 2, timeout=0.3))  # a question is not an answer
            DecisionStore(h.repo).answer("db", "sqlite")
            self.waits(h, times=2)
            self.assertEqual(len(h.calls), 3)

    def test_a_stop_in_a_turn_and_one_between_rounds_hold(self) -> None:
        def stops(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            h.ov.handle_live_line("/stop")
            return reply_implemented(h, provider, role, out)

        h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), stops)
        h.ov.run_autonomous_loop("Build", draw_header=False, always=True)
        self.assertEqual(len(h.calls), 1)

        h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), one_commit)
        real, seen = h.ov.preflight, []

        def preflight() -> object:  # the second round begins with this
            seen.append(1)
            if any(role not in REVIEW_ROLES for _, role in h.calls) and "Another round" in h.notices():
                h.ov.handle_live_line("/stop")
            return real()

        with mock.patch.object(h.ov, "preflight", preflight):
            h.ov.run_autonomous_loop("Build", draw_header=False, always=True)
        self.assertEqual(sum(role not in REVIEW_ROLES for _, role in h.calls), 1, h.notices())

    def test_it_may_be_turned_on_and_off_while_the_loop_runs(self) -> None:
        for before, line, rounds in ((False, "/always", 2), (False, "/always on", 2), (True, "/always off", 1)):
            with self.subTest(line=line):
                def turns(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path, line: str = line) -> ProviderResult:
                    if len(h.calls) == 1:
                        h.ov.handle_live_line(line)
                        self.assertEqual(self.told(h, "always"), line != "/always off")
                    return one_commit(h, provider, role, prompt, out)

                h = Harness(pathlib.Path(tempfile.mkdtemp(dir=self.root)), turns)
                h.ov.run_autonomous_loop("Build", draw_header=False, max_steps=1, always=before)
                self.assertEqual(sum(role not in REVIEW_ROLES for _, role in h.calls), rounds)

    def test_a_single_turn_does_not_go_on(self) -> None:
        def turn(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            h.ov.handle_live_line("/always")
            h.ov.handle_live_line("/always maybe")
            return reply_implemented(h, provider, role, out)

        h = Harness(self.root, turn)
        h.ov.ask("hello")
        self.assertIn("This is a single turn and not the loop", h.notices())
        self.assertIn("Usage: /always [on|off]", h.notices())

    def test_the_command_line(self) -> None:
        h = Harness(self.root, one_commit)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(h.repo)
        with mock.patch("overseer.cli.Overseer") as made, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            made.return_value.run_autonomous_loop.return_value = []
            for arguments, always in ((["--always"], True), ([], False)):
                main(["continue", "Build", *arguments])
                self.assertEqual(made.return_value.run_autonomous_loop.call_args.kwargs["always"], always)
            with self.assertRaises(SystemExit) as ended:
                main(["continue", "--always", "--max-steps", "3"])
        self.assertEqual((ended.exception.code, "not allowed with" in err.getvalue()), (2, True))


if __name__ == "__main__":
    unittest.main()
