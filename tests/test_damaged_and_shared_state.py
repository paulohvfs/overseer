"""state.json, session.json and `runs/`: values of the wrong type, two threads that write at once, who can read
the files, and how much of them is kept."""

from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from typing import Callable, Dict, Optional, Tuple
import contextlib
import os
import stat
import time

from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter, ProviderResult

from tests.helpers import FakeAdapter, NOW, make_overseer, result, run_repl


def _chat_overseer(root: pathlib.Path, answer: str = "hello") -> Tuple[Overseer, pathlib.Path, io.StringIO]:
    def handler(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
        out.write_text(answer + "\n", encoding="utf-8")
        return result("codex", role, out)

    ov, repo, _origin, out = make_overseer(root, lambda r: {k: FakeAdapter(k, r, handler) for k in ("claude", "codex", "antigravity")})
    return ov, repo, out


def _state_dir(repo: pathlib.Path) -> pathlib.Path:
    path = repo / ".overseer"
    path.mkdir(exist_ok=True)
    return path


def _commands(ov: Overseer) -> Dict[str, Callable[[], object]]:
    """What `overseer status`, `overseer quotas` and a turn do with the state on disk."""
    return {
        "status": lambda: (ov.session.load().get("turn_count"), ov.store.get_cooldowns(), ov.store.read_lock()),
        "quotas": lambda: ov.quotas(),
        "ask": lambda: ov.ask("hi").status,
    }


class TestFieldsOfTheWrongType(unittest.TestCase):
    def _assert_commands_survive(self, file_name: str, content: str) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov, repo, _out = _chat_overseer(pathlib.Path(td))
            target = _state_dir(repo) / file_name
            for label, command in _commands(ov).items():
                target.write_text(content, encoding="utf-8")
                try:
                    result = command()
                except (AttributeError, KeyError, TypeError, ValueError) as exc:
                    self.fail(f"{file_name} = {content!r} derrubou `{label}`: {type(exc).__name__}: {exc}")
                if label == "ask":
                    self.assertEqual(result, "DONE")

    def test_non_numeric_cooldown_in_state_json_does_not_crash_commands(self) -> None:
        self._assert_commands_survive("state.json", '{"cooldowns": {"claude": "soon"}}')

    def test_wrong_typed_cooldowns_in_state_json_do_not_crash_commands(self) -> None:
        """A list, null, text, or a value that is null or a list."""
        for content in (
            '{"cooldowns": []}',
            '{"cooldowns": null}',
            '{"cooldowns": "abc"}',
            '{"cooldowns": {"claude": null}}',
            '{"cooldowns": {"claude": [1]}}',
        ):
            with self.subTest(state_json=content):
                self._assert_commands_survive("state.json", content)

    def test_wrong_typed_fields_in_session_json_do_not_crash_commands(self) -> None:
        for content in (
            '{"turns": null}',
            '{"turns": "abc"}',
            '{"turns": {}}',
            '{"turns": [1, 2]}',
            '{"turns": [{"role": "user"}]}',
            '{"turns": [{"role": "user", "content": null}]}',
            '{"turn_count": "x"}',
            '{"turn_count": null}',
        ):
            with self.subTest(session_json=content):
                self._assert_commands_survive("session.json", content)


class TestDamagedSessionIsReported(unittest.TestCase):
    def test_user_is_told_when_a_corrupt_session_file_is_set_aside(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov, repo, out = _chat_overseer(pathlib.Path(td))
            ov.ask("remember that the deploy key is in vault A")
            session_path = _state_dir(repo) / "session.json"
            self.assertGreaterEqual(json.loads(session_path.read_text(encoding="utf-8"))["turn_count"], 2)
            session_path.write_text("<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> other\n", encoding="utf-8")
            out.truncate(0)
            out.seek(0)
            captured_out, captured_err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
                run_repl(ov, ["/status", "what did I ask you to remember?", "/exit"])
            self.assertTrue(list(_state_dir(repo).glob("session.json.corrupt-*")))
            everything = (out.getvalue() + captured_out.getvalue() + captured_err.getvalue()).lower()
            self.assertTrue(
                "corrupt" in everything or "session.json" in everything,
                everything[-300:],
            )


class TestTwoThreadsThatWrite(unittest.TestCase):
    def test_live_switch_does_not_lose_turns_recorded_by_the_main_thread(self) -> None:
        """The switch is typed in the live input, which is another thread."""
        total = 40
        for round_no in range(5):
            with tempfile.TemporaryDirectory() as td:
                ov, _repo, _out = _chat_overseer(pathlib.Path(td))
                stop = threading.Event()

                def typist() -> None:
                    i = 0
                    while not stop.is_set():
                        ov.handle_live_line("/switch codex" if i % 2 == 0 else "/switch auto")
                        i += 1

                thread = threading.Thread(target=typist, daemon=True)
                thread.start()
                try:
                    for i in range(total):
                        ov.session.append_turn(role="user", content=f"turn {i}")
                finally:
                    stop.set()
                    thread.join(timeout=10)
                data = ov.session.load()
                self.assertEqual(
                    (data["turn_count"], len(data["turns"])),
                    (total, total),
                    f"round {round_no}",
                )

    def test_confirmed_live_switch_is_not_undone_by_a_concurrent_turn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov, _repo, _out = _chat_overseer(pathlib.Path(td))
            stop = threading.Event()

            def appender() -> None:
                i = 0
                while not stop.is_set():
                    ov.session.append_turn(role="user", content=f"t{i}")
                    i += 1

            thread = threading.Thread(target=appender, daemon=True)
            thread.start()
            lost = 0
            attempts = 150
            try:
                for i in range(attempts):
                    target = "codex" if i % 2 == 0 else "antigravity"
                    ov.handle_live_line(f"/switch {target}")
                    time.sleep(0.002)
                    if ov.session.load().get("pinned_provider") != target:
                        lost += 1
            finally:
                stop.set()
                thread.join(timeout=10)
            self.assertEqual(lost, 0, f"{lost} of {attempts} confirmed switches were undone")

    def test_cooldown_set_by_the_main_thread_survives_concurrent_cleanup(self) -> None:
        """The input thread removes expired cooldowns, as /quotas does."""
        total = 60
        with tempfile.TemporaryDirectory() as td:
            ov, _repo, _out = _chat_overseer(pathlib.Path(td))
            stop = threading.Event()

            def cleaner() -> None:
                while not stop.is_set():
                    ov.store.set_cooldown("expired", NOW - 10)  # so that there is something to remove
                    ov.store.clear_expired_cooldowns(NOW)

            thread = threading.Thread(target=cleaner, daemon=True)
            thread.start()
            try:
                for i in range(total):
                    ov.store.set_cooldown(f"provider-{i}", NOW + 1000)
            finally:
                stop.set()
                thread.join(timeout=10)
            kept = [name for name in ov.store.get_cooldowns(NOW) if name.startswith("provider-")]
            self.assertEqual(len(kept), total, f"{len(kept)} of {total} are left")


class TestFilesOfTheRuns(unittest.TestCase):
    def test_run_artifacts_are_not_readable_by_group_or_others(self) -> None:
        """The answer, the log and the recovery patch have the mode of the prompt and of session.json (0600),
        under umask 022."""
        script = "import pathlib, sys; pathlib.Path('wip.txt').write_text('partial work\\n'); print('partial answer'); sys.exit(3)"

        class CrashingCLI(ProviderAdapter):
            """The real run(): it edits a file, prints an answer and crashes, which leaves an answer, a log
            and a recovery patch."""

            def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
                return [sys.executable, "-c", script]

        def adapters(repo: pathlib.Path) -> Dict[str, ProviderAdapter]:
            built: Dict[str, ProviderAdapter] = {}
            for name in ("claude", "codex", "antigravity"):
                adapter = CrashingCLI(repo, {})
                adapter.name = name
                built[name] = adapter
            return built

        previous = os.umask(0o022)
        try:
            with tempfile.TemporaryDirectory() as td:
                ov, repo, _origin, _out = make_overseer(pathlib.Path(td), adapters)
                outcome = ov.ask("do something")
                self.assertEqual(outcome.status, "ERROR")
                runs = repo / ".overseer" / "runs"
                files = sorted(p for p in runs.rglob("*") if p.is_file())
                self.assertGreaterEqual(len(files), 3, [p.name for p in files])
                self.assertTrue(any(p.suffix == ".patch" for p in files))
                loose = {p.name: oct(stat.S_IMODE(p.stat().st_mode)) for p in files if stat.S_IMODE(p.stat().st_mode) & 0o077}
                self.assertEqual(loose, {})
        finally:
            os.umask(previous)

    def test_runs_directory_does_not_keep_every_artifact_forever(self) -> None:
        """3000 files of turns of a year ago: some of them go, whatever the rule is (age, number or size)."""
        with tempfile.TemporaryDirectory() as td:
            ov, repo, _out = _chat_overseer(pathlib.Path(td), answer="Nothing to do.\nOVERSEER_NEXT: DONE")
            ov.ask("warm up")  # makes .overseer/runs the way Overseer does
            for i in range(1600):  # the session is at turn 1600 or so: these files are from much earlier turns
                ov.session.append_turn(role="user", content=f"old turn {i}")
            runs = repo / ".overseer" / "runs"
            year_ago = time.time() - 365 * 86400
            filler = "x" * 4096
            old_files = []
            for turn in range(1, 1501):
                for suffix in ("prompt.md", "out.md"):
                    path = runs / f"turn-{turn}-codex-{suffix}"
                    path.write_text(filler, encoding="utf-8")
                    os.utime(path, (year_ago, year_ago))
                    old_files.append(path)
            self.assertEqual(len(old_files), 3000)

            ov.ask("another question")
            run_repl(ov, ["/new", "one more question", "/exit"])
            ov.run_autonomous_loop("Check the project", max_steps=1, draw_header=False)

            survivors = sum(1 for path in old_files if path.exists())
            self.assertLess(
                survivors,
                len(old_files),
                f"{sum(1 for _ in runs.iterdir())} files are left",
            )


if __name__ == "__main__":
    unittest.main()
