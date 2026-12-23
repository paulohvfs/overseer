"""Which paths belong to the agents: what each turn changed, what survives between turns and runs,
and what an automatic commit takes, leaves alone, or refuses."""

from __future__ import annotations

import itertools
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from typing import Callable, Dict, Optional, Tuple

from overseer.providers import ProviderResult
from overseer.state import OverseerStore

from tests.helpers import LoopCase, LoopHarness, git, init_repo, install_hook, result

Turn = Callable[[LoopHarness, int], Optional[str]]


def write(h: LoopHarness, name: str, text: str = "x\n") -> None:
    (h.repo / name).write_text(text, encoding="utf-8")


def commit_file(repo: pathlib.Path, name: str, text: str = "x\n") -> None:
    """A commit of the user, published when the repository has a remote."""
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"add {name}")
    git(repo, "push", "-q", "origin", "HEAD")


class TrackingCase(LoopCase):
    def loop(self, turn: Turn, *, review: Optional[Turn] = None, root: str = "w", **kwargs: object) -> LoopHarness:
        """A harness whose n-th implementation turn runs `turn(h, n)`. The return value is the reply;
        None means a reply that finishes the goal. Same for `review`, whose default reply approves."""
        holder: Dict[str, LoopHarness] = {}

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            reply = turn(h, h.impl_turns())
            out.write_text(reply or "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        def reviewer(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            reply = review(h, h.review_turns()) if review else None
            out.write_text(reply or "OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        holder["h"] = LoopHarness(self.tmp / root, impl=impl, review=reviewer, **kwargs)  # type: ignore[arg-type]
        return holder["h"]

    def committed(self, h: LoopHarness, rev: str = "HEAD") -> list:
        args = ["git", "-C", str(h.repo), "show", "--name-only", "--no-renames", "--format=", "-z", rev]
        out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True).stdout
        return [p for p in out.split("\0") if p]

    def status(self, h: LoopHarness) -> list:
        return git(h.repo, "status", "--porcelain").splitlines()


class TestUnfinishedStep(TrackingCase):
    def test_paused_step_is_committed_by_the_next_run_after_review(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n == 1:
                (h.repo / "half.txt").write_text("half\n", encoding="utf-8")
                return "OVERSEER_NEXT: PAUSE_FOR_USER: which database?\n"
            (h.repo / "rest.txt").write_text("rest\n", encoding="utf-8")
            return None

        h = self.loop(turn)
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(self.status(h), ["?? half.txt"])
        self.assertEqual(h.review_turns(), 0)

        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["half.txt", "rest.txt"])
        self.assertEqual(h.review_turns(), 1)
        self.assertIn("1 uncommitted path(s) left by earlier agent turns", h.out.getvalue())

    def test_fix_that_ends_together_with_a_stop_is_not_committed(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            (h.repo / "feature.txt").write_text(f"v{n}\n", encoding="utf-8")
            if n == 2:
                h.ov.handle_live_line("/stop")
            return None

        h = self.loop(turn, review=lambda _h, _n: "Bug.\nOVERSEER_REVIEW: REJECTED\n")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(git(h.repo, "show", "HEAD:feature.txt"), "v1")
        self.assertEqual(h.review_turns(), 1)
        self.assertTrue(h.ov.loop_failed)

    def test_interrupted_turn_still_owns_what_it_wrote(self) -> None:
        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            (h.repo / "partial.txt").write_text("partial\n", encoding="utf-8")
            raise KeyboardInterrupt

        h = self.loop(turn)
        with self.assertRaises(KeyboardInterrupt):
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.ov.store.get_agent_paths()[0], ["partial.txt"])


class TestOwnership(TrackingCase):
    def test_path_the_user_committed_and_edited_again_is_the_users(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n == 1:
                (h.repo / "shared.txt").write_text("by the agent\n", encoding="utf-8")
                return "Done.\n"
            (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
            return None

        h = self.loop(turn)
        h.ov.ask("Write shared.txt", role="implement")
        git(h.repo, "add", "shared.txt")
        git(h.repo, "commit", "-q", "-m", "user: take the agent's file")
        (h.repo / "shared.txt").write_text("user WIP\n", encoding="utf-8")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["feature.txt"])
        self.assertEqual(self.status(h), ["M shared.txt"])  # `git()` strips the leading space

    def test_agent_edit_of_a_file_with_user_edits_is_committed_whole_and_announced(self) -> None:
        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            with (h.repo / "README.md").open("a", encoding="utf-8") as fh:
                fh.write("by the agent\n")
            return None

        def user_wip(repo: pathlib.Path) -> None:
            (repo / "README.md").write_text("# Demo\nuser WIP\n", encoding="utf-8")

        h = self.loop(turn, pre=user_wip)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(git(h.repo, "show", "HEAD:README.md"), "# Demo\nuser WIP\nby the agent")
        self.assertIn("edits you had not committed, in files the agents changed too: README.md", h.out.getvalue())

    def test_names_are_taken_literally(self) -> None:
        names = ["a*.txt", ":(top)b.txt", " lead.txt", "ação nova.txt"]

        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            for name in names:
                (h.repo / name).write_text("x\n", encoding="utf-8")
            return None

        h = self.loop(turn, pre=lambda repo: (repo / "ab.txt").write_text("user\n", encoding="utf-8") and None)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(sorted(self.committed(h)), sorted(names))
        self.assertEqual(self.status(h), ["?? ab.txt"])

    def test_nested_repository_is_not_committed(self) -> None:
        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            nested = h.repo / "nested"
            nested.mkdir()
            git(nested, "init", "-q")
            (nested / "file.txt").write_text("x\n", encoding="utf-8")
            (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
            return None

        h = self.loop(turn)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["feature.txt"])
        self.assertIn("a git repository of its own", h.out.getvalue())
        self.assertIn("nested/", h.out.getvalue())

    def test_nested_repository_that_was_there_already_is_not_announced(self) -> None:
        def clone(repo: pathlib.Path) -> None:
            (repo / "clone").mkdir()
            git(repo / "clone", "init", "-q")

        h = self.loop(lambda h, _n: write(h, "feature.txt"), pre=clone)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertNotIn("a git repository of its own", h.out.getvalue())


class TestEditsMadeAfterTheAgents(TrackingCase):
    """A file an agent left uncommitted, and that somebody edited before the commit that takes it."""

    WARNING = "edits you had not committed, in files the agents changed too: "

    def _pause_first(self, h: LoopHarness, n: int) -> Optional[str]:
        if n > 1:
            return write(h, "other.txt")
        write(h, "README.md", "agent\n")
        write(h, "a.txt", "agent\n")
        return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

    def _after_the_edit(self, h: LoopHarness) -> str:
        """What the next run prints, after the user edited both files."""
        git(h.repo, "checkout", "-q", "--", "README.md")
        write(h, "README.md", "private notes\n")
        write(h, "a.txt", "agent\nWIP\n")
        seen = len(h.out.getvalue())
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        return h.out.getvalue()[seen:]

    def test_they_are_named_before_the_step_and_with_the_commit(self) -> None:
        h = self.loop(self._pause_first)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        start, _, commit = self._after_the_edit(h).partition("autonomous step")
        self.assertIn("2 of them changed since", start)
        self.assertIn("README.md, a.txt", start)
        self.assertIn(self.WARNING + "README.md, a.txt.", commit)

    def test_without_an_edit_there_is_no_warning(self) -> None:
        h = self.loop(self._pause_first)
        for _ in range(2):
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["README.md", "a.txt", "other.txt"])
        self.assertNotIn("changed since", h.out.getvalue())
        self.assertNotIn(self.WARNING, h.out.getvalue())

    def test_a_turn_that_leaves_the_files_alone_does_not_make_the_edits_the_agents(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            return self._pause_first(h, 1) if n == 1 else write(h, f"other{n}.txt")

        h = self.loop(turn)
        h.ov.ask("Edit both", role="implement")
        write(h, "a.txt", "agent\nWIP\n")
        h.ov.ask("Something else", role="implement")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn(self.WARNING + "a.txt.", h.out.getvalue())

    def test_what_the_user_had_there_before_a_prompt_is_still_told_by_the_next_loop(self) -> None:
        h = self.loop(self._pause_first, pre=lambda repo: (repo / "README.md").write_text("WIP\n", encoding="utf-8") and None)
        h.ov.ask("Edit both", role="implement")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn(self.WARNING + "README.md.", h.out.getvalue())

    def test_a_hook_that_rewrites_the_files_and_refuses_the_commit_is_not_the_user(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            install_hook(repo, "pre-commit", "test -f .git/formatted && exit 0; touch .git/formatted; echo formatted >> feature.txt; exit 1")

        h = self.loop(lambda h, n: write(h, "feature.txt") if n == 1 else None, pre=pre)
        for _ in range(2):
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(git(h.repo, "show", "HEAD:feature.txt"), "x\nformatted")
        self.assertNotIn("changed since", h.out.getvalue())
        self.assertNotIn(self.WARNING, h.out.getvalue())

    def test_state_of_a_version_that_kept_only_the_names_gives_no_warning(self) -> None:
        h = self.loop(self._pause_first)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        state = h.ov.store.load_state()
        self.assertEqual(sorted(state.pop("agent_signatures")), ["README.md", "a.txt"])
        h.ov.store.save_state(state)
        printed = self._after_the_edit(h)
        self.assertNotIn("changed since", printed)
        self.assertNotIn(self.WARNING, printed)
        self.assertEqual(self.committed(h), ["README.md", "a.txt", "other.txt"])


class TestCommitThatTakesFilesOfTheUser(TrackingCase):
    """An agent, or a hook, that runs `git add -A` before the commit."""

    @staticmethod
    def _user_file(repo: pathlib.Path) -> None:
        (repo / "local.env").write_text("TOKEN=1\n", encoding="utf-8")

    @staticmethod
    def _commit_all(h: LoopHarness, name: str) -> None:
        write(h, name)
        git(h.repo, "add", "-A")
        git(h.repo, "commit", "-q", "-m", f"feat: {name}")

    def _assert_paused(self, h: LoopHarness, *, reviews: int = 0) -> None:
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.review_turns(), reviews)
        self.assertNotIn("local.env", h.remote_files())
        self.assertIn("files that you had not committed: local.env", h.out.getvalue())
        self.assertNotIn("goal completed", h.out.getvalue())

    def test_the_loop_pauses_and_the_next_run_lets_them_go_along(self) -> None:
        h = self.loop(lambda h, n: self._commit_all(h, "a.txt") if n == 1 else None, pre=self._user_file, verify_command="touch ../verified")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self._assert_paused(h)
        self.assertEqual(h.impl_turns(), 1)
        self.assertFalse((self.tmp / "w" / "verified").exists())
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual((h.review_turns(), h.ov.loop_failed), (1, False))
        self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))

    def test_also_in_a_fix_turn(self) -> None:
        h = self.loop(
            lambda h, n: write(h, "a.txt") if n == 1 else self._commit_all(h, "fix.txt"),
            review=lambda _h, _n: "Critical: x\nOVERSEER_REVIEW: REJECTED\n",
            pre=self._user_file,
        )
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self._assert_paused(h, reviews=1)

    def test_also_in_a_step_that_could_go_on_with_a_queued_prompt(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            self._commit_all(h, f"a{n}.txt")
            h.ov.enqueue_prompt("and then this")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

        h = self.loop(turn, pre=self._user_file)
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self._assert_paused(h)
        self.assertEqual(h.impl_turns(), 1)

    def test_a_single_prompt_names_them(self) -> None:
        h = self.loop(lambda h, _n: self._commit_all(h, "a.txt"), pre=self._user_file)
        h.ov.ask("Add a.txt", role="implement")
        self.assertIn("files that you had not committed: local.env", h.out.getvalue())

    def _with_an_edit(self, commit: Callable[[LoopHarness], object], root: str) -> LoopHarness:
        """The user has a commit of notes.txt that is not published and a later edit that is not committed."""

        def pre(repo: pathlib.Path) -> None:
            commit_file(repo, "notes.txt", "1\n")
            git(repo, "switch", "-q", "-c", "topic")
            (repo / "topic.txt").write_text("x\n", encoding="utf-8")
            git(repo, "add", "topic.txt")
            git(repo, "commit", "-q", "-m", "topic")
            git(repo, "switch", "-q", "main")
            (repo / "notes.txt").write_text("2\n", encoding="utf-8")
            git(repo, "commit", "-q", "-a", "-m", "my notes")
            (repo / "notes.txt").write_text("3 private\n", encoding="utf-8")

        def turn(h: LoopHarness, _n: int) -> None:
            write(h, "a.txt")
            git(h.repo, "add", "a.txt")
            commit(h)

        h = self.loop(turn, root=root, pre=pre)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        return h

    def test_an_edit_that_is_in_no_commit_does_not_pause_the_loop(self) -> None:
        for name, commands in {
            "amend": [("commit", "-q", "--amend", "--no-edit")],
            "merge": [("commit", "-q", "-m", "a"), ("merge", "-q", "--no-ff", "--no-edit", "topic")],
            "squash": [("reset", "-q", "--soft", "HEAD~"), ("commit", "-q", "-m", "all in one")],
        }.items():
            with self.subTest(name):
                h = self._with_an_edit(lambda h, commands=commands: [git(h.repo, *command) for command in commands], name)  # type: ignore[misc]
                self.assertNotIn("had not committed", h.out.getvalue())
                self.assertFalse(h.ov.loop_failed)
                self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))
                self.assertEqual(git(h.repo, "status", "--porcelain"), "M notes.txt")

    def test_an_edit_that_only_the_history_has_pauses_the_loop(self) -> None:
        """Taken by one commit and put back by the next, or staged and not on disk any more."""

        def undone(h: LoopHarness) -> None:
            git(h.repo, "commit", "-q", "-a", "-m", "all")
            git(h.repo, "checkout", "-q", "HEAD~", "--", "notes.txt")
            git(h.repo, "commit", "-q", "-m", "not that one")

        def staged(h: LoopHarness) -> None:
            git(h.repo, "add", "notes.txt")
            write(h, "notes.txt", "2\n")
            git(h.repo, "commit", "-q", "-m", "a")

        for commit in (undone, staged):
            with self.subTest(commit.__name__):
                h = self._with_an_edit(commit, commit.__name__)
                self.assertIn("files that you had not committed: notes.txt", h.out.getvalue())
                self.assertTrue(h.ov.loop_failed)
                self.assertNotIn("a.txt", h.remote_files())

    def test_a_hook_that_adds_everything_pauses_the_loop_too(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            install_hook(repo, "pre-commit", "git add -A")
            self._user_file(repo)

        h = self.loop(lambda h, _n: write(h, "a.txt"), pre=pre)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self._assert_paused(h)

    def test_what_the_verify_command_leaves_behind_is_not_the_users(self) -> None:
        def turn(h: LoopHarness, n: int) -> str:
            self._commit_all(h, f"a{n}.txt")
            return "OVERSEER_NEXT: CONTINUE\n" if n == 1 else "OVERSEER_NEXT: DONE\n"

        h = self.loop(turn, verify_command="echo x >> coverage.out")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        self.assertEqual(h.impl_turns(), 2)


class TestCommitMechanics(TrackingCase):
    def test_deletions_staged_or_not_are_committed_with_new_files(self) -> None:
        def two_files(repo: pathlib.Path) -> None:
            for name in ("staged.txt", "plain.txt"):
                (repo / name).write_text("x\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "two files")

        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "rm", "-q", "staged.txt")
            (h.repo / "plain.txt").unlink()
            (h.repo / "new.txt").write_text("x\n", encoding="utf-8")
            return None

        h = self.loop(turn, pre=two_files)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["new.txt", "plain.txt", "staged.txt"])
        self.assertEqual(self.status(h), [])

    def test_hook_that_rewrites_and_adds_files_leaves_a_clean_tree(self) -> None:
        hook = 'for f in $(git diff --cached --name-only); do echo formatted >> "$f"; git add "$f"; done'
        h = self.loop(
            lambda h, _n: (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8") and None,
            pre=lambda repo: install_hook(repo, "pre-commit", hook),
        )
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(git(h.repo, "show", "HEAD:feature.txt"), "v1\nformatted")
        self.assertEqual(self.status(h), [])

    def test_index_only_change_is_neither_a_failed_commit_nor_a_review(self) -> None:
        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            original = (h.repo / "README.md").read_bytes()
            (h.repo / "README.md").write_text("staged and then undone\n", encoding="utf-8")
            git(h.repo, "add", "README.md")
            (h.repo / "README.md").write_bytes(original)
            return None

        h = self.loop(turn)
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(h.review_turns(), 0)
        self.assertNotIn("git commit failed", h.out.getvalue())
        self.assertEqual(h.ov.store.get_agent_paths()[0], [])

    def test_first_commit_of_an_empty_repository(self) -> None:
        def unborn(repo: pathlib.Path) -> None:
            git(repo, "checkout", "-q", "--orphan", "fresh")
            git(repo, "rm", "-q", "-r", "--cached", ".")
            (repo / "README.md").unlink()

        h = self.loop(lambda h, _n: (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8") and None, pre=unborn)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["feature.txt"])
        self.assertEqual(h.review_turns(), 1)


    def test_what_a_hook_adds_is_committed_and_leaves_nothing_staged(self) -> None:
        """The hook adds files the agent did not touch. Left staged as they were before, the user's next
        commit would take them back."""
        hook = "git diff --cached --name-only | grep -q '[.]py$' || exit 0; ls *.py > INDEX.md; ls *.py > NEW.md; git add INDEX.md NEW.md"

        def pre(repo: pathlib.Path) -> None:
            commit_file(repo, "INDEX.md", "old\n")
            install_hook(repo, "pre-commit", hook)
            (repo / "mine.txt").write_text("user\n", encoding="utf-8")
            git(repo, "add", "mine.txt")

        h = self.loop(lambda h, _n: write(h, "src.py"), pre=pre)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        self.assertEqual(self.committed(h), ["INDEX.md", "NEW.md", "src.py"])
        self.assertEqual(self.status(h), ["A  mine.txt"])
        git(h.repo, "commit", "-q", "-m", "add mine.txt")
        self.assertEqual(self.committed(h), ["mine.txt"])

    def test_file_that_only_left_the_index_leaves_the_repository(self) -> None:
        for ignored in (True, False):
            with self.subTest(ignored=ignored):

                def turn(h: LoopHarness, _n: int, ignored: bool = ignored) -> Optional[str]:
                    git(h.repo, "rm", "-q", "--cached", ".env")
                    return write(h, ".gitignore", ".env\n") if ignored else None

                h = self.loop(turn, root=f"ignored-{ignored}", pre=lambda repo: commit_file(repo, ".env", "SECRET=1\n"))
                h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
                self.assertFalse(h.ov.loop_failed, h.out.getvalue())
                self.assertEqual(self.committed(h), [".env", ".gitignore"] if ignored else [".env"])
                self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))
                self.assertNotIn(".env", git(h.origin, "ls-tree", "--name-only", "main").splitlines())
                self.assertEqual((h.repo / ".env").read_text(encoding="utf-8"), "SECRET=1\n")
                self.assertEqual(self.status(h), [] if ignored else ["?? .env"])
                self.assertEqual("stay on disk, where Git does not ignore them: .env" in h.out.getvalue(), not ignored)

    def test_new_files_with_the_same_content_do_not_bring_back_the_ones_that_left_the_index(self) -> None:
        """Any two empty files are the same, and one new file is the new name of one old file only."""
        for old, new, text in ((("logs/.keep",), "pkg/__init__.py", ""), (("a.txt", "b.txt"), "c.txt", "same\n")):
            with self.subTest(old=old):

                def pre(repo: pathlib.Path, old: Tuple[str, ...] = old, text: str = text) -> None:
                    for name in old:
                        (repo / name).parent.mkdir(exist_ok=True)
                        commit_file(repo, name, text)

                def turn(h: LoopHarness, _n: int, old: Tuple[str, ...] = old, new: str = new, text: str = text) -> Optional[str]:
                    git(h.repo, "rm", "-q", "--cached", *old)
                    (h.repo / new).parent.mkdir(exist_ok=True)
                    return write(h, new, text)

                h = self.loop(turn, root=new.replace("/", "-"), pre=pre)
                h.ov.run_autonomous_loop("Stop tracking them", max_steps=1)
                tracked = set(git(h.repo, "ls-files").splitlines())
                self.assertIn(new, tracked)
                kept = tracked.intersection(old)
                self.assertEqual(len(kept), len(old) - 1)
                self.assertEqual(re.findall(r"still in the repository, although the step took them out of the index: (\S+)\. ", h.out.getvalue()), sorted(kept))

    def test_a_file_that_may_have_been_moved_and_put_back_stays_and_is_named(self) -> None:
        """Git keeps the same index for `git mv a b` with `a` put back, whatever else has that content and is
        gone: nothing tells which of them became `b`."""

        def pre(repo: pathlib.Path) -> None:
            for name in ("a.txt", "c.txt"):
                commit_file(repo, name, "same\n")

        def moved_and_put_back(repo: pathlib.Path) -> None:
            git(repo, "mv", "a.txt", "b.txt")
            (repo / "a.txt").write_text("same\n", encoding="utf-8")
            (repo / "c.txt").unlink()

        def edited(repo: pathlib.Path) -> None:
            git(repo, "rm", "-q", "--cached", "a.txt")
            (repo / "a.txt").write_text("other\n", encoding="utf-8")

        for name, act, tracked in (("moved", moved_and_put_back, {"a.txt", "b.txt"}), ("edited", edited, {"a.txt", "c.txt"})):
            with self.subTest(name):
                h = self.loop(lambda h, _n, act=act: act(h.repo), root=name, pre=pre)
                h.ov.run_autonomous_loop("Move it", max_steps=1)
                self.assertFalse(h.ov.loop_failed, h.out.getvalue())
                self.assertEqual(set(git(h.repo, "ls-tree", "--name-only", "HEAD").splitlines()).intersection(("a.txt", "b.txt", "c.txt")), tracked)
                self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "other" if name == "edited" else "same")
                self.assertIn("still in the repository, although the step took them out of the index: a.txt. ", h.out.getvalue())

    def test_link_that_only_left_the_index_and_file_that_became_a_directory(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            (repo / "link").symlink_to("README.md")
            commit_file(repo, "module")
            git(repo, "add", "link")
            git(repo, "commit", "-q", "-m", "link")

        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "rm", "-q", "--cached", "link")
            git(h.repo, "rm", "-q", "module")
            (h.repo / "module").mkdir()
            return write(h, "module/a.txt")

        h = self.loop(turn, pre=pre)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        self.assertEqual(self.committed(h), ["link", "module", "module/a.txt"])
        self.assertEqual(self.status(h), ["?? link"])

    def test_directory_that_became_something_else(self) -> None:
        """Its old files still seem to be on disk: seen through the link, or in the submodule."""

        def pre(repo: pathlib.Path) -> None:
            for name in ("shared/a.py", "shared/b.py", "lib/a.py", "all/a.py", "all/b.py", ".env"):
                (repo / name).parent.mkdir(exist_ok=True)
                (repo / name).write_text(f"{name[-4:]}\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "base")
            git(repo, "push", "-q", "origin", "main")

        def link(h: LoopHarness, target: str) -> None:
            shutil.rmtree(h.repo / "shared")
            (h.repo / "shared").symlink_to(target)

        def submodule(h: LoopHarness) -> None:
            library = init_repo(h.repo.parent / "library")
            (library / "a.py").write_text("a\n", encoding="utf-8")
            git(library, "add", "-A")
            git(library, "commit", "-q", "-m", "library")
            git(h.repo, "rm", "-q", "-r", "shared")
            git(h.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "shared")

        def file(h: LoopHarness) -> None:
            shutil.rmtree(h.repo / "shared")
            write(h, "shared")

        cases: Dict[str, Tuple[Callable[[LoopHarness], None], str]] = {
            "link to some of the files": (lambda h: link(h, "lib"), "120000 blob"),
            "link to all of them": (lambda h: link(h, "all"), "120000 blob"),
            "submodule": (submodule, "160000 commit"),
            "file": (file, "100644 blob"),
        }
        for (name, (change, kind)), staged, untracked in itertools.product(cases.items(), (False, True), (False, True)):
            with self.subTest(name, staged=staged, untracked=untracked):

                def turn(h: LoopHarness, _n: int, change=change, staged=staged, untracked=untracked) -> None:  # type: ignore[no-untyped-def]
                    change(h)
                    if staged:
                        git(h.repo, "add", "-A")
                    if untracked:
                        git(h.repo, "rm", "-q", "--cached", ".env")
                        write(h, ".gitignore", ".env\n")

                h = self.loop(turn, root=f"{name}-{staged}-{untracked}", pre=pre)
                h.ov.run_autonomous_loop("Build feature", max_steps=1)
                self.assertFalse(h.ov.loop_failed, h.out.getvalue())
                self.assertEqual(h.review_turns(), 1)
                self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))
                tree = {path: about for about, path in (line.split("\t") for line in git(h.origin, "ls-tree", "-r", "main").splitlines())}
                self.assertEqual([path for path in tree if path.startswith("shared")], ["shared"])
                self.assertEqual(tree["shared"][:len(kind)], kind)
                self.assertEqual(".env" in tree, not untracked)
                self.assertEqual(self.status(h), [])

    def test_file_that_became_a_directory(self) -> None:
        def turn(h: LoopHarness, _n: int) -> None:
            (h.repo / "module").unlink()
            (h.repo / "module").mkdir()
            write(h, "module/a.txt")

        h = self.loop(turn, pre=lambda repo: commit_file(repo, "module"))
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        self.assertEqual(self.committed(h), ["module", "module/a.txt"])
        self.assertEqual(self.status(h), [])

    def test_removal_from_the_index_with_a_file_in_the_place_of_a_directory_that_the_user_deleted(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            (repo / "old").mkdir()
            commit_file(repo, "old/a.txt")
            commit_file(repo, ".env", "SECRET=1\n")
            shutil.rmtree(repo / "old")

        def turn(h: LoopHarness, n: int) -> None:
            if n == 1:
                git(h.repo, "rm", "-q", "--cached", ".env")
                write(h, "old")

        h = self.loop(turn, pre=pre)
        h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
        self.assertEqual(self.committed(h), [".env", "old", "old/a.txt"])
        self.assertIn("files that you had not committed: old/a.txt", h.out.getvalue())
        h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
        self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))

    def test_removal_from_the_index_while_the_index_is_locked(self) -> None:
        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "rm", "-q", "--cached", ".env")
            (h.repo / ".git" / "index.lock").touch()
            return None

        h = self.loop(turn, pre=lambda repo: commit_file(repo, ".env", "SECRET=1\n"))
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertIn("git commit failed", h.out.getvalue())
        self.assertIn("index.lock", h.out.getvalue())

    def test_removal_from_the_index_that_a_hook_refuses_is_a_failed_commit(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            commit_file(repo, ".env", "SECRET=1\n")
            install_hook(repo, "pre-commit", "test -f .git/allowed")

        h = self.loop(lambda h, n: git(h.repo, "rm", "-q", "--cached", ".env") and None if n == 1 else None, pre=pre)
        h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
        self.assertIn("git commit failed", h.out.getvalue())
        self.assertTrue(h.ov.loop_failed)
        (h.repo / ".git" / "allowed").touch()
        h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
        self.assertEqual(self.committed(h), [".env"])
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())

    def test_removal_from_the_index_that_the_user_staged_stays_staged(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            commit_file(repo, ".env", "SECRET=1\n")
            git(repo, "rm", "-q", "--cached", ".env")

        h = self.loop(lambda h, _n: write(h, "feature.txt"), pre=pre)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["feature.txt"])
        self.assertEqual(self.status(h), ["D  .env", "?? .env"])

    def test_new_file_under_the_name_of_a_moved_one_is_committed_with_the_move(self) -> None:
        """Git reports the old name as staged for deletion and as an untracked file, as after `rm --cached`."""

        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "mv", "README.md", "MANUAL.md")
            return write(h, "README.md", "See MANUAL.md\n")

        h = self.loop(turn)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(self.committed(h), ["MANUAL.md", "README.md"])
        self.assertEqual(git(h.repo, "show", "HEAD:README.md"), "See MANUAL.md")
        self.assertEqual(self.status(h), [])

    def test_file_that_was_moved_and_copied_back_stays_in_the_commit(self) -> None:
        def moved(h: LoopHarness) -> None:
            git(h.repo, "mv", "config.py", "config_prod.py")

        def moved_and_edited(h: LoopHarness) -> None:
            moved(h)
            write(h, "config_prod.py", "PROD = 1\n")

        def copied_and_removed(h: LoopHarness) -> None:
            shutil.copy(h.repo / "config.py", h.repo / "config_prod.py")
            git(h.repo, "rm", "-q", "config.py")

        for change in (moved, moved_and_edited, copied_and_removed):
            for untracked in (False, True):
                with self.subTest(change.__name__, untracked=untracked):

                    def turn(h: LoopHarness, _n: int, change=change, untracked=untracked) -> None:  # type: ignore[no-untyped-def]
                        change(h)
                        write(h, "config.py", "DEBUG = 1\n")
                        if untracked:
                            git(h.repo, "rm", "-q", "--cached", ".env")

                    def pre(repo: pathlib.Path) -> None:
                        commit_file(repo, "config.py", "DEBUG = 1\n")
                        commit_file(repo, ".env", "SECRET=1\n")

                    h = self.loop(turn, root=f"{change.__name__}-{untracked}", pre=pre)
                    h.ov.run_autonomous_loop("Build feature", max_steps=1)
                    self.assertFalse(h.ov.loop_failed, h.out.getvalue())
                    names = git(h.origin, "ls-tree", "--name-only", "main").splitlines()
                    self.assertEqual(names, [*([] if untracked else [".env"]), "README.md", "config.py", "config_prod.py"])
                    self.assertEqual(self.status(h), ["?? .env"] if untracked else [])
                    self.assertEqual("does not ignore them: .env." in h.out.getvalue(), untracked)
                    self.assertNotIn("does not ignore them: config.py", h.out.getvalue())

    def test_removal_from_the_index_does_not_conclude_an_unfinished_merge(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            commit_file(repo, ".env", "SECRET=1\n")
            git(repo, "checkout", "-q", "-b", "side")
            commit_file(repo, "side.txt")
            git(repo, "checkout", "-q", "main")
            commit_file(repo, "other.txt")

        def turn(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "merge", "-q", "--no-commit", "side")
            git(h.repo, "rm", "-q", "--cached", ".env")
            return write(h, ".gitignore", ".env\n")

        h = self.loop(turn, pre=pre)
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Stop tracking .env", max_steps=1)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertIn("git commit failed", h.out.getvalue())
        self.assertTrue(h.ov.loop_failed)

    def test_rename_that_changes_only_the_case(self) -> None:
        if not pathlib.Path(str(self.tmp).swapcase()).exists():
            self.skipTest("the file system is case-sensitive")

        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n == 1:
                git(h.repo, "mv", "README.md", "Readme.md")
            return write(h, f"step{n}.txt")

        h = self.loop(turn)
        for expected in (["README.md", "Readme.md", "step1.txt"], ["step2.txt"]):
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertFalse(h.ov.loop_failed, h.out.getvalue())
            self.assertEqual(self.committed(h), expected)
            self.assertEqual(self.status(h), [])
        self.assertEqual(git(h.origin, "ls-tree", "--name-only", "main").splitlines(), ["Readme.md", "step1.txt", "step2.txt"])


class TestReadOnlyTurn(TrackingCase):
    def _implement(self, h: LoopHarness, _n: int) -> Optional[str]:
        (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
        return None

    def _assert_review_discarded(self, h: LoopHarness) -> None:
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.remote_ref("main"), main_before)
        self.assertEqual((h.impl_turns(), h.review_turns()), (1, 1))
        self.assertIn("review discarded", h.out.getvalue())

    def test_approval_from_a_reviewer_that_edited_the_reviewed_file_does_not_count(self) -> None:
        def review(h: LoopHarness, _n: int) -> Optional[str]:
            (h.repo / "feature.txt").write_text("patched by the reviewer\n", encoding="utf-8")
            return None

        h = self.loop(self._implement, review=review)
        self._assert_review_discarded(h)
        self.assertEqual(h.ov.store.get_agent_paths()[0], [])

    def test_approval_from_a_reviewer_that_committed_does_not_count(self) -> None:
        def review(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "commit", "-q", "--allow-empty", "-m", "by the reviewer")
            return None

        self._assert_review_discarded(self.loop(self._implement, review=review))

    def test_answering_a_decision_during_the_review_does_not_discard_it(self) -> None:
        def review(h: LoopHarness, _n: int) -> Optional[str]:
            (h.repo / "docs").mkdir(exist_ok=True)
            h.ov.decisions.answers_path.write_text("{}\n", encoding="utf-8")
            return None

        h = self.loop(self._implement, review=review, decisions_dir="docs")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())

    def test_explore_turn_that_writes_is_announced_and_never_owned(self) -> None:
        h = self.loop(lambda h, _n: (h.repo / "stray.txt").write_text("x\n", encoding="utf-8") and None)
        outcome = h.ov.ask("Where is the entry point?", role="explore", forced_provider="codex")
        self.assertEqual(outcome.read_only_writes, ["stray.txt"])
        self.assertIn("read-only turn (explore, codex): stray.txt", h.out.getvalue())
        self.assertEqual(h.ov.store.get_agent_paths()[0], [])


class TestAgentPathsInState(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.store = OverseerStore(pathlib.Path(td.name))

    def test_missing_or_malformed_values_read_as_empty(self) -> None:
        self.assertEqual(self.store.get_agent_paths(), ([], ""))
        for paths, head in (("a.txt", 3), ({"a": 1}, "--output=x"), (None, None)):
            self.store.save_state({"agent_paths": paths, "agent_paths_head": head})
            self.assertEqual(self.store.get_agent_paths(), ([], ""))
        self.store.save_state({"agent_paths": ["a.txt", 1, ""]})
        self.assertEqual(self.store.get_agent_paths()[0], ["a.txt"])

    def test_names_that_are_not_utf8_survive_and_cooldowns_are_kept(self) -> None:
        name = os.fsdecode(b"caf\xe9.txt")
        self.store.set_cooldown("codex", 4_000_000_000.0)
        self.store.set_agent_paths([name, "b.txt"], "a" * 40)
        self.assertEqual(self.store.get_agent_paths(), (["b.txt", name], "a" * 40))
        self.assertEqual(self.store.get_cooldowns(0.0), {"codex": 4_000_000_000.0})


if __name__ == "__main__":
    unittest.main()
