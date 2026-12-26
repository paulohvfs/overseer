"""The gate's records have a copy in the git directory: what was not approved is still known after `.overseer`
is deleted, emptied or put back to an old version."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from typing import Callable
from unittest import mock

from overseer.state import GATE_COPY_NAME, OverseerStore
from tests.helpers import CliCase, Harness, git
from tests.test_pending_review import DONE, PendingCase, _own_commit, _write

STATE = ".overseer/state.json"


def _new_file(h: Harness, n: int) -> None:
    _write(h, f"f{n}.txt")


def _copy(h: Harness) -> pathlib.Path:
    return h.repo / ".git" / GATE_COPY_NAME


def _track_old_state(h: Harness) -> None:
    """What the automatic commits of an older version left: its state files in the history."""
    (h.repo / ".overseer").mkdir()
    (h.repo / STATE).write_text(json.dumps({"schema_version": 1, "updated_at": 1.0, "cooldowns": {}}), encoding="utf-8")
    (h.repo / ".overseer" / "session.json").write_text('{"turns": [], "turn_count": 0}', encoding="utf-8")
    git(h.repo, "add", "-A")
    git(h.repo, "commit", "-q", "-m", "chore(overseer): autonomous step 1")
    git(h.repo, "push", "-q", "origin", "main")


class TestStateThatIsGone(PendingCase):
    def _assert_still_waits(self, h: Harness, lose: Callable[[Harness], object]) -> None:
        self.verdicts = [False]
        base = h.head()
        h.run()
        rejected = h.head()
        lose(h)
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
        self.assertNotEqual(rejected, h.head())
        self.assertNotIn("that no agent made", h.notices())
        self.assertNotIn("not known any more", h.notices())
        # The approval settled it: nothing is left to remember.
        self.assertFalse(_copy(h).exists())
        shutil.rmtree(h.repo / ".overseer")
        approved = h.head()
        h.run()
        self.assertEqual(self.ranges(h)[2], f"{approved}..{h.head()}")

    def test_deleted_or_damaged(self) -> None:
        cases = {
            "git clean": lambda h: git(h.repo, "clean", "-fdxq"),
            "only the file": lambda h: (h.repo / STATE).unlink(),
            "truncated": lambda h: (h.repo / STATE).write_text("{ trunc", encoding="utf-8"),
            "with the copy": lambda h: (git(h.repo, "clean", "-fdxq"), _copy(h).unlink()),
        }
        for name, lose in cases.items():
            with self.subTest(name):
                self._assert_still_waits(self.loop(_new_file), lose)

    def test_put_back_to_an_old_version_that_git_tracks(self) -> None:
        for command in (["stash", "-q"], ["reset", "-q", "--hard"]):
            with self.subTest(command=command[0]):
                h = self.loop(_new_file)
                _track_old_state(h)

                def lose(h: Harness) -> None:
                    git(h.repo, *command)
                    self.assertNotIn("pending_reviews", json.loads((h.repo / STATE).read_text(encoding="utf-8")))

                self.verdicts = [False]
                base = h.head()
                h.run()
                lose(h)
                h.run()
                self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")

    def test_the_authors_are_still_known(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file, claude_5h=60.0)
        h.run()
        self.assertEqual(h.calls[0][0], "codex")
        (h.repo / STATE).write_text("{ trunc", encoding="utf-8")
        h.ov.session.set_pinned_provider("antigravity")
        h.run()
        self.assertEqual([provider for provider, role in h.review_calls()][1:], ["claude"])

    def test_when_the_copy_cannot_be_read_everything_unpublished_is_reviewed(self) -> None:
        for lose in (lambda h: None, lambda h: git(h.repo, "clean", "-fdxq")):
            self.verdicts = [False]
            h = self.loop(_new_file)
            _own_commit(h, "user.txt")
            h.run()
            _copy(h).write_text("{ trunc", encoding="utf-8")
            lose(h)
            h.run()
            self.assertEqual(self.ranges(h)[1], f"{git(h.repo, 'rev-parse', 'HEAD~3')}..{h.head()}")
            self.assertIn("one of the authors may review them", h.notices())
            self.assertEqual(h.origin_ref(), h.head())

    def test_without_it_a_first_run_leaves_the_users_commits_alone(self) -> None:
        h = self.loop(_new_file)
        users = _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(self.ranges(h), [f"{users}..{h.head()}"])
        self.assertEqual(h.origin_ref(), h.head())
        self.assertIn(f"that no agent made goes along with this push: {users[:7]}", h.notices())

    def test_state_of_an_older_version_gets_a_copy(self) -> None:
        self.verdicts = [False]
        h = self.loop(_new_file)
        base = h.head()
        h.run()
        _copy(h).unlink()
        self.verdicts = [False]
        h.run()
        git(h.repo, "clean", "-fdxq")
        h.run()
        self.assertEqual(self.ranges(h)[1:], [f"{base}..{git(h.repo, 'rev-parse', 'HEAD~1')}", f"{base}..{h.head()}"])


class TestCopyDuringATurn(PendingCase):
    def test_what_an_agent_does_to_it_is_undone_and_told(self) -> None:
        for change in (lambda path: path.unlink(), lambda path: path.write_text("{}", encoding="utf-8")):
            def turn(h: Harness, n: int) -> None:
                _new_file(h, n)
                if n == 2:
                    change(_copy(h))
                    (h.repo / STATE).write_text("{}", encoding="utf-8")

            self.verdicts = [False, False]
            h = self.loop(turn)
            base = h.head()
            h.run()
            h.run()
            self.assertIn("were changed or deleted during the turn", h.notices())
            git(h.repo, "clean", "-fdxq")
            h.run()
            self.assertEqual(self.ranges(h)[1:], [f"{base}..{git(h.repo, 'rev-parse', 'HEAD~1')}", f"{base}..{h.head()}"])

    def test_nothing_is_told_when_the_turn_makes_the_repository(self) -> None:
        h = self.loop(lambda h, _n: git(h.repo, "init", "-q") and None)
        shutil.rmtree(h.repo / ".git")
        h.ov.ask("Set it up", role="implement")
        self.assertNotIn("changed or deleted", h.notices())


class TestWhereTheCopyIs(PendingCase):
    def test_each_worktree_has_its_own_in_its_git_directory(self) -> None:
        h = self.loop(_new_file)
        linked = self.tmp / "linked"
        git(h.repo, "worktree", "add", "-q", "-b", "other", str(linked))
        for repo in (h.repo, linked):
            with self.subTest(repo=repo.name):
                OverseerStore(repo).set_agent_commits(["a" * 40])
                path = pathlib.Path(repo, git(repo, "rev-parse", "--git-path", GATE_COPY_NAME))
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"agent_commits": ["a" * 40]})
                shutil.rmtree(repo / ".overseer")
                self.assertEqual(OverseerStore(repo).get_agent_commits(), ["a" * 40])
                OverseerStore(repo).set_agent_commits([])
                self.assertFalse(path.exists())

    def test_git_directory_named_by_the_environment(self) -> None:
        h = self.loop(_new_file)
        elsewhere = self.tmp / "elsewhere.git"
        (h.repo / ".git").rename(elsewhere)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(elsewhere), "GIT_WORK_TREE": str(h.repo)}):
            OverseerStore(h.repo).set_agent_commits(["a" * 40])
            self.assertTrue(pathlib.Path(git(h.repo, "rev-parse", "--git-path", GATE_COPY_NAME)).is_file())
        self.assertFalse((h.repo / ".git").exists())

    def test_outside_a_repository_there_is_none(self) -> None:
        for content in (None, "", "gitdir: gone\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as td:
                root = pathlib.Path(td)
                if content is not None:
                    (root / ".git").write_text(content, encoding="utf-8")
                OverseerStore(root).set_agent_commits(["a" * 40])
                self.assertEqual(OverseerStore(root).get_agent_commits(), ["a" * 40])
                self.assertEqual(list(root.rglob(f"*{GATE_COPY_NAME}*")), [])


class TestCopyThatCannotBeWritten(CliCase):
    def test_no_agent_runs_and_the_reason_is_one_line(self) -> None:
        (self.sb.repo / ".git" / GATE_COPY_NAME).mkdir()
        code, _out, err = self.sb.run_cli(["continue", "goal"])
        self.assertEqual(code, 1)
        self.assertRegex(err, rf"\A\[overseer\] .*{re.escape(GATE_COPY_NAME)}.*\n\Z")
        self.assertEqual(self.sb.agent_runs(), [])
        self.assertFalse((self.sb.repo / ".overseer" / "lock.json").exists())


class TestStateTrackedByGit(PendingCase):
    def test_the_user_is_told_once_how_to_stop_it(self) -> None:
        h = self.loop(lambda h, n: _new_file(h, n) or (None if n > 1 else DONE.replace("DONE", "CONTINUE")))
        _track_old_state(h)
        h.run(max_steps=2)
        found = re.findall(r"To stop that: (.*)", h.notices())
        self.assertEqual(len(found), 1, h.notices())
        self.assertIn(".overseer/session.json", git(h.repo, "ls-files"), "it must not be untracked in silence")
        subprocess.run(found[0], shell=True, cwd=h.repo, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(git(h.repo, "ls-files", ".overseer"), "")
        self.assertTrue((h.repo / STATE).exists())
        h.ov = h.new_overseer(lambda *_args: self.fail("no turn is needed"))
        h.ov._warn_of_tracked_state(color=False)
        self.assertEqual(len(re.findall("To stop that", h.notices())), 1)

    def test_a_gitignore_that_the_user_committed_is_no_reason(self) -> None:
        h = self.loop(_new_file)
        (h.repo / ".overseer").mkdir()
        (h.repo / ".overseer" / ".gitignore").write_text("*\n", encoding="utf-8")
        git(h.repo, "add", "-f", ".overseer/.gitignore")
        git(h.repo, "commit", "-q", "-m", "ignore it")
        h.run()
        self.assertNotIn("To stop that", h.notices())


if __name__ == "__main__":
    unittest.main()
