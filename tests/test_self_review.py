"""The author of the work reviews it, in a new session, only when no other provider is left."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import List, Optional
from unittest import mock

from overseer.config import ConfigError, ProviderSettings, load_config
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


class SelfReviewCase(unittest.TestCase):
    def harness(self, behaviour: Behaviour = implement_then_approve, **config: object) -> Harness:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return Harness(pathlib.Path(td.name), behaviour, **config)

    def only_codex_has_quota(self, behaviour: Behaviour = implement_then_approve, **config: object) -> Harness:
        return self.harness(behaviour, agy=(99.0, 99.0), **config)


class TestOneProviderLeft(SelfReviewCase):
    def test_it_implements_reviews_and_the_commit_goes_up_with_a_notice(self) -> None:
        h = self.only_codex_has_quota()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertFalse(h.ov.loop_failed)
        said = h.notices()
        self.assertEqual(said.count(SELF_REVIEW), 1)
        self.assertLess(said.index(SELF_REVIEW), said.index(SELF_APPROVAL))

    def test_the_review_is_a_new_session_that_does_not_see_the_conversation(self) -> None:
        resumed: List[Optional[str]] = []
        h = self.only_codex_has_quota()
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

        h = self.only_codex_has_quota(behaviour)
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "review"), ("codex", "implement"), ("codex", "re_review")])
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_rejected_commit_is_not_pushed(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            return (reply_rejected if role in REVIEW_ROLES else lambda *a: reply_implemented(h, *a))(provider, role, out)

        h = self.only_codex_has_quota(behaviour, max_consecutive_failures=1)
        before = h.origin_ref()
        h.run()
        self.assertEqual((h.origin_ref(), h.ov.loop_failed), (before, True))
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_the_route_that_is_shown(self) -> None:
        h = self.only_codex_has_quota()
        route = h.ov.current_route(h.ov.quotas(), h.clock)
        self.assertEqual([d.provider for d in route], ["codex", "codex"])

    def test_nobody_with_quota_pauses(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            h.ov.store.set_cooldown("codex", h.clock + 600)
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.only_codex_has_quota(behaviour)
        before = h.origin_ref()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertEqual((h.origin_ref(), h.ov.loop_failed), (before, True))
        self.assertIn("paused:", h.notices())


class TestSomebodyElseIsPreferred(SelfReviewCase):
    def test_another_provider_with_quota_reviews_without_the_notices(self) -> None:
        h = self.harness()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review")])
        self.assertIn("(cross-review) with antigravity (implementer: codex)", h.notices())
        self.assertNotIn(SELF_REVIEW, h.notices())
        self.assertNotIn(SELF_APPROVAL, h.notices())

    def test_a_reviewer_that_hits_its_limit_hands_over_to_the_author(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES and provider == "antigravity":
                return result(provider, role, out, "RATE_LIMIT", 1, "429")
            return implement_then_approve(h, provider, role, prompt, out)

        h = self.harness(behaviour)
        h.run()
        self.assertEqual(h.review_calls(), [("antigravity", "review"), ("codex", "review")])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertIn(SELF_REVIEW, h.notices())
        self.assertIn(SELF_APPROVAL, h.notices())

    def test_when_both_wrote_the_one_that_did_not_write_last_reviews(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return (reply_rejected if len(h.review_calls()) == 1 else reply_approved)(provider, role, out)
            if provider == "codex" and h.review_calls():
                h.ov.store.set_cooldown("codex", h.clock + 600)
                return result(provider, role, out, "RATE_LIMIT", 1, "429")
            answer = reply_implemented(h, provider, role, out)
            if provider == "antigravity":
                h.ov.store.set_cooldown("codex", 0)
            return answer

        h = self.harness(behaviour)
        h.run()
        self.assertEqual(
            h.calls,
            [("codex", "implement"), ("antigravity", "review"), ("codex", "implement"), ("antigravity", "implement"), ("codex", "re_review")],
        )
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_provider_that_comes_back_reviews_the_next_task(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                h.ov.store.set_cooldown("antigravity", 0)
                return reply_approved(provider, role, out)
            return reply_implemented(h, provider, role, out, signal="DONE" if h.review_calls() else "CONTINUE")

        h = self.harness(behaviour)
        h.ov.store.set_cooldown("antigravity", h.clock + 600)
        h.run(max_steps=2)
        self.assertEqual(h.review_calls(), [("codex", "review"), ("antigravity", "review")])
        self.assertEqual(h.origin_ref(), h.head())


class TestNoStepLimit(SelfReviewCase):
    def test_without_max_steps_the_loop_goes_on_until_the_work_is_done(self) -> None:
        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            out.write_text(f"ok\nOVERSEER_NEXT: {'DONE' if len(h.calls) == 12 else 'CONTINUE'}\n", encoding="utf-8")
            return result(provider, role, out)

        h = self.harness(behaviour)
        h.ov.run_autonomous_loop("work")
        self.assertEqual(len(h.calls), 12)
        self.assertIn("autonomous step 12", h.notices())
        self.assertNotIn("autonomous step 12/", h.notices())


class TestSoloModeIsGone(SelfReviewCase):
    def test_the_command_is_unknown(self) -> None:
        h = self.harness()
        run_repl(h.ov, ["/solo codex"])
        self.assertIn("unknown command", h.notices())
        self.assertEqual(h.calls, [])

    def test_the_configuration_key_is_unknown(self) -> None:
        h = self.harness()
        (h.repo / "overseer.json").write_text('{"solo": "codex"}', encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "unknown key `solo`"):
            load_config(h.repo)


class TestPreflight(SelfReviewCase):
    def test_one_ready_provider_is_told_that_it_reviews_itself(self) -> None:
        h = self.harness()
        for name in ("claude", "antigravity"):
            h.ov.config.providers[name] = ProviderSettings(enabled=False)
        report = run_preflight(h.ov.config, base_env=h.ov.base_env, home_dir=h.ov.home_dir)
        self.assertTrue(report.ok)
        [check] = [c for c in report.checks if c.name == "cross_review"]
        self.assertIn("it will review its own work in a new session", check.detail)


class TestTheShell(CliCase):
    def test_the_option_is_gone_and_no_agent_runs(self) -> None:
        code, _out, _err = self.sb.run_cli(["continue", "--solo", "codex"])
        self.assertEqual(code, 2)
        self.assertEqual(self.sb.agent_runs(), [])

    def test_continue_has_no_step_limit_unless_one_is_given(self) -> None:
        from overseer.cli import build_parser

        parser = build_parser()
        self.assertIsNone(parser.parse_args(["continue"]).max_steps)
        self.assertEqual(parser.parse_args(["continue", "--max-steps", "3"]).max_steps, 3)


if __name__ == "__main__":
    unittest.main()
