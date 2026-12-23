"""What an automatic commit leaves out: work the user already had, what a read-only turn wrote, and `.overseer/`."""

from __future__ import annotations

import pathlib
import unittest
from typing import Optional

from overseer.providers import ProviderResult

from tests.helpers import LoopCase, git, idle, result


def _dirty_user_tree(repo: pathlib.Path) -> None:
    """What the user had before the loop: an untracked file with a secret, work in progress and a staged
    file."""
    (repo / "secret.env").write_text("API_KEY=sk-live-123\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\nuser WIP, not ready\n", encoding="utf-8")
    (repo / "staged.txt").write_text("staged by the user\n", encoding="utf-8")
    git(repo, "add", "staged.txt")


class TestPreexistingUserWork(LoopCase):
    def test_preexisting_untracked_file_is_not_pushed_when_agent_changes_nothing(self) -> None:
        h = self.harness(impl=idle, pre=_dirty_user_tree)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertNotIn("secret.env", h.remote_files("main"))

    def test_preexisting_user_work_is_not_pushed_with_the_agent_change(self) -> None:
        """Untracked, modified and staged."""
        h = self.harness(pre=_dirty_user_tree)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        published = set(h.remote_files("main"))
        self.assertEqual(published & {"secret.env", "staged.txt"}, set())
        self.assertEqual(h.remote_grep("user WIP, not ready"), [])

    def test_step_without_changes_on_a_dirty_tree_creates_no_commit_and_no_review(self) -> None:
        """Only the user's files are uncommitted: there is nothing to commit or review."""
        h = self.harness(impl=idle, pre=_dirty_user_tree)
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(h.review_turns(), 0)


class TestReadOnlyTurnWrites(LoopCase):
    def test_file_written_by_the_reviewer_is_not_committed_in_the_next_step(self) -> None:
        """The reviewer writes it while it approves step 1."""
        holder = {}

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            step = h.impl_turns()
            (h.repo / "feature.txt").write_text(f"v{step}\n", encoding="utf-8")
            signal = "CONTINUE" if step < 2 else "DONE"
            out.write_text(f"Suggested commit: feat: step {step}\nOVERSEER_NEXT: {signal}\n", encoding="utf-8")
            return result("codex", role, out)

        def reviewer_writes(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (holder["h"].repo / "reviewer-junk.txt").write_text("written by the reviewer\n", encoding="utf-8")
            out.write_text("OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        h = holder["h"] = self.harness(impl=impl, review=reviewer_writes)
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertNotIn("reviewer-junk.txt", git(h.repo, "log", "--format=", "--name-only").splitlines())
        self.assertNotIn("reviewer-junk.txt", h.remote_files("main"))

    def test_file_written_by_a_rejecting_reviewer_is_not_committed_as_the_fix(self) -> None:
        """The reviewer writes a file and rejects, and the fix turn changes nothing."""
        holder = {}

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            if h.impl_turns() == 1:
                (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
            out.write_text("Suggested commit: fix: address review\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        def reviewer(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            if h.review_turns() == 1:
                (h.repo / "reviewer-junk.txt").write_text("written by the reviewer\n", encoding="utf-8")
                out.write_text("Found an issue.\nOVERSEER_REVIEW: REJECTED\n", encoding="utf-8")
            else:
                out.write_text("OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        h = holder["h"] = self.harness(impl=impl, review=reviewer)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertNotIn("reviewer-junk.txt", git(h.repo, "log", "--format=", "--name-only").splitlines())
        self.assertNotIn("reviewer-junk.txt", h.remote_files("main"))


class TestStateDirNeverCommitted(LoopCase):
    GOAL = "Implement the ACME-SECRET-GOAL contract"

    def test_state_dir_already_tracked_is_not_committed_again(self) -> None:
        """An older version committed `.overseer/`, so git tracks session.json, which has the text of the
        goal."""

        def legacy_tracked_state(repo: pathlib.Path) -> None:
            (repo / ".overseer" / "runs").mkdir(parents=True)
            (repo / ".overseer" / "session.json").write_text('{"turns": [], "turn_count": 0}\n', encoding="utf-8")
            (repo / ".overseer" / "runs" / "turn-1-codex-prompt.md").write_text("old prompt\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "chore(overseer): autonomous step 1")
            git(repo, "push", "-q", "origin", "main")

        h = self.harness(impl=idle, pre=legacy_tracked_state)
        h.ov.run_autonomous_loop(self.GOAL, max_steps=1)
        self.assertEqual(h.remote_grep("ACME-SECRET-GOAL"), [])

    def test_existing_gitignore_inside_state_dir_does_not_expose_the_state(self) -> None:
        """An existing `.overseer/.gitignore` that ignores only `runs/`."""

        def own_marker(repo: pathlib.Path) -> None:
            (repo / ".overseer").mkdir()
            (repo / ".overseer" / ".gitignore").write_text("runs/\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "chore: ignore overseer runs")
            git(repo, "push", "-q", "origin", "main")

        h = self.harness(impl=idle, pre=own_marker)
        h.ov.run_autonomous_loop(self.GOAL, max_steps=1)
        self.assertEqual(h.remote_grep("ACME-SECRET-GOAL"), [])
        self.assertNotIn(".overseer/session.json", h.remote_files("main"))


if __name__ == "__main__":
    unittest.main()
