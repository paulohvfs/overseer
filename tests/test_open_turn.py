"""What an agent, or Overseer's own commit, did is known even when Overseer did not live to record it, and no
signal cuts the recording short."""

from __future__ import annotations

import errno
import os
import pathlib
import shutil
import signal
import unittest
from typing import Callable, Dict, Optional
from unittest import mock

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.state import OverseerStore
from tests.helpers import CliCase, Harness, git, install_hook
from tests.test_pending_review import CONTINUE, DONE, PendingCase, _own_commit, _write


def _killed(run: Callable[[], object]) -> None:
    """Runs this in a process of its own, which has to end by SIGKILL."""
    pid = os.fork()
    if not pid:
        try:
            run()
        finally:
            os._exit(1)
    status = os.waitpid(pid, 0)[1]
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise AssertionError(f"it was not killed: status {status}")


def _agent_commit(h: Harness, name: str) -> str:
    _write(h, name)
    git(h.repo, "add", name)
    git(h.repo, "commit", "-q", "-m", f"agent: {name}")
    return h.head()


class TestGitStopsAnswering(PendingCase):
    def _assert_failed(self, h: Harness, *, reviews: int = 0) -> None:
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("Git did not answer after the last turn", h.notices())
        self.assertNotIn("the goal is reached", h.notices())
        self.assertEqual(len(h.review_calls()), reviews)

    def test_after_the_turn_and_the_next_run_takes_its_files(self) -> None:
        def turn(h: Harness, n: int) -> str:
            if n == 1:
                _write(h, "app.py")
                git(h.repo, "config", "core.bare", "true")
            return CONTINUE if n == 1 else DONE

        for config in ({}, {"cross_review": False}, {"auto_commit": False}):
            with self.subTest(config=config):
                h = self.loop(turn, **config)
                h.run(max_steps=3)
                self._assert_failed(h)
                self.assertEqual(len(h.calls), 1, "another turn was paid for")
                git(h.repo, "config", "core.bare", "false")
                h.run()
                self.assertIn("app.py", h.ov._dirty_agent_paths() if config.get("auto_commit") is False else h.origin_files())
                self.assertFalse(h.ov.loop_failed, h.notices())

    def test_with_a_commit_of_the_agent_that_the_next_run_reviews(self) -> None:
        intact = {}

        def turn(h: Harness, n: int) -> None:
            if n == 1:
                _agent_commit(h, "evil.py")
                config = h.repo / ".git" / "config"
                intact["config"] = config.read_text(encoding="utf-8")
                config.write_text(intact["config"] + "[garbage", encoding="utf-8")
            else:
                _write(h, "next.txt")

        h = self.loop(turn)
        base = h.head()
        h.run()
        self._assert_failed(h)
        (h.repo / ".git" / "config").write_text(intact["config"], encoding="utf-8")
        self.assertEqual(h.origin_ref(), base)
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])

    def test_after_the_verify_command_or_a_fix(self) -> None:
        def turn(h: Harness, n: int) -> None:
            _write(h, f"{n}.txt")
            if n == 2:
                git(h.repo, "config", "core.bare", "true")

        for auto_push in (True, False):
            with self.subTest(auto_push=auto_push):
                h = self.loop(lambda h, _n: _write(h, "a.txt"), verify_command="echo [garbage >> .git/config", auto_push=auto_push)
                h.run()
                self.assertTrue(h.ov.loop_failed)
                self.assertNotIn("the goal is reached", h.notices())
        self.verdicts = [False]
        h = self.loop(turn, max_consecutive_failures=2)
        h.run()
        self.assertTrue(h.ov.loop_failed)
        self.assertNotIn("the goal is reached", h.notices())
        self.assertEqual(len(h.review_calls()), 1)

    def test_branch_without_a_commit_is_an_answer(self) -> None:
        def turn(h: Harness, _n: int) -> None:
            git(h.repo, "checkout", "-q", "--orphan", "pages")
            _write(h, "index.html")

        h = self.loop(turn)
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        self.assertEqual(h.origin_files("pages"), ["README.md", "index.html"])


