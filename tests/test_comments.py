"""What is said about a story: by the user, by a reviewer and its author, and by an agent that built another one."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import Any, Dict, List
from unittest import mock

from overseer.comments import Comments, comments_in, left_as_it_is, notes_in, to_answer, to_resolve
from overseer.messages import Messages
from overseer.stories import StoryBook, StoryRefused, comments_of, epic_of, goal_of, view, where_ideas_go
from overseer.talk import Talk

from .helpers import REVIEW_ROLES, Harness, ProviderResult, reply
from .test_story_run import StoryCase, a_plan, title_in, wait_for

REJECTED = "The stars are drawn over the clouds (src/sky.js:12).\n\nOVERSEER_FINDING: The stars show through the clouds.\nOVERSEER_FINDING: `The number of stars is fixed.`\nOVERSEER_REVIEW: REJECTED\n"


class BookCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        state = mock.patch.dict("os.environ", {"XDG_STATE_HOME": str(root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.book = StoryBook(self.repo)
        self.first, self.second = (self.book.add(title)["id"] for title in ("Stars over the bay", "Fog before sunrise"))

    def story(self, number: int) -> Dict[str, Any]:
        return next(s for s in self.book.read()["stories"] if s["id"] == number)

    def said(self, number: int) -> List[Dict[str, Any]]:
        return self.story(number)["comments"]


class TestTheBook(BookCase):
    def test_a_comment_of_the_user_waits_until_an_agent_reads_it(self) -> None:
        self.book.update(self.first, status="ready", built="abc", why="GitHub refused", pr={"number": 7, "url": "https://x/7"})
        self.book.comment(self.first, "  Keep them small.\n\nThe lighthouse is brighter. ")
        story = self.story(self.first)
        self.assertEqual((story["status"], story["built"], story["why"], story["pr"]["number"]), ("todo", "", "", 7))
        self.assertEqual([(c["by"], c["text"], c["state"]) for c in story["comments"]], [("user", "Keep them small.\n\nThe lighthouse is brighter.", "waits")])
        number = story["comments"][0]["id"]
        self.book.change_comment(self.first, number, "Keep them tiny")
        self.assertEqual(self.said(self.first)[0]["text"], "Keep them tiny")
        comments = Comments(self.book, self.first)
        self.assertTrue(comments.hand(number))
        self.assertFalse(comments.hand("another"))
        with self.assertRaisesRegex(StoryRefused, "an agent has this comment already"):
            self.book.change_comment(self.first, number, "Later")
        self.book.change_comment(self.first, number, "It died before it read this", running=False)
        comments.given([number], {"provider": "claude"})
        with self.assertRaisesRegex(StoryRefused, "has read this comment already"):
            self.book.change_comment(self.first, number, "", running=False)
        self.assertEqual(comments.waiting(), [])
        comments.wait_again([number], "The builder gets it")
        self.assertEqual([str(one) for one in comments.waiting()], ["It died before it read this"])
        self.book.change_comment(self.first, number, "")
        self.assertEqual(self.said(self.first), [])
        with self.assertRaisesRegex(StoryRefused, "not there any more"):
            self.book.change_comment(self.first, number, "x")

    def test_what_can_be_said_and_where(self) -> None:
        for text, why in ((" \n", "say something first"), ("x" * 4001, "at most 4000")):
            with self.assertRaisesRegex(StoryRefused, why):
                self.book.comment(self.first, text)
        self.book.update(self.first, status="done")
        self.book.comment(self.first, "It looks good")
        self.assertEqual((self.story(self.first)["status"], self.said(self.first)[0]["state"], Comments(self.book, self.first).waiting()), ("done", "read", []))
        self.book.change_comment(self.first, self.said(self.first)[0]["id"], "It looks great")
        self.book.update(self.second, status="proposed")
        with self.assertRaisesRegex(StoryRefused, "waits for your approval"):
            self.book.comment(self.second, "Hm")

    def test_a_note_goes_to_a_story_that_nobody_has_begun(self) -> None:
        got = self.book.leave_notes([(self.first, "To itself"), (self.second, "The clouds know what they hide."), (self.second, "the clouds know what they hide"), (99, "To nobody")], "claude", self.first)
        self.assertEqual([s["id"] for s in got], [self.second])
        self.assertEqual([(c["by"], c["kind"], c["from"]) for c in comments_of(self.book.read(), self.second)], [("claude", "note", {"id": self.first, "title": "Stars over the bay"})])
        self.assertEqual({s["id"]: s["comments"] for s in view(self.book.read())["stories"]}, {self.first: 0, self.second: 1})
        self.book.update(self.second, status="doing")
        self.assertEqual(self.book.leave_notes([(self.second, "Too late")], "claude", self.first), [])
        self.assertIn("OVERSEER_NOTE", where_ideas_go(self.book.read(), self.second))

    def test_a_damaged_file(self) -> None:
        self.assertEqual(comments_in("x"), [])
        found = comments_in([1, {"id": "a"}, {"id": "a", "by": "codex", "kind": "review", "found": [{"text": "It is dark", "did": "maybe"}, {}, 3], "at": "x", "from": "2"}])
        self.assertEqual([(c["at"], c["from"], c["found"]) for c in found], [(0.0, 0, [{"text": "It is dark", "did": "", "said": "", "by": ""}])])


class TestTheReview(BookCase):
    def test_each_finding_gets_an_answer(self) -> None:
        comments = Comments(self.book, self.first)
        comments.reviewed("codex", REJECTED, approved=False, otherwise="all of it")
        self.assertEqual([one["text"] for one in self.said(self.first)[0]["found"]], ["The stars show through the clouds.", "The number of stars is fixed."])
        asked = to_resolve(self.story(self.first))
        self.assertTrue(asked.startswith("1. The stars show through the clouds.\n2. The number of stars is fixed.\n\n"), asked)
        comments.resolved("claude", "Done.\n- `OVERSEER_FIXED: 1 | They fade with the clouds.`\n**OVERSEER_LEFT:** 2: The story asks for this number.\nOVERSEER_FIXED: 9 | Nothing\nOVERSEER_FIXED: <its number> | <what is different now>")
        self.assertEqual([(one["did"], one["said"], one["by"]) for one in self.said(self.first)[0]["found"]], [("fixed", "They fade with the clouds.", "claude"), ("left", "The story asks for this number.", "claude")])
        self.assertEqual(left_as_it_is(self.story(self.first)), ["The number of stars is fixed.\nThe author: The story asks for this number."])
        comments.reviewed("codex", "OVERSEER_REVIEW: APPROVED", approved=True)
        self.assertEqual((left_as_it_is(self.story(self.first)), to_resolve(self.story(self.first)), len(self.said(self.first))), ([], "", 1))

    def test_a_review_without_a_line_for_each_is_shown_as_it_is(self) -> None:
        Comments(self.book, self.first).reviewed("codex", "It is dark.\nOVERSEER_REVIEW: REJECTED", approved=False, otherwise="It is dark.")
        self.assertEqual([(c["text"], c["found"]) for c in self.said(self.first)], [("It is dark.", [])])

    def test_what_each_of_them_is_told(self) -> None:
        self.book.leave_notes([(self.second, "The clouds have a list.")], "claude", self.first)
        self.book.comment(self.second, "Never hide the pier.\nIt looks lost.")
        self.book.comment(self.second, "Is it cold there?")
        first, second = self.said(self.second)[1:]
        comments = Comments(self.book, self.second)
        comments.given([first["id"]], {"provider": "codex"})
        comments.answered([first["id"]], {1: "The fog ends before it."})
        comments.reviewed("antigravity", REJECTED, approved=False)
        comments.resolved("codex", "OVERSEER_FIXED: 1 | They fade.")
        book, story = self.book.read(), self.story(self.second)
        titles = {s["id"]: s["title"] for s in book["stories"]}
        built, reviewed = (goal_of(story, epic_of(book, story), titles=titles, review=review) for review in (False, True))
        self.assertIn("- Never hide the pier.\n  It looks lost.\n  (An agent answered: The fog ends before it.)", built)
        self.assertIn("- Claude, from “Stars over the bay”: The clouds have a list.", built)
        self.assertIn("2. The number of stars is fixed.", built)
        self.assertNotIn("1. The stars show", built)
        self.assertIn("- Never hide the pier.\n  It looks lost.", reviewed)
        for only_for_the_builder in ("The fog ends", "The clouds have a list", "The number of stars"):
            self.assertNotIn(only_for_the_builder, reviewed)
        for goal in (built, reviewed):  # nobody has read it, so it comes with how to answer it
            self.assertNotIn("Is it cold there?", goal)
        self.assertIn("  2. Is it cold there?", to_answer([(2, second["text"])]))
        self.assertEqual(to_answer([]), [])

    def test_the_lines_of_the_agents(self) -> None:
        self.assertEqual(notes_in("OVERSEER_NOTE: #12 | <one to three sentences for them>\nOVERSEER_NOTE: #8 Use the list.\n> OVERSEER_NOTE: 9: And the lamp\nOVERSEER_NOTE: no number"), [(8, "Use the list."), (9, "And the lamp")])
        self.assertEqual(len(notes_in("\n".join(f"OVERSEER_NOTE: #{n} | x" for n in range(1, 20)))), 5)


class TestInATurn(BookCase):
    def talk(self) -> Talk:
        self.told: List[str] = []
        return Talk(Messages(self.repo), comments=Comments(self.book, self.first), tell=lambda text, about: self.told.append(text))

    def test_an_agent_reads_it_before_it_begins(self) -> None:
        self.book.comment(self.first, "Keep them small")
        talk = self.talk()
        self.assertEqual(talk.comments(), [(1, "Keep them small")])
        talk.begins({"provider": "claude", "role": "implement"}, listens=False, writes=True)
        self.assertEqual(self.said(self.first)[0]["state"], "read")
        self.assertEqual(talk.comments(), [(1, "Keep them small")])  # for another agent, when this one cannot go on
        talk.answer({1: "They are two pixels wide."})
        self.assertEqual([(c["reader"], c["meanwhile"], c["reply"]) for c in self.said(self.first)], [("claude", False, "They are two pixels wide.")])

    def test_an_answer_to_a_message_is_not_one_to_a_comment(self) -> None:
        self.book.comment(self.first, "Keep them small")
        message = Messages(self.repo).add("Hurry")
        talk = Talk(Messages(self.repo), [message.id], comments=Comments(self.book, self.first))
        self.assertEqual(talk.comments(), [(2, "Keep them small")])
        talk.begins({"provider": "claude", "role": "implement"}, listens=False, writes=True)
        talk.answer({0: "I do."})
        self.assertEqual((Messages(self.repo).all()[0]["reply"], self.said(self.first)[0]["reply"]), ("I do.", ""))

    def test_an_agent_reads_it_while_it_works(self) -> None:
        talk = self.talk()
        hooks = talk.begins({"provider": "codex", "role": "review"}, listens=True, writes=False)
        self.assertEqual(hooks.said(), [])
        self.book.comment(self.first, "Do they twinkle?")
        self.book.comment(self.first, "Make them blue")
        (one, text), (two, _) = hooks.said()
        self.assertIn("The user comments on the story while you work on it", text)
        self.assertIn("OVERSEER_LATER: 1 |", text)
        self.assertEqual(([c["state"] for c in self.said(self.first)], hooks.said()), (["handed", "handed"], []))
        hooks.heard(one)
        hooks.replied("reply", 1, "They do.")
        hooks.heard(two)
        hooks.replied("later", 2, "Whoever builds next makes them blue.")
        self.assertEqual([(c["state"], c["meanwhile"], c["reply"], c["why"]) for c in self.said(self.first)], [("read", True, "They do.", ""), ("waits", True, "", "Whoever builds next makes them blue.")])
        self.assertEqual((hooks.said(), talk.added), ([], ["Do they twinkle?"]))  # not again in this turn
        self.assertEqual(self.told, ["Codex reads your comment now", "Codex answered you: They do.", "Codex reads your comment now"])

    def test_a_turn_that_ends_before_it_leaves_it_for_the_next_one(self) -> None:
        for end in ("ends", "drop", "wait_again"):
            with self.subTest(end=end):
                self.book.update(self.first, comments=[])
                self.book.comment(self.first, "Make them blue")
                talk = self.talk()
                if end == "ends":
                    talk.begins({"provider": "codex", "role": "implement"}, listens=True, writes=True).said()
                    self.assertEqual(self.said(self.first)[0]["state"], "handed")
                    talk.ends()
                else:
                    talk.comments()
                    talk.begins({"provider": "codex", "role": "implement"}, listens=False, writes=True)
                    talk.drop("stopped") if end == "drop" else talk.wait_again()
                self.assertEqual((self.said(self.first)[0]["state"], self.said(self.first)[0]["reader"]), ("waits", ""))


class TestInARun(StoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.book.choose(deliver="pr", merge="overseer")
        self.plans = [a_plan("Stars over the bay", "Fog before sunrise")]
        self.says: Dict[str, List[str]] = {}  # by what kind of turn it is: what each of them says besides its work
        self.h.new_overseer(self.talks)

    def talks(self, h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
        kind = "review" if role in REVIEW_ROLES else "plan" if role == "plan" else "fix" if "did not approve your commit" in prompt.rpartition("## Current instruction")[2] else title_in(prompt)
        said = self.says.get(kind) or []
        if kind == "review":
            return reply(provider, role, out, said.pop(0) if said else "OVERSEER_REVIEW: APPROVED\n")
        done = self.turn(h, provider, role, prompt, out)
        if said:
            text = out.read_text(encoding="utf-8")
            out.write_text(f"{said.pop(0)}\n{text}", encoding="utf-8")
        return done

    def comments(self, number: int) -> List[Dict[str, Any]]:
        return next(s for s in self.book.read()["stories"] if s["id"] == number)["comments"]

    def prompts(self, *roles: str) -> List[str]:
        return [text for _p, role, text in self.h.prompts if role in roles]

    def test_the_whole_way(self) -> None:
        self.go()
        self.book.approve()
        self.book.comment(1, "Keep them small.")
        self.says = {
            "Stars over the bay": ["OVERSEER_REPLY: 1 | They are two pixels wide.\nOVERSEER_NOTE: #2 | The clouds have a list of what they hide."],
            "review": [REJECTED], "fix": ["OVERSEER_FIXED: 1 | They fade with the clouds.\nOVERSEER_LEFT: 2 | The story asks for this number."],
        }
        self.go()
        self.assertEqual(self.status()["Stars over the bay"], "done", self.h.notices())
        mine, review = self.comments(1)
        self.assertEqual((mine["state"], mine["reply"], mine["meanwhile"]), ("read", "They are two pixels wide.", False))
        self.assertEqual([(one["did"], one["said"]) for one in review["found"]], [("fixed", "They fade with the clouds."), ("left", "The story asks for this number.")])
        self.assertTrue(review["over"])
        built, fixed = [text for text in self.prompts("implement", "implement_strong")]
        self.assertIn("  1. Keep them small.", built)
        self.assertIn("The same findings by number:\n\n1. The stars show through the clouds.\n2. The number of stars is fixed.", fixed)
        first, again = self.prompts(*REVIEW_ROLES)
        self.assertIn("OVERSEER_FINDING", first)
        self.assertIn("Keep them small.", first)
        self.assertNotIn("two pixels", first)
        self.assertIn("> - The number of stars is fixed.\n> The author: The story asks for this number.", again)
        self.assertNotIn("They fade with the clouds", again)  # that it checks by itself
        self.assertIn("Codex left a note on “Fog before sunrise”", self.h.notices())
        self.go()
        self.assertIn("- Codex, from “Stars over the bay”: The clouds have a list of what they hide.", self.prompts("implement")[-1])

    def test_nothing_is_merged_before_an_agent_has_read_what_the_user_says(self) -> None:
        self.plans = [a_plan("Stars over the bay")]
        looks: List[str] = []

        def checks(_n: int, sha: str) -> object:
            if len(looks) < 3 and sha not in looks:  # more often than CI may fail
                looks.append(sha)
                self.book.comment(1, f"Comment {len(looks)}")
            return ()

        self.github.checks = checks
        self.go(always=True)
        self.assertEqual(self.status(), {"Stars over the bay": "done"}, self.h.notices())
        self.assertEqual([(c["text"], c["state"]) for c in self.comments(1)], [(f"Comment {n}", "read") for n in (1, 2, 3)])
        self.assertEqual((len(self.built()), len(self.github.pulls)), (4, 1))
        self.assertIn("You commented on “Stars over the bay”, so an agent reads that first", self.h.notices())

    def test_a_story_that_waits_to_be_merged_goes_back_to_an_agent(self) -> None:
        self.plans = [a_plan("Stars over the bay")]
        self.book.choose(merge="you")
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status().get("Stars over the bay") == "ready"), self.h.notices())
        self.book.comment(1, "Make them blue")
        self.assertTrue(wait_for(lambda: self.status()["Stars over the bay"] == "ready" and self.comments(1)[0]["state"] == "read"), self.h.notices())
        self.assertEqual((len(self.built()), len(self.github.pulls)), (2, 1))


if __name__ == "__main__":
    unittest.main()
