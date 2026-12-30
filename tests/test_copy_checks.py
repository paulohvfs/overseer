"""The checks in a copy of the project: what the copy has, in which order they run, and what a run of stories does meanwhile."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import threading
import unittest
from typing import Any, List, Tuple
from unittest import mock

from overseer import copy_checks
from overseer.copy_checks import FAILED, PASSED, STOPPED, WAITING, CheckRun, CopyChecks, CopyProblem, steady

from .helpers import git, wait_for


class CopyCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.repo, self.place, self.log = self.root / "bay", self.root / "state" / "copies", self.root / "log"
        self.repo.mkdir()
        git(self.repo, "init", "-qb", "main")
        for name, value in (("user.name", "Ada"), ("user.email", "ada@example.com")):
            git(self.repo, "config", name, value)
        self.told: List[Tuple[Tuple[int, ...], str]] = []
        self.checks = CopyChecks(self.repo, self.place, steady(self.git), lambda runs: self.told.append((tuple(run.story for run in runs), runs[-1].state)) if runs else None)
        self.addCleanup(self.checks.stop)
        self.base = self.commit(**{".gitignore": "deps/\n.env\n.overseer/\nother/\n", "a.txt": "a\n"})

    def git(self, *args: str, timeout: Any = None) -> "subprocess.CompletedProcess[bytes]":
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, timeout=timeout, check=False)

    def write(self, **files: str) -> None:
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, **files: str) -> str:
        self.write(**files)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "x")
        return git(self.repo, "rev-parse", "HEAD")

    def begin(self, story: int, sha: str, command: str, limit: float = 30.0) -> CheckRun:
        return self.checks.begin(story, sha, command, limit)

    def ran(self) -> List[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def over(self, *runs: CheckRun) -> List[str]:
        self.assertTrue(wait_for(lambda: all(run.over for run in runs), 30), [run.state for run in runs])
        return [run.state for run in runs]

    def worktrees(self) -> int:
        listed = steady(self.git)("worktree", "list")  # one may be removed at this moment
        self.assertEqual(listed.returncode, 0, listed.stderr)
        return listed.stdout.count(b"\n")


class TestTheCopy(CopyCase):
    def test_it_has_the_commit_and_what_git_ignores(self) -> None:
        self.write(**{"deps/lib/one.txt": "1\n", ".env": "KEY=1\n", ".overseer/live.json": "{}", "loose.txt": "not in git\n", "a.txt": "changed since\n"})
        (self.repo / "deps/link").symlink_to("lib/one.txt")
        out = self.root / "out"
        run = self.begin(1, self.base, f"(pwd; cat a.txt .env deps/link; ls -A; git rev-parse HEAD) > '{out}'")
        (self.repo / "deps/lib/one.txt").write_text("a later one\n", encoding="utf-8")
        self.assertEqual(self.over(run), [PASSED], run.said)
        where, *said = out.read_text(encoding="utf-8").splitlines()
        self.assertEqual((pathlib.Path(where).name, pathlib.Path(where).parent.parent), ("bay", self.place))
        self.assertEqual(said, ["a", "KEY=1", "1", ".env", ".git", ".gitignore", "a.txt", "deps", self.base])
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "changed since\n")

    def test_nothing_is_left_of_it(self) -> None:
        run = self.begin(1, self.base, "echo more > made.txt")
        self.over(run)
        self.assertTrue(wait_for(lambda: not any(self.place.iterdir())))
        self.assertTrue(wait_for(lambda: self.worktrees() == 1))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(oct(self.place.stat().st_mode & 0o777), "0o700")

    def test_what_failed_stays_until_the_story_is_checked_again(self) -> None:
        run = self.begin(1, self.base, "echo the lamp is off; seq 1 2000; echo why > made.txt; exit 3")
        after = self.begin(2, self.commit(**{"b.txt": "b\n"}), "true")
        self.assertEqual(self.over(run, after), [FAILED, PASSED])
        self.assertTrue(wait_for(lambda: not after.place.parent.exists()))  # by then the other one would be gone too
        printed, copy = map(pathlib.Path, run.left)
        self.assertEqual((printed.read_text(encoding="utf-8").splitlines()[0], (copy / "made.txt").read_text(encoding="utf-8")), ("the lamp is off", "why\n"))
        self.assertTrue(run.said.endswith("\n2000") and "lamp" not in run.said, run.said[:80])
        again = self.begin(1, self.base, "true")
        self.assertEqual(self.over(again), [PASSED])
        self.assertTrue(wait_for(lambda: not any(self.place.iterdir()) and self.worktrees() == 1))

    def test_what_failed_is_gone_when_the_run_ends(self) -> None:
        run = self.begin(1, self.base, "exit 3")
        self.assertEqual((self.over(run), run.printed.read_text(encoding="utf-8")), ([FAILED], ""))
        self.checks.stop()
        self.assertEqual((list(self.place.iterdir()), self.worktrees()), ([], 1))

    def test_another_worktree_and_another_repository_stay_out(self) -> None:
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.repo / "deps/trees/one"))
        self.write(**{"other/x.txt": "x\n"})
        git(self.repo / "other", "init", "-q")
        run = self.begin(1, self.base, "test ! -e deps && test ! -e other")
        self.assertEqual(self.over(run), [PASSED])

    def test_no_hook_of_git_runs_for_it(self) -> None:
        hook = self.repo / ".git/hooks/post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\necho hook >> '{self.log}'\n", encoding="utf-8")
        hook.chmod(0o755)
        self.over(self.begin(1, self.base, "true"))
        self.assertEqual(self.ran(), [])

    def test_what_a_killed_run_left_goes_away(self) -> None:
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.place / "7" / "bay"))
        self.over(self.begin(1, self.base, "true"))
        self.assertTrue(wait_for(lambda: self.worktrees() == 1))

    def test_without_a_copy_there_are_no_checks_in_it(self) -> None:
        with self.assertRaises(CopyProblem):
            self.begin(1, "0" * 40, "true")
        self.assertEqual((self.checks.runs, self.worktrees()), ([], 1))
        self.write(**{"deps/one.txt": "1\n"})
        with mock.patch.object(copy_checks, "COPY_SECONDS", -1.0), self.assertRaisesRegex(CopyProblem, "takes too long to copy"):
            self.begin(1, self.base, "true")

    def test_where_blocks_cannot_be_shared_it_is_copied(self) -> None:
        self.write(**{"deps/lib/one.txt": "1\n", ".env": "KEY=1\n"})
        with mock.patch.object(copy_checks.ctypes, "CDLL", side_effect=OSError):
            self.assertEqual(self.over(self.begin(1, self.base, "cat deps/lib/one.txt .env")), [PASSED])
        with mock.patch.object(copy_checks.ctypes, "CDLL", side_effect=OSError), mock.patch.object(copy_checks.shutil, "which", return_value=None):
            self.assertEqual(self.over(self.begin(2, self.base, "cat deps/lib/one.txt .env")), [PASSED])


class TestTheOrder(CopyCase):
    def setUp(self) -> None:
        super().setUp()
        self.go = self.root / "go"
        self.shas = [self.commit(**{f"{n}.txt": f"{n}\n"}) for n in (1, 2, 3)]  # each on top of the one before

    def held(self) -> CheckRun:
        """One that runs until the test lets it end, so that the others wait."""
        run = self.begin(9, self.base, f"while [ ! -e '{self.go}' ]; do sleep 0.02; done")
        self.assertTrue(wait_for(lambda: run.state == "running"))
        return run

    def command(self, *fails_with: int) -> str:
        """Notes which stories are in the copy, and fails when one of these is."""
        return f"ls [123].txt | tr -d '\\n' >> '{self.log}'; echo >> '{self.log}'; echo looked; " + "; ".join([*(f"test ! -e {n}.txt || exit 3" for n in fails_with), "true"])

    def all_three(self, *fails_with: int) -> List[CheckRun]:
        self.held()
        runs = [self.begin(n, sha, self.command(*fails_with)) for n, sha in enumerate(self.shas, 1)]
        self.assertEqual([run.state for run in runs], [WAITING] * 3)
        self.go.touch()
        return runs

    def test_the_last_one_is_checked_for_all_that_it_has(self) -> None:
        runs = self.all_three()
        self.assertEqual(self.over(*runs), [PASSED] * 3)
        self.assertEqual((self.ran(), [run.together for run in runs]), (["1.txt2.txt3.txt"], [True, True, False]))
        self.assertIn(((1, 2, 3), PASSED), self.told)

    def test_when_that_fails_each_is_looked_at_by_itself(self) -> None:
        runs = self.all_three(3)
        self.assertEqual(self.over(*runs), [PASSED, PASSED, FAILED])
        self.assertEqual(self.ran(), ["1.txt2.txt3.txt", "1.txt", "1.txt2.txt"])  # the last one is known
        self.assertEqual((runs[2].failure, runs[2].said, runs[0].together), ("exit 3", "looked", False))

    def test_what_is_on_top_of_one_that_fails_is_not_looked_at(self) -> None:
        runs = self.all_three(2)
        self.assertEqual(self.over(*runs), [PASSED, FAILED, STOPPED])
        self.assertEqual(self.ran(), ["1.txt2.txt3.txt", "1.txt", "1.txt2.txt"])

    def test_stories_side_by_side_are_checked_one_after_the_other(self) -> None:
        self.held()
        git(self.repo, "switch", "-qc", "beside", self.base)
        beside = self.commit(**{"4.txt": "4\n"})
        runs = [self.begin(1, self.shas[0], self.command()), self.begin(4, beside, "true")]
        self.go.touch()
        self.assertEqual(self.over(*runs), [PASSED, PASSED])
        self.assertEqual((self.ran(), runs[0].together), (["1.txt"], False))

    def test_a_new_commit_ends_the_checks_of_the_one_before(self) -> None:
        old = self.held()
        new = self.begin(9, self.shas[0], "true")
        self.assertEqual(self.over(old, new), [STOPPED, PASSED])
        self.assertEqual(([run.sha for run in self.checks.runs], self.told[-1]), ([self.shas[0]], ((9,), PASSED)))

    def test_they_end_at_their_time_limit(self) -> None:
        run = self.begin(1, self.base, "echo begun; sleep 30", 1.0)
        self.assertEqual((self.over(run), run.failure, run.said), ([FAILED], "they did not end in 1 s", "begun"))

    def test_the_end_of_a_run_ends_them(self) -> None:
        run, waits = self.held(), self.begin(1, self.shas[0], "true")
        self.checks.stop()
        self.assertEqual(([run.state, waits.state], self.worktrees(), list(self.place.iterdir())), ([STOPPED, STOPPED], 1, []))
        self.assertFalse(any(thread.name == "overseer-checks" for thread in threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
