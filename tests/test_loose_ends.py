"""What the gate has to notice at its edges: a fix that is only on top, a file under another name, a record that is
gone; and what a plain prompt leaves for the user to finish."""

from __future__ import annotations

import json
import os
import shutil
from typing import Callable, List
from unittest import mock

from overseer.orchestrator import HASH_LIMIT_BYTES, GitDidNotAnswer, Overseer, command_meant
from overseer.state import GATE_COPY_NAME, SHARED_DIR_NAME
from tests.helpers import CliCase, Harness, git
from tests.test_gate_rewrites import RewriteCase, _forget
from tests.test_pending_review import _own_commit, _write

REPLY = "Done.\nSuggested commit: feat: x\n"


class TestFixOnTopOfWhatIsPublished(RewriteCase):
    def test_the_published_commit_is_not_approved_by_itself(self) -> None:
        def turn(h: Harness, n: int) -> None:
            _write(h, "check.txt" if n < 3 else f"{n}.txt", ("bad\n", "good\n", "x\n")[min(n, 3) - 1])

        self.verdicts = [False]
        h = self.loop(turn)
        git(h.repo, "push", "-q", "origin", "main:develop")
        git(h.repo, "remote", "set-head", "origin", "main")
        git(h.repo, "switch", "-q", "-c", "feat")
        h.run()
        git(h.repo, "switch", "-q", "--no-track", "-c", "next", "origin/develop")
        git(h.repo, "merge", "-q", "--squash", "feat")
        git(h.repo, "commit", "-q", "-m", "pull request")
        git(h.repo, "push", "-q", "origin", "next:develop")
        squashed = h.head()
        h.run()  # fixes it with another commit, and that is approved
        self.assertEqual((h.ov.loop_failed, git(h.repo, "show", "HEAD:check.txt")), (False, "good"))
        git(h.repo, "switch", "-q", "main")
        git(h.repo, "merge", "-q", "--no-ff", "--no-edit", "origin/develop")
        self.assert_reviewed(h, "main", squashed)

    def test_nothing_is_saved_when_git_does_not_tell_what_differs(self) -> None:
        h = self.rejected()
        before, real = h.ov.store.get_pending_reviews(), h.ov._git_bytes

        def silent(*args: str, **kwargs: object) -> object:
            proc = real(*args, **kwargs)  # type: ignore[arg-type]
            if args[0] == "diff-tree" and "--stdin" not in args:
                proc.returncode, proc.stdout = 128, b""
            return proc

        with mock.patch.object(h.ov, "_git_bytes", silent), self.assertRaises(GitDidNotAnswer):
            h.ov._approve(h.head(), "refs/heads/main")
        self.assertEqual(h.ov.store.get_pending_reviews(), before)

    def test_when_git_has_lost_what_the_rejected_commit_was_made_on(self) -> None:
        self.verdicts = [True, False]
        h = self.loop(lambda h, n: _write(h, f"{n}.txt"))
        git(h.repo, "switch", "-q", "-c", "feat")
        h.run()
        h.run()
        self.assertTrue(h.ov.loop_failed)
        git(h.repo, "commit-graph", "write", "--reachable")  # which goes on listing it, as after git's own maintenance
        git(h.repo, "switch", "-q", "main")
        git(h.repo, "branch", "-q", "-D", "feat")
        git(h.repo, "push", "-q", "origin", "--delete", "feat")
        git(h.repo, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
        git(h.repo, "prune", "--expire=now")
        h.run()
        self.assertEqual((h.ov.loop_failed, h.origin_ref()), (False, h.head()), h.notices())
        _write(h, "2.txt")
        self.assert_reviewed(h, "main", self.commit_as_new(h, "2.txt"))

    def test_all_that_an_amend_took_out_is_remembered(self) -> None:
        h = self.rejected()
        rejected = h.head()
        for name in ("one.txt", "two.txt"):
            _write(h, name, "fixed\n")
        git(h.repo, "commit", "-q", "-a", "--amend", "--no-edit")
        with mock.patch("overseer.orchestrator.MARKED_FILES", 1):
            h.run()
        self.assertFalse(h.ov.loop_failed)
        for name in ("one.txt", "two.txt"):
            git(h.repo, "switch", "-q", "-c", name[:3], "origin/main~")
            self.assert_reviewed(h, name[:3], self.commit_as_new(h, name, source=rejected))


class TestDefaultBranch(RewriteCase):
    def test_what_people_merged_there_does_not_wait_on_its_own_branch(self) -> None:
        self.verdicts = [False]
        h = self.loop(lambda h, n: _write(h, "one.txt") if n == 1 else None)
        git(h.repo, "remote", "set-head", "origin", "main")
        git(h.repo, "switch", "-q", "-c", "feat")
        h.run()
        self.assertTrue(h.ov.loop_failed)
        git(h.repo, "push", "-q", "origin", "feat:main")
        git(h.repo, "fetch", "-q", "origin")
        _own_commit(h, "user.txt")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.review_calls())), (False, 1), h.notices())
        self.assertNotIn("not in the history of this branch", h.notices())
        self.assertEqual(h.ov.store.get_pending_reviews(), [])

    def test_to_merge_it_does_not_undo_an_approval(self) -> None:
        """A branch that was made before it still has the rejected commit, so the record of it stays."""
        self.verdicts = [False]
        h = self.loop(lambda h, n: _write(h, f"{n}.txt"))
        git(h.repo, "remote", "set-head", "origin", "main")
        git(h.repo, "switch", "-q", "-c", "feat")
        h.run()
        rejected = h.head()
        git(h.repo, "branch", "other")
        h.run()
        self.assertIn(rejected, self.in_range(h, self.ranges(h)[-1]))
        git(h.repo, "switch", "-q", "--detach", "origin/main")
        _own_commit(h, "theirs.txt")
        git(h.repo, "push", "-q", "origin", "HEAD:main")
        git(h.repo, "switch", "-q", "feat")
        git(h.repo, "merge", "-q", "--no-edit", "origin/main")
        merged = h.head()
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        self.assertEqual({*self.in_range(h, self.ranges(h)[-1])} - {merged, git(h.repo, "rev-parse", "origin/main")}, {h.head()})
        git(h.repo, "switch", "-q", "other")
        self.assert_reviewed(h, "other", rejected)


