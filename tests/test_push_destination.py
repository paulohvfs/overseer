"""Where an approved commit is pushed to, and what the loop does when it cannot be published."""

from __future__ import annotations

import pathlib
import subprocess
import unittest
from typing import Callable, Optional

from tests.helpers import LoopHarness, git
from tests.test_tree_tracking import TrackingCase


def _step(h: LoopHarness, n: int) -> Optional[str]:
    (h.repo / "feature.txt").write_text(f"v{n}\n", encoding="utf-8")
    return None


def _step_and_continue(h: LoopHarness, n: int) -> str:
    _step(h, n)
    return "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"


class PushCase(TrackingCase):
    def bare(self, name: str) -> pathlib.Path:
        path = self.tmp / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
        return path

    def head(self, h: LoopHarness) -> str:
        return git(h.repo, "rev-parse", "HEAD")


class TestDestination(PushCase):
    def test_branch_goes_to_the_remote_it_tracks(self) -> None:
        fork = self.bare("fork")

        def tracks_fork(repo: pathlib.Path) -> None:
            git(repo, "remote", "add", "fork", str(fork))
            git(repo, "checkout", "-q", "-b", "feat/x")
            git(repo, "push", "-q", "-u", "fork", "feat/x")

        h = self.loop(_step, pre=tracks_fork)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("feat/x", fork), self.head(h))
        self.assertIn("Pushed 1 commit to fork/", h.out.getvalue())
        self.assertFalse(h.ov.loop_failed)

    def test_push_remote_of_the_branch_wins_over_the_one_it_tracks(self) -> None:
        """The triangular workflow: pull from one remote, push to another."""
        fork = self.bare("fork")

        def triangular(repo: pathlib.Path) -> None:
            git(repo, "remote", "add", "fork", str(fork))
            git(repo, "branch", "-q", "--set-upstream-to=origin/main")
            git(repo, "config", "branch.main.pushRemote", "fork")

        h = self.loop(_step, pre=triangular)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main", fork), self.head(h))
        self.assertEqual(h.remote_ref("main"), main_before)

    def test_branch_tracking_the_default_branch_goes_to_its_own_name(self) -> None:
        h = self.loop(_step, pre=lambda repo: git(repo, "checkout", "-q", "-b", "feat/x", "--track", "origin/main"))
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("feat/x"), self.head(h))
        self.assertEqual(h.remote_ref("main"), main_before)

    def test_branch_tracking_a_local_branch_goes_to_origin(self) -> None:
        """Its configured remote is `.`: a push there succeeds and publishes nothing."""
        h = self.loop(_step, pre=lambda repo: git(repo, "checkout", "-q", "-b", "feat/x", "--track", "main"))
        self.assertEqual(git(h.repo, "config", "branch.feat/x.remote"), ".")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("feat/x"), self.head(h))

    def test_tag_with_the_name_of_the_branch_leaves_the_push_on_the_branch(self) -> None:
        h = self.loop(_step, pre=lambda repo: git(repo, "tag", "main"))
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.ov.current_branch(), "main")
        self.assertEqual(h.remote_ref("main"), self.head(h))


class TestCheckoutMovesDuringTheGate(PushCase):
    def test_new_branch_at_the_same_commit_is_not_published(self) -> None:
        def review(h: LoopHarness, _n: int) -> Optional[str]:
            git(h.repo, "checkout", "-q", "-b", "reviewer-scratch")
            return None

        h = self.loop(_step_and_continue, review=review)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self.assertEqual((h.remote_branches(), h.remote_ref("main")), (["main"], main_before))
        self.assertIn("moved from main to reviewer-scratch", h.out.getvalue())
        self.assertEqual(h.impl_turns(), 1, "the loop went on, on the wrong branch")
        self.assertTrue(h.ov.loop_failed)

    def test_fix_made_on_another_branch_is_not_published_there(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n == 2:
                git(h.repo, "checkout", "-q", "main")
            return _step(h, n)

        def review(_h: LoopHarness, n: int) -> Optional[str]:
            return "Critical: x\nOVERSEER_REVIEW: REJECTED\n" if n == 1 else None

        h = self.loop(turn, review=review, pre=lambda repo: git(repo, "checkout", "-q", "-b", "feat/x"))
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.review_turns(), 2)
        self.assertEqual((h.remote_branches(), h.remote_ref("main")), (["main"], main_before))
        self.assertTrue(h.ov.loop_failed)


