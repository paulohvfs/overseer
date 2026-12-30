"""The stories in the terminal: what `/stories` and `overseer stories` show, and what they change."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional
from unittest import mock

from overseer.orchestrator import Overseer
from overseer.comments import FIXED, NOTE, READ, REVIEW, new_comment
from overseer.elsewhere import this_computer
from overseer.stories import Plan, StoryBook, comments_of, epic_page, view
from overseer.story_board import FORMS, Doing, asks_row, change, doing_now, epic_rows, idea_rows, one_epic, one_story, show, story_rows, usage
from overseer.ui import visible_len
from overseer.words import clock

from .helpers import CliCase, Harness, implement_then_approve, run_repl
from .test_elsewhere import fake_ssh

NOW = 1_800_000_000.0
PR = {"number": 14, "url": "https://github.com/ada/bay/pull/14"}


def plan(*titles: str, asks: str = "", new: bool = False) -> Plan:
    stories = [{"title": t, "done_when": f"{t} is there", "after": [n - 1] if n else [], "asks": asks if n == 0 else ""} for n, t in enumerate(titles)]
    epics = [{"title": "The pier", "about": "", "done": True}, {"title": "The fair", "about": "## Stands\n\nIn winter.", "done": False}]
    return Plan({"title": "A shop" if new else "The bay at night", "about": "Lamps and stars."}, [] if new else epics, stories, False, new, "")


class BoardCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        (self.root / "repo").mkdir()
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.book = StoryBook(self.root / "repo")

    def plan(self, *titles: str, approved: bool = True, **what: Any) -> None:
        self.book.planned(plan(*titles, **what), by="codex", source="PLAN.md", approved=approved)

    def rows(self, *, cols: int = 100, opened: Optional[List[str]] = None, doing: Optional[Doing] = None, shell: bool = False, color: bool = False) -> List[str]:
        return story_rows(view(self.book.read()), opened=opened or [], now=NOW, cols=cols, doing=doing, shell=shell, color=color)


class TestRows(BoardCase):
    def fill(self) -> None:
        self.plan("Windows light up one by one", "Fishing boats come home at dusk", "Stars over the bay", "The harbor bell", "A lamp", "A gull")
        self.book.update(1, status="done", ended=NOW - 60, pr={"number": 13, "url": "u"})
        self.book.update(2, status="doing", pr=PR, stage="ci")
        self.book.update(4, status="waiting", why="Which bell should ring?", after=[])
        self.book.update(5, status="ready", pr=PR, after=[], why="GitHub asks for a second approval")
        self.book.update(6, status="ready", branch="overseer/a-gull", after=[])
        self.book.add_ideas([("Let the gulls sleep", "They cry all night.", 0)], "claude", "Claude noticed it")

    def test_all_of_one_story(self) -> None:
        def read(number: int, **what: Any) -> str:
            if what:
                self.book.update(number, **what)
            return "\n".join(show(self.book, str(number), opened=[], doing=None, cols=60, shell=False, color=False) or [])

        self.plan("A lamp", "A bell", approved=True)
        about = "## Context\n\nThe pier is dark at night, and whoever comes home late falls into the water.\n\n- A step"
        said = read(1, about=about, done_when="It is lit at dusk\nIt goes out", status="waiting", why="White or amber?", options=[{"text": "White"}, {"text": "Amber"}], recommended=2)
        self.assertEqual(said, "\n".join([
            "  A lamp   needs you", "", "  ! White or amber?", "    A  White", "    B  Amber (recommended)", "", "  Context", "",
            "  The pier is dark at night, and whoever comes home late", "  falls into the water.", "", "  - A step", "", "  Done when", "  ○ It is lit at dusk", "  ○ It goes out", "", "  Epic 2: The bay at night",
        ]))
        self.assertIn("Epic 2: The bay at night · after A lamp", " ".join(read(2).split()))
        done = read(1, status="done", ended=NOW, options=[], built_by=["codex"], reviewed_by=["claude"], pr=PR, said="Which?\nAnswer: Amber")
        for part in ("  ✓ It goes out", "  What you said\n  Which?\n  Answer: Amber", "Epic 2: The bay at night · built by Codex · reviewed by\n  Claude", "https://github.com/ada/bay/pull/14"):
            self.assertIn(part, done)
        self.assertIn("There is no story 9", "\n".join(show(self.book, "9", opened=[], doing=None, cols=60, shell=False, color=False) or []))
        self.plan("A gull", approved=False, asks="Big?")
        self.assertIn("  A gull   waits for your approval\n\n  ! Big?", read(3))

    def test_what_was_said_about_one(self) -> None:
        self.fill()
        with self.book.on(2) as story:
            story["comments"] = [
                new_comment("claude", "The clock is in `src/clock.js`.", kind=NOTE, **{"from": 1}), new_comment("user", "Keep them small.\n\nAnd slow.", state=READ, reader="claude", reply="They are half as big now.", replied=NOW),
                new_comment("codex", "", kind=REVIEW, found=[{"text": "They sail through the pier", "did": FIXED, "said": "They go around it", "by": "claude"}, {"text": "No flags", "did": "left", "said": "Nobody asked for them", "by": "claude"}, {"text": "They are late", "did": "", "said": "", "by": ""}]),
                new_comment("user", "Hello", state="waits")]
        told, data = view(self.book.read()), self.book.read()
        self.assertIn("5 comments", "\n".join(self.rows()))
        rows = one_story(told, 2, comments=comments_of(data, 2), cols=100, shell=False, color=False)
        at = clock(data["stories"][1]["comments"][0]["at"], time.time())
        self.assertEqual(rows[rows.index("  Comments 5"):-2], [
            "  Comments 5", "", f"  Claude left this while it built “Windows light up one by one” · {at}", "    The clock is in `src/clock.js`.",
            "", f"  You {at}", "    Keep them small.", "", "    And slow.", "", f"    Claude answered · {clock(NOW, time.time())}", "      They are half as big now.",
            "", f"  Codex reviewed it and sent it back · {at}", "    1. They sail through the pier", "       ✓ Fixed. They go around it", "    2. No flags", "       – Not changed. Nobody asked for them", "    3. They are late",
            "", f"  You {at}", "    Hello", "    not read yet"])
        for cols in (40, 61, 100):
            for color in (False, True):
                with self.subTest(cols=cols, color=color):
                    self.assertLess(max(visible_len(row) for row in one_story(told, 2, comments=comments_of(data, 2), cols=cols, shell=False, color=color)), cols)
        self.assertNotIn("Comments", "\n".join(one_story(told, 1, comments=comments_of(data, 1), cols=100, shell=False, color=False)))
        self.book.update(2, status="done")
        self.assertIn("    nobody read it before the story was done", one_story(view(self.book.read()), 2, comments=comments_of(self.book.read(), 2), cols=100, shell=False, color=False))

    def test_one_in_ci_while_the_next_is_built(self) -> None:
        self.fill()
        self.book.update(3, status="doing", stage="")
        stages = ["Write", "Check", "Review", "CI", "Merge"]
        ahead = {"story": 2, "pull": 14, "done": 1, "of": 3, "back": ""}
        text = "\n".join(self.rows(doing=Doing(3, stages, "Write", "claude", [ahead])))
        self.assertIn("pull request 14\n       Write ─ Check ─ Review ─ CI runs ─ Merge\n       1 of 3 checks finished\n", text)
        self.assertIn("  ◈ 3  Stars over the bay\n       Claude writes ─ Check ─ Review ─ CI ─ Merge", text)
        text = "\n".join(self.rows(doing=Doing(3, stages, "Write", "claude", [{**ahead, "back": "CI does not pass: tests"}])))
        self.assertIn("       CI does not pass: tests. An agent goes back to it after the story that is built now\n", text)
        self.book.update(3, stage="later")
        self.assertIn("       It is built, and waits for its turn in CI\n", "\n".join(self.rows(doing=Doing(2, stages, "CI", ""))))

    def test_checks_that_run_in_a_copy_meanwhile(self) -> None:
        self.fill()
        self.book.update(2, stage="checks", pr=None)
        self.book.update(3, status="doing", stage="")

        def said(state: str, *, role: str = "review", ci: bool = False, **more: Any) -> str:
            live = {"phase": "turn", "role": role, "provider": "codex", "story": 3, "place": "copy", "ci": ci, "copies": [{"story": 2, "state": state}, {"story": 3, "state": "waiting"}],
                    "ahead": [{"story": 2, "pull": 0, "done": 0, "of": 0, "back": "", **more}]}  # fmt: skip
            return "\n".join(self.rows(doing=doing_now(live, {**self.book.read(), "deliver": "pr", "merge": "overseer"}, checks=True, review=True, push=True)))

        text = said("running")
        self.assertIn("       Write ─ Review ─ Checks run ─ Merge\n       Its checks run in a copy of the project\n", text)
        self.assertIn("  ◈ 3  Stars over the bay\n       Write ─ Codex reviews ─ Checks wait ─ Merge", text)  # both at the same time
        self.assertIn("       Codex writes ─ Review ─ Check ─ CI ─ Merge", said("running", role="implement", ci=True))
        there = {"phase": "turn", "role": "implement", "provider": "codex", "story": 3, "place": "copy", "ci": False, "copies": [{"story": 2, "state": "running", "on": "PC"}], "ahead": [{"story": 2, "pull": 0, "back": ""}]}
        self.assertIn("       Write ─ Review ─ Checks run on PC ─ Merge\n       Its checks run on PC\n", "\n".join(self.rows(doing=doing_now(there, {**self.book.read(), "deliver": "pr"}, checks=True, review=True, push=True))))
        first = {"phase": "verify", "story": 3, "place": "first", "ci": False, "copies": [{"story": 3, "state": "running"}]}  # the agents wait until it is known to work
        text = "\n".join(self.rows(doing=doing_now(first, {**self.book.read(), "deliver": "pr"}, checks=True, review=True, push=True)))
        self.assertIn("       Write ─ Checks run ─ Review ─ Merge", text)
        self.assertIn("       Its checks passed, and its pull request opens next\n", said("passed"))
        self.assertIn("       Write ─ Review ─ Checks failed ─ Merge\n       The checks do not pass. An agent goes back to it after the story that is built now\n", said("failed", back="The checks do not pass"))
        self.book.update(2, stage="ci", pr={"number": 14, "url": "https://x/14"})
        self.assertIn("       Write ─ Review ─ Check ─ Merging\n       It is about to be merged\n", said("passed", pull=14))  # there is no CI to wait for

    def test_two_in_ci_while_a_third_is_built(self) -> None:
        self.fill()
        self.book.update(3, status="doing", stage="ci", pr={"number": 15, "url": "https://x/15"})
        first = {"story": 2, "pull": 14, "done": 1, "of": 3, "back": "", "agent": True}
        second = {"story": 3, "pull": 15, "done": 3, "of": 3, "back": "", "agent": True}

        def said(*ahead: object, merge: str = "overseer") -> str:
            live = {"phase": "turn", "role": "implement", "provider": "claude", "story": 5, "ahead": list(ahead)}
            doing = doing_now(live, {**self.book.read(), "deliver": "pr", "merge": merge}, checks=True, review=True, push=True)
            return "\n".join(self.rows(doing=doing))

        text = said(first, second)
        self.assertIn("       1 of 3 checks finished\n", text)
        self.assertIn("       3 of 3 checks finished, and pull request 14 goes first\n", text)
        self.assertNotIn("goes first", said(first, second, merge="you"))
        self.assertNotIn("goes first", said(first, {**second, "done": 2}))
        self.assertIn("       “A” changed before it was merged. It goes to CI again after the story that is built now\n", said({**second, "back": "“A” changed before it was merged", "agent": False}))

    def test_what_is_shown_of_each(self) -> None:
        self.fill()
        doing = Doing(2, ["Write", "Check", "Review", "CI", "Merge"], "Review", "codex")
        text = "\n".join(self.rows(doing=doing))
        for said in (
            "  Stories   Epic 2: The bay at night · 1 of 6 done",
            "\n\n  On hold 3 · needs you\n  ! 4  The harbor bell   Which bell should ring?\n       /stories reply 4 <answer>",
            "GitHub asks for a second approval. Pull request 14 waits for you to merge it\n       https://github.com/ada/bay/pull/14",
            "  ! 6  A gull            Its branch waits for you to merge it\n       overseer/a-gull\n       /stories merged 6, once it is",
            "\n\n  Working 1\n  ◈ 2  Fishing boats come home at dusk   pull request 14\n       Write ─ Check ─ Codex reviews ─ CI ─ Merge",
            "\n\n  Planned 1 · waits for another story\n  ○ 3  Stars over the bay   after Fishing boats come home at dusk",
            "\n\n  Done 1\n  ✓ 1  Windows light up one by one   pull request 13 · merged ",
            "  Then comes Epic 3: The fair   /stories epics",
            "  1 idea from the agents: /stories ideas",
        ):
            self.assertIn(said, text)
        self.assertNotIn("To do", text)
        self.book.add("Mine")
        self.assertIn("\n\n  To do 1\n  ○ 8  Mine   next\n", "\n".join(self.rows()))
        self.assertIn("overseer stories reply 4 <answer>", "\n".join(self.rows(shell=True)))
        self.assertIn("It is not finished. The next run goes on with it", "\n".join(self.rows()))
        self.book.update(4, options=[{"text": "The bell of the ship", "media": ""}, {"text": "The bell of the church", "media": ""}], recommended=1)
        self.assertIn("Which bell should ring?\n       A  The bell of the ship (recommended)\n       B  The bell of the church\n       /stories reply 4 <A, B, or in words>", "\n".join(self.rows()))
        asks = [{"id": "ring", "title": "Is this the sound?", "context": "It is heard from the sea.", "media": "bell.mp3", "options": [{"id": "keep", "text": "Keep it"}, {"id": "no", "text": "Another one"}]}]
        self.book.update(4, questions=asks)
        under = "       keep  Keep it\n       no    Another one\n       It has pictures, clips or sounds. See them in the panel: overseer panel\n"
        self.assertIn(f"Is this the sound?\n{under}       /stories reply 4 <keep, no, or in words>", "\n".join(self.rows()))
        self.assertIn("  ! Is this the sound?\n    It is heard from the sea.\n    keep  Keep it", "\n".join(one_story(view(self.book.read()), 4, cols=100, shell=False, color=False)))
        narrow = "\n".join(self.rows(cols=48))
        self.assertIn("       keep  Keep it\n", narrow)
        self.assertIn("       It has pictures, clips or sounds. See\n       them in the panel: overseer panel\n", narrow)
        self.book.update(4, options=[{"text": "The bell of the ship that comes home last", "media": ""}, {"text": "None", "media": ""}], questions=[], why="Which of all the bells of the harbor should ring?")
        self.assertIn("       Which of all the bells of the harbor\n       should ring?\n       A  The bell of the ship that comes home\n          last", "\n".join(self.rows(cols=48)))
        self.book.update(4, decisions=["bell"], options=[], questions=[], why="Which bell should ring?")
        self.assertIn("Which bell should ring?\n       /decisions", "\n".join(self.rows(opened=["bell"])))

    def test_it_fits_in_every_terminal(self) -> None:
        self.fill()
        self.plan("A story with quite a long title that goes on and on for a while", "B", approved=False, asks="Is it a matter of taste, of money, or of both of them at the same time?")
        told = view(self.book.read())
        doing = Doing(2, ["Write", "Check", "Review", "CI", "Merge"], "Write", "antigravity")
        for cols in (40, 57, 80, 100, 160):
            for color in (True, False):
                rows = [*self.rows(cols=cols, doing=doing, color=color), *idea_rows(told, cols=cols, shell=True, color=color), *asks_row(told, [], cols=cols, color=color)]
                rows += [*epic_rows(told, cols=cols, shell=True, color=color), *one_epic(told, 2, epic_page(self.book.read(), told["epic"]), cols=cols, color=color)]
                rows += [usage(shell=shell, cols=cols) for shell in (True, False)]
                for row in "\n".join(rows).splitlines():
                    self.assertLessEqual(visible_len(row), cols, row)

    def test_a_plan_to_approve(self) -> None:
        self.plan("A lamp", "A bell", approved=False, asks="White or amber?")
        text = "\n".join(self.rows())
        for said in ("  2 stories to approve   planned by Codex from PLAN.md", "  1  A lamp\n     Done when A lamp is there\n     ! Needs you: White or amber?", "  2  A bell\n     Done when A bell is there\n     After 1", "/stories approve accepts them"):
            self.assertIn(said, text)
        self.book.ask_changes("Only the lamp")
        self.assertIn("Your changes go to the planner: Only the lamp", "\n".join(self.rows()))
        self.book.remove_epic(2)
        self.book.remove_epic(3)
        self.plan("A shop", approved=False, new=True)
        self.assertIn("1 story to approve   proposed by Codex\n", "\n".join(self.rows()))

    def test_nothing_yet(self) -> None:
        self.assertEqual(self.rows(), ["  Stories   none yet", "", "  /stories start divides the next epic and shows you the stories. /stories add puts one of yours in"])
        self.assertIn("overseer continue --stories divides", " ".join(row.strip() for row in self.rows(shell=True)))

    def test_the_epics(self) -> None:
        def shown(what: str, cols: int = 90) -> str:
            return "\n".join(show(self.book, what, opened=[], doing=None, cols=cols, shell=False, color=False) or [])

        self.assertIn("  Epics   none yet\n\n  The phases of the guide become epics with the first plan.", shown("epics"))
        self.plan("A lamp", "A bell")
        self.book.update(1, status="done", ended=NOW)
        self.book.add_epic("Boats", "They come home.")
        self.book.add("A boat", epic=4)
        self.book.add("Loose", epic=0)
        self.assertEqual(shown("epics"), "\n".join([
            "  Epics   1 of 4 done", "",
            "  ✓ 1  The pier",
            "  ◈ 2  The bay at night   1 of 2 done",
            "  ○ 3  Boats              next, 1 story so far, yours",
            "  ○ 4  The fair           will be written out", "",
            "  /stories epic <number> reads one, /stories epic add <title> adds one of yours",
        ]))
        self.assertEqual(shown("epic 3"), "\n".join([
            "  Epic 3: Boats   still to come · 1 story so far · yours", "", "  They come home.", "", "  Stories", "  ○ 3  A boat", "", "  An agent divides it into stories when its turn comes",
        ]))
        self.assertIn("being built now · 1 of 2 done · from the guide\n\n  Lamps and stars.\n\n  Stories\n  ○ 2  A bell\n  ✓ 1  A lamp", shown("EPIC 2"))
        self.assertIn("  Stands\n\n  In winter.", shown("epic 4"))
        self.book.edit_epic(next(e["id"] for e in self.book.read()["epics"] if e["title"] == "The bay at night"), title="The bay at night", about="Lamps and stars.", goal="People see at night.", done_when="The lamp shines\nThe bell rings")
        self.book.update(1, meets=["The lamp shines"])
        self.assertIn("from the guide\n\n  People see at night.\n\n  Lamps and stars.\n\n  Done when\n  ✓ The lamp shines\n  ○ The bell rings\n\n  Stories\n", shown("epic 2"))
        self.assertIn("There is no epic 5", shown("epic 5"))
        self.assertIn("  ○ 4  Loose    next, no epic\n", "\n".join(self.rows()))
        self.assertIn("A boat   in the list", shown("3"))
        self.book.update(2, status="waiting", why="Which?")
        self.assertIn("1 of 2 done, 1 needs you", shown("epics"))
        # The count is of the epic alone, and what is in another place says so
        self.book.update(4, status="done", ended=NOW)
        rows = "\n".join(self.rows())
        self.assertIn("Epic 2: The bay at night · 1 of 2 done\n", rows)
        self.assertRegex(rows, r"✓ 4  Loose +done [0-9:]+, no epic\n")
        self.book.update(4, status="waiting", why="Which?")
        self.assertIn("! 4  Loose    Which?  no epic\n", "\n".join(self.rows()))

    def test_which_step_a_story_is_at(self) -> None:
        self.plan("A")
        book = self.book.read()

        def at(live: Dict[str, Any], **changes: Any) -> Doing:
            return doing_now({"story": 1, **live}, {**book, **changes}, checks=True, review=True, push=True)

        self.assertEqual(at({"phase": "turn", "role": "implement", "provider": "codex"}), Doing(1, ["Write", "Check", "Review", "Push"], "Write", "codex"))
        self.assertEqual(at({"phase": "turn", "role": "re_review", "provider": "claude"}).stage, "Review")
        self.assertEqual(at({"phase": "verify", "provider": "codex"}, deliver="pr"), Doing(1, ["Write", "Check", "Review", "CI", "Merge"], "Check", ""))
        self.assertEqual(at({"phase": "ci"}, deliver="pr").stage, "CI")
        self.book.update(1, stage="merge")
        self.assertEqual(at({"phase": "waiting"}, stories=self.book.read()["stories"], deliver="pr").stage, "Merge")
        self.assertEqual(at({"phase": "waiting", "story": None}).story, None)
        self.assertEqual(doing_now({}, book, checks=False, review=False, push=False), Doing(None, ["Write"], "", ""))

    def test_what_waits_is_one_line(self) -> None:
        self.assertEqual(asks_row(view(self.book.read()), [], cols=100, color=False), [])
        self.plan("A", "B")
        self.book.update(1, status="waiting", why="Which?")
        self.assertEqual(asks_row(view(self.book.read()), [], cols=100, color=False), ["  ! A: Which?   /stories"])
        self.book.update(2, status="ready")
        self.assertEqual(asks_row(view(self.book.read()), [], cols=100, shell=True, color=False), ["  ! 2 stories need you   A: Which?   overseer stories"])


class TestCommands(BoardCase):
    def do(self, line: str, **how: Any) -> str:
        went, said = change(self.book, line, color=False, **how)
        self.assertEqual(went, said.startswith("  ✓"), said)
        return said

    def test_each_of_them(self) -> None:
        self.plan("A", "B", approved=False)
        self.assertEqual(self.do("change Only A"), "  ✓ The plan is made again with that  /stories start does it")
        self.assertEqual(self.do("approve", running=True), "  ✓ 2 stories are in the list now")
        self.assertEqual(self.do("ADD Mine", shell=True), "  ✓ Added “Mine”  overseer continue --stories builds it")
        self.assertEqual(self.do("remove 2"), "  ✓ “B” is out of the list")
        self.book.update(1, status="waiting", why="Which?")
        self.assertEqual(self.do("reply 1 The left one"), "  ✓ “A” goes on with your answer  /stories start does it")
        self.assertEqual(self.book.read()["stories"][1]["said"], "Which?\nAnswer: The left one")
        self.book.update(1, status="waiting", why="Which?")
        self.assertEqual(self.do("reply 1", running=True), "  ✓ “A” goes on")
        self.book.add_ideas([("Paint it", "It is grey.\nEven by day.", 0)], "claude", "Claude noticed it")
        self.assertEqual(self.do("take 4"), "  ✓ “Paint it” is at the end of the list")
        self.book.update(3, status="ready")
        self.assertEqual(self.do("merged 3"), "  ✓ “Mine” is done")
        self.do("deliver pr")
        self.assertEqual(self.do("merge overseer", running=True), "  ✓ Overseer merges a pull request once it passes  From the next run on")
        self.do("merge me")
        self.assertEqual(self.do("checks ci", running=True), "  ✓ The checks of a pull request run only in CI  From the next checks on")
        self.assertEqual(self.do("checks copy"), "  ✓ The checks of a pull request run in a copy of the project, and the agents go on meanwhile")
        self.assertIn("Usage: /stories checks <here|copy|ci>", self.do("checks nowhere"))
        for wrong in ("agents", "agents 4", "agents many"):
            self.assertIn("Usage: /stories agents <1|2|3>", self.do(wrong))
        self.assertIn("each a story of its own  It takes pull requests that Overseer merges", self.do("agents 2"))
        self.do("merge overseer")
        self.assertEqual((self.do("agents 3"), self.book.read()["agents"]), ("  ✓ Up to 3 agents build at the same time, each a story of its own  In a nonstop run", 3))
        self.assertEqual((self.do("agents 1"), self.book.read()["agents"]), ("  ✓ One agent builds after the other", 1))
        self.do("merge me")
        self.assertEqual(self.do("epic add Boats | They come home."), "  ✓ Added: “Boats” is epic 3 now  /stories epics")
        self.assertEqual(self.do("epic down 3"), "  ✓ Moved: “Boats” is epic 4 now  /stories epics")
        self.assertEqual(self.do("epic UP 4", shell=True), "  ✓ Moved: “Boats” is epic 3 now  overseer stories epics")
        self.assertEqual(self.do("move 1 3"), "  ✓ “A” is in “Boats” now")
        self.assertEqual(self.do("move 1 0"), "  ✓ “A” is in no epic now")
        self.assertEqual(self.do("epic write 3"), "  ✓ An agent writes “Boats” out before the next story  /stories epics")
        self.assertIn("next, yours, will be written out", "\n".join(show(self.book, "epics", opened=[], doing=None, cols=90, shell=False, color=False) or []))
        self.assertIn("“The fair”", self.do("epic write ALL"))
        self.assertEqual(self.do("epic remove 3"), "  ✓ Taken out: “Boats”  /stories epics")
        self.assertEqual({k: self.book.read()[k] for k in ("deliver", "merge")}, {"deliver": "pr", "merge": "you"})

    def test_the_computers_for_the_checks(self) -> None:
        fake_ssh(self.root)
        path = mock.patch.dict(os.environ, {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)
        here = this_computer()
        listed = lambda line="computer": change(self.book, line, color=False)[1]  # noqa: E731
        self.assertEqual(listed(), f"  The checks run on {here}, and no other computer is added  /stories computer add <name> <address> adds one")
        self.assertIn("Usage: /stories computer add <name> <address>", self.do("computer add pc"))
        self.assertIn("There is no computer with the name PC", self.do("computer PC"))
        self.assertEqual(self.do("computer add The PC ana@pc"), "  ✓ The PC answers, and is added  /stories computer The PC has the checks run there")
        self.assertEqual(self.do("computer the pc"), "  ✓ The checks run on The PC  That is for checks in a copy: /stories checks copy")
        self.assertEqual((self.book.read()["on"], listed()), ("The PC", "  Computers for the checks\n    The PC   ana@pc · the checks run there  /stories computer add <name> <address> adds one"))
        self.assertEqual(self.do("computer hours the pc 08:00-20:00"), "  ✓ No checks go to The PC 08:00-20:00, Monday to Friday")
        self.assertIn("the checks run there · left alone 08:00-20:00, Monday to Friday", listed())
        self.assertEqual(self.do("computer hours the pc off"), "  ✓ Checks go to The PC at any time")
        self.assertIn("The hours are two different times, such as 08:00-20:00", self.do("computer hours the pc late"))
        self.assertIn("There is no computer with the name", self.do("computer hours moon 08:00-20:00"))
        self.do("checks copy")
        self.assertEqual(self.do("computer HERE", running=True), f"  ✓ The checks run on {here} from now on")
        self.assertEqual(self.do(f"computer {here}"), f"  ✓ The checks run on {here}")
        self.assertEqual(self.book.read()["on"], "")
        self.assertEqual(self.do("computer remove the pc"), "  ✓ the pc is off the list")
        self.assertIn("There is no computer with the name the pc", self.do("computer remove the pc"))
        (self.root / "away").touch()
        self.assertIn("PC is not added: it does not answer", self.do("computer add PC pc"))

    def test_a_comment(self) -> None:
        self.plan("A", "B")
        self.assertEqual(self.do("comment 1 Keep it\n\nsmall"), "  ✓ Your comment is on “A”  /stories start has an agent read it")
        self.assertEqual(self.do("comment 1 And quiet", running=True), "  ✓ Your comment is on “A”")
        self.book.update(1, status="done", ended=NOW)
        self.book.update(1, status="waiting", why="Which bell?", options=["Bronze", "Iron"])
        self.assertEqual(self.do("comment 1 A small one", running=True), "  ✓ Your comment is on “A”  It still waits for your answer: /stories reply 1 <answer>")
        self.book.update(1, status="done", options=[])
        self.assertEqual(self.do("comment 1 It is great", shell=True), "  ✓ Your comment is on “A”  It is done, so this only stays there. overseer stories add <story> has something changed")
        self.assertEqual([(one["text"], one["state"]) for one in self.book.read()["stories"][0]["comments"]], [("Keep it\n\nsmall", "waits"), ("And quiet", "waits"), ("A small one", "waits"), ("It is great", "read")])

    def test_what_is_wrong_is_said(self) -> None:
        for line, said in (
            ("comment 1", "Usage: /stories comment <number> <text>"), ("comment it", "Usage: /stories comment <number> <text>"), ("comment 9 Hello", "There is no story 9"),
            ("reply", "Usage: /stories reply <number> [answer]"), ("remove A", "Usage: /stories remove <number>"), ("add", "Usage: /stories add <story>"), ("deliver", "Usage: /stories deliver <main|pr>"),
            ("deliver ftp", "Usage: /stories deliver <main|pr>"), ("explode 1", "There is no `/stories explode`"), ("remove 9", "There is no story 9"), ("approve", "No story waits for your approval"),
            ("epic", "Usage: /stories epic <number>"), ("epic write", "Usage: /stories epic write <number>"), ("epic write it", "Usage: /stories epic write <number>"), ("epic up", "Usage: /stories epic up <number>"), ("epic add", "Usage: /stories epic add <title>"), ("epic remove 9", "There is no epic 9"), ("move 1", "Usage: /stories move <number> <epic>"),
        ):
            with self.subTest(line=line):
                self.assertIn(said, self.do(line))

    def test_what_only_shows_something(self) -> None:
        def shown(argument: str) -> Optional[List[str]]:
            return show(self.book, argument, opened=[], doing=None, cols=100, shell=False, color=False)

        self.assertIn("left no idea", (shown("ideas") or [""])[0])
        self.assertIsNone(shown("ideas are good"))
        self.book.add_ideas([("Paint it", "It is grey.\nEven by day.", 0)], "claude", "Claude noticed it")
        self.assertEqual(shown("ideas"), ["  + Paint it", "    It is grey.", "    Even by day.", "    Claude noticed it", "    /stories take 1, or /stories remove 1"])
        self.assertEqual(shown("1"), ["  Paint it   an idea, not in the list yet", "", "  It is grey.", "  Even by day.", "", "  Claude noticed it"])
        story = self.book.add("Mend the pier")
        self.book.add_ideas([("Oil it", "", story["id"]), ("Wax it", "", story["id"]), ("Dye it", "", story["id"])], "claude", "Claude noticed it")
        self.assertEqual((shown("ideas") or [])[-3:], ["    Claude noticed it", "    It belongs to 2, “Mend the pier”", "    /stories take 5, /stories take 5 0 for a story of its own, or /stories remove 5"])
        for typed, wanted in (("take 3", "It is a task of “Mend the pier” now"), ("take 4 0", "“Wax it” is at the end of the list"), ("take 5 x", "Usage: /stories take <number> [story]")):
            self.assertIn(wanted, change(self.book, typed, color=False)[1])
        self.assertIn("Tasks", " ".join(shown("2") or []))
        self.assertIn("  ○ Oil it", shown("2") or [])
        self.book.update(2, status="doing")
        self.assertIn("Story 2 has begun already, so this is one of its own", change(self.book, "take 5", color=False)[1])
        self.assertIsNone(shown("add help"))
        text = " ".join("\n".join(shown("help") or []).split())
        for form, what in FORMS:
            self.assertIn(f"/stories {form}".rstrip(), text)
            self.assertIn(what, text)
        self.assertNotIn("nonstop", usage(shell=True, cols=100))


class TestWhereTheyAreTyped(BoardCase):
    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root / "h" if (self.root / "h").mkdir() is None else self.root, implement_then_approve)
        self.book = StoryBook(self.h.repo)

    def test_at_the_prompt(self) -> None:
        with mock.patch.object(Overseer, "run_autonomous_loop") as ran:
            run_repl(self.h.ov, ["/stories add Ring the bell", "/stories", "/stories start", "/stories nonstop"])
        said = self.h.out.getvalue()
        self.assertIn("Added “Ring the bell”", said)
        self.assertIn("○ 1  Ring the bell", said)
        self.assertEqual([c.kwargs["always"] for c in ran.call_args_list], [False, True])
        self.assertTrue(all(c.kwargs["stories"] for c in ran.call_args_list))
        self.assertEqual((self.book.read()["way"], self.h.calls), ("stories", []))

    def test_while_a_run_goes_on(self) -> None:
        self.h.ov.handle_live_line("/stories start")
        self.assertIn("A run is going on already", self.h.out.getvalue())
        self.h.ov._wake.clear()
        self.h.ov.handle_live_line("/stories add Ring the bell")
        self.assertTrue(self.h.ov._wake.is_set())
        self.assertIn("Added “Ring the bell”", self.h.notices())
        self.assertNotIn("/stories start", self.h.notices().split("Added")[1])

    def test_the_story_that_this_run_builds(self) -> None:
        self.plan("Light the pier")
        self.h.ov._always = False  # a run goes on in this process
        self.book.update(1, status="doing")
        with self.h.ov.store.acquire_lock():
            self.h.ov.live.start()
            self.h.ov.live.tell(phase="turn", role="implement", provider="codex", story=1)
            self.h.ov.handle_live_line("/stories")
        self.assertIn("Codex writes ─", self.h.notices())

    def test_stories_that_wait_are_told_when_the_user_comes_back(self) -> None:
        self.plan("A", approved=False)
        self.assertEqual([row.split("   ")[0] for row in self.h.ov._waits(color=False)], ["  ! A story to approve"])


class TestShell(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.loops: List[Dict[str, Any]] = []

    def run_(self, *argv: str) -> Any:
        def loop(_ov: Overseer, *_goal: str, **how: Any) -> List[Any]:
            self.loops.append(how)
            return []

        with mock.patch.object(Overseer, "run_autonomous_loop", loop):
            return self.sb.run_cli(list(argv))

    def told(self) -> Dict[str, Any]:
        code, out, err = self.run_("--json", "stories")
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_stories(self) -> None:
        self.assertEqual(self.run_("stories", "add", "Ring", "the", "bell")[0], 0)
        self.assertEqual([s["title"] for s in self.told()["stories"]], ["Ring the bell"])
        code, out, _ = self.run_("stories")
        self.assertEqual((code, "○ 1  Ring the bell" in out), (0, True), out)
        code, out, _ = self.run_("stories", "remove", "9")
        self.assertEqual((code, "There is no story 9" in out), (1, True), out)
        code, _, err = self.run_("stories", "nonstop")
        self.assertEqual((code, "overseer continue --stories --always" in err), (2, True), err)

    def test_continue_with_stories(self) -> None:
        self.run_("continue", "--stories", "--always", "--deliver", "pr", "--merge", "overseer", "--agents", "2")
        self.assertEqual((self.loops[-1]["stories"], self.loops[-1]["always"], self.loops[-1]["max_steps"]), (True, True, None))
        told = self.told()
        self.assertEqual((told["way"], told["deliver"], told["merge"], told["agents"]), ("stories", "pr", "overseer", 2))
        self.run_("continue")
        self.assertFalse(self.loops[-1]["stories"])
        ran = len(self.loops)
        for wrong in (["--deliver", "pr"], ["--agents", "2"], ["--stories", "--agents", "4"], ["--stories", "a goal"], ["--stories", "--max-steps", "2"], ["--stories", "--deliver", "ftp"]):
            self.assertEqual(self.run_("continue", *wrong)[0], 2, wrong)
        self.assertEqual(len(self.loops), ran)


if __name__ == "__main__":
    unittest.main()
