"""Who may review what: every provider that wrote part of the work that waits for approval is out. And what
the turns of the gate are told: a blind review request, and a fix turn that is not a chat."""

from __future__ import annotations

import os
import pathlib
import tempfile
from typing import Callable, List, Optional
from unittest import mock

from overseer.providers import ProviderResult

from tests.helpers import Harness, LoopCase, REVIEW_ROLES, git, reply, reply_approved, reply_rejected, result, write_claude_quota, write_codex_quota

DONE = "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n"
CONTINUE = "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"
Turn = Callable[[Harness, str, int], Optional[str]]


def _write(h: Harness, name: str, text: str = "x\n") -> None:
    (h.repo / name).write_text(text, encoding="utf-8")


OWN_WORK = "nobody else can right now"


class GateCase(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.verdicts: List[bool] = []  # one per review, in order; approved once it is empty
        self.limited: List[str] = []  # providers whose next turn ends in a rate limit
        self.on_review: Callable[[Harness, str], None] = lambda _h, _provider: None

    def loop(self, turn: Turn, **config: object) -> Harness:
        """The n-th writing turn runs `turn(h, provider, n)`; its return value is the reply (None: done)."""
        turns = {"n": 0}

        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            review = role in REVIEW_ROLES
            if review:
                self.on_review(h, provider)
            else:
                turns["n"] += 1
            text = None if review else turn(h, provider, turns["n"])
            if provider in self.limited:
                self.limited.remove(provider)
                return result(provider, role, out, status="RATE_LIMIT", code=1, reason="usage limit reached")
            if review:
                approved = self.verdicts.pop(0) if self.verdicts else True
                return reply_approved(provider, role, out) if approved else reply_rejected(provider, role, out)
            return reply(provider, role, out, text or DONE)

        config.setdefault("verify_command", "true")
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return Harness(pathlib.Path(td.name), behaviour, **config)

    def reviewers(self, h: Harness, start: int = 0) -> List[str]:
        return [provider for provider, _role in h.review_calls(start)]


def _new_file(h: Harness, _provider: str, n: int) -> None:
    _write(h, f"part{n}.txt")


class TestWhoReviews(GateCase):
    def test_a_fix_stays_with_the_author_even_when_another_provider_has_more_quota_left(self) -> None:
        self.verdicts = [False]

        def turn(h: Harness, provider: str, n: int) -> None:
            _new_file(h, provider, n)
            write_codex_quota(h.home, 78.0, 85.0)

        h = self.loop(turn, agy=(10.0, 30.0))
        h.run()
        self.assertEqual(
            h.calls,
            [("codex", "implement"), ("antigravity", "review"), ("codex", "implement"), ("antigravity", "re_review")],
        )
        for request in h.review_prompts():
            self.assertIn("open its pictures before the code", request)
            self.assertIn("What moves needs a clip", request)
            self.assertIn("When the user approved a draft of it, watch both", request)
        self.assertEqual(h.origin_ref(), h.head())

    def test_reviews_are_shared_and_a_second_one_stays_with_the_agent_that_sent_it_back(self) -> None:
        self.verdicts = [True, False, True]
        h = self.loop(_new_file, claude_5h=10.0, agy=(10.0, 40.0))
        write_claude_quota(h.home, 10.0, 45.0)
        write_codex_quota(h.home, 10.0, 20.0)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(h.root / "state")}):
            for _ in range(2):
                h.ov.session.set_pinned_provider("codex")
                h.run()
        self.assertEqual([call for call in h.calls if call[0] != "codex"], [("claude", "review"), ("antigravity", "review"), ("antigravity", "re_review")])

    def _codex_runs_out_after_writing(self, h: Harness, provider: str, n: int) -> None:
        _new_file(h, provider, n)
        write_codex_quota(h.home, 99.0 if n == 1 else 1.0, 20.0)

    def _pinned(self, first: str, then: str) -> Harness:
        """`first` implements, the first review rejects it, and `then` writes the fix: the user pins each."""
        self.verdicts = [False]
        self.on_review = lambda h, _provider: h.ov.session.set_pinned_provider(then)
        h = self.loop(_new_file, claude_5h=20.0)
        h.ov.session.set_pinned_provider(first)
        return h

    def _with_one_that_sees_nothing(self, name: str, **config: object) -> Harness:
        """The work is one file, and antigravity cannot look at pictures. It has the most quota left."""
        h = self.loop(lambda h, _provider, _n: _write(h, name), agy=(1.0, 1.0), **config)
        sees = mock.patch("overseer.orchestrator.Overseer._blind", lambda ov, _role, quotas: {"antigravity"} if ov._shows_pictures() else set())
        sees.start()
        self.addCleanup(sees.stop)
        h.run()
        self.assertEqual(h.origin_ref(), h.head(), h.notices())
        return h

    def test_work_with_pictures_goes_to_a_reviewer_that_sees_them(self) -> None:
        for name, reviewer in (("lamp.PNG", "claude"), ("lamp.webm", "claude"), ("lamp.svg", "claude"), ("lamp.ogg", "antigravity"), ("lamp.py", "antigravity")):
            with self.subTest(name=name):
                h = self._with_one_that_sees_nothing(name, claude_5h=60.0)
                self.assertEqual(self.reviewers(h), [reviewer], h.notices())
                self.assertNotIn("cannot look at the pictures", h.notices())

    def test_one_that_does_not_see_them_reviews_when_nobody_else_can_and_the_user_knows(self) -> None:
        h = self._with_one_that_sees_nothing("lamp.png")
        self.assertEqual(self.reviewers(h), ["antigravity"])
        self.assertIn("Antigravity cannot look at the pictures of this work", h.notices())

    def test_a_review_with_pictures_that_hits_a_limit_goes_on_with_one_that_sees_them(self) -> None:
        self.limited = ["codex"]
        h = self.loop(lambda h, _provider, _n: _write(h, "lamp.png"), agy=(1.0, 1.0), claude_5h=60.0)
        h.ov.session.set_pinned_provider("claude")
        self.on_review = lambda h, _provider: h.ov.session.set_pinned_provider("")
        with mock.patch.object(h.ov, "_blind", lambda _role, _quotas: {"antigravity"}):
            h.run()
        self.assertEqual(self.reviewers(h), ["codex", "antigravity"], h.notices())  # claude wrote it
        self.assertIn("cannot look at the pictures", h.notices())

    def test_a_third_provider_reviews_what_two_wrote(self) -> None:
        h = self._pinned("codex", "antigravity")
        h.run()
        self.assertEqual(h.calls[2:], [("antigravity", "implement"), ("claude", "re_review")])
        self.assertEqual(h.origin_ref(), h.head())

    def test_an_author_reviews_and_the_loop_says_so_when_everyone_with_quota_wrote_part_of_the_work(self) -> None:
        self.verdicts = [False]
        h = self.loop(self._codex_runs_out_after_writing)
        h.run()
        self.assertEqual(self.reviewers(h), ["antigravity", "codex"])
        self.assertIn(OWN_WORK, h.notices())
        self.assertFalse(h.ov.loop_failed)
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_review_that_hits_a_limit_goes_to_the_co_author_that_did_not_write_last(self) -> None:
        h = self._pinned("codex", "antigravity")
        pin = self.on_review

        def on_review(h: Harness, provider: str) -> None:
            pin(h, provider)
            if len(h.review_calls()) == 2:
                self.limited = [provider]

        self.on_review = on_review
        h.run()
        self.assertEqual(h.calls[2:], [("antigravity", "implement"), ("claude", "re_review"), ("codex", "re_review")])
        self.assertIn(OWN_WORK, h.notices())
        self.assertEqual(h.origin_ref(), h.head())

    def test_an_author_of_an_earlier_run_counts_as_one_when_it_reviews(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file, max_consecutive_failures=1)
        h.run()
        h.ov.session.set_pinned_provider("antigravity")
        start = len(h.calls)
        h.run()
        self.assertEqual(h.calls[start:], [("antigravity", "implement"), ("codex", "review")])
        self.assertIn(OWN_WORK, h.notices())

    def test_a_new_run_gives_unapproved_work_back_to_its_author(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file, max_consecutive_failures=1, agy=(10.0, 30.0))
        h.run()
        write_codex_quota(h.home, 78.0, 85.0)
        start = len(h.calls)
        h.run()
        self.assertEqual(h.calls[start:], [("codex", "implement"), ("antigravity", "review")])
        self.assertEqual(h.origin_ref(), h.head())

    def test_after_an_approval_the_author_may_review_what_others_write_next(self) -> None:
        def turn(h: Harness, provider: str, n: int) -> str:
            _new_file(h, provider, n)
            h.ov.session.set_pinned_provider("antigravity")
            return CONTINUE if n == 1 else DONE

        for auto_commit in (True, False):
            with self.subTest(auto_commit=auto_commit):
                h = self.loop(turn, auto_commit=auto_commit)
                h.run(max_steps=2)
                self.assertEqual(
                    h.calls,
                    [("codex", "implement"), ("antigravity", "review"), ("antigravity", "implement"), ("codex", "review")],
                )
                self.assertFalse(h.ov.loop_failed)

    def test_a_provider_that_hit_a_limit_before_writing_anything_may_review(self) -> None:
        self.limited = ["codex"]

        def turn(h: Harness, provider: str, n: int) -> None:
            if provider != "codex":
                _new_file(h, provider, n)
                h.clock += 600

        h = self.loop(turn, rate_limit_cooldown_seconds=60.0)
        h.run()
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "implement"), ("codex", "review")])
        self.assertEqual(h.origin_ref(), h.head())

    def test_edits_of_a_direct_prompt_count_as_authorship_of_the_commit_they_end_up_in(self) -> None:
        h = self.loop(_new_file)
        h.ov.session.set_pinned_provider("antigravity")
        h.ov.ask("Add a file", role="implement")
        h.ov.session.set_pinned_provider("codex")
        h.run()
        self.assertEqual(h.calls, [("antigravity", "implement"), ("codex", "implement"), ("antigravity", "review")])
        self.assertIn(OWN_WORK, h.notices())

    def test_work_that_the_user_committed_counts_until_it_is_published(self) -> None:
        for published in (False, True):
            with self.subTest(published=published):
                h = self.loop(_new_file)
                h.ov.ask("Add a file", role="implement", forced_provider="codex")
                git(h.repo, "add", "-A")
                git(h.repo, "commit", "-q", "-m", "my commit")
                if published:
                    git(h.repo, "push", "-q", "origin", "HEAD:main")
                h.ov.session.set_pinned_provider("antigravity")
                h.run()
                self.assertEqual(h.calls[1:], [("antigravity", "implement"), ("codex", "review")])
                self.assertEqual(OWN_WORK in h.notices(), not published)

    def test_a_reviewer_that_commits_becomes_an_author(self) -> None:
        def commit(h: Harness, _provider: str) -> None:
            _write(h, "reviewer.txt")
            git(h.repo, "add", "reviewer.txt")
            git(h.repo, "commit", "-q", "-m", "reviewer: own commit")

        self.on_review = commit
        h = self.loop(_new_file)
        h.run()
        self.assertEqual(h.ov._unapproved_authors(), ["antigravity", "codex"])

    def test_a_malformed_list_of_authors_leaves_out_the_provider_of_the_last_turn(self) -> None:
        for broken in ({"codex": 1}, "codex", [None, 3]):
            with self.subTest(broken=broken):

                def turn(h: Harness, provider: str, n: int) -> str:
                    if n == 1:
                        _new_file(h, provider, n)
                        return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"
                    return DONE

                h = self.loop(turn)
                h.run()
                state = h.ov.store.load_state()
                state["unapproved_authors"] = broken
                h.ov.store.save_state(state)
                h.run()
                self.assertEqual(self.reviewers(h), ["antigravity"])


