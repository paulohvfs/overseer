"""The stories of a project: what an agent may plan, what the user does with it, and what the screens get."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from typing import Any, Dict, List
from unittest import mock

from overseer import stories
from overseer.activity import TurnLog
from overseer.history import opening_of
from overseer.stories import Plan, PlanProblem, StoryBook, StoryRefused, as_decision, asks_of, done_when_in, goal_of, ideas_in, plan_request, read_plan, slug, view


def planned(*titles: str, asks: str = "", after: Any = None, new: bool = False, later: Any = None) -> Plan:
    made = [{"title": t, "done_when": f"{t} is there", "after": (after or {}).get(t, []), "asks": asks if n == 0 else ""} for n, t in enumerate(titles)]
    return Plan("Night", ["Day"], later or ["Fair"], made, new, "")


class BookCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.book = StoryBook(self.repo)

    def plan(self, plan: Plan, *, approved: bool = True) -> List[Dict[str, Any]]:
        return self.book.planned(plan, by="codex", source="PLAN.md", approved=approved)

    def titles(self, status: str = "todo") -> List[str]:
        return [s["title"] for s in self.book.read()["stories"] if s["status"] == status]

    def seen(self) -> Dict[str, Any]:
        return view(self.book.read())


class TestThePlanOfAnAgent(unittest.TestCase):
    def answer(self, **changes: Any) -> str:
        return "Two parts.\n```json\n" + json.dumps({"phase": "Night", "stories": [{"title": "A", "done_when": "a"}, {"title": "B", "done_when": "Done when: b", "after": [1]}], **changes}) + "\n```"

    def test_what_is_read(self) -> None:
        plan = read_plan(self.answer(before=["Day", 3, ""], later="no list", new_plan="yes"))
        self.assertEqual((plan.phase, plan.before, plan.later, plan.is_new), ("Night", ["Day"], [], False))
        self.assertEqual([(s["title"], s["done_when"], s["after"]) for s in plan.stories], [("A", "a", []), ("B", "b", [0])])
        self.assertEqual(read_plan('{"stories": [], "nothing": "All done"}').nothing, "All done")
        self.assertEqual(read_plan("```json\n{\"a\": 1}\n```\n" + self.answer()).phase, "Night")

    def test_a_story_has_a_description_and_a_list_of_what_to_check(self) -> None:
        given = self.answer(stories=[{"title": "A", "about": "## Context\n\nIt is dark.", "done_when": ["Done when it is lit", 3, "it goes out"]}])
        for text in (given, given.replace("\\n", "\n")):  # some write the lines of a text as they are
            [story] = read_plan(text).stories
            self.assertEqual((story["about"], story["done_when"]), ("## Context\n\nIt is dark.", "it is lit\nit goes out"))
        self.assertEqual(read_plan(self.answer()).stories[0]["about"], "")

    def test_the_answers_that_a_question_offers(self) -> None:
        def asked(**what: Any) -> Any:
            [story] = read_plan(self.answer(stories=[{"title": "A", "done_when": "a", "asks": "Which?", **what}])).stories
            return [o["text"] for o in story["options"]], story["recommended"]

        self.assertEqual(asked(options=["White", {"text": "Amber", "media": 3}], recommended=2), (["White", "Amber"], 2))
        self.assertEqual(asked(options=["White", "Amber"], recommended=3), (["White", "Amber"], 0))
        self.assertEqual(asked(options=["White", "Amber"], recommended=1, asks=""), ([], 0))
        for useless in (["White"], ["White", ""], ["White", None], "White", [str(n) for n in range(9)]):  # the question can be answered in words
            self.assertEqual(len(asked(options=useless)[0]), 6 if len(useless) == 9 else 0)

    def test_what_is_wrong_with_it(self) -> None:
        for text, said in (
            ("no", "no JSON block"),
            ("```json\n[1]\n```", "no JSON block"),
            ("```json\n{\"stories\": \n```", "no JSON block"),
            (self.answer(phase=" "), "`phase` has no name"),
            (self.answer(stories=[{"title": "A"}]), "story 1 needs"),
            (self.answer(stories=["A"]), "story 1 needs"),
            (self.answer(stories=[{"title": "A", "done_when": "a", "after": [1]}]), "`after` of story 1"),
            (self.answer(stories=[{"title": "A", "done_when": "a", "after": [True]}]), "`after` of story 1"),
            (self.answer(stories=[{"title": str(n), "done_when": "a"} for n in range(21)]), "21 stories"),
        ):
            with self.subTest(said=said, text=text[:60]):
                self.assertRaisesRegex(PlanProblem, said, read_plan, text)

    def test_what_a_turn_says_about_stories(self) -> None:
        text = "Done.\n- `OVERSEER_IDEA: Let the gulls sleep`\nOVERSEER_IDEA: <one sentence>\n**x** OVERSEER_IDEA: in the middle\nOVERSEER_DONE_WHEN: It is done when they sleep\nOVERSEER_NEXT: DONE"
        self.assertEqual((ideas_in(text), done_when_in(text)), ([("Let the gulls sleep", "")], "they sleep"))

    def test_nothing_of_an_idea_is_lost(self) -> None:
        long = "Measure the pier, the ferry and the boats in `smoke_bay.py` too, because by the numbers of the layout two big boats with their lamps end five pixels from the edge of the bay, and `bay.py`"
        for said, wanted in (
            ("Let the gulls sleep | They cry all night. `gulls.py` has no clock.", ("Let the gulls sleep", "They cry all night. `gulls.py` has no clock.")),
            ("Use `a || b` in `bay.py`", ("Use `a || b` in `bay.py`", "")),
            (long, ("Measure the pier, the ferry and the boats in `smoke_bay.py` too", long)),
            (f"{long} | It is close.", ("Measure the pier, the ferry and the boats in `smoke_bay.py` too", f"{long}\n\nIt is close.")),
            ("gull " * 60, (("gull " * 27).strip() + "…", ("gull " * 60).strip())),
            ("g" * 300, ("g" * 139 + "…", "g" * 300)),
        ):
            with self.subTest(said=said[:40]):
                self.assertEqual(ideas_in(f"Done.\nOVERSEER_IDEA: {said}\nOVERSEER_NEXT: DONE"), [wanted])
                self.assertLessEqual(len(wanted[0]), stories.MAX_TITLE)

    def test_a_long_text_in_a_plan_stays_whole(self) -> None:
        criterion = "It rings " + "again and " * 30 + "stops"
        plan = read_plan(self.answer(stories=[{"title": f"Ring the bell, {'and ring it ' * 14}", "about": "At night.", "done_when": [criterion], "asks": criterion}]))
        [story] = plan.stories
        self.assertEqual((story["done_when"], story["asks"]), (criterion, criterion))
        self.assertTrue(story["about"].startswith("Ring the bell, and ring it") and story["about"].endswith("ring it\n\nAt night."), story["about"])

    def test_the_lines_for_overseer_are_not_shown(self) -> None:
        said = "The lamp is lit.\nOVERSEER_DONE_WHEN: it is lit\nOVERSEER_IDEA: Paint it\nOVERSEER_NEXT: DONE"
        self.assertEqual(opening_of(said), "The lamp is lit.")
        self.assertEqual(opening_of("OVERSEER_IDEA: Paint the whole pier\nThe lamp is lit."), "The lamp is lit.")
        with tempfile.TemporaryDirectory() as folder:
            log = TurnLog(pathlib.Path(folder) / "x.log", "codex")
            log._say("The lamp is lit.\nOVERSEER_IDEA: Paint it\nNow the bell.")
            self.assertEqual([e["label"] for e in log.entries], ["The lamp is lit. Now the bell."])

    def test_the_name_of_a_branch(self) -> None:
        self.assertEqual({slug("Ação: the Pier’s lamp!"), slug("ação the pier's lamp")}, {"acao-the-piers-lamp"})
        self.assertEqual(slug("one " * 30), "one-one-one-one-one-one-one-one-one-one-one-one")
        self.assertEqual(slug("灯台"), "")


class TestTheBook(BookCase):
    def test_a_plan_waits_for_the_user_or_begins(self) -> None:
        self.plan(planned("A", "B", asks="Which?"), approved=False)
        self.assertEqual((self.titles("proposed"), self.book.next()), (["A", "B"], None))
        self.assertEqual(self.book.approve(), 2)
        self.assertEqual((self.titles("waiting"), self.titles("todo")), (["A"], ["B"]))
        self.assertRaisesRegex(StoryRefused, "no story waits for your approval", self.book.approve)

    def test_what_the_user_adds_goes_before_the_plan(self) -> None:
        self.plan(planned("A", "B"))
        self.book.add("Mine\nwith a detail")
        self.book.add("Mine too", "It is done when it rings")
        self.assertEqual(self.titles(), ["Mine", "Mine too", "A", "B"])
        first, second = self.book.read()["stories"][:2]
        self.assertEqual((first["about"], second["done_when"], first["by"]), ("with a detail", "it rings", "user"))
        long = self.book.add("word " * 60)
        self.assertTrue(long["title"].endswith("…"))
        self.assertEqual(long["about"], ("word " * 60).strip())
        full = self.book.add("Mine at last", "- [ ] it rings\n\n2. Done when it stops\n-5 degrees are enough", "## Context\n\nIt is quiet.")
        self.assertEqual((full["about"], full["done_when"]), ("## Context\n\nIt is quiet.", "it rings\nit stops\n-5 degrees are enough"))
        self.book.edit(full["id"], title="Mine now", about="", done_when="it rings")
        self.assertEqual([(s["title"], s["about"], s["done_when"]) for s in self.book.read()["stories"] if s["id"] == full["id"]], [("Mine now", "", "it rings")])
        self.assertRaises(StoryRefused, self.book.add, " \n ")

    def test_the_order_in_which_they_are_built(self) -> None:
        a, b, c = self.plan(planned("A", "B", "C", after={"B": [0]}))
        self.assertEqual(self.book.next()["title"], "A")  # type: ignore[index]
        self.book.update(a["id"], status="waiting", why="Which?")
        self.assertEqual(self.book.next()["title"], "C")  # type: ignore[index]
        self.assertEqual([s["after"] for s in self.seen()["stories"] if s["title"] == "B"], [["A"]])
        self.book.update(c["id"], status="doing")
        self.assertEqual(self.book.reply(a["id"], "That one")["said"], "Which?\nAnswer: That one")
        self.assertEqual(self.book.next()["title"], "C")  # type: ignore[index]
        self.book.update(c["id"], status="done")
        self.book.update(b["id"], branch="overseer/b")
        self.assertEqual(self.book.next()["title"], "A")  # type: ignore[index]
        self.book.remove(a["id"])  # nobody waits for a story that will not be built
        self.assertEqual(self.book.next()["title"], "B")  # type: ignore[index]

    def test_a_reply_has_an_agent_look_again(self) -> None:
        [story] = self.plan(planned("A"))
        self.book.update(story["id"], status="waiting", why="CI does not pass", built="abc", decisions=["x"])
        self.assertEqual(self.book.reply(story["id"], "")["built"], "abc")
        self.book.update(story["id"], status="waiting", why="CI does not pass")
        after = self.book.reply(story["id"], "Use the other key")
        self.assertEqual((after["built"], after["status"], after["why"], after["decisions"]), ("", "todo", "", []))

    def test_a_question_offers_answers(self) -> None:
        plan = planned("A", "B", asks="Which lamp?")
        plan.stories[0].update(options=[{"text": "The white one", "media": "art/white.png"}, {"text": "The amber one", "media": ""}], recommended=2)
        a, b = self.plan(plan)
        [seen] = [s for s in self.seen()["stories"] if s["status"] == "waiting"]
        self.assertEqual((seen["options"], seen["recommended"], seen["media"]), ([{"id": "A", "text": "The white one"}, {"id": "B", "text": "The amber one"}], "B", True))
        self.assertEqual(as_decision(a)["options"][0], {"id": "A", "text": "The white one", "media": "art/white.png"})
        self.assertRaisesRegex(StoryRefused, "asks something else now", self.book.reply, a["id"], "", "C")
        after = self.book.reply(a["id"], "But dimmed", "B")
        self.assertEqual((after["said"], after["options"], after["recommended"]), ("Which lamp?\nAnswer: The amber one\nBut dimmed", [], 0))
        self.book.update(a["id"], status="waiting", why="How high?", options=[{"text": "Low", "media": ""}, {"text": "High", "media": ""}])
        self.assertEqual(self.book.reply(a["id"], " a ")["said"].split("\n\n"), ["Which lamp?\nAnswer: The amber one\nBut dimmed", "How high?\nAnswer: Low"])
        self.book.update(a["id"], status="waiting", why="CI does not pass")
        self.assertRaisesRegex(StoryRefused, "asks something else now", self.book.reply, a["id"], "", "A")  # from a page that was open since before
        self.assertTrue(self.book.reply(a["id"], "A")["said"].endswith("CI does not pass\nAnswer: A"))

    def test_decisions_bring_a_story_back(self) -> None:
        a, b = self.plan(planned("A", "B"))
        self.book.update(a["id"], status="waiting", why="Which?", decisions=["beam", "bell"])
        self.book.update(b["id"], status="waiting", why="What?")
        self.assertEqual(self.book.answered(["bell"]), [])
        self.assertEqual([s["title"] for s in self.book.answered(["other"])], ["A"])
        self.assertEqual(self.titles("waiting"), ["B"])

    def test_ideas(self) -> None:
        self.plan(planned("A"))
        self.assertEqual([s["title"] for s in self.book.add_ideas([("Paint it", "It is grey."), ("paint  it!", ""), ("A", ""), ("", "")], "claude", "while building")], ["Paint it"])
        with mock.patch.object(stories, "MAX_IDEAS", 1):
            self.assertEqual(self.book.add_ideas([("More", "")], "claude", ""), [])
        idea = self.seen()["ideas"][0]
        self.assertEqual((idea["by"], idea["about"], idea["why"]), ("claude", "It is grey.", "while building"))
        self.assertEqual(self.book.take(idea["id"])["about"], "It is grey.")
        self.assertEqual((self.titles(), self.seen()["ideas"]), (["A", "Paint it"], []))
        self.assertRaisesRegex(StoryRefused, "is in the list already", self.book.take, idea["id"])

    def test_what_cannot_be_done(self) -> None:
        [story] = self.plan(planned("A"))
        n = story["id"]
        for status, said in (("doing", "is being built now"), ("done", "is done"), ("ready", "waits for its pull request")):
            self.book.update(n, status=status)
            self.assertRaisesRegex(StoryRefused, said, self.book.remove, n)
        self.book.update(n, status="ready", pr={"number": 7, "url": "https://github.com/a/b/pull/7"})
        self.assertRaisesRegex(StoryRefused, "sees by itself", self.book.merged_by_hand, n)
        self.book.update(n, pr={"number": 0, "url": ""})
        self.book.merged_by_hand(n)
        self.assertEqual(self.titles("done"), ["A"])
        self.assertRaisesRegex(StoryRefused, "no story 99", self.book.remove, 99)
        self.assertRaisesRegex(StoryRefused, "is not one of: main, pr", self.book.choose, deliver="ftp")
        self.assertRaisesRegex(StoryRefused, "no plan waits", self.book.ask_changes, "x")
        with mock.patch.object(stories, "project_dir", lambda _root: None):
            self.assertRaisesRegex(StoryRefused, "no home directory", StoryBook(self.repo).add, "x")

    def test_changes_are_asked_for_and_the_phase_is_planned_again(self) -> None:
        self.plan(planned("A", "B"), approved=False)
        self.assertEqual(self.seen()["needs"], 1)
        self.book.ask_changes("Without B")
        self.assertEqual((self.seen()["needs"], asks_of(self.seen(), [])), (0, {}))
        self.assertIn("Without B", plan_request(self.book.read(), guide="PLAN.md", changes="Without B"))
        self.plan(planned("A"), approved=False)
        told = self.seen()
        self.assertEqual(([s["title"] for s in told["proposed"]], told["changes"], told["needs"]), (["A"], "", 1))
        self.assertEqual([(p["title"], p["state"]) for p in told["phases"]], [("Day", "done"), ("Night", "now"), ("Fair", "later")])

    def test_the_next_phase(self) -> None:
        [story] = self.plan(planned("A"))
        self.book.update(story["id"], status="done", ended=1.0)
        self.assertEqual((self.seen()["done"], self.seen()["total"]), (1, 1))
        self.plan(Plan("Fair", ["Day"], [], [{"title": "C", "done_when": "c", "after": [], "asks": ""}], False, ""))
        told = self.seen()
        self.assertEqual([(p["title"], p["state"], p["done"], p["total"]) for p in told["phases"]], [("Day", "done", 0, 0), ("Night", "done", 1, 1), ("Fair", "now", 0, 1)])
        self.assertEqual([s["title"] for s in told["stories"]], ["C"])
        asked = plan_request(self.book.read(), guide="")
        self.assertIn("- Night (planned already", asked)
        self.assertIn("There is no guide", asked)

    def test_the_file_may_have_anything(self) -> None:
        [story] = self.plan(planned("A"))
        path = self.book._path
        assert path is not None
        self.assertNotIn(self.repo, path.parents)  # an agent works there
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(way="x", deliver=3, merge=None, phases=[{"title": "P"}, "x"], next="a")
        data["stories"] += ["x", {"id": "1"}, {"id": 5, "title": "T", "status": "nope"}, {"id": 6, "title": "T", "status": "todo", "after": ["a"], "phase": 40, "pr": {"number": "x"}}]
        path.write_text(json.dumps(data), encoding="utf-8")
        book = self.book.read()
        self.assertEqual((book["way"], book["deliver"], book["merge"], book["phases"], book["next"]), ("steps", "main", "you", [], 7))
        self.assertEqual([s["id"] for s in book["stories"]], [story["id"], 6])
        self.assertEqual(stories.phase_of(book, book["stories"][1]), "")
        view(book)
        path.write_text("{", encoding="utf-8")
        self.assertEqual(self.book.read()["stories"], [])

    def test_the_oldest_that_are_done_go_away(self) -> None:
        with mock.patch.object(stories, "MAX_KEPT", 3):
            for story in self.plan(planned("A", "B", "C"))[:2]:
                self.book.update(story["id"], status="done")
            self.book.add("D")
        self.assertEqual([s["title"] for s in self.book.read()["stories"]], ["B", "D", "C"])

    def test_what_needs_the_user(self) -> None:
        a, b, c = self.plan(planned("A", "B", "C"))
        self.book.update(a["id"], status="waiting", why="Which?", decisions=["beam"])
        self.book.update(b["id"], status="ready")
        self.assertEqual(list(asks_of(self.seen(), ["beam"]).values()), ["B: its pull request waits for you to merge it"])
        self.assertEqual(len(asks_of(self.seen(), [])), 2)
        self.assertEqual([s["title"] for s in self.seen()["stories"]], ["A", "B", "C"])
        self.assertEqual([s["next"] for s in self.seen()["stories"]], [False, False, True])

    def test_a_story_as_a_goal(self) -> None:
        [story] = self.plan(planned("A"))
        whole = goal_of({**story, "about": "## Context\n\nIt is dark.", "done_when": "it is lit\nit goes out"}, "")
        self.assertTrue(whole.endswith("**A**\n\n## Context\n\nIt is dark.\n\nIt is done when all of this is true:\n\n- it is lit\n- it goes out"), whole)
        self.assertEqual(goal_of({**story, "said": "Blue"}, "Night", "And CI").split("\n\n"), [
            "Build this story, and nothing beyond it: **A**", "It is done when A is there", "It is part of the phase “Night” of the guide.", "What the user says about it:", "Blue", "And CI",
        ])
        self.assertIn("````", stories.ci_problem("tests", "a ``` b", "u"))


if __name__ == "__main__":
    unittest.main()
