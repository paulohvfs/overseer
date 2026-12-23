"""The loop finds what a step changed whatever the user's git configuration says about `git status`."""

from __future__ import annotations

import unittest

from tests.helpers import LoopCase, git, idle


class TestChangeDetectionIgnoresUserGitConfig(LoopCase):
    def test_status_branch_config_does_not_make_a_clean_tree_look_dirty(self) -> None:
        """On a clean tree: no commit, and no review spent."""
        h = self.harness(impl=idle, pre=lambda repo: git(repo, "config", "status.branch", "true"))
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)

    def test_new_file_is_committed_even_with_show_untracked_files_off(self) -> None:
        h = self.harness(pre=lambda repo: git(repo, "config", "status.showUntrackedFiles", "no"), auto_push=False)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("feature.txt", git(h.repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines())


if __name__ == "__main__":
    unittest.main()
