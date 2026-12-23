"""The lock of the repository: one process at a time, for the whole loop, and a lock left by a dead one."""

from __future__ import annotations

import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import List, Optional, Tuple
import os
import shlex
import signal
import time

import overseer
from overseer.state import LockHeldError

from overseer.orchestrator import Overseer
from overseer.providers import ProviderResult

from tests.helpers import FakeAdapter, alive, git, make_overseer, result, wait_for


SRC = str(pathlib.Path(overseer.__file__).resolve().parents[1])
CHILD_ENV = {**os.environ, "PYTHONPATH": SRC, "PYTHONDONTWRITEBYTECODE": "1"}

# Waits for the start signal, tries the lock and, when it gets it, holds it until the test lets go.
RACER = r"""
import os, pathlib, sys, time
from overseer.state import LockHeldError, OverseerStore
repo, sync, idx = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]

def report(text):
    tmp = sync / f"result-{idx}.tmp"
    tmp.write_text(text)
    os.replace(tmp, sync / f"result-{idx}")

(sync / f"ready-{idx}").write_text("x")
deadline = time.monotonic() + 20
while not (sync / "go").exists() and time.monotonic() < deadline:
    time.sleep(0.001)
try:
    with OverseerStore(repo).acquire_lock():
        report("ACQUIRED")
        while not (sync / "release").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
except LockHeldError:
    report("HELD")
"""

# A second Overseer: it tries the lock once, says what happened and, when it got it, holds it until told.
HOLDER = r"""
import os, pathlib, sys, time
from overseer.state import LockHeldError, OverseerStore
repo, ready, release = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])

def report(text):
    tmp = ready.with_suffix(".tmp")
    tmp.write_text(f"{text} {os.getpid()}")
    os.replace(tmp, ready)

try:
    with OverseerStore(repo).acquire_lock():
        report("ACQUIRED")
        deadline = time.monotonic() + 20
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
except LockHeldError:
    report("HELD")
"""


def _kill_pid(pid: int) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        if wait_for(lambda: not alive(pid), 2):
            return