class TestFileUnderAnotherName(RewriteCase):
    def _left(self, *names: str) -> Harness:
        """The agent leaves these new files uncommitted, after a plain prompt."""
        h = self.loop(lambda h, n: [_write(h, name, f"{name}\n") for name in names if n == 1] and None)
        self.assertTrue(h.ov.ask("write it", role="implement").ok)
        return h

    def test_what_the_user_renamed_and_committed_waits(self) -> None:
        h = self._left("new.txt")
        (h.repo / "lib").mkdir()
        os.replace(h.repo / "new.txt", h.repo / "lib" / "other.txt")
        _write(h, "lib/other.txt", "new.txt\nand more\n")
        git(h.repo, "add", "lib")
        git(h.repo, "commit", "-q", "-m", "moved")
        self.assert_reviewed(h, "main", h.head())

    def test_what_took_the_place_of_another_file_waits_too(self) -> None:
        def as_it_was(h: Harness) -> None:
            os.replace(h.repo / "new.txt", h.repo / "old.txt")

        def with_its_name(h: Harness) -> None:
            os.replace(h.repo / "new.txt", h.repo / "lib" / "new.txt")
            _write(h, "lib/new.txt", "improved\n")

        def as_a_formatter_left_it(h: Harness) -> None:
            before = h.ov._tree_snapshot()
            _write(h, "new.txt", "formatted\n")
            h.ov._note_side_effects(before)
            as_it_was(h)

        def and_changed_again(h: Harness) -> None:
            as_it_was(h)
            git(h.repo, "commit", "-q", "-a", "-m", "moved")
            _write(h, "old.txt", "newer\n")

        for move in (as_it_was, with_its_name, as_a_formatter_left_it, and_changed_again):
            with self.subTest(move.__name__):
                h = self.loop(lambda h, n: _write(h, "new.txt", "of the agent\n") if n == 1 else None)
                (h.repo / "lib").mkdir()
                for name in ("old.txt", "lib/new.txt"):
                    _own_commit(h, name)
                git(h.repo, "push", "-q", "origin", "main")
                self.assertTrue(h.ov.ask("write it", role="implement").ok)
                move(h)
                if move is not and_changed_again:
                    git(h.repo, "commit", "-q", "-a", "-m", "moved")
                self.assert_reviewed(h, "main", h.head())

    def test_what_was_renamed_only_in_case(self) -> None:
        def renamed(h: Harness, n: int) -> None:
            if n == 1:
                os.rename(h.repo / "Draft.txt", h.repo / "DRAFT.txt")
                _write(h, "work.txt")

        h = self.loop(lambda h, n: _write(h, "Docs/New.txt", "of the agent\n"))
        (h.repo / "Docs").mkdir()
        self.assertTrue(h.ov.ask("write it", role="implement").ok)
        if not (h.repo / "docs" / "new.txt").exists():
            self.skipTest("the file system tells case apart")
        os.rename(h.repo / "Docs", h.repo / "docs")
        self.assert_reviewed(h, "main", self.commit_as_new(h, "docs/New.txt"))
        h = self.loop(renamed)
        _write(h, "Draft.txt", "of the user\n")
        h.run()
        self.assertTrue(h.ov.loop_failed, h.notices())
        self.assertIn("you and an agent both changed DRAFT.txt, and", h.notices())

    def test_a_file_that_is_there_is_not_gone(self) -> None:
        """Its name is written in another way than git has it on macOS, or its directory cannot be listed."""
        h = self._left("cafe\u0301.txt")
        _own_commit(h, "mine.txt")
        h.ov._hold_commits_of_the_user()
        self.assertEqual(h.ov.store.get_pending_reviews(), [])
        (h.repo / "lib").mkdir()
        _write(h, "lib/new.txt")
        (h.repo / "lib").chmod(0o311)
        self.addCleanup((h.repo / "lib").chmod, 0o755)
        self.assertEqual(h.ov._gone_from_disk(["lib/new.txt", "lib/gone.txt"]), {"lib/gone.txt"})

    def test_a_draft_that_the_agent_committed_on_a_branch_that_it_left(self) -> None:
        for there in ("docs/other.txt", "docs/draft.txt"):
            with self.subTest(there):

                def turn(h: Harness, n: int, there: str = there) -> None:
                    if n > 1:
                        return
                    git(h.repo, "switch", "-q", "-c", "side")
                    (h.repo / "docs").mkdir()
                    os.replace(h.repo / "draft.txt", h.repo / there)
                    if there == "docs/draft.txt":  # then its name tells
                        _write(h, there, "of both\n")
                    git(h.repo, "add", "-A")
                    git(h.repo, "commit", "-q", "-m", "of the agent")
                    git(h.repo, "switch", "-q", "main")

                h = self.loop(turn)
                _write(h, "draft.txt", "of the user\n")
                h.run()
                self.assertIn(f"a commit of codex has files that you had not committed: {there}.", h.notices())

    def test_a_big_draft_that_the_agent_copied_and_removed(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _write(h, "copy.bin", (h.repo / "draft.bin").read_text(encoding="utf-8"))
                (h.repo / "draft.bin").unlink()

        h = self.loop(turn)
        _write(h, "draft.bin", "x" * (HASH_LIMIT_BYTES + 1))
        os.utime(h.repo / "draft.bin", (1600000000, 1600000000))
        h.run()
        self.assertTrue(h.ov.loop_failed, h.notices())
        self.assertIn("you and an agent both changed copy.bin, and", h.notices())

    def test_a_file_with_the_same_name_or_nothing_in_it_is_no_draft(self) -> None:
        def deleted(h: Harness) -> None:
            (h.repo / "src" / "index.js").unlink()

        def empty(h: Harness) -> None:
            _write(h, "empty.txt", "")

        for more in (deleted, empty):
            for commits in (False, True):
                with self.subTest(more.__name__, commits=commits):

                    def turn(h: Harness, n: int, more: Callable[[Harness], None] = more, commits: bool = commits) -> None:
                        if n > 1:
                            return
                        shutil.rmtree(h.repo / "old")
                        more(h)
                        _write(h, "work.txt")
                        if commits:
                            git(h.repo, "add", "-A")
                            git(h.repo, "commit", "-q", "-m", "of the agent")

                    h = self.loop(turn)
                    (h.repo / "src").mkdir()
                    (h.repo / "old").mkdir()
                    _own_commit(h, "src/index.js")
                    _write(h, "old/index.js" if more is deleted else "old/keep", "draft\n" if more is deleted else "")
                    h.run()
                    self.assertFalse(h.ov.loop_failed, h.notices())

    def test_what_the_user_did_after_deleting_a_file_of_the_agent_is_the_users(self) -> None:
        def deletes_its_namesake(h: Harness) -> None:
            git(h.repo, "rm", "-q", "lib/new.txt")
            git(h.repo, "commit", "-q", "-m", "of the user")

        def takes_in(how: str) -> Callable[[Harness], None]:
            def take(h: Harness) -> None:
                git(h.repo, "switch", "-q", "--detach", "origin/main")
                _own_commit(h, "of a colleague.txt")
                git(h.repo, "push", "-q", "origin", "HEAD:main")
                git(h.repo, "switch", "-q", "feat")
                git(h.repo, how, "-q", "origin/main")

            return take

        def formats_many(h: Harness) -> None:
            for name in range(40):
                _write(h, f"{name}.md", "formatted\n")
            git(h.repo, "commit", "-q", "-a", "-m", "of the user")

        for what in (deletes_its_namesake, takes_in("merge"), takes_in("rebase"), formats_many):
            with self.subTest(what.__name__):
                h = self.loop(lambda h, n: _write(h, "new.txt", "of the agent\n"))
                (h.repo / "lib").mkdir()
                for name in range(40):
                    _write(h, f"{name}.md")
                git(h.repo, "add", "-A")
                _own_commit(h, "lib/new.txt")
                git(h.repo, "push", "-q", "origin", "main")
                git(h.repo, "remote", "set-head", "origin", "main")
                git(h.repo, "switch", "-q", "-c", "feat")
                _own_commit(h, "of the user.txt")
                self.assertTrue(h.ov.ask("write it", role="implement").ok)
                (h.repo / "new.txt").unlink()
                what(h)
                with mock.patch.object(h.ov, "_git_bytes", wraps=h.ov._git_bytes) as asked:
                    h.ov._hold_commits_of_the_user()
                self.assertEqual(h.ov.store.get_pending_reviews(), [])
                self.assertLess(asked.call_count, 30)

    def test_a_git_that_does_not_list_the_files_is_no_answer(self) -> None:
        h = self._left("new.txt")
        with mock.patch.object(h.ov, "_changed_paths", return_value=None), self.assertRaises(GitDidNotAnswer):
            h.ov._may_have_moved(["gone.txt"], "", h.head(), set())

    def test_what_the_user_threw_away_holds_nothing(self) -> None:
        h = self._left("new.txt")
        (h.repo / "new.txt").unlink()
        tracked = git(h.repo, "ls-files").splitlines()[0]
        _write(h, tracked, "changed by the user\n")
        git(h.repo, "commit", "-q", "-a", "-m", "of the user")
        self.verdicts = [False]
        h.run()
        self.assertEqual(h.review_calls(), [], h.notices())

    def test_a_draft_of_the_user_that_an_agent_moved_is_asked_about(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                os.replace(h.repo / "draft.txt", h.repo / "moved.txt")
                _write(h, "work.txt")

        h = self.loop(turn)
        _write(h, "draft.txt", "of the user\n")
        head = h.head()
        h.run()
        self.assertEqual((h.ov.loop_failed, h.head()), (True, head))
        self.assertIn("you and an agent both changed moved.txt, and", h.notices())

    def test_also_when_the_agent_did_more_than_move_it(self) -> None:
        def committed(h: Harness, there: str) -> None:
            git(h.repo, "add", "-A")
            git(h.repo, "commit", "-q", "-m", "of the agent")

        def executable(h: Harness, there: str) -> None:
            (h.repo / there).chmod(0o755)

        def edited(h: Harness, there: str) -> None:
            _write(h, there, "# Title\nof the user\n")

        def edited_and_committed(h: Harness, there: str) -> None:
            edited(h, there)
            committed(h, there)

        for more, there in ((committed, "moved.txt"), (executable, "moved.txt"), (edited, "docs/draft.txt"), (edited_and_committed, "docs/draft.txt")):
            with self.subTest(more.__name__):

                def turn(h: Harness, n: int, more: Callable[[Harness, str], None] = more, there: str = there) -> None:
                    if n == 1:
                        (h.repo / "docs").mkdir()
                        os.replace(h.repo / "draft.txt", h.repo / there)
                        more(h, there)

                h = self.loop(turn)
                before = h.origin_ref()
                _write(h, "draft.txt", "of the user\n")
                h.run()
                self.assertEqual((h.ov.loop_failed, h.origin_ref()), (True, before))
                told = "a commit of codex has files that you had not committed: {}." if more in (committed, edited_and_committed) else "you and an agent both changed {}, and"
                self.assertIn(told.format(there), h.notices())

    def test_a_draft_that_is_gone_is_not_every_new_file(self) -> None:
        """One that the agent deleted, and edits of a tracked file that it took back."""
        def turn(h: Harness, n: int) -> None:
            if n == 1:
                (h.repo / "draft.txt").unlink()
                git(h.repo, "checkout", "--", "a.txt")
                (h.repo / "lib").mkdir()
                _write(h, "lib/a.txt", "of the agent\n")

        h = self.loop(turn)
        _own_commit(h, "a.txt")
        for name in ("a.txt", "draft.txt"):
            _write(h, name, f"{name} of the user\n")
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())

    def test_a_deletion_of_the_user_is_no_draft(self) -> None:
        def turn(h: Harness, n: int) -> None:
            git(h.repo, "checkout", "--", "a.txt")
            (h.repo / "b.txt").unlink()

        h = self.loop(turn)
        for name in ("a.txt", "b.txt"):
            _own_commit(h, name)
        (h.repo / "a.txt").unlink()
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())


