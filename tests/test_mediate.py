"""A story that the review sends back again and again: an agent finds out why, once, and says how it goes on."""

from __future__ import annotations

import json
import pathlib
import time
import unittest
from typing import Any, Dict, List, Optional

from overseer import panel
from overseer.comments import LOOK, REJECTIONS, USER, Comments, who_helps
from overseer.mediate import ASK, GO_ON, HAND_OVER, TAKE_OUT, LookProblem, look_request, read_look
from overseer.stories import comments_of, epic_of, goal_of, questions_of
from overseer.story_board import comment_rows

from .helpers import REVIEW_ROLES, Harness, ProviderResult, reply, reply_approved, result, write_claude_quota
from .test_comments import BookCase
from .test_hands import HandCase
from .test_story_run import StoryCase, a_plan, wait_for

PIER = "Light the pier"
BELL = "Ring the bell"
HOW = "Hang the lamp from the beam.\nLeave the rope as it is."
WHY = "The story wants the lamp on the beam, and each fix put it somewhere else."


def says(choice: str, *, why: str = WHY, **what: Any) -> str:
    return "I looked at all of it.\n```json\n" + json.dumps({"choice": choice, "why": why, **what}) + "\n```\n"


ANSWERS = {
    GO_ON: says(GO_ON, how=HOW),
    HAND_OVER: says(HAND_OVER, how=HOW),
    TAKE_OUT: says(TAKE_OUT, how=HOW, later=[{"title": "The old rope is torn", "about": "It was torn before."}]),
    ASK: says(ASK, question="Where does the lamp hang?", options=["On the beam", "On the mast"], recommended=2),
}


class TestWhoHelps(BookCase):
    def setUp(self) -> None:
        super().setUp()
        self.comments = Comments(self.book, self.first)

    def sent_back(self, times: int = 1) -> str:
        for _ in range(times):
            self.comments.reviewed("codex", "OVERSEER_FINDING: The lamp is dark.", approved=False)
        return self.helps()

    def helps(self) -> str:
        return who_helps(self.story(self.first))

    def test_an_agent_at_the_third_time_and_the_user_after_that(self) -> None:
        self.assertEqual([self.sent_back() for _ in range(REJECTIONS)], ["", "", LOOK])
        self.assertEqual(self.sent_back(), LOOK)  # nobody could look the time before
        self.comments.looked("antigravity", WHY, choice=GO_ON, how=HOW)
        self.assertEqual((self.helps(), self.sent_back()), ("", USER))

    def test_an_approval_begins_anew(self) -> None:
        self.sent_back(2)
        self.comments.reviewed("codex", "", approved=True)
        self.assertEqual(self.sent_back(2), "")
        self.assertEqual(self.sent_back(), LOOK)
        self.comments.looked("antigravity", WHY, choice=GO_ON, how=HOW)
        self.comments.reviewed("codex", "", approved=True)
        self.assertEqual(self.sent_back(2), "")
        self.assertEqual(self.sent_back(), USER)  # an agent looks once for each story

    def test_so_does_a_word_of_the_user(self) -> None:
        self.sent_back(2)
        self.book.comment(self.first, "Make it amber")
        self.assertEqual(self.sent_back(2), "")
        self.assertEqual(self.sent_back(), LOOK)
        self.comments.looked("antigravity", WHY, choice=ASK)
        self.book.update(self.first, answered=time.time())
        self.assertEqual(self.sent_back(2), "")
        self.assertEqual(self.sent_back(), USER)

    def test_what_is_read_from_the_file(self) -> None:
        self.comments.looked("antigravity", WHY, choice=TAKE_OUT, how=HOW, later=["The rope", "The net"], instead_of="claude")
        [one] = comments_of(self.book.read(), self.first)
        self.assertEqual((one["kind"], one["by"], one["text"], one["choice"], one["how"], one["later"], one["instead_of"]), (LOOK, "antigravity", WHY, TAKE_OUT, HOW, ["The rope", "The net"], "claude"))
        with self.book.on(self.first) as story:
            story["comments"][0].update(later="x", how=3, choice=None)
        [one] = self.said(self.first)
        self.assertEqual((one["later"], one["how"], one["choice"]), ([], "3", ""))