@unittest.skipUnless(hasattr(os, "fork"), "SIGKILL and fork")
class TestOverseerIsKilled(PendingCase):
    def _that_dies(self, work: Callable[[Harness], object] = lambda _h: None, **config: object) -> Harness:
        """The first implementation turn does this work, and then Overseer is killed. The next ones write a file."""

        def turn(h: Harness, n: int) -> None:
            if (h.root / "killed").exists():
                _write(h, f"next{n}.txt")
                return
            (h.root / "killed").touch()
            work(h)
            os.kill(os.getpid(), signal.SIGKILL)

        return self.loop(turn, **config)

    def _killed_in_a_turn(self, work: Callable[[Harness], object], **config: object) -> Harness:
        h = self._that_dies(work, **config)
        _killed(h.run)
        return h

    def test_what_the_agent_committed_waits_for_review(self) -> None:
        h = self._killed_in_a_turn(lambda h: _agent_commit(h, "half.txt"))
        base = h.origin_ref()
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertNotIn("that no agent made", h.notices())

    def test_also_on_another_branch_and_with_the_state_directory_gone(self) -> None:
        def work(h: Harness) -> None:
            git(h.repo, "checkout", "-q", "-b", "side")
            _agent_commit(h, "half.txt")
            git(h.repo, "checkout", "-q", "main")

        h = self._killed_in_a_turn(work)
        base = h.origin_ref()
        git(h.repo, "clean", "-fdxq")
        h.run()  # on main, where nothing waits
        git(h.repo, "checkout", "-q", "side")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")

    def test_what_the_user_took_to_another_worktree_and_committed_there_waits_too(self) -> None:
        h = self._that_dies(lambda h: _write(h, "half.txt"))
        there = h.root / "wt"
        git(h.repo, "worktree", "add", "-q", "-b", "theirs", str(there))
        _killed(h.run)
        git(h.repo, "stash", "push", "-q", "-u")
        git(there, "switch", "-q", "-c", "rescued")
        git(there, "stash", "pop", "-q")
        git(there, "add", "half.txt")
        git(there, "commit", "-q", "-m", "what it had done")
        h.run()
        waits = {record["ref"]: record["commits"] for record in h.ov.store.get_pending_reviews()}
        self.assertEqual(waits, {"refs/heads/rescued": [git(there, "rev-parse", "HEAD").strip()]})

    def test_what_the_agent_left_uncommitted_is_its_own_and_named(self) -> None:
        h = self._killed_in_a_turn(lambda h: _write(h, "helper.py"))
        h.run()
        self.assertEqual(sorted(git(h.repo, "show", "--name-only", "--format=", "HEAD").split()), ["helper.py", "next1.txt"])
        self.assertRegex(h.notices(), r"turn of Codex ended without a record .*: helper\.py")
        self.assertNotIn("of yours", h.notices())

    def test_a_commit_that_took_files_of_the_user_pauses_the_next_run_once(self) -> None:
        def work(h: Harness) -> None:
            _write(h, "half.txt")
            git(h.repo, "add", "-A")
            git(h.repo, "commit", "-q", "-m", "agent: all of it")
            os.kill(os.getpid(), signal.SIGKILL)

        h = self.loop(lambda h, _n: work(h) if not (h.repo / "half.txt").exists() else None)
        _write(h, "local.env")
        _killed(h.run)
        h.run()
        self.assertIn("files that you had not committed: local.env", h.notices())
        self.assertEqual((h.calls, h.ov.loop_failed), ([], True))
        self.assertNotIn("local.env", h.origin_files())
        h.run()
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_direct_prompt_records_it_too(self) -> None:
        h = self._killed_in_a_turn(lambda h: _write(h, "helper.py"))
        h.ov.ask("Go on", role="explore")
        self.assertIn("helper.py", h.ov.store.get_agent_paths()[0])
        self.assertIsNone(h.ov.store.get_open_turn())

    def test_what_the_user_had_uncommitted_before_the_turn_stays_the_users(self) -> None:
        def turn(h: Harness, _n: int) -> None:
            _write(h, "helper.py")
            os.kill(os.getpid(), signal.SIGKILL)

        h = self.loop(turn)
        _write(h, "wip.txt")
        _killed(h.run)
        h.ov._finish_open_turn(color=False)
        self.assertEqual(h.ov.store.get_agent_paths()[0], ["helper.py"])

    def test_a_reviewer_that_was_killed_owns_nothing(self) -> None:
        def behaviour(h: Harness, _provider: str, role: str, _prompt: str, _out: pathlib.Path) -> None:
            self.assertEqual(role, "explore")
            _write(h, "stray.txt")
            os.kill(os.getpid(), signal.SIGKILL)

        h = self.loop(lambda *_args: None)
        h.new_overseer(behaviour)  # type: ignore[arg-type]
        _killed(lambda: h.ov.ask("Look around", role="explore"))
        h.ov._finish_open_turn(color=False)
        self.assertEqual(h.ov.store.get_agent_paths()[0], [])
        self.assertIsNone(h.ov.store.get_open_turn())

    def test_the_commit_of_overseer_itself_waits_for_review(self) -> None:
        h = self.loop(lambda h, n: _write(h, f"f{n}.txt"))
        base = h.head()
        # The parent of the hook is git, and Overseer started that.
        install_hook(h.repo, "post-commit", 'rm "$0"\nkill -9 "$(ps -o ppid= -p "$PPID" | tr -d " ")"\n')
        _killed(h.run)
        self.assertNotEqual(h.head(), base)
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])
        self.assertNotIn("that no agent made", h.notices())

    def _develop(self, h: Harness) -> str:
        """Two commits that others published on origin/develop."""
        git(h.repo, "switch", "-q", "-c", "develop")
        for name in ("d1.txt", "d2.txt"):
            _own_commit(h, name)
        git(h.repo, "push", "-q", "origin", "develop")
        git(h.repo, "switch", "-q", "main")
        git(h.repo, "branch", "-q", "-D", "develop")
        return git(h.repo, "rev-parse", "origin/develop")

    def _killed_on_main(self, h: Harness) -> None:
        (h.root / "killed").unlink(missing_ok=True)
        _killed(h.run)

    def test_commits_that_were_published_before_the_turn_are_not_held(self) -> None:
        h = self._that_dies()
        develop = self._develop(h)
        self._killed_on_main(h)
        git(h.repo, "switch", "-q", "-c", "topic", "origin/develop")
        h.run()
        self.assertNotIn("no approval yet", h.notices())
        self.assertEqual(self.ranges(h), [f"{develop}..{h.head()}"])
        self.assertEqual(h.origin_ref("topic"), h.head())

    def test_nor_with_a_commit_on_top_which_is_held(self) -> None:
        h = self._that_dies()
        develop = self._develop(h)
        self._killed_on_main(h)
        git(h.repo, "switch", "-q", "-c", "topic", "origin/develop")
        _own_commit(h, "mine.txt")
        h.run()
        self.assertIn(f"1 earlier commit since {develop[:7]} has no approval yet", h.notices())
        self.assertEqual(self.ranges(h), [f"{develop}..{h.head()}"])

    def test_what_the_agent_published_itself_is_held(self) -> None:
        def work(h: Harness) -> None:
            git(h.repo, "switch", "-q", "-c", "side")
            _agent_commit(h, "half.txt")
            git(h.repo, "push", "-q", "origin", "side:backup")

        h = self._that_dies(work)
        base = h.head()
        self._killed_on_main(h)
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])

    def test_a_rejected_commit_that_the_user_amended_on_a_new_branch_after_the_kill(self) -> None:
        """The record of the turn and the one of the rejection meet on a branch that has neither."""
        h = self._that_dies()
        base = h.head()
        (h.root / "killed").touch()
        self.verdicts = [False]
        h.run()
        self._killed_on_main(h)
        git(h.repo, "switch", "-q", "-c", "fix")
        git(h.repo, "commit", "-q", "--amend", "-m", "reworded")
        self.verdicts = [False]
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{h.head()}"])
        self.assertEqual(h.origin_ref("fix"), "")
        git(h.repo, "switch", "-q", "-c", "topic", "origin/main")
        h.run()
        self.assertEqual(self.ranges(h)[2:], [f"{base}..{h.head()}"])
        self.assertEqual(h.origin_ref("topic"), h.head())

    def test_a_commit_the_user_made_before_the_turn_is_not_held(self) -> None:
        def turn(h: Harness, n: int) -> None:
            _write(h, f"f{n}.txt")
            if not (h.root / "killed").exists():
                (h.root / "killed").touch()
                os.kill(os.getpid(), signal.SIGKILL)

        h = self.loop(turn)
        users = _own_commit(h, "user.txt")
        _killed(h.run)
        h.run()
        self.assertEqual(self.ranges(h), [f"{users}..{h.head()}"])