class TestLostShareOfAWorktree(RewriteCase):
    def test_a_missing_file_with_a_damaged_copy_is_a_doubt_that_is_told_once(self) -> None:
        self.verdicts = [False]
        main = self.loop(lambda h, _n: _write(h, "one.txt") if h.calls[0][0] != "nobody" else None)
        path = main.root / "wt"
        git(main.repo, "worktree", "add", "-q", "-b", "feat", str(path))
        linked = main.in_worktree(path)
        linked.run()
        self.assertTrue(linked.ov.loop_failed)
        gate = main.repo / ".git"
        (gate / SHARED_DIR_NAME / "worktree-wt.json").unlink()
        (gate / "worktrees" / "wt" / GATE_COPY_NAME).write_text("{", encoding="utf-8")
        git(main.repo, "merge", "-q", "feat")
        main.calls.append(("nobody", "implement"))
        self.assert_reviewed(main, "main", main.head())
        self.assertEqual(json.loads((gate / SHARED_DIR_NAME / "worktree-wt.json").read_text(encoding="utf-8")), {"agent_commits": []})
        main.run()
        self.assertEqual((main.ov.loop_failed, main.origin_ref()), (False, main.head()))
        reviews = len(main.review_calls())
        main.run()
        self.assertEqual((main.ov.loop_failed, len(main.review_calls())), (False, reviews))