class TestTheAnswer(unittest.TestCase):
    def test_each_choice(self) -> None:
        for choice, text in ANSWERS.items():
            with self.subTest(choice=choice):
                look = read_look(text, can_hand_over=True)
                self.assertEqual((look.choice, look.why, look.how), (choice, WHY, "" if choice == ASK else HOW))
        self.assertEqual(read_look(ANSWERS[TAKE_OUT], can_hand_over=True).later, [("The old rope is torn", "It was torn before.")])
        self.assertEqual(read_look(says(TAKE_OUT, later=["The rope"]), can_hand_over=True).how, "")  # nothing is left to fix
        self.assertEqual(
            read_look(ANSWERS[ASK], can_hand_over=True).as_question(7),
            {"id": "story-7-way-on", "title": "Where does the lamp hang?", "context": WHY, "options": [{"id": "A", "text": "On the beam"}, {"id": "B", "text": "On the mast"}], "recommended": "B"},
        )

    def test_what_cannot_be_used(self) -> None:
        for text, why in (
            ("It is hard to say.", "no JSON block"), (says("approve", how=HOW), "has to be one of"), (says(GO_ON, why="", how=HOW), "no `why`"), (says(GO_ON), "say `how`"), (says(HAND_OVER), "say `how`"),
            (says(TAKE_OUT, how=HOW), "needs what to take out"), (says(TAKE_OUT, how=HOW, later=[{"about": "x"}]), "needs what to take out"),
            (says(ASK, options=["a", "b"]), "needs a `question`"), (says(ASK, question="Which?", options=["a"]), "at least two"), (says(GO_ON, how=["x"]), "say `how`"),
        ):  # fmt: skip
            with self.subTest(text=text), self.assertRaisesRegex(LookProblem, why):
                read_look(text, can_hand_over=True)
        with self.assertRaisesRegex(LookProblem, "has to be one of `go_on`, `take_out`, `ask`"):
            read_look(ANSWERS[HAND_OVER], can_hand_over=False)


class TestWhatEachIsTold(BookCase):
    def goals(self) -> List[str]:
        book, story = self.book.read(), self.story(self.first)
        return [goal_of(story, epic_of(book, story), review=review) for review in (False, True)]

    def test_the_one_that_looks(self) -> None:
        comments = Comments(self.book, self.first)
        for provider in ("claude", "devin"):
            self.book.wrote(self.first, provider, review=False)
            comments.reviewed("codex", f"OVERSEER_FINDING: The lamp of {provider} is dark.\nOVERSEER_FINDING: The rope is torn.", approved=False)
            comments.resolved(provider, "OVERSEER_FIXED: 1 | It is lit.\nOVERSEER_LEFT: 2 | It was torn before.")
        comments.reviewed("codex", "", approved=False, otherwise="It is dark again.")
        asked = look_request(self.story(self.first), goal="Build it", target="the commits `a..b`", author="devin", can_hand_over=True)
        for part in (
            "sent this story back 3 times in a row", "> Build it", "**Review 1**, by Codex", "1. The lamp of claude is dark.\n   - Claude says that it is fixed: It is lit.", "2. The rope is torn.\n   - Devin left it as it is: It was torn before.",
            "It is dark again.", "It is the commits `a..b`. Devin wrote in it last, after Claude.", "`other_builder`: Devin does not get there",
        ):  # fmt: skip
            self.assertIn(part, asked)
        alone = look_request(self.story(self.first), goal="Build it", target="the commits `a..b`", author="devin", can_hand_over=False, problem="it has no `why`")
        self.assertNotIn("other_builder", alone)
        self.assertTrue(alone.startswith("Your last answer could not be used: it has no `why`."), alone[:200])

    def test_those_after_it(self) -> None:
        comments = Comments(self.book, self.first)
        self.assertNotIn("looked at why", "".join(self.goals()))
        comments.looked("antigravity", WHY, choice=ASK)
        self.assertNotIn("looked at why", "".join(self.goals()))  # the answer of the user says it
        comments.looked("antigravity", WHY, choice=TAKE_OUT, how=HOW, later=["The old rope is torn"])
        built, reviewed = self.goals()
        for goal in (built, reviewed):
            self.assertIn("> Hang the lamp from the beam.\n> Leave the rope as it is.", goal)
            self.assertIn("- The old rope is torn", goal)
            self.assertNotIn(WHY, goal)
        self.assertIn("less than what the user says", built)
        self.assertIn("leave them as they are", built)
        self.assertIn("that is for you to judge, as always", reviewed)
        self.assertIn("no reason to send it back", reviewed)

    def test_the_user_in_the_terminal(self) -> None:
        Comments(self.book, self.first).looked("antigravity", WHY, choice=TAKE_OUT, how=HOW, later=["The old rope is torn"])
        rows = "\n".join(comment_rows(self.story(self.first), comments_of(self.book.read(), self.first), cols=200, color=False))
        for part in ("Antigravity looked at why it kept coming back, and took out what was there before", WHY, "Hang the lamp from the beam.", "Now an idea of its own: The old rope is torn"):
            self.assertIn(part, rows)


