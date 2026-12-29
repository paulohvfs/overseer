"""The conversation with Overseer: what the user says becomes a proposal, and only the user puts that into the plan."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List
from unittest import mock

from overseer.organize import ADDED, ANSWERED, FAILED, LEFT, MAX_WORDS, OPEN, REPLACED, WAITS, Conversation, ProposalProblem, add_to_plan, answer_all, organize_request, out_of_date, read_answer, who_answers
from overseer.state import process_start
from overseer.stories import StoryBook, StoryRefused

from .helpers import Harness, ProviderResult, reply, result
from .test_comments import BookCase

SAYS = "The lamps go dark in the rain."
UMBRELLAS = {"what": "new", "title": "People open umbrellas", "short": "Nobody leaves the pier.", "about": "## Context\n\nIt rains.", "done_when": ["Umbrellas open when it rains"]}


def answer(*items: Dict[str, Any], says: str = SAYS, **what: Any) -> str:
    return f"{says}\n\n```json\n{json.dumps({'looked': 'Looked at the rain', 'title': 'The harbor in the rain', 'items': list(items), **what})}\n```\n"


class ProposalCase(BookCase):
    def setUp(self) -> None:
        super().setUp()
        self.epic = self.book.add_epic("The bay at night")["id"]
        self.idea = self.book.add_ideas([("Puddles mirror the lamps", "They are flat.", 0)], "claude", "")[0]["id"]

    def read(self, *items: Dict[str, Any], **what: Any) -> Dict[str, Any]:
        proposal = read_answer(answer(*items, **what), self.book.read()).proposal
        assert proposal is not None
        return proposal

    def add(self, *items: Dict[str, Any], picks: Any = (), **what: Any) -> Dict[str, Any]:
        return add_to_plan(self.book, self.read(*items, **what), dict(picks))

    def order(self) -> List[str]:
        return [s["title"] for s in self.book.read()["stories"] if s["status"] in ("todo", "waiting")]


class TestWhatTheAgentAnswers(ProposalCase):
    def test_only_an_answer(self) -> None:
        for text in (SAYS, answer(), f'{SAYS}\n{{"looked": "", "items": []}}'):
            told = read_answer(text, self.book.read())
            self.assertEqual((told.said, told.proposal), (SAYS, None))
        self.assertEqual(read_answer(answer(), self.book.read()).looked, "Looked at the rain")
        self.assertEqual(read_answer(answer(looked="Looked at `docs/rain.md`"), self.book.read()).looked, "Looked at docs/rain.md")

    def test_a_proposal_says_what_is_new_and_what_changes(self) -> None:
        told = self.read(UMBRELLAS, {"what": "from_backlog", "story": f"#{self.idea}", "done_when": ["A puddle shows a lamp"], "after": [1, f"#{self.first}"]}, {"what": "changed", "story": self.second, "done_when": ["The fog waits for the rain"]}, epic=f"#{self.epic}")
        self.assertEqual((told["title"], told["epic"], told["last"]), ("The harbor in the rain", self.epic, False))
        self.assertEqual([(i["what"], i["story"], i["title"], i["after"], i["before"]) for i in told["items"]], [
            ("new", 0, "People open umbrellas", [], []), ("from_backlog", self.idea, "Puddles mirror the lamps", [0], [self.first]), ("changed", self.second, "Fog before sunrise", [], [])])  # fmt: skip

    def test_what_cannot_be_used_is_told_to_the_agent(self) -> None:
        self.book.update(self.first, status="doing")
        for problem, items, what in (
            ("`what` of item 1", [{**UMBRELLAS, "what": "remove"}], {}), ("needs a `title` and a `done_when`", [{**UMBRELLAS, "done_when": []}], {}), ("is being built now", [{"what": "changed", "story": self.first, "about": "More"}], {}),
            ("there is no story 99", [{"what": "from_backlog", "story": 99}], {}), ("changes nothing", [{"what": "changed", "story": self.second, "title": "Fog before sunrise"}], {}), ("more than once", [{"what": "changed", "story": self.second, "done_when": ["a"]}, {"what": "changed", "story": self.second, "done_when": ["b"]}], {}),
            ("at least two `options`", [{**UMBRELLAS, "asks": "Which color?"}], {}), ("items before it", [{**UMBRELLAS, "after": [1]}], {}), ("that epic is not in the list", [UMBRELLAS], {"epic": 77}), ("already", [], {"new_epic": {"title": "The bay at night"}}),
            ("`new_epic` needs a `title`", [UMBRELLAS], {"epic": "new"}), ("12 is the most", [UMBRELLAS] * 13, {}), ("says nothing to the user", [UMBRELLAS], {"says": ""}),
        ):  # fmt: skip
            with self.subTest(problem), self.assertRaisesRegex(ProposalProblem, problem):
                self.read(*items, **what)
        with self.assertRaisesRegex(ProposalProblem, "cannot be read"):
            read_answer(f"{SAYS}\n```json\n{{\"items\": [}}\n```", self.book.read())


class TestIntoThePlan(ProposalCase):
    def waiting_for(self, number: int) -> int:
        story = self.book.add("The bell rings")["id"]
        self.wait(story, number)
        return int(story)

    def wait(self, story: int, number: int) -> None:
        with self.book._change() as data:
            next(s for s in data["stories"] if s["id"] == story)["after"] = [number]

    def test_all_of_it_goes_in_before_what_the_agents_planned(self) -> None:
        with self.book._change() as data:
            data["stories"][1]["by"] = "claude"
        made = self.add(UMBRELLAS, {"what": "from_backlog", "story": self.idea, "done_when": ["A puddle shows a lamp"], "after": [1, f"#{self.first}", "#99"]}, {"what": "changed", "story": self.second, "about": "It waits."}, epic=self.epic)
        self.assertEqual((made["added"], made["changed"], made["waits"], made["epic"]), (2, 1, 0, 0))
        self.assertEqual(self.order(), ["Stars over the bay", "People open umbrellas", "Puddles mirror the lamps", "Fog before sunrise"])
        new, idea, changed = map(self.story, made["stories"])
        self.assertEqual((new["by"], new["epic"], new["done_when"]), ("user", self.epic, "Umbrellas open when it rains"))
        self.assertEqual((idea["id"], idea["by"], idea["status"], idea["after"]), (self.idea, "claude", "todo", [self.first, new["id"]]))
        self.assertEqual((changed["title"], changed["about"]), ("Fog before sunrise", "It waits."))

    def test_a_story_that_changes_can_wait_for_a_new_one(self) -> None:
        third = self.waiting_for(self.second)
        made = self.add({**UMBRELLAS, "after": [f"#{self.first}"]}, {"what": "changed", "story": self.second, "about": "It rolls in after the rain.", "after": [1]}, {"what": "changed", "story": third, "about": "It is loud."})
        new, second, last = map(self.story, made["stories"])
        self.assertEqual((new["after"], second["after"], last["after"]), ([self.first], [new["id"]], [self.second]))
        self.add({"what": "changed", "story": third, "after": []})  # nothing else changes
        self.assertEqual((self.story(third)["after"], self.story(third)["about"]), ([], "It is loud."))

    def test_no_story_waits_for_itself(self) -> None:
        third = self.waiting_for(self.second)
        for items in ([{"what": "changed", "story": self.second, "after": [f"#{third}"]}], [{**UMBRELLAS, "after": [f"#{third}"]}, {"what": "changed", "story": self.second, "after": [1]}], [{"what": "changed", "story": third, "after": [f"#{third}"]}]):
            with self.subTest(items), self.assertRaisesRegex(ProposalProblem, "would wait for itself"):
                self.read(*items)
        told = self.read({**UMBRELLAS, "after": [f"#{self.second}"]}, {"what": "changed", "story": third, "after": [1]})
        self.wait(self.second, third)
        self.assertIn("would wait for itself", out_of_date(self.book.read(), told))

    def test_what_can_wait_goes_last(self) -> None:
        self.add(UMBRELLAS, place="last")
        self.assertEqual(self.order()[-1], "People open umbrellas")

    def test_the_choice_of_the_user_is_in_the_story(self) -> None:
        asks = {**UMBRELLAS, "asks": "Does the ferry sail?", "options": ["Yes", "No"], "recommended": 1}
        made = self.add(asks, picks={0: 2})
        story = self.story(made["stories"][0])
        self.assertEqual((story["status"], story["said"], made["picked"]), ("todo", "Does the ferry sail?\nAnswer: No", [{"asked": "Does the ferry sail?", "answer": "No"}]))
        with self.assertRaisesRegex(StoryRefused, "not asked any more"):
            self.add(asks, picks={0: 3})

    def test_without_it_only_that_story_waits(self) -> None:
        made = self.add({**UMBRELLAS, "asks": "Does the ferry sail?", "options": ["Yes", "No"], "recommended": 1}, {**UMBRELLAS, "title": "Boats stay in"})
        story, other = map(self.story, made["stories"])
        self.assertEqual((story["status"], story["why"], story["recommended"], other["status"], made["waits"]), ("waiting", "Does the ferry sail?", 1, "todo", 1))
        self.book.reply(story["id"], "", "A")
        self.assertEqual(self.story(story["id"])["status"], "todo")

    def test_an_epic_of_the_user(self) -> None:
        made = self.add(UMBRELLAS, epic="new", new_epic={"title": "Weather", "goal": "Rain is seen", "about": "All of it", "done_when": ["It rains"]})
        epics = self.book.read()["epics"]
        self.assertEqual([(e["title"], e["by"], e["state"]) for e in epics], [("Weather", "user", "later"), ("The bay at night", "user", "later")])
        self.assertEqual((made["epic"], self.story(made["stories"][0])["epic"]), (epics[0]["id"], epics[0]["id"]))

    def test_nothing_goes_in_when_the_plan_went_on(self) -> None:
        told = self.read(UMBRELLAS, {"what": "changed", "story": self.second, "about": "It waits."})
        self.assertEqual(out_of_date(self.book.read(), told), "")
        before = self.order()
        for change, why in ((lambda: self.book.edit(self.second, title="Fog", about="", done_when=""), "was changed meanwhile"), (lambda: self.book.update(self.second, status="doing"), "is being built now")):
            change()
            self.assertIn(why, out_of_date(self.book.read(), told))
            with self.assertRaisesRegex(StoryRefused, why):
                add_to_plan(self.book, told, {})
        self.assertEqual(len(self.order()), len(before) - 1)  # the one that is built now


class TalkCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        state = mock.patch.dict("os.environ", {"XDG_STATE_HOME": str(root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.answers: List[Any] = [answer(UMBRELLAS)]
        self.h = Harness(root, self.behave)
        self.talk, self.book = Conversation(self.h.repo), StoryBook(self.h.repo)

    def behave(self, h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
        said = self.answers.pop(0)
        return said(provider, role, out) if callable(said) else reply(provider, role, out, said)

    def shown(self) -> List[Dict[str, Any]]:
        return self.talk.view(self.book.read())["said"]

    def tell(self, text: str, *answers: Any) -> Dict[str, Any]:
        self.answers = list(answers)
        self.talk.say(text)
        answer_all(self.h.ov)
        return self.shown()[-1]


class TestTheConversation(TalkCase):
    def test_nothing_is_in_the_plan_before_the_user_adds_it(self) -> None:
        self.assertTrue(self.talk.say("The harbor looks empty when it rains."))
        self.assertEqual(answer_all(self.h.ov), 1)
        asked, told = self.shown()
        self.assertEqual((asked["state"], told["state"], told["text"], told["looked"]), (ANSWERED, OPEN, SAYS, "Looked at the rain"))
        self.assertEqual(self.book.read()["stories"], [])
        view = self.talk.view(self.book.read())
        self.assertEqual((view["turn"], view["waits"]), (None, {"id": told["id"], "title": "The harbor in the rain", "new": 1, "changed": 0, "epics": 0, "asks": 0}))
        self.talk.add(told["id"], {})
        self.assertEqual([s["title"] for s in self.book.read()["stories"]], ["People open umbrellas"])
        self.assertEqual((self.shown()[-1]["state"], self.shown()[-1]["result"]["added"], self.talk.view(self.book.read())["waits"]), (ADDED, 1, None))
        with self.assertRaisesRegex(StoryRefused, "in the plan already"):
            self.talk.add(told["id"], {})

    def test_the_agent_gets_the_plan_and_what_was_said(self) -> None:
        self.book.add("Stars over the bay")
        self.tell("Rain, please", answer(UMBRELLAS))
        self.tell("Without umbrellas", answer({**UMBRELLAS, "title": "Boats stay in"}))
        prompt = self.h.prompts[-1][2]
        for part in ("#1 Stars over the bay", "> Rain, please", f"> {SAYS}", "It waits for the user.", '"title": "People open umbrellas"', "Without umbrellas"):
            self.assertIn(part, prompt)
        self.assertEqual({role for _, role in self.h.calls}, {"product_owner"})
        self.assertEqual([one["state"] for one in self.shown()], [ANSWERED, REPLACED, ANSWERED, OPEN])
        self.talk.leave(self.shown()[-1]["id"])
        self.assertEqual(self.shown()[-1]["state"], LEFT)

    def test_an_answer_leaves_the_proposal_as_it_is(self) -> None:
        self.tell("Rain, please", answer(UMBRELLAS))
        self.tell("Why umbrellas?", SAYS)
        self.assertEqual([one["state"] for one in self.shown()], [ANSWERED, OPEN, ANSWERED, ANSWERED])

    def test_an_answer_that_cannot_be_used_is_asked_for_once_more(self) -> None:
        self.assertEqual(self.tell("Rain", answer({"what": "new"}), answer(UMBRELLAS))["state"], OPEN)
        self.assertIn("Your last answer could not be used: item 1 needs a `title`", self.h.prompts[-1][2])
        told = self.tell("More rain", answer({"what": "new"}), answer({"what": "new"}))
        self.assertEqual((told["state"], "could not be used" in told["why"]), (FAILED, True))
        self.answers = [answer(UMBRELLAS)]
        self.assertTrue(self.talk.again(told["id"]))
        answer_all(self.h.ov)
        self.assertEqual(self.shown()[-1]["state"], OPEN)
        with self.assertRaisesRegex(StoryRefused, "was answered"):
            self.talk.again(told["id"])

    def test_another_agent_takes_over_and_nobody_is_told(self) -> None:
        def limit(provider: str, role: str, out: pathlib.Path) -> ProviderResult:
            return result(provider, role, out, "RATE_LIMIT", 1, "usage limit reached")

        told = self.tell("Rain", limit, answer(UMBRELLAS))
        first, second = [name for name, _ in self.h.calls]
        self.assertNotEqual(first, second)
        self.assertEqual((told["state"], told["agent"]), (OPEN, second))
        told = self.tell("Rain", limit, limit)
        self.assertEqual((told["by"], told["state"], "usage limit reached" in told["why"]), ("user", FAILED, True))

    def test_what_is_said_meanwhile_is_answered_after_that(self) -> None:
        def slow(provider: str, role: str, out: pathlib.Path) -> ProviderResult:
            view = self.talk.view(self.book.read())
            self.assertEqual((view["turn"]["agent"], view["said"][0]["state"]), (provider, "taken"))
            self.talk.say("And the bell")
            return reply(provider, role, out, SAYS)

        self.tell("Rain", slow, "The bell is loud.")
        self.assertEqual([(one["by"], one["text"]) for one in self.shown()], [("user", "Rain"), ("overseer", SAYS), ("user", "And the bell"), ("overseer", "The bell is loud.")])


class TestNextToARun(TalkCase):
    def other(self) -> "subprocess.Popen[bytes]":
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_it_takes_no_lock(self) -> None:
        run = self.other()
        self.h.ov.store.ensure_dirs()
        self.h.ov.store.lock_path.write_text(json.dumps({"pid": run.pid, "process_start": process_start(run.pid), "acquired_at": time.time()}))
        self.assertEqual(self.tell("Rain", answer(UMBRELLAS))["state"], OPEN)
        self.assertTrue(self.h.ov.store.lock_path.exists())
        self.assertEqual(list((self.h.repo / ".overseer" / "runs").glob("turn-*")), [])  # it is no turn of the run

    def test_whoever_has_nothing_to_do_goes_first(self) -> None:
        told = self.h.ov.quotas()
        first = who_answers(self.h.repo, told)[0]
        with mock.patch("overseer.organize.at_work", return_value={first: 1}):
            self.assertNotIn(who_answers(self.h.repo, told)[0], (first, None))
        with mock.patch("overseer.organize.at_work", return_value={name: 1 for name in told}):
            self.assertEqual(who_answers(self.h.repo, told)[0], first)

    def test_one_that_answers_already_goes_on_with_it(self) -> None:
        self.talk.say("Rain")
        other = self.other()
        with self.talk._change() as data:
            data["turn"] = {"pid": other.pid, "process_start": process_start(other.pid)}
        self.assertEqual((self.talk.say("And the bell"), self.talk.take()), (False, []))
        with self.talk._change() as data:
            data["said"][0].update(state="taken")
        other.kill()
        other.wait()
        self.assertEqual([one["state"] for one in self.shown()], [FAILED, WAITS])
        self.assertTrue(self.talk.again(self.shown()[0]["id"]))


class TestTheRequest(ProposalCase):
    def test_it_has_what_can_be_changed_and_the_backlog(self) -> None:
        self.book.edit(self.second, title="Fog before sunrise", about="It rolls in.", done_when="There is fog")
        text = organize_request(self.book.read(), before=[], now=["Rain"], guide="GUIDE.md")
        for part in (f"#{self.idea} Puddles mirror the lamps: They are flat.", f"**#{self.second} Fog before sunrise**", "> It rolls in.", "> - There is fog", "the guide `GUIDE.md`", "You are Overseer, the product owner", "Do not open the code", f"#{self.epic} The bay at night (still to come)"):
            self.assertIn(part, text)
        self.assertNotIn("What was said before", text)

    def test_the_answer_is_short_and_ends_with_what_the_user_has_to_choose(self) -> None:
        text = organize_request(self.book.read(), before=[], now=["Rain"], guide="")
        parts = ["a clip of all of it for what moves", "begins with a story of its own that only makes a draft of it", "### What to answer", f"at most {MAX_WORDS} words", "- The first sentence has what matters most", "the last sentence is that one question", "Then exactly one JSON block:", "```json"]
        self.assertEqual(sorted(parts, key=text.index), parts)