class TestWhatAFormatterChanged(RewriteCase):
    def test_it_is_not_called_the_users(self) -> None:
        h = self.loop(lambda h, n: _write(h, f"{n}.txt"), verify_command="echo formatted >> 1.txt")
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        h.run()
        self.assertIn("1 uncommitted path(s) that no agent touched (1 changed by the verify command or a hook) stay as they are", h.notices())
        h.ov._tell_taken("codex", ["1.txt"])
        self.assertIn("has files that you had not committed, or that the verify command or a hook had changed: 1.txt.", h.notices())


class TestWhatIsRemembered(RewriteCase):
    def _left(self, **config: object) -> Harness:
        h = self.loop(lambda h, n: _write(h, f"{n}.txt"), **config)
        self.assertTrue(h.ov.ask("write it", role="implement").ok)
        return h

    def test_since_when_the_agents_files_are_there_also_when_the_state_is_deleted(self) -> None:
        h = self._left()
        since = h.ov.store.agent_paths_since()
        shutil.rmtree(h.repo / ".overseer")
        self.assertEqual((h.in_worktree(h.repo).ov.store.agent_paths_since(), since is None), (since, False))

    def test_when_a_turn_began_whose_end_git_did_not_tell(self) -> None:
        h = self._left()
        h.ov.store.set_open_turn({**h.ov._new_turn(["codex"]), "at": 1000})
        turn = h.ov._new_turn(["claude"])
        self.assertEqual((turn["at"], turn["authors"]), (1000, ["claude", "codex"]))

    def test_nothing_is_asked_of_git_where_there_is_no_repository_any_more(self) -> None:
        h = self._left(cross_review=False, auto_commit=False)
        shutil.rmtree(h.repo / ".git")
        h.run()
        self.assertEqual((h.ov.loop_failed, len(h.calls)), (False, 2), h.notices())


