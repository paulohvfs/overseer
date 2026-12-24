"""Solo mode: one provider, chosen by the user, does all the work and reviews it in a new session."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from typing import Callable, List, Optional
from unittest import mock

from overseer.config import ConfigError, ProviderSettings, load_config
from overseer.orchestrator import Overseer, build_review_request
from overseer.preflight import run_preflight
from overseer.providers import ProviderResult

from tests.helpers import (
    Behaviour,
    CliCase,
    Harness,
    REVIEW_ROLES,
    implement_then_approve,
    reply_approved,
    reply_implemented,
    reply_rejected,
    result,
    run_repl,
)

SELF_REVIEW = "it reviews what it wrote itself"
SELF_APPROVAL = "and by no other provider"


class SoloCase(unittest.TestCase):
    def harness(self, behaviour: Behaviour = implement_then_approve, **config: object) -> Harness:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return Harness(pathlib.Path(td.name), behaviour, **config)

    def only_codex_has_quota(self, behaviour: Behaviour = implement_then_approve, **config: object) -> Harness:
        return self.harness(behaviour, agy=(99.0, 99.0), **config)


class TestTheLoop(SoloCase):
    def test_the_provider_implements_reviews_and_the_commit_goes_up_with_a_notice(self) -> None:
        h = self.harness(solo="codex")
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertFalse(h.ov.loop_failed)
        said = h.notices()
        self.assertLess(said.index(SELF_REVIEW), said.index(SELF_APPROVAL))

    def test_the_review_is_a_new_session_that_does_not_see_the_conversation(self) -> None:
        resumed: List[Optional[str]] = []
        h = self.harness(solo="codex")
        adapter = h.ov._custom_adapters["codex"]  # type: ignore[index]
        handler = adapter._handler  # type: ignore[attr-defined]

        def watch(role: str, prompt: pathlib.Path, out: pathlib.Path, resume: Optional[str]) -> ProviderResult:
            resumed.append(resume)
            answer = handler(role, prompt, out, resume)
            if role not in REVIEW_ROLES:
                out.write_text("MY OWN ACCOUNT\n" + out.read_text(encoding="utf-8"), encoding="utf-8")
                answer.session_id = "session-1"
            return answer

        adapter._handler = watch  # type: ignore[attr-defined]
        h.run()
        self.assertEqual(resumed, [None, None])
        self.assertNotIn("MY OWN ACCOUNT", h.review_prompts()[0])

    def test_a_rejection_is_fixed_and_reviewed_again_by_the_same_provider(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return (reply_rejected if len(h.review_calls()) == 1 else reply_approved)(provider, role, out)
            return reply_implemented(h, provider, role, out)

        h = self.harness(behaviour, solo="codex")
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review"), ("codex", "implement"), ("codex", "re_review")])
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_rejected_commit_is_not_pushed(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            return (reply_rejected if role in REVIEW_ROLES else lambda *a: reply_implemented(h, *a))(provider, role, out)

        h = self.harness(behaviour, solo="codex", max_consecutive_failures=1)
        before = h.origin_ref()
        h.run()
        self.assertEqual((h.origin_ref(), h.ov.loop_failed), (before, True))
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_what_another_provider_wrote_is_a_cross_review_without_the_notice(self) -> None:
        reject = [True]

        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return (reply_rejected if reject.pop() else reply_approved)(provider, role, out)
            if provider == "codex":
                return reply_implemented(h, provider, role, out)
            out.write_text("Nothing to do.\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result(provider, role, out)

        h = self.harness(behaviour, max_consecutive_failures=1)
        h.run()
        reject[:] = [False]
        h.new_overseer(behaviour, max_consecutive_failures=1, solo="antigravity")
        start, said = len(h.calls), len(h.notices())
        h.run()
        self.assertEqual(h.calls[start:], [("antigravity", "implement"), ("antigravity", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertIn("(cross-review) with antigravity (implementer: codex)", h.notices()[said:])
        self.assertNotIn(SELF_REVIEW, h.notices()[said:])
        self.assertNotIn(SELF_APPROVAL, h.notices()[said:])


class TestNobodyElseWorks(SoloCase):
    def test_without_quota_the_run_pauses_and_says_how_to_end_solo_mode(self) -> None:
        h = self.harness(solo="claude")
        h.run()
        self.assertEqual(h.calls, [])
        self.assertIn("solo mode lets only 'claude' work", h.notices())
        self.assertIn("`/solo off`, or a run without `--solo`,", h.notices())

    def _limit_in(self, limited: Callable[[str], bool]) -> Harness:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if limited(role):
                return result(provider, role, out, "RATE_LIMIT", 1, "429")
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.harness(behaviour, solo="codex")
        h.run()
        return h

    def test_a_limit_in_the_middle_of_a_step_does_not_hand_over(self) -> None:
        h = self._limit_in(lambda role: role not in REVIEW_ROLES)
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertIn("solo mode lets only 'codex' work", h.notices())
        self.assertNotIn("failing over", h.notices())

    def test_a_limit_in_the_middle_of_the_review_does_not_hand_over(self) -> None:
        h = self._limit_in(lambda role: role in REVIEW_ROLES)
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review")])
        self.assertNotEqual(h.origin_ref(), h.head())
        self.assertIn("not approved", h.notices())

    def _typed_during(self, line: str, when: Callable[[str, str], bool], status: str = "") -> Harness:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if when(provider, role):
                h.ov.handle_live_line(line)
                if status == "STEERED":
                    h.ov.handle_live_line("/steer look at the tests too")
                if status:
                    return result(provider, role, out, status, 1, "429")
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.harness(behaviour, solo="codex" if line.endswith("off") else "")
        h.run()
        return h

    def test_off_during_the_self_review_discards_it(self) -> None:
        h = self._typed_during("/solo off", lambda _p, role: role in REVIEW_ROLES)
        self.assertEqual(h.review_calls(), [("codex", "review")])
        self.assertNotEqual(h.origin_ref(), h.head())
        self.assertIn("solo mode was changed meanwhile); not approved", h.notices())
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_off_and_a_steer_during_the_self_review_hand_it_over(self) -> None:
        h = self._typed_during("/solo off", lambda p, role: role in REVIEW_ROLES and p == "codex", "STEERED")
        self.assertEqual(h.review_calls(), [("codex", "review"), ("antigravity", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_off_between_the_choice_of_the_reviewer_and_its_turn(self) -> None:
        h = self.harness(solo="codex")

        def typed_now(**request: object) -> str:
            h.ov.handle_live_line("/solo off")
            return build_review_request(**request)  # type: ignore[arg-type]

        with mock.patch("overseer.orchestrator.build_review_request", typed_now):
            h.run()
        self.assertEqual(h.review_calls(), [("antigravity", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_off_during_a_self_review_that_fails_lets_another_provider_take_over(self) -> None:
        h = self._typed_during("/solo off", lambda p, role: role in REVIEW_ROLES and p == "codex", "RATE_LIMIT")
        self.assertEqual(h.review_calls(), [("codex", "review"), ("antigravity", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_on_during_the_turn_of_another_provider_counts_for_who_takes_over(self) -> None:
        h = self._typed_during("/solo antigravity", lambda p, _role: p == "codex", "RATE_LIMIT")
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "implement"), ("antigravity", "review")])
        self.assertIn("only 'antigravity' works from the next turn on", h.notices())
        h = self._typed_during("/solo claude", lambda p, _role: p == "codex", "RATE_LIMIT")
        self.assertEqual(h.calls, [("codex", "implement")])

    def test_on_during_the_review_of_another_provider_that_fails_does_not_bring_the_author_in(self) -> None:
        h = self._typed_during("/solo codex", lambda _p, role: role in REVIEW_ROLES, "RATE_LIMIT")
        self.assertEqual(h.review_calls(), [("antigravity", "review")])
        self.assertIn("only 'codex' work: it was left out of this turn", h.notices())

    def test_no_quota_left_when_the_review_starts(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            h.ov.store.set_cooldown("codex", h.clock + 600)
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.harness(behaviour, solo="codex")
        h.run()
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertIn("paused: solo mode lets only 'codex' work", h.notices())

    def test_the_pin_of_another_provider_does_not_count(self) -> None:
        h = self.harness(solo="codex")
        h.ov.session.set_pinned_provider("antigravity")
        self.assertEqual(h.ov.ask("hello", role="chat").provider, "codex")
        self.assertNotIn("passed over", h.notices())

    def test_a_guessed_visual_role_that_it_cannot_take_becomes_a_chat(self) -> None:
        h = self.harness(solo="codex")
        h.ov.ask("Take a screenshot of the page")
        self.assertEqual(h.calls, [("codex", "chat")])

    def test_the_route_that_is_shown(self) -> None:
        h = self.harness(solo="codex")
        route = h.ov.current_route(h.ov.quotas(), h.clock)
        self.assertEqual([(d.provider, d.reason) for d in route], [("codex", "solo mode")] * 2)
        h = self.harness(solo="claude")
        implement, review = h.ov.current_route(h.ov.quotas(), h.clock)
        self.assertEqual((implement.provider, review.provider), (None, None))
        self.assertIn("only 'claude'", implement.reason)


class TestHowItIsTurnedOn(SoloCase):
    def test_the_command_lasts_until_off(self) -> None:
        h = self.only_codex_has_quota()
        run_repl(h.ov, ["/solo codex"])
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review")])
        run_repl(h.ov, ["/solo off"])
        h.run()
        self.assertEqual(h.calls[2:], [("codex", "implement")])
        self.assertIn("mandatory cross-review", h.notices())

    def test_no_file_keeps_it_for_the_next_run(self) -> None:
        h = self.harness()
        run_repl(h.ov, ["/solo codex"])
        h.ov.ask("hello", role="chat")
        self.assertEqual([p for p in (h.repo / ".overseer").glob("*.json") if "solo" in p.read_text(encoding="utf-8")], [])

    def test_the_state_and_the_usage(self) -> None:
        h = self.harness()
        run_repl(h.ov, ["/solo", "/solo nobody", "/solo codex", "/status"])
        off, usage, on, status = (h.notices().find(t) for t in ("solo mode is off", "usage: /solo", "solo mode is on: only 'codex'", "solo=codex"))
        self.assertTrue(0 <= off < usage < on < status, h.notices())

    def test_it_works_while_an_agent_runs_and_counts_from_the_next_turn(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role not in REVIEW_ROLES:
                h.ov.handle_live_line("/solo codex")
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.harness(behaviour)
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review")])
        h.ov.handle_live_line("/status")
        self.assertIn("solo=codex", h.notices())

    def test_new_turns_it_off(self) -> None:
        h = self.harness(solo="codex")
        run_repl(h.ov, ["/solo codex", "/new"])
        self.assertEqual(h.ov.config.solo, "")
        self.assertIn("session memory cleared, and solo mode is off", h.notices())

    def test_switch_says_that_it_stays_on(self) -> None:
        h = self.harness(solo="codex")
        run_repl(h.ov, ["/switch codex"])
        self.assertNotIn("still on", h.notices())
        run_repl(h.ov, ["/switch claude"])
        self.assertIn("solo mode is still on: only 'codex' works", h.notices())

    def test_the_repository_cannot_turn_it_on_in_its_configuration(self) -> None:
        h = self.harness()
        (h.repo / "overseer.json").write_text('{"solo": "codex"}', encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "unknown key `solo`"):
            load_config(h.repo)

    def test_what_is_written_in_the_session_file_does_not_turn_it_on(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            path = h.repo / ".overseer" / "session.json"
            path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "solo": "codex", "solo_provider": "codex"}), encoding="utf-8")
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.only_codex_has_quota(behaviour)
        h.run()
        h.new_overseer(behaviour)
        h.run()
        self.assertEqual(h.review_calls(), [])


class TestThePauseTeachesIt(SoloCase):
    HINT = "`/solo codex`, or `--solo codex` from the shell"

    def test_when_nobody_else_has_quota(self) -> None:
        h = self.only_codex_has_quota()
        h.run()
        self.assertEqual(h.review_calls(), [])
        self.assertIn(self.HINT, h.notices())

    def test_when_the_last_reviewer_hits_its_limit(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return result(provider, role, out, "RATE_LIMIT", 1, "429")
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.harness(behaviour)
        h.run()
        self.assertIn(self.HINT, h.notices())

    def test_not_when_the_author_has_no_quota_either(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            h.ov.store.set_cooldown("codex", h.clock + 600)
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.only_codex_has_quota(behaviour)
        h.run()
        self.assertIn("paused:", h.notices())
        self.assertNotIn("/solo", h.notices())


class TestPreflight(SoloCase):
    def _checks(self, ov: Overseer, solo: str) -> List[str]:
        ov.config.solo = solo
        report = run_preflight(ov.config, base_env=ov.base_env, home_dir=ov.home_dir)
        self.assertTrue(report.ok)
        return [c.name for c in report.checks if not c.ok and c.name in ("cross_review", "solo")]

    def test_one_ready_provider_is_enough_in_solo_mode(self) -> None:
        h = self.harness()
        for name in ("claude", "antigravity"):
            h.ov.config.providers[name] = ProviderSettings(enabled=False)
        self.assertEqual(self._checks(h.ov, ""), ["cross_review"])
        self.assertEqual(self._checks(h.ov, "codex"), [])
        self.assertEqual(self._checks(h.ov, "claude"), ["solo"])


class TestTheShell(CliCase):
    def test_a_prompt_and_the_command_that_goes_on_from_it(self) -> None:
        self.sb.add_bin("claude")
        self.sb.reply("codex", "done", touch=True)
        for flag in (["--solo", "codex"], ["--solo=codex"]):
            code, out, err = self.sb.run_cli([*flag, "Create the file"])
            self.assertEqual(code, 0, err)
            self.assertIn("`overseer --solo codex continue <goal>`", out)
            self.assertIn("has codex review the commit in a new session", " ".join(out.split()))
        self.assertEqual([run["bin"] for run in self.sb.agent_runs()], ["codex", "codex"])

    def test_it_goes_before_or_after_a_subcommand_and_for_that_run_only(self) -> None:
        for argv, solo in ((["--solo", "claude", "doctor"], True), (["doctor", "--solo", "claude"], True), (["doctor"], False)):
            self.assertEqual("only 'claude' work" in self.sb.run_cli(argv)[1], solo, argv)

    def test_after_the_prompt_it_is_refused(self) -> None:
        for flag in (["--solo", "claude"], ["--solo=claude"]):
            code, _out, err = self.sb.run_cli(["--no-push", "fix it", *flag])
            self.assertEqual(code, 2)
            self.assertIn("`--solo` goes before the prompt", err)
        self.assertEqual(self.sb.run_cli(["explain what --solo does"])[0], 0)
        self.assertEqual(len(self.sb.agent_runs()), 1)

    def test_a_wrong_name_or_none_is_refused(self) -> None:
        for argv in (["--solo", "nobody", "hi"], ["--solo=", "hi"], ["continue", "--solo", "nobody"]):
            code, _out, err = self.sb.run_cli(argv)
            self.assertEqual(code, 2)
            self.assertIn("claude, codex, antigravity", err)
        code, _out, err = self.sb.run_cli(["--solo"])
        self.assertEqual(code, 2)
        self.assertIn("expected one argument", err)
        self.assertEqual(self.sb.agent_runs(), [])


if __name__ == "__main__":
    unittest.main()
