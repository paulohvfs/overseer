"""Where a push goes, what an automatic commit takes, and what the recovery patch holds."""

from __future__ import annotations

import os
import pathlib
import subprocess
import unittest
from typing import Optional

from overseer.providers import ProviderResult

from tests.helpers import LoopCase, LoopHarness, git, idle, install_hook, result


class TestPushTargetVariations(LoopCase):
    def test_feature_branch_with_unpushed_wip_goes_to_its_own_remote_branch(self) -> None:
        """The branch has a local commit of the user in progress."""

        def feature_with_wip(repo: pathlib.Path) -> None:
            git(repo, "checkout", "-q", "-b", "feature/experiment")
            (repo / "wip.txt").write_text("wip\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "WIP: private experiment")

        h = self.harness(pre=feature_with_wip)
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)
        self.assertEqual(h.remote_ref("feature/experiment"), git(h.repo, "rev-parse", "HEAD"))

    def test_first_push_to_an_empty_remote_creates_the_branch(self) -> None:
        empty = self.tmp / "empty.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(empty)], check=True)
        h = self.harness(pre=lambda repo: git(repo, "remote", "set-url", "origin", str(empty)))
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main", empty), git(h.repo, "rev-parse", "HEAD"))

    def test_local_master_is_not_pushed_to_main(self) -> None:
        """`default_branch` has its default value, "main"."""
        h = self.harness(pre=lambda repo: git(repo, "branch", "-m", "master"))
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)
        self.assertEqual(h.remote_ref("master"), git(h.repo, "rev-parse", "HEAD"))

    def test_detached_head_pushes_nothing(self) -> None:
        h = self.harness(pre=lambda repo: git(repo, "checkout", "-q", "--detach"))
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_branches(), ["main"])
        self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "main"))

    def test_branch_names_with_special_characters_are_pushed_as_is(self) -> None:
        for index, name in enumerate(("feat/ação-#1", "feat/a+b=c", "user@host/x", "feat/über.branch", "+plus")):
            with self.subTest(branch=name):
                h = LoopHarness(self.tmp / f"w{index}", pre=lambda repo, name=name: git(repo, "checkout", "-q", "-b", name))
                h.ov.run_autonomous_loop("Build feature", max_steps=1)
                self.assertEqual(h.remote_ref(name), git(h.repo, "rev-parse", "HEAD"))
                self.assertEqual(h.remote_branches(), sorted(["main", name]))


class TestCommitMissingVariations(LoopCase):
    def test_hook_failure_pushes_nothing_and_review_is_not_about_the_previous_head(self) -> None:
        """Nor does the review request name the commit of before as the work of the step."""
        h = self.harness(pre=lambda repo: install_hook(repo, "pre-commit", "exit 1"))
        old_head = git(h.repo, "rev-parse", "HEAD")
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)
        review_prompts = [text for _name, role, text in h.prompts if role in ("review", "re_review")]
        self.assertTrue(all(f"commit `{old_head}`" not in text for text in review_prompts))

    def test_no_commit_mode_never_pushes_local_commits(self) -> None:
        """Nor is HEAD, a local commit of the user, reviewed."""

        def local_wip(repo: pathlib.Path) -> None:
            (repo / "wip.txt").write_text("wip\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "wip: local only")

        h = self.harness(pre=local_wip, auto_commit=False)
        head = git(h.repo, "rev-parse", "HEAD")
        main_before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.remote_ref("main"), main_before)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        review_prompts = [text for _name, role, text in h.prompts if role in ("review", "re_review")]
        self.assertTrue(all(f"commit `{head}`" not in text for text in review_prompts))