class TestAfterAPlainPrompt(RewriteCase):
    def _typed(self, h: Harness, *lines: str) -> str:
        feed = iter(lines)

        def input_fn(_prompt: str) -> str:
            try:
                return next(feed)
            except StopIteration:
                raise EOFError from None

        before = len(h.notices())
        h.ov.run_repl(input_fn, draw_initial_header=False)
        return h.notices()[before:]

    def test_the_user_is_told_what_is_on_no_commit_and_how_to_go_on(self) -> None:
        h = self.loop(lambda h, n: (_write(h, "work.txt") if n == 1 else None) or REPLY, verify_command="true")
        told = self._typed(h, "write the file")
        self.assertIn("not committed: work.txt. A prompt is one turn, with nothing after it.", told)
        self.assertIn("`/continue <goal>` goes on from here and then commits, runs the verify command, has another provider review the commit and pushes it.", told)
        self.assertNotIn("not committed", self._typed(h, "and what now?"))  # that one changed nothing

    def test_what_was_put_back_is_not_among_it_and_what_another_agent_left_is(self) -> None:
        def turn(h: Harness, _n: int) -> str:
            git(h.repo, "checkout", "--", "a.txt")
            h.ov.left_uncommitted = ["earlier.txt"]  # of a provider that hit its limit
            _write(h, "work.txt")
            return REPLY

        h = self.loop(turn)
        _own_commit(h, "a.txt")
        for name in ("a.txt", "earlier.txt"):
            _write(h, name, "edited\n")
        self.assertIn("not committed: earlier.txt, work.txt. A prompt", self._typed(h, "write the file"))

    def test_only_what_the_settings_do(self) -> None:
        for config, then in (
            ({"cross_review": False, "auto_push": False}, "and then commits."),
            ({"cross_review": False}, "and then commits and pushes it."),
            ({"auto_commit": False}, ""),
        ):
            with self.subTest(**config):
                h = self.loop(lambda h, _n: _write(h, "work.txt") or REPLY, **config)
                told = self._typed(h, "write the file")
                self.assertEqual("not committed" in told, bool(then))
                self.assertIn(then, told)

    def test_a_word_that_is_almost_a_command_goes_with_a_hint(self) -> None:
        h = self.loop(lambda _h, _n: REPLY)
        told = self._typed(h, "continuar")
        self.assertIn("`continuar` goes to the agent as a prompt, for one turn. The command is `/continue`.", told)
        self.assertEqual(len(h.calls), 1)
        for prompt in ("continuar a tarefa 5", "status now", "yes", "sim", "stop"):
            self.assertNotIn("goes to the agent", self._typed(h, prompt))

    def test_words_and_the_command_they_stand_for(self) -> None:
        names = ("continue", "quotas", "status")
        words: List[str] = [command_meant(word, names) for word in ("Continuar", "cotas", "cota", "statu", "fix", "")]
        self.assertEqual(words, ["continue", "quotas", "quotas", "status", "", ""])


class TestFromTheShell(CliCase):
    def test_quotas_in_portuguese_is_not_sent_to_an_agent(self) -> None:
        rc, _out, err = self.sb.run_cli(["cotas"])
        self.assertEqual((rc, self.sb.agent_runs()), (2, []))
        self.assertIn("did you mean `quotas`?", err)

    def test_a_prompt_ends_with_what_is_left_to_do(self) -> None:
        def left(ov: Overseer, _prompt: str) -> object:
            ov.left_uncommitted = ["work.txt"]
            return mock.Mock(ok=True, status="DONE", response_text="", provider="codex")

        with mock.patch.object(Overseer, "ask", left):
            rc, out, _err = self.sb.run_cli(["write the file"])
        self.assertEqual(rc, 0)
        self.assertIn("not committed: work.txt.", out)
        self.assertIn("`overseer continue <goal>`", out)
