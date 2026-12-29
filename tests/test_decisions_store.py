"""DecisionStore: which answers are recorded, and tolerance to the files that agents write by hand."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from typing import Any

from overseer.decisions import DecisionStore, ends_there


class DecisionStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name) / ".overseer"
        self.root.mkdir()
        self.store = DecisionStore(pathlib.Path(td.name))

    def _items(self, items: Any) -> None:
        (self.root / "decisions.json").write_text(json.dumps(items), encoding="utf-8")

    def _answers(self, answers: Any) -> None:
        (self.root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")

    def test_option_outside_the_list_is_refused(self) -> None:
        lists = {
            "options": [{"id": "a", "text": "Dark"}, {"id": "b", "text": "Light"}],
            "opcoes": [{"id": "a", "texto": "Escuro"}, {"id": "b", "texto": "Claro"}],
        }
        for key, options in lists.items():
            with self.subTest(key=key):
                self._items([{"id": "theme", key: options}])
                with self.assertRaises(KeyError) as caught:
                    self.store.answer("theme", "zzz")
                self.assertEqual(str(caught.exception), "Unknown option for theme: zzz (options: a, b)")
                self.assertFalse(self.store.answers_path.exists())

    def test_options_written_as_plain_values_are_checked_too(self) -> None:
        self._items([{"id": "theme", "options": ["dark", 2]}])
        with self.assertRaises(KeyError):
            self.store.answer("theme", "zzz")
        self.assertEqual(self.store.answer("theme", "dark")["option"], "dark")
        self.assertEqual(self.store.answer("theme", "2")["option"], "2")

    def test_refused_option_keeps_the_previous_answer(self) -> None:
        self._items([{"id": "theme", "options": [{"id": "a"}]}])
        self.store.answer("theme", "a")
        with self.assertRaises(KeyError):
            self.store.answer("theme", "zzz")
        self.assertEqual(self.store.load_answers()["theme"]["option"], "a")

    def test_what_another_worktree_settles_and_asks(self) -> None:
        other = DecisionStore(self.root.parent / "worktree")
        self._items([{"id": name, "title": name, "options": ["dark", "light"]} for name in ("theme", "size", "name")])
        for name in ("theme", "size"):
            self.store.answer(name, "dark")
        other.take_from(self.store, items=True, answers=True)
        self.assertEqual([[one.get("id") or one["item"]["id"] for one in part] for part in other.open_and_answered()], [["name"], ["theme", "size"]])
        # An agent applies one of them there, takes an open one out that was not its to take, and asks something
        other.items_path.write_text(json.dumps([{"id": "size", "title": "size", "options": ["dark", "light"]}, {"id": "bell", "title": "bell"}]), encoding="utf-8")
        other.give_to(self.store)
        self.assertEqual([item["id"] for item in self.store.load_items()], ["size", "name", "bell"])
        # What cannot be read says nothing
        other.items_path.write_text("[{", encoding="utf-8")
        other.give_to(self.store)
        self.assertEqual([item["id"] for item in self.store.load_items()], ["size", "name", "bell"])

    def test_another_worktree_does_not_lose_what_came_meanwhile(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            other = DecisionStore(pathlib.Path(folder))
            items = [{"id": name, "title": f"Which {name}?", "options": ["old", "new"]} for name in ("beam", "bell", "rope")]
            self._items(items)
            for name in ("beam", "bell", "rope"):
                self.store.answer(name, "old")
            other.take_from(self.store, items=True, answers=True)
            self.store.answer("beam", "new")  # the user thinks again, and the agent there does not know it
            other.items_path.write_text(json.dumps([{"id": "rope", "title": "Which rope for the second pier?"}]), encoding="utf-8")
            other.give_to(self.store)
            opened, answered = self.store.open_and_answered()
            self.assertEqual([(pair["item"]["id"], pair["answer"]["option"]) for pair in answered], [("beam", "new")])
            self.assertEqual([item["title"] for item in opened], ["Which rope for the second pier?"])  # under an id that was there

    def test_decision_without_a_list_accepts_free_text(self) -> None:
        for options in ({}, {"options": []}, {"options": 5}):
            with self.subTest(options=options):
                self._items([{"id": "name", **options}])
                self.assertEqual(self.store.answer("name", "aurora")["option"], "aurora")

    def test_note_alone_is_an_answer_but_nothing_at_all_is_not(self) -> None:
        self._items([{"id": "theme", "options": [{"id": "a"}]}])
        with self.assertRaises(KeyError):
            self.store.answer("theme", "", "  ")
        self.assertFalse(self.store.answers_path.exists())
        self.assertEqual(self.store.answer("theme", "", " neither ")["note"], "neither")

    def test_unknown_decision_is_refused(self) -> None:
        self._items([{"id": "theme"}])
        with self.assertRaises(KeyError) as caught:
            self.store.answer("missing", "a")
        self.assertEqual(str(caught.exception), "Decision not found: missing")

    def test_malformed_entries_are_skipped(self) -> None:
        self._items(["oops", None, 3, {"id": "db", "title": "Pick DB"}])
        for answers in ({"db": "a"}, {"db": None}, ["db"], None):
            with self.subTest(answers=answers):
                self._answers(answers)
                open_items, answered = self.store.open_and_answered()
                self.assertEqual([i["id"] for i in open_items], ["db"])
                self.assertEqual(answered, [])
                self.assertIn("Pick DB", self.store.summary_for_prompt())

    def test_an_answer_does_not_pass_to_another_question_under_the_same_id(self) -> None:
        question = {"id": "D1", "title": "Rename the flag?", "options": ["yes", "no"]}
        self._items([question])
        self.store.answer("D1", "yes")
        self._items([{**question, "status": "answered"}])
        self.assertIn("user chose `yes`", self.store.summary_for_prompt())
        for other in ({"title": "Drop the users table?"}, {"titulo": "Drop?", "title": ""}, {"context": "in production"}, {"options": ["yes"]}):
            with self.subTest(other=other):
                self._items([{**question, **other}])
                self.assertNotIn("user chose", self.store.summary_for_prompt())
                self.assertEqual([i["id"] for i in self.store.open_and_answered()[0]], ["D1"])
        self.store.answer("D1", "yes")
        self.assertIn("user chose `yes`", self.store.summary_for_prompt())

    def test_an_answer_that_leaves_nothing_to_do(self) -> None:
        for names in (("options", "text"), ("opcoes", "texto")):
            item = {"id": "beam", "title": "Which beam?", names[0]: [{"id": "keep", names[1]: "It stays", "nothing_to_do": True}, {"id": "wide", names[1]: "Wider"}, "tall", {"id": "low", "nothing_to_do": "no"}]}
            for answer, ends in (({"option": "keep"}, True), ({"opcao": "keep", "nota": " "}, True), ({"option": "keep", "note": "But darker"}, False), ({"option": "wide"}, False), ({"option": "tall"}, False), ({"option": "low"}, False), ({"note": "keep"}, False)):
                with self.subTest(names=names, answer=answer):
                    self.assertEqual(ends_there(item, answer), ends)
        self.assertFalse(ends_there({"id": "beam", "options": 5}, {"option": "keep"}))

        self._items([item, {"id": "bell", "title": "Which bell?", "options": ["old", "new"]}])
        self.store.answer("beam", "keep")
        self.store.answer("bell", "old")
        self.assertNotIn("nothing left to do", self.store.summary_for_prompt([]))  # nobody has kept the answer yet, so it stays there
        self.assertIn("(leave them as they are, in the work and in the files): `beam`, `bell`", self.store.summary_for_prompt([]))
        told = self.store.summary_for_prompt([], lambda pair: True)
        self.assertIn("nothing left to do", told)
        self.assertIn("- `beam` — Which beam?: It stays", told)
        self.assertIn("Answered decisions of other stories (leave them as they are, in the work and in the files): `bell`", told)
        self.assertIn("user chose `keep`", self.store.summary_for_prompt(["beam"]))  # the story that waited for it still reads it as its own

    def test_an_answer_without_its_question_counts(self) -> None:
        """Written by an older version, or by hand."""
        self._items([{"id": "D1", "title": "Rename the flag?", "options": ["yes", "no"]}])
        self._answers({"D1": {"item_id": "D1", "option": "yes"}})
        self.assertIn("user chose `yes`", self.store.summary_for_prompt())

    def test_options_of_several_words_typed_in_a_terminal(self) -> None:
        self._items([{"id": "db", "options": ["Keep", "Keep SQLite", "Move to Postgres", "Don't move", 2]}])
        for typed, option, note in (
            ("Keep SQLite", "Keep SQLite", ""),
            ("Keep SQLite because it works", "Keep SQLite", "because it works"),
            ('"Move to Postgres" now', "Move to Postgres", "now"),
            ("'Keep SQLite'\nsecond line", "Keep SQLite", "second line"),
            ("Don't move", "Don't move", ""),
            ("Keep it", "Keep", "it"),
            ("Keep SQLiteX", "Keep", "SQLiteX"),
            ('"Keep"', "Keep", ""),
            ("2 or 3", "2", "or 3"),
        ):
            with self.subTest(typed=typed):
                entry = self.store.answer_typed("db", *typed.split(maxsplit=1))
                self.assertEqual((entry["option"], entry["note"]), (option, note))
        for typed in ("Move", "Move to", "keep SQLite", "Postgres"):
            with self.subTest(typed=typed), self.assertRaisesRegex(KeyError, "Unknown option for db"):
                self.store.answer_typed("db", *typed.split(maxsplit=1))

    def test_what_is_typed_for_a_decision_without_options_is_kept_whole(self) -> None:
        self._items([{"id": "name"}, {"id": "theme", "options": ["dark"]}])
        self.assertEqual(self.store.answer_typed("name", "Ana", "Maria")["note"], "Ana Maria")
        self.assertEqual(self.store.answer_typed("theme", "", "neither dark nor light")["note"], "neither dark nor light")
        with self.assertRaisesRegex(KeyError, "Decision not found: other"):
            self.store.answer_typed("other", "dark")

    def test_options_without_an_id_are_named_by_their_text(self) -> None:
        options = [{"label": "Redis", "description": "fast"}, {"texto": "Fila SQS"}, {"value": 3, "text": "Three"}, {"id": "", "name": "None"}]
        self._items([{"id": "queue", "options": options}])
        for typed in ("Redis", "Fila SQS", "3", "None"):
            self.assertEqual(self.store.answer_typed("queue", typed)["option"], typed)
        with self.assertRaisesRegex(KeyError, r"options: Redis, Fila SQS, 3, None\)"):
            self.store.answer("queue", "Kafka")


if __name__ == "__main__":
    unittest.main()
