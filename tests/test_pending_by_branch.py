"""What waits for an approval on each branch, how it follows the commits to other branches, and what the
review has to cover when the record of it was lost."""

from __future__ import annotations

import json
import subprocess
import unittest
from typing import Optional
from unittest import mock

from overseer.state import GATE_COPY_NAME, OverseerStore
from tests.helpers import Harness, git
from tests.test_pending_review import PendingCase, _own_commit, _write


def _new_file(h: Harness, n: int) -> None:
    _write(h, f"f{n}.txt")


def _first_turn_only(h: Harness, n: int) -> None:
    if n == 1:
        _new_file(h, n)


class BranchCase(PendingCase):
    def rejected_on(self, branch: str, turn=_new_file, **config: object) -> Harness:  # type: ignore[no-untyped-def]
        """A harness whose first run left a rejected commit on `branch`, made from main."""
        self.verdicts = [False]
        h = self.loop(turn, **config)
        git(h.repo, "checkout", "-q", "-b", branch)
        h.run()
        self.assertTrue(h.ov.loop_failed)
        return h

    def in_range(self, h: Harness, revisions: str) -> list:
        return git(h.repo, "rev-list", revisions).splitlines()


class TestEachBranch(BranchCase):
    def test_approval_on_one_does_not_settle_the_other(self) -> None:
        h = self.rejected_on("a")
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "checkout", "-q", "main")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
        self.assertEqual(h.origin_ref(), h.head())
        git(h.repo, "checkout", "-q", "a")
        h.run()
        self.assertEqual(self.ranges(h)[2], f"{base}..{h.head()}")

    def test_the_authors_of_one_are_not_forgotten_on_the_other(self) -> None:
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n < 3 else None)
        self.assertEqual(h.calls[0], ("codex", "implement"))
        h.ov.session.set_pinned_provider("antigravity")
        git(h.repo, "checkout", "-q", "main")
        h.run()
        self.assertEqual(h.review_calls()[-1][0], "codex")
        git(h.repo, "checkout", "-q", "a")
        h.run()
        self.assertEqual(h.review_calls()[-1][0], "antigravity")

    def test_a_branch_that_has_nothing_of_it_is_left_alone(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        git(h.repo, "checkout", "-q", "main")
        _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(len(h.review_calls()), 1)

    def test_commit_left_on_another_branch_by_a_turn_that_came_back(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                git(h.repo, "checkout", "-q", "-b", "side")
                _own_commit(h, "side.txt")
                git(h.repo, "checkout", "-q", "main")

        h = self.loop(turn)
        base = h.head()
        h.run()
        self.assertEqual(h.review_calls(), [])
        git(h.repo, "checkout", "-q", "side")
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])

    def test_commit_somebody_makes_in_another_worktree_is_not_the_turns(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                git(h.root / "wt", "commit", "-q", "--allow-empty", "-m", "by the user")

        h = self.loop(turn)
        git(h.repo, "worktree", "add", "-q", "-b", "theirs", str(h.root / "wt"))
        h.run()
        self.assertEqual(h.ov.store.get_pending_reviews(), [])

    def test_detached_head_is_kept_apart(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file)
        base = h.head()
        git(h.repo, "checkout", "-q", "--detach")
        h.run()
        rejected = h.head()
        git(h.repo, "checkout", "-q", "main")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
        git(h.repo, "checkout", "-q", "-b", "kept", rejected)
        h.run()
        self.assertEqual(self.ranges(h)[2], f"{base}..{h.head()}")


class TestCommitsThatMoveToAnotherBranch(BranchCase):
    def test_branch_made_on_top(self) -> None:
        h = self.rejected_on("a")
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "checkout", "-q", "-b", "b")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")

    def test_the_branch_it_came_from_is_gone(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        git(h.repo, "checkout", "-q", "-b", "b")
        git(h.repo, "branch", "-q", "-D", "a")
        self.verdicts = [False]
        h.run()
        self.assertEqual(len(h.review_calls()), 2)
        self.assertEqual(h.origin_ref("b"), "")

    def test_merge(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        rejected = h.head()
        git(h.repo, "checkout", "-q", "main")
        _own_commit(h, "user.txt")
        git(h.repo, "merge", "-q", "--no-ff", "-m", "merge a", "a")
        before = h.origin_ref()
        self.verdicts = [False]
        h.run()
        self.assertIn(rejected, self.in_range(h, self.ranges(h)[1]))
        self.assertEqual(h.origin_ref(), before)

    def test_checkout_of_a_branch_that_already_has_it(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "branch", "-q", "b")
        git(h.repo, "checkout", "-q", "main")
        git(h.repo, "checkout", "-q", "b")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
        self.assertEqual(h.origin_ref("b"), h.head())

    def test_the_agent_switches_to_a_branch_that_has_it(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _new_file(h, n)
            else:
                git(h.repo, "checkout", "-q", "b")

        h = self.rejected_on("a", turn=turn)
        rejected = h.head()
        git(h.repo, "branch", "-q", "b")
        git(h.repo, "checkout", "-q", "main")
        self.verdicts = [False]
        h.run()
        self.assertIn(rejected, self.in_range(h, self.ranges(h)[1]))
        self.assertEqual(h.origin_ref("b"), "")

    def test_the_agent_merges_what_it_had_published_on_another_branch(self) -> None:
        for how in ("--ff-only", "--no-ff"):
            with self.subTest(how):

                def turn(h: Harness, n: int, how: str = how) -> None:
                    if n == 1:
                        git(h.repo, "switch", "-q", "-c", "side")
                        _own_commit(h, "side.txt")
                        git(h.repo, "push", "-q", "origin", "side")
                        git(h.repo, "switch", "-q", "main")
                    else:
                        git(h.repo, "merge", "-q", "--no-edit", how, "side")

                h = self.loop(turn)
                base = h.head()
                h.run()
                self.assertEqual(h.review_calls(), [])
                self.verdicts = [False]
                h.run()
                self.assertEqual((self.ranges(h), h.origin_ref()), ([f"{base}..{h.head()}"], base))

    def test_the_agent_goes_on_from_a_published_branch(self) -> None:
        def turn(h: Harness, _n: int) -> None:
            git(h.repo, "switch", "-q", "-c", "topic", "origin/develop")
            _new_file(h, 1)

        h = self.loop(turn)
        _own_commit(h, "theirs.txt")
        git(h.repo, "push", "-q", "origin", "main:develop")
        git(h.repo, "reset", "-q", "--hard", "HEAD~")
        h.run()
        self.assertEqual(self.ranges(h), [f"{git(h.repo, 'rev-parse', 'origin/develop')}..{h.head()}"])
        self.assertEqual(h.origin_ref("topic"), h.head())

    def test_approval_there_holds_there_and_not_where_it_came_from(self) -> None:
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n != 4 else None)
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "checkout", "-q", "-b", "b")
        h.run()
        approved = h.head()
        h.run()
        self.assertEqual(self.ranges(h)[2], f"{approved}..{h.head()}")
        _own_commit(h, "user.txt")
        h.run()  # adds nothing
        self.assertEqual(len(h.review_calls()), 3)
        git(h.repo, "checkout", "-q", "a")
        h.run()
        self.assertEqual(self.ranges(h)[3], f"{base}..{h.head()}")

    def test_branch_made_before_the_fix_has_the_rejected_commit_without_it(self) -> None:
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n < 3 else None)
        base, rejected = git(h.repo, "rev-parse", "main"), h.head()
        git(h.repo, "branch", "-q", "b")
        h.run()
        approved = h.head()
        self.assertEqual(h.origin_ref("a"), approved)
        self.verdicts = [False]
        git(h.repo, "checkout", "-q", "b")
        h.run()
        self.assertEqual(self.ranges(h)[2], f"{base}..{rejected}")
        self.assertEqual(h.origin_ref("b"), "")
        git(h.repo, "checkout", "-q", "a")
        h.run()
        self.assertEqual(len(h.review_calls()), 3)

    def test_rejected_commit_that_was_amended_away_still_counts_where_it_lives_on(self) -> None:
        def turn(h: Harness, n: int) -> Optional[str]:
            if n == 1:
                _new_file(h, n)
            elif n == 2:
                git(h.repo, "commit", "-q", "--amend", "-m", "feat: better")
            return None

        h = self.rejected_on("a", turn=turn)
        rejected = h.head()
        git(h.repo, "branch", "-q", "b")
        h.run()  # approves the amended commit on `a`
        self.assertEqual(h.origin_ref("a"), h.head())
        git(h.repo, "checkout", "-q", "b")
        self.verdicts = [False]
        h.run()
        self.assertIn(rejected, self.in_range(h, self.ranges(h)[2]))
        self.assertEqual(h.origin_ref("b"), "")


