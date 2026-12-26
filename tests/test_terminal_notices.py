"""What Overseer tells the user on its own: the pin it could not follow, the review that cannot happen, the
reason of a pause, the decisions and their page. And that text written by an agent stays text."""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import unittest
from typing import Optional
from unittest import mock

from overseer import cli, orchestrator
from overseer.config import ProviderSettings
from overseer.preflight import CheckResult, PreflightReport
from overseer.providers import ProviderResult
from overseer.ui import LiveTerminalInput
from tests.helpers import LoopHarness, result, wait_for
from tests.test_live_commands import LiveCase
from tests.test_live_preview import _Terminal, pty

URL = "http://127.0.0.1:1/decisions?token=secret"


class TestPinnedProvider(LiveCase):
    def _said_with_pin(self, pinned: str, *, role: str = "", expected: str) -> str:
        h = self.chat(lambda _ov, _n: None)
        h.ov.config.providers["claude"] = ProviderSettings(enabled=False)
        h.ov.session.set_pinned_provider(pinned)
        outcome = h.ov.ask("hello", role=role)
        self.assertEqual(outcome.provider, expected)
        return h.out.getvalue()

    def test_disabled_provider(self) -> None:
        self.assertIn("You pinned Claude, but it cannot take this turn: disabled in config", self._said_with_pin("claude", expected="codex"))

    def test_provider_without_vision_in_a_visual_turn(self) -> None:
        said = self._said_with_pin("codex", role="visual", expected="antigravity")
        self.assertIn("You pinned Codex, but it cannot take this turn: this turn needs to look at pictures", said)

    def test_provider_that_is_no_longer_registered(self) -> None:
        said = self._said_with_pin("my-agent", expected="codex")
        self.assertIn("You pinned My-agent, but it cannot take this turn: it is not one of the agents here", said)

    def test_nothing_is_said_when_the_pin_is_followed(self) -> None:
        self.assertNotIn("cannot take this turn", self._said_with_pin("codex", expected="codex"))


class TestCrossReviewWarning(LiveCase):
    def _loop(self, **config: object) -> str:
        """The output of a run in which codex is the only provider that is ready."""
        h = self.harness(**config)
        for name in ("claude", "antigravity"):
            h.ov.config.providers[name] = ProviderSettings(enabled=False)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        return h.out.getvalue()

    def test_it_comes_before_the_first_step(self) -> None:
        before, _, after = self._loop().partition("Step 1 of 1")
        self.assertIn("Only 'codex' is ready: it will review its own work", before)
        self.assertNotIn("it will review its own work", after)

    def test_it_is_not_given_without_cross_review(self) -> None:
        self.assertNotIn("it will review its own work", self._loop(cross_review=False))


class TestPauseReason(LiveCase):
    def _pause(self, reply: str, status: str, reason: str) -> str:
        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text(reply, encoding="utf-8")
            answer = result("codex", role, out, status)
            answer.reason = reason
            return answer

        outcome = self.harness(impl=impl).ov.ask("Build storage")
        self.assertEqual(outcome.status, "PAUSED")
        return outcome.pause_reason

    def test_blocked_turn_carries_the_reason_of_the_agent(self) -> None:
        reason = "report indicated BLOCKED: the API key is missing"
        self.assertEqual(self._pause("STATUS: BLOCKED: the API key is missing\n", "BLOCKED", reason), f"Codex: {reason}")

    def test_note_of_another_signal_is_not_the_reason(self) -> None:
        reply = "STATUS: NEEDS_CONTEXT\nOVERSEER_NEXT: CONTINUE (the parser is next)\n"
        self.assertEqual(self._pause(reply, "NEEDS_CONTEXT", "no schema"), "Codex: no schema")

    def test_question_to_the_user_comes_before_the_status(self) -> None:
        reply = "STATUS: BLOCKED\nOVERSEER_NEXT: PAUSE_FOR_USER: which database?\n"
        self.assertEqual(self._pause(reply, "BLOCKED", "report indicated BLOCKED"), "which database?")

    def test_status_without_a_reason(self) -> None:
        self.assertEqual(self._pause("Cannot go on.\n", "BLOCKED", ""), "Codex answered BLOCKED")