class TestStateDirVariations(LoopCase):
    GOAL = "Implement the ACME-SECRET-GOAL contract"

    def test_marker_deleted_during_the_turn_is_restored_before_the_commit(self) -> None:
        holder = {}

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            h = holder["h"]
            (h.repo / ".overseer" / ".gitignore").unlink()
            (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
            out.write_text("Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        h = holder["h"] = self.harness(impl=impl)
        h.ov.run_autonomous_loop(self.GOAL, max_steps=1)
        self.assertEqual(git(h.repo, "show", "--name-only", "--format=", "HEAD").splitlines(), ["feature.txt"])
        self.assertEqual(h.remote_grep("ACME-SECRET-GOAL"), [])

    def test_state_dir_created_before_the_loop_without_marker_is_not_committed(self) -> None:
        """`overseer status` of an older version left it without the file that makes git ignore it."""

        def bare_state_dir(repo: pathlib.Path) -> None:
            (repo / ".overseer").mkdir()
            (repo / ".overseer" / "state.json").write_text("{}", encoding="utf-8")

        h = self.harness(pre=bare_state_dir)
        h.ov.run_autonomous_loop(self.GOAL, max_steps=1)
        self.assertEqual(git(h.repo, "show", "--name-only", "--format=", "HEAD").splitlines(), ["feature.txt"])

    def test_negation_patterns_do_not_unignore_the_state_dir(self) -> None:
        """In the .gitignore of the repository, in core.excludesFile and in .git/info/exclude."""

        def negations(repo: pathlib.Path) -> None:
            (repo / ".gitignore").write_text("!.overseer/\n!.overseer/**\n!*.json\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "chore: gitignore")
            git(repo, "push", "-q", "origin", "main")
            excludes = repo.parent / "excludes"
            excludes.write_text("!.overseer/\n!.overseer/session.json\n", encoding="utf-8")
            git(repo, "config", "core.excludesFile", str(excludes))
            (repo / ".git" / "info").mkdir(exist_ok=True)
            (repo / ".git" / "info" / "exclude").write_text("!.overseer/**\n", encoding="utf-8")

        h = self.harness(impl=idle, pre=negations)
        head = git(h.repo, "rev-parse", "HEAD")
        h.ov.run_autonomous_loop(self.GOAL, max_steps=1)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(h.calls, [("codex", "implement")])


class TestRecoveryPatchVariations(LoopCase):
    def test_failover_patch_restores_new_files_of_every_kind(self) -> None:
        """Directory with a space and an accent, empty, binary, executable, staged and then edited. `git
        apply` restores them in a clean tree."""
        holder = {}
        wanted = {
            "new_module.py": b"print('partial work')\n",
            "dir with space/arquivo ação.txt": "conteúdo\n".encode("utf-8"),
            "empty.txt": b"",
            "bin.dat": bytes(range(256)) * 4,
            "run.sh": b"#!/bin/sh\necho hi\n",
            "staged_then_edited.txt": b"a\nb\n",
            "README.md": b"# Demo\nedited\n",
        }

        def limited(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            repo = holder["h"].repo
            for name, content in wanted.items():
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"a\n" if name == "staged_then_edited.txt" else content)
            git(repo, "add", "staged_then_edited.txt")
            (repo / "staged_then_edited.txt").write_bytes(wanted["staged_then_edited.txt"])
            (repo / "run.sh").chmod(0o755)
            return ProviderResult("codex", role, "RATE_LIMIT", 1, out, pathlib.Path(f"{out}.log"), reason="limit")

        def takeover(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("Took over.\n", encoding="utf-8")
            return result("antigravity", role, out)

        h = holder["h"] = self.harness(impl=limited, review=takeover, auto_push=False)
        outcome = h.ov.ask("Write the module", role="implement")
        self.assertIsNotNone(outcome.recovery_patch)
        assert outcome.recovery_patch is not None
        git(h.repo, "reset", "-q", "--hard")
        git(h.repo, "clean", "-qfd", "-e", ".overseer")
        git(h.repo, "apply", str(outcome.recovery_patch))
        for name, content in wanted.items():
            with self.subTest(file=name):
                self.assertEqual((h.repo / name).read_bytes(), content)
        self.assertTrue(os.access(h.repo / "run.sh", os.X_OK))


if __name__ == "__main__":
    unittest.main()