class Stuck:
    """Reviews that send the first story back until they are through with it, and an agent that looks at why."""

    def stuck(self, *looks: str, back: int = REJECTIONS) -> None:
        self.looks, self.back = list(looks), back
        self.others = self.turn  # type: ignore[attr-defined]
        self.turn = self.keeps_coming_back  # type: ignore[method-assign]

    def keeps_coming_back(self, h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
        if role == "mediate":
            return reply(provider, role, out, self.looks.pop(0) if self.looks else "I cannot say.")
        if role in REVIEW_ROLES and PIER in prompt:
            if self.back <= 0:
                return reply_approved(provider, role, out)
            self.back -= 1
            return reply(provider, role, out, f"It is dark.\nOVERSEER_FINDING: The lamp is dark, look {self.back}.\nOVERSEER_REVIEW: REJECTED\n")
        return self.others(h, provider, role, prompt, out)


class TestInARun(Stuck, StoryCase):
    def setUp(self) -> None:
        super().setUp()
        write_claude_quota(self.h.home, 40.0, 30.0)  # so there are three that can take a turn

    def begin(self, *looks: str, back: int = REJECTIONS, deliver: str = "pr", **config: object) -> None:
        self.stuck(*looks, back=back)
        self.book.choose(deliver=deliver, merge="overseer")
        self.plans = [a_plan(PIER, BELL)]
        self.h.new_overseer(self.turn, **config)
        self.in_background()

    def story(self) -> Dict[str, Any]:
        return self.book.read()["stories"][0]

    def becomes(self, first: str, second: str = "done") -> None:
        self.assertTrue(wait_for(lambda: self.status() == {PIER: first, BELL: second}), f"{self.status()}\n{self.h.calls}\n{self.h.notices()}")

    def of(self, *roles: str) -> List[str]:
        """Who took these turns for the first story."""
        return [provider for provider, role, text in self.h.prompts if role in roles and PIER in text.partition("## Current instruction")[2]]

    def prompt_after_the_look(self, *roles: str) -> str:
        there = [role for _p, role, _t in self.h.prompts].index("mediate")
        return next(text for _p, role, text in self.h.prompts[there + 1 :] if role in roles and PIER in text.partition("## Current instruction")[2])

    def looked(self) -> List[Dict[str, Any]]:
        return [one for one in self.story()["comments"] if one["kind"] == LOOK]

    def test_it_goes_on_with_what_that_agent_says(self) -> None:
        self.begin(ANSWERS[GO_ON])
        self.becomes("done")
        [who] = self.of("mediate")
        self.assertNotIn(who, {*self.story()["built_by"], *self.story()["reviewed_by"]})
        self.assertEqual([(one["by"], one["text"], one["over"]) for one in self.looked()], [(who, WHY, True)])
        self.assertIn("> Hang the lamp from the beam.", self.prompt_after_the_look("implement", "implement_strong"))
        self.assertIn("Go on as the instruction above says.", self.prompt_after_the_look("implement", "implement_strong"))
        self.assertIn("> > Hang the lamp from the beam.", self.prompt_after_the_look(*REVIEW_ROLES))
        self.assertIn("The review sent it back 3 times in a row, so another agent looks at why", self.h.notices())
        self.assertEqual(self.h.notices().count("↩"), REJECTIONS)

    def test_it_is_read_only_and_approves_nothing(self) -> None:
        self.begin(ANSWERS[GO_ON] + "OVERSEER_REVIEW: APPROVED\nOVERSEER_IDEA: A second lamp\n")
        self.becomes("done")
        self.assertIn("This turn is read-only", self.prompt_of("mediate"))
        self.assertEqual(len(self.of(*REVIEW_ROLES)), REJECTIONS + 1)
        self.assertEqual([s["title"] for s in self.book.read()["stories"] if s["status"] == "idea"], [])

    def prompt_of(self, role: str) -> str:
        return next(text for _p, one, text in self.h.prompts if one == role)

    def test_another_agent_builds_it(self) -> None:
        self.begin(ANSWERS[HAND_OVER])
        self.becomes("done")
        roles = [(provider, role) for provider, role, text in self.h.prompts if PIER in text.partition("## Current instruction")[2]]
        there = next(n for n, (_provider, role) in enumerate(roles) if role == "mediate")
        before = next(provider for provider, role in reversed(roles[:there]) if role.startswith("implement"))
        after = {provider for provider, role in roles[there:] if role.startswith("implement")}
        self.assertTrue(after and before not in after, roles)

    def test_who_the_user_pinned_goes_on_all_the_same(self) -> None:
        self.stuck(ANSWERS[HAND_OVER], ANSWERS[GO_ON])
        self.book.choose(deliver="pr", merge="overseer")
        self.plans = [a_plan(PIER, BELL)]
        self.h.new_overseer(self.turn)
        self.h.ov.session.set_pinned_provider("codex")
        self.in_background()
        self.becomes("done")
        self.assertEqual(set(self.of("implement", "implement_strong")), {"codex"})
        self.assertNotIn("other_builder", self.prompt_of("mediate"))

    def test_without_a_third_agent_it_is_one_that_did_not_build_it(self) -> None:
        write_claude_quota(self.h.home, 95.0, 30.0)
        self.begin(ANSWERS[GO_ON])
        self.becomes("done")
        self.assertEqual((self.of("mediate"), self.story()["built_by"]), (["antigravity"], ["codex"]))

    def test_what_was_there_before_becomes_an_idea(self) -> None:
        self.begin(ANSWERS[TAKE_OUT])
        self.assertTrue(wait_for(lambda: self.status().get(PIER) == "done"), self.h.notices())
        [idea] = [s for s in self.book.read()["stories"] if s["status"] == "idea"]
        self.assertEqual((idea["title"], idea["about"], idea["by"]), ("The old rope is torn", "It was torn before.", self.of("mediate")[0]))
        self.assertIn(PIER, idea["why"])
        self.assertIn("- The old rope is torn", self.prompt_after_the_look(*REVIEW_ROLES))

    def test_nobody_builds_when_nothing_is_left_to_fix(self) -> None:
        self.begin(says(TAKE_OUT, later=["The old rope is torn"]), verify_command=f"echo x >> '{self.root}/verified'")
        self.assertTrue(wait_for(lambda: self.status().get(PIER) == "done"), self.h.notices())
        roles = [role for _p, role, text in self.h.prompts if PIER in text.partition("## Current instruction")[2]]
        self.assertEqual(roles[roles.index("mediate") + 1], "re_review", roles)

    def test_it_asks_the_user_and_goes_on_with_the_answer(self) -> None:
        self.begin(ANSWERS[ASK])
        self.becomes("waiting")
        [asked] = questions_of(self.story())
        self.assertEqual((asked["title"], asked["context"], [o["text"] for o in asked["options"]], asked["recommended"]), ("Where does the lamp hang?", WHY, ["On the beam", "On the mast"], "B"))
        self.assertEqual((self.story()["why"], len(self.looked())), ("Where does the lamp hang?", 1))
        self.assertIn("needs you: Where does the lamp hang?", self.h.notices())
        self.book.reply(1, "", "B", asked["question"])
        self.becomes("done")
        self.assertIn("Answer: On the mast (`B`)", self.prompt_after_the_look("implement"))
        self.assertEqual(len(self.of("mediate")), 1)

    def test_the_next_time_it_is_up_to_the_user(self) -> None:
        self.begin(ANSWERS[GO_ON], back=REJECTIONS + 1)
        self.becomes("waiting")
        who = self.looked()[0]["by"].capitalize()
        self.assertEqual(self.story()["why"], f"The review sent it back again, after {who} had looked at why. It found: The lamp is dark, look 0.")
        self.assertEqual((questions_of(self.story()), len(self.of("mediate"))), ([], 1))
        self.assertNotIn("light-the-pier.txt", self.h.origin_files())
        self.book.reply(1, "")  # it is tried again as it is
        self.becomes("done")
        self.assertEqual(len(self.of("mediate")), 1)

    def test_an_answer_that_cannot_be_read_is_asked_for_once_more(self) -> None:
        self.begin("It is hard to say.", ANSWERS[GO_ON])
        self.becomes("done")
        first, again = [text for _p, role, text in self.h.prompts if role == "mediate"]
        self.assertNotIn("could not be used", first)
        self.assertIn("Your last answer could not be used: it has no JSON block with a `choice`.", again)
        self.assertEqual(len(self.looked()), 1)

    def test_without_an_answer_it_goes_on_as_before(self) -> None:
        self.begin()
        self.becomes("done")
        self.assertEqual((len(self.of("mediate")), self.looked()), (2, []))
        self.assertIn("Nobody could say why it keeps coming back (it has no JSON block with a `choice`), so it goes on as before", self.h.notices())

    def test_one_that_ends_without_an_answer_is_followed_by_another(self) -> None:
        self.begin(ANSWERS[GO_ON])
        turn, ended = self.turn, []

        def ends(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "mediate" and not ended:
                ended.append(provider)
                return result(provider, role, out, "CRASH", reason="it is gone")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(ends)
        self.becomes("done")
        self.assertEqual(len(self.looked()), 1, self.h.notices())

    def test_straight_to_the_branch_nothing_goes_on_top_of_it(self) -> None:
        self.begin(ANSWERS[ASK], deliver="main")
        self.assertTrue(wait_for(lambda: self.status().get(PIER) == "waiting" and self.phase() == "waiting"), self.h.notices())
        self.assertEqual((self.status()[BELL], self.story()["decisions"], [q["title"] for q in questions_of(self.story())]), ("todo", [], ["Where does the lamp hang?"]))
        self.assertIn("1 story needs you, and nothing else can go on, because its work is on main", self.h.notices())
        self.assertNotIn("light-the-pier.txt", self.h.origin_files())
        self.book.reply(1, "", "A")
        self.becomes("done")
        self.assertEqual(self.built()[-2:], [PIER, BELL])
        self.assertIn("light-the-pier.txt", self.h.origin_files())

    def test_the_panel_does_not_ask_the_user_to_look(self) -> None:
        project, signs = panel.Project(self.h.repo), []  # type: panel.Project, List[Optional[str]]
        self.stuck(ANSWERS[GO_ON])
        turn = self.turn

        def watched(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            pathlib.Path(f"{out}.log").touch()
            signs.append(project.seen()["stuck"])
            return turn(h, provider, role, prompt, out)

        self.turn = watched  # type: ignore[method-assign]
        self.begin_again()
        self.becomes("done")
        self.assertEqual(set(signs), {""})

    def begin_again(self) -> None:
        self.book.choose(deliver="pr", merge="overseer")
        self.plans = [a_plan(PIER, BELL)]
        self.h.new_overseer(self.turn)
        self.in_background()


class TestInAWorktree(Stuck, HandCase):
    def test_it_asks_from_there_too(self) -> None:
        self.stuck(ANSWERS[ASK])
        self.builds = self.keeps_coming_back
        self.checks()
        self.plans = [a_plan(PIER, BELL)]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"}), f"{self.status()}\n{self.h.notices()}")
        [asked] = questions_of(self.book.read()["stories"][0])
        self.assertEqual(asked["title"], "Where does the lamp hang?")
        self.book.reply(1, "", "A", asked["question"])
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done"}), f"{self.status()}\n{self.h.notices()}")


if __name__ == "__main__":
    unittest.main()