class TestRewrittenOnAnotherBranch(BranchCase):
    """The record belongs to the branch where the commit was rejected, which still has it as it was."""

    def _amend(self, h: Harness, message: str = "reworded") -> str:
        git(h.repo, "commit", "-q", "--amend", "-m", message)
        return h.head()

    def test_amended_on_a_new_branch(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        base, rejected = git(h.repo, "rev-parse", "main"), h.head()
        git(h.repo, "switch", "-q", "-c", "fix")
        amended = self._amend(h)
        self.verdicts = [False]
        h.run()
        self.assertEqual((self.ranges(h)[1:], h.origin_ref("fix")), ([f"{base}..{amended}"], ""))
        self.assertRegex(h.notices(), r"1 local commit\(s\) since \w+ have no approval yet")
        h.run()
        self.assertEqual((self.ranges(h)[2:], h.origin_ref("fix")), ([f"{base}..{amended}"], amended))
        # Approved there, and only there. What the user adds goes along, amended or not.
        _own_commit(h, "user.txt")
        h.run()
        self._amend(h, "user, reworded")
        h.run()
        self.assertEqual(len(h.review_calls()), 3)
        git(h.repo, "switch", "-q", "a")
        h.run()
        self.assertEqual(self.ranges(h)[3:], [f"{base}..{rejected}"])

    def test_with_a_commit_of_the_user_on_top_and_after_the_branch_was_renamed(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        base = git(h.repo, "rev-parse", "main")
        users = _own_commit(h, "user.txt")
        git(h.repo, "branch", "-q", "-m", "a", "fix")
        git(h.repo, "reset", "-q", "--hard", "HEAD~")
        self._amend(h)
        git(h.repo, "cherry-pick", users)
        self.verdicts = [False]
        h.run()
        self.assertEqual((self.ranges(h)[1:], h.origin_ref("fix")), ([f"{base}..{h.head()}"], ""))

    def test_a_further_branch_made_after_the_amend(self) -> None:
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n < 3 else None)
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "switch", "-q", "-c", "fix")
        self._amend(h)
        git(h.repo, "switch", "-q", "-c", "further")
        h.run()
        approved = h.head()
        self.assertEqual((self.ranges(h)[1:], h.origin_ref("further")), ([f"{base}..{approved}"], approved))
        _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(len(h.review_calls()), 2)

    def test_rebased_on_a_new_branch_leaves_out_what_others_published(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        git(h.repo, "switch", "-q", "main")
        published = _own_commit(h, "theirs.txt")
        git(h.repo, "push", "-q", "origin", "main")
        git(h.repo, "switch", "-q", "-c", "fix", "a")
        git(h.repo, "rebase", "-q", "main")
        self.verdicts = [False]
        h.run()
        self.assertEqual((self.ranges(h)[1:], h.origin_ref("fix")), ([f"{published}..{h.head()}"], ""))

    def test_one_of_two_amended_after_the_agent_published_the_other(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _own_commit(h, "one.txt")
                git(h.repo, "push", "-q", "origin", "HEAD:backup")
                _own_commit(h, "two.txt")

        h = self.rejected_on("a", turn=turn)
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "switch", "-q", "-c", "fix")
        self._amend(h)
        self.verdicts = [False]
        h.run()
        self.assertEqual((self.ranges(h)[1:], h.origin_ref("fix")), ([f"{base}..{h.head()}"], ""))

    def test_a_branch_that_never_had_it_is_left_alone(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        git(h.repo, "switch", "-q", "-c", "other", "main")
        users = _own_commit(h, "user.txt")
        h.run()
        self.assertEqual((len(h.review_calls()), len(h.ov.store.get_pending_reviews())), (1, 1))
        self.assertEqual(users, h.head())

    def test_the_new_branch_keeps_a_record_of_its_own(self) -> None:
        """The same commit was rejected on both, and only one was rewritten since."""
        h = self.rejected_on("a", turn=_first_turn_only)
        git(h.repo, "switch", "-q", "-c", "b")
        record = h.ov.store.get_pending_reviews()[0]
        h.ov.store.set_pending_reviews([record, {**record, "ref": "refs/heads/b"}])
        git(h.repo, "reset", "-q", "--hard", "main")
        h.ov._follow_rewrites()
        self.assertEqual([kept["ref"] for kept in h.ov.store.get_pending_reviews()], ["refs/heads/a", "refs/heads/b"])

    def test_after_the_approval_of_the_amended_commit_the_users_own_go_along(self) -> None:
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n == 1 or n == 3 else None)
        self._amend(h)
        h.run()
        approved = h.head()
        self.assertEqual(h.origin_ref("a"), approved)
        users = _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(self.ranges(h)[2:], [f"{users}..{h.head()}"])
        self.assertIn("1 commit(s) that neither Overseer nor an agent made", h.notices())

    def test_without_a_reflog(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        base = git(h.repo, "rev-parse", "main")
        git(h.repo, "config", "core.logAllRefUpdates", "false")
        git(h.repo, "switch", "-q", "-c", "fix")
        amended = self._amend(h)
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{amended}"])

    def test_its_first_author_still_counts_as_one_after_another_agent_amends_it(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _new_file(h, n)
            else:
                git(h.repo, "switch", "-q", "-c", "fix")
                self._amend(h)

        h = self.rejected_on("a", turn=turn)
        self.assertEqual(h.calls[0], ("codex", "implement"))
        h.ov.session.set_pinned_provider("antigravity")
        h.run()
        self.assertEqual(h.calls[2][0], "antigravity")
        self.assertEqual(h.review_calls()[1:], [("codex", "review")])  # both wrote it, and antigravity did last
        self.assertIn("approved by codex, which wrote part of it", h.notices())


class TestRecognisedByAuthorAndDate(BranchCase):
    """An amend, a rebase and a cherry-pick keep who wrote a commit and when, whatever else happened to the branches."""

    def _rejected(self, turn=_first_turn_only, **config: object) -> Harness:  # type: ignore[no-untyped-def]
        self.verdicts = [False]
        h = self.loop(turn, **config)
        h.run()
        self.assertTrue(h.ov.loop_failed)
        return h

    def _amend(self, h: Harness, message: str = "reworded") -> str:
        git(h.repo, "commit", "-q", "--amend", "-m", message)
        return h.head()

    def _colleague_pushes(self, h: Harness, name: str = "theirs.txt") -> str:
        """A commit on origin/main that this clone has not fetched yet."""
        clone = h.root / "colleague"
        if not clone.exists():
            git(h.root, "clone", "-q", str(h.origin), str(clone))
            git(clone, "config", "user.name", "Colleague")
            git(clone, "config", "user.email", "colleague@example.com")
        git(clone, "pull", "-q", "--rebase")
        (clone / name).write_text("theirs\n", encoding="utf-8")
        git(clone, "add", name)
        git(clone, "commit", "-q", "-m", f"add {name}")
        git(clone, "push", "-q", "origin", "HEAD:main")
        return git(clone, "rev-parse", "HEAD")

    def _assert_next_review_has(self, h: Harness, commit: str, ref: str = "main") -> None:
        """The next run asks about the commit, and a second rejection keeps it from the remote."""
        reviews, before = len(h.review_calls()), h.origin_ref(ref)
        self.verdicts = [False]
        h.run()
        self.assertEqual(len(h.review_calls()), reviews + 1, h.notices())
        self.assertIn(commit, self.in_range(h, self.ranges(h)[-1]))
        self.assertEqual(h.origin_ref(ref), before)

    def test_published_by_hand_on_another_branch(self) -> None:
        for own_on_top in (True, False):
            with self.subTest(own_on_top=own_on_top):
                h = self._rejected()
                amended = self._amend(h)
                git(h.repo, "switch", "-q", "-c", "fix")
                git(h.repo, "push", "-q", "-u", "origin", "fix")
                git(h.repo, "switch", "-q", "main")
                if own_on_top:
                    _own_commit(h, "user.txt")
                self._assert_next_review_has(h, amended)

    def test_the_agent_starts_a_branch_from_the_published_one(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 2:
                git(h.repo, "switch", "-q", "-c", "topic", "origin/wip")
            _new_file(h, n)

        h = self._rejected(turn)
        amended = self._amend(h)
        git(h.repo, "push", "-q", "origin", "HEAD:refs/heads/wip")
        git(h.repo, "reset", "-q", "--hard", "origin/main")
        self._assert_next_review_has(h, amended, "topic")

    def test_the_branch_moves_on_after_the_rewrite(self) -> None:
        def work_moved_off_main(h: Harness) -> None:
            self._colleague_pushes(h)
            git(h.repo, "pull", "-q", "--rebase", "origin", "main")
            git(h.repo, "switch", "-q", "-c", "feat")
            git(h.repo, "branch", "-q", "-f", "main", "origin/main")

        def first_branch_deleted(h: Harness) -> None:
            self._amend(h)
            git(h.repo, "switch", "-q", "-c", "feat")
            git(h.repo, "branch", "-q", "-D", "main")

        def amended_twice(h: Harness) -> None:
            self._amend(h, "once")
            git(h.repo, "switch", "-q", "-c", "feat")
            self._amend(h, "twice")

        def on_a_detached_head(h: Harness) -> None:
            git(h.repo, "checkout", "-q", "--detach")
            self._amend(h)
            git(h.repo, "switch", "-q", "-c", "feat")

        def in_another_worktree(h: Harness) -> None:
            git(h.repo, "worktree", "add", "-q", "-b", "fix", str(h.root / "wt"))
            git(h.root / "wt", "commit", "-q", "--amend", "-m", "reworded")
            git(h.repo, "switch", "-q", "-c", "feat", "fix")

        def picked(h: Harness) -> None:
            git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
            _own_commit(h, "user.txt")
            git(h.repo, "cherry-pick", "main")

        for rewrite in (work_moved_off_main, first_branch_deleted, amended_twice, on_a_detached_head, in_another_worktree, picked):
            with self.subTest(rewrite.__name__):
                h = self._rejected()
                rewrite(h)
                self._assert_next_review_has(h, h.head(), "feat")

    def test_merged_after_a_run_that_had_nothing_to_do(self) -> None:
        h = self._rejected()
        git(h.repo, "switch", "-q", "-c", "fix")
        amended = self._amend(h)
        git(h.repo, "switch", "-q", "main")
        git(h.repo, "reset", "-q", "--hard", "origin/main")
        h.run()
        self.assertEqual(len(h.review_calls()), 1)
        git(h.repo, "merge", "-q", "fix")
        git(h.repo, "branch", "-q", "-d", "fix")
        self._assert_next_review_has(h, amended)

    def test_own_commits_after_a_pull_are_not_held_for_one_thrown_away_long_ago(self) -> None:
        for how in ("--rebase", "--no-rebase"):
            with self.subTest(how):
                h = self._rejected(lambda h, n: _new_file(h, n) if n < 3 else None)
                git(h.repo, "reset", "-q", "--hard", "HEAD~")
                h.run()
                self.assertEqual((h.origin_ref(), len(h.review_calls())), (h.head(), 2))
                _own_commit(h, "user.txt")
                self._colleague_pushes(h)
                git(h.repo, "pull", "-q", "--no-edit", how, "origin", "main")
                for _ in range(2):
                    h.run()
                self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))

    def test_what_was_approved_after_an_amend_is_not_reviewed_again_when_rebased(self) -> None:
        h = self._rejected(auto_push=False)
        self._amend(h)
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))
        self._colleague_pushes(h)
        git(h.repo, "pull", "-q", "--rebase", "origin", "main")
        for _ in range(2):
            h.run()
        self.assertEqual(len(h.review_calls()), 2)

    def test_a_rewrite_that_the_user_published_on_the_branch_itself_is_settled(self) -> None:
        for branch in ("main", "fix"):
            with self.subTest(branch):
                h = self._rejected()
                if branch != "main":
                    git(h.repo, "switch", "-q", "-c", branch)
                self._amend(h)
                git(h.repo, "push", "-q", "-u", "origin", branch)
                _own_commit(h, "user.txt")
                h.run()
                self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 1))

    def test_what_the_default_branch_of_the_remote_has_is_out(self) -> None:
        """As a forge does it when it merges a pull request by rebasing."""
        h = self._rejected()
        git(h.repo, "branch", "-q", "-m", "main", "old")
        self._colleague_pushes(h)
        git(h.repo, "pull", "-q", "--rebase", "origin", "main")
        git(h.repo, "push", "-q", "origin", "HEAD:main")
        git(h.repo, "remote", "set-head", "origin", "main")
        git(h.repo, "reset", "-q", "--hard", "HEAD~")
        git(h.repo, "switch", "-q", "--no-track", "-c", "topic", "origin/main")
        _own_commit(h, "user.txt")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 1))

    def test_every_author_of_what_was_rewritten_is_kept(self) -> None:
        """The commit of one agent, amended by another on a branch of its own, and amended again by the user."""
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _new_file(h, n)
            elif n == 2:
                git(h.repo, "switch", "-q", "-c", "fix")
                self._amend(h)

        self.verdicts = [False, False]
        h = self.loop(turn, max_consecutive_failures=1)
        h.run()
        h.ov.session.set_pinned_provider("antigravity")
        h.run()
        self.assertEqual([call for call in h.calls if call[1] == "implement"], [("codex", "implement"), ("antigravity", "implement")])
        git(h.repo, "switch", "-q", "-c", "further")
        amended = self._amend(h, "again")
        self.assertEqual(h.ov._unapproved_authors(), ["antigravity", "codex"])
        self.assertIn(amended, self.in_range(h, h.ov._unapproved_commits(h.head())))

    def test_approved_with_its_fix_the_copy_elsewhere_still_waits(self) -> None:
        h = self._rejected(lambda h, n: _new_file(h, n) if n < 3 else None)
        git(h.repo, "switch", "-q", "-c", "copy")
        amended = self._amend(h)
        git(h.repo, "switch", "-q", "main")
        h.run()  # adds a fix on top and gets both approved
        self.assertEqual(h.origin_ref(), h.head())
        git(h.repo, "switch", "-q", "copy")
        self._assert_next_review_has(h, amended, "copy")

    def test_split_in_place_by_the_user(self) -> None:
        """Only one of the parts is still recognised, and the review has to see both."""
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _write(h, "one.txt")
                _write(h, "two.txt")

        h = self._rejected(turn)
        rejected = h.head()
        git(h.repo, "reset", "-q", "HEAD~")
        for name, args in (("one.txt", ("-m", "one")), ("two.txt", ("-C", rejected))):
            git(h.repo, "add", name)
            git(h.repo, "commit", "-q", *args)
        self._assert_next_review_has(h, git(h.repo, "rev-parse", "HEAD~"))