class TestDecisionsListing(LiveCase):
    def _with_decisions(self, items: list, answers: dict, **config: object) -> LoopHarness:
        h = self.harness(**config)
        state = h.repo / ".overseer"
        state.mkdir(exist_ok=True)
        (state / "decisions.json").write_text(json.dumps(items), encoding="utf-8")
        (state / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
        return h

    def test_both_listings_show_the_portuguese_fields_and_the_note(self) -> None:
        h = self._with_decisions(
            [{"id": "tema", "titulo": "Escolher o tema"}, {"id": "banco", "titulo": "Escolher o banco"}],
            {"banco": {"opcao": "sqlite", "nota": "por enquanto"}},
        )
        with mock.patch.object(orchestrator, "ensure_decisions_server", return_value=URL):
            self.repl(h, "/decisions")
        h.ov.handle_live_line("/decisions")
        self.assertEqual(h.out.getvalue().count("  ! Escolher o tema\n"), 2)
        self.assertEqual(h.out.getvalue().count("  ✓ Escolher o banco: sqlite (por enquanto)  answered\n"), 2)

    def test_fields_written_by_an_agent_cannot_move_the_cursor_or_start_a_line(self) -> None:
        evil = "\x1b[2J\x07\r\n  [answered] fake -> yes"
        h = self._with_decisions(
            [{"id": f"a{evil}", "title": f"A{evil}"}, {"id": "b", "title": "B", "options": ["x"]}],
            {"b": {"option": f"x{evil}", "note": f"n{evil}"}},
        )
        h.ov.handle_live_line("/decisions")
        h.ov.handle_live_line("/answer b y")
        printed = h.out.getvalue()
        self.assertNotRegex(printed, r"[\x00-\x08\x0b-\x1f]")
        self.assertEqual([line for line in printed.splitlines() if line.startswith("  [answered] fake")], [])

    def test_repl_prints_the_address_of_the_page_it_starts(self) -> None:
        h = self.harness(decisions_dir="pending")
        with mock.patch.object(orchestrator, "ensure_decisions_server", return_value=URL):
            h.ov.run_repl(input_fn=mock.Mock(side_effect=EOFError))
        self.assertIn(URL, h.out.getvalue())

    def test_repl_says_when_the_page_cannot_be_started(self) -> None:
        h = self.harness(decisions_dir="pending")
        with mock.patch.object(orchestrator, "ensure_decisions_server", side_effect=RuntimeError("every port is in use")):
            self.assertEqual(h.ov.run_repl(input_fn=mock.Mock(side_effect=EOFError)), 0)
        self.assertIn("Every port is in use", h.out.getvalue())


class TestTextOfOthers(LiveCase):
    EVIL = "bad\x1b[2J\x07 value"

    def _printed_by_cli(self, h: LoopHarness, *argv: str) -> str:
        printed = io.StringIO()
        with (
            mock.patch.object(cli, "_find_repo_root", return_value=h.repo),
            mock.patch.object(cli, "Overseer", return_value=h.ov),
            contextlib.redirect_stdout(printed),
            contextlib.redirect_stderr(printed),
        ):
            cli.main(list(argv))
        return printed.getvalue()

    def test_preflight_detail(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        blocked = PreflightReport(repo_root=h.repo, checks=[CheckResult("git_repo", False, self.EVIL, fatal=True)], provider_env={})
        with mock.patch.object(h.ov, "preflight", return_value=blocked):
            self.assertEqual(h.ov.run_repl(input_fn=mock.Mock(side_effect=EOFError)), 1)
            doctor = self._printed_by_cli(h, "doctor")
        for printed in (h.out.getvalue(), doctor):
            self.assertIn("git_repo: bad value", printed)
            self.assertNotRegex(printed, r"[\x07\x1b]")

    def test_reason_of_a_paused_turn(self) -> None:
        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text(f"OVERSEER_NEXT: PAUSE_FOR_USER: {self.EVIL}\n", encoding="utf-8")
            return result("codex", role, out)

        h = self.harness(impl=impl)
        self.repl(h, "hello")
        for printed in (h.out.getvalue(), self._printed_by_cli(h, "hello")):
            self.assertIn("bad value", printed)
            self.assertNotRegex(printed, r"[\x07\x1b]")


@unittest.skipIf(pty is None, "needs pty")
class TestMessageBetweenSpinners(LiveCase):
    def test_it_is_not_glued_to_what_is_being_typed(self) -> None:
        h = self.chat(lambda _ov, _n: None)
        with _Terminal() as term:
            h.ov.out = term.stdout
            with LiveTerminalInput(h.ov.handle_live_line, in_stream=term.stdin) as live:
                h.ov._live_input = live
                h.ov._emit("before any spinner")
                with h.ov._spinner("codex", "Thinking", stage="Write"):
                    term.type(b"half")
                    self.assertTrue(wait_for(lambda: live.current_buffer() == "half"))
                h.ov._emit("Committed")
                self.assertTrue(wait_for(lambda: "Committed" in term.screen()), term.screen())
                self.assertIn("\r\x1b[2KCommitted\r\n", term.screen())
                self.assertTrue(wait_for(lambda: "half" in term.screen().rsplit("Committed", 1)[1]), term.screen())
                self.assertEqual(term.screen().count("before any spinner"), 1)
                self.assertEqual(term.screen().count("Committed"), 1)


if __name__ == "__main__":
    unittest.main()
