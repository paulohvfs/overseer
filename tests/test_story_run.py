"""The run that goes story by story: what it builds, where each story goes, and what it does with one that needs the user."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import tempfile
import threading
import unittest
from typing import Callable, Dict, List, Optional, Tuple
from unittest import mock

from overseer import live, story_loop
from overseer.decisions import DecisionStore
from overseer.forge import Check, ForgeError, Place, Pull
from overseer.media import Gallery
from overseer.stories import StoryBook, pass_on, questions_of

from .helpers import REVIEW_ROLES, Harness, ProviderResult, git, reply, reply_approved, reply_rejected, wait_for as wait_for_, write_codex_quota



def wait_for(condition: Callable[[], bool]) -> bool:
    return wait_for_(condition, 60.0)  # some of these are several rounds of a whole loop


PASSED = (Check("tests", "passed"),)
FAILED = (Check("tests", "failed", "https://github.com/a/b/actions/runs/7/job/8"),)


def a_plan(*titles: str, epic: str = "The bay at night", new: bool = False, asks: Optional[Dict[str, str]] = None, after: Optional[Dict[str, List[int]]] = None, later: Optional[List[str]] = None) -> str:
    stories = [{"title": t, "done_when": f"{t.lower()} can be seen", "after": (after or {}).get(t, []), "asks": (asks or {}).get(t, "")} for t in titles]
    epics = [{"title": "The pier", "done": True}, *({"title": title, "about": f"About {title.lower()}.", "done": False} for title in later or [])]
    return f"It is about the lights.\n\n```json\n{json.dumps({'epic': {'title': epic}, 'epics': epics, 'new_plan': new, 'stories': stories})}\n```\n"


def epics_in_full(*titles: str, phases: Any = ()) -> str:
    return "Here.\n\n```json\n" + json.dumps({"epics": [{"title": t, "goal": f"{t} is there.", "about": f"## What there will be\n\nAll of {t.lower()}.", "done_when": [f"{t} can be seen"]} for t in titles], "phases": list(phases)}) + "\n```\n"


def in_the_guide(plan: str) -> str:
    """The epic that this plan is about, as an agent finds it in the guide."""
    said = json.loads(plan.partition("```json\n")[2].partition("\n```")[0] or "{}")
    return epics_in_full(*([said["epic"]["title"]] if said.get("epic") and not said["new_plan"] else []), phases=said.get("epics", []))


NOTHING = '```json\n{"stories": [], "nothing": "All of it is there"}\n```'


def title_in(prompt: str) -> str:
    return re.findall(r"nothing beyond it: \*\*(.+?)\*\*", prompt)[-1]


class FakeGitHub:
    """GitHub as far as the stories need it, in front of the bare `origin` of the test."""

    def __init__(self, origin: pathlib.Path) -> None:
        self.origin = origin
        self.account = "ada"
        self.pulls: Dict[int, Dict[str, object]] = {}
        self.checks: Callable[[int, str], object] = lambda _n, _sha: PASSED
        self.refuses = ""
        self.out_of_minutes = ""
        self.dropped: List[str] = []
        self.conflicts: Callable[[], bool] = lambda: False

    def connect(self) -> "FakeGitHub":
        return self

    def open(self, *, branch: str, base: str, title: str, body: str) -> Pull:
        number = next((n for n, p in self.pulls.items() if p["branch"] == branch), len(self.pulls) + 1)
        self.pulls.setdefault(number, {"branch": branch, "base": base, "title": title, "body": body, "state": "OPEN", "merged": ""})
        return Pull(number, f"https://github.com/a/b/pull/{number}")

    def look(self, number: int) -> Pull:
        pull = self.pulls[number]
        head = git(self.origin, "rev-parse", f"refs/heads/{pull['branch']}", check=False)
        return Pull(number, f"https://github.com/a/b/pull/{number}", str(pull["state"]), head, str(pull["merged"]), self.checks(number, head), self.conflicts())  # type: ignore[arg-type]

    def not_started(self, _check: Check) -> str:
        return self.out_of_minutes

    def log_of(self, check: Check) -> str:
        return "AssertionError: the lamp is off" if check.url else ""

    def merge(self, number: int, sha: str) -> None:
        if self.refuses:
            raise ForgeError(self.refuses)
        pull = self.pulls[number]
        ref = f"refs/heads/{pull['base']}"
        made = subprocess.run(
            ["git", "-C", str(self.origin), "-c", "user.name=GitHub", "-c", "user.email=noreply@github.com", "commit-tree", f"{sha}^{{tree}}", "-p", ref, "-m", str(pull["title"])],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        git(self.origin, "update-ref", ref, made)
        pull.update(state="MERGED", merged=made)

    def drop_branch(self, branch: str) -> None:
        self.dropped.append(branch)
        git(self.origin, "update-ref", "-d", f"refs/heads/{branch}")


class StoryCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        state = mock.patch.dict("os.environ", {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.writes: List[str] = []  # what the agent says that writes epics out, instead of a text for each
        self.asked_to_write: List[str] = []
        self.answers: Dict[str, List[str]] = {}  # by title: what the turns that build it say, instead of being done
        self.verdicts: List[str] = []
        self.h = Harness(self.root, self.turn)
        (self.h.repo / "PLAN.md").write_text("# The bay\n\n- [x] The pier\n- [ ] The bay at night\n", encoding="utf-8")
        git(self.h.repo, "add", "PLAN.md")
        git(self.h.repo, "commit", "-qm", "docs: the plan")
        git(self.h.repo, "push", "-q", "origin", "main")
        self.book = StoryBook(self.h.repo)
        self.github = FakeGitHub(self.h.origin)
        for name, value in (("GitHub", lambda _place, _root: self.github), ("place_of", lambda _url: Place("github.com", "a/b")), ("MAX_CI_FIXES", 1), ("CI_LOOK_SECONDS", 0.01), ("NO_CI_SECONDS", 0.05), ("CI_STARTS_SECONDS", 0.05), ("MERGE_LOOK_SECONDS", 0.05)):
            patched = mock.patch.object(story_loop, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        tick = mock.patch("overseer.orchestrator.WAIT_TICK_SECONDS", 0.02)
        tick.start()
        self.addCleanup(tick.stop)

    def turn(self, h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
        if role == "plan" and "### The epics to write" in prompt:
            self.asked_to_write.append(prompt)
            titles = re.findall(r"(?m)^\*\*(.+?)\*\*", prompt.partition("### The epics to write")[2].partition("### What each one says")[0])
            return reply(provider, role, out, self.writes.pop(0) if self.writes else epics_in_full(*titles) if titles else in_the_guide(self.plans[0] if self.plans else NOTHING))
        if role == "plan":
            return reply(provider, role, out, self.plans.pop(0) if self.plans else NOTHING)
        if role in REVIEW_ROLES:
            return reply_rejected(provider, role, out) if self.verdicts and self.verdicts.pop(0) == "REJECTED" else reply_approved(provider, role, out)
        if "Current instruction" in prompt and "nothing beyond it" not in prompt:  # a fix
            (h.repo / "fix.txt").write_text(f"{len(h.calls)}\n", encoding="utf-8")
            return reply(provider, role, out, "Suggested commit: fix: it\n")
        title = title_in(prompt)
        said = self.answers.get(title) or []
        if said and said[0].startswith("only:"):
            return reply(provider, role, out, said.pop(0)[5:])
        name = title.lower().replace(" ", "-") + ".txt"
        (h.repo / name).write_text(f"{len(h.calls)}\n", encoding="utf-8")
        return reply(provider, role, out, f"Suggested commit: feat: {title.lower()}\n{said.pop(0) if said else 'OVERSEER_NEXT: DONE'}\n")

    def go(self, *, always: bool = False) -> None:
        self.h.ov.run_autonomous_loop(always=always, stories=True, draw_header=False)

    def in_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.go, kwargs={"always": True}, daemon=True)
        thread.start()

        def end() -> None:
            self.h.ov.handle_live_line("/stop")
            thread.join(30)
            self.assertFalse(thread.is_alive())

        self.addCleanup(end)
        return thread

    def status(self) -> Dict[str, str]:
        return {s["title"]: s["status"] for s in self.book.read()["stories"]}

    def phase(self) -> object:
        return (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("phase")

    def divided(self) -> List[str]:
        """What the planners were asked."""
        return [text for _p, role, text in self.h.prompts if role == "plan" and "### The epics to write" not in text]

    def built(self) -> List[str]:
        return [title_in(text) for _p, role, text in self.h.prompts if role.startswith("implement") and "nothing beyond it" in text]


class TestStoryRun(StoryCase):
    def test_one_story_is_built_after_the_plan_was_approved(self) -> None:
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "proposed", "Ring the bell": "proposed"})
        self.assertEqual([role for _p, role in self.h.calls], ["plan", "plan"])  # the epic is written out, and then divided
        self.assertIn("**The bay at night**\n\nThe bay at night is there.\n\n## What there will be\n\nAll of the bay at night.", self.divided()[0])
        self.go()  # it does not plan again, nor begin without the user
        self.assertEqual(len(self.h.calls), 2)
        self.assertIn("2 stories wait for your approval", self.h.notices())

        self.book.approve()
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "todo"})
        self.assertEqual(self.built(), ["Light the pier"])
        self.assertIn("light-the-pier.txt", self.h.origin_files())
        story = self.book.read()["stories"][0]
        self.assertEqual((story["built_by"], story["reviewed_by"], story["sha"]), (["codex"], ["antigravity"], self.h.head()))

    def test_nonstop_builds_all_of_them_and_goes_on_with_the_next_epic(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell", later=["The winter fair"]), a_plan("Build a stage")]
        self.go(always=True)
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Build a stage"])
        self.assertEqual(set(self.status().values()), {"done"})
        self.assertEqual([(e["title"], e["state"]) for e in self.book.read()["epics"]], [("The pier", "done"), ("The bay at night", "done"), ("The winter fair", "now")])
        for said in ("The next epic is planned", "“The winter fair” is divided into stories", "1 story for “The winter fair”", "“Ring the bell” is done. That makes 2 of 2 in “The bay at night”"):
            self.assertIn(said, self.h.notices())
        self.assertIn("Nothing is left to plan: All of it is there", self.h.notices())
        planned = self.divided()
        self.assertIn("**The winter fair**\n\nAbout the winter fair.", self.asked_to_write[1])
        self.assertIn("**The winter fair**\n\nThe winter fair is there.\n\n## What there will be\n\nAll of the winter fair.", planned[1])
        self.assertEqual(len(self.asked_to_write), 3)  # the next one of the guide, the one after it, and that nothing is left
        self.assertIn("- The bay at night (the one before this)", planned[1])
        self.assertIn("- Ring the bell", planned[1])
        self.assertNotIn("This run is nonstop", self.h.prompts[2][2])  # the rule of a loop without stories would have it take other work

    def test_epics_are_written_out_long_before_their_turn(self) -> None:
        self.plans = [a_plan("Light the pier", later=["The winter fair", "The lighthouse"]), a_plan("Build a stage")]
        turn = self.turn

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "implement":
                self.assertEqual([e["title"] for e in self.book.read()["epics"] if not e["written"]], ["The pier"])  # which is done
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(asks)
        self.go()
        self.book.approve()
        self.go()
        self.assertEqual(self.built(), ["Light the pier"])
        said = {e["title"]: (e["written"], e["about"]) for e in self.book.read()["epics"]}
        self.assertEqual(said["The lighthouse"], (True, "## What there will be\n\nAll of the lighthouse."))
        self.assertEqual((self.book.read()["write"], self.book.read()["writing"]), ([], []))
        self.assertIn("“The winter fair” and “The lighthouse” are written out in full", self.h.notices())
        self.assertIn("2 epics written out by Codex", self.h.notices())

    def test_a_run_goes_on_when_an_epic_cannot_be_written_out(self) -> None:
        self.writes = ["No JSON here", "Still none"]
        self.book.add_epic("The bridge")
        self.plans = [a_plan("Paint the bridge")]
        self.go()
        self.assertEqual(self.status(), {"Paint the bridge": "proposed"})
        self.assertFalse(self.h.ov.loop_failed)
        self.assertIn("Your last answer could not be used: it has no JSON block", self.asked_to_write[1])
        self.assertIn("“The bridge” could not be written out in full: it has no JSON block", self.h.notices())
        self.assertEqual((len(self.asked_to_write), self.book.read()["writing"]), (2, []))

    def test_a_new_plan_waits_for_the_user_and_the_run_goes_on_with_the_approval(self) -> None:
        self.plans = [a_plan("Sell postcards", epic="A shop", new=True)]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Sell postcards": "proposed"} and self.phase() == "waiting"), self.h.notices())
        self.book.approve()
        self.assertTrue(wait_for(lambda: self.status() == {"Sell postcards": "done"}), self.h.notices())

    def test_an_epic_of_the_user_is_built_without_a_guide_and_without_asking(self) -> None:
        (self.h.repo / "PLAN.md").unlink()
        self.book.add_epic("The night market", "Ten stands with lamps.")
        self.book.add("Hang a lamp", epic=1)
        self.plans = [a_plan("Build a stand")]
        self.go(always=True)
        self.assertEqual(self.built(), ["Hang a lamp", "Build a stand"])
        asked = next(text for _p, role, text in self.h.prompts if role == "plan")
        self.assertIn("**The night market** (the user wrote it, so what it says is what they want)\n\nTen stands with lamps.", asked)
        self.assertIn("- Hang a lamp (part of the epic “The night market”)", asked)
        self.assertIn("> Ten stands with lamps.", next(text for _p, role, text in self.h.prompts if role == "implement"))

    def test_an_epic_that_is_there_already_is_passed_over(self) -> None:
        self.book.add_epic("The night market")
        self.book.add_epic("The bridge")
        self.plans = [NOTHING, a_plan("Paint the bridge")]
        self.go()
        self.assertIn("“The night market” needs no more stories: All of it is there", self.h.notices())
        self.assertEqual(self.status(), {"Paint the bridge": "proposed"})
        self.assertEqual([(e["title"], e["state"]) for e in self.book.read()["epics"]], [("The pier", "done"), ("The night market", "done"), ("The bridge", "now")])

    def test_a_plan_is_made_again_when_the_user_changes_the_epics_meanwhile(self) -> None:
        self.book.add_epic("The bridge")
        self.plans = [a_plan("Paint the bridge"), a_plan("Sell a card")]
        turn = self.turn

        def changes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "plan" and len(self.plans) == 2 and "### The epics to write" not in prompt:
                self.book.add_epic("The shop", after=0)
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(changes)
        self.go()
        self.assertIn("You changed the epics meanwhile, so this plan is made again", self.h.notices())
        self.assertEqual(self.status(), {"Sell a card": "proposed"})
        self.assertEqual([(e["title"], e["state"]) for e in self.book.read()["epics"]], [("The pier", "done"), ("The shop", "now"), ("The bridge", "later")])

    def test_nobody_guesses_what_to_build(self) -> None:
        (self.h.repo / "PLAN.md").write_text("\n")
        self.go()
        self.assertTrue(self.h.ov.loop_failed)
        self.assertEqual((self.h.prompts, self.book.read()["stories"]), ([], []))
        self.assertIn("nothing says yet what to build here. Write it down in a guide such as `PLAN.md`, or add an epic", self.h.notices())

    def test_a_plan_without_a_guide_waits_too(self) -> None:
        (self.h.repo / "PLAN.md").unlink()
        self.book.update(self.book.add("Paint the pier")["id"], status="done")
        self.in_background()
        self.assertTrue(wait_for(lambda: self.phase() == "waiting"), self.h.notices())
        self.assertEqual(self.status(), {"Paint the pier": "done", "Light the pier": "proposed", "Ring the bell": "proposed"})
        self.assertIn("/stories approve starts them", self.h.notices())

    def test_an_answer_that_comes_while_an_agent_plans_is_not_missed(self) -> None:
        self.plans = [a_plan("Light the pier", asks={"Light the pier": "White or amber?"})]
        turn = self.turn

        def replies(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "plan" and not self.plans and self.status()["Light the pier"] == "waiting":
                self.book.reply(1, "Amber")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(replies)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done"}), self.h.notices())

    def test_nothing_is_planned_again_until_more_is_done(self) -> None:
        self.plans = [a_plan("Light the pier", asks={"Light the pier": "White or amber?"})]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.phase() == "waiting"), self.h.notices())
        self.book.edit(1, title="Light the pier", about="Like the ferry", done_when="it is lit")
        before = self.h.notices().count("and nothing else can go on")
        self.assertTrue(wait_for(lambda: self.h.notices().count("and nothing else can go on") > before), self.h.notices())
        self.assertEqual((len(self.divided()), len(self.asked_to_write), len(self.h.calls)), (2, 2, 4))

    def test_a_plan_is_changed_as_the_user_asks(self) -> None:
        self.plans.append(a_plan("Light the pier", "Ring the bell", "Paint the boats"))
        self.go()
        self.book.ask_changes("Paint the boats too")
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "proposed", "Ring the bell": "proposed", "Paint the boats": "proposed"})
        asked = self.h.prompts[-1][2]
        self.assertIn("Paint the boats too", asked)
        self.assertIn('"title": "Ring the bell"', asked)
        self.assertEqual([e["title"] for e in self.book.read()["epics"]], ["The pier", "The bay at night"])
        self.assertEqual(self.book.read()["changes"], "")

    def test_a_plan_that_cannot_be_read_is_asked_for_once_more(self) -> None:
        self.plans = ["No JSON here", a_plan("Light the pier")]
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "proposed"})
        self.assertIn("Your last answer could not be used: it has no JSON block", self.divided()[1])
        self.plans = ["No", "Still no"]
        self.book.remove(1)
        self.go()
        self.assertTrue(self.h.ov.loop_failed)
        self.assertIn("The plan could not be used", self.h.notices())

    def test_a_story_of_the_user_goes_first_and_the_agent_says_when_it_is_done(self) -> None:
        self.go()
        self.book.approve()
        self.book.add("Feed the gulls\nOnly in the morning")
        self.answers["Feed the gulls"] = ["OVERSEER_DONE_WHEN: they eat at eight\nOVERSEER_IDEA: Let the gulls sleep at night\nOVERSEER_NEXT: DONE"]
        self.go()
        self.assertEqual(self.built(), ["Feed the gulls"])
        prompt = self.h.prompts[2][2]
        self.assertIn("Only in the morning", prompt)
        self.assertIn("OVERSEER_DONE_WHEN", prompt)
        waiting = [f"#{s['id']} “{s['title']}”" for s in self.book.read()["stories"] if s["status"] == "todo"]
        for asked in (prompt, self.h.review_prompts()[0]):  # so that a detail of one of them becomes a task of it
            self.assertIn(f"The stories that nobody has begun: {', '.join(waiting)}.", asked)
        self.assertIn("It is done when they eat at eight", self.h.review_prompts()[0])
        story = next(s for s in self.book.read()["stories"] if s["title"] == "Feed the gulls")
        self.assertEqual((story["status"], story["done_when"]), ("done", "they eat at eight"))
        self.assertEqual([(s["title"], s["by"]) for s in self.book.read()["stories"] if s["status"] == "idea"], [("Let the gulls sleep at night", "codex")])

    def test_a_story_that_asks_is_set_aside_until_the_answer(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.answers["Light the pier"] = ["only:OVERSEER_NEXT: PAUSE_FOR_USER: White or amber?"]
        store = DecisionStore(self.h.repo)
        ask = self.turn

        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "implement" and title_in(prompt) == "Light the pier" and self.answers["Light the pier"]:
                store.items_path.parent.mkdir(parents=True, exist_ok=True)
                store.items_path.write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}]}]), encoding="utf-8")
            return ask(h, provider, role, prompt, out)

        self.h.new_overseer(turn)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"} and self.phase() == "waiting"), self.h.notices())
        story = self.book.read()["stories"][0]
        self.assertEqual((story["why"], story["decisions"]), ("White or amber?", ["beam"]))
        store.answer("beam", "white", "")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())

    def test_unfinished_work_on_the_branch_itself_is_not_left_for_another_story(self) -> None:
        self.go()
        self.book.approve()
        self.verdicts = ["REJECTED"] * 3
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "doing", "Ring the bell": "todo"})
        self.assertTrue(self.h.ov.loop_failed)
        self.go()  # it goes on with it
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "todo"})

    def test_stories_need_commits(self) -> None:
        self.h.new_overseer(self.turn, auto_commit=False)
        self.go()
        self.assertIn("No story was begun: each one is built in commits", self.h.notices())
        self.assertEqual(self.h.calls, [])

    def test_nobody_has_quota_for_the_plan(self) -> None:
        write_codex_quota(self.h.home, 99.0, 10.0)
        self.h.agy = (99.0, 10.0)
        self.go()
        self.assertTrue(self.h.ov.loop_failed)
        self.assertEqual((self.h.calls, self.status()), ([], {}))


class TestPullRequests(StoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.book.choose(deliver="pr", merge="overseer")

    def branches(self) -> List[str]:
        return git(self.h.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()

    def test_overseer_merges_each_one_when_ci_passes(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        (self.h.repo / "notes-of-the-user.txt").write_text("mine\n", encoding="utf-8")
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual([(p["branch"], p["state"]) for p in self.github.pulls.values()], [("overseer/light-the-pier", "MERGED"), ("overseer/ring-the-bell", "MERGED")])
        self.assertIn("Built by Codex, reviewed by Antigravity", str(self.github.pulls[1]["body"]))
        self.assertIn("Done when light the pier can be seen", str(self.github.pulls[1]["body"]))
        self.assertEqual((self.branches(), self.h.origin_ref()), (["main"], self.h.head()))
        self.assertEqual(git(self.h.repo, "log", "--format=%s", "-2").splitlines(), ["Ring the bell", "Light the pier"])
        self.assertEqual((self.h.repo / "notes-of-the-user.txt").read_text(encoding="utf-8"), "mine\n")
        self.assertNotIn("notes-of-the-user.txt", self.h.origin_files())
        self.assertEqual(self.github.dropped, ["overseer/light-the-pier", "overseer/ring-the-bell"])
        self.assertTrue(self.h.ov.config.auto_push)

    def test_a_run_that_is_stopped_says_where_the_checkout_is(self) -> None:
        self.go()
        self.book.approve()
        turn = self.turn

        def stops(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            done = turn(h, provider, role, prompt, out)
            h.ov.handle_live_line("/stop")
            return done

        self.h.new_overseer(stops)
        self.go()
        self.assertEqual((self.status()["Light the pier"], git(self.h.repo, "branch", "--show-current")), ("doing", "overseer/light-the-pier"))
        self.assertIn("The checkout stays on overseer/light-the-pier, because “Light the pier” is not finished", self.h.notices())
        self.h.new_overseer(lambda _h, provider, role, _prompt, out: reply(provider, role, out, "OVERSEER_NEXT: DONE\n"))
        self.h.ov.run_autonomous_loop("Something else", draw_header=False)
        self.assertIn("This goes into overseer/light-the-pier, the branch of the story “Light the pier”", self.h.notices())
        self.h.new_overseer(self.turn)
        self.go()
        self.assertEqual((self.status()["Light the pier"], self.branches()), ("done", ["main"]))

    def test_a_failed_check_goes_back_to_an_agent(self) -> None:
        self.plans = [a_plan("Light the pier")]
        seen: List[str] = []

        def checks(_n: int, sha: str) -> object:
            seen.append(sha)
            return FAILED if sha == seen[0] else PASSED

        self.github.checks = checks
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())
        self.assertIn("AssertionError: the lamp is off", self.h.prompts[4][2])
        self.assertEqual(len(self.github.pulls), 1)

    def test_a_check_that_github_did_not_run_goes_to_no_agent(self) -> None:
        self.go()
        self.book.approve()
        self.github.checks = lambda _n, _sha: FAILED
        self.github.out_of_minutes = "The spending limit is reached"
        self.go()
        story = self.book.read()["stories"][0]
        self.assertEqual((story["status"], story["why"]), ("waiting", "GitHub did not run CI (tests): The spending limit is reached"))
        self.assertEqual([role for _p, role in self.h.calls].count("implement"), 1)
        self.assertEqual(self.branches(), ["main", "overseer/light-the-pier"])

    def test_a_check_that_keeps_failing_sets_the_story_aside_on_its_branch(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.github.checks = lambda n, _sha: FAILED if n == 1 else PASSED
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"}), self.h.notices())
        story = self.book.read()["stories"][0]
        self.assertIn("CI still fails after 1 fix", story["why"])
        self.assertNotIn("light-the-pier.txt", self.h.origin_files())
        self.assertIn("overseer/light-the-pier", self.branches())

        self.github.checks = lambda _n, _sha: PASSED
        self.book.reply(story["id"], "The runner had no lamp. It has one now")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertIn("The runner had no lamp", self.h.prompts[-3][2] + self.h.prompts[-2][2] + self.h.prompts[-1][2])

    def test_work_that_was_sent_back_waits_on_its_branch_and_is_finished_later(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.answers["Light the pier"] = ["OVERSEER_NEXT: PAUSE_FOR_USER: White or amber?"]  # with a file it changed
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"}), self.h.notices())
        self.assertNotIn("light-the-pier.txt", self.h.origin_files())
        self.assertIn("light-the-pier.txt", git(self.h.repo, "ls-tree", "--name-only", "overseer/light-the-pier").splitlines())
        self.assertFalse((self.h.repo / "light-the-pier.txt").exists())
        self.book.reply(1, "Amber")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertIn("light-the-pier.txt", self.h.origin_files())

    def asks_with_a_picture(self, decisions_dir: str, rounds: int = 1) -> DecisionStore:
        """The first story draws a beam and asks about it, as often as `rounds` says, before it is built."""
        store, turn, left = DecisionStore(self.h.repo, decisions_dir=decisions_dir), self.turn, [rounds]

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and title_in(prompt) == "Light the pier":
                left[0] -= 1
                asked = [{"id": "beam", "title": "Which beam?", "media": [{"file": "art/beam.png", "label": "Tonight"}], "options": [{"id": "white", "text": "White"}, {"id": "amber", "text": "Amber"}]}]
                store.items_path.parent.mkdir(parents=True, exist_ok=True)
                store.items_path.write_text(json.dumps(asked if left[0] >= 0 else []), encoding="utf-8")
                if left[0] >= 0:
                    (h.repo / "art").mkdir(exist_ok=True)
                    (h.repo / "art" / "beam.png").write_bytes(b"PNG beam")
                    return reply(provider, role, out, "OVERSEER_NEXT: PAUSE_FOR_USER: Waits for approval in beam")
            return turn(h, provider, role, prompt, out)

        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.h.new_overseer(asks, decisions_dir=decisions_dir)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"} and self.phase() == "waiting"), self.h.notices())
        return store

    def test_a_question_that_is_only_on_the_branch_of_a_story_stays_with_it(self) -> None:
        store = self.asks_with_a_picture("asks", rounds=2)
        self.assertEqual((git(self.h.repo, "branch", "--show-current"), store.open_and_answered()[0], (self.h.repo / "art").exists()), ("main", [], False))
        for answer, times in (("Brighter, please", 1), ("amber", 2)):  # it asks again as it was, after the first
            with self.subTest(answer=answer):
                self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "waiting" and self.phase() == "waiting"), self.h.notices())
                self.assertEqual(self.built().count("Light the pier"), times)  # it is not built again without an answer
                story = self.book.read()["stories"][0]
                [asked] = questions_of(story)
                self.assertEqual((asked["title"], asked["media"], story["decisions"]), ("Which beam?", True, []))
                place = self.book.shown_by(1, asked["question"])
                assert place is not None
                shown = Gallery.kept(place).groups[0]["pieces"][0]["versions"][0]
                self.assertEqual((shown["label"], pathlib.Path(shown["image"]).read_bytes()), ("Tonight", b"PNG beam"))
                self.book.reply(1, answer)
                self.assertFalse(place.exists())
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        prompt = [text for _p, role, text in self.h.prompts if role.startswith("implement") and title_in(text) == "Light the pier"][-1]
        self.assertIn("Which beam? (decision `beam`)\nAnswer: Brighter, please\n\nWhich beam? (decision `beam`)\nAnswer: Amber (`amber`)", prompt)
        self.assertIn("take it out of the open ones", prompt)

    def test_an_answer_that_comes_during_the_turn_goes_to_the_story_that_asked(self) -> None:
        turn = self.turn
        for number, (folder, ids) in enumerate((("asks", ["beam"]), ("", ["beam"]), ("asks", ["beam", "rope"]))):
            with self.subTest(folder=folder, ids=ids):
                store, title, left = DecisionStore(self.h.repo, decisions_dir=folder), f"Light pier {number}", [True]

                def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
                    if role.startswith("implement") and title_in(prompt) == title:
                        asked = [{"id": name, "title": f"Which {name}?", "options": [{"id": "white", "text": "White"}]} for name in ids]
                        store.items_path.parent.mkdir(parents=True, exist_ok=True)
                        store.items_path.write_text(json.dumps(asked if left[0] else []), encoding="utf-8")
                        if left[0]:
                            left[0] = False
                            store.answer("beam", "white", "")  # the user, while the agent still works
                            return reply(provider, role, out, "OVERSEER_NEXT: PAUSE_FOR_USER: Waits for approval in `beam`")
                    return turn(h, provider, role, prompt, out)

                self.plans = []
                self.book.add(title)
                self.h.prompts.clear()
                self.h.new_overseer(asks, decisions_dir=folder)
                self.go()
                story = next(s for s in self.book.read()["stories"] if s["title"] == title)
                self.assertIn("Which beam? (decision `beam`)\nAnswer: White (`white`)", story["said"], self.h.notices())
                if len(ids) > 1:  # it waits for the other one alone
                    self.assertEqual((story["status"], [q["title"] for q in questions_of(story)]), ("waiting", ["Which rope?"]), self.h.notices())
                    continue
                self.assertEqual(story["status"], "done", self.h.notices())
                self.assertNotIn("needs you", self.h.notices())
                self.assertIn("- `beam` — Which beam?: user chose `white`", self.h.prompts[1][2])
                self.assertEqual([s["title"] for s in self.book.read()["stories"] if s["title"].startswith("Which")], [])  # no story is made of it

    def test_a_story_waits_for_the_decision_that_its_reason_names(self) -> None:
        store = DecisionStore(self.h.repo)
        store.items_path.parent.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text(json.dumps([{"id": n, "title": f"Which {n}?", "options": [{"id": "white", "text": "White"}]} for n in ("beam", "beam-low")]), encoding="utf-8")
        self.book.add("Light the pier")
        self.answers["Light the pier"] = ["only:OVERSEER_NEXT: PAUSE_FOR_USER: It builds on `beam-low`, which is open"]
        self.go()
        [story] = self.book.read()["stories"]
        self.assertEqual((story["status"], story["decisions"]), ("waiting", ["beam-low"]), self.h.notices())
        store.answer("beam-low", "white", "")
        self.assertEqual([s["title"] for s in pass_on(store, "beam-low")], ["Light the pier"])
        [story] = self.book.read()["stories"]
        self.assertEqual((story["status"], story["said"]), ("todo", "Which beam-low? (decision `beam-low`)\nAnswer: White (`white`)"))
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())

    def test_a_question_outside_of_git_keeps_the_picture_that_is_on_the_branch(self) -> None:
        store = self.asks_with_a_picture("")
        story, [asked] = self.book.read()["stories"][0], store.open_and_answered()[0]
        self.assertEqual((story["decisions"], story["questions"], (self.h.repo / "art").exists()), (["beam"], [], False))
        places = list((live.project_dir(self.h.repo) / "questions").iterdir())  # type: ignore[operator]
        self.assertEqual([Gallery.kept(place).told()["gone"] for place in places], [[]])
        store.answer(asked["id"], "white", "")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertFalse(places[0].exists())

    def test_what_the_user_decides_is_built_as_stories_of_their_own(self) -> None:
        store, turn, asked = DecisionStore(self.h.repo, decisions_dir="asks"), self.turn, [{"id": n, "title": f"Shall the {n} move?", "options": [{"id": "do", "text": "Yes"}]} for n in ("lamp", "rope")]

        def leaves(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement"):
                left = asked if title_in(prompt) == "Light the pier" else [item for item in store.load_items() if f"(decision `{item['id']}`)" not in prompt]
                store.items_path.parent.mkdir(parents=True, exist_ok=True)
                store.items_path.write_text(json.dumps(left), encoding="utf-8")
            return turn(h, provider, role, prompt, out)

        self.plans = [a_plan("Light the pier")]
        self.h.new_overseer(leaves, decisions_dir="asks")
        self.go(always=True)
        self.assertEqual((self.status(), [i["id"] for i in store.open_and_answered()[0]]), ({"Light the pier": "done"}, ["lamp", "rope"]), self.h.notices())
        store.answer("lamp", "do", "")
        store.answer("rope", "do", "Slowly")
        self.h.prompts.clear()
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Shall the lamp move? Yes": "done", "Shall the rope move? Yes": "done"}, self.h.notices())
        self.assertEqual({s["epic"] for s in self.book.read()["stories"]}, {self.book.read()["stories"][0]["epic"]})
        [lamp, rope] = [text for _p, role, text in self.h.prompts if role.startswith("implement")]
        self.assertIn("### Newly answered decisions (apply now and clear from `decisions.json`):\n- `lamp` — Shall the lamp move?: user chose `do`\n### Answered decisions of other stories (leave them as they are, in the work and in the files): `rope`", lamp)
        self.assertIn("- `rope` — Shall the rope move?: user chose `do` (note: Slowly)", rope)
        for text in [text for _p, role, text in self.h.prompts if role == "plan"]:
            self.assertNotIn("apply now", text)
        self.assertEqual(store.load_items(), [])

    def signs(self, resolves: bool = True) -> None:
        """Each story writes its name at the top of the same list. The first one asks something first."""
        turn, asked = self.turn, []

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement"):
                names, title = h.repo / "names.txt", title_in(prompt)
                before = names.read_text(encoding="utf-8") if names.exists() else ""
                if resolves:
                    before = re.sub(r"(?m)^(<{7}|={7}|>{7}).*\n", "", before)
                names.write_text((f"{title}\n" if title not in before else "") + before, encoding="utf-8")
                if title == "Light the pier" and not asked:
                    asked.append(title)
                    return reply(provider, role, out, "OVERSEER_NEXT: PAUSE_FOR_USER: White or amber?")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(writes)
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"} and self.phase() == "waiting"), self.h.notices())
        self.h.prompts.clear()
        self.book.reply(1, "Amber")

    def test_a_branch_that_waited_gets_what_was_merged_meanwhile(self) -> None:
        self.signs()
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertIn("overseer/light-the-pier has what was merged into main since. Both changed names.txt", self.h.notices())
        [built] = [text for _p, role, text in self.h.prompts if role.startswith("implement")]
        self.assertIn("still have the conflict markers of git: `names.txt`", built)
        self.assertEqual(git(self.h.repo, "show", "origin/main:names.txt").splitlines(), ["Light the pier", "Ring the bell"])
        self.assertIn("ring-the-bell.txt", self.h.origin_files())
        [review] = self.h.review_prompts()  # it has the work of this story, and not what others did
        others = git(self.h.repo, "log", "--format=%H", "--grep=^Ring the bell$", "origin/main")
        self.assertIn(f"Review the commits `{others}..", review)

    def test_a_conflict_that_nobody_resolved_goes_to_the_user(self) -> None:
        self.signs(resolves=False)
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "waiting" and self.phase() == "waiting"), self.h.notices())
        self.assertEqual(self.book.read()["stories"][0]["why"], "It still has conflicts with main in names.txt")
        self.assertEqual(len(self.github.pulls), 1)  # only that of the other one

    def test_a_conflict_that_github_sees_goes_back_to_an_agent(self) -> None:
        self.plans = [a_plan("Light the pier")]
        came: List[str] = []

        def conflicts() -> bool:
            if not came:  # somebody pushes to main while CI runs
                tree = git(self.h.repo, "rev-parse", "origin/main^{tree}")
                blob = subprocess.run(["git", "-C", str(self.h.repo), "hash-object", "-w", "--stdin"], input="other\n", capture_output=True, text=True, check=True).stdout.strip()
                listing = git(self.h.repo, "ls-tree", tree) + f"\n100644 blob {blob}\tlight-the-pier.txt\n"
                made = subprocess.run(["git", "-C", str(self.h.repo), "mktree"], input=listing, capture_output=True, text=True, check=True).stdout.strip()
                came.append(git(self.h.repo, "commit-tree", made, "-p", "origin/main", "-m", "Other work"))
                git(self.h.repo, "push", "-q", "origin", f"{came[0]}:refs/heads/main")
                return True
            return git(self.h.repo, "merge-base", "--is-ancestor", came[0], "origin/overseer/light-the-pier", check=False) != ""

        self.github.conflicts = conflicts
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())
        self.assertIn("The pull request has a conflict with main. It goes back to an agent", self.h.notices())
        self.assertIn("still have the conflict markers of git: `light-the-pier.txt`", [text for _p, role, text in self.h.prompts if role.startswith("implement")][1])
        self.assertIn(came[0], git(self.h.repo, "log", "--format=%H", "origin/main"))

    def test_the_user_merges(self) -> None:
        self.book.choose(merge="you")
        self.plans = [a_plan("Light the pier", "Ring the bell", "Paint the lamp", after={"Paint the lamp": [1]})]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "ready", "Ring the bell": "ready", "Paint the lamp": "todo"} and self.waits()), self.h.notices())
        self.assertNotIn("light-the-pier.txt", git(self.h.origin, "ls-tree", "--name-only", "overseer/ring-the-bell").splitlines())  # not one on top of the other
        self.assertEqual(self.h.head(), self.h.origin_ref())
        self.github.merge(1, git(self.h.origin, "rev-parse", "overseer/light-the-pier"))
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done", "Ring the bell": "ready", "Paint the lamp": "ready"}), self.h.notices())
        self.github.pulls[2]["state"] = "CLOSED"
        self.assertTrue(wait_for(lambda: self.status()["Ring the bell"] == "dropped"), self.h.notices())

    def waits(self) -> bool:
        return (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("cause") == "merge"

    def test_github_may_refuse_the_merge(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.github.refuses = "Pull request 1 was not merged: the base branch policy prohibits the merge"
        self.go()
        self.book.approve()
        self.go()
        story = self.book.read()["stories"][0]
        self.assertEqual((story["status"], story["why"]), ("ready", self.github.refuses))
        self.assertEqual(self.h.ov.current_branch(), "main")

    def test_without_the_cli_of_github_the_user_opens_them(self) -> None:
        self.plans = [a_plan("Light the pier")]
        with mock.patch.object(self.github, "connect", side_effect=ForgeError("the GitHub CLI is not installed")):
            self.go()
            self.assertIn("No story was begun: Overseer cannot merge there, because the GitHub CLI is not installed", self.h.notices())
            self.assertEqual(self.h.calls, [])
            self.book.choose(merge="you")
            self.go()
            self.book.approve()
            self.go()
            story = self.book.read()["stories"][0]
            self.assertEqual((story["status"], story["pr"]), ("ready", {"number": 0, "url": ""}))
            self.assertTrue(self.h.origin_ref("overseer/light-the-pier"))
            git(self.h.origin, "update-ref", "refs/heads/main", "refs/heads/overseer/light-the-pier")
            self.go()
            self.assertEqual(self.status()["Light the pier"], "done", self.h.notices())

    def test_ci_that_does_not_start_merges_nothing(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.github.checks = lambda _n, _sha: ()
        folder = self.h.repo / ".github" / "workflows"
        folder.mkdir(parents=True)
        (folder / "ci.yml").write_text("on: [pull_request]\n", encoding="utf-8")
        git(self.h.repo, "add", ".github")
        git(self.h.repo, "commit", "-qm", "ci")
        git(self.h.repo, "push", "-q", "origin", "main")
        self.go()
        self.book.approve()
        self.go()
        self.assertIn("CI did not start on pull request 1", self.book.read()["stories"][0]["why"])

    def test_ci_that_came_to_the_base_after_the_story_began_counts_too(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.go()
        self.book.approve()
        looked: List[int] = []

        def checks(number: int, _sha: str) -> Tuple[Check, ...]:
            looked.append(number)
            return ()

        self.github.checks = checks
        with tempfile.TemporaryDirectory() as folder:
            other = pathlib.Path(folder) / "other"
            git(self.h.repo, "clone", "-q", str(self.h.origin), str(other))
            (other / ".github" / "workflows").mkdir(parents=True)
            (other / ".github" / "workflows" / "ci.yml").write_text("on:\n  pull_request:\n", encoding="utf-8")
            git(other, "add", ".github")
            git(other, "-c", "user.name=Ada", "-c", "user.email=ada@example.com", "commit", "-qm", "ci")
            opened = self.github.open

            def open_later(**what: str) -> Pull:
                git(other, "push", "-q", "origin", "HEAD:main")
                return opened(**what)

            with mock.patch.object(self.github, "open", open_later):
                self.go()
        self.assertFalse((self.h.repo / ".github").exists())
        self.assertTrue(looked)
        self.assertIn("CI did not start on pull request 1", self.book.read()["stories"][0]["why"], self.h.notices())

    def test_without_ci_the_checks_here_count(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.github.checks = lambda _n, _sha: ()
        self.go()
        self.book.approve()
        self.go()
        self.assertEqual(self.status()["Light the pier"], "done", self.h.notices())

    def test_commits_that_were_not_pushed_do_not_go_into_a_pull_request(self) -> None:
        self.go()
        self.book.approve()
        (self.h.repo / "mine.txt").write_text("x\n", encoding="utf-8")
        git(self.h.repo, "add", "mine.txt")
        git(self.h.repo, "commit", "-qm", "mine")
        self.go()
        self.assertIn("main has 1 commit that is not on origin", self.h.notices())
        self.assertEqual(self.github.pulls, {})
        self.assertEqual(self.h.ov.current_branch(), "main")

    def test_a_run_that_ended_while_ci_ran_goes_on_from_there(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.github.checks = lambda _n, _sha: (Check("tests", "running"),)
        self.go()
        self.book.approve()
        thread = threading.Thread(target=self.go, daemon=True)
        thread.start()
        self.assertTrue(wait_for(lambda: self.book.read()["stories"][0]["stage"] == "ci" and (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("phase") == "ci"), self.h.notices())
        self.h.ov.handle_live_line("/stop")
        thread.join(15)
        turns = len(self.h.calls)
        self.assertEqual(self.status()["Light the pier"], "doing")
        self.github.checks = lambda _n, _sha: PASSED
        self.go()
        self.assertEqual((self.status()["Light the pier"], len(self.h.calls)), ("done", turns), self.h.notices())


if __name__ == "__main__":
    unittest.main()