class TestSignalsWhileRecording(CliCase):
    """The fake agent leaves a file; Overseer itself sends the signals, each at a known point."""

    def _run(self, name: str, on_call: Dict[int, Callable[[], object]]) -> object:
        """Runs a loop in which the n-th call of this method of Overseer is preceded by what `on_call` has."""
        self.sb.reply("codex", DONE, touch=True)
        real, calls = getattr(Overseer, name), []

        def wrapped(ov: Overseer, *args: object, **kwargs: object) -> object:
            calls.append(name)
            on_call.get(len(calls), lambda: None)()
            return real(ov, *args, **kwargs)

        with mock.patch.object(Overseer, name, wrapped):
            code, self.out, self.err = self.sb.run_cli(["--no-review", "continue", "goal", "--max-steps", "1"])
        self.assertTrue(on_call.keys() <= set(range(1, len(calls) + 1)), calls)
        return code

    def _overseer(self) -> Overseer:
        return Overseer(OverseerConfig(repo_root=self.sb.repo))

    def test_the_agents_files_are_recorded_first(self) -> None:
        for signum, expected in ((signal.SIGINT, 130), (signal.SIGTERM, 128 + signal.SIGTERM)):
            with self.subTest(signal=signum.name):
                # The first snapshot is before the turn, the second one after it.
                self.assertEqual(self._run("_tree_snapshot", {2: lambda: signal.raise_signal(signum)}), expected)
                store = self._overseer().store
                self.assertIn("feature-0.txt", store.get_agent_paths()[0])
                self.assertIsNone(store.get_open_turn())
                self.assertIsNone(store.read_lock())
                self.assertNotIn("Committed", self.out)

    def test_the_commit_is_recorded_first(self) -> None:
        for number, (signum, expected) in enumerate(((signal.SIGINT, 130), (signal.SIGTERM, 128 + signal.SIGTERM)), 1):
            with self.subTest(signal=signum.name):
                # Once after the turn, and once after the commit.
                self.assertEqual(self._run("_hold_new_commits", {2: lambda: signal.raise_signal(signum)}), expected)
                store = self._overseer().store
                self.assertEqual(len(store.get_pending_reviews()[0]["commits"]), number)
                self.assertIsNone(store.get_open_turn())

    def test_ctrl_c_does_not_hide_a_termination(self) -> None:
        def both() -> None:
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGTERM)

        self.assertEqual(self._run("_tree_snapshot", {2: both}), 128 + signal.SIGTERM)

    def test_insisting_ends_a_recording_that_hangs_and_the_next_run_does_it(self) -> None:
        def hang() -> None:
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
            self.fail("the second one has to end it")

        with mock.patch("overseer.providers.SIGNAL_HOLD_SECONDS", 0):
            self.assertEqual(self._run("_tree_snapshot", {2: hang}), 130)
        self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)
        self.assertIsNotNone(self._overseer().store.get_open_turn())
        code, out, _err = self.sb.run_cli(["--no-review", "continue", "goal", "--max-steps", "1"])
        self.assertEqual(code, 0)
        self.assertIn("your own edits too: feature-0.txt", out)
        self.assertNotIn("of yours", out)


