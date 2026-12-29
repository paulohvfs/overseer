"""The stories of a project: what an agent may plan, what the user does with it, and what the screens get."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import unittest
from typing import Any, Callable, Dict, List, Tuple
from unittest import mock

from overseer import stories
from overseer.activity import TurnLog
from overseer.decisions import _question_digest
from overseer.history import closing_of, opening_of
from overseer.stories import Plan, PlanProblem, StoryBook, StoryRefused, as_decision, asks_of, done_when_in, epic_of, epic_page, goal_of, ideas_in, is_heard, nothing_new, plan_request, read_epics, settled_by, slug, stories_of, to_divide, to_write_out, view, write_request


def read_plan(text: str, names: bool = True) -> Plan:
    return stories.read_plan(text, names=names)


def planned(*titles: str, asks: str = "", after: Any = None, new: bool = False, epic: str = "Night", more: bool = False) -> Plan:
    made = [{"title": t, "done_when": f"{t} is there", "after": (after or {}).get(t, []), "asks": asks if n == 0 else ""} for n, t in enumerate(titles)]
    epics = [{"title": "Day", "about": "", "done": True}, {"title": "Fair", "about": "Stands on the pier.", "done": False}]
    return Plan({"title": epic, "about": "Lamps and stars."}, [] if new else epics, made, more, new, "")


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

    def epics(self) -> List[Any]:
        return [(e["title"], e["state"], e["done"], e["total"]) for e in self.seen()["epics"]]

    def finish(self) -> None:
        """All the stories that are open."""
        for story in self.book.read()["stories"]:
            if story["status"] == "todo" and story["epic"] in (self.seen()["epic"], None):
                self.book.update(story["id"], status="done", ended=time.time())


class TestThePlanOfAnAgent(unittest.TestCase):
    def answer(self, **changes: Any) -> str:
        return "Two parts.\n```json\n" + json.dumps({"epic": {"title": "Night", "about": "Lamps."}, "stories": [{"title": "A", "done_when": "a"}, {"title": "B", "done_when": "Done when: b", "after": [1]}], **changes}) + "\n```"

    def test_what_is_read(self) -> None:
        plan = read_plan(self.answer(epics=[{"title": "Day", "done": True}, "Fair", {"title": ""}, 3], new_plan="yes", more=True))
        self.assertEqual((plan.epic["title"], plan.epic["about"], plan.is_new, plan.more), ("Night", "Lamps.", False, True))
        self.assertEqual(plan.epics, [{"title": "Day", "about": "", "done": True}, {"title": "Fair", "about": "", "done": False}])
        self.assertEqual(read_plan(self.answer(epics="no list", epic="Night")).epic["title"], "Night")
        self.assertFalse(read_plan(self.answer(new_plan=True), names=False).is_new)  # the epic was given
        self.assertEqual([(s["title"], s["done_when"], s["after"]) for s in plan.stories], [("A", "a", []), ("B", "b", [0])])
        self.assertEqual(read_plan('{"stories": [], "nothing": "All done"}').nothing, "All done")
        self.assertEqual(read_plan("```json\n{\"a\": 1}\n```\n" + self.answer()).epic["title"], "Night")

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
            (self.answer(epic={"title": " "}), "`epic` has no title"),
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
        self.assertEqual((ideas_in(text), done_when_in(text)), ([("Let the gulls sleep", "", 0)], "they sleep"))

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
                self.assertEqual(ideas_in(f"Done.\nOVERSEER_IDEA: {said}\nOVERSEER_NEXT: DONE"), [(*wanted, 0)])
                self.assertLessEqual(len(wanted[0]), stories.MAX_TITLE)

    def test_a_story_may_come_after_one_that_is_there_already(self) -> None:
        text = json.dumps({"epic": {"title": "Night"}, "stories": [{"title": "A", "done_when": "a"}, {"title": "B", "done_when": "b", "after": [1, "#12", " #7 ", "#12"]}]})
        self.assertEqual([(s["after"], s["before"]) for s in read_plan(text).stories], [([], []), ([0], [7, 12])])
        for wrong in ("12", "#", "#x", "A"):
            self.assertRaisesRegex(PlanProblem, "`after` of story 1", read_plan, json.dumps({"epic": {"title": "Night"}, "stories": [{"title": "A", "done_when": "a", "after": [wrong]}]}))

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
        self.assertEqual(opening_of("OVERSEER_REPLY: 2 | Yes, from dusk to sunrise.\nThe lamp is lit."), "The lamp is lit.")
        with tempfile.TemporaryDirectory() as folder:
            log = TurnLog(pathlib.Path(folder) / "x.log", "codex")
            log._say("The lamp is lit.\nOVERSEER_IDEA: Paint it\nNow the bell.")
            self.assertEqual([e["label"] for e in log.entries], ["The lamp is lit. Now the bell."])

    def test_the_closing_is_all_but_what_is_for_overseer(self) -> None:
        plan = 'Two stories.\n\n```json\n{"stories": []}\n```\n\nOVERSEER_NEXT: DONE'
        self.assertEqual(closing_of(plan, "plan"), "Two stories.")
        self.assertIn('{"stories": []}', closing_of(plan, "implement"))
        self.assertEqual(closing_of("The lamp is lit.\nOVERSEER_REPLY: Yes.\n\n- `lamp.js`\nOVERSEER_NEXT: DONE", "implement"), "The lamp is lit.\n\n- `lamp.js`")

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

    def test_a_new_story_waits_for_an_older_one(self) -> None:
        a, b = self.plan(planned("A", "B"))
        self.book.update(b["id"], status="done", ended=time.time())
        self.assertIn(f'- #{a["id"]} A (part of the epic', plan_request(self.book.read(), guide=""))
        self.assertIn('with its number as text: `[1, "#12"]`', plan_request(self.book.read(), guide=""))
        self.assertIn("what somebody who sees it for the first time understands", plan_request(self.book.read(), guide=""))
        self.assertIn("begins with a story of its own that only makes a draft of it", plan_request(self.book.read(), guide=""))
        more = planned("C", "D", after={"D": [0]})
        more.stories[1]["before"] = [a["id"], b["id"], 99]  # one that is done, and one that never was
        c, d = self.plan(more)
        self.assertEqual((c["after"], d["after"]), ([], [a["id"], c["id"]]))

    def test_one_choice_is_asked_once(self) -> None:
        a, b, c, d = self.plan(planned("A", "B", "C", "D", after={"C": [1]}))
        beam = {"id": "beam", "question": "Which beam?", "title": "Which beam?"}
        self.assertEqual(self.book.wait_for_choices(b["id"], "Waits for `beam`", [beam]), [])  # nobody asks it yet
        self.book.update(a["id"], status="waiting", questions=[beam])
        self.book.update(b["id"], status="doing")
        for number, why, asked in ((b["id"], "Something else", [beam]), (d["id"], "Waits for approval in `beam`", [])):
            self.assertEqual([s["title"] for s in self.book.wait_for_choices(number, why, asked)], ["A"])
        self.assertEqual(self.book.wait_for_choices(b["id"], f"The user has to approve #{a['id']} first", []), self.book.read()["stories"][:1])
        read = {s["title"]: s for s in self.book.read()["stories"]}
        self.assertEqual([(read[t]["status"], read[t]["after"]) for t in "BD"], [("todo", [a["id"]])] * 2)  # each only once
        self.assertEqual(self.book.wait_for_choices(a["id"], f"See #{b['id']} and #{c['id']}", [beam]), [])  # they wait for this one
        self.assertEqual(self.book.wait_for_choices(d["id"], f"See #{a['id']}9", []), [])
        self.book.update(a["id"], status="done", ended=time.time())
        self.assertEqual(self.book.wait_for_choices(b["id"], "", [beam]), [])

    def test_what_a_story_waited_for_is_not_waited_for_twice(self) -> None:
        a, b = self.plan(planned("A", "B"))
        self.book.update(a["id"], status="waiting")
        for _ in range(2):  # the user is asked there, so not here too
            self.assertEqual([s["title"] for s in self.book.wait_for_choices(b["id"], f"See #{a['id']}", [])], ["A"])
        self.book.update(a["id"], status="doing", stage="later")  # it has its answer, and B may be built on top of it
        self.assertEqual([s["title"] for s in (self.book.next(ahead=[a["id"]], under=[a["id"]]),) if s], ["B"])
        self.assertEqual(self.book.wait_for_choices(b["id"], f"See #{a['id']}", []), [])

    def test_one_that_stopped_twice_for_the_same_goes_on_only_with_the_user(self) -> None:
        beam = {"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}]}
        [a] = self.plan(planned("A"))

        def stops(*asked: Dict[str, Any]) -> bool:
            again, asks = self.book.stopped(a["id"], "Waits for `beam`", list(asked))
            self.book.update(a["id"], status="waiting", why="Waits for `beam`", decisions=[one["id"] for one in asks])
            self.assertEqual(asks, [beam])
            return again

        def now() -> Dict[str, Any]:
            return self.book.read()["stories"][0]

        self.assertFalse(stops(beam))
        self.assertEqual([s["title"] for s in self.book.answered([])], ["A"])  # it is gone without an answer: an agent looks once
        self.assertTrue(stops())  # and has nothing else to say
        for _ in range(2):
            self.assertEqual(self.book.answered([]), [])
            self.assertEqual((now()["status"], now()["decisions"], now()["questions"]), ("waiting", [], [beam]))
        self.assertTrue(nothing_new(now()))
        self.assertEqual(self.book.reply(a["id"], "white")["status"], "todo")
        self.assertFalse(nothing_new(now()))
        for what, news in (
            ("an answer", lambda: self.book.hear(a["id"], [{"item": beam, "answer": {"option": "white"}}])),
            ("a comment", lambda: self.book.comment(a["id"], "White, I think")),
            ("another text", lambda: self.book.edit(a["id"], title="A", about="A white one", done_when="")),
            ("one more to wait for", lambda: self.book.update(a["id"], after=[99])),
            ("another try", lambda: self.book.reply(a["id"], "")),
        ):
            with self.subTest(what):
                self.assertFalse(stops(beam))
                self.assertTrue(stops(beam))
                self.assertTrue(nothing_new(now()))
                news()
                self.assertFalse(nothing_new(now()))

    def test_a_comment_or_a_new_text_has_one_that_could_not_be_finished_tried_again(self) -> None:
        [a] = self.plan(planned("A"))
        beam = {"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}]}

        def after(news: Callable[[], Any], **waits: Any) -> Tuple[str, str, str]:
            self.book.update(a["id"], **{"status": "waiting", "why": "Its checks failed 3 times", "began": 5.0, "built": "abc", "decisions": [], "options": [], "questions": [], **waits})
            news()
            story = self.book.read()["stories"][0]
            return story["status"], story["why"], story["built"]

        def comments() -> None:
            self.book.comment(a["id"], "The bell is in the harbor")

        def writes(title: str = "A", about: str = "") -> Callable[[], None]:
            return lambda: self.book.edit(a["id"], title=title, about=about, done_when="It rings")

        writes()()
        self.assertEqual(after(comments), ("todo", "", ""))
        self.assertEqual(after(writes(about="With a rope")), ("todo", "", ""))
        self.assertEqual(after(writes(about="With a rope")), ("waiting", "Its checks failed 3 times", "abc"))  # it says the same as before
        for asked in ({"decisions": ["beam"]}, {"questions": [beam]}, {"options": ["White", "Amber"]}, {"began": 0.0}):
            with self.subTest(asked=asked):
                self.assertEqual(after(comments, why="Which beam?", **asked)[:2], ("waiting", "Which beam?"))
                self.assertEqual(after(writes(title=f"A {asked}"), why="Which beam?", **asked)[:2], ("waiting", "Which beam?"))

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

    def test_what_was_in_its_checks_goes_before_what_was_begun_earlier(self) -> None:
        a, b, c, _d = self.plan(planned("A", "B", "C", "D"))
        self.book.update(a["id"], status="doing", began=1.0, branch="overseer/a", stage="later", built="1" * 40)
        self.book.update(b["id"], status="doing", began=2.0, branch="overseer/b", stage="checks", built="2" * 40)
        self.book.update(c["id"], status="doing", began=3.0, branch="overseer/c", stage="checks", built="3" * 40, upon={"story": b["id"], "sha": "2" * 40, "made": ""})
        order: List[int] = []
        while len(order) < 3:
            order.append(self.book.next(ahead=order)["id"])  # type: ignore[index]
        self.assertEqual(order, [b["id"], c["id"], a["id"]])

    def test_what_can_be_built_while_ci_has_another(self) -> None:
        a, b, c, d = self.plan(planned("A", "B", "C", "D", after={"B": [0], "D": [0]}))
        self.book.update(a["id"], status="doing", branch="overseer/a", stage="ci", built="1" * 40)

        def title(**how: Any) -> str:
            return str((self.book.next(**how) or {"title": ""})["title"])

        self.assertEqual((title(), title(ahead=[a["id"]]), title(ahead=[a["id"]], under=[a["id"]])), ("A", "C", "B"))  # with its work, B has what it needs
        self.book.update(b["id"], status="doing", branch="overseer/b", upon={"story": a["id"], "sha": "1" * 40, "made": ""})
        self.assertEqual((title(), title(ahead=[a["id"]], under=[a["id"]])), ("A", "B"))
        self.assertEqual(title(ahead=[a["id"], b["id"]], under=[b["id"], a["id"]]), "C")  # which needs nothing of them
        self.assertEqual(title(here="overseer/b"), "A")  # that needs A, wherever the checkout is
        self.book.update(c["id"], status="doing", branch="overseer/c", upon={"story": a["id"], "sha": "1" * 40, "made": ""})
        self.assertEqual((title(), title(here="overseer/c")), ("A", "C"))  # what may be unfinished there goes first

        def before(story: Any) -> object:
            found = self.book.goes_before(story["id"])
            return found and found["title"]

        self.assertEqual([before(story) for story in (a, b, c, d)], [None, "A", "A", None])
        self.book.update(a["id"], status="waiting", why="CI was stopped", stage="")
        self.assertEqual([before(story) for story in (b, c)], ["A", None])
        self.book.put_back()
        self.assertEqual({s["title"]: s["status"] for s in self.book.read()["stories"]}, {"A": "waiting", "B": "todo", "C": "doing", "D": "todo"})
        self.book.reply(a["id"], "Again")
        self.assertEqual((before(c), title()), ("A", "A"))
        self.book.update(a["id"], status="done")
        self.assertEqual([before(story) for story in (b, c)], [None, None])

    def test_the_column_of_each(self) -> None:
        def board() -> Dict[str, str]:
            return {s["title"]: s["column"] for s in stories.view(self.book.read())["stories"]}

        def night() -> Tuple[int, int]:
            told = next(e for e in stories.view(self.book.read())["epics"] if e["title"] == "Night")
            return told["todo"], told["planned"]

        a, b = (s["id"] for s in self.plan(planned("A", "B", after={"B": [0]}), approved=False))
        self.assertEqual((board(), night()), ({}, (0, 2)))
        self.book.approve()
        self.assertEqual((board(), night()), ({"A": "todo", "B": "planned"}, (1, 1)))
        later = next(e["id"] for e in self.book.read()["epics"] if e["title"] == "Fair")
        self.book.add("A tent", epic=later)
        self.assertEqual([(s["title"], s["column"]) for s in stories.epic_page(self.book.read(), later)["stories"]], [("A tent", "backlog")])
        for status, column in (("doing", "working"), ("waiting", "hold"), ("ready", "hold"), ("done", "done")):
            self.book.update(a, status=status)
            self.assertEqual(board()["A"], column)
        self.assertEqual(board()["B"], "todo")
        self.book.update(b, status="doing")
        self.assertEqual((board(), night()), ({"A": "done", "B": "working"}, (0, 0)))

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

    def test_a_story_goes_on_once_each_of_its_questions_has_an_answer(self) -> None:
        a, _b = self.plan(planned("A", "B"))
        asks = [{"id": "beam", "title": "Which beam?", "context": "It is seen from the sea", "options": [{"id": "keep", "text": "As it is"}, {"id": "B"}], "recommended": "keep"}, {"id": "bell", "titulo": "Which bell?"}]
        self.book.update(a["id"], status="waiting", why="Waits for approval in beam", questions=asks)
        [seen] = [s for s in self.seen()["stories"] if s["status"] == "waiting"]
        beam, bell = seen["questions"]
        self.assertEqual((beam["options"], beam["recommended"], beam["media"], bell["title"]), ([{"id": "keep", "text": "As it is"}, {"id": "B", "text": ""}], "keep", False, "Which bell?"))
        self.assertEqual(asks_of(self.seen(), []), {f"beam/{_question_digest(self.book.read()['stories'][0]['questions'][0])}": "A: Which beam?"})
        for option, question in (("C", beam["question"]), ("keep", bell["question"]), ("keep", "of another time")):
            with self.subTest(option=option, question=question):
                self.assertRaisesRegex(StoryRefused, "asks something else now", self.book.reply, a["id"], "", option, question)
        kept = self.book.shown_by(a["id"], beam["question"])
        assert kept is not None
        kept.mkdir(parents=True)
        after = self.book.reply(a["id"], "The old one", "", bell["question"])
        self.assertEqual((after["status"], [q["id"] for q in after["questions"]], kept.exists()), ("waiting", ["beam"], True))
        self.book.update(a["id"], decisions=["lamp"])
        self.assertEqual((self.book.answered([]), self.titles("waiting")), ([], ["A"]))  # that decision has its answer, and the question has none
        kept.mkdir(exist_ok=True)
        self.book.update(a["id"], decisions=["lamp"])
        after = self.book.reply(a["id"], "KEEP")
        self.assertEqual((after["status"], after["questions"], kept.exists(), [s["title"] for s in self.book.answered([])]), ("waiting", [], False, ["A"]))  # now it is the other way round
        self.book.update(a["id"], status="waiting", questions=asks[:1], said="Which bell? (decision `bell`)\nAnswer: The old one")
        kept.mkdir()
        after = self.book.reply(a["id"], "KEEP")
        self.assertEqual((after["status"], after["questions"], kept.exists()), ("todo", [], False))
        self.assertEqual(after["said"], "Which bell? (decision `bell`)\nAnswer: The old one\n\nWhich beam? (decision `beam`)\nAnswer: As it is (`keep`)")
        self.assertIn("take it out of the open ones", goal_of(after, None))
        self.book.update(a["id"], status="waiting", questions=asks, said="")
        after = self.book.reply(a["id"], "")  # try again as it is
        self.assertEqual((after["status"], after["questions"], after["said"]), ("todo", [], ""))

    def test_an_answer_goes_to_the_story_that_waits_for_it_or_becomes_one(self) -> None:
        a, b = self.plan(planned("A", "B"))
        beam = {"item": {"id": "beam", "title": "Which beam?", "options": [{"id": "amber", "text": "Amber"}]}, "answer": {"opcao": "amber", "nota": "But dimmed"}}
        shake = {"item": {"id": "shake", "titulo": "Less shaking in the settings", "contexto": "It moves by 12 px", "opcoes": [{"id": "do", "texto": "Do it"}]}, "answer": {"option": "do"}}
        name = {"item": {"id": "name", "title": "What is its name?"}, "answer": {"note": "Ada\nof the sea"}}
        self.book.update(a["id"], status="waiting", why="Which?", decisions=["beam"])
        self.assertEqual([self.book.decided([beam]), self.book.answered(["beam"], [])], [[], []])
        self.assertEqual([s["title"] for s in self.book.answered([], [beam, shake])], ["A"])
        told = next(s for s in self.book.read()["stories"] if s["id"] == a["id"])
        self.assertEqual((told["said"], settled_by(told)), ("Which beam? (decision `beam`)\nAnswer: Amber (`amber`)\nBut dimmed", ["beam"]))
        self.book.opened_by(b["id"], [_question_digest(shake["item"])])
        made = self.book.decided([beam, shake, name])
        self.assertEqual([(s["title"], s["by"], s["epic"], s["status"]) for s in made], [("Less shaking in the settings: Do it", "user", b["epic"], "todo"), ("What is its name? Ada", "user", None, "todo")])
        self.assertEqual((made[0]["about"], made[0]["said"]), ("It moves by 12 px\n\nIt was asked in “B”.", "Less shaking in the settings (decision `shake`)\nAnswer: Do it (`do`)"))
        self.assertEqual(self.titles("todo"), ["Less shaking in the settings: Do it", "What is its name? Ada", "A", "B"])
        self.assertEqual(self.book.decided([beam, shake, name]), [])
        self.assertTrue(is_heard(self.book.read(), shake))
        shake["answer"] = {"option": "do", "note": "Off at first"}
        self.assertEqual([is_heard(self.book.read(), shake), len(self.book.decided([shake]))], [False, 1])  # it was asked again, or answered in another way

    def test_an_answer_that_leaves_nothing_to_do_ends_with_the_story_that_asked(self) -> None:
        [a] = self.plan(planned("A"))
        ask = lambda name, **answer: {"item": {"id": name, "title": f"The {name}?", "options": [{"id": "keep", "text": "It stays", "nothing_to_do": True}, {"id": "wide", "text": "Wider"}]}, "answer": answer}  # noqa: E731
        beam, bell, rope, lamp = ask("beam", option="keep"), ask("bell", option="wide"), ask("rope", option="keep", note="But darker"), ask("lamp", option="keep")
        self.book.opened_by(a["id"], [_question_digest(beam["item"])])
        self.book.update(a["id"], status="done", ended=time.time(), said="")
        waits = self.book.add("Hang the lamp", "It hangs")
        self.book.update(waits["id"], status="waiting", why="Which?", decisions=["lamp"])
        asked = [beam, bell, rope, lamp]
        self.assertEqual(self.book.agreed(asked), [{"asked": "The beam?", "answer": "It stays"}])
        self.assertEqual((self.book.agreed(asked), is_heard(self.book.read(), beam), is_heard(self.book.read(), lamp)), ([], True, False))
        self.assertEqual([s["title"] for s in self.book.decided(asked)], ["The bell? Wider", "The rope? It stays"])  # a note is something to do
        self.assertEqual([s["title"] for s in self.book.answered([], asked)], ["Hang the lamp"])  # that one goes on with it
        page = epic_page(self.book.read(), a["epic"])
        self.assertEqual([(one["story"], one["asked"], one["answer"]) for one in page["decided"]], [(waits["id"], "The lamp?", "It stays"), (a["id"], "The beam?", "It stays")])
        self.assertIn(("answered", ["Hang the lamp", "A"]), [(event["what"], event["stories"]) for event in page["history"]])
        self.assertEqual(self.book.agreed([ask("oar", option="keep")]), [{"asked": "The oar?", "answer": "It stays"}])  # nobody knows who asked

    def test_the_user_thinks_again_and_nothing_is_left_to_do(self) -> None:
        [a] = self.plan(planned("A"))
        items = [{"id": name, "title": f"The {name}?", "options": [{"id": "keep", "text": "It stays", "nothing_to_do": True}, {"id": "wide", "text": "Wider"}]} for name in ("beam", "bell", "rope")]
        self.book.opened_by(a["id"], [_question_digest(item) for item in items])
        beam, bell, rope = self.book.decided([{"item": item, "answer": {"option": "wide"}} for item in items])
        self.book.comment(bell["id"], "And darker")
        self.book.update(rope["id"], status="doing", began=1.0)
        self.assertEqual(len(self.book.agreed([{"item": item, "answer": {"option": "keep"}} for item in items])), 3)
        self.assertEqual({s["title"]: s["status"] for s in self.book.read()["stories"]}, {"A": "todo", "The beam? Wider": "dropped", "The bell? Wider": "todo", "The rope? Wider": "doing"})  # only what nobody has begun or added to
        answers = [event["stories"] for event in epic_page(self.book.read(), a["epic"])["history"] if event["what"] == "answered"]
        self.assertEqual([titles.count("A") for titles in answers], [1])  # three answers to one story

    def test_answers_that_only_have_to_be_recorded_go_with_one_of_them(self) -> None:
        [plain] = self.plan(planned("A"))
        said = [{"item": {"id": name, "title": f"The {name}", "options": [{"id": "ok", "text": "All is well"}]}, "answer": {"option": "ok"}} for name in ("pier", "bell", "lamp", "rope")]
        pier, bell, lamp, rope = (s["id"] for s in self.book.decided(said))
        offered = lambda number: [s["id"] for s in stories.only_answers(self.book.read(), number)]  # noqa: E731
        self.assertEqual((offered(pier), offered(plain["id"])), ([bell, lamp, rope], []))
        self.book.comment(lamp, "And brighter")
        self.book.edit(rope, title="The rope", about="", done_when="It is longer")
        self.assertEqual(offered(pier), [bell])  # there is more to do in the others
        self.assertEqual(stories.with_in("It is there.\n- `OVERSEER_WITH: #3, 4`\n"), [3, 4])
        self.assertEqual([stories.with_in(text) for text in ("OVERSEER_WITH: none", "OVERSEER_WITH: <numbers>", "Nothing")], [[], None, None])
        self.assertEqual([s["id"] for s in self.book.do_together(pier, [bell, lamp, plain["id"], 99])], [bell])
        self.assertEqual(self.book.do_together(pier, [bell]), [])
        self.book.update(pier, status="doing", began=1.0)
        row = next(s for s in self.seen()["stories"] if s["id"] == bell)
        self.assertEqual((row["with"], row["column"], row["status"], row["next"]), ({"id": pier, "title": "The pier: All is well"}, "working", "todo", False))
        self.assertNotIn(bell, [(self.book.next(ahead=skip) or {}).get("id") for skip in ([], [pier], [pier, lamp], [pier, lamp, rope])])
        self.assertIn("“The bell: All is well”", stories.with_others(self.book.read(), pier, review=True))
        self.assertEqual(self.book.do_together(pier, []), [])  # it has to stay out
        self.assertEqual((offered(pier), stories.with_others(self.book.read(), pier, review=True)), ([bell], ""))
        for change in (lambda: self.book.comment(bell, "Louder"), lambda: self.book.update(pier, status="dropped")):
            self.book.update(bell, comments=[])
            self.book.do_together(pier, [bell])
            self.assertEqual(stories.together_with(self.book.read(), pier)[0]["id"], bell)
            change()
            self.assertIn(bell, [s["id"] for s in stories._free(self.book.read())])

    def test_a_question_says_what_was_there_before_the_work_that_asks_it(self) -> None:
        [a] = self.plan(planned("A"))
        wide, gone, other = self.book.add_ideas([("The beam is too wide", "", 0), ("The rope is wet", "", 0), ("Paint it", "", 0)], "claude", "")
        self.book.update(gone["id"], status="dropped")
        said = f"OVERSEER_KNOWN: #{wide['id']}, #{gone['id']}, #99\nOVERSEER_REVIEW: APPROVED"
        self.assertEqual((stories.known_in(said), stories.known_in(f"#{other['id']} is not for this review")), ([wide["id"], gone["id"], 99], []))
        beam = {"id": "beam", "titulo": "Which beam?", "contexto": "Seen from the pier."}
        self.book.opened_by(a["id"], [_question_digest(beam)])
        self.assertEqual(stories.as_asked(self.book.read(), beam)["context"], "Seen from the pier.")
        self.book.update(a["id"], known=stories.known_in(said))
        there = f"It was there before this work, and waits by itself: “The beam is too wide” (#{wide['id']})."
        self.assertEqual(stories.as_asked(self.book.read(), beam)["context"], f"Seen from the pier.\n\n{there}")
        self.assertEqual(stories.as_asked(self.book.read(), {"id": "bell"})["context"], "")
        self.book.update(a["id"], status="waiting", decisions=["bell"], questions=[{"id": "rope", "title": "Which rope?"}])  # the same while it waits itself
        self.assertEqual(stories.as_asked(self.book.read(), {"id": "bell"})["context"], there)
        self.assertEqual([q["context"] for s in self.seen()["stories"] for q in s["questions"]], [there])
        self.book.update(wide["id"], status="done")
        self.assertEqual(stories.as_asked(self.book.read(), beam)["context"], "Seen from the pier.")  # it does not wait any more
        self.assertEqual([stories._story({"id": 1, "status": "done", "title": "A", "known": known})["known"] for known in ("x", None, [1, "2", True, None])], [[], [], [1]])  # type: ignore[index]

    def test_ideas(self) -> None:
        self.plan(planned("A"))
        self.assertEqual([s["title"] for s in self.book.add_ideas([("Paint it", "It is grey.", 0), ("paint  it!", "", 0), ("A", "", 0), ("", "", 0)], "claude", "while building")], ["Paint it"])
        with mock.patch.object(stories, "MAX_IDEAS", 1):
            self.assertEqual(self.book.add_ideas([("More", "", 0)], "claude", ""), [])
        idea = self.seen()["ideas"][0]
        self.assertEqual((idea["by"], idea["about"], idea["why"]), ("claude", "It is grey.", "while building"))
        self.assertEqual(self.book.take(idea["id"])["about"], "It is grey.")
        self.assertEqual((self.titles(), self.seen()["ideas"]), (["A", "Paint it"], []))
        self.assertRaisesRegex(StoryRefused, "is in the list already", self.book.take, idea["id"])

    def test_an_idea_says_which_story_it_belongs_to(self) -> None:
        for said, wanted in (
            ("#12 Ring it twice | At noon.", ("Ring it twice", "At noon.", 12)), ("#12: Ring it twice", ("Ring it twice", "", 12)),
            ("#12", ("#12", "", 0)), ("#fff is too bright", ("#fff is too bright", "", 0)), ("Ring #12 twice", ("Ring #12 twice", "", 0)),
        ):
            with self.subTest(said=said):
                self.assertEqual(ideas_in(f"OVERSEER_IDEA: {said}"), [wanted])

    def test_an_idea_becomes_a_task_of_a_story_that_nobody_has_begun(self) -> None:
        a, b, c = self.plan(planned("A", "B", "C"))
        self.book.update(b["id"], status="doing")
        self.book.update(a["id"], built="abc")
        test, late, lost = self.book.add_ideas([("Test A", "It has none.\nLook at `a.py`.", a["id"]), ("Test B", "", b["id"]), ("Test Z", "", 99)], "claude", "x")
        self.assertEqual([i["part_of"] for i in (test, late, lost)], [a["id"], 0, 0])  # B is being built, and there is no Z
        self.assertEqual([i["part_of"] for i in self.seen()["ideas"]], [{"id": a["id"], "title": "A"}, None, None])
        self.assertEqual(self.book.take(test["id"])["id"], a["id"])
        row = next(s for s in self.seen()["stories"] if s["title"] == "A")
        self.assertEqual(row["tasks"], [{"title": "Test A", "about": "It has none.\nLook at `a.py`.", "by": "claude"}])
        self.assertEqual((self.titles(), [i["title"] for i in self.seen()["ideas"]]), (["A", "C"], ["Test B", "Test Z"]))
        story = next(s for s in self.book.read()["stories"] if s["id"] == a["id"])
        self.assertEqual(story["built"], "")  # it has to be built again, with the task
        self.assertIn("part of the story like the rest:\n\n- **Test A**: It has none.\n  Look at `a.py`.\n\nIt is done when", goal_of(story, None))
        self.assertEqual(self.book.add_ideas([("Test A", "", 0)], "codex", "y"), [])  # nobody proposes it again
        self.assertIn("A (part of the epic", plan_request(self.book.read(), guide=""))
        self.assertIn("with the task Test A", plan_request(self.book.read(), guide=""))

    def test_the_user_says_where_an_idea_goes(self) -> None:
        a, b = self.plan(planned("A", "B"))
        one, two, three, four = self.book.add_ideas([(name, "", a["id"]) for name in ("One", "Two", "Three", "Four")], "claude", "x")
        self.assertEqual(self.book.take(one["id"], b["id"])["id"], b["id"])
        self.assertEqual(self.book.take(two["id"], 0)["id"], two["id"])
        self.assertRaisesRegex(StoryRefused, "no story 99", self.book.take, three["id"], 99)
        self.book.update(a["id"], status="doing")
        self.assertEqual(self.book.take(three["id"])["id"], three["id"])  # it was begun meanwhile, so it is one of its own
        self.assertEqual(self.book.take(four["id"], a["id"])["id"], four["id"])
        self.assertEqual(self.titles(), ["B", "Two", "Three", "Four"])
        idea = self.book.take_out(b["id"], "One")
        self.assertEqual((idea["status"], idea["title"], idea["by"], idea["why"]), ("idea", "One", "claude", "It was a task of “B”"))
        self.assertRaisesRegex(StoryRefused, "no such task", self.book.take_out, b["id"], "One")
        with mock.patch.object(stories, "MAX_TASKS", 0):
            self.assertRaisesRegex(StoryRefused, "has 0 tasks already", self.book.take, idea["id"], b["id"])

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

    def test_changes_are_asked_for_and_the_epic_is_divided_again(self) -> None:
        self.plan(planned("A", "B"), approved=False)
        self.assertEqual(self.seen()["needs"], 1)
        self.book.ask_changes("Without B")
        self.assertEqual((self.seen()["needs"], asks_of(self.seen(), [])), (0, {}))
        self.assertIn("Without B", plan_request(self.book.read(), guide="PLAN.md", changes="Without B"))
        self.plan(planned("A"), approved=False)
        told = self.seen()
        self.assertEqual(([s["title"] for s in told["proposed"]], told["changes"], told["needs"]), (["A"], "", 1))
        self.assertEqual(self.epics(), [("Day", "done", 0, 0), ("Night", "now", 0, 0), ("Fair", "later", 0, 0)])

    def test_the_file_may_have_anything(self) -> None:
        [story] = self.plan(planned("A"))
        path = self.book._path
        assert path is not None
        self.assertNotIn(self.repo, path.parents)  # an agent works there
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(way="x", deliver=3, merge=None, write=[4, 9, "x"], writing="x", epics=[{"title": "P"}, "x", {"id": 3, "title": "P", "state": "nope"}, {"id": 4, "title": "P", "state": "later", "about": 3, "began": "x"}], next="a")
        data["stories"] += ["x", {"id": "1"}, {"id": 5, "title": "T", "status": "nope"}, {"id": 6, "title": "T", "status": "todo", "after": ["a"], "epic": 40, "pr": {"number": "x"}}]
        path.write_text(json.dumps(data), encoding="utf-8")
        book = self.book.read()
        self.assertEqual((book["way"], book["deliver"], book["merge"], book["next"]), ("steps", "main", "you", 7))
        self.assertEqual(book["epics"], [{"id": 4, "title": "P", "goal": "", "about": "", "done_when": "", "by": "", "state": "later", "edited": False, "written": False, "more": False, "began": 0.0}])
        self.assertEqual((book["write"], book["writing"]), ([4], []))
        self.assertEqual([s["id"] for s in book["stories"]], [story["id"], 6])
        self.assertEqual(epic_of(book, book["stories"][1]), None)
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

    def test_when_each_of_the_others_waits_for_one_that_is_not_done(self) -> None:
        def held() -> Tuple[int, List[str]]:
            count, first = stories.held_up(self.book.read())
            return count, [s["title"] for s in first]

        self.assertEqual(held(), (0, []))
        a, b, c, d = self.plan(planned("A", "B", "C", "D", after={"B": [0], "C": [1]}))
        self.book.update(a["id"], status="doing")
        self.assertEqual(held(), (0, []))  # D can begin
        self.book.update(d["id"], status="waiting", why="Which?")
        self.assertEqual(held(), (2, ["A"]))  # C waits for B, and that one for A
        self.book.update(c["id"], after=[b["id"], d["id"]])
        self.assertEqual(held(), (2, ["A", "D"]))
        self.book.update(a["id"], status="done")
        self.assertEqual(held(), (0, []))  # B can begin
        self.book.update(b["id"], status="doing")
        self.assertEqual(held(), (1, ["B", "D"]))
        self.assertEqual(stories.held_up(self.book.read(), [b["id"], d["id"]]), (0, []))  # C can begin on top of both
        self.book.update(a["id"], status="doing")
        self.assertEqual([s["title"] for s in stories.held_up(self.book.read(), [a["id"]])[1]], ["B", "D"])  # B is built on A meanwhile, and only B is waited for

    def test_a_story_as_a_goal(self) -> None:
        [story] = self.plan(planned("A"))
        whole = goal_of({**story, "about": "## Context\n\nIt is dark.", "done_when": "it is lit\nit goes out"}, None)
        self.assertTrue(whole.endswith("**A**\n\n## Context\n\nIt is dark.\n\nIt is done when all of this is true:\n\n- it is lit\n- it goes out"), whole)
        epic = epic_of(self.book.read(), story)
        assert epic is not None
        self.assertEqual(goal_of({**story, "said": "Blue"}, {**epic, "about": "Lamps.\n\nAnd stars.", "written": False}, "And CI").split("\n\n"), [
            "Build this story, and nothing beyond it: **A**", "It is done when A is there",
            "It is part of the epic “Night”, which has other stories too. What the epic is about, to understand the story and not to build more than it:", "> Lamps.\n>\n> And stars.", "What the user says about it:", "Blue", "And CI",
        ])
        self.assertIn("other stories too.\n\nWhat the user", goal_of({**story, "said": "Blue"}, {**epic, "about": ""}))
        self.assertIn("````", stories.ci_problem("tests", "a ``` b", "u"))


class TestEpics(BookCase):
    def titled(self) -> List[str]:
        return [title for title, *_ in self.epics()]

    def of(self, title: str) -> Dict[str, Any]:
        return next(e for e in self.seen()["epics"] if e["title"] == title)

    def test_the_guide_gives_them_and_one_is_built_at_a_time(self) -> None:
        self.plan(planned("A"))
        self.assertEqual(self.epics(), [("Day", "done", 0, 0), ("Night", "now", 0, 1), ("Fair", "later", 0, 0)])
        self.assertEqual([(e["number"], e["by"], e["about"]) for e in self.seen()["epics"]], [(1, "guide", ""), (2, "guide", "Lamps and stars."), (3, "guide", "Stands on the pier.")])
        self.finish()
        self.assertEqual(self.of("Night")["state"], "done")
        self.assertEqual((self.seen()["done"], self.seen()["total"], self.seen()["epic"], self.seen()["divided"]), (1, 1, self.of("Night")["id"], self.of("Fair")["id"]))
        asked = plan_request(self.book.read(), guide="PLAN.md")
        for part in ("### The epic\n\n**Fair**\n\nStands on the pier.", "- Night (the one before this)", "- Day (done, or being finished)", "- A"):
            self.assertIn(part, asked)
        self.assertIn('"epic": {"goal"', asked)  # its name is there already
        self.plan(planned("C", epic=""))
        self.assertEqual(self.epics(), [("Day", "done", 0, 0), ("Night", "done", 1, 1), ("Fair", "now", 0, 1)])
        self.assertEqual([s["title"] for s in self.seen()["stories"]], ["C"])
        self.finish()
        asked = plan_request(self.book.read(), guide="PLAN.md")
        self.assertIn("Find the next epic of this project", asked)
        self.assertIn('"epic": {"title"', asked)
        self.assertIn("There is no guide", plan_request(self.book.read(), guide=""))

    def test_the_user_puts_theirs_where_they_want(self) -> None:
        self.assertEqual(self.book.add_epic("Shop", "Postcards.\nAnd shirts.")["about"], "Postcards.\nAnd shirts.")
        self.book.add_epic("Boats")
        self.plan(planned("A", epic=""))  # the first of them has its turn before the guide
        self.assertEqual(self.epics(), [("Day", "done", 0, 0), ("Shop", "now", 0, 1), ("Boats", "later", 0, 0), ("Fair", "later", 0, 0)])
        self.assertEqual(self.titles(), ["A"])
        fair = self.of("Fair")["id"]
        self.book.add_epic("Ice", after=fair)
        self.book.add_epic("Rain", after=0)
        self.book.add_epic("Wind")
        self.assertEqual(self.titled(), ["Day", "Shop", "Rain", "Boats", "Wind", "Fair", "Ice"])
        self.book.move_epic(fair, up=True)
        self.book.move_epic(self.of("Rain")["id"], up=False)
        self.assertEqual(self.titled(), ["Day", "Shop", "Boats", "Rain", "Fair", "Wind", "Ice"])
        self.assertRaisesRegex(StoryRefused, "“Boats” is the next one already", self.book.move_epic, self.of("Boats")["id"], up=True)
        self.assertRaisesRegex(StoryRefused, "“Ice” is the last one already", self.book.move_epic, self.of("Ice")["id"], up=False)
        self.assertRaisesRegex(StoryRefused, "“Shop” is being built now", self.book.move_epic, self.of("Shop")["id"], up=False)
        self.assertRaisesRegex(StoryRefused, "“Day” is done", self.book.edit_epic, self.of("Day")["id"], title="X", about="")
        self.assertRaisesRegex(StoryRefused, "an epic needs a title", self.book.add_epic, " \n")
        self.assertRaisesRegex(StoryRefused, "there is an epic “Ice” already", self.book.add_epic, "ice!")
        self.assertRaisesRegex(StoryRefused, "there is an epic “Ice” already", self.book.edit_epic, fair, title="Ice", about="")
        self.book.edit_epic(fair, title="Winter fair", about="In the snow.")
        self.assertEqual(self.of("Winter fair")["about"], "In the snow.")

    def test_what_the_guide_gets_later_finds_its_place(self) -> None:
        self.plan(planned("A"))
        self.book.add_epic("Mine", after=self.of("Fair")["id"])
        self.finish()
        news = [{"title": t, "about": f"About {t}.", "done": t == "Dawn"} for t in ("Dawn", "Night", "Fair", "Snow", "Thaw")]
        self.plan(planned("B", epic="")._replace(epics=news))
        self.assertEqual(self.titled(), ["Dawn", "Day", "Night", "Fair", "Mine", "Snow", "Thaw"])
        self.assertEqual([e["about"] for e in self.seen()["epics"] if e["title"] in ("Fair", "Snow")], ["Lamps and stars.", "About Snow."])  # the plan of Fair says more than the guide did

    SAYS = {"goal": "People see at night.", "about": "## Why now\n\nIt is dark.", "done_when": "Lamps shine\nStars shine"}

    def says(self, title: str) -> Dict[str, Any]:
        return {name: self.of(title)[name] for name in self.SAYS}

    def test_the_agent_that_divides_it_says_what_it_is(self) -> None:
        told = dict(self.SAYS, title="", done_when=["- Lamps shine", "Stars shine"])
        plan = read_plan("```json\n" + json.dumps({"epic": told, "stories": [{"title": "A", "done_when": "a", "meets": [2, 1, 9, 0, "x"]}, {"title": "B", "done_when": "b", "meets": 3}]}) + "\n```", names=False)
        self.assertEqual(({name: plan.epic[name] for name in self.SAYS}, [s["meets"] for s in plan.stories]), (self.SAYS, [[0, 1, 8], []]))
        self.plan(planned("A"))
        self.finish()
        self.plan(plan)
        self.assertEqual(self.says("Fair"), self.SAYS)
        self.assertEqual([s["meets"] for s in self.book.read()["stories"]][1:], [["Lamps shine", "Stars shine"], []])
        self.assertTrue(self.of("Fair")["written"])
        goal = goal_of(self.book.next(), self.of("Fair"))
        self.assertIn("> People see at night.", goal)
        self.assertNotIn("## Why now", goal)  # what the story needs of it is in the story
        self.assertEqual(read_plan('{"epic": {"title": "Night", "goal": 3, "about": 4, "done_when": 5}, "stories": [{"title": "A", "done_when": "a"}]}').epic, {"title": "Night", "goal": "", "about": "", "done_when": "5"})

    FULL = {"goal": "People see at night.", "about": "## Why now\n\nIt is dark.\n\n## What there will be\n\n### Lamps\n\nTen of them.\n\n```\nnot code\n```", "done_when": "Lamps shine\nStars shine"}

    def written(self, *titles: str, phases: Any = ()) -> str:
        return "Here.\n```json\n" + json.dumps({"epics": [{**self.FULL, "title": title} for title in titles], "phases": list(phases)}) + "\n```"

    def test_an_epic_is_written_out_before_it_is_divided(self) -> None:
        self.plan(planned("A"))
        self.finish()
        titles = [e["title"] for e in to_write_out(self.book.read())]
        self.assertEqual(titles[0], "Fair")  # the next one, and what comes after it while the guide is open
        asked = write_request(self.book.read(), to_write_out(self.book.read()), guide="PLAN.md")
        for part in ("**Fair**", "`PLAN.md`", "It has no code", "### The other epics", "`phases` has the phases"):
            self.assertIn(part, asked)
        before = to_write_out(self.book.read())
        told = read_epics(self.written(*titles, phases=[{"title": "Hail", "about": "Ice.", "done": False}]), titles)
        self.assertEqual([e["title"] for e in self.book.wrote_epics(told, before, source="PLAN.md")], titles)
        self.assertEqual({name: self.of("Fair")[name] for name in self.FULL}, self.FULL)  # whole, with a fence of its own in it
        self.assertEqual((self.of("Fair")["written"], self.of("Hail")["about"], self.of("Hail")["written"]), (True, "Ice.", False))
        self.assertEqual([e["title"] for e in to_write_out(self.book.read())], ["Hail"])  # there now too, and written with the next ones
        plan = plan_request(self.book.read(), guide="PLAN.md")
        self.assertIn("The epic below says all that there will be", plan)
        self.assertIn("Ten of them.", plan)
        self.assertNotIn("at the code and at the last commits", plan)

    def test_what_the_user_says_about_an_epic_is_not_lost(self) -> None:
        self.plan(planned("A"))
        self.finish()
        mine = self.book.add_epic("Shop", "Postcards.")
        self.assertNotIn("Shop", [e["title"] for e in to_write_out(self.book.read())])  # they said what it is
        self.assertEqual([e["title"] for e in self.book.ask_to_write(mine["id"])], ["Shop"])
        self.assertTrue(next(e for e in self.seen()["epics"] if e["title"] == "Shop")["write"])
        before = to_write_out(self.book.read())
        self.assertEqual([e["title"] for e in before], ["Shop", "Fair"])
        self.assertIn("**Shop** (the user wrote it: all that it says stays true, so keep it and add what is missing)\n\nPostcards.", write_request(self.book.read(), before, guide=""))
        self.book.edit_epic(mine["id"], title="Shop", about="Postcards and stamps.")
        self.assertEqual(self.book.wrote_epics(read_epics(self.written("Shop"), ["Shop"]), before[:1], source=""), [])  # they changed it meanwhile
        self.assertEqual((self.of("Shop")["about"], self.book.read()["write"]), ("Postcards and stamps.", []))
        every = self.book.ask_to_write(0)
        self.assertEqual([e["title"] for e in every], [e["title"] for e in self.book.read()["epics"] if e["state"] in ("later", "now") and not e["written"]])
        self.book.unwanted(every)
        self.assertEqual(self.book.read()["write"], [])
        self.assertRaisesRegex(StoryRefused, "not in the list", self.book.ask_to_write, 99)

    def test_the_next_epics_are_found_in_the_guide(self) -> None:
        self.assertEqual(to_write_out(self.book.read()), [])
        self.assertIn("Find the next epics of this project in its guide", write_request(self.book.read(), [], guide="PLAN.md"))
        self.book.wrote_epics(read_epics(self.written("Night", "Fair", phases=[{"title": "Day", "done": True}, "Snow"]), []), [], source="PLAN.md")
        self.assertEqual([(e["title"], e["state"], e["by"], e["written"]) for e in self.book.read()["epics"]], [("Day", "done", "guide", False), ("Night", "later", "guide", True), ("Fair", "later", "guide", True), ("Snow", "later", "guide", False)])
        night = self.of("Night")
        self.assertEqual(self.book.wrote_epics(read_epics(self.written("Night", "Day").replace("Ten of them", "Two of them"), []), [], source="PLAN.md"), [])  # these are there already
        self.assertEqual(self.of("Night"), night)

    def test_epics_say_everything_long_before_their_turn(self) -> None:
        self.plan(planned("A"))
        self.book.wrote_epics(read_epics('{"epics": []}', [])._replace(phases=[{"title": f"Phase {n}", "about": "Ice.", "done": False} for n in range(1, 7)]), [], source="PLAN.md")
        self.assertEqual([e["title"] for e in to_write_out(self.book.read())], ["Fair", "Phase 1", "Phase 2", "Phase 3"])  # A is not even built
        for number in range(1, 4):
            self.book.add_epic(f"Mine {number}", "All of it.")
        self.assertEqual([e["title"] for e in to_write_out(self.book.read())], ["Fair"])  # the user wrote the three before it
        self.book.ask_to_write(0)
        self.assertEqual(len(to_write_out(self.book.read())), stories.MAX_WRITTEN)

    def test_an_epic_stays_open_while_an_idea_from_it_waits(self) -> None:
        def states() -> Dict[str, Tuple[str, int]]:
            return {e["title"]: (e["state"], e["ideas"]) for e in self.seen()["epics"] if e["title"] in ("Night", "Fair")}

        self.plan(planned("A"))
        [a] = [s["id"] for s in self.book.read()["stories"] if s["title"] == "A"]
        [moth, owl] = self.book.add_ideas([("Moths", "They come to the light.", 0), ("Owls", "", 0)], "codex", "Codex noticed it", a)
        self.finish()
        self.assertEqual(states(), {"Night": ("now", 2), "Fair": ("later", 0)})
        self.plan(planned("B"))  # the next one begins all the same
        self.assertEqual(states(), {"Night": ("open", 2), "Fair": ("now", 0)})
        self.assertEqual([i["epic"] for i in self.seen()["ideas"]], [self.of("Night")["id"]] * 2)
        self.book.remove(owl["id"])
        self.assertEqual(self.book.take(moth["id"], 0)["epic"], self.of("Night")["id"])
        self.assertEqual((states()["Night"], (self.book.next() or {})["title"]), (("open", 0), "Moths"))  # before what the next epic has
        self.book.update(moth["id"], status="done", ended=1.0)
        self.assertEqual(states()["Night"], ("done", 0))

    def test_an_answer_about_epics_that_cannot_be_used(self) -> None:
        for said, text in (("no JSON block", "Nothing."), ("no JSON block", '{"epics": 3}'), ("needs a `title`", '{"epics": [{"title": "Fair"}]}'), ("needs a `title`", '{"epics": ["Fair"]}'), ("not in it, or have another title: Fair", self.written("Night"))):
            with self.subTest(text=text[:40]):
                self.assertRaisesRegex(PlanProblem, said, read_epics, text, ["Fair"])

    def test_what_the_user_wrote_about_it_stays(self) -> None:
        self.book.add_epic("Shop", "Postcards.")
        asked = plan_request(self.book.read(), guide="PLAN.md")
        self.assertIn('"epic": {"goal": "…", "done_when": ["…", "…"]}', asked)
        self.assertNotIn("- `about`: all that there will be", asked)
        self.assertIn("so leave it out", asked)
        plan = planned("A", "B", more=True)._replace(epic=self.SAYS)
        plan.stories[0]["meets"] = [0]
        self.plan(plan)
        self.assertEqual(self.says("Shop"), {**self.SAYS, "about": "Postcards."})
        # What is planned after that goes by the same words, and by their numbers
        asked = plan_request(self.book.read(), guide="PLAN.md")
        self.assertIn("**Shop** (the user wrote it, so what it says is what they want)\n\nPeople see at night.\n\nPostcards.\n\nIt is done when:\n\n1. Lamps shine\n2. Stars shine", asked)
        self.assertNotIn('"epic": {', asked)
        self.assertNotIn("### What the epic says", asked)
        # Other words for the same thing are still the same thing for the stories
        self.book.edit_epic(self.of("Shop")["id"], title="Shop", about="Postcards.", done_when="It rains\nStars shine\nAll lamps shine\n")
        self.assertEqual(self.book.read()["stories"][0]["meets"], ["Lamps shine"])
        self.book.edit_epic(self.of("Shop")["id"], title="Shop", about="Postcards.", done_when="Lamps shine\nStars shine")
        self.book.edit_epic(self.of("Shop")["id"], title="Shop", about="Postcards.", done_when="Stars shine\nAll lamps shine")
        self.assertEqual((self.book.read()["stories"][0]["meets"], self.of("Shop")["goal"]), (["All lamps shine"], "People see at night."))

    def test_one_from_the_guide_keeps_what_the_user_changed(self) -> None:
        self.plan(planned("A"))
        fair = self.of("Fair")["id"]
        self.book.edit_epic(fair, title="Fair", about="Stands on the pier.", goal="  ")
        self.assertFalse(epic_of(self.book.read(), {"epic": fair})["edited"])  # it was only looked at
        self.book.edit_epic(fair, title="Fair", about="Stands on the pier.", goal="Everybody comes")
        self.finish()
        self.plan(planned("B")._replace(epic=self.SAYS))
        self.assertEqual(self.says("Fair"), {"goal": "Everybody comes", "about": "Stands on the pier.", "done_when": self.SAYS["done_when"]})

    def test_the_page_of_one(self) -> None:
        plan = planned("A", "B", "C", "D")._replace(epic={"title": "Night", **self.SAYS, "done_when": "Lamps shine\nStars shine\nIt is quiet"})
        plan.stories[0]["meets"], plan.stories[1]["meets"], plan.stories[2]["meets"] = [0], [0, 1], [1]
        a, b, c, _d = self.plan(plan)
        night = self.of("Night")["id"]
        self.book.wrote(a["id"], "codex", review=False)
        self.book.wrote(a["id"], "claude", review=True)
        self.book.update(a["id"], status="done", ended=1000.0, pr={"number": 7, "url": "https://x/7"})
        self.book.update(b["id"], status="waiting", why="Which stars?", options=[{"text": "Small", "media": ""}, {"text": "Large", "media": ""}], pr={"number": 8, "url": "https://x/8"})
        self.book.update(c["id"], status="waiting", questions=[{"id": "how-far", "title": "How far?", "options": [{"id": "far", "label": "Far away"}]}])
        page = epic_page(self.book.read(), night)
        self.assertEqual([one["met"] for one in page["criteria"]], [False, False, False])
        self.assertEqual((page["pulls"], page["built"], page["reviewed"], page["decided"]), ({"merged": 1, "open": 1}, {"codex": 1}, {"claude": 1}, []))
        self.book.reply(b["id"], "with a moon", option="B")
        self.book.reply(c["id"], "", option="far")
        self.book.add("Mine")
        self.book.update(b["id"], status="done", ended=time.time() + 60)
        page = epic_page(self.book.read(), night)
        self.assertEqual([(one["text"], one["met"]) for one in page["criteria"]], [("Lamps shine", True), ("Stars shine", False), ("It is quiet", False)])
        self.assertEqual([(one["asked"], one["answer"]) for one in page["decided"]], [("How far?", "Far away"), ("Which stars?", "Large\nwith a moon")])
        # The last thing first. Answers in a row are one visit of the user.
        self.assertEqual([(e["what"], e["by"], e["stories"]) for e in page["history"]], [("merged", "", ["B"]), ("added", "user", ["Mine"]), ("answered", "user", ["C", "B"]), ("divided", "codex", []), ("merged", "", ["A"])])
        self.assertEqual({name: self.of("Night")[name] for name in ("doing", "todo", "needs", "done", "total")}, {"doing": 0, "todo": 3, "needs": 0, "done": 2, "total": 5})
        self.assertGreater(self.of("Night")["ended"], time.time())
        nothing = epic_page(self.book.read(), 0)
        self.assertEqual((nothing["stories"], nothing["criteria"], nothing["history"]), ([], [], []))
        # Without a word of which story does what, it is true when all of them are done
        self.finish()
        self.plan(planned("E")._replace(epic=self.SAYS))
        self.assertEqual([one["met"] for one in epic_page(self.book.read(), self.of("Fair")["id"])["criteria"]], [False, False])
        self.finish()
        self.assertEqual([one["met"] for one in epic_page(self.book.read(), self.of("Fair")["id"])["criteria"]], [True, True])

    def test_one_that_was_left_with_open_stories_goes_on(self) -> None:
        a, b, _c = self.plan(planned("A", "B", "C"))
        self.book.update(a["id"], status="done", ended=1000.0)
        self.book.update(b["id"], status="waiting", why="Which one?")
        self.finish()
        self.plan(planned("D"))  # the next epic, while B still waits
        night = self.of("Night")
        self.assertEqual((night["state"], [s["title"] for s in self.seen()["stories"]]), ("open", ["B", "D"]))
        self.assertEqual([s["title"] for s in self.seen()["past"]], ["C", "A"])
        self.book.edit_epic(night["id"], title="The night", about="Lamps.")
        self.book.add("E", epic=night["id"])
        self.assertEqual(self.of("The night")["total"], 4)
        self.assertRaisesRegex(StoryRefused, "“The night” is being built now", self.book.remove_epic, night["id"])
        self.book.reply(b["id"], "This one")
        self.finish()
        for title in ("B", "E"):
            self.book.update(next(s["id"] for s in self.book.read()["stories"] if s["title"] == title), status="done", ended=time.time())
        self.assertEqual(([s["title"] for s in self.seen()["past"]], self.of("The night")["state"]), ([], "done"))
        self.assertRaisesRegex(StoryRefused, "“The night” is done", self.book.edit_epic, night["id"], title="X", about="")

    def test_one_that_was_taken_out_does_not_come_back(self) -> None:
        self.plan(planned("A"))
        fair = self.of("Fair")["id"]
        self.book.add("A stand", epic=fair)
        self.book.remove_epic(fair)
        self.assertEqual((self.titled(), self.titles("dropped")), (["Day", "Night"], ["A stand"]))
        self.assertIn("- Fair (the user took it out: leave it out)", plan_request(self.book.read(), guide="PLAN.md"))
        self.finish()
        self.plan(planned("B", epic="Snow"))
        self.assertEqual(self.titled(), ["Day", "Night", "Snow"])
        self.book.add_epic("Fair")  # unless the user wants it after all
        self.assertEqual(self.titled(), ["Day", "Night", "Snow", "Fair"])
        self.assertRaisesRegex(StoryRefused, "not in the list any more", self.book.remove_epic, fair)

    def test_one_that_has_begun_stays(self) -> None:
        a, _b = self.plan(planned("A", "B"))
        night = self.of("Night")["id"]
        self.book.update(a["id"], status="doing")
        self.assertRaisesRegex(StoryRefused, "“Night” has begun", self.book.remove_epic, night)
        self.book.update(a["id"], status="todo")
        self.book.remove_epic(night)
        self.assertEqual((self.titled(), self.titles(), self.seen()["epic"]), (["Day", "Fair"], [], None))

    def test_a_story_is_in_the_epic_that_the_user_says(self) -> None:
        self.plan(planned("A"))
        night, fair = (self.of(title)["id"] for title in ("Night", "Fair"))
        self.assertEqual([self.book.add("Here")["epic"], self.book.add("There", epic=fair)["epic"], self.book.add("Loose", epic=0)["epic"]], [night, fair, None])
        self.assertEqual([s["title"] for s in self.seen()["stories"]], ["Here", "Loose", "A"])  # the other one waits for its epic
        self.assertEqual([s["title"] for s in stories_of(self.book.read(), fair)], ["There"])
        self.assertEqual([s["title"] for s in stories_of(self.book.read(), 0)], ["Loose"])
        self.assertEqual((self.epics()[2], self.seen()["loose"]), (("Fair", "later", 0, 1), {"done": 0, "total": 1}))
        here = next(s["id"] for s in self.book.read()["stories"] if s["title"] == "Here")
        self.assertEqual(self.book.move(here, fair)[1]["title"], "Fair")  # type: ignore[index]
        self.assertEqual(self.book.move(here, 0)[1], None)
        self.book.edit(here, title="Here", about="", done_when="", epic=night)
        self.assertEqual(self.of("Night")["total"], 2)
        self.assertRaisesRegex(StoryRefused, "“Day” is done", self.book.move, here, self.of("Day")["id"])
        self.finish()
        self.assertEqual((self.titles(), self.book.next()), (["There"], None))
        self.assertEqual(sorted(s["title"] for s in self.seen()["stories"]), ["A", "Here", "Loose"])
        self.assertIn(" There (part of the epic “Fair”)", plan_request(self.book.read(), guide="PLAN.md"))
        self.plan(planned("B", epic=""))
        self.assertEqual((self.titles(), [s["title"] for s in self.seen()["stories"]]), (["There", "B"], ["There", "B"]))

    def test_one_with_many_stories_is_divided_in_parts(self) -> None:
        self.plan(planned("A", more=True))
        self.finish()
        self.assertEqual((self.of("Night")["state"], self.seen()["divided"]), ("now", self.of("Night")["id"]))
        self.assertIn("It was divided before", plan_request(self.book.read(), guide="PLAN.md"))
        self.plan(planned("B", epic=""))
        self.finish()
        self.assertEqual(self.epics()[1:], [("Night", "done", 2, 2), ("Fair", "later", 0, 0)])

    def test_one_that_needs_nothing_is_done(self) -> None:
        self.plan(planned("A"))
        self.finish()
        self.book.add_epic("Shop")
        nothing = Plan({}, [], [], False, False, "It is there")
        self.book.add("Sell a card", epic=self.of("Shop")["id"])
        self.assertEqual(self.plan(nothing), [])
        self.assertEqual((self.of("Shop")["state"], self.book.next()["title"]), ("now", "Sell a card"))  # type: ignore[index]
        self.finish()
        self.assertEqual(self.plan(nothing), [])
        self.assertEqual((self.of("Fair")["state"], to_divide(self.book.read())), ("done", None))

    def test_what_an_agent_proposes_waits_for_the_user(self) -> None:
        self.plan(planned("A", new=True, epic="Shop"))
        told = self.seen()
        self.assertEqual((self.titles("proposed"), told["is_new"], [(e["title"], e["by"], e["state"]) for e in told["epics"]]), (["A"], True, [("Shop", "codex", "now")]))
        self.book.ask_changes("A fair instead")
        asked = plan_request(self.book.read(), guide="PLAN.md", changes="A fair instead")
        self.assertIn("**Shop**", asked)
        self.assertIn('"epic": {"title"', asked)
        self.plan(planned("B", new=True, epic="Small fair"))
        self.assertEqual((self.titles("proposed"), self.titled()), (["B"], ["Small fair"]))
        self.book.approve()
        self.book.edit_epic(self.seen()["epic"], title="Small fair", about="Three stands.")
        self.finish()
        self.assertEqual(self.of("Small fair")["state"], "done")
        self.plan(planned("C", new=True, epic="Shop"))
        self.assertEqual(self.plan(Plan({}, [], [], False, False, "No")), [])
        self.assertEqual((self.titled(), self.titles("proposed")), (["Small fair"], []))

    def test_the_rest_of_an_idea_that_was_approved_needs_no_second_approval(self) -> None:
        self.plan(planned("A", new=True, epic="Shop", more=True))
        self.book.approve()
        self.finish()
        self.plan(planned("B", epic=""))
        self.assertEqual(self.titles(), ["B"])

    def test_one_can_wait_for_the_user_while_the_next_is_built(self) -> None:
        a, _b = self.plan(planned("A", "B"))
        self.book.update(a["id"], status="waiting", why="Which?")
        self.finish()
        self.plan(planned("C", epic=""))
        self.assertEqual([(e["title"], e["state"], e["needs"]) for e in self.seen()["epics"]], [("Day", "done", 0), ("Night", "open", 1), ("Fair", "now", 0)])
        self.assertEqual([s["title"] for s in self.seen()["stories"]], ["A", "C"])


if __name__ == "__main__":
    unittest.main()
