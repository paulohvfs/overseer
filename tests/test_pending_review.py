"""Which commits the review covers: everything that no gate approved yet, across steps, runs and
rewritten history, and when a commit stops waiting for an approval."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import tempfile
import unittest
from typing import Callable, List, Optional
from unittest import mock

from overseer.orchestrator import GitDidNotAnswer
from overseer.providers import ProviderResult
from overseer.state import OverseerStore

from tests.helpers import Harness, LoopCase, REVIEW_ROLES, git, reply, reply_approved, reply_rejected

DONE = "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n"
CONTINUE = "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"
Turn = Callable[[Harness, int], Optional[str]]


def _write(h: Harness, name: str, text: str = "x\n") -> None:
    (h.repo / name).write_text(text, encoding="utf-8")


def _own_commit(h: Harness, name: str) -> str:
    _write(h, name)
    git(h.repo, "add", name)
    git(h.repo, "commit", "-q", "-m", f"add {name}")
    return h.head()


class PendingCase(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.verdicts: List[bool] = []  # one per review, in order; approved once it is empty

    def loop(self, turn: Turn, **config: object) -> Harness:
        """The n-th implementation turn runs `turn(h, n)`; its return value is the reply (None: done)."""
        turns = {"n": 0}

        def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return (reply_approved if not self.verdicts or self.verdicts.pop(0) else reply_rejected)(provider, role, out)
            turns["n"] += 1
            return reply(provider, role, out, turn(h, turns["n"]) or DONE)

        config.setdefault("max_consecutive_failures", 1)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return Harness(pathlib.Path(td.name), behaviour, **config)

    def ranges(self, h: Harness) -> List[str]:
        """The commits each review was asked to judge."""
        return [m.group(1) if m else "" for m in (re.search(r"the commits `([^`]+)`", p) for p in h.review_prompts())]


class TestWhatTheReviewCovers(PendingCase):
    def test_commit_the_agent_made_in_a_paused_step_is_reviewed_by_a_step_that_adds_nothing(self) -> None:
        def turn(h: Harness, n: int) -> str:
            if n > 1:
                return DONE
            _own_commit(h, "a.txt")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

        h = self.loop(turn)
        base = h.head()
        h.run()
        self.assertEqual((h.review_calls(), h.origin_ref()), ([], base))
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])
        self.assertEqual(h.origin_ref(), h.head())

    def test_commit_the_agent_made_in_a_chat_turn_is_reviewed_by_the_next_loop(self) -> None:
        h = self.loop(lambda h, n: _own_commit(h, "a.txt") and None if n == 1 else _write(h, "b.txt"))
        base = h.head()
        h.ov.ask("Add a.txt and commit it", role="implement")
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])

    def test_commit_a_read_only_role_made_waits_for_review_too(self) -> None:
        h = self.loop(lambda h, _n: _write(h, "b.txt"))
        base = h.head()
        adapter = h.ov._custom_adapters["antigravity"]  # type: ignore[index]
        reply = adapter._handler  # type: ignore[attr-defined]
        adapter._handler = lambda *args: (_own_commit(h, "a.txt"), reply(*args))[1]  # type: ignore[attr-defined]
        h.ov.ask("Review the repository", role="review", forced_provider="antigravity")
        adapter._handler = reply  # type: ignore[attr-defined]
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{h.head()}"])

    def test_amended_commit_is_reviewed_again(self) -> None:
        """The old HEAD is not in the new history, so it cannot be the start of the range."""

        def turn(h: Harness, n: int) -> Optional[str]:
            _write(h, "a.txt", f"v{n}\n")
            if n == 1:
                return CONTINUE
            git(h.repo, "commit", "-q", "-a", "--amend", "-m", "feat: amended")
            return None

        h = self.loop(turn, auto_push=False)
        base = h.head()
        h.run(max_steps=2)
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")

    def test_first_commit_of_a_repository_stays_covered_after_a_rejection(self) -> None:
        self.verdicts = [False]
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"))
        git(h.repo, "checkout", "-q", "--orphan", "fresh")
        git(h.repo, "rm", "-rqf", ".")
        h.run()
        h.run()
        self.assertEqual(git(h.repo, "rev-list", "--count", "HEAD"), "2")
        self.assertEqual(self.ranges(h), [git(h.repo, "rev-parse", "HEAD~1"), h.head()])

    def test_auto_commit_off_names_the_agents_commits_and_the_uncommitted_changes(self) -> None:
        def turn(h: Harness, _n: int) -> None:
            _own_commit(h, "a.txt")
            _write(h, "b.txt")

        h = self.loop(turn, auto_commit=False)
        base = h.head()
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])
        self.assertIn("and the uncommitted changes in the working tree", h.review_prompts()[0])


class TestWhenACommitStopsWaiting(PendingCase):
    def test_approval_ends_the_range(self) -> None:
        h = self.loop(lambda h, n: (_write(h, f"f{n}.txt"), CONTINUE)[1])
        base = h.head()
        h.run(max_steps=2)
        middle = git(h.repo, "rev-parse", "HEAD~1")
        self.assertEqual(self.ranges(h), [f"{base}..{middle}", f"{middle}..{h.head()}"])
        self.assertEqual(h.ov.store.get_pending_reviews(), [])

    def test_run_with_both_gates_off_settles_what_was_rejected(self) -> None:
        self.verdicts = [False]
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"))
        h.run()
        h.ov.config.cross_review = False
        h.run()
        released = h.head()
        h.ov.config.cross_review = True
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{released}..{h.head()}"])

    def test_rejected_commit_the_user_pushed_is_not_reviewed_again(self) -> None:
        self.verdicts = [False]
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"))
        h.run()
        published = h.head()
        git(h.repo, "push", "-q", "origin", "main")
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{published}..{h.head()}"])

    def test_commit_made_while_the_gates_ran_is_not_covered_by_the_approval(self) -> None:
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"), verify_command="git commit -q --allow-empty -m 'by verify'")
        h.run()
        approved = git(h.repo, "rev-parse", "HEAD~1")
        self.assertEqual(h.origin_ref(), approved)
        h.ov.config.run_verify = False
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{approved}..{h.head()}"])

    def test_nor_when_git_does_not_tell_of_it_until_the_next_run(self) -> None:
        h = self.loop(lambda h, n: _write(h, "a.txt") if n == 1 else None, run_verify=True, verify_command="git commit -q --allow-empty -m late")
        hold = h.ov._hold_new_commits

        def silent(head_before: str, authors: List[str], *branches: object) -> str:
            if not authors:
                raise GitDidNotAnswer("fatal: injected")
            return hold(head_before, authors, *branches)  # type: ignore[arg-type]

        with mock.patch.object(h.ov, "_hold_new_commits", silent):
            h.run()
        late = h.head()
        self.assertTrue(h.ov.loop_failed)
        h.ov.config.run_verify = False
        h.run()
        self.assertIn(late, git(h.repo, "rev-list", self.ranges(h)[1]).splitlines())
        self.assertEqual((h.origin_ref(), h.ov.loop_failed), (late, False))

    def test_base_that_left_the_history_is_dropped_with_a_warning(self) -> None:
        self.verdicts = [True, False]
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"), auto_push=False)
        start = h.head()
        h.run()
        h.run()
        git(h.repo, "reset", "-q", "--hard", start)
        h.run()
        self.assertEqual(self.ranges(h)[2:], [f"{start}..{h.head()}"])
        self.assertIn("are not in the history of this branch", h.notices())

    def test_step_that_only_moves_head_back_has_nothing_to_review(self) -> None:
        h = self.loop(lambda h, _n: git(h.repo, "reset", "-q", "--hard", "HEAD~1") or None)
        _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(h.review_calls(), [])
        self.assertEqual(h.ov.store.get_pending_reviews(), [])

    def test_users_own_commits_are_not_held_for_review(self) -> None:
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"))
        users = _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(self.ranges(h), [f"{users}..{h.head()}"])

    def test_a_wrong_value_in_the_state_file_does_not_pass_for_nothing_waiting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = OverseerStore(pathlib.Path(td))
            self.assertFalse(store.review_is_unknown())
            store.ensure_dirs()
            record = {"ref": "refs/heads/a", "base": "", "commits": ["a" * 40], "authors": ["codex"]}
            sound = ({}, {"pending_review_base": None}, {"pending_review_base": ""}, {"pending_reviews": [record]})
            wrong = [{"pending_review_base": value} for value in (5, ["a"], {}, "main", "--output=x")]
            wrong += [{"pending_reviews": value} for value in ("x", {}, [5], [{**record, "base": "main"}], [{**record, "commits": ["--all"]}])]
            wrong += [{"review_unknown": "yes"}, {"review_unknown": {"refs/heads/a": "--all"}}, {"agent_commits": "x"}]
            turn = {"head": "", "branches": None, "tree": {"a.txt": "D"}, "authors": ["codex"], "writes": True}
            sound = (*sound, {"open_turn": turn}, {"open_turn": None})
            wrong += [{"open_turn": value} for value in ("x", {}, {**turn, "head": "main"}, {**turn, "tree": []}, {**turn, "branches": {"a": "main"}}, {**turn, "authors": None})]
            sound = (*sound, {"open_turn": {**turn, "agent": {"pid": 77, "start": "then"}}})
            wrong += [{"open_turn": {**turn, "agent": value}} for value in (77, {}, {"pid": 0, "start": "then"}, {"pid": "77", "start": "then"}, {"pid": 77})]
            mark = {"by": "x", "files": ["y"]}
            sound = (*sound, {"commit_marks": {"a" * 40: mark}}, {"commit_marks": {"a" * 40: {**mark, "partial": True}}})
            wrong += [{"commit_marks": value} for value in ("x", {"main": mark}, {"a" * 40: []}, {"a" * 40: {"by": "x"}}, {"a" * 40: {**mark, "files": [1]}})]
            for expected, contents in ((False, sound), (True, wrong)):
                for content in contents:
                    with self.subTest(content=content):
                        store.state_path.write_text(json.dumps(content), encoding="utf-8")
                        self.assertEqual(store.review_is_unknown(), expected)
                        self.assertEqual(store.get_pending_reviews(), content.get("pending_reviews", []) if not expected else [])


class TestRewrittenByTheUser(PendingCase):
    """Between two runs the rejected commit gets another id. The branch is on the remote already."""

    def _rejected(self, *, on_top_of_the_users: bool = False) -> Harness:
        self.verdicts = [False]
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"))
        if on_top_of_the_users:
            _own_commit(h, "user.txt")
        h.run()
        return h

    def _colleague_pushes(self, h: Harness) -> str:
        clone = h.root / "clone"
        git(h.root, "clone", "-q", str(h.origin), str(clone))
        (clone / "theirs.txt").write_text("x\n", encoding="utf-8")
        git(clone, "add", "-A")
        git(clone, "-c", "user.name=c", "-c", "user.email=c@example.com", "commit", "-q", "-m", "theirs")
        git(clone, "push", "-q", "origin", "main")
        return git(clone, "rev-parse", "HEAD")

    def _assert_reviewed_since(self, h: Harness, base: str) -> None:
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{h.head()}"])
        self.assertEqual(h.origin_ref(), h.head())
        # The old id is kept, without a branch: one made before the rewrite may still have it.
        self.assertEqual([record["ref"] for record in h.ov.store.get_pending_reviews()], [""])

    def test_amended(self) -> None:
        h = self._rejected()
        base = h.origin_ref()
        _write(h, "f1.txt", "half a fix\n")
        git(h.repo, "commit", "-q", "-a", "--amend", "--no-edit")
        self._assert_reviewed_since(h, base)

    def test_rebased_on_what_a_colleague_pushed(self) -> None:
        for on_top_of_the_users in (False, True):  # then the base of the record is rewritten too
            with self.subTest(on_top_of_the_users=on_top_of_the_users):
                h = self._rejected(on_top_of_the_users=on_top_of_the_users)
                theirs = self._colleague_pushes(h)
                git(h.repo, "pull", "-q", "--rebase", "origin", "main")
                self._assert_reviewed_since(h, theirs)

    def test_amended_and_taken_to_another_branch(self) -> None:
        h = self._rejected()
        base = h.origin_ref()
        git(h.repo, "commit", "-q", "--amend", "-m", "feat: other words")
        git(h.repo, "checkout", "-q", "-b", "other")
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{h.head()}"])

    def test_another_branch_that_still_has_the_old_commit_is_covered(self) -> None:
        h = self._rejected()
        base, rejected = h.origin_ref(), h.head()
        git(h.repo, "branch", "-q", "old", rejected)
        git(h.repo, "commit", "-q", "--amend", "-m", "feat: other words")
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{h.head()}"])
        git(h.repo, "checkout", "-q", "old")
        h.run()
        self.assertEqual(self.ranges(h)[2:], [f"{base}..{h.head()}"])

    def test_thrown_away(self) -> None:
        """Back to what is on the remote, and also when a colleague moved that meanwhile."""
        for moved in (False, True):
            with self.subTest(moved=moved):
                self.verdicts = [False]
                h = self.loop(lambda h, n: _write(h, "f1.txt") if n == 1 else None)
                _own_commit(h, "user.txt")
                h.run()
                if moved:
                    self._colleague_pushes(h)
                git(h.repo, "fetch", "-q", "origin")
                git(h.repo, "reset", "-q", "--hard", "origin/main")
                h.run()
                self.assertEqual(len(h.review_calls()), 1)
                self.assertEqual([record["ref"] for record in h.ov.store.get_pending_reviews()], [""])


class TestOutsideGit(PendingCase):
    def _outside(self, **config: object) -> Harness:
        h = self.loop(lambda h, _n: _write(h, "a.txt"), **config)
        shutil.rmtree(h.repo / ".git")
        if git(h.repo, "rev-parse", "--is-inside-work-tree", check=False) == "true":
            self.skipTest("the temporary directory is inside another git repository")
        return h

    def test_loop_with_a_gate_on_runs_no_agent_and_says_why(self) -> None:
        for config in ({"verify_command": "true", "cross_review": False}, {}):
            with self.subTest(config=config):
                h = self._outside(**config)
                h.run()
                self.assertEqual(h.calls, [])
                self.assertTrue(h.ov.loop_failed)
                self.assertIn("inside a git repository", h.notices())

    def test_loop_with_both_gates_off_still_runs(self) -> None:
        h = self._outside(cross_review=False)
        h.run()
        self.assertEqual(len(h.calls), 1)
        self.assertFalse(h.ov.loop_failed)


if __name__ == "__main__":
    unittest.main()
