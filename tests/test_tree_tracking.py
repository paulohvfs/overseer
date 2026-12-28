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
from unittest import mock

from overseer.orchestrator import GitDidNotAnswer
from overseer.providers import ProviderResult
from overseer.state import OverseerStore

from tests.helpers import Harness, LoopCase, LoopHarness, git, init_repo, install_hook, result

Turn = Callable[[LoopHarness, int], Optional[str]]


def write(h: LoopHarness, name: str, text: str = "x\n") -> None:
    (h.repo / name).write_text(text, encoding="utf-8")


def commit_file(repo: pathlib.Path, name: str, text: str = "x\n") -> None:
    """A commit of the user, published when the repository has a remote."""
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"add {name}")
    git(repo, "push", "-q", "origin", "HEAD")


class TestGoingToAnotherCommit(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.h = Harness(pathlib.Path(folder.name), lambda *_: None)
        self.repo = self.h.repo
        for name in ("pier.txt", "quay.txt"):
            commit_file(self.repo, name, "old\n")
        git(self.repo, "switch", "-q", "-c", "side")
        for name in ("lamp é.txt", "bell.txt", "pier.txt"):
            commit_file(self.repo, name, "new\n")
        git(self.repo, "switch", "-q", "main")

    def put(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")

    def status(self) -> str:
        return git(self.repo, "-c", "core.quotePath=false", "status", "--porcelain")

    def test_files_that_are_the_same_there_are_not_in_the_way(self) -> None:
        for command in (("switch", "--no-guess", "side"), ("merge", "--ff-only", "--quiet", "side")):
            with self.subTest(command[0]):
                for name in ("lamp é.txt", "bell.txt", "pier.txt"):
                    self.put(name, "new\n")
                self.put("quay.txt", "mine\n")  # the same at both, so git leaves it alone
                self.put("own.txt", "mine\n")
                self.assertEqual(self.h.ov._go_to("side", *command), ("", []))
                self.assertEqual((self.h.head(), self.status()), (git(self.repo, "rev-parse", "side"), "M quay.txt\n?? own.txt"))
                git(self.repo, "switch", "-q", "main")

    def test_one_that_differs_is_named_and_everything_stays_as_it_is(self) -> None:
        self.put("lamp é.txt", "new\n")
        self.put("bell.txt", "mine\n")
        self.put("pier.txt", "mine\n")
        before = self.h.head(), self.status()
        problem, others = self.h.ov._go_to("side", "switch", "--no-guess", "side")
        self.assertIn("would be overwritten", problem)
        self.assertEqual((others, self.h.head(), self.status()), (["bell.txt", "pier.txt"], *before))
        self.assertEqual((self.repo / "bell.txt").read_text(encoding="utf-8"), "mine\n")

    @unittest.skipIf(os.name == "nt", "there is no such permission")
    def test_one_that_only_may_run_differs(self) -> None:
        self.put("bell.txt", "new\n")
        (self.repo / "bell.txt").chmod(0o755)
        self.assertEqual(self.h.ov._go_to("side", "switch", "--no-guess", "side")[1], ["bell.txt"])

    def test_nothing_stays_in_the_index_when_git_does_not_go_for_another_reason(self) -> None:
        self.put("bell.txt", "new\n")
        problem, others = self.h.ov._go_to("side", "switch", "--no-guess", "nowhere")
        self.assertIn("nowhere", problem)
        self.assertEqual((others, self.status()), ([], "?? bell.txt"))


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
        self.assertIn("1 file from earlier turns goes into the next commit", h.out.getvalue())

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
        self.assertIn("a Git repository of its own", h.out.getvalue())
        self.assertIn("nested/", h.out.getvalue())

    def test_nested_repository_that_was_there_already_is_not_announced(self) -> None:
        def clone(repo: pathlib.Path) -> None:
            (repo / "clone").mkdir()
            git(repo / "clone", "init", "-q")

        h = self.loop(lambda h, _n: write(h, "feature.txt"), pre=clone)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertNotIn("a Git repository of its own", h.out.getvalue())


class TestFileThatTheUserAndAnAgentChanged(TrackingCase):
    """A commit takes a file whole, so the edits of the user in it go in only after a second run said yes."""

    BOTH = "You and an agent both changed "
    VERIFY = "may also have what changed while the checks or a hook ran, by them or by you, in files the agents changed too: "

    def _pause_first(self, h: LoopHarness, n: int) -> Optional[str]:
        if n > 1:
            return write(h, "other.txt")
        write(h, "README.md", "agent\n")
        write(h, "a.txt", "agent\n")
        return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

    def _run(self, h: LoopHarness, max_steps: int = 1) -> str:
        """What one more loop prints."""
        seen = len(h.out.getvalue())
        h.ov.run_autonomous_loop("Build feature", max_steps=max_steps)
        return h.out.getvalue()[seen:]

    def _edit_both(self, h: LoopHarness) -> None:
        git(h.repo, "checkout", "-q", "--", "README.md")
        write(h, "README.md", "private notes\n")
        write(h, "a.txt", "agent\nWIP\n")

    def _assert_paused(self, h: LoopHarness, printed: str, names: str, head: str) -> None:
        self.assertIn(self.BOTH + names + ",", printed)
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
        self.assertNotIn("Committed", printed)
        self.assertNotIn("the goal is reached", printed)

    def test_the_loop_pauses_before_the_commit_and_the_next_run_lets_the_edits_go_in(self) -> None:
        def turn(h: LoopHarness, n: int) -> None:
            if n == 1:
                write(h, "README.md", (h.repo / "README.md").read_text(encoding="utf-8") + "by the agent\n")
                write(h, "own.txt")

        h = self.loop(turn, pre=lambda repo: (repo / "README.md").write_text("# Demo\nuser WIP\n", encoding="utf-8") and None)
        head = git(h.repo, "rev-parse", "HEAD")
        self._assert_paused(h, self._run(h), "README.md", head)
        self.assertEqual((h.review_turns(), h.remote_ref("main")), (0, head))
        self.assertEqual(self.status(h), ["M README.md", "?? own.txt"])

        self.assertNotIn(self.BOTH, self._run(h))
        self.assertFalse(h.ov.loop_failed)
        self.assertEqual(self.committed(h), ["README.md", "own.txt"])
        self.assertEqual(git(h.repo, "show", "HEAD:README.md"), "# Demo\nuser WIP\nby the agent")
        self.assertEqual((h.review_turns(), h.remote_ref("main")), (1, git(h.repo, "rev-parse", "HEAD")))

    def test_what_the_user_takes_out_after_the_pause_is_asked_about_once_more(self) -> None:
        h = self.loop(lambda h, n: write(h, "README.md", "WIP\nagent\n") if n == 1 else None, pre=lambda repo: (repo / "README.md").write_text("WIP\n", encoding="utf-8") and None)
        head = git(h.repo, "rev-parse", "HEAD")
        self._run(h)
        write(h, "README.md", "agent\n")
        self._assert_paused(h, self._run(h), "README.md", head)
        self._run(h)
        self.assertEqual(git(h.repo, "show", "HEAD:README.md"), "agent")

    def _commit_the_first_hunk(self, h: LoopHarness, name: str) -> None:
        subprocess.run(["git", "-C", str(h.repo), "add", "-p", name], input=b"y\nn\n", capture_output=True, check=True)
        git(h.repo, "commit", "-q", "-m", "only the edits of the user")
        self.assertEqual(self.status(h)[0], f"M {name}")

    def test_when_the_user_commits_only_his_part_the_rest_is_still_the_agents(self) -> None:
        lines = "".join(f"line {i}\n" for i in range(20))

        def pre(repo: pathlib.Path) -> None:
            commit_file(repo, "doc.txt", lines)
            (repo / "doc.txt").write_text("WIP\n" + lines, encoding="utf-8")

        for finished in (True, False):
            with self.subTest(the_turn_finished=finished):

                def turn(h: LoopHarness, n: int, finished: bool = finished) -> Optional[str]:
                    if n == 1:
                        write(h, "doc.txt", "WIP\n" + lines + "agent\n")
                        write(h, "code.txt")
                    return None if finished or n > 1 else "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

                h = self.loop(turn, pre=pre, root=f"finished-{finished}")
                self.assertEqual(self.BOTH + "doc.txt," in self._run(h), finished)
                self._commit_the_first_hunk(h, "doc.txt")
                if not finished:  # nothing was asked about the edits in it yet
                    self.assertIn(self.BOTH + "doc.txt,", self._run(h))
                self.assertNotIn("of yours", self._run(h))
                self.assertEqual((h.ov.loop_failed, self.committed(h), self.status(h)), (False, ["code.txt", "doc.txt"], []))
                self.assertEqual(h.remote_grep("agent"), ["doc.txt"])

    def _assert_the_rest_waits(self, h: LoopHarness, line: str) -> None:
        """The loop asks about doc.txt once, and what the agent wrote there goes up with a review."""
        self.assertIn(self.BOTH + "doc.txt,", self._run(h))
        self.assertNotIn("of yours", self._run(h))
        self.assertEqual((h.ov.loop_failed, h.review_turns(), self.status(h)), (False, 1, []))
        self.assertEqual(h.remote_grep(line), ["doc.txt"])

    def _leave_a_line(self, root: str) -> LoopHarness:
        """An agent wrote the last line of doc.txt, and asked something."""
        lines = "".join(f"line {i}\n" for i in range(20))

        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n > 1:
                return None
            write(h, "doc.txt", lines + "by the agent\n")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

        h = self.loop(turn, pre=lambda repo: commit_file(repo, "doc.txt", lines) and None, root=root)
        self._run(h)
        return h

    def test_when_the_user_commits_only_what_he_added_after_the_turn_the_rest_is_still_the_agents(self) -> None:
        for committed_after in (False, True):
            with self.subTest(the_user_commits_the_rest_too=committed_after):
                h = self._leave_a_line(f"own-{committed_after}")
                write(h, "doc.txt", "by the user\n" + (h.repo / "doc.txt").read_text(encoding="utf-8"))
                self._commit_the_first_hunk(h, "doc.txt")
                if not committed_after:
                    self._assert_the_rest_waits(h, "by the agent")
                    continue
                self.assertIn(self.BOTH + "doc.txt,", self._run(h))
                git(h.repo, "commit", "-q", "-a", "-m", "the rest, which is the agent's")
                self._run(h)
                self.assertEqual((h.ov.loop_failed, h.review_turns()), (False, 1))

    def test_what_others_change_in_the_file_does_not_make_the_rest_the_users(self) -> None:
        h = self._leave_a_line("pull")
        other = h.repo.parent / "colleague"
        git(h.repo.parent, "clone", "-q", git(h.repo, "remote", "get-url", "origin"), str(other))
        git(other, "config", "user.name", "Colleague")
        git(other, "config", "user.email", "colleague@example.com")
        commit_file(other, "doc.txt", "by a colleague\n" + (other / "doc.txt").read_text(encoding="utf-8"))
        git(h.repo, "pull", "-q", "--rebase", "--autostash", "origin", "main")
        self._assert_the_rest_waits(h, "by the agent")

    def test_what_is_recognised_in_a_commit(self) -> None:
        h = self.loop(lambda _h, _n: None)
        (h.repo / ".gitattributes").write_text("crlf.txt text eol=crlf\n", encoding="utf-8")
        (h.repo / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
        write(h, "run.sh", "echo\n")
        (h.repo / "run.sh").chmod(0o700)
        (h.repo / "link").symlink_to("run.sh")
        module = init_repo(h.repo / "module")
        names = ["crlf.txt", "run.sh", "link", "module/repo"]
        left = {name: h.ov._path_signature(name) for name in names}
        git(h.repo, "add", "-A")
        git(h.repo, "commit", "-q", "-m", "all as it is")
        self.assertEqual(git(h.repo, "cat-file", "-s", "HEAD:crlf.txt"), "8")
        first = git(h.repo, "rev-parse", "HEAD")
        (h.repo / "crlf.txt").write_bytes(b"three\r\n")
        write(h, "run.sh", "echo 2\n")
        (h.repo / "link").unlink()
        (h.repo / "link").symlink_to("crlf.txt")
        git(module, "commit", "-q", "--allow-empty", "-m", "more")
        git(h.repo, "commit", "-q", "-a", "-m", "all changed")
        for name in names:
            with self.subTest(name):
                self.assertTrue(h.ov._is_there_as(first, name, {left[name], None}))
                self.assertFalse(h.ov._is_there_as("HEAD", name, {left[name], None}))

    def test_what_the_user_does_after_committing_all_of_the_agents_work_is_the_users(self) -> None:
        for name in ("as the agent left it", "as the verify command left it", "that the agent had deleted"):
            with self.subTest(name):

                def turn(h: LoopHarness, n: int, name: str = name) -> Optional[str]:
                    if n > 1:
                        return write(h, "other.txt")
                    if name == "that the agent had deleted":
                        (h.repo / "shared.txt").unlink()
                    else:
                        write(h, "shared.txt", "by the agent\n")
                    return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

                h = self.loop(turn, root=name, pre=lambda repo: commit_file(repo, "shared.txt", "first\n") and None)
                self._run(h)
                if name == "as the verify command left it":
                    write(h, "shared.txt", "formatted\n")
                    h.ov.store.set_verify_signatures({"shared.txt": h.ov._path_signature("shared.txt")})
                elif name == "that the agent had deleted":
                    write(h, "shared.txt", "by the user\n")
                git(h.repo, "commit", "-q", "-a", "-m", "by the user")
                write(h, "shared.txt", "user WIP\n")
                self.assertIn("1 changed file of yours", self._run(h))
                self.assertEqual((h.ov.loop_failed, self.committed(h), self.status(h)), (False, ["other.txt"], ["M shared.txt"]))

    def test_when_git_has_lost_the_commit_that_the_agent_worked_on(self) -> None:
        def amended(h: LoopHarness) -> None:
            git(h.repo, "commit", "-q", "--amend", "--allow-empty", "-m", "reworded")
            git(h.repo, "reflog", "expire", "--expire=now", "--all")
            git(h.repo, "gc", "-q", "--prune=now")

        def made_again(h: LoopHarness) -> None:
            origin = git(h.repo, "remote", "get-url", "origin")
            shutil.rmtree(h.repo / ".git")
            shutil.copytree(init_repo(h.repo.parent / "again") / ".git", h.repo / ".git")
            git(h.repo, "remote", "add", "origin", origin)

        for lose in (amended, made_again):
            for committed in (False, True):
                with self.subTest(lose.__name__, the_user_committed_the_work=committed):
                    h = self.loop(self._pause_first, root=f"{lose.__name__}-{committed}", auto_push=False, pre=lambda repo: git(repo, "commit", "-q", "--allow-empty", "-m", "user") and None)
                    self._run(h)
                    if committed:
                        git(h.repo, "add", "-A")
                    lose(h)
                    self.assertNotIn("did not answer", self._run(h))
                    self.assertEqual((h.ov.loop_failed, h.review_turns(), self.status(h)), (False, 1, []))

    def test_a_question_that_git_does_not_answer_before_a_turn(self) -> None:
        """A loop stops there. A prompt goes on, and what is new since the last record counts as the agent's."""
        h = self.loop(self._pause_first)
        self._run(h)
        since = h.ov.store.get_agent_paths()[1]
        git(h.repo, "commit", "-q", "-a", "-m", "by the user")
        head, ask = git(h.repo, "rev-parse", "HEAD"), h.ov._git_bytes
        for command, began in {"status": since, "rev-parse": since}.items():

            def fails(*args: str, command: str = command, **kwargs: object) -> "subprocess.CompletedProcess[bytes]":
                return subprocess.CompletedProcess(args, 128, b"", b"injected") if command in args else ask(*args, **kwargs)  # type: ignore[arg-type]

            with self.subTest(command), mock.patch.object(h.ov, "_git_bytes", side_effect=fails):
                self.assertEqual(h.ov._new_turn(["codex"])["head"], began)
                h.ov._user_paths = set()
                with self.assertRaises(GitDidNotAnswer):
                    h.ov._new_turn(["codex"])
                h.ov._user_paths = None
        h.ov.store.set_agent_paths([], "")
        with mock.patch.object(h.ov, "_git_bytes", side_effect=lambda *args, **kwargs: fails(*args, command="rev-parse", **kwargs)):
            self.assertEqual(h.ov._new_turn(["codex"])["head"], head)  # the branches tell it too

    def test_what_the_user_commits_of_the_agents_work_is_reviewed_once(self) -> None:
        h = self.loop(self._pause_first)
        self._run(h)
        git(h.repo, "commit", "-q", "-a", "-m", "by the user")
        user = git(h.repo, "rev-parse", "HEAD")
        self.assertIn("1 earlier commit since", self._run(h))  # told before a turn, and it chooses who works
        self.assertEqual((h.review_turns(), h.ov.loop_failed), (1, False))
        self.assertIn(user, git(h.repo, "rev-list", re.findall(r"the commits `([^`]+)`", h.prompts[-1][2])[0]))

        commit_file(h.repo, "a.txt", "by the user, of what was approved\n")
        self._run(h)
        self.assertEqual(h.review_turns(), 1)

    def test_what_the_user_commits_and_publishes_of_it(self) -> None:
        """On the branch where this one is pushed to, or the default one, it is out. On another it is a backup."""
        for branch, waits in {"main": False, "trunk": False, "by-hand": True}.items():
            with self.subTest(branch):
                h = self.loop(self._pause_first, root=branch)
                self._run(h)
                git(h.repo, "commit", "-q", "-a", "-m", "by the user")
                git(h.repo, "push", "-q", "origin", f"main:refs/heads/{branch}")
                if branch == "trunk":
                    git(h.repo, "remote", "set-head", "origin", "trunk")
                h.ov._hold_commits_of_the_user()
                user = [git(h.repo, "rev-parse", "HEAD")]
                self.assertEqual([record["commits"] for record in h.ov.store.get_pending_reviews()], [user] if waits else [])

    def test_when_an_older_version_did_not_note_since_when_the_files_are_there(self) -> None:
        h = self.loop(self._pause_first)
        self._run(h)
        h.ov.store._put(agent_paths_at=None)
        h.ov.store.set_agent_paths(["a.txt", "README.md"], git(h.repo, "rev-parse", "HEAD"))
        self.assertIsNone(h.ov.store.agent_paths_since())
        git(h.repo, "commit", "-q", "-a", "-m", "by the user")
        paths = h.ov.store.get_agent_paths(), h.ov.store.get_agent_signatures()
        h.ov._hold_commits_of_the_user()
        self.assertEqual(len(h.ov.store.get_pending_reviews()), 1)

        h.ov.store.set_pending_reviews([], {})  # what was on any branch of a remote was out then
        h.ov.store.set_agent_paths(*paths[0], paths[1])
        h.ov.store._put(agent_paths_at=None)
        git(h.repo, "push", "-q", "origin", "main:refs/heads/by-hand")
        h.ov._hold_commits_of_the_user()
        self.assertEqual(h.ov.store.get_pending_reviews(), [])

    def test_what_the_user_or_others_did_to_the_same_files_before_is_not_of_it(self) -> None:
        """The user throws the agent's work away and goes on where the file had been changed already."""

        def other_branch(h: LoopHarness) -> None:
            git(h.repo, "switch", "-q", "mine")

        def merge(h: LoopHarness) -> None:
            commit_file(h.repo, "b.txt")
            git(h.repo, "reset", "-q", "--hard", "HEAD")
            git(h.repo, "merge", "-q", "--no-edit", "origin/theirs")

        def users(repo: pathlib.Path) -> None:
            for branch in ("theirs", "mine"):
                git(repo, "switch", "-q", "-c", branch, "main")
                (repo / "a.txt").write_text(f"{branch}\n", encoding="utf-8")
                git(repo, "add", "a.txt")
                with mock.patch.dict(os.environ, GIT_COMMITTER_DATE="1700000000 +0000"):
                    git(repo, "commit", "-q", "-m", branch)
            git(repo, "push", "-q", "origin", "theirs")
            git(repo, "switch", "-q", "main")

        for go_on in (other_branch, merge):
            with self.subTest(go_on.__name__):
                h = self.loop(self._pause_first, root=go_on.__name__, pre=users)
                self._run(h)
                (h.repo / "a.txt").unlink()
                git(h.repo, "checkout", "-q", "README.md")
                go_on(h)
                h.ov._hold_commits_of_the_user()
                self.assertEqual(h.ov.store.get_pending_reviews(), [])

    def test_what_has_the_agents_work_is_held_whatever_its_date(self) -> None:
        def users(repo: pathlib.Path) -> None:
            git(repo, "switch", "-q", "-c", "mine")
            (repo / "a.txt").write_text("older\n", encoding="utf-8")
            git(repo, "add", "a.txt")
            with mock.patch.dict(os.environ, GIT_COMMITTER_DATE="1600000000 +0000"):
                git(repo, "commit", "-q", "-m", "older")
            git(repo, "switch", "-q", "main")

        for date, branch in (("1700000000 +0000", "main"), ("", "mine")):  # a date that is made up, and a true one on an older commit
            with self.subTest(branch):
                h = self.loop(self._pause_first, root=branch, pre=users)
                self._run(h)
                left = (h.repo / "a.txt").read_text(encoding="utf-8")
                (h.repo / "a.txt").unlink()
                git(h.repo, "switch", "-q", branch)
                write(h, "a.txt", left)
                git(h.repo, "add", "a.txt")
                with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": date} if date else {}):
                    git(h.repo, "commit", "-q", "-m", "of the agent")
                h.ov._hold_commits_of_the_user()
                self.assertEqual([record["commits"] for record in h.ov.store.get_pending_reviews()], [[git(h.repo, "rev-parse", "HEAD")]])

    def test_an_old_date_is_told_from_the_commit_and_not_from_the_disk(self) -> None:
        def goes_on_editing(h: LoopHarness) -> None:
            write(h, "a.txt", "agent\nand more\n")

        def has_it_not_on_disk(h: LoopHarness) -> None:
            git(h.repo, "update-index", "--skip-worktree", "a.txt")
            (h.repo / "a.txt").unlink()

        for then in (goes_on_editing, has_it_not_on_disk):
            with self.subTest(then.__name__):
                h = self.loop(self._pause_first, root=then.__name__)
                self._run(h)
                git(h.repo, "add", "a.txt")
                with mock.patch.dict(os.environ, GIT_COMMITTER_DATE="1600000000 +0000"):
                    git(h.repo, "commit", "-q", "-m", "with an old date")
                git(h.repo, "commit", "-q", "-a", "-m", "with its own")
                then(h)
                h.ov._hold_commits_of_the_user()
                held = sorted(git(h.repo, "rev-parse", "HEAD", "HEAD~1").split())
                self.assertEqual([record["commits"] for record in h.ov.store.get_pending_reviews()], [held])

    def test_of_older_commits_only_those_with_the_agents_work_are_held(self) -> None:
        """The agent took a file from a branch of the user, or deleted one, which the user committed with an old date."""
        def turn(h: LoopHarness, n: int) -> str:
            (h.repo / "a.txt").unlink()
            git(h.repo, "checkout", "mine", "--", "b.txt")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

        def users(repo: pathlib.Path) -> None:
            commit_file(repo, "a.txt", "of the user\n")
            git(repo, "push", "-q", "origin", "HEAD")
            git(repo, "switch", "-q", "-c", "mine")
            with mock.patch.dict(os.environ, GIT_COMMITTER_DATE="1600000000 +0000"):
                for name in ("first.txt", "b.txt", "last.txt"):
                    (repo / name).write_text(f"{name}\n", encoding="utf-8")
                    git(repo, "add", name)
                    git(repo, "commit", "-q", "-m", name)
            git(repo, "switch", "-q", "main")

        h = self.loop(turn, pre=users)
        self._run(h)
        git(h.repo, "reset", "-q", "--hard")
        git(h.repo, "switch", "-q", "mine")
        with mock.patch.dict(os.environ, GIT_COMMITTER_DATE="1600000001 +0000"):
            git(h.repo, "rm", "-q", "a.txt")
            git(h.repo, "commit", "-q", "-m", "without a.txt")
        h.ov._hold_commits_of_the_user()
        held = sorted(git(h.repo, "rev-parse", "HEAD", "HEAD~2").split())
        self.assertEqual([record["commits"] for record in h.ov.store.get_pending_reviews()], [held])

    def test_the_rest_of_a_new_file_is_still_the_agents(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n > 1:
                return None
            write(h, "new.txt", "first\nsecond\n")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

        h = self.loop(turn)
        self._run(h)
        commit_file(h.repo, "new.txt", "first\n")  # as `git add -N` and `git add -p` do it
        write(h, "new.txt", "first\nsecond\n")
        self.assertNotIn("of yours", self._run(h))
        self.assertEqual((h.ov.loop_failed, self.status(h), git(h.repo, "show", "HEAD:new.txt")), (False, [], "first\nsecond"))

    def test_what_the_user_took_out_of_the_repository_stays_out(self) -> None:
        for who in ("the agent", "the user"):

            def turn(h: LoopHarness, n: int, who: str = who) -> Optional[str]:
                if n > 1:
                    return write(h, "other.txt")
                write(h, "a.txt", "agent\n")
                if who == "the user":
                    write(h, "local.env", "agent\n")
                else:
                    git(h.repo, "rm", "-q", "--cached", "local.env")
                return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

            with self.subTest(taken_out_by=who):
                h = self.loop(turn, root=who, pre=lambda repo: commit_file(repo, "local.env", "key\n") and None)
                self._run(h)
                if who == "the user":
                    git(h.repo, "rm", "-q", "--cached", "local.env")
                git(h.repo, "commit", "-q", "-m", "not in the repository")
                self.assertIn("1 changed file of yours", self._run(h))
                self.assertEqual((h.ov.loop_failed, self.committed(h), self.status(h)), (False, ["a.txt", "other.txt"], ["?? local.env"]))

    def test_when_git_does_not_answer_before_a_prompt_what_the_user_committed_still_waits(self) -> None:
        h = self.loop(lambda h, n: write(h, f"f{n}.txt") if n < 3 else None)
        h.ov.ask("Write f1.txt", role="implement")
        git(h.repo, "add", "f1.txt")
        git(h.repo, "commit", "-q", "-m", "by the user")
        user = git(h.repo, "rev-parse", "HEAD")
        with mock.patch.object(h.ov, "_hold_commits_of_the_user", side_effect=GitDidNotAnswer("injected")):
            h.ov.ask("Write f2.txt", role="implement")
        self.assertEqual([record["commits"] for record in h.ov.store.get_pending_reviews()], [[user]])

    def test_what_the_user_commits_between_two_prompts_is_reviewed_by_the_next_loop(self) -> None:
        h = self.loop(lambda h, n: write(h, f"f{n}.txt") if n < 3 else None)
        h.ov.ask("Write f1.txt", role="implement")
        git(h.repo, "add", "f1.txt")
        git(h.repo, "commit", "-q", "-m", "by the user")
        user = git(h.repo, "rev-parse", "HEAD")
        h.ov.ask("Write f2.txt", role="implement")
        self._run(h)
        self.assertEqual(h.review_turns(), 1)
        self.assertIn(user, git(h.repo, "rev-list", re.findall(r"the commits `([^`]+)`", h.prompts[-1][2])[0]))

    def test_approved_work_that_the_user_commits_by_hand_is_not_reviewed_again(self) -> None:
        h = self.loop(lambda h, n: write(h, "a.txt") if n == 1 else None, auto_commit=False)
        self._run(h)
        self.assertEqual((h.review_turns(), h.ov.loop_failed), (1, False))
        git(h.repo, "add", "a.txt")
        git(h.repo, "commit", "-q", "-m", "by the user")
        self._run(h)
        self.assertEqual((h.review_turns(), h.ov.loop_failed), (1, False))

    def test_what_the_user_commits_beside_the_agents_work_is_not_reviewed(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            git(repo, "switch", "-q", "-c", "topic")
            commit_file(repo, "topic.txt", "by the user\n")
            git(repo, "switch", "-q", "main")
            commit_file(repo, "a.txt", "by the user\n")

        def turn(h: LoopHarness, n: int) -> Optional[str]:
            if n > 1:
                return None
            write(h, "a.txt", "agent\n")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"

        for name, command in {
            "merge": ("merge", "-q", "--no-ff", "--no-edit", "topic"),
            "rebase": ("rebase", "-q", "--autostash", "topic"),
            "amend": ("commit", "-q", "--amend", "-m", "with another message"),
            "commit": ("commit", "-q", "--allow-empty", "-m", "nothing"),
        }.items():
            with self.subTest(name):
                h = self.loop(turn, pre=pre, root=name)
                self._run(h)
                git(h.repo, *command)
                self.assertEqual(git(h.repo, "status", "--porcelain"), "M a.txt")
                h.ov._hold_commits_of_the_user()
                self.assertEqual(h.ov.store.get_pending_reviews(), [])
                git(h.repo, "commit", "-q", "-a", "-m", "all")
                h.ov._hold_commits_of_the_user()
                self.assertEqual([record["commits"] for record in h.ov.store.get_pending_reviews()], [[git(h.repo, "rev-parse", "HEAD")]])

    def test_edits_made_after_the_agents_pause_the_loop_before_a_turn(self) -> None:
        h = self.loop(self._pause_first)
        self._run(h)
        head = git(h.repo, "rev-parse", "HEAD")
        self._edit_both(h)
        self._assert_paused(h, self._run(h), "README.md, a.txt", head)
        self.assertEqual(h.impl_turns(), 1)

        write(h, "a.txt", "agent\nWIP 2\n")  # the yes of the next run is to what was there at the pause
        self._assert_paused(h, self._run(h), "a.txt", head)
        self.assertEqual(h.impl_turns(), 1)

        self._run(h)
        self.assertEqual(self.committed(h), ["README.md", "a.txt", "other.txt"])
        self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "agent\nWIP 2")

    def test_a_fix_turn_in_a_file_with_edits_of_the_user_is_not_committed(self) -> None:
        def turn(h: LoopHarness, n: int) -> None:
            write(h, "feature.txt", f"v{n}\n")
            if n == 2:
                write(h, "README.md", "WIP\nagent\n")

        def review(h: LoopHarness, _n: int) -> str:
            return "Critical: x\nOVERSEER_REVIEW: REJECTED\n"

        h = self.loop(turn, review=review, pre=lambda repo: (repo / "README.md").write_text("WIP\n", encoding="utf-8") and None)
        printed = self._run(h)
        self.assertIn(self.BOTH + "README.md,", printed)
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual((h.impl_turns(), h.review_turns()), (2, 1))
        self.assertEqual(self.committed(h), ["feature.txt"])
        self.assertEqual(git(h.repo, "show", "HEAD:feature.txt"), "v1")
        self.assertNotIn("feature.txt", h.remote_files())

    def test_without_an_edit_the_loop_goes_on(self) -> None:
        h = self.loop(self._pause_first)
        for _ in range(2):
            self._run(h)
        self.assertEqual(self.committed(h), ["README.md", "a.txt", "other.txt"])
        self.assertNotIn(self.BOTH, h.out.getvalue())

    def test_a_turn_that_leaves_the_files_alone_does_not_make_the_edits_the_agents(self) -> None:
        def turn(h: LoopHarness, n: int) -> Optional[str]:
            return self._pause_first(h, 1) if n == 1 else write(h, f"other{n}.txt")

        h = self.loop(turn)
        h.ov.ask("Edit both", role="implement")
        write(h, "a.txt", "agent\nWIP\n")
        h.ov.ask("Something else", role="implement")
        self.assertIn(self.BOTH + "a.txt,", self._run(h))

    def test_what_the_user_had_there_before_a_prompt_is_still_told_by_the_next_loop(self) -> None:
        for name, later in {"as the agent left it": None, "as it was before": "WIP\n"}.items():
            with self.subTest(name):
                h = self.loop(self._pause_first, root=name, pre=lambda repo: (repo / "README.md").write_text("WIP\n", encoding="utf-8") and None)
                h.ov.ask("Edit both", role="implement")
                if later:
                    write(h, "README.md", later)
                self.assertIn(self.BOTH + "README.md,", self._run(h))

    def test_with_automatic_commits_off_there_is_nothing_to_ask(self) -> None:
        h = self.loop(self._pause_first, auto_commit=False)
        self._run(h)
        self._edit_both(h)
        self.assertNotIn(self.BOTH, self._run(h))
        self.assertEqual(h.impl_turns(), 2)

    def test_a_hook_that_rewrites_the_files_and_refuses_the_commit_is_not_the_user(self) -> None:
        def pre(repo: pathlib.Path) -> None:
            install_hook(repo, "pre-commit", "test -f .git/formatted && exit 0; touch .git/formatted; echo formatted >> feature.txt; exit 1")

        h = self.loop(lambda h, n: write(h, "feature.txt") if n == 1 else None, pre=pre)
        for _ in range(2):
            self._run(h)
        self.assertEqual(git(h.repo, "show", "HEAD:feature.txt"), "x\nformatted")
        self.assertNotIn(self.BOTH, h.out.getvalue())

    def test_state_of_a_version_that_kept_only_the_names_does_not_pause(self) -> None:
        h = self.loop(self._pause_first)
        self._run(h)
        state = h.ov.store.load_state()
        self.assertEqual(sorted(state.pop("agent_signatures")), ["README.md", "a.txt"])
        h.ov.store.save_state(state)
        self._edit_both(h)
        self.assertNotIn(self.BOTH, self._run(h))
        self.assertEqual(self.committed(h), ["README.md", "a.txt", "other.txt"])

    # ----- a verify command that changes files, as one with a formatter does

    FORMATTER = "echo formatted >> a.txt; echo formatted >> README.md"

    def test_a_verify_command_that_formats_does_not_pause_the_loop(self) -> None:
        def turn(h: LoopHarness, n: int) -> str:
            write(h, "a.txt", f"v{n}\n")
            return f"OVERSEER_NEXT: {'CONTINUE' if n < 3 else 'DONE'}\n"

        h = self.loop(turn, verify_command=self.FORMATTER)
        printed = self._run(h, max_steps=3)
        self.assertNotIn(self.BOTH, printed)
        self.assertEqual((h.impl_turns(), h.ov.loop_failed), (3, False))
        self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "v3")
        # README.md is of no agent: it is never committed. a.txt is told of in the two commits after a verify.
        self.assertEqual(self.committed(h), ["a.txt"])
        self.assertEqual(printed.count(self.VERIFY + "a.txt"), 2)

        # What the last one left there is not the user's in the next loop either.
        printed = self._run(h)
        self.assertNotIn(self.BOTH, printed)
        self.assertEqual(h.impl_turns(), 4)
        self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "v4")

    def test_what_the_verify_command_left_is_told_of_in_one_commit_only(self) -> None:
        h = self.loop(lambda h, n: write(h, "a.txt", f"v{n}\n"), verify_command=self.FORMATTER)
        self._run(h)
        h.ov.config.run_verify = False
        self.assertEqual([self.VERIFY in self._run(h) for _ in range(2)], [True, False])
        self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "v3")

    def test_a_hook_that_changes_the_files_without_adding_them_does_not_pause_the_loop(self) -> None:
        def turn(h: LoopHarness, n: int) -> str:
            write(h, "a.txt", f"v{n}\n")
            return f"OVERSEER_NEXT: {'CONTINUE' if n % 2 else 'DONE'}\n"

        for name in ("pre-commit", "post-commit", "pre-push"):
            with self.subTest(name):
                h = self.loop(turn, root=name, pre=lambda repo, name=name: install_hook(repo, name, "echo formatted >> a.txt"))  # type: ignore[misc]
                printed = self._run(h, max_steps=2) + self._run(h, max_steps=2)
                self.assertNotIn(self.BOTH, printed)
                self.assertEqual((h.impl_turns(), h.ov.loop_failed), (4, False))
                self.assertEqual(printed.count(self.VERIFY + "a.txt"), 3)
                self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "v4")

    def test_what_a_verify_command_that_was_interrupted_changed_does_not_pause_the_loop(self) -> None:
        h = self.loop(lambda h, n: write(h, "a.txt", f"v{n}\n"), verify_command=self.FORMATTER + "; sleep 30")
        asked = h.ov._stop_is_requested

        def interrupt() -> bool:
            if h.impl_turns() == 1 and "formatted" in (h.repo / "a.txt").read_text(encoding="utf-8"):
                raise KeyboardInterrupt
            return asked()

        with mock.patch.object(h.ov, "_stop_is_requested", interrupt), self.assertRaises(KeyboardInterrupt):
            self._run(h)
        h.ov.config.verify_command = ""
        self.assertNotIn(self.BOTH, self._run(h))
        self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "v2")

    def test_edits_that_the_user_had_before_the_verify_command_stay_the_users(self) -> None:
        def turn(h: LoopHarness, n: int) -> str:
            if n == 1:
                write(h, "b.txt")
                return "OVERSEER_NEXT: CONTINUE\n"
            write(h, "README.md", "agent\n")
            return "OVERSEER_NEXT: DONE\n"

        h = self.loop(turn, verify_command=self.FORMATTER, pre=lambda repo: (repo / "README.md").write_text("WIP\n", encoding="utf-8") and None)
        printed = self._run(h, max_steps=2)
        self.assertIn(self.BOTH + "README.md,", printed)
        self.assertEqual((h.impl_turns(), h.ov.loop_failed), (2, True))
        self.assertEqual(self.committed(h), ["b.txt"])

    def test_an_edit_made_after_the_verify_command_pauses_the_loop(self) -> None:
        def turn(h: LoopHarness, n: int) -> None:
            write(h, "a.txt", f"v{n}\n")

        h = self.loop(turn, verify_command=self.FORMATTER)
        self._run(h)
        write(h, "a.txt", "WIP\n")
        self.assertIn(self.BOTH + "a.txt,", self._run(h))
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(git(h.repo, "show", "HEAD:a.txt"), "v1")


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
        self.assertNotIn("the goal is reached", h.out.getvalue())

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
            "merge of what it made on an older commit": [
                ("commit", "-q", "-m", "a"),
                ("worktree", "add", "-q", "-b", "older", "../older", "HEAD~2"),
                ("-C", "../older", "commit", "-q", "--allow-empty", "-m", "b"),
                ("merge", "-q", "--no-ff", "--no-edit", "older"),
            ],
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

    def test_what_the_user_did_while_the_verify_command_ran_pauses_the_next_loop(self) -> None:
        def turn(h: LoopHarness, n: int) -> None:
            write(h, f"f{n}.txt")
            if n == 2:
                self._commit_all(h, "f2.txt")

        h = self.loop(turn, verify_command="echo private > mine.txt")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertFalse(h.ov.loop_failed)
        h.ov.config.run_verify = False
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("1 file that changed while the checks or a hook ran stays as it is", h.out.getvalue())
        self.assertIn("has files that you had not committed, or that the checks or a hook had changed: mine.txt.", h.out.getvalue())
        self.assertTrue(h.ov.loop_failed)
        self.assertNotIn("mine.txt", h.remote_files())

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
                self.assertEqual(re.findall(r"Still in the repository, although the step took them out of the index: (\S+)\. ", h.out.getvalue()), sorted(kept))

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
                self.assertIn("Still in the repository, although the step took them out of the index: a.txt. ", h.out.getvalue())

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
                    self.assertEqual("does not ignore them: .env\n" in h.out.getvalue(), untracked)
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
        self.assertIn("The review does not count", h.out.getvalue())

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
        self.assertIn("Files changed while Codex was only to read (explore): stray.txt", h.out.getvalue())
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
