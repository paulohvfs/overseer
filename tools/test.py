"""Run the tests on a copy of this folder, several at a time and at low priority, so that you can go on working in it.

    python3 tools/test.py [WORDS ...] [--jobs N]

With words, only the tests that have one of them in their name: `hands`, `test_panel.TestPanel`, `quota`. Without, all of
them, and those of the test files that you changed last come first. It prints what fails as soon as it fails, how far it is
each minute, and how many tests ran at the end. It ends with 1 if something failed.

Nothing that the tests start goes on after them, also when this is stopped in the middle or killed. What still ran is named."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, Iterator, List, Set, Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
LEFT_OUT = shutil.ignore_patterns(".git", "__pycache__", ".venv", "build", "dist", ".overseer")
MAX_SECONDS = 900  # for one test
MAX_LINES = 60  # of what a test that failed says
SLOWEST = 5  # tests that it names at the end
TELL_SECONDS = 60.0  # how often it says how far it is


def _names(suite: Any) -> Iterator[str]:
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _names(test)
        else:
            yield test.id().replace("unittest.loader._FailedTest.", "")  # a file that cannot be read fails under its own name


def changed() -> List[str]:
    """The test modules that were changed since the last commit or in it."""
    said = ""
    for command in (["diff", "--name-only", "HEAD"], ["ls-files", "--others", "--exclude-standard"], ["show", "--name-only", "--format=", "HEAD"]):
        said += subprocess.run(["git", "-C", str(ROOT), *command], capture_output=True, text=True, errors="replace").stdout
    return re.findall(r"(?m)^tests/(test_\w+)\.py$", said)


def in_short(said: str) -> str:
    """What the test failed with is at the beginning, and what it printed last is at the end."""
    lines = said[max(0, said.find("=" * 70)) :].strip().splitlines()
    left = len(lines) - MAX_LINES
    return "\n".join(lines if left <= 0 else [*lines[: MAX_LINES // 2], f"[{left} lines are left out]", *lines[-MAX_LINES // 2 :]])


def one_after_the_other() -> None:
    """What each of the processes does: it reads the name of a test, runs it, and says how it went."""
    sys.path[0] = os.getcwd()  # and not the folder of this file
    names, answers = os.fdopen(os.dup(0)), os.fdopen(os.dup(1), "w")
    with open(os.devnull) as nothing, tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as said:  # also for the programs that a test starts
        os.dup2(nothing.fileno(), 0)
        os.dup2(said.fileno(), 1)
        os.dup2(said.fileno(), 2)
        for name in names:
            said.seek(0)
            said.truncate()
            result = unittest.TextTestRunner(stream=sys.stderr, verbosity=0).run(unittest.defaultTestLoader.loadTestsFromName(name.strip()))
            sys.stdout.flush()
            sys.stderr.flush()
            said.seek(0)
            print(json.dumps({"ok": result.wasSuccessful(), "skipped": len(result.skipped), "said": "" if result.wasSuccessful() else said.read()}), file=answers, flush=True)


def at_work_in(folder: pathlib.Path) -> Dict[int, str]:
    """The programs that work in this folder or name it, with their commands. What a test starts may have a session of its own,
    and has no parent any more once the test is gone, but it is still there."""
    if pathlib.Path("/proc/self/cwd").exists():
        inside = set()
        for one in pathlib.Path("/proc").glob("[0-9]*/cwd"):
            with contextlib.suppress(OSError):
                if f"{os.readlink(one)}/".startswith(f"{folder}/"):
                    inside.add(int(one.parent.name))
    else:
        said = subprocess.run([shutil.which("lsof") or "/usr/sbin/lsof", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fn"], cwd="/", capture_output=True, text=True, errors="replace").stdout
        inside = {int(pid) for pid, where in re.findall(r"(?m)^p(\d+)\n(?:f.*\n)?n(.*)$", said) if f"{where}/".startswith(f"{folder}/")}
    listed = subprocess.run(["ps", "-axo", "pid=,command="], cwd="/", capture_output=True, text=True, errors="replace").stdout
    commands = {int(pid): command for pid, command in re.findall(r"(?m)^\s*(\d+) (.*)$", listed)}
    return {pid: command for pid, command in commands.items() if pid in inside or f"{folder}/" in command}


def see_to_the_end(folder: pathlib.Path) -> None:
    """What a process of its own does: it waits until the run is over, however that ends, then ends what the tests left, says
    what that was, and deletes the folder."""
    but, left = {os.getpid(), os.getppid()}, {}  # type: Tuple[Set[int], Dict[int, str]]
    sys.stdin.read()
    for signum in (0, signal.SIGTERM, signal.SIGKILL, signal.SIGKILL):  # it may be about to end by itself
        found = {pid: command for pid, command in at_work_in(folder).items() if pid not in but}
        if not found:
            break
        if signum:
            left.update(found)
            for pid in found:
                with contextlib.suppress(OSError):
                    os.kill(pid, signum)
        time.sleep(1.0)
    with contextlib.suppress(OSError):
        print(json.dumps(list(left.values())), flush=True)
    shutil.rmtree(folder, ignore_errors=True)


def without_a_detour() -> Dict[str, str]:
    """The PATH where `git` is git itself. On a Mac the one of the system is a program that looks for it each time, which
    takes as long as most of what the tests ask it, and starting git is most of what they do."""
    found = subprocess.run(["git", "--exec-path"], capture_output=True, text=True).stdout.strip() if sys.platform == "darwin" else ""
    return {"PATH": f"{found}{os.pathsep}{os.environ['PATH']}"} if found and (pathlib.Path(found) / "git").is_file() else {}


class Run:
    def __init__(self, folder: pathlib.Path, names: List[str]) -> None:
        self.folder = folder
        self.left: "queue.SimpleQueue[str]" = queue.SimpleQueue()
        for name in names:
            self.left.put(name)
        self.path = without_a_detour()
        self.took: List[Tuple[float, str]] = []
        self.ran = self.skipped = 0
        self.failed: List[str] = []
        self.lock = threading.Lock()

    def _start(self) -> "subprocess.Popen[str]":
        environment = {**os.environ, **self.path, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(self.folder.parent / "t")}
        return subprocess.Popen(
            [sys.executable, str(self.folder / "tools" / "test.py"), "--one-after-the-other"], cwd=str(self.folder), env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def _end(self, process: "subprocess.Popen[str]") -> None:
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()
        process.wait()

    def work(self) -> None:
        process, before = self._start(), []  # type: Tuple[subprocess.Popen[str], List[str]]
        while True:
            try:
                name = self.left.get_nowait()
            except queue.Empty:
                return self._end(process)
            assert process.stdin and process.stdout
            late = threading.Timer(MAX_SECONDS, process.kill)
            late.start()
            began = time.monotonic()
            process.stdin.write(name + "\n")
            process.stdin.flush()
            answer = process.stdout.readline()
            late.cancel()
            if not answer:
                self._end(process)
            took = time.monotonic() - began
            ended = f"The process that ran it ended with {process.returncode} after {took:.0f} seconds. It ran these before: {', '.join(before[-5:]) or 'none'}"
            went: Dict[str, Any] = json.loads(answer) if answer else {"ok": False, "skipped": 0, "said": ended}
            before.append(name)
            with self.lock:
                self.ran += 1
                self.took.append((took, name.removeprefix("tests.")))
                self.skipped += went["skipped"]
                if not went["ok"]:
                    self.failed.append(name)
                    print(f"\n{name.removeprefix('tests.')}\n{in_short(went['said'])}", flush=True)
            if not answer:
                process, before = self._start(), []


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("words", nargs="*", help="run only the tests that have one of these in their name")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="how many at a time (half of the processors)")
    chosen = parser.parse_args()
    for one in (signal.SIGINT, getattr(signal, "SIGHUP", signal.SIGINT)):  # a program in the background may ignore them, and then those of the tests do too
        signal.signal(one, signal.default_int_handler)
    if hasattr(os, "nice"):
        os.nice(15)
    began = time.monotonic()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        folder = pathlib.Path(temporary).resolve() / "overseer"
        (folder.parent / "t").mkdir()
        guard = subprocess.Popen(
            [sys.executable, str(pathlib.Path(__file__).resolve()), "--see-to-the-end", str(folder.parent)], cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True
        ) if os.name == "posix" else None
        shutil.copytree(ROOT, folder, symlinks=True, ignore=LEFT_OUT)
        os.chdir(folder)
        sys.path[:0] = [str(folder / "src"), str(folder)]
        first = changed()
        names = [n for n in _names(unittest.defaultTestLoader.discover("tests", top_level_dir=".")) if not chosen.words or any(word in n for word in chosen.words)]
        names.sort(key=lambda name: name.split(".")[1] not in first)
        if not names:
            print("No test has that in its name.", file=sys.stderr)
            return 1
        jobs = min(max(1, chosen.jobs), len(names))
        print(f"{len(names)} tests, {jobs} at a time", flush=True)
        run = Run(folder, names)
        workers = [threading.Thread(target=run.work, daemon=True) for _ in range(jobs)]
        for worker in workers:
            worker.start()
        told = began
        while any(worker.is_alive() for worker in workers):
            time.sleep(0.1)
            if time.monotonic() - told > TELL_SECONDS:
                told = time.monotonic()
                print(f"{run.ran} of {len(names)} after {(told - began) / 60:.0f} min, {len(run.failed) or 'none'} failed", flush=True)
        left = json.loads(guard.communicate()[0] or "[]") if guard else []
    if left:
        print("\nStill at work after the tests, and ended now:\n" + "\n".join(f"- {command[:200]}" for command in left))
    print(f"\n{run.ran} tests ran in {time.monotonic() - began:.0f} seconds. {len(run.failed) or 'None'} failed, {run.skipped} skipped.")
    slow = [f"{name} ({took:.0f} s)" for took, name in sorted(run.took, reverse=True)[:SLOWEST] if took >= 1]
    if slow:
        print(f"The slowest: {', '.join(slow)}")
    for name in run.failed:
        print(f"- {name.removeprefix('tests.')}")
    return 1 if run.failed or run.ran != len(names) else 0


if __name__ == "__main__":
    sys.exit(one_after_the_other() if sys.argv[1:] == ["--one-after-the-other"] else see_to_the_end(pathlib.Path(sys.argv[2])) if sys.argv[1:2] == ["--see-to-the-end"] else main())
