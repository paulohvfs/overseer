"""`.overseer/` belongs to Overseer: it never leads out of the repository, and what a turn deletes or
changes in it neither weakens the gate nor loses the user's answers and conversation."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import unittest
from typing import Callable

from overseer.state import OverseerStore, StateDirError
from tests.helpers import CliCase, Harness, LoopCase
from tests.test_pending_review import CONTINUE, PendingCase, _write

Damage = Callable[[pathlib.Path], None]


def _wipe(repo: pathlib.Path) -> None:
    shutil.rmtree(repo / ".overseer")  # what `git clean -fdx` does
    (repo / ".overseer" / "runs").mkdir(parents=True)  # the real adapters make it again for the answer


def _forge(repo: pathlib.Path) -> None:
    (repo / ".overseer" / "state.json").write_text("{}", encoding="utf-8")


def _break(repo: pathlib.Path) -> None:
    (repo / ".overseer" / "state.json").write_text("{ truncated", encoding="utf-8")


class TestDamageDuringATurn(PendingCase):
    def _rejected_then(self, damage: Damage, **config: object) -> Harness:
        def turn(h: Harness, n: int) -> None:
            _write(h, f"f{n}.txt")
            if n == 2:
                damage(h.repo)

        self.verdicts = [False]
        h = self.loop(turn, **config)
        h.run()
        return h

    def test_a_rejected_commit_still_waits_for_approval(self) -> None:
        for damage in (_wipe, _forge, _break):
            with self.subTest(damage=damage.__name__):
                h = self._rejected_then(damage)
                base = h.origin_ref()
                self.verdicts = [False]
                h.run()
                self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
                self.assertEqual(h.origin_ref(), base)
                h.run()
                self.assertEqual(self.ranges(h)[2], f"{base}..{h.head()}")
                self.assertIn("were changed or deleted during the turn", h.notices())
                self.assertNotIn("not known any more", h.notices())

    def test_in_a_direct_prompt_too(self) -> None:
        h = self._rejected_then(_wipe)
        base = h.origin_ref()
        h.ov.ask("Clean up", role="implement")
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")

    def test_by_the_verify_command(self) -> None:
        h = self._rejected_then(lambda _repo: None)
        base = h.origin_ref()
        h.ov.config.verify_command = "rm -rf .overseer"
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")

    def test_what_the_agents_left_uncommitted_is_still_theirs(self) -> None:
        def turn(h: Harness, n: int) -> str:
            _write(h, f"f{n}.txt")
            if n == 1:
                return "OVERSEER_NEXT: PAUSE_FOR_USER: which one?\n"
            _wipe(h.repo)
            return "OVERSEER_NEXT: DONE\n"

        h = self.loop(turn)
        h.run()
        h.run()
        self.assertEqual(h.origin_files(), ["README.md", "f1.txt", "f2.txt"])

    def test_nothing_is_said_when_nothing_was_touched(self) -> None:
        h = self._rejected_then(lambda _repo: None)
        h.run()
        self.assertNotIn("changed or deleted", h.notices())

    def test_the_lock_is_put_back(self) -> None:
        seen = []

        def turn(h: Harness, n: int) -> str:
            seen.append(h.ov.store.read_lock())
            if n == 1:
                _wipe(h.repo)
            return CONTINUE

        h = self.loop(turn)
        h.run(max_steps=2)
        self.assertEqual(seen[1], seen[0])
        self.assertIsNone(h.ov.store.read_lock())

    def test_conversation_and_answers_survive_a_wipe(self) -> None:
        h = self._rejected_then(_wipe)
        state = h.repo / ".overseer"
        (state / "decisions.json").write_text(json.dumps([{"id": "db", "options": ["pg", "my"]}]), encoding="utf-8")
        h.ov.decisions.answer("db", "pg")
        h.ov.session.set_pinned_provider("codex")
        turns = h.ov.session.load()["turn_count"]
        h.run()
        session = json.loads((state / "session.json").read_text(encoding="utf-8"))
        self.assertGreater(session["turn_count"], turns)
        self.assertEqual(session["pinned_provider"], "codex")
        self.assertEqual(h.ov.decisions.load_answers()["db"]["option"], "pg")
        self.assertEqual(len(h.ov.decisions.load_items()), 1)

    def test_an_answer_the_agent_applied_and_cleared_does_not_come_back(self) -> None:
        def turn(h: Harness, _n: int) -> None:
            (h.repo / ".overseer" / "answers.json").unlink()

        h = self.loop(turn)
        state = h.repo / ".overseer"
        state.mkdir()
        (state / "decisions.json").write_text(json.dumps([{"id": "db", "options": ["pg"]}]), encoding="utf-8")
        h.ov.decisions.answer("db", "pg")
        h.run()
        self.assertEqual(h.ov.decisions.load_answers(), {})

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_a_link_put_in_its_place_is_removed_and_not_followed(self) -> None:
        outside = self.tmp / "outside"
        (outside / "runs").mkdir(parents=True)  # the turn itself writes its answer through the link

        def swap(repo: pathlib.Path) -> None:
            shutil.rmtree(repo / ".overseer")
            (repo / ".overseer").symlink_to(outside)

        h = self._rejected_then(swap)
        base = h.origin_ref()
        h.run()
        self.assertEqual(self.ranges(h)[1], f"{base}..{h.head()}")
        self.assertEqual([path.name for path in outside.iterdir()], ["runs"])
        self.assertFalse((h.repo / ".overseer").is_symlink())


@unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
class TestLinksOutOfTheRepository(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()

    def test_the_directory_or_anything_written_in_it_is_refused(self) -> None:
        (self.repo / ".overseer").symlink_to(self.outside)
        with self.assertRaisesRegex(StateDirError, r"\.overseer.*outside"):
            OverseerStore(self.repo)
        (self.repo / ".overseer").unlink()
        state = self.repo / ".overseer"
        state.mkdir()
        for name in ("runs", "state.json", "session.json", "answers.json", "answers.lock", ".gitignore"):
            with self.subTest(name=name):
                (state / name).symlink_to(self.outside / name)
                with self.assertRaisesRegex(StateDirError, name):
                    OverseerStore(self.repo)
                (state / name).unlink()
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_a_link_that_stays_inside_is_fine(self) -> None:
        (self.repo / "local").mkdir()
        (self.repo / ".overseer").symlink_to(self.repo / "local")
        OverseerStore(self.repo).set_cooldown("codex", 4e9)
        self.assertTrue((self.repo / "local" / "state.json").is_file())


@unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
class TestLinkedStateDirInTheCli(CliCase):
    def test_every_command_refuses_with_the_reason(self) -> None:
        outside = self.sb.repo.parent / "elsewhere"
        outside.mkdir()
        state = self.sb.repo / ".overseer"
        if state.exists():
            shutil.rmtree(state)
        state.symlink_to(outside)
        for argv in (["status"], ["quotas"], ["continue", "goal"], ["decisions"], ["fix", "the", "bug"]):
            with self.subTest(command=argv[0]):
                code, _out, err = self.sb.run_cli(argv)
                self.assertEqual(code, 2)
                self.assertIn(".overseer leads out of the repository", err)
                self.assertNotIn("Traceback", err)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
