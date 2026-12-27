"""What Overseer keeps in `.overseer/`: concurrent updates, damaged files, modes, and what is deleted."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Callable, Dict, Optional
from unittest import mock

from overseer import session
from overseer.config import OverseerConfig
from overseer.decisions import DecisionStore
from overseer.orchestrator import Overseer
from overseer.providers import ProviderResult
from overseer.quotas import read_asked_quota
from overseer.session import SessionStore
from overseer.state import OverseerStore
from tests.helpers import LoopCase, result
from tests.test_lock import CHILD_ENV

WRITER = """
import pathlib, sys
from overseer.state import OverseerStore
store = OverseerStore(pathlib.Path(sys.argv[1]))
print("ready", flush=True)
for i in range(60):
    store.set_cooldown(f"child-{i}", 4e9)
"""


class DirCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        self.dir = self.root / ".overseer"
        self.dir.mkdir()


class TestUpdates(DirCase):
    def test_two_processes_do_not_erase_each_others_state(self) -> None:
        store = OverseerStore(self.root)
        child = subprocess.Popen(
            [sys.executable, "-c", WRITER, str(self.root)], stdout=subprocess.PIPE, text=True, env=CHILD_ENV
        )
        try:
            assert child.stdout is not None
            child.stdout.readline()
            for i in range(60):
                store.set_cooldown(f"parent-{i}", 4e9)
        finally:
            child.communicate(timeout=30)
        self.assertEqual(len(store.get_cooldowns()), 120)

    def test_an_infinite_cooldown_does_not_block_a_provider_forever(self) -> None:
        store = OverseerStore(self.root)
        store.state_path.write_text('{"cooldowns": {"claude": Infinity, "codex": 4e9}}', encoding="utf-8")
        self.assertEqual(store.get_cooldowns(), {"codex": 4e9})


class TestDamagedFiles(DirCase):
    def test_copies_set_aside_in_the_same_second_are_all_kept(self) -> None:
        store = SessionStore(self.root)
        with mock.patch("overseer.state.time.time", return_value=1000.0):
            for content in ("{first", "{second", "{third"):
                store.session_path.write_text(content, encoding="utf-8")
                store.load()
        kept = sorted(p.read_text(encoding="utf-8") for p in self.dir.glob("session.json.corrupt-*"))
        self.assertEqual(kept, ["{first", "{second", "{third"])

    def test_the_notice_does_not_go_into_the_output_of_a_command(self) -> None:
        (self.dir / "state.json").write_text("{broken", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            print(json.dumps(Overseer(OverseerConfig(repo_root=self.root)).store.get_cooldowns()))
        self.assertEqual(json.loads(out.getvalue()), {})
        self.assertIn("state.json was not valid", err.getvalue())
        self.assertIn("unpushed commits", err.getvalue())


class TestTurnFiles(DirCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = SessionStore(self.root)
        self.store.ensure_turns_dir()

    def add(self, name: str, *, age: float, size: int = 1) -> pathlib.Path:
        path = self.store.turns_dir / name
        path.write_bytes(b"x" * size)
        os.utime(path, (time.time() - age, time.time() - age))
        return path

    def left(self) -> list:
        return sorted(p.name for p in self.store.turns_dir.iterdir())

    def test_only_the_newest_files_are_kept(self) -> None:
        for turn in range(1, 6):
            self.add(f"turn-{turn}-codex-out.md", age=100 - turn)
        with mock.patch.object(session, "MAX_RUN_FILES", 2):
            self.store.prune_turns_dir()
        self.assertEqual(self.left(), ["turn-4-codex-out.md", "turn-5-codex-out.md"])

    def test_large_logs_are_bounded_by_size(self) -> None:
        for turn in range(1, 6):
            self.add(f"turn-{turn}-codex-out.md.log", age=100 - turn, size=40)
        with mock.patch.object(session, "MAX_RUN_BYTES", 100):
            self.store.prune_turns_dir()
        self.assertEqual(self.left(), ["turn-4-codex-out.md.log", "turn-5-codex-out.md.log"])

    def test_a_recovery_patch_goes_by_age_alone(self) -> None:
        self.add("turn-1-recovery-a.patch", age=29 * 86400)
        self.add("turn-1-recovery-b.patch", age=31 * 86400)
        with mock.patch.object(session, "MAX_RUN_FILES", 0):
            self.store.prune_turns_dir()
        self.assertEqual(self.left(), ["turn-1-recovery-a.patch"])

    def test_files_that_are_not_of_a_turn_are_left_alone(self) -> None:
        self.add("notes.md", age=400 * 86400)
        with mock.patch.object(session, "MAX_RUN_FILES", 0):
            self.store.prune_turns_dir()
        self.assertEqual(self.left(), ["notes.md"])

    def test_a_directory_left_open_by_an_earlier_version_is_closed(self) -> None:
        self.store.turns_dir.chmod(0o755)
        self.store.ensure_turns_dir()
        self.assertEqual(stat.S_IMODE(self.store.turns_dir.stat().st_mode), 0o700)


class TestModes(unittest.TestCase):
    """What `.overseer/` holds quotes the repository and the conversation."""

    def setUp(self) -> None:
        self.addCleanup(os.umask, os.umask(0o022))

    def _uses(self) -> Dict[str, Callable[[pathlib.Path], object]]:
        def answer(root: pathlib.Path) -> None:
            (root / "custom").mkdir()
            (root / "custom" / "decisions.json").write_text('[{"id": "a"}]', encoding="utf-8")
            DecisionStore(root, decisions_dir="custom").answer("a", "x")

        def quotas(root: pathlib.Path) -> None:
            read_asked_quota("antigravity", env={}, runner=lambda _env: (0, "{}"), cache_path=root / ".overseer" / "cache.json")

        return {
            "state": lambda root: OverseerStore(root).set_cooldown("codex", 4e9),
            "conversation": lambda root: SessionStore(root).append_turn(role="user", content="secret"),
            "turn files": lambda root: SessionStore(root).ensure_turns_dir(),
            "answer": answer,
            "quotas": quotas,
        }

    def test_the_directory_is_created_closed_to_other_users(self) -> None:
        for name, use in self._uses().items():
            with self.subTest(use=name), tempfile.TemporaryDirectory() as td:
                use(pathlib.Path(td))
                self.assertEqual(stat.S_IMODE((pathlib.Path(td) / ".overseer").stat().st_mode), 0o700)

    def test_one_left_open_by_an_earlier_version_is_closed(self) -> None:
        for name, use in self._uses().items():
            with self.subTest(use=name), tempfile.TemporaryDirectory() as td:
                root = pathlib.Path(td) / ".overseer"
                root.mkdir(mode=0o755)
                use(pathlib.Path(td))
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)


class TestTurn(LoopCase):
    def test_a_directory_deleted_during_the_turn_comes_back_closed(self) -> None:
        self.addCleanup(os.umask, os.umask(0o022))

        def wipe(role: str, _prompt: pathlib.Path, out: pathlib.Path, _resume: Optional[str]) -> ProviderResult:
            shutil.rmtree(out.parent.parent)
            out.parent.mkdir(parents=True)
            out.write_text("done\n", encoding="utf-8")
            return result("codex", role, out)

        h = self.harness(impl=wipe)
        h.ov.ask("clean up", role="chat")
        self.assertEqual(stat.S_IMODE((h.repo / ".overseer").stat().st_mode), 0o700)

    def test_a_recovery_patch_is_readable_by_the_user_only(self) -> None:
        h = self.harness()
        (h.repo / "partial.txt").write_text("partial work\n", encoding="utf-8")
        patch = h.ov._save_recovery_patch(1, "test")
        assert patch is not None
        self.assertEqual(stat.S_IMODE(patch.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(patch.parent.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
