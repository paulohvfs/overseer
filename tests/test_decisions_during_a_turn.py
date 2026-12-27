"""The user's questions and answers while an agent works: what is typed, and what the agent does to the files."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
import urllib.request
from typing import Any, Callable, Dict, List, Optional
from unittest import mock

from overseer import decisions
from overseer.decisions import DecisionStore, _answers_lock, stop_decisions_servers
from overseer.live import LIVE_NAME

from tests.helpers import LoopHarness, git
from tests.test_lock import CHILD_ENV
from tests.test_tree_tracking import TrackingCase

D1 = {"id": "D1", "title": "Rename the flag?", "options": ["yes", "no"]}
D2 = {"id": "D2", "title": "Drop Python 3.9?", "options": ["yes", "no"]}
CONTINUE = "Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n"


def _answer_from_another_terminal(h: LoopHarness, item: str, option: str) -> None:
    argv = [sys.executable, "-m", "overseer.cli", "answer", item, option]
    subprocess.run(argv, cwd=h.repo, env=CHILD_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=60)


class DecisionsCase(TrackingCase):
    def start(self, turn: Callable[[LoopHarness, DecisionStore], None], items: List[Dict[str, Any]], *, root: str = "w", **config: object) -> LoopHarness:
        """A harness with these questions, whose first turn runs `turn` and whose second one finishes the goal."""

        def impl(h: LoopHarness, n: int) -> Optional[str]:
            if n == 1:
                turn(h, h.ov.decisions)
                return CONTINUE
            return None

        h = self.loop(impl, root=root, cross_review=False, auto_push=False, **config)
        self.addCleanup(stop_decisions_servers)
        self.write_items(h.ov.decisions, items)
        return h

    def write_items(self, store: DecisionStore, items: List[Dict[str, Any]]) -> None:
        store.root.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text(json.dumps(items), encoding="utf-8")

    def run_loop(self, h: LoopHarness) -> str:
        """Runs both turns, and returns what the second one was told about the decisions."""
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(len(h.prompts), 2)
        return h.prompts[1][2].partition("## Pending human decisions")[2].partition("\n## ")[0]


class TestAnswerGivenDuringTheTurn(DecisionsCase):
    def test_the_panel_knows_which_questions_were_there_before_the_turn(self) -> None:
        told: List[Any] = []

        def turn(h: LoopHarness, store: DecisionStore) -> None:
            self.write_items(store, [D1, D2])
            told.append(json.loads((h.repo / ".overseer" / LIVE_NAME).read_text(encoding="utf-8"))["asked"])

        h = self.start(turn, [D1])
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(told, [[decisions._question_digest(D1)]])

    def test_it_survives_an_agent_that_writes_back_the_answers_it_had_read(self) -> None:
        def turn(h: LoopHarness, store: DecisionStore) -> None:
            _answer_from_another_terminal(h, "D2", "no")
            self.write_items(store, [D2])
            store.answers_path.write_text("{}", encoding="utf-8")

        h = self.start(turn, [D1, D2])
        h.ov.decisions.answer("D1", "yes")
        told = self.run_loop(h)
        self.assertIn("`D2` — Drop Python 3.9?: user chose `no`", told)
        self.assertNotIn("D1", told)
        self.assertRegex(h.out.getvalue(), r"answer to D2.*is back")

    def test_it_survives_the_deletion_of_the_whole_directory(self) -> None:
        def turn(h: LoopHarness, store: DecisionStore) -> None:
            store.answer("D2", "no")
            shutil.rmtree(store.root)

        h = self.start(turn, [D1, D2])
        h.ov.decisions.answer("D1", "yes")
        told = self.run_loop(h)
        self.assertIn("Rename the flag?: user chose `yes`", told)
        self.assertIn("Drop Python 3.9?: user chose `no`", told)

    def test_what_the_agent_applied_or_replaced_does_not_come_back(self) -> None:
        for name, left in (("applied", []), ("replaced", [{**D2, "title": "Drop the users table?"}])):
            with self.subTest(name):

                def turn(h: LoopHarness, store: DecisionStore) -> None:
                    store.answer("D2", "no")
                    self.write_items(store, left)
                    store.answers_path.write_text("{}", encoding="utf-8")

                h = self.start(turn, [D1, D2], root=name)
                h.ov.decisions.answer("D1", "yes")
                self.assertNotIn("user chose", self.run_loop(h))
                self.assertNotIn("put back", h.out.getvalue())

    def test_an_answer_that_the_agent_did_not_get_brings_back_the_question_it_deleted(self) -> None:
        """D1 was answered before the turn, and D2, or D1 again, during it."""
        for decisions_dir in ("", "docs/decisions"):
            for late, option, not_told in (("D2", "no", "D1"), ("D1", "no", "user chose `yes`")):
                with self.subTest(decisions_dir=decisions_dir, late=late):

                    def turn(_h: LoopHarness, store: DecisionStore, late: str = late, option: str = option) -> None:
                        store.answer(late, option, "I thought it over")
                        store.items_path.unlink()
                        store.answers_path.unlink()

                    h = self.start(turn, [D1, D2] if late == "D2" else [D1], root=f"{late}-{len(decisions_dir)}", decisions_dir=decisions_dir)
                    h.ov.decisions.answer("D1", "yes")
                    told = self.run_loop(h)
                    self.assertIn(f"user chose `{option}` (note: I thought it over)", told)
                    self.assertNotIn(not_told, told)
                    self.assertRegex(h.out.getvalue(), rf"decisions\.json .*deleted during the turn, and put back.*\n.*Your answer to {late}, given during the turn, was erased by the agent, and is back")
                    self.assertEqual("without D1 (`yes`)" in h.out.getvalue(), late == "D2")

    def test_the_user_is_told_of_an_answer_to_a_question_that_the_agent_took_out(self) -> None:
        for name, left in (("changed", json.dumps([D2])), ("not readable", "[")):
            with self.subTest(name):

                def turn(_h: LoopHarness, store: DecisionStore, left: str = left) -> None:
                    store.answer("D1", "no", "after all")
                    store.items_path.write_text(left, encoding="utf-8")

                h = self.start(turn, [D1, D2], root=name)
                h.ov.decisions.answer("D1", "yes")
                self.run_loop(h)
                self.assertEqual("You answered D1 (`no`, after all) during the turn, in which the agent took the question out" in h.out.getvalue(), name == "changed")

    def test_an_answer_from_before_the_turn_that_the_agent_cleared_stays_cleared(self) -> None:
        h = self.start(lambda h, store: store.answers_path.write_text("{}", encoding="utf-8"), [D1])
        h.ov.decisions.answer("D1", "yes")
        self.assertNotIn("user chose", self.run_loop(h))

    def test_the_user_is_told_when_it_cannot_be_put_back(self) -> None:
        def turn(h: LoopHarness, store: DecisionStore) -> None:
            store.answer("D2", "no")
            store.answers_path.write_text("{}", encoding="utf-8")
            lock = _answers_lock(h.repo / ".overseer" / "answers.lock")
            lock.__enter__()
            self.addCleanup(lock.__exit__, None, None, None)

        h = self.start(turn, [D2])
        with mock.patch.object(decisions, "_ANSWERS_LOCK", mock.MagicMock()), mock.patch.object(decisions, "LOCK_WAIT_SECONDS", 0.0):
            self.run_loop(h)
        self.assertRegex(h.out.getvalue(), r"D2.* lost.*[Aa]nswer again")


class TestCustomDirectory(DecisionsCase):
    def _clean(self, h: LoopHarness, _store: DecisionStore) -> None:
        git(h.repo, "clean", "-fdq")

    def test_answers_to_the_questions_that_a_cleaning_left_come_back(self) -> None:
        h = self.start(self._clean, [D1, D2], decisions_dir="docs/decisions")
        git(h.repo, "add", "docs")
        git(h.repo, "commit", "-q", "-m", "questions")
        h.ov.decisions.answer("D1", "yes")
        told = self.run_loop(h)
        self.assertIn("Rename the flag?: user chose `yes`", told)
        self.assertIn("`D2` — Drop Python 3.9?", told)
        self.assertRegex(h.out.getvalue(), r"docs/decisions/answers\.json deleted during the turn, and put back")

    def test_open_questions_deleted_by_a_cleaning_come_back(self) -> None:
        """D1 was answered, and the agent had it to apply; D3 is answered during the turn."""

        def turn(h: LoopHarness, store: DecisionStore) -> None:
            store.answer("D3", "no")
            self._clean(h, store)

        d3 = {**D2, "id": "D3", "title": "Drop Windows?"}
        h = self.start(turn, [D1, D2, d3], decisions_dir="docs/decisions")
        h.ov.decisions.answer("D1", "yes")
        told = self.run_loop(h)
        self.assertNotIn("D1", told)
        self.assertRegex(told, r"(?s)Drop Windows\?: user chose `no`.*Open decisions.*`D2` — Drop Python 3\.9\?")
        self.assertRegex(h.out.getvalue(), r"docs/decisions/decisions\.json deleted during the turn, and put back, without D1 \(`yes`\)\. The agent had to apply")

    def test_cleaning_by_an_agent_that_did_not_get_the_answer_loses_nothing(self) -> None:
        """A reviewer is not told of the decisions."""
        store = self.start(self._clean, [], decisions_dir="docs/decisions").ov.decisions
        self.write_items(store, [D1])
        store.answer("D1", "yes")
        store.summary_for_prompt()  # of an earlier turn
        before = store.snapshot()
        store.items_path.unlink()
        store.answers_path.unlink()
        store.restore(before, wiped=False)
        self.assertEqual([len(found) for found in store.open_and_answered()], [0, 1])

    def test_applied_question_stays_removed_however_the_agent_cleared_it(self) -> None:
        """It may also have cleaned the files without a look at them, so what the user answered is told."""
        for name in ("both files deleted", "answers emptied"):
            with self.subTest(name):

                def turn(_h: LoopHarness, store: DecisionStore) -> None:
                    store.items_path.unlink()
                    if name == "answers emptied":
                        store.answers_path.write_text("{}", encoding="utf-8")
                    else:
                        store.answers_path.unlink()

                h = self.start(turn, [D1], root=name, decisions_dir="docs/decisions")
                h.ov.decisions.answer("D1", "yes", "from 2.0 on")
                self.assertEqual(self.run_loop(h), "")
                self.assertFalse(h.ov.decisions.items_path.exists())
                self.assertNotIn("put back", h.out.getvalue())
                told = "docs/decisions/decisions.json deleted during the turn, with D1 (`yes`, from 2.0 on). The agent had to apply what you answered"
                self.assertEqual(h.out.getvalue().count(told), 1)

    def test_an_answer_given_between_two_loops_does_not_pause_the_second(self) -> None:
        def impl(h: LoopHarness, n: int) -> Optional[str]:
            if n > 1:
                return None
            self.write_items(h.ov.decisions, [D2])
            h.ov.decisions.answers_path.write_text("{}", encoding="utf-8")
            return "OVERSEER_NEXT: PAUSE_FOR_USER: D2\n"

        h = self.loop(impl, cross_review=False, auto_push=False, decisions_dir="docs/decisions")
        self.addCleanup(stop_decisions_servers)
        self.write_items(h.ov.decisions, [D1])
        h.ov.decisions.answer("D1", "yes")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        h.ov.decisions.answer("D2", "no")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual((len(h.prompts), h.ov.loop_failed), (2, False), h.out.getvalue())
        self.assertIn("Drop Python 3.9?: user chose `no`", h.prompts[1][2])
        self.assertNotIn("both changed", h.out.getvalue())

    def test_files_that_the_agent_cleared_stay_as_it_left_them(self) -> None:
        def turn(_h: LoopHarness, store: DecisionStore) -> None:
            self.write_items(store, [D2])
            store.answers_path.unlink()

        h = self.start(turn, [D1, D2], decisions_dir="docs/decisions")
        h.ov.decisions.answer("D1", "yes")
        told = self.run_loop(h)
        self.assertNotIn("user chose", told)
        self.assertIn("`D2` — Drop Python 3.9?", told)
        self.assertFalse(h.ov.decisions.answers_path.exists())
        self.assertNotIn("put back", h.out.getvalue())
        self.assertNotIn("deleted during the turn", h.out.getvalue())


class TestLiveCommands(DecisionsCase):
    def test_decisions_prints_a_link_that_can_answer(self) -> None:
        h = self.start(lambda h, _store: h.ov.handle_live_line("/decisions"), [D1])
        self.run_loop(h)
        origin, token = re.search(r"(http://127\.0\.0\.1:\d+)/decisions\?token=(\S+)", h.out.getvalue()).groups()  # type: ignore[union-attr]
        headers = {"Content-Type": "application/json", "X-Overseer-Token": token}
        request = urllib.request.Request(f"{origin}/api/answers/D1", data=b'{"option": "no"}', headers=headers)
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
        self.assertIn("user chose `no`", h.ov.decisions.summary_for_prompt())

    def test_no_server_starts_when_there_is_nothing_to_decide(self) -> None:
        h = self.start(lambda h, _store: h.ov.handle_live_line("/decisions"), [])
        self.run_loop(h)
        self.assertIn("No decision waits for you", h.out.getvalue())
        self.assertEqual(decisions._SERVERS, {})

    def test_an_option_of_several_words_can_be_typed(self) -> None:
        question = {"id": "db", "options": ["Keep SQLite", {"label": "Move to Postgres"}]}
        h = self.start(lambda h, _store: h.ov.handle_live_line("/answer db Keep SQLite for now"), [question])
        self.assertIn("user chose `Keep SQLite` (note: for now)", self.run_loop(h))
        argv = [sys.executable, "-m", "overseer.cli", "answer", "db", "Move", "to", "Postgres"]
        done = subprocess.run(argv, cwd=h.repo, env=CHILD_ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual((done.returncode, done.stdout), (0, "Saved: db -> Move to Postgres\n"), done.stderr)


if __name__ == "__main__":
    unittest.main()
