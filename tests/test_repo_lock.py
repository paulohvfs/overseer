"""The repository lock: who may take it, how long it is held, and what a killed process leaves behind."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Dict, Iterator, List
from unittest import mock

from overseer import state
from overseer.state import LockHeldError, OverseerStore
from tests.helpers import LoopCase
from tests.test_lock import CHILD_ENV

# Waits for the start signal, tries the lock once, says what happened and holds it until stdin closes.
RACER = """
import pathlib, sys
from overseer.state import LockHeldError, OverseerStore
store = OverseerStore(pathlib.Path(sys.argv[1]))
print("ready", flush=True)
sys.stdin.readline()
try:
    with store.acquire_lock():
        print("ACQUIRED", flush=True)
        sys.stdin.read()
except LockHeldError:
    print("HELD", flush=True)
"""


@contextlib.contextmanager
def _racers(repo: pathlib.Path, count: int) -> Iterator[List["subprocess.Popen[str]"]]:
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", RACER, str(repo)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=CHILD_ENV
        )
        for _ in range(count)
    ]
    try:
        for proc in procs:
            assert proc.stdout is not None
            proc.stdout.readline()
        yield procs
    finally:
        for proc in procs:
            with contextlib.suppress(OSError):  # it may have ended already
                proc.communicate(timeout=10)


def _answers(procs: List["subprocess.Popen[str]"]) -> List[str]:
    for proc in procs:
        assert proc.stdin is not None
        proc.stdin.write("go\n")
        proc.stdin.flush()
    return [proc.stdout.readline().strip() for proc in procs if proc.stdout is not None]


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        self.store = OverseerStore(self.root)
        self.store.ensure_dirs()

    def leave_lock(self, **fields: object) -> None:
        self.store.lock_path.write_text(json.dumps(fields), encoding="utf-8")

    def assert_free(self) -> None:
        with self.store.acquire_lock() as payload:
            self.assertEqual(self.store.read_lock(), payload)


class TestTakingTheLock(StoreCase):
    def test_a_stale_lock_is_taken_over_by_only_one_of_several_processes(self) -> None:
        for _ in range(3):
            self.leave_lock(pid=0, hostname="gone")
            with _racers(self.root, 6) as procs:
                self.assertEqual(sorted(_answers(procs)), ["ACQUIRED", *["HELD"] * 5])

    def test_a_lock_without_a_start_time_belongs_to_its_pid(self) -> None:
        self.leave_lock(pid=os.getppid(), hostname="old-version")
        with self.assertRaises(LockHeldError):
            with self.store.acquire_lock():
                pass

    def test_a_lock_of_an_older_version_is_stale_when_its_pid_started_later(self) -> None:
        with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as other:
            try:
                self.leave_lock(pid=other.pid, hostname="old-version", acquired_at=time.time() - 3 * 86400)
                self.assert_free()
                self.leave_lock(pid=other.pid, hostname="old-version", acquired_at=time.time())
                with self.assertRaisesRegex(LockHeldError, re.escape(str(self.store.lock_path))):
                    with self.store.acquire_lock():
                        pass
                self.leave_lock(pid=other.pid, hostname="old-version", acquired_at=time.time() - 3 * 86400)
                with mock.patch.object(state, "_process_age", return_value=None):
                    self.assertTrue(state.owner_is_running(self.store.read_lock() or {}), "in doubt it is running")
            finally:
                other.kill()

    def test_the_age_of_a_process(self) -> None:
        for shown, seconds in (("00:07", 7), ("02:03", 123), ("01:02:03", 3723), ("2-01:02:03", 176523), ("", None), ("?", None)):
            with self.subTest(shown=shown), mock.patch.object(state, "_ps", return_value=shown):
                self.assertEqual(state._process_age(1), seconds)
        age = state._process_age(os.getpid())
        self.assertIsNotNone(age)
        self.assertLess(age, 86400)  # type: ignore[arg-type]

    def test_a_lock_whose_owner_cannot_be_identified_is_respected(self) -> None:
        self.leave_lock(pid=os.getppid(), process_start="some time")
        with mock.patch.object(state, "_process_start", return_value=""):
            with self.assertRaises(LockHeldError):
                with self.store.acquire_lock():
                    pass

    def test_a_lock_left_by_a_process_that_had_our_pid_is_stale(self) -> None:
        self.leave_lock(pid=os.getpid(), hostname="previous run")
        self.assert_free()

    def test_a_pid_too_large_for_the_system_is_nobody(self) -> None:
        self.leave_lock(pid=10**30)
        self.assert_free()

    def test_a_process_start_reads_the_same_in_any_time_zone_and_language(self) -> None:
        here = state._process_start(os.getpid())
        with mock.patch.dict(os.environ, {"TZ": "Asia/Tokyo", "LC_ALL": "pt_BR.UTF-8"}):
            self.assertEqual(state._process_start(os.getpid()), here)

    def test_on_windows_a_pid_is_looked_up_without_a_signal(self) -> None:
        def exit_code(_handle: object, code: object) -> int:
            code._obj.value = 259  # type: ignore[attr-defined]
            return 1

        kernel32 = mock.Mock(**{"OpenProcess.return_value": 7, "GetExitCodeProcess.side_effect": exit_code})
        with mock.patch.object(ctypes, "windll", mock.Mock(kernel32=kernel32), create=True), mock.patch("os.kill") as kill:
            with mock.patch("os.name", "nt"):
                alive = state._pid_alive(1234)
        self.assertTrue(alive)
        kill.assert_not_called()


class TestHoldingTheLock(StoreCase):
    def test_an_inner_turn_does_not_release_what_the_loop_holds(self) -> None:
        with self.store.acquire_lock() as payload:
            with contextlib.suppress(KeyboardInterrupt):
                with OverseerStore(self.root).acquire_lock():
                    raise KeyboardInterrupt
            self.assertEqual(self.store.read_lock(), payload)
            with _racers(self.root, 1) as procs:
                self.assertEqual(_answers(procs), ["HELD"])
        self.assertIsNone(self.store.read_lock())

    def test_a_lock_that_is_no_longer_ours_is_not_released(self) -> None:
        with self.store.acquire_lock():
            self.leave_lock(pid=os.getppid(), hostname="another")
        self.assertEqual((self.store.read_lock() or {}).get("hostname"), "another")


class TestLoop(LoopCase):
    def test_a_loop_refused_by_the_lock_runs_no_agent_and_counts_as_failed(self) -> None:
        h = self.harness()
        with _racers(h.repo, 1) as procs:
            self.assertEqual(_answers(procs), ["ACQUIRED"])
            self.assertEqual(h.ov.run_autonomous_loop("Build", max_steps=1, draw_header=False), [])
        self.assertEqual(h.calls, [])
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("already running in this repo", h.out.getvalue())

    def test_the_loop_holds_the_lock_while_it_commits_and_pushes(self) -> None:
        h = self.harness()
        seen: Dict[str, bool] = {}
        run_git = h.ov._git_bytes

        def spy(*args: str, **kwargs: object) -> "subprocess.CompletedProcess[bytes]":
            for name in ("commit", "push"):
                if name in args:
                    seen[name] = h.ov.store.read_lock() is not None
            return run_git(*args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(h.ov, "_git_bytes", spy):
            h.ov.run_autonomous_loop("Build", max_steps=1, draw_header=False)
        self.assertEqual(seen, {"commit": True, "push": True})
        self.assertIsNone(h.ov.store.read_lock())


if __name__ == "__main__":
    unittest.main()