def _loop_harness(root: pathlib.Path, **config: object) -> Tuple[Overseer, pathlib.Path, io.StringIO, List[str]]:
    calls: List[str] = []

    def implement(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
        calls.append(f"codex:{role}")
        (root / "repo" / "feature.txt").write_text(f"v{len(calls)}\n", encoding="utf-8")
        out.write_text("Done.\nSuggested commit: feat: add feature\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
        return result("codex", role, out)

    def review(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
        calls.append(f"antigravity:{role}")
        out.write_text("Looks right.\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
        return result("antigravity", role, out)

    ov, repo, _origin, out = make_overseer(
        root,
        lambda r: {
            "claude": FakeAdapter("claude", r, review),
            "codex": FakeAdapter("codex", r, implement),
            "antigravity": FakeAdapter("antigravity", r, review),
        },
        **config,
    )
    return ov, repo, out, calls


def _chat_overseer(root: pathlib.Path) -> Tuple[Overseer, pathlib.Path]:
    def handler(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
        out.write_text("hello\n", encoding="utf-8")
        return result("codex", role, out)

    ov, repo, _origin, _out = make_overseer(root, lambda r: {k: FakeAdapter(k, r, handler) for k in ("claude", "codex", "antigravity")})
    return ov, repo


class TestOneProcessAtATime(unittest.TestCase):
    def test_only_one_of_several_processes_starting_together_gets_the_lock(self) -> None:
        """Six processes try at the same time, and the one that gets in stays until the others have
        answered."""
        for round_no in range(5):
            with tempfile.TemporaryDirectory() as td:
                root = pathlib.Path(td)
                repo = root / "repo"
                sync = root / "sync"
                repo.mkdir()
                sync.mkdir()
                script = root / "racer.py"
                script.write_text(RACER, encoding="utf-8")
                count = 6
                procs = [
                    subprocess.Popen([sys.executable, str(script), str(repo), str(sync), str(i)], env=CHILD_ENV)
                    for i in range(count)
                ]
                try:
                    self.assertTrue(wait_for(lambda: len(list(sync.glob("ready-*"))) == count, 15), "the child processes did not start")
                    (sync / "go").write_text("go", encoding="utf-8")
                    wait_for(lambda: len([p for p in sync.glob("result-*") if p.suffix != ".tmp"]) == count, 10)
                    results = sorted(p.read_text(encoding="utf-8") for p in sync.glob("result-*") if p.suffix != ".tmp")
                finally:
                    (sync / "release").write_text("x", encoding="utf-8")
                    for proc in procs:
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=5)
                self.assertEqual(
                    results.count("ACQUIRED"),
                    1,
                    f"round {round_no}: {results}",
                )

    def test_lock_is_held_while_verify_runs_between_turns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            probe = root / "holder.py"
            probe.write_text(HOLDER, encoding="utf-8")
            ready, release = root / "probe-result", root / "probe-release"
            release.write_text("x", encoding="utf-8")  # the probe tries once and ends
            verify = (
                f"PYTHONPATH={shlex.quote(SRC)} PYTHONDONTWRITEBYTECODE=1 {shlex.quote(sys.executable)} "
                f"{shlex.quote(str(probe))} {shlex.quote(str(root / 'repo'))} {shlex.quote(str(ready))} {shlex.quote(str(release))}"
            )
            ov, _repo, out, _calls = _loop_harness(root, verify_command=verify)
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertTrue(ready.is_file(), out.getvalue()[-300:])
            self.assertEqual(
                ready.read_text(encoding="utf-8").split()[0],
                "HELD",
            )

    def test_loop_survives_another_process_taking_the_lock_between_turns(self) -> None:
        """Or the other process does not get the lock at all."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            holder = root / "holder.py"
            holder.write_text(HOLDER, encoding="utf-8")
            ready, release = root / "holder-ready", root / "holder-release"
            q = shlex.quote
            verify = (
                f"PYTHONPATH={q(SRC)} PYTHONDONTWRITEBYTECODE=1 {q(sys.executable)} {q(str(holder))} "
                f"{q(str(root / 'repo'))} {q(str(ready))} {q(str(release))} >/dev/null 2>&1 & "
                f"i=0; while [ ! -f {q(str(ready))} ] && [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done"
            )
            ov, repo, out, calls = _loop_harness(root, verify_command=verify)
            raised: Optional[LockHeldError] = None
            try:
                ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            except LockHeldError as exc:
                raised = exc
            finally:
                # Ends the second process, by the PID it wrote, before the directory goes away.
                release.write_text("x", encoding="utf-8")
                if ready.is_file():
                    pid = int(ready.read_text(encoding="utf-8").split()[1])
                    if not wait_for(lambda: not alive(pid), 3):
                        _kill_pid(pid)
            self.assertTrue(ready.is_file(), out.getvalue()[-300:])
            self.assertIsNone(
                raised,
                f"LockHeldError after {calls}: {raised} "
                f"(HEAD: {git(repo, 'log', '-1', '--format=%s')!r}, committed and never reviewed)",
            )


class TestLockOfADeadProcess(unittest.TestCase):
    def test_lock_left_by_a_killed_run_does_not_block_when_its_pid_is_reused(self) -> None:
        """`kill -9` leaves lock.json behind, and the system gave the PID to a process that started later."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            ov, repo = _chat_overseer(root)
            holder = root / "holder.py"
            holder.write_text(HOLDER, encoding="utf-8")
            ready, release = root / "holder-ready", root / "holder-release"
            owner = subprocess.Popen([sys.executable, str(holder), str(repo), str(ready), str(release)], env=CHILD_ENV)
            try:
                self.assertTrue(wait_for(ready.is_file, 15), "the first owner of the lock did not start")
                self.assertTrue(ready.read_text(encoding="utf-8").startswith("ACQUIRED"))
            finally:
                owner.kill()  # kill -9: lock.json stays behind
                owner.wait(timeout=5)
            lock_path = repo / ".overseer" / "lock.json"
            self.assertTrue(lock_path.is_file())

            time.sleep(1.1)  # the process that "reuses" the PID clearly starts after the lock
            stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            raised: Optional[LockHeldError] = None
            status = ""
            try:
                payload = json.loads(lock_path.read_text(encoding="utf-8"))
                payload["pid"] = stranger.pid  # the PID is reused; the other fields are as the owner wrote them
                lock_path.write_text(json.dumps(payload), encoding="utf-8")
                try:
                    status = ov.ask("hi").status
                except LockHeldError as exc:
                    raised = exc
            finally:
                stranger.kill()
                stranger.wait(timeout=5)
            self.assertIsNone(raised, f"{raised}")
            self.assertEqual(status, "DONE")


class TestInvalidLockFile(unittest.TestCase):
    def test_lock_json_with_wrong_types_is_treated_as_stale_not_fatal(self) -> None:
        """A list, text, a number, a PID that is null or not a number."""
        for content in ("[]", '"x"', "123", '{"pid": "abc"}', '{"pid": null}', '{"pid": [1]}'):
            with self.subTest(lock_json=content), tempfile.TemporaryDirectory() as td:
                ov, repo = _chat_overseer(pathlib.Path(td))
                (repo / ".overseer").mkdir(exist_ok=True)
                (repo / ".overseer" / "lock.json").write_text(content, encoding="utf-8")
                try:
                    outcome = ov.ask("hi")
                except (AttributeError, TypeError, ValueError) as exc:
                    self.fail(f"lock.json = {content!r}: {type(exc).__name__}: {exc}")
                self.assertEqual(outcome.status, "DONE")


if __name__ == "__main__":
    unittest.main()