class TestAgentSwitchesBranches(PushCase):
    def _starting_on_feature(self, turn: Callable[[LoopHarness], object], *, reply: str = "", **kwargs: object) -> LoopHarness:
        """A loop that the user starts on feat/x. The first implementation turn does this before it writes."""

        def first(h: LoopHarness, n: int) -> Optional[str]:
            if n == 1:
                turn(h)
            if n < 3:
                _step(h, n)
            return reply or None

        kwargs.setdefault("pre", lambda repo: git(repo, "checkout", "-q", "-b", "feat/x"))
        return self.loop(first, **kwargs)

    def _assert_refused(self, h: LoopHarness, *names: str) -> None:
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.review_turns(), 1)
        notice = next(line for line in h.out.getvalue().splitlines() if "Not pushed: " in line)
        for name in names:
            self.assertIn(name, notice)
        self.assertNotIn("the goal is reached", h.out.getvalue())

    def test_branch_that_was_there_before_gets_nothing_until_the_loop_runs_there(self) -> None:
        h = self._starting_on_feature(lambda h: git(h.repo, "checkout", "-q", "main"))
        before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self._assert_refused(h, "feat/x", "main")
        self.assertEqual((h.remote_branches(), h.remote_ref("main")), (["main"], before))
        approved = self.head(h)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("Pushed 1 commit to origin/main", h.out.getvalue())
        self.assertEqual(h.review_turns(), 2, "the approved commit was reviewed again")
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())

    def test_the_same_from_a_detached_head_and_without_gates(self) -> None:
        h = self._starting_on_feature(
            lambda h: git(h.repo, "checkout", "-q", "main"),
            pre=lambda repo: git(repo, "checkout", "-q", "--detach"),
            cross_review=False,
        )
        before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), before)
        self.assertIn("a detached HEAD", h.out.getvalue())
        self.assertTrue(h.ov.loop_failed)

    def test_branch_that_the_agent_created_is_published_in_every_step(self) -> None:
        h = self._starting_on_feature(
            lambda h: git(h.repo, "checkout", "-q", "-b", "feat/y"), reply="Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"
        )
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        self.assertEqual(h.review_turns(), 2)
        self.assertEqual(h.remote_branches(), ["feat/y", "main"])
        self.assertEqual(h.remote_ref("feat/y"), self.head(h))

    def test_new_branch_with_the_name_of_one_that_only_the_remote_has(self) -> None:
        """The user never fetched it, so nothing in the repository tells."""
        for fetched in (True, False):
            with self.subTest(fetched=fetched):

                def colleague(repo: pathlib.Path, fetched: bool = fetched) -> None:
                    git(repo.parent / "origin.git", "branch", "feat/y", "main")
                    if fetched:
                        git(repo, "fetch", "-q", "origin")
                    git(repo, "checkout", "-q", "-b", "feat/x")

                h = self._starting_on_feature(
                    lambda h: git(h.repo, "checkout", "-q", "--no-track", "-b", "feat/y"), pre=colleague, root=f"fetched-{fetched}"
                )
                before = h.remote_ref("feat/y")
                h.ov.run_autonomous_loop("Build feature", max_steps=1)
                self._assert_refused(h, "feat/x", "feat/y")
                self.assertEqual(h.remote_ref("feat/y"), before)

    def test_remote_that_does_not_tell_whether_it_has_the_branch(self) -> None:
        def turn(h: LoopHarness) -> None:
            git(h.repo, "checkout", "-q", "-b", "feat/y")
            h.origin.rename(h.origin.with_name("moved.git"))

        h = self._starting_on_feature(turn)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self._assert_refused(h, "feat/x", "feat/y")


class TestPushThatFails(PushCase):
    def test_failed_push_pauses_the_loop_and_keeps_the_commit(self) -> None:
        h = self.loop(_step_and_continue, pre=lambda repo: git(repo, "remote", "set-url", "origin", str(self.tmp / "gone.git")))
        before = self.head(h)
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self.assertEqual(h.impl_turns(), 1)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD~1"), before)
        self.assertIn("Not pushed: ", h.out.getvalue())
        self.assertTrue(h.ov.loop_failed)

    def test_missing_remote_is_named_and_a_directory_called_origin_does_not_replace_it(self) -> None:
        """Without the remote, git takes `origin` for a path and pushes into the directory."""

        def directory_instead_of_remote(repo: pathlib.Path) -> None:
            git(repo, "remote", "remove", "origin")
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo / "origin")], check=True)

        h = self.loop(_step, pre=directory_instead_of_remote)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("Not pushed: no remote is configured for `main` and there is no `origin`", h.out.getvalue())
        self.assertEqual(h.remote_branches(h.repo / "origin"), [])
        self.assertTrue(h.ov.loop_failed)


if __name__ == "__main__":
    unittest.main()