class TestReviewPrompt(GateCase):
    def test_it_carries_the_task_and_the_plan_and_no_rule_of_a_turn_that_writes(self) -> None:
        def turn(h: Harness, provider: str, n: int) -> str:
            _new_file(h, provider, n)
            return "Followed docs/plans/storage-plan.md, all good.\n" + DONE

        h = self.loop(turn)
        plan = h.repo / "docs" / "plans" / "storage-plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("# Plan\n", encoding="utf-8")
        h.run("Build the storage layer\n\nKeep it small")
        prompt = h.review_prompts()[0]
        self.assertIn("> Build the storage layer\n>\n> Keep it small", prompt)
        self.assertIn("Plan file of the step: `docs/plans/storage-plan.md`", prompt)
        self.assertIn("Read-only turn", prompt)
        for absent in ("all good", "Suggested commit", "Recent conversation memory", "Pending human decisions"):
            self.assertNotIn(absent, prompt)

    def test_a_missing_part_of_the_task_is_a_defect_only_when_no_step_is_left_to_bring_it(self) -> None:
        h = self.loop(lambda h, provider, n: _new_file(h, provider, n) or (CONTINUE if n == 1 else DONE))
        h.run(max_steps=2)
        first, last = h.review_prompts()
        self.assertIn("a part that is not there yet is not a defect", first)
        self.assertIn("a part of the task that is missing is a defect", last)

    def test_a_re_review_gets_the_findings_without_their_verdict_line(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file)
        h.run()
        first, second = h.review_prompts()
        self.assertNotIn("Findings of the previous review", first)
        self.assertIn("> Critical: wrong behaviour", second)
        self.assertNotIn("> OVERSEER_REVIEW", second)

    def test_a_second_reviewer_is_not_told_to_continue_the_work_of_the_first(self) -> None:
        def first_review_hits_a_limit(h: Harness, provider: str) -> None:
            if len(h.review_calls()) == 1:
                self.limited = [provider]

        self.on_review = first_review_hits_a_limit
        h = self.loop(_new_file, claude_5h=20.0)
        h.ov.session.set_pinned_provider("codex")
        h.run()
        self.assertEqual(sorted(self.reviewers(h)), ["antigravity", "claude"])
        for prompt in h.review_prompts():
            self.assertNotIn("handover", prompt)
        requests = [p.split("## Current instruction", 1)[1] for p in h.review_prompts()]
        self.assertEqual(requests[0], requests[1])

    def test_a_direct_request_for_a_review_keeps_the_conversation(self) -> None:
        h = self.loop(_new_file)
        h.ov.ask("The parser must accept tabs", role="chat")
        h.ov.ask("Review what we discussed")
        self.assertEqual(h.calls[-1][1], "review")
        self.assertIn("The parser must accept tabs", h.prompts[-1][2])

    def test_a_role_that_cannot_write_is_not_asked_for_a_commit_message(self) -> None:
        h = self.loop(lambda _h, _provider, _n: "It splits lines.\n")
        h.ov.ask("Review the parser")
        h.ov.ask("Explain the parser")
        h.ov.session.set_pinned_role("review")
        h.run()
        self.assertEqual([role for _provider, role in h.calls[:3]], ["review", "explore", "review"])
        for _provider, _role, prompt in h.prompts[:3]:
            self.assertNotIn("Suggested commit", prompt)
            self.assertIn("read-only", prompt)


