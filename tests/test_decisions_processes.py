"""Answers recorded by several processes at once: `overseer answer` in a terminal and the page."""

from __future__ import annotations

import errno
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from typing import List
from unittest import mock

from overseer import decisions
from overseer.decisions import AnswerRefused, DecisionStore

SRC = pathlib.Path(decisions.__file__).resolve().parents[1]
WORKERS = 4
ANSWERS_EACH = 12

# Waits for a line on stdin before it starts and, when told to pause, again between reading
# answers.json and writing it. "msvcrt" runs the Windows code: that module is replaced by one that
# follows its rules (locks from the current position, PermissionError when held) on top of flock.
WORKER = r"""
import errno, os, pathlib, sys, types
repo, locks, pause, *ids = sys.argv[1:]
if locks == "msvcrt":
    import fcntl, subprocess  # subprocess asks for the rest of Windows when it finds msvcrt
    def locking(fd, mode, nbytes):
        assert (os.lseek(fd, 0, os.SEEK_CUR), nbytes) == (0, 1), "every process must lock the same byte"
        try:
            fcntl.flock(fd, {2: fcntl.LOCK_EX | fcntl.LOCK_NB, 0: fcntl.LOCK_UN}[mode])
        except BlockingIOError:
            raise PermissionError(errno.EACCES, "Permission denied") from None
    sys.modules["msvcrt"] = types.SimpleNamespace(LK_UNLCK=0, LK_NBLCK=2, locking=locking)
    sys.modules["fcntl"] = None
from overseer import decisions
if pause == "pause":
    write = decisions.atomic_write_json
    def paused(path, data):
        print("writing", flush=True)
        sys.stdin.readline()
        decisions.atomic_write_json = write
        write(path, data)
    decisions.atomic_write_json = paused
print("ready", flush=True)
sys.stdin.readline()
for item_id in ids:
    decisions.DecisionStore(pathlib.Path(repo)).answer(item_id, "a")
"""


class DecisionProcessesCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.repo = pathlib.Path(td.name).resolve()
        (self.repo / ".overseer").mkdir()
        self.ids = [f"d{i}" for i in range(WORKERS * ANSWERS_EACH)]
        self._write_items(self.repo / ".overseer" / "decisions.json")
        self.store = DecisionStore(self.repo)

    def _write_items(self, path: pathlib.Path) -> None:
        path.write_text(json.dumps([{"id": i, "options": ["a"]} for i in self.ids]), encoding="utf-8")

    def _worker(self, ids: List[str], *, locks: str = "native", pause: bool = False) -> "subprocess.Popen[str]":
        proc = subprocess.Popen(
            [sys.executable, "-c", WORKER, str(self.repo), locks, "pause" if pause else "", *ids],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline(), "ready\n")
        return proc

    def _continue(self, proc: "subprocess.Popen[str]") -> None:
        proc.stdin.write("\n")
        proc.stdin.flush()

    def _worker_about_to_write(self, item_id: str) -> "subprocess.Popen[str]":
        proc = self._worker([item_id], pause=True)
        self._continue(proc)
        self.assertEqual(proc.stdout.readline(), "writing\n")
        return proc

    def test_answers_of_simultaneous_processes_are_all_kept(self) -> None:
        for locks in ("native", "msvcrt"):
            with self.subTest(locks=locks):
                if locks == "msvcrt" and os.name == "nt":
                    self.skipTest("this is what native means here")
                self.store.answers_path.unlink(missing_ok=True)
                procs = [self._worker(self.ids[n::WORKERS], locks=locks) for n in range(WORKERS)]
                for proc in procs:
                    self._continue(proc)
                self.assertEqual([proc.wait(timeout=60) for proc in procs], [0] * WORKERS)
                self.assertEqual(sorted(self.store.load_answers()), sorted(self.ids))

    def test_answer_waits_for_a_process_that_is_recording_another(self) -> None:
        other = self._worker_about_to_write("d0")
        mine = threading.Thread(target=self.store.answer, args=("d1", "a"))
        mine.start()
        mine.join(timeout=0.5)  # long enough to finish if nothing made it wait
        self._continue(other)
        self.assertEqual(other.wait(timeout=10), 0)
        mine.join(timeout=10)
        self.assertEqual(sorted(self.store.load_answers()), ["d0", "d1"])

    def test_process_that_died_does_not_block_the_next_answer(self) -> None:
        other = self._worker_about_to_write("d0")
        other.kill()
        other.wait(timeout=10)
        self.store.answer("d1", "a")
        self.assertEqual(list(self.store.load_answers()), ["d1"])

    def test_answer_is_refused_when_the_other_process_never_finishes(self) -> None:
        self._worker_about_to_write("d0")
        with mock.patch.object(decisions, "LOCK_WAIT_SECONDS", 0.05):
            with self.assertRaises(AnswerRefused) as caught:
                self.store.answer("d1", "a")
        self.assertEqual(caught.exception.reason, "busy")
        self.assertEqual(self.store.load_answers(), {})

    def test_filesystem_without_locks_still_accepts_answers(self) -> None:
        with mock.patch.object(decisions, "_try_lock", side_effect=OSError(errno.ENOLCK, "No locks available")):
            self.store.answer("d0", "a")
        self.assertEqual(list(self.store.load_answers()), ["d0"])

    def test_nothing_but_the_answers_is_added_to_a_custom_directory(self) -> None:
        """That directory can be tracked by git; `.overseer/` never is."""
        custom = self.repo / "docs"
        custom.mkdir()
        self._write_items(custom / "decisions.json")
        DecisionStore(self.repo, decisions_dir="docs").answer("d0", "a")
        self.assertEqual(sorted(p.name for p in custom.iterdir()), ["answers.json", "decisions.json"])


if __name__ == "__main__":
    unittest.main()
