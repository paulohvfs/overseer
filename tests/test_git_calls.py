"""How Overseer runs git (never waiting for a person, never forever) and what a loop does when the
automatic commit fails."""

from __future__ import annotations

import os
import pathlib
import shlex
import shutil
import subprocess
import time
import unittest
from typing import Any, Callable, List, Optional
from unittest import mock

from overseer import orchestrator
from overseer.state import branch_in
from tests.helpers import LoopHarness, git, install_hook, is_running
from tests.test_tree_tracking import TrackingCase

FAILING_HOOK = "echo 'lint failed' >&2\nexit 1"


@unittest.skipUnless(os.name == "posix", "process groups and shell hooks")
class TestGitNeverWaits(TrackingCase):
    def test_git_past_its_timeout_is_ended_with_its_children_and_leaves_no_lock(self) -> None:
        pidfile = self.tmp / "hook.pid"
        h = self.harness()
        install_hook(h.repo, "pre-commit", f"sleep 60 &\necho $! > {shlex.quote(str(pidfile))}\nwait")
        (h.repo / "README.md").write_text("changed\n", encoding="utf-8")
        rc, _, err = h.ov._git("commit", "-a", "-m", "x", timeout=1)
        self.assertEqual(rc, 124)
        self.assertIn("git commit timed out", err)
        self.assertFalse((h.repo / ".git" / "index.lock").exists())
        pid = int(pidfile.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 5
        while is_running(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(is_running(pid), "the process the hook started is still running")

    def test_process_left_in_the_background_by_a_hook_does_not_hold_the_commit(self) -> None:
        pidfile = self.tmp / "hook.pid"
        h = self.harness()
        install_hook(h.repo, "post-commit", f"sleep 60 &\necho $! > {shlex.quote(str(pidfile))}")
        (h.repo / "README.md").write_text("changed\n", encoding="utf-8")
        try:
            rc, _, err = h.ov._git("commit", "-a", "-m", "x", timeout=20)
            self.assertEqual((rc, err), (0, ""))
            self.assertTrue(is_running(int(pidfile.read_text(encoding="utf-8"))), "it is not Overseer's to end")
        finally:
            os.kill(int(pidfile.read_text(encoding="utf-8")), 9)

    def test_git_does_not_read_the_terminal(self) -> None:
        h = self.harness()
        saved = os.dup(0)
        read_fd, write_fd = os.pipe()  # a terminal where nobody types
        os.dup2(read_fd, 0)
        os.close(read_fd)
        try:
            rc, _, err = h.ov._git("hash-object", "--stdin", timeout=5)
        finally:
            os.close(write_fd)
            os.dup2(saved, 0)
            os.close(saved)
        self.assertEqual((rc, err), (0, ""))

    def test_git_cannot_ask_for_credentials(self) -> None:
        h = self.harness()
        git(h.repo, "config", "alias.probe", '!echo "$GIT_TERMINAL_PROMPT $$"; ps -o tty= -p $$')
        prompt, tty = h.ov._git("probe")[1].splitlines()
        self.assertEqual(prompt.split()[0], "0")
        self.assertIn(tty.strip(), ("?", "??", "-"), "git still has a terminal to prompt on")

    def test_ctrl_c_ends_the_running_git(self) -> None:
        h = self.harness()
        started: List["subprocess.Popen[bytes]"] = []

        class Interrupted(subprocess.Popen):  # type: ignore[type-arg]
            def communicate(self, *_args: object, **_kwargs: object) -> tuple:
                started.append(self)
                raise KeyboardInterrupt

        git(h.repo, "config", "alias.hang", "!sleep 60")
        with mock.patch.object(orchestrator.subprocess, "Popen", Interrupted):
            with self.assertRaises(KeyboardInterrupt):
                h.ov._git("hang")
        self.assertIsNotNone(started[0].returncode)


class TestGitWhileAWorktreeGoesAway(TrackingCase):
    def codes(self, h: LoopHarness, goes: Callable[[], Any], *command: str) -> List[int]:
        """How each try of a command ends when what the first one stumbles over goes away after it."""
        once, codes = h.ov._git_once, []

        def git_once(*args: str, **more: Any) -> "subprocess.CompletedProcess[bytes]":
            done = once(*args, **more)
            codes.append(done.returncode)
            goes()
            return done

        with mock.patch.object(h.ov, "_git_once", git_once):
            h.ov._git(*command)
        return codes

    def test_the_command_runs_again(self) -> None:
        h = self.harness()
        known = h.repo / ".git" / "worktrees"
        known.write_bytes(b"")  # no folder can be made in it, as while another git takes it away with the last worktree
        self.assertEqual(self.codes(h, lambda: known.is_file() and known.unlink(), "worktree", "add", "-q", "--detach", str(self.tmp / "copy")), [128, 0])
        git(h.repo, "branch", "done")
        (known / "copy" / "commondir").write_bytes(b"")  # half of it is gone already
        self.assertEqual(self.codes(h, lambda: shutil.rmtree(known / "copy", ignore_errors=True), "branch", "-D", "done"), [128, 0])

    def test_it_ends_when_that_does_not_help_and_any_other_failure_is_told_at_once(self) -> None:
        h = self.harness()
        for said, times in (b"fatal: Invalid path '/bay/.git/worktrees/copy': No such file or directory\n", 3), (b"fatal: Invalid path '/bay/.git/worktrees': No such file or directory\n", 3), (b"fatal: invalid reference: bay\n", 1):
            failed = subprocess.CompletedProcess([], 128, b"", said)
            with self.subTest(said=said), mock.patch.object(h.ov, "_git_once", return_value=failed) as once:
                self.assertEqual((h.ov._git("switch", "bay"), once.call_count), ((128, "", said.decode().strip()), times))


class TestGitThatCannotRun(TrackingCase):
    def test_it_is_a_failed_command_and_not_an_exception(self) -> None:
        h = self.harness()
        rc, _, err = h.ov._git("commit", "--allow-empty", "-m", "a\0b")
        self.assertEqual(rc, 127)
        self.assertIn("git could not run", err)
        with mock.patch.dict(os.environ, {"PATH": str(self.tmp / "nothing-here")}):
            self.assertEqual(h.ov._git("status")[0], 127)
            self.assertIsNone(h.ov._tree_status())

    def test_loop_reports_it_and_leaves_the_work_for_the_next_commit(self) -> None:
        h = self.loop(lambda h, n: (h.repo / "step.txt").write_text("1\n", encoding="utf-8") and None)
        popen = subprocess.Popen

        def refusing(cmd: "list[str]", **kwargs: object) -> "subprocess.Popen[bytes]":
            if "commit" in cmd:
                raise OSError(7, "Argument list too long")
            return popen(cmd, **kwargs)  # type: ignore[call-overload]

        with mock.patch.object(orchestrator.subprocess, "Popen", refusing):
            h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("git commit failed: git could not run: [Errno 7] Argument list too long", h.out.getvalue())
        self.assertEqual(h.ov._dirty_agent_paths(), ["step.txt"])


class TestCommitMessage(TrackingCase):
    def _commit(self, reply: str) -> str:
        h = self.loop(lambda h, n: (h.repo / "step.txt").write_text("1\n", encoding="utf-8") and reply)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        return git(h.repo, "log", "-1", "--format=%B")

    def test_control_characters_of_the_reply_stay_out(self) -> None:
        reply = "Suggested commit: feat:\tadd\0 \x1b[1mx\x1b[0m\x07\x7f\nOVERSEER_NEXT: DONE\n"
        self.assertEqual(self._commit(reply), "feat: add x")

    def test_message_made_of_nothing_else_is_no_message(self) -> None:
        self.assertEqual(self._commit("Suggested commit: \0\x07\nOVERSEER_NEXT: DONE\n"), "chore(overseer): autonomous step 1")


class TestFailedCommit(TrackingCase):
    def _step(self, h: LoopHarness, n: int) -> Optional[str]:
        (h.repo / f"step{n}.txt").write_text(f"{n}\n", encoding="utf-8")
        return "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"

    def _assert_paused(self, h: LoopHarness, *, turns: int, reviews: int) -> None:
        self.assertEqual((h.impl_turns(), h.review_turns()), (turns, reviews))
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("The run stops here", h.out.getvalue())

    def test_work_of_a_failed_commit_is_committed_and_reviewed_by_the_next_run(self) -> None:
        h = self.loop(self._step, pre=lambda repo: install_hook(repo, "pre-commit", FAILING_HOOK))
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self._assert_paused(h, turns=1 + orchestrator.HOOK_TRIES, reviews=0)
        self.assertIn("lint failed", h.out.getvalue())
        (h.repo / ".git" / "hooks" / "pre-commit").unlink()
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed, h.out.getvalue())
        self.assertEqual(self.committed(h), [*(f"step{n}.txt" for n in range(1, 3 + orchestrator.HOOK_TRIES))])
        self.assertEqual(h.review_turns(), 1)
        self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))

    def test_hook_that_never_ends_pauses_the_loop(self) -> None:
        h = self.loop(self._step, pre=lambda repo: install_hook(repo, "pre-commit", "exec sleep 60"))
        with mock.patch.object(orchestrator, "GIT_TIMEOUT_SECONDS", 2):
            h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self._assert_paused(h, turns=1, reviews=0)
        self.assertIn("git commit timed out after 2 s", h.out.getvalue())

    def test_files_that_cannot_be_added_pause_the_loop(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            (h.repo / ".git" / "index.lock").write_text("", encoding="utf-8")
            return self._step(h, n)

        h = self.loop(turn)
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self._assert_paused(h, turns=1, reviews=0)
        self.assertIn("git add failed", h.out.getvalue())

    def test_failed_commit_of_a_verify_fix_pauses_the_loop(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n == 2:
                (h.repo / "ok").write_text("", encoding="utf-8")
                install_hook(h.repo, "pre-commit", FAILING_HOOK)
            return self._step(h, n)

        h = self.loop(turn, verify_command="test -f ok")
        before = h.remote_ref("main")
        h.ov.run_autonomous_loop("Build feature", max_steps=3)
        self._assert_paused(h, turns=2 + orchestrator.HOOK_TRIES, reviews=0)
        self.assertEqual(h.remote_ref("main"), before)

    def test_git_that_cannot_tell_the_status_is_a_failed_commit_and_not_a_clean_tree(self) -> None:
        h = self.harness()
        h.ov.store.set_agent_paths(["feature.txt"], git(h.repo, "rev-parse", "HEAD"))
        (h.repo / ".git" / "index").write_bytes(b"not an index")
        self.assertEqual(h.ov._dirty_agent_paths(), ["feature.txt"])
        self.assertIsNone(h.ov._commit_tree("Suggested commit: feat: x", 1, color=False))
        self.assertIn("git commit failed", h.out.getvalue())

    def test_push_that_never_ends_is_ended_at_its_own_limit(self) -> None:
        h = self.loop(self._step, pre=lambda repo: install_hook(repo, "pre-push", "exec sleep 60"))
        with mock.patch.object(orchestrator, "GIT_PUSH_TIMEOUT_SECONDS", 1):
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("Not pushed: git push timed out after 1 s", h.out.getvalue())


class TestWhatGitNeedNotBeAsked(TrackingCase):
    """Starting git takes longer than what it does then, and a turn asks it a hundred questions."""

    def assert_same_as_git(self, repo: pathlib.Path, *, known: bool) -> None:
        said = git(repo, "symbolic-ref", "--quiet", "HEAD", check=False)
        self.assertEqual(branch_in(repo), said if known else "")
        h = self.h.ov if repo == self.h.repo else None
        if h:
            self.assertEqual(h._head_ref(), said or orchestrator.DETACHED)

    def test_the_branch(self) -> None:
        self.h = self.harness()
        repo = self.h.repo
        self.assert_same_as_git(repo, known=True)
        git(repo, "tag", "main")  # `--short` would name it in another way then
        self.assert_same_as_git(repo, known=True)
        git(repo, "switch", "-q", "-c", "feat/a-ção")
        self.assert_same_as_git(repo, known=True)
        git(repo, "pack-refs", "--all")
        self.assert_same_as_git(repo, known=True)
        git(repo, "worktree", "add", "-q", "-b", "side", str(self.tmp / "side"))
        self.assert_same_as_git(self.tmp / "side", known=True)
        git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/main")
        for place in (repo, self.tmp / "side"):
            git(place, "symbolic-ref", "HEAD", "refs/heads/alias")
            self.assert_same_as_git(place, known=False)  # it is `main` that is checked out
        git(repo, "switch", "-q", "--detach", "main")
        self.assert_same_as_git(repo, known=False)
        git(repo, "switch", "-q", "--orphan", "empty")
        self.assert_same_as_git(repo, known=True)
        self.assertEqual(branch_in(self.tmp), "")  # no repository
        with mock.patch.dict(os.environ, {"GIT_DIR": str(repo / ".git" / "worktrees" / "side"), "GIT_WORK_TREE": str(self.tmp / "side")}):
            self.assert_same_as_git(self.tmp / "side", known=False)

    def test_a_question_about_commits_is_asked_once(self) -> None:
        h = self.harness()
        first = h.ov.head_sha()
        git(h.repo, "commit", "-q", "--allow-empty", "-m", "second")
        second = h.ov.head_sha()
        with mock.patch.object(h.ov, "_git_bytes", side_effect=h.ov._git_bytes) as asked:
            for _ in range(2):
                self.assertTrue(h.ov._is_ancestor(first, second))
                self.assertFalse(h.ov._is_ancestor(second, first))
                self.assertEqual(h.ov._common_base(first, second), first)
            self.assertEqual(asked.call_count, 3)
            for _ in range(2):  # no such commit yet
                self.assertFalse(h.ov._is_settled("1" * 40, second))
            self.assertEqual(asked.call_count, 5)

    def test_what_may_change_is_asked_again(self) -> None:
        h = self.harness()
        first = h.ov.head_sha()
        git(h.repo, "branch", "moves")
        git(h.repo, "commit", "-q", "--allow-empty", "-m", "second")
        second = h.ov.head_sha()
        self.assertFalse(h.ov._is_ancestor(second, "refs/heads/moves"))
        git(h.repo, "branch", "-f", "moves")
        self.assertTrue(h.ov._is_ancestor(second, "refs/heads/moves"))
        # A shallow clone does not know that the one was built on the other until it gets the rest
        (h.repo / ".git" / "shallow").write_text(f"{second}\n", encoding="utf-8")
        self.assertFalse(h.ov._is_ancestor(first, second))
        (h.repo / ".git" / "shallow").unlink()
        self.assertTrue(h.ov._is_ancestor(first, second))


if __name__ == "__main__":
    unittest.main()