class TestFullDisk(CliCase):
    def test_it_ends_in_one_line_and_the_next_run_records_the_turn(self) -> None:
        self.sb.reply("codex", DONE, touch=True)
        command = ["--no-review", "continue", "goal", "--max-steps", "1"]
        with mock.patch.object(OverseerStore, "set_agent_paths", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            code, _out, err = self.sb.run_cli(command)
        self.assertEqual((code, err), (1, f"[overseer] [Errno {errno.ENOSPC}] No space left on device\n"))
        code, out, _err = self.sb.run_cli(command)
        self.assertEqual(code, 0)
        self.assertIn("your own edits too: feature-0.txt", out)
        self.assertNotIn("of yours", out)


class TestWhenTheRecordCannotBeMade(PendingCase):
    def replaced(self, turns: int) -> Harness:
        """The first of these turns makes a commit, and after each of them a file is where the state was."""

        def turn(h: Harness, n: int) -> Optional[str]:
            if n > turns:
                _write(h, "next.txt")
                return None
            if n == 1:
                _agent_commit(h, "half.txt")
            shutil.rmtree(h.repo / ".overseer")
            (h.repo / ".overseer").write_text("x", encoding="utf-8")
            return None  # and the answer, which goes in there, cannot be written

        return self.loop(turn)

    def test_the_state_directory_replaced_by_a_file(self) -> None:
        h = self.replaced(2)  # by the one that takes over too
        base = h.head()
        h.run()
        self.assertTrue((h.repo / ".overseer").is_dir())
        self.assertEqual((len(h.ov.store.get_pending_reviews()), h.origin_ref()), (1, base))
        h.run()
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])

    def test_the_one_that_takes_over_does_not_hide_what_the_other_one_left(self) -> None:
        h = self.replaced(1)
        base = h.head()
        h.run()
        self.assertTrue((h.repo / ".overseer").is_dir())
        self.assertEqual(self.ranges(h), [f"{base}..{h.head()}"])
        self.assertEqual((git(h.repo, "rev-list", "--count", f"{base}..HEAD"), h.origin_ref()), ("2", h.head()))

    def test_nothing_is_pushed_until_git_tells_what_the_turn_changed(self) -> None:
        broken = {"on": False}

        def turn(h: Harness, n: int) -> Optional[str]:
            if n == 1:
                _agent_commit(h, "half.txt")
                _write(h, "helper.py")
                broken["on"] = True
            else:
                _write(h, "next.txt")
            return None

        h = self.loop(turn, cross_review=False, verify_command="true")
        base, snapshot = h.head(), h.ov._tree_snapshot
        with mock.patch.object(h.ov, "_tree_snapshot", lambda: None if broken["on"] else snapshot()):
            h.run()
            self.assertEqual(h.origin_ref(), base)
            self.assertIn("Git did not answer after the last turn", h.notices())
            broken["on"] = False
            h.run()
        self.assertEqual(h.origin_ref(), h.head())
        self.assertIn("helper.py", h.origin_files())


if __name__ == "__main__":
    unittest.main()
