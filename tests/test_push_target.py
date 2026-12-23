"""Where the automatic push goes, and what the loop says when it fails."""

from __future__ import annotations

import pathlib
import subprocess
import unittest
from typing import Optional

from overseer.providers import ProviderResult

from tests.helpers import LoopCase, git, result


def _on_feature_branch(repo: pathlib.Path) -> None:
    git(repo, "checkout", "-q", "-b", "feat/x")


class TestPushTargetBranch(LoopCase):
    def test_branch_switch_during_review_does_not_publish_the_commit_on_another_branch(self) -> None:
        """The reviewer leaves `main` checked out, and approves the commit made on feat/x."""
        holder = {}

        def reviewer_switches(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            git(holder["h"].repo, "checkout", "-q", "main")
            out.write_text("OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        h = holder["h"] = self.harness(pre=_on_feature_branch, review=reviewer_switches)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)

    def test_branch_switch_during_verify_does_not_publish_the_commit_on_another_branch(self) -> None:
        """The same when the verify command changes the branch, without a review."""
        h = self.harness(pre=_on_feature_branch, verify_command="git checkout -q main", cross_review=False)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)

    def test_tag_with_the_same_name_as_the_branch_does_not_change_the_push_target(self) -> None:
        """No branch `heads/<branch>` is created on the remote."""

        def branch_and_tag(repo: pathlib.Path) -> None:
            git(repo, "checkout", "-q", "-b", "release")
            git(repo, "tag", "release")

        h = self.harness(pre=branch_and_tag)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertNotIn("heads/release", h.remote_branches())


class TestPushRemote(LoopCase):
    def _fork(self) -> pathlib.Path:
        fork = self.tmp / "fork.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(fork)], check=True)
        return fork

    def test_branch_tracking_another_remote_is_not_published_on_origin(self) -> None:
        """It goes to the remote that is configured, or nowhere."""
        fork = self._fork()

        def tracks_fork(repo: pathlib.Path) -> None:
            git(repo, "remote", "add", "fork", str(fork))
            git(repo, "checkout", "-q", "-b", "feat/x")
            git(repo, "push", "-q", "-u", "fork", "feat/x")

        h = self.harness(pre=tracks_fork)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_branches(), ["main"])

    def test_remote_push_default_is_respected(self) -> None:
        fork = self._fork()

        def push_default(repo: pathlib.Path) -> None:
            git(repo, "remote", "add", "fork", str(fork))
            git(repo, "config", "remote.pushDefault", "fork")
            git(repo, "checkout", "-q", "-b", "feat/x")

        h = self.harness(pre=push_default)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_branches(), ["main"])


class TestPushFailure(LoopCase):
    def test_rejected_push_is_not_reported_as_success(self) -> None:
        def remote_moved_ahead(repo: pathlib.Path) -> None:
            other = repo.parent / "other"
            subprocess.run(["git", "clone", "-q", str(repo.parent / "origin.git"), str(other)], check=True)
            git(other, "config", "user.name", "Other")
            git(other, "config", "user.email", "other@example.com")
            (other / "theirs.txt").write_text("theirs\n", encoding="utf-8")
            git(other, "add", "-A")
            git(other, "commit", "-q", "-m", "theirs")
            git(other, "push", "-q", "origin", "main")

        h = self.harness(pre=remote_moved_ahead)
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("push failed", h.out.getvalue())
        self.assertEqual(h.exit_code(outcomes), 1)

    def test_missing_origin_remote_is_not_reported_as_success(self) -> None:
        h = self.harness(pre=lambda repo: git(repo, "remote", "remove", "origin"))
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("push failed", h.out.getvalue())
        self.assertEqual(h.exit_code(outcomes), 1)


if __name__ == "__main__":
    unittest.main()