class TestGitFailsAtTheQuestion(BranchCase):
    """A git that fails says nothing about what waits. It must not be read as "nothing does"."""

    def _failing(self, h: Harness, *words: str, only: int = 0) -> None:
        """One run in which the git calls with these words fail, or only the n-th of them."""
        run_git, seen = h.ov._git_bytes, [0]

        def failing(*args: str, **kwargs: object):  # type: ignore[no-untyped-def]
            if set(words) <= set(args):
                seen[0] += 1
                if only in (0, seen[0]):
                    return subprocess.CompletedProcess(["git"], 128, b"", b"fatal: injected")
            return run_git(*args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(h.ov, "_git_bytes", failing):
            h.run()

    def _amended(self, branch: str) -> Harness:
        self.verdicts = [False]
        h = self.loop(_new_file)
        h.run()
        if branch != "main":
            git(h.repo, "switch", "-q", "-c", branch)
        git(h.repo, "commit", "-q", "--amend", "-m", "reworded")
        return h

    def test_the_amended_commit_does_not_go_up(self) -> None:
        for branch in ("main", "fix"):
            for words, only in ((("rev-list",), 1), (("rev-parse", "HEAD"), 1), (("for-each-ref",), 0), (("merge-base",), 0)):
                with self.subTest(branch=branch, words=words, only=only):
                    h = self._amended(branch)
                    amended, before = h.head(), h.origin_ref(branch)
                    self._failing(h, *words, only=only)
                    reviewed = {sha for revisions in self.ranges(h)[1:] for sha in self.in_range(h, revisions)}
                    if amended not in reviewed:
                        self.assertEqual((h.origin_ref(branch), h.ov.loop_failed), (before, True), h.notices())
                    h.run()
                    reviewed = {sha for revisions in self.ranges(h)[1:] for sha in self.in_range(h, revisions)}
                    self.assertIn(amended, reviewed)
                    self.assertEqual((h.origin_ref(branch), h.ov.loop_failed), (h.head(), False), h.notices())

    def test_no_agent_runs_until_it_answers(self) -> None:
        h = self._amended("fix")
        turns = len(h.calls)
        self._failing(h, "rev-list")
        self.assertEqual((len(h.calls), h.ov.loop_failed), (turns, True))
        self.assertIn("fatal: injected", h.notices())

    def test_a_commit_on_another_branch_when_git_does_not_list_them(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                git(h.repo, "switch", "-q", "-c", "side")
                _own_commit(h, "side.txt")
                git(h.repo, "switch", "-q", "main")

        for only in (1, 2, 3):
            with self.subTest(only=only):
                h = self.loop(turn)
                self._failing(h, "for-each-ref", "--format=%(refname) %(objectname) %(worktreepath)", only=only)
                self.assertTrue(only > 2 or h.ov.loop_failed)
                h.run()
                git(h.repo, "switch", "-q", "side", check=False)
                reviews = len(h.review_calls())
                h.run()
                if git(h.repo, "branch", "--list", "side"):
                    self.assertEqual(len(h.review_calls()), reviews + 1)


class TestOldFormat(BranchCase):
    def test_the_single_base_of_an_older_version_covers_every_branch_that_has_it(self) -> None:
        h = self.rejected_on("a", turn=_first_turn_only)
        base = git(h.repo, "rev-parse", "main")
        store = h.ov.store
        store.state_path.write_text(json.dumps({"pending_review_base": base, "unapproved_authors": ["codex"]}), encoding="utf-8")
        git(h.repo, "checkout", "-q", "main")
        h.run()
        self.assertEqual(len(h.review_calls()), 1)
        git(h.repo, "checkout", "-q", "a")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
        self.assertNotIn("pending_review_base", json.loads(store.state_path.read_text(encoding="utf-8")))


class TestRecordThatWasLost(BranchCase):
    def _break(self, h: Harness, content: str = "{ truncated") -> None:
        """Both records: with one of them nothing is lost (test_gate_copy)."""
        h.ov.store.state_path.write_text(content, encoding="utf-8")
        (h.repo / ".git" / GATE_COPY_NAME).write_text("{ truncated", encoding="utf-8")

    def _rejected_on_main(self, turn=_new_file, **config: object) -> Harness:  # type: ignore[no-untyped-def]
        self.verdicts = [False]
        h = self.loop(turn, **config)
        h.run()
        return h

    def test_the_review_covers_all_that_is_not_on_the_push_destination(self) -> None:
        base_commit = {"pending_reviews": 7}
        for content in ("{ truncated", "[]", json.dumps(base_commit), '{"pending_review_base": ["x"]}', '{"pending_reviews": [{"ref": "x"}]}'):
            with self.subTest(content=content):
                h = self._rejected_on_main()
                base = h.origin_ref()
                self._break(h, content)
                h.run()
                self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
                self.assertEqual(h.origin_ref(), h.head())
                approved = h.head()
                h.run()
                self.assertEqual(self.ranges(h)[2], f"{approved}..{h.head()}")

    def test_only_an_approval_clears_it(self) -> None:
        h = self._rejected_on_main(turn=_first_turn_only)
        base = h.origin_ref()
        self._break(h)
        OverseerStore(h.repo).get_cooldowns()  # what `overseer status` reads
        OverseerStore(h.repo).set_cooldown("claude", 4e9)
        self.verdicts = [False]
        h.run()
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{h.head()}"] * 2)
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_process_killed_right_after_the_file_was_set_aside_changes_nothing(self) -> None:
        h = self._rejected_on_main(turn=_first_turn_only)
        h.ov.store.state_path.replace(h.ov.store.root / "state.json.corrupt-1700000000")
        self.verdicts = [False]
        h.run()
        self.assertEqual(len(h.review_calls()), 2)

    def test_approval_on_one_branch_does_not_clear_the_others(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file)
        base = h.head()
        git(h.repo, "checkout", "-q", "-b", "a")
        git(h.repo, "push", "-q", "origin", "a")
        h.run()
        self._break(h)
        git(h.repo, "checkout", "-q", "main")
        h.run()
        self.assertEqual(h.origin_ref(), h.head())
        git(h.repo, "checkout", "-q", "a")
        h.run()
        self.assertEqual(self.ranges(h)[2], f"{base}..{h.head()}")

    def test_a_branch_made_before_the_approval_stays_in_doubt(self) -> None:
        h = self._rejected_on_main(turn=lambda h, n: _new_file(h, n) if n != 3 else None, auto_push=False)
        self._break(h)
        self.verdicts = [False]
        h.run()  # rejected again, with the doubt now on record
        git(h.repo, "branch", "-q", "b", "HEAD~1")
        h.run()
        self.assertEqual(h.ov._unapproved_commits(h.head()), "")
        h.ov.config.auto_push = True
        git(h.repo, "checkout", "-q", "b")
        h.run()
        self.assertEqual(h.origin_ref("b"), "")
        self.assertIn("git push -u origin b", h.notices())

    def test_without_a_destination_to_compare_with_the_push_is_refused(self) -> None:
        h = self.rejected_on("a")
        self._break(h)
        h.run()
        self.assertEqual(h.origin_ref("a"), "")
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("git push -u origin a", h.notices())

        git(h.repo, "push", "-q", "-u", "origin", "a")
        published = h.head()
        h.run()
        self.assertEqual(self.ranges(h)[-1], f"{published}..{h.head()}")
        self.assertEqual(h.origin_ref("a"), h.head())
        self.assertFalse(h.ov.loop_failed)

    def test_the_user_can_accept_it_with_both_gates_off(self) -> None:
        h = self.rejected_on("a")
        self._break(h)
        h.ov.config.cross_review = False
        h.run()
        self.assertEqual(h.origin_ref("a"), h.head())
        h.ov.config.cross_review = True
        accepted = h.head()
        h.run()
        self.assertEqual(self.ranges(h)[-1], f"{accepted}..{h.head()}")

    def test_the_user_can_accept_it_after_a_commit_was_approved_and_not_pushed(self) -> None:
        turns = []
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n < 3 else turns.append(n))
        self._break(h)
        h.run()
        approved = h.head()
        self.assertIn("(--no-verify --no-review)", h.notices())
        self.assertEqual(h.origin_ref("a"), "")
        h.ov.config.cross_review = False
        h.run()
        self.assertEqual(h.origin_ref("a"), approved)
        self.assertEqual(turns, [3])

    def test_a_run_without_gates_that_finishes_no_step_releases_no_rejected_commit(self) -> None:
        h = self.rejected_on("a", turn=lambda h, n: _new_file(h, n) if n == 1 else "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n")
        h.ov.config.cross_review = False
        h.run()
        self.assertEqual(len(h.ov.store.get_pending_reviews()), 1)
        self.assertEqual(h.origin_ref("a"), "")

    def test_a_new_branch_from_what_is_published_is_not_held_up(self) -> None:
        h = self.rejected_on("a")
        self._break(h)
        git(h.repo, "checkout", "-q", "-b", "fresh", "origin/main")
        base = h.head()
        h.run()
        self.assertEqual(self.ranges(h)[-1], f"{base}..{h.head()}")
        self.assertEqual(h.origin_ref("fresh"), h.head())


if __name__ == "__main__":
    unittest.main()
