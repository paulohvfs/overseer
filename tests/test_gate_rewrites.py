"""What waits for an approval is recognised by the files it changes, whatever became of the commit, and in every
worktree of the repository."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
from typing import Callable, Dict, List, Optional
from unittest import mock

from overseer.orchestrator import Mark, _digest
from overseer.state import GATE_COPY_NAME, SHARED_DIR_NAME, OverseerStore
from tests.helpers import Harness, git
from tests.test_pending_by_branch import BranchCase
from tests.test_pending_review import _own_commit, _write


def _shared(h: Harness) -> List[pathlib.Path]:
    return sorted((h.root / "repo" / ".git" / SHARED_DIR_NAME).glob("*.json"))


def _forget(h: Harness) -> None:
    """Git loses every commit that is on no branch."""
    git(h.repo, "reflog", "expire", "--expire=now", "--all")
    git(h.repo, "gc", "-q", "--prune=now")


class RewriteCase(BranchCase):
    def rejected(self, *, verdicts: Optional[List[bool]] = None, **config: object) -> Harness:
        """The first turn makes two files and its commit is rejected on main. The other turns do nothing."""

        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _write(h, "one.txt", "1\n")
                _write(h, "two.txt", "2\n")

        self.verdicts = [False] if verdicts is None else verdicts
        h = self.loop(turn, **config)
        h.run()
        self.assertTrue(h.ov.loop_failed)
        return h

    def assert_reviewed(self, h: Harness, ref: str, *commits: str) -> None:
        """The next run asks about these commits, and a second rejection keeps them from the remote."""
        reviews, before = len(h.review_calls()), h.origin_ref(ref)
        self.verdicts = [False]
        h.run()
        self.assertEqual(len(h.review_calls()), reviews + 1, h.notices())
        self.assertLessEqual({*commits}, {*self.in_range(h, self.ranges(h)[-1])})
        self.assertEqual(h.origin_ref(ref), before)

    def commit_as_new(self, h: Harness, *names: str, source: str = "") -> str:
        """A commit of the user with these files, of this commit or as they are."""
        if source:
            git(h.repo, "checkout", "-q", source, "--", *names)
        git(h.repo, "add", "--", *names)
        git(h.repo, "commit", "-q", "-m", "made anew: " + " ".join(names))
        return h.head()


class TestMadeAnewOnAnotherBranch(RewriteCase):
    """No author date tells them: only the files do."""

    def test_the_review_still_covers_it(self) -> None:
        self._assert_covered(forget=False)

    def test_also_when_git_has_lost_the_first_commit(self) -> None:
        self._assert_covered(forget=True)

    def _assert_covered(self, *, forget: bool) -> None:
        def amended_as_its_author(h: Harness) -> None:
            git(h.repo, "switch", "-q", "-c", "feat")
            git(h.repo, "commit", "-q", "--amend", "--reset-author", "--no-edit")

        def committed_anew(h: Harness) -> None:
            git(h.repo, "switch", "-q", "-c", "feat")
            git(h.repo, "reset", "-q", "HEAD~")
            self.commit_as_new(h, "one.txt", "two.txt")

        def squashed_with_work_of_the_user(h: Harness) -> None:
            _own_commit(h, "user.txt")
            git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
            git(h.repo, "merge", "-q", "--squash", "main")
            git(h.repo, "commit", "-q", "-m", "all in one")

        def only_a_part_of_it(h: Harness) -> None:
            git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
            self.commit_as_new(h, "two.txt", source="main")

        for rewrite in (amended_as_its_author, committed_anew, squashed_with_work_of_the_user, only_a_part_of_it):
            with self.subTest(rewrite.__name__):
                h = self.rejected()
                rejected = h.head()
                rewrite(h)
                git(h.repo, "branch", "-q", "-D", "main")
                if forget:
                    _forget(h)
                    self.assertEqual(git(h.repo, "rev-parse", "--verify", "-q", f"{rejected}^{{commit}}", check=False), "")
                    h = h.in_worktree(h.repo)  # another process, which has read nothing of that commit
                self.assert_reviewed(h, "feat", h.head())

    def test_split_in_two(self) -> None:
        h = self.rejected()
        git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
        parts = [self.commit_as_new(h, name, source="main") for name in ("one.txt", "two.txt")]
        self.assert_reviewed(h, "feat", *parts)

    def test_on_a_branch_that_was_pushed_and_merged_later(self) -> None:
        h = self.rejected()
        git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
        anew = self.commit_as_new(h, "one.txt", "two.txt", source="main")
        git(h.repo, "push", "-q", "-u", "origin", "feat")
        git(h.repo, "switch", "-q", "main")
        git(h.repo, "reset", "-q", "--hard", "origin/main")
        _own_commit(h, "user.txt")
        git(h.repo, "merge", "-q", "--no-edit", "feat")
        self.assert_reviewed(h, "main", anew)

    def test_its_first_author_does_not_review_it(self) -> None:
        h = self.rejected()
        self.assertEqual(h.review_calls()[-1][0], "antigravity")
        h.ov.session.set_pinned_provider("antigravity")
        git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
        self.commit_as_new(h, "one.txt", source="main")
        self.assertEqual(h.ov._unapproved_authors(), ["codex"])

    def test_the_users_own_changes_to_the_same_files_do_not_wait(self) -> None:
        h = self.rejected()
        git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
        _write(h, "one.txt", "by the user\n")
        self.commit_as_new(h, "one.txt")
        _write(h, "empty.txt", "")
        self.commit_as_new(h, "empty.txt")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 1))

    def test_a_record_of_a_version_that_did_not_note_the_files(self) -> None:
        h = self.rejected()
        store = h.ov.store
        state = store.load_state()
        self.assertEqual(list(state.pop("commit_marks")), [h.head()])
        store.save_state(state)
        for path in _shared(h):
            path.unlink()
        self.assertEqual(OverseerStore(h.repo).get_commit_marks(), {})
        h.run()  # the reviewer approves now, but only the copy on main
        self.assertEqual(h.origin_ref(), h.head())

        h = self.rejected()
        state = h.ov.store.load_state()
        del state["commit_marks"]
        h.ov.store.save_state(state)
        git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
        anew = self.commit_as_new(h, "one.txt", "two.txt", source="main")
        self.assert_reviewed(h, "feat", anew)
        git(h.repo, "branch", "-q", "-D", "main")
        _forget(h)
        self.assertEqual(sorted(h.ov.store.get_commit_marks()), sorted({sha for record in h.ov.store.get_pending_reviews() for sha in record["commits"]}))


class TestWhatAnApprovalReleases(RewriteCase):
    def made_anew_on_main(self, h: Harness, *names: str) -> None:
        """Only these of the files that were rejected, on the branch where they were."""
        git(h.repo, "reset", "-q", "--hard", "origin/main")
        for name in names:
            _write(h, name, {"one.txt": "1\n", "two.txt": "2\n"}[name])
            self.commit_as_new(h, name)

    def test_a_part_of_it_on_the_same_branch_does_not_release_the_rest(self) -> None:
        h = self.rejected()
        rejected = h.head()
        self.made_anew_on_main(h, "one.txt")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls()), h.origin_ref()), (False, 2, h.head()))
        git(h.repo, "switch", "-q", "-c", "rest", "origin/main~")
        self.assert_reviewed(h, "rest", self.commit_as_new(h, "two.txt", source=rejected))

    def test_all_of_it_on_the_same_branch_may_be_made_anew_on_others(self) -> None:
        h = self.rejected()
        self.made_anew_on_main(h, "one.txt", "two.txt")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls()), h.origin_ref()), (False, 2, h.head()))
        git(h.repo, "switch", "-q", "-c", "again", "origin/main~2")
        self.commit_as_new(h, "one.txt", "two.txt", source="main")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))

    def test_a_part_of_it_does_not_release_the_rest(self) -> None:
        h = self.rejected()
        rejected = h.head()
        git(h.repo, "switch", "-q", "-c", "part", "origin/main")
        self.commit_as_new(h, "one.txt", source=rejected)
        git(h.repo, "branch", "-q", "-D", "main")
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref("part")), (False, h.head()))
        git(h.repo, "switch", "-q", "-c", "rest", "origin/main")
        rest = self.commit_as_new(h, "two.txt", source=rejected)
        self.assert_reviewed(h, "rest", rest)

    def test_all_of_it_made_anew_is_not_asked_about_again(self) -> None:
        for parts in ([("one.txt", "two.txt")], [("one.txt",), ("two.txt",)]):
            with self.subTest(parts=len(parts)):
                h = self.rejected()
                rejected = h.head()
                git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
                for names in parts:
                    self.commit_as_new(h, *names, source=rejected)
                git(h.repo, "branch", "-q", "-D", "main")
                h.run()
                self.assertEqual((h.ov.loop_failed, h.origin_ref("feat")), (False, h.head()))
                git(h.repo, "fetch", "-q", "origin")
                git(h.repo, "switch", "-q", "-c", "next", "origin/feat")
                _own_commit(h, "user.txt")
                h.run()
                self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))
                git(h.repo, "switch", "-q", "-c", "from-before", "origin/main")
                _own_commit(h, "other.txt")
                self.commit_as_new(h, "one.txt", "two.txt", source=rejected)
                h.run()
                self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))

    def test_what_had_more_files_than_the_record_keeps_is_not_released_by_those(self) -> None:
        with mock.patch("overseer.orchestrator.MARKED_FILES", 1):
            h = self.rejected()
        rejected, mark = h.head(), h.ov.store.get_commit_marks()[h.head()]
        self.assertEqual((len(mark["files"]), mark["partial"]), (1, True))
        kept = "one.txt" if _digest(b"one.txt", git(h.repo, "rev-parse", "HEAD:one.txt").encode()) in mark["files"] else "two.txt"
        self.made_anew_on_main(h, kept)
        _forget(h)
        self.assertEqual(git(h.repo, "rev-parse", "--verify", "-q", f"{rejected}^{{commit}}", check=False), "")
        h = h.in_worktree(h.repo)  # another process, which has read nothing of that commit
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref()), (False, h.head()))
        git(h.repo, "switch", "-q", "-c", "rest", "origin/main~")
        _write(h, "one.txt", "1\n")
        _write(h, "two.txt", "2\n")
        self.assert_reviewed(h, "rest", self.commit_as_new(h, "one.txt", "two.txt"))

    def test_going_back_to_what_was_there_before_is_not_approved_by_what_was_there_before(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n < 3:
                _write(h, "check.txt", ("strict\n", "lax\n")[n - 1])
            elif n == 3:
                _write(h, "check.txt", "strict\n")
            elif n == 4:
                _write(h, "other.txt")

        self.verdicts = [True, True, False]
        h = self.loop(turn)
        for _ in range(3):
            h.run()
        rejected = h.head()
        git(h.repo, "reset", "-q", "--hard", "origin/main")
        h.run()  # approves other.txt, on top of the commit that made the file strict for the first time
        self.assertEqual((h.origin_ref(), git(h.repo, "show", "HEAD:check.txt")), (h.head(), "lax"))
        self.commit_as_new(h, "check.txt", source=rejected)
        self.assert_reviewed(h, "main", h.head())


    def _anew_from(self, h: Harness, rejected: str, *names: str) -> None:
        """What only this commit had is reviewed on a new branch, however it gets there."""

        def taken(h: Harness) -> None:
            self.commit_as_new(h, *names, source=rejected)

        def cherry_picked(h: Harness) -> None:
            git(h.repo, "cherry-pick", rejected)

        for bring in (taken, cherry_picked):
            git(h.repo, "switch", "-q", "-c", bring.__name__, git(h.repo, "rev-parse", f"{rejected}~"))
            bring(h)
            self.assert_reviewed(h, bring.__name__, h.head())

    def test_an_amend_does_not_release_what_it_took_out(self) -> None:
        h = self.rejected()
        rejected = h.head()
        _write(h, "one.txt", "fixed\n")
        git(h.repo, "commit", "-q", "-a", "--amend", "--no-edit")
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref(), len(h.review_calls())), (False, h.head(), 2))
        h.ov._approve(_own_commit(h, "user.txt"), "refs/heads/main")  # and a later approval does not forget it
        self._anew_from(h, rejected, "one.txt")

    def test_what_an_amend_took_out_does_not_wait_any_more_once_it_was_approved_too(self) -> None:
        h = self.rejected()
        rejected = h.head()
        _write(h, "one.txt", "fixed\n")
        git(h.repo, "commit", "-q", "-a", "--amend", "--no-edit")
        h.run()
        self.commit_as_new(h, "one.txt", source=rejected)
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls()), h.origin_ref()), (False, 3, h.head()))
        git(h.repo, "switch", "-q", "-c", "next", "origin/main~2")
        self.commit_as_new(h, "one.txt", source=rejected)
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 3))

    def test_a_record_of_a_version_that_did_not_note_what_was_left(self) -> None:
        h = self.rejected()
        rejected, base = h.head(), git(h.repo, "rev-parse", "main~")
        git(h.repo, "branch", "-q", "keep")
        _write(h, "one.txt", "fixed\n")
        git(h.repo, "commit", "-q", "-a", "--amend", "--no-edit")
        other = _own_commit(h, "other.txt")
        git(h.repo, "commit", "-q", "--amend", "-m", "with another message")
        h.ov._save_records([{"ref": "", "base": base, "commits": sorted([rejected, other]), "authors": ["codex"], "exact": True}])
        h.ov._approve(h.head(), "refs/heads/main")
        self.assertEqual(sorted(record["commits"] for record in h.ov.store.get_pending_reviews()), sorted([[rejected], [other]]))

    def _without_two(self, h: Harness) -> str:
        """The user takes one of the two files out of the rejected commit. Returns that commit."""
        rejected = h.head()
        git(h.repo, "rm", "-q", "two.txt")
        git(h.repo, "commit", "-q", "--amend", "--no-edit")
        return rejected

    def _assert_not_asked_again(self, h: Harness, base: str, *names: str, source: str) -> None:
        reviews = len(h.review_calls())
        git(h.repo, "switch", "-q", "-c", "next", base)
        _own_commit(h, "next.txt")
        self.commit_as_new(h, *names, source=source)
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, reviews))

    def test_what_came_back_and_was_changed_again_before_the_approval_was_shown_too(self) -> None:
        h = self.rejected()
        base, rejected = git(h.repo, "rev-parse", "main~"), self._without_two(h)
        self.commit_as_new(h, "two.txt", source=rejected)
        _write(h, "two.txt", "3\n")
        self.commit_as_new(h, "two.txt")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))
        self._assert_not_asked_again(h, base, "two.txt", source=rejected)

    def test_two_approvals_that_cover_all_of_it_together(self) -> None:
        h = self.rejected()
        base, rejected = git(h.repo, "rev-parse", "main~"), h.head()
        git(h.repo, "branch", "-q", "keep")  # until it is gone, all of the commit goes on waiting there
        self._without_two(h)
        h.run()
        git(h.repo, "branch", "-q", "-D", "keep")
        self.commit_as_new(h, "two.txt", source=rejected)
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 3))
        self._assert_not_asked_again(h, base, "one.txt", source=rejected)

    def test_what_was_approved_of_it_does_not_wait_again_when_the_file_changes(self) -> None:
        h = self.rejected()
        base, rejected = git(h.repo, "rev-parse", "main~"), self._without_two(h)
        h.run()
        _write(h, "one.txt", "changed\n")
        h.ov._approve(self.commit_as_new(h, "one.txt"), "refs/heads/main")
        self._assert_not_asked_again(h, base, "one.txt", source=rejected)

    def test_what_was_left_of_it_and_approved_on_another_branch(self) -> None:
        for gone in (True, False):
            with self.subTest(the_first_branch_is_gone=gone):
                h = self.rejected()
                base, rejected = git(h.repo, "rev-parse", "main~"), self._without_two(h)
                h.run()
                for name in ("waits", "approved"):
                    git(h.repo, "switch", "-q", "-c", name, base)
                    _own_commit(h, f"{name}.txt")
                    self.commit_as_new(h, "two.txt", source=rejected)
                git(h.repo, "branch", "-q", "-D", "main", *(["waits"] if gone else []))
                h.run()
                self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 3))
                if gone:
                    self._assert_not_asked_again(h, base, "two.txt", source=rejected)
                else:  # there may be a fix on the one that is not on the other
                    git(h.repo, "switch", "-q", "waits")
                    self.assert_reviewed(h, "waits", h.head())

    def test_two_commits_of_the_same_second_are_not_one(self) -> None:
        def turn(h: Harness, n: int) -> None:
            for name in ("one.txt", "two.txt") if n == 1 else ():
                _write(h, name, f"{name}\n")
                git(h.repo, "add", name)
                git(h.repo, "commit", "-q", "--date", "2001-01-01T00:00:00Z", "-m", name)

        self.verdicts = [False]
        h = self.loop(turn)
        h.run()
        second = h.head()
        git(h.repo, "reset", "-q", "--hard", "HEAD~")
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref()), (False, h.head()))
        self._anew_from(h, second, "two.txt")

    def test_what_others_published_and_took_back_is_not_approved_by_that(self) -> None:
        for more_waits in (False, True):
            with self.subTest(more_waits=more_waits):
                self._published_and_taken_back(more_waits=more_waits)

    def _published_and_taken_back(self, *, more_waits: bool) -> None:
        def turn(h: Harness, n: int) -> None:
            if n < 3:
                _write(h, ("check.txt", "other.txt")[n - 1], "lax\n")

        self.verdicts = [False, False] if more_waits else [False]
        h = self.loop(turn)
        _write(h, "check.txt", "strict\n")
        self.commit_as_new(h, "check.txt")
        git(h.repo, "push", "-q", "origin", "main")
        h.run()
        rejected = h.head()
        git(h.repo, "reset", "-q", "--hard", "origin/main")
        if more_waits:
            h.run()
            self.assertTrue(h.ov.loop_failed)
        for text in ("lax\n", "strict\n"):
            _write(h, "check.txt", text)
            self.commit_as_new(h, "check.txt")
        git(h.repo, "push", "-q", "origin", "main")
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref(), git(h.repo, "show", "HEAD:check.txt")), (False, h.head(), "strict"))
        self.commit_as_new(h, "check.txt", source=rejected)
        self.assert_reviewed(h, "main", h.head())

    def test_what_others_merged_into_another_branch_is_reviewed_once(self) -> None:
        for squash in (True, False):
            for gone in (True, False):
                with self.subTest(squash=squash, the_branch_is_gone=gone):
                    h = self.rejected()
                    git(h.repo, "push", "-q", "origin", "main~:refs/heads/develop", "main:refs/heads/feat")
                    git(h.repo, "branch", "-q", "-m", "main", "feat")
                    git(h.repo, "fetch", "-q", "origin")
                    git(h.repo, "remote", "set-head", "origin", "main")
                    git(h.repo, "switch", "-q", "-c", "develop", "origin/develop")
                    git(h.repo, "merge", "-q", *(["--squash"] if squash else ["--no-ff", "--no-edit"]), "feat")
                    if squash:
                        git(h.repo, "commit", "-q", "-m", "pull request")
                    git(h.repo, "push", "-q", "origin", "develop")
                    merged = h.head()
                    git(h.repo, "switch", "-q", "-c", "next0", "origin/develop")
                    git(h.repo, "branch", "-q", "-D", "develop", *(["feat"] if gone else []))
                    _own_commit(h, "user0.txt")
                    self.assert_reviewed(h, "next0", merged, h.head())
                    h.run()
                    self.assertEqual((h.ov.loop_failed, h.origin_ref("next0")), (False, h.head()))
                    h.ov._approve(_own_commit(h, "later.txt"), "refs/heads/next0")  # which does not forget it
                    reviews = len(h.review_calls())
                    git(h.repo, "switch", "-q", "-c", "next1", "origin/develop")
                    _own_commit(h, "user1.txt")
                    h.run()
                    self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, reviews))
                    if not gone:  # there it was not approved
                        git(h.repo, "switch", "-q", "feat")
                        self.assertNotEqual(h.ov._unapproved_commits(h.head()), "")


class TestWhatTellsACommit(RewriteCase):
    def test_a_submodule_that_git_is_told_to_ignore(self) -> None:
        h = self.loop(lambda _h, _n: None)
        sub = h.repo / "sub"
        git(h.repo, "init", "-q", str(sub))
        for key, value in (("user.name", "Test"), ("user.email", "test@example.com")):
            git(sub, "config", key, value)
        for _ in range(2):
            git(sub, "commit", "-q", "--allow-empty", "-m", "in the submodule")
            git(h.repo, "add", "sub")
            git(h.repo, "commit", "-q", "-m", "submodule")
        git(h.repo, "config", "submodule.sub.ignore", "all")
        _write(h, ".gitmodules", '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = all\n')
        head = h.head()
        self.assertEqual(h.ov._marks([head])[head].files, {_digest(b"sub", git(sub, "rev-parse", "HEAD").encode())})
        self.assertEqual(h.ov._changed_paths(f"{head}~", head), {"sub"})
        self.assertEqual(h.ov._changed_by({head}, git(h.repo, "rev-parse", "HEAD~")), {"sub"})

    def test_its_files_with_their_new_content(self) -> None:
        h = self.loop(lambda _h, _n: None)
        run = h.repo / "run.sh"
        _write(h, "a.txt", "1\n")
        _write(h, "gone.txt", "1\n")
        _write(h, "run.sh", "1\n")
        self.commit_as_new(h, "a.txt", "gone.txt", "run.sh")
        base = h.head()

        def digest(name: bytes, rev: str = "HEAD") -> str:
            return _digest(name, git(h.repo, "rev-parse", f"{rev}:{os.fsdecode(name)}").encode())

        def mark(rev: str = "HEAD") -> Mark:
            sha = git(h.repo, "rev-parse", rev)
            return h.ov._marks([sha])[sha]

        name = "with\nline and spaces.txt"
        _write(h, name, "2\n")
        _write(h, "empty.txt", "")
        run.chmod(0o755)
        (h.repo / "gone.txt").unlink()
        self.commit_as_new(h, name, "empty.txt", "run.sh", "gone.txt")
        self.assertEqual(mark().files, {digest(name.encode()), _digest(b"run.sh", b"100755"), _digest(b"gone.txt", b"0" * 40)})

        git(h.repo, "switch", "-q", "-c", "side", base)
        _write(h, "a.txt", "side\n")
        _own_commit(h, "side.txt")
        self.commit_as_new(h, "a.txt")
        git(h.repo, "switch", "-q", "main")
        _write(h, "a.txt", "main\n")
        self.commit_as_new(h, "a.txt")
        git(h.repo, "merge", "-q", "side", check=False)
        _write(h, "a.txt", "resolved\n")
        merge = self.commit_as_new(h, "a.txt")
        self.assertEqual(len(git(h.repo, "rev-list", "--parents", "-n1", merge).split()), 3)
        self.assertEqual(mark().files, {digest(b"a.txt")})  # not side.txt, which a parent has

        root = git(h.repo, "rev-list", "--max-parents=0", "HEAD")
        self.assertEqual(mark(root).files, {digest(b"README.md", root)})
        self.assertNotEqual(mark(root).by, mark().by)

    def test_a_conflict_resolved_by_an_agent_and_taken_without_the_merge(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                git(h.repo, "merge", "-q", "side", check=False)
                _write(h, "a.txt", "resolved\n")
                self.commit_as_new(h, "a.txt")

        self.verdicts = [False]
        h = self.loop(turn)
        git(h.repo, "switch", "-q", "-c", "side")
        _write(h, "a.txt", "side\n")
        self.commit_as_new(h, "a.txt")
        git(h.repo, "push", "-q", "-u", "origin", "side")
        git(h.repo, "switch", "-q", "main")
        _write(h, "a.txt", "main\n")
        self.commit_as_new(h, "a.txt")
        git(h.repo, "push", "-q", "origin", "main")
        h.run()
        merge = h.head()
        git(h.repo, "switch", "-q", "-c", "feat", "origin/main")
        self.assert_reviewed(h, "feat", self.commit_as_new(h, "a.txt", source=merge))


class TestOtherWorktrees(RewriteCase):
    """Each has an Overseer with records of its own, and reads those of the others."""

    def add(self, h: Harness, name: str, *args: str) -> Harness:
        git(h.repo, "worktree", "add", "-q", str(h.root / name), *args)
        return h.in_worktree(h.root / name)

    def test_what_was_rejected_in_one_is_reviewed_in_the_other(self) -> None:
        def as_it_is(h: Harness) -> Harness:
            return self.add(h, "wt", "-b", "feat", "main")

        def made_anew(h: Harness) -> Harness:
            linked = self.add(h, "wt", "-b", "feat", "origin/main")
            self.commit_as_new(linked, "one.txt", "two.txt", source="main")
            return linked

        for bring in (as_it_is, made_anew):
            with self.subTest(bring.__name__):
                h = self.rejected()
                linked = bring(h)
                self.assertEqual(linked.ov._unapproved_authors(), ["codex"])
                self.assert_reviewed(linked, "feat", linked.head())
                self.verdicts = [True]
                linked.run()
                self.assertEqual((linked.ov.loop_failed, linked.origin_ref("feat")), (False, linked.head()))
                self.assertEqual("neither Overseer nor an agent" in linked.notices(), bring is made_anew)
                linked.run()  # and it is not asked again
                self.assertEqual(len(linked.review_calls()), 2)
                self.assert_reviewed(h, "main", h.head())  # where it was rejected, only an approval there counts

    def test_what_was_approved_in_one_is_not_reviewed_in_the_other(self) -> None:
        for elsewhere in (False, True):
            with self.subTest(also_on_a_branch_without_the_fix=elsewhere):
                h = self.rejected(auto_push=False)
                if elsewhere:
                    git(h.repo, "branch", "-q", "copy")
                _own_commit(h, "fix.txt")
                h.run()
                self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 2))
                self.assertEqual(bool(h.ov.store.get_pending_reviews()), elsewhere)
                linked = self.add(h, "wt", "-b", "feat", "main")
                _own_commit(linked, "user.txt")
                linked.run()
                self.assertEqual((linked.ov.loop_failed, linked.review_calls()), (False, []))

    def test_its_branch_is_approved_in_another_only_once(self) -> None:
        both = self._rejected_in_a_worktree()
        main = both["main"]
        git(both["linked"].repo, "switch", "-q", "--detach")
        git(main.repo, "switch", "-q", "feat")
        main.run()
        self.assertEqual((main.ov.loop_failed, len(main.review_calls()), main.origin_ref("feat")), (False, 1, main.head()))
        _own_commit(main, "user.txt")
        main.run()
        self.assertEqual((main.ov.loop_failed, len(main.review_calls())), (False, 1))

    def test_a_branch_without_any_of_it_is_left_alone(self) -> None:
        h = self.rejected()
        linked = self.add(h, "wt", "-b", "feat", "origin/main")
        _own_commit(linked, "user.txt")
        linked.run()
        self.assertEqual((linked.ov.loop_failed, linked.review_calls()), (False, []))

    def test_the_detached_head_of_one_is_not_that_of_the_other(self) -> None:
        h = self.loop(lambda h, n: _write(h, "one.txt"))
        linked = self.add(h, "wt", "--detach")
        self.verdicts = [False]
        linked.run()
        self.assertTrue(linked.ov._unapproved_commits(linked.head()))
        git(h.repo, "checkout", "-q", "--detach")
        _own_commit(h, "user.txt")
        self.assertEqual(h.ov._unapproved_commits(h.head()), "")

    def _rejected_in_a_worktree(self) -> Dict[str, Harness]:
        """On its branch `feat`; the main one has nothing that waits."""

        def turn(h: Harness, _n: int) -> None:
            if not h.calls[:-1]:
                _write(h, "one.txt", "1\n")
                _write(h, "two.txt", "2\n")

        main = self.loop(turn)
        linked = self.add(main, "wt", "-b", "feat")
        self.verdicts = [False]
        linked.run()
        self.assertTrue(linked.ov.loop_failed)
        main.calls.append(("nobody", "implement"))
        return {"main": main, "linked": linked}

    def test_what_a_removed_one_left_waiting_is_taken_over(self) -> None:
        both = self._rejected_in_a_worktree()
        main = both["main"]
        self.assertEqual([path.name for path in _shared(main)], ["worktree-wt.json"])
        git(main.repo, "worktree", "remove", "--force", str(both["linked"].repo))
        main.run()  # on main, where none of it is
        self.assertEqual((main.ov.loop_failed, main.review_calls()), (False, []))
        self.assertEqual([path.name for path in _shared(main)], ["main.json"])
        git(main.repo, "switch", "-q", "feat")
        self.assert_reviewed(main, "feat", main.head())
        self.assertNotIn("neither Overseer nor an agent", main.notices())

    def _killed_in_a_worktree(self, turn: Callable[[Harness], None]) -> Dict[str, Harness]:
        """Overseer ended in the middle of the first turn there, on `feat`: nobody recorded what the agent did."""

        def once(h: Harness, n: int) -> None:
            if n == 1:
                turn(h)

        main = self.loop(once)
        linked = self.add(main, "wt", "-b", "feat")
        with mock.patch.object(linked.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            linked.run()
        self.assertEqual(linked.ov.store.get_pending_reviews(), [])
        return {"main": main, "linked": linked}

    def test_what_a_turn_that_did_not_end_committed_waits_in_the_others(self) -> None:
        def merged(h: Harness, _wt: str) -> str:
            git(h.repo, "merge", "-q", "--no-edit", "feat")
            return "main"

        def pushed_and_merged(h: Harness, wt: str) -> str:
            git(h.repo, "push", "-q", "origin", "feat")  # a backup is no approval
            return merged(h, wt)

        def cherry_picked(h: Harness, _wt: str) -> str:
            _own_commit(h, "user.txt")
            git(h.repo, "cherry-pick", "feat")
            return "main"

        def switched(h: Harness, wt: str) -> str:
            git(wt, "switch", "-q", "--detach")  # type: ignore[arg-type]
            git(h.repo, "switch", "-q", "feat")
            return "feat"

        def removed(h: Harness, wt: str) -> str:
            git(h.repo, "worktree", "remove", "--force", wt)
            git(h.repo, "switch", "-q", "feat")
            return "feat"

        def merged_and_all_of_it_removed(h: Harness, wt: str) -> str:
            _own_commit(h, "user.txt")
            git(h.repo, "merge", "-q", "--squash", "feat")
            git(h.repo, "commit", "-q", "-m", "squashed")
            git(h.repo, "worktree", "remove", "--force", wt)
            git(h.repo, "branch", "-q", "-D", "feat")
            return "main"

        for bring in (merged, pushed_and_merged, cherry_picked, switched, removed, merged_and_all_of_it_removed):
            with self.subTest(bring.__name__):
                both = self._killed_in_a_worktree(lambda h: _own_commit(h, "agent.txt") and None)
                main = both["main"]
                self.assertEqual(json.loads(_shared(main)[0].read_text(encoding="utf-8"))["open_turn"]["tree"], None)
                ref = bring(main, str(both["linked"].repo))
                self.assert_reviewed(main, ref, main.head())
                self.assertEqual(main.ov._unapproved_authors(), ["codex"])
                self.assertEqual("that turn has not ended" in main.notices(), bring in (merged, pushed_and_merged, switched))
                main.run()  # approved now, and what is told of the push knows who made it
                self.assertEqual((main.ov.loop_failed, main.origin_ref(ref)), (False, main.head()))
                self.assertEqual("neither Overseer nor an agent" in main.notices(), bring is cherry_picked, main.notices()[-600:])

    def test_a_turn_that_still_runs_is_no_other_case(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _own_commit(h, "agent.txt")
                git(main.repo, "merge", "-q", "--no-edit", "feat")
                self.assert_reviewed(main, "main", h.head())

        main = self.loop(turn)
        linked = self.add(main, "wt", "-b", "feat")
        linked.run()
        self.assertEqual(len(main.review_calls()), 1)

    def test_what_another_overseer_makes_during_a_turn_is_not_of_that_turn(self) -> None:
        other: List[Harness] = []

        def turn(h: Harness, n: int) -> None:
            if n == 1:
                other.append(self.add(main, "other", "-b", "other"))
                other[0].ov.session.set_pinned_provider("antigravity")
                other[0].run()
                git(h.repo, "switch", "-q", "-c", "own", "other")
                _own_commit(h, "on-top.txt")
                git(h.repo, "switch", "-q", "feat")
            else:
                _write(h, "by-the-other.txt")

        main = self.loop(turn, auto_push=False)
        linked = self.add(main, "wt", "-b", "feat")
        linked.run()
        self.assertEqual([name for name, _ in other[0].review_calls()], ["codex"], other[0].notices())
        self.assertFalse(other[0].ov.loop_failed)
        own = git(main.repo, "rev-parse", "own")
        self.assertEqual([(record["ref"], record["commits"]) for record in linked.ov.store.get_pending_reviews()], [("refs/heads/own", [own])])

    def test_nor_when_the_worktree_of_that_turn_is_removed(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 2:
                _write(h, "by-the-other.txt")

        main = self.loop(turn, auto_push=False)
        linked = self.add(main, "wt", "-b", "feat")
        with mock.patch.object(linked.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            linked.run()
        other = self.add(main, "other", "-b", "other")
        other.run()
        self.assertEqual(len(other.ov.store.get_agent_commits()), 1)
        git(main.repo, "worktree", "remove", "--force", str(linked.repo))
        main.run()
        self.assertEqual(main.ov.store.get_pending_reviews(), [])

    def test_a_turn_that_git_did_not_tell_about_stays_where_it_began(self) -> None:
        main = self.loop(lambda _h, _n: None)
        linked = self.add(main, "wt", "-b", "theirs")
        first = main.ov._new_turn(["codex"])
        main.ov.store.set_open_turn(first)
        git(main.repo, "worktree", "remove", "--force", str(linked.repo))
        git(main.repo, "switch", "-q", "-c", "later")
        _own_commit(main, "user.txt")
        self.assertEqual(first["elsewhere"], ["refs/heads/theirs"])
        self.assertEqual(main.ov._new_turn(["codex"]), first)

    def test_what_was_there_before_the_turn_is_not_of_it(self) -> None:
        main = self.loop(lambda _h, _n: None)
        _own_commit(main, "user.txt")
        linked = self.add(main, "wt", "-b", "feat", "origin/main")
        with mock.patch.object(linked.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            linked.run()
        git(main.repo, "switch", "-q", "-c", "later")
        main.run()
        self.assertEqual((main.ov.loop_failed, main.review_calls()), (False, []))

    def test_what_the_user_commits_after_it_where_that_turn_was_not(self) -> None:
        for args in (["-b", "feat"], ["--detach"]):
            with self.subTest(args):
                main = self.loop(lambda _h, _n: None)
                linked = self.add(main, "wt", *args)
                with mock.patch.object(linked.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    linked.run()
                _own_commit(main, "user.txt")
                main.run()
                self.assertEqual((main.ov.loop_failed, main.review_calls()), (False, []))

    def test_a_turn_that_an_older_version_left_open(self) -> None:
        main = self.loop(lambda _h, _n: None)
        linked = self.add(main, "wt", "-b", "theirs")
        with mock.patch.object(main.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            main.run()
        turn = main.ov.store.get_open_turn() or {}
        self.assertEqual(turn.pop("elsewhere"), ["refs/heads/theirs"])
        turn["branches"]["refs/heads/theirs"] = ""  # all that it said of a branch that another worktree had
        main.ov.store.set_open_turn(turn)
        _own_commit(linked, "user.txt")
        main.run()
        self.assertEqual((main.ov.loop_failed, main.ov.store.get_pending_reviews()), (False, []))

    def test_what_an_agent_commits_in_a_worktree_that_it_makes(self) -> None:
        for pushed in (False, True):

            def turn(h: Harness, n: int, pushed: bool = pushed) -> None:
                if n == 1:
                    side = self.add(h, "side", "-b", "side")
                    _own_commit(side, "agent.txt")
                    if pushed:  # as for a pull request
                        git(side.repo, "push", "-q", "origin", "side")

            with self.subTest(pushed=pushed):
                h = self.loop(turn)
                h.run()
                git(h.repo, "merge", "-q", "--no-edit", "side")
                self.assert_reviewed(h, "main", h.head())

    def test_what_others_published_during_the_turn_is_not_of_it(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n > 1:
                return
            for branch, who in (("theirs", "colleague@example.com"), ("trunk", "test@example.com")):
                git(h.repo, "switch", "-q", "-c", branch, "origin/main")
                _write(h, f"{branch}.txt")
                git(h.repo, "add", "-A")
                git(h.repo, "-c", f"user.email={who}", "commit", "-q", "-m", branch)
                git(h.repo, "push", "-q", "origin", branch)
            git(h.repo, "switch", "-q", "main")
            git(h.repo, "remote", "set-head", "origin", "trunk")

        h = self.loop(turn)
        h.run()
        self.assertEqual((h.ov.loop_failed, h.ov.store.get_pending_reviews()), (False, []))

    def test_a_lost_file_is_no_loss_while_the_worktree_is_there(self) -> None:
        for damage in (pathlib.Path.unlink, lambda path: path.write_text("{", encoding="utf-8")):
            both = self._rejected_in_a_worktree()
            main = both["main"]
            damage(main.repo / ".git" / SHARED_DIR_NAME / "worktree-wt.json")
            main.run()
            self.assertEqual((main.ov.loop_failed, main.review_calls()), (False, []))
            git(main.repo, "merge", "-q", "--squash", "feat")
            git(main.repo, "commit", "-q", "-m", "squashed")
            self.assert_reviewed(main, "main", main.head())

    def test_a_branch_used_in_two_of_them_in_turn(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n < 4:
                _write(h, f"f{n}.txt")

        main = self.loop(turn, auto_push=False)
        linked = self.add(main, "wt", "-b", "feat")
        self.verdicts = [False, True, False]
        linked.run()
        git(linked.repo, "switch", "-q", "--detach")
        git(main.repo, "switch", "-q", "feat")
        main.run()  # approves both there, which leaves the record of the other one as it was
        git(main.repo, "switch", "-q", "--detach")
        git(linked.repo, "switch", "-q", "feat")
        linked.run()
        self.assertEqual((main.ov.loop_failed, linked.ov.loop_failed, self.verdicts), (False, True, []))
        _write(linked, "f3.txt", "other content\n")
        git(linked.repo, "commit", "-q", "-a", "--amend", "--reset-author", "--no-edit")
        git(linked.repo, "switch", "-q", "--detach")
        git(main.repo, "switch", "-q", "feat")
        self.assert_reviewed(main, "feat", main.head())
        main.run()
        self.assertFalse(main.ov.loop_failed)
        _own_commit(main, "user.txt")
        self.assertEqual(main.ov._unapproved_commits(main.head()), "")

    def test_the_questions_to_git_do_not_grow_with_what_was_approved(self) -> None:
        h = self.rejected()
        asked: List[int] = []
        for heads in (1, 30):
            shas = [_own_commit(h, f"user{heads}-{n}.txt") for n in range(heads)]
            h.ov.store.set_approved_heads({f"refs/heads/b{n}": sha for n, sha in enumerate(shas)})
            with mock.patch.object(h.ov, "_git_bytes", side_effect=h.ov._git_bytes) as calls:
                h.ov._pending_records(h.head(), "refs/heads/main")
            asked.append(calls.call_count)
        self.assertEqual(asked[0], asked[1])

    def test_a_new_one_of_the_same_name_goes_on_with_what_waited(self) -> None:
        main = self._rejected_in_a_worktree()["main"]
        git(main.repo, "worktree", "remove", "--force", str(main.root / "wt"))
        linked = self.add(main, "wt", "-b", "again", "feat")
        self.assertEqual(linked.ov._unapproved_authors(), ["codex"])
        self.assert_reviewed(linked, "again", linked.head())

    def test_a_new_one_of_the_same_name_is_not_where_a_turn_was(self) -> None:
        """Overseer was killed in the one before: only what was committed since is of that turn, wherever it is now."""
        main = self.loop(lambda h, n: _own_commit(h, "agent.txt") and None if n == 1 else None)
        git(main.repo, "switch", "-q", "-c", "mine")
        _own_commit(main, "mine.txt")
        git(main.repo, "switch", "-q", "main")
        killed = self.add(main, "wt", "-b", "feat")
        with mock.patch.object(killed.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            killed.run()
        _own_commit(main, "user.txt")
        git(main.repo, "merge", "-q", "--squash", "feat")
        git(main.repo, "commit", "-q", "-m", "squashed")
        git(main.repo, "worktree", "remove", "--force", str(killed.repo))
        git(main.repo, "branch", "-q", "-D", "feat")
        linked = self.add(main, "wt", "mine")
        linked.run()
        self.assertEqual((linked.ov.loop_failed, linked.review_calls(), linked.ov.store.get_open_turn()), (False, [], None))
        self.assert_reviewed(main, "main", main.head())
        self.assertEqual(main.ov._unapproved_authors(), ["codex"])
        self.assertNotIn("neither Overseer nor an agent", main.notices())

    def test_the_detached_head_of_one_that_lost_its_records(self) -> None:
        main = self.loop(lambda h, n: _own_commit(h, "agent.txt") and None if n == 1 else None)
        linked = self.add(main, "wt", "--detach")
        with mock.patch.object(linked.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            linked.run()
        shutil.rmtree(linked.repo / ".overseer")
        (main.repo / ".git" / "worktrees" / "wt" / GATE_COPY_NAME).unlink()
        again = linked.in_worktree(linked.repo)
        again.run()
        self.assertEqual(self.in_range(again, self.ranges(again)[0]), [again.head()])

    def test_what_the_user_commits_in_another_during_a_turn_is_not_of_it(self) -> None:
        """On a branch that nobody had checked out when it began. What the agent made stays its own there."""

        def of_the_user(main: Harness) -> None:
            git(main.repo, "switch", "-q", "-c", "hotfix")
            _own_commit(main, "user.txt")
            git(main.repo, "commit", "-q", "--amend", "-m", "reworded")
            git(main.repo, "revert", "--no-edit", "HEAD")
            git(main.repo, "merge", "-q", "--no-ff", "--no-edit", "topic")

        def of_the_agent(main: Harness) -> None:
            git(main.repo, "switch", "-q", "side")

        def on_top(main: Harness) -> None:
            of_the_agent(main)
            _own_commit(main, "user.txt")

        def amended(main: Harness) -> None:
            of_the_agent(main)
            git(main.repo, "commit", "-q", "--amend", "-m", "reworded")

        def moved(main: Harness) -> None:
            git(main.repo, "switch", "-q", "-c", "hotfix")
            git(main.repo, "merge", "-q", "side")
            git(main.repo, "branch", "-q", "-D", "side")

        def rebased(main: Harness) -> None:
            of_the_agent(main)
            git(main.repo, "rebase", "-q", "topic")

        for user, held in {of_the_user: [], of_the_agent: ["side"], on_top: ["side"], amended: ["side"], moved: ["hotfix"], rebased: ["side"]}.items():

            def turn(h: Harness, n: int, user: Callable[[Harness], None] = user) -> None:
                if user is not of_the_user:
                    git(h.repo, "switch", "-q", "-c", "side")
                    _own_commit(h, "agent.txt")
                    git(h.repo, "switch", "-q", "feat")
                user(main)

            with self.subTest(user.__name__):
                main = self.loop(turn, auto_push=False)
                git(main.repo, "switch", "-q", "-c", "topic")
                _own_commit(main, "topic.txt")
                git(main.repo, "switch", "-q", "main")
                linked = self.add(main, "wt", "-b", "feat")
                linked.run()
                records = {record["ref"][len("refs/heads/") :]: record["commits"] for record in linked.ov.store.get_pending_reviews()}
                self.assertEqual(sorted(records), held)
                if held:
                    agents = git(main.repo, "log", "--format=%H", held[0], "--", "agent.txt")
                    self.assertIn(agents, records[held[0]])

    def test_what_an_agent_commits_on_another_branch_after_a_kill_elsewhere_is_its_own(self) -> None:
        """The turn that did not end may have made it too, as far as anybody can tell: neither reviews it."""

        def turn(h: Harness, n: int) -> None:
            if n == 2:
                _own_commit(self.add(h, "side", "-b", "side"), "agent.txt")

        main = self.loop(turn, claude_5h=10.0)
        linked = self.add(main, "wt", "-b", "feat")
        linked.ov.session.set_pinned_provider("codex")
        with mock.patch.object(linked.ov, "_track_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            linked.run()
        main.ov.session.set_pinned_provider("claude")
        main.run()
        self.assertEqual([(record["ref"], record["authors"]) for record in main.ov.store.get_pending_reviews()], [("refs/heads/side", ["claude", "codex"])])

    def test_one_that_was_deleted_by_hand_is_as_good_as_removed(self) -> None:
        for locked in (False, True):  # as on a disk that is not there now
            with self.subTest(locked=locked):
                both = self._killed_in_a_worktree(lambda _h: None)
                main = both["main"]
                if locked:
                    git(main.repo, "worktree", "lock", str(both["linked"].repo))
                shutil.rmtree(both["linked"].repo)
                main.run()
                self.assertEqual("worktree-wt.json" in [path.name for path in _shared(main)], locked)
                git(main.repo, "switch", "-q", "-c", "later")
                _own_commit(main, "user.txt")
                main.run()
                self.assertEqual((main.ov.loop_failed, len(main.review_calls())), (False, int(locked)))

    def test_when_the_record_of_one_cannot_be_read_all_that_is_not_published_is_reviewed(self) -> None:
        for content in (b"{ truncated", b"\xff\xfe", b"[]", b'{"pending_reviews": 3}'):
            with self.subTest(content):
                main = self._rejected_in_a_worktree()["main"]
                for path in (_shared(main)[0], main.repo / ".git" / "worktrees" / "wt" / GATE_COPY_NAME):
                    path.write_bytes(content)
                user = _own_commit(main, "user.txt")
                self.assert_reviewed(main, "main", user)
                share = main.repo / ".git" / SHARED_DIR_NAME / "worktree-wt.json"  # the doubt was taken over
                self.assertEqual(json.loads(share.read_text(encoding="utf-8")), {"agent_commits": []})
                self.verdicts = [True]
                main.run()
                self.assertEqual(main.origin_ref(), main.head())

    def test_when_it_breaks_during_a_turn_nothing_is_pushed(self) -> None:
        both = self._rejected_in_a_worktree()
        main = both["main"]
        paths = (_shared(main)[0], main.repo / ".git" / "worktrees" / "wt" / GATE_COPY_NAME)

        def turn(h: Harness, _provider: str, role: str, _prompt: str, out: pathlib.Path) -> object:
            for path in paths:
                path.write_text("{", encoding="utf-8")
            _write(h, "more.txt")
            return main.behaviour(h, "codex", role, "", out)

        before = main.origin_ref()
        main.new_overseer(turn, **main.config)  # type: ignore[arg-type]
        main.run()
        self.assertTrue(main.ov.loop_failed)
        self.assertEqual(main.origin_ref(), before)
        self.assertIn("another worktree", main.notices())

    def test_what_an_agent_does_to_the_record_is_undone(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _write(h, "one.txt", "1\n")
            else:
                shutil.rmtree(h.repo / ".git" / SHARED_DIR_NAME)

        self.verdicts = [False]
        h = self.loop(turn)
        h.run()
        before = _shared(h)[0].read_text(encoding="utf-8")
        h.ov.ask("Tidy up", role="implement")
        self.assertEqual([path.read_text(encoding="utf-8") for path in _shared(h)], [before])
        self.assertIn("were deleted or changed during the turn: put back", h.notices())

    def test_the_file_goes_when_nothing_waits(self) -> None:
        h = self.rejected()
        self.assertEqual(sorted(json.loads(_shared(h)[0].read_text(encoding="utf-8"))), ["agent_commits", "commit_marks", "pending_reviews"])
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref()), (False, h.head()))
        h.run()
        self.assertEqual(_shared(h), [])