class TestWritingPrompts(GateCase):
    def test_a_fix_turn_is_told_about_the_commit_and_is_not_a_chat(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file)
        h.run()
        fix = h.prompts[2][2]
        self.assertIn("The cross-review did not approve your commit", fix)
        self.assertIn("the Overseer automatically commits them", fix)
        self.assertNotIn("Direct interactive chat", fix)
        self.assertNotIn("OVERSEER_NEXT", fix.split("## Recent conversation memory", 1)[0])

    def test_the_push_is_announced_only_when_it_happens(self) -> None:
        for auto_push, expected in ((True, "pushes only what passes"), (False, "leaves the commit local")):
            with self.subTest(auto_push=auto_push):
                h = self.loop(_new_file, auto_push=auto_push)
                h.run()
                self.assertIn(expected, h.prompts[0][2])


class TestHandover(GateCase):
    def test_a_change_of_provider_by_routing_is_only_a_notice(self) -> None:
        h = self.loop(_new_file)
        h.ov.ask("Hello", role="chat", forced_provider="antigravity")
        outcome = h.ov.ask("Hello again", role="chat", forced_provider="codex")
        self.assertEqual(outcome.switched_from, "")
        self.assertIn("Codex is answering", h.notices())
        self.assertNotIn("takes over", h.notices())
        self.assertNotIn("handover", h.prompts[-1][2])

    def test_a_limit_hands_the_work_over(self) -> None:
        self.limited = ["codex"]
        h = self.loop(_new_file)
        outcome = h.ov.ask("Write it", role="implement")
        self.assertEqual((outcome.provider, outcome.switched_from), ("antigravity", "codex"))
        self.assertIn("Previous provider (`codex`) stopped due to: usage limit reached.", h.prompts[-1][2])
        self.assertIn("Antigravity takes over", h.notices())
