"""The run that goes story by story: what it builds, where each story goes, and what it does with one that needs the user."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import tempfile
import threading
import unittest
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from unittest import mock

from overseer import live, pull_watch, story_loop
from overseer.decisions import DecisionStore
from overseer.forge import Check, ForgeError, Place, Pull
from overseer.media import Gallery
from overseer.stories import StoryBook, pass_on, questions_of
from overseer.team import Team, save_team

from .helpers import REVIEW_ROLES, Harness, ProviderResult, git, install_hook, reply, reply_approved, reply_rejected, result, wait_for as wait_for_, write_claude_quota, write_codex_quota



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
        self.as_merge_commit = False  # and not one commit for each pull request
        self.shows_late = False  # the branch does not have it at once
        self.hidden: Tuple[str, ...] = ()
        self.stacks = True
        self.needs_checks = False  # by the rules of the repository, on the last commit
        self.ran: Set[str] = set()  # the commits that CI began with: not with those that had a conflict when they were pushed
        self.pushed: Set[str] = set()
        self.slow = 0  # how many looks it takes to see that a pull request has no conflict any more
        self.merged_heads: List[str] = []
        self.withdrawn: List[int] = []

    def connect(self) -> "FakeGitHub":
        return self

    def open(self, *, branch: str, base: str, title: str, body: str) -> Pull:
        number = next((n for n, p in self.pulls.items() if p["branch"] == branch and p["state"] == "OPEN"), len(self.pulls) + 1)
        self.pulls.setdefault(number, {"branch": branch, "base": base, "title": title, "body": body, "state": "OPEN", "merged": ""})
        self.begin(self.pulls[number], git(self.origin, "rev-parse", f"refs/heads/{branch}", check=False))
        return Pull(number, f"https://github.com/a/b/pull/{number}")

    def begin(self, pull: Dict[str, object], head: str) -> bool:
        """CI begins with that commit, unless there is a conflict."""
        clash = bool(head and pull["state"] == "OPEN" and self.clash(pull, head))
        if not clash and head not in self.pushed:
            self.ran.add(head)
        self.pushed.add(head)
        return clash

    def look(self, number: int) -> Pull:
        pull = self.pulls[number]
        head = git(self.origin, "rev-parse", f"refs/heads/{pull['branch']}", check=False)
        clash = self.begin(pull, head) or (pull["state"] == "OPEN" and self.still(pull))
        checks = self.checks(number, head) if head in self.ran else ()
        return Pull(number, f"https://github.com/a/b/pull/{number}", str(pull["state"]), head, str(pull["merged"]), checks, self.conflicts() or clash)  # type: ignore[arg-type]

    def still(self, pull: Dict[str, object]) -> bool:
        left = pull.get("stale")
        pull["stale"] = left - 1 if isinstance(left, int) and left else 0
        return bool(left)

    def clash(self, pull: Dict[str, object], sha: str) -> bool:
        return subprocess.run(["git", "-C", str(self.origin), "merge-tree", "--write-tree", f"refs/heads/{pull['base']}", sha], capture_output=True, check=False).returncode != 0

    def not_started(self, _check: Check) -> str:
        return self.out_of_minutes

    def log_of(self, check: Check) -> str:
        return "AssertionError: the lamp is off" if check.url else ""

    def merge(self, number: int, sha: str, said: Optional[Tuple[str, str]] = None) -> None:
        if self.refuses:
            raise ForgeError(self.refuses)
        pull = self.pulls[number]
        ref = f"refs/heads/{pull['base']}"
        if self.clash(pull, sha) or pull.get("stale") or sha != git(self.origin, "rev-parse", f"refs/heads/{pull['branch']}"):
            raise ForgeError(f"Pull request {number} was not merged: it is not mergeable")
        self.merged_heads.append(sha)
        tree = git(self.origin, "merge-tree", "--write-tree", ref, sha).splitlines()[0]
        made = subprocess.run(
            ["git", "-C", str(self.origin), "-c", "user.name=GitHub", "-c", "user.email=noreply@github.com", "commit-tree", tree, "-p", ref, *(["-p", sha] if self.as_merge_commit else []), "-m", "\n\n".join(said) if said else str(pull["title"])],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.hidden = ("update-ref", ref, made)
        if not self.shows_late:
            git(self.origin, *self.hidden)
        pull.update(state="MERGED", merged=made)

    def rest_on(self, number: int, branch: str, sha: str, *, under: str, merged: str) -> str:
        if self.as_merge_commit or self.needs_checks:
            return ""
        kept, new, tree = (git(self.origin, "rev-parse", f"{commit}^{{tree}}") for commit in (under, merged, sha))
        if kept != new:
            return ""
        made = git(self.origin, "-c", "user.name=GitHub", "-c", "user.email=noreply@github.com", "commit-tree", tree, "-p", sha, "-p", merged, "-m", "Bring them together [skip ci]")
        git(self.origin, "update-ref", f"refs/heads/{branch}", made, sha)
        self.pulls[number]["stale"] = self.slow
        self.ran.add(made)
        return made

    def withdraw(self, number: int, branch: str, _why: str) -> None:
        self.withdrawn.append(number)
        self.pulls[number].update(state="CLOSED")
        git(self.origin, "update-ref", "-d", f"refs/heads/{branch}")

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
        for module, name, value in (
            (story_loop, "GitHub", lambda _place, _root: self.github), (story_loop, "place_of", lambda _url: Place("github.com", "a/b")), (story_loop, "MAX_CI_FIXES", 1), (story_loop, "MERGE_LOOK_SECONDS", 0.05), (story_loop, "MERGED_LOOK_SECONDS", 0.01),
            (pull_watch, "CI_LOOK_SECONDS", 0.01), (pull_watch, "NO_CI_SECONDS", 0.05), (pull_watch, "CI_STARTS_SECONDS", 0.05),
        ):
            patched = mock.patch.object(module, name, value)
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
        if role == "mediate":
            return reply(provider, role, out, '```json\n{"choice": "go_on", "why": "Each fix misses the lamp.", "how": "Light the lamp."}\n```\n')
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

    def test_a_story_does_not_go_back_to_an_agent_whose_review_of_it_was_late(self) -> None:
        turn, asked = self.turn, []
        write_claude_quota(self.h.home, 70.0, 82.0)  # it has less left than the other, so it is asked after that one

        def slow(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                asked.append((provider, "At " in prompt.partition("## The time that you have")[2]))
                if provider == "antigravity":
                    return result(provider, role, out, status="TIMEOUT", code=124, reason="it took too long")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(slow)
        self.go()
        self.book.approve()
        self.go()
        self.assertEqual((asked, self.book.read()["stories"][0]["late"]), ([("antigravity", True), ("claude", True)], ["antigravity"]), self.h.notices())
        self.book.update(2, late=["antigravity"])  # as it is when the run begins again in the middle of the story
        self.h.new_overseer(slow)
        self.go()
        self.assertEqual((asked[2:], set(self.status().values())), ([("claude", True)], {"done"}), self.h.notices())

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
        self.assertIn(" Hang a lamp (part of the epic “The night market”)", asked)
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

    def test_who_fixes_a_story_may_ask_too(self) -> None:
        self.book.choose(deliver="pr", merge="overseer")
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        store, turn, sent_back, fixes = DecisionStore(self.h.repo), self.turn, [], []

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES and not sent_back:
                sent_back.append(prompt)
                return reply_rejected(provider, role, out)
            if "did not approve your commit" in prompt:
                fixes.append(prompt)
                (h.repo / "half.txt").write_text("the lamp\n", encoding="utf-8")
                store.items_path.parent.mkdir(parents=True, exist_ok=True)
                store.items_path.write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}]}]), encoding="utf-8")
                return reply(provider, role, out, "The story says white and the review amber.\nOVERSEER_NEXT: PAUSE_FOR_USER: White or amber?")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(asks)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"} and self.phase() == "waiting"), self.h.notices())
        self.assertIn("OVERSEER_NEXT: PAUSE_FOR_USER: <reason>", fixes[0])
        self.assertIn("decisions.json", fixes[0].split("### When it needs a choice of the user")[1])
        self.assertIn("What moves is decided from a clip", fixes[0])
        self.assertNotIn("is not built before the user approved a draft of it", fixes[0])  # it only mends what is there
        self.assertEqual(self.book.read()["stories"][0]["why"], "White or amber?")
        self.assertNotIn("half.txt", self.h.origin_files())
        store.answer("beam", "white", "")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertIn("half.txt", self.h.origin_files())  # what it had fixed before it asked is not lost
        self.assertNotIn("The fix was not finished", self.h.notices())

    def test_a_story_with_nothing_new_is_not_built_again(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.answers["Light the pier"] = ["only:OVERSEER_NEXT: PAUSE_FOR_USER: Choose in `beam` first"] * 9
        store, turn = DecisionStore(self.h.repo), self.turn

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "implement":
                store.items_path.parent.mkdir(parents=True, exist_ok=True)
                store.items_path.write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}]}]), encoding="utf-8")
            return turn(h, provider, role, prompt, out)

        def rests(times: int, *, built: int) -> Dict[str, Any]:
            self.assertTrue(wait_for(lambda: self.h.notices().count("nothing else can go on. Next try at") == times and self.phase() == "waiting"), self.h.notices())
            self.assertEqual((self.status(), len(self.built())), ({"Light the pier": "waiting"}, built), self.h.notices())
            return self.book.read()["stories"][0]

        self.h.new_overseer(asks)
        self.in_background()
        self.assertEqual(rests(1, built=1)["decisions"], ["beam"])
        store.items_path.write_text("[]", encoding="utf-8")  # somebody took it out, and nobody answered
        self.h.ov.handle_live_line("/resume")
        self.assertEqual(rests(2, built=2)["decisions"], ["beam"])
        store.items_path.write_text("{", encoding="utf-8")  # or nobody can read it now
        self.h.ov.handle_live_line("/resume")
        self.assertEqual([[o["id"] for o in q["options"]] for q in questions_of(rests(3, built=2))], [["white"]])  # with its choices
        self.book.update(1, status="todo", why="", questions=[])  # whatever else puts it back
        self.assertEqual(rests(4, built=2)["why"], "Choose in `beam` first")
        self.answers["Light the pier"] = []
        self.book.reply(1, "white")
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done"}), self.h.notices())
        self.assertEqual((len(self.built()), self.book.read()["stories"][0]["stop"]), (3, None))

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

    def checked(self) -> pathlib.Path:
        """A file with one line for each time that the checks ran here."""
        ran = self.h.repo.parent / "checks.log"
        self.h.new_overseer(self.turn, verify_command=f"echo ran >> {ran}")
        return ran

    def test_the_checks_may_run_only_in_ci(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.book.choose(checks="ci")
        ran = self.checked()
        with mock.patch.object(story_loop.StoryLoop, "_has_ci", lambda *_: True):
            self.go(always=True)
        self.assertEqual((self.status(), ran.exists()), ({"Light the pier": "done"}, False), self.h.notices())
        self.assertIn("The checks run only in CI, as you chose", self.h.notices())
        self.assertNotIn("passed before this was opened", str(self.github.pulls[1]["body"]))

    def test_without_ci_they_run_here_whatever_was_chosen(self) -> None:
        self.plans = [a_plan("Light the pier")]
        self.book.choose(checks="ci")
        ran = self.checked()
        self.go(always=True)
        self.assertTrue(ran.exists(), self.h.notices())
        self.assertIn("The checks run here all the same, because this repository has no CI for pull requests", self.h.notices())
        self.assertIn("passed before this was opened", str(self.github.pulls[1]["body"]))

    def test_the_place_of_the_checks_can_change_while_it_runs(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.book.choose(checks="ci")
        ran = self.checked()
        opened = self.github.open

        def opens(**what: str) -> object:
            self.book.choose(checks="here")
            return opened(**what)

        self.github.open = opens  # type: ignore[method-assign,assignment]
        with mock.patch.object(story_loop.StoryLoop, "_has_ci", lambda *_: True):
            self.go(always=True)
        self.assertEqual((set(self.status().values()), ran.read_text(encoding="utf-8")), ({"done"}, "ran\n"), self.h.notices())
        self.assertIn("The checks run here again, before the review", self.h.notices())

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

    def waits_with_a_file(self) -> str:
        """The first story waits for the user, with a file on its branch. Returns what is in that."""
        self.plans = [a_plan("Light the pier")]
        self.answers["Light the pier"] = ["OVERSEER_NEXT: PAUSE_FOR_USER: White or amber?"]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting"} and self.phase() == "waiting"), self.h.notices())
        return git(self.h.repo, "show", "overseer/light-the-pier:light-the-pier.txt") + "\n"

    def test_a_file_that_the_branch_has_just_like_that_does_not_end_the_run(self) -> None:
        there = self.waits_with_a_file()
        (self.h.repo / "light-the-pier.txt").write_text(there, encoding="utf-8")  # such as a tool that writes from a copy of the project
        self.book.reply(1, "Amber")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertNotIn("The branch was not changed", self.h.notices())
        self.assertFalse(self.h.ov.loop_failed)

    def test_a_file_of_the_user_that_the_branch_has_too_sets_only_that_story_aside(self) -> None:
        self.waits_with_a_file()
        mine = self.h.repo / "light-the-pier.txt"
        mine.write_text("mine\n", encoding="utf-8")
        self.book.reply(1, "Amber")
        why = "light-the-pier.txt in the folder of the project is not committed, and the branch of the story has another version of it. Commit it or move it away, then try again"
        self.assertTrue(wait_for(lambda: self.book.read()["stories"][0]["why"] == why), self.h.notices())
        self.book.add("Ring the bell", "It rings")
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"}), self.h.notices())
        self.assertEqual((mine.read_text(encoding="utf-8"), git(self.h.repo, "status", "--porcelain", "light-the-pier.txt")), ("mine\n", "?? light-the-pier.txt"))
        self.assertNotIn("The run stops", self.h.notices())

        mine.unlink()
        self.book.reply(1, "")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())

    def test_a_file_that_was_merged_just_like_that_does_not_keep_the_base_behind(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        there = "overseer/light-the-pier:light-the-pier.txt"
        install_hook(self.h.repo, "post-checkout", f'if [ "$(git branch --show-current)" = main ] && git cat-file -e {there} 2> /dev/null; then git show {there} > light-the-pier.txt; fi')
        self.go(always=True)
        self.assertEqual((self.status(), self.h.ov.loop_failed), ({"Light the pier": "done", "Ring the bell": "done"}, False), self.h.notices())
        self.assertEqual((self.h.head(), git(self.h.repo, "status", "--porcelain")), (self.h.origin_ref(), ""))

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

    def test_answers_that_are_only_recorded_go_together(self) -> None:
        store = DecisionStore(self.h.repo)
        asked = [{"id": name, "title": f"The {name}", "options": [{"id": "ok", "text": "All is well"}, {"id": "more", "text": "Something is missing"}]} for name in ("pier", "bell", "lamp", "rope")]
        store.items_path.parent.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text(json.dumps(asked), encoding="utf-8")
        git(self.h.repo, "add", "-A")
        git(self.h.repo, "commit", "-qm", "docs: what is open")
        git(self.h.repo, "push", "-q", "origin", "main")
        for name, option in (("pier", "ok"), ("bell", "ok"), ("lamp", "more"), ("rope", "ok")):
            store.answer(name, option)
        self.plans = []
        self.book.choose(deliver="pr", merge="overseer")
        self.verdicts = ["REJECTED"]
        self.answers = {"The pier: All is well": ["OVERSEER_WITH: #2, #4, #77\nOVERSEER_NEXT: DONE"]}
        self.go()
        self.go()
        first, bell, lamp, rope = ({s["title"].partition(":")[0]: s for s in self.book.read()["stories"]}[f"The {name}"] for name in ("pier", "bell", "lamp", "rope"))
        self.assertEqual([s["status"] for s in (first, bell, lamp, rope)], ["done"] * 4, self.h.notices())
        self.assertEqual((len(self.github.pulls), bell["pr"], rope["pr"], lamp["pr"]["number"]), (2, first["pr"], first["pr"], 2))
        self.assertEqual((bell["sha"], bell["built_by"], bell["reviewed_by"]), (first["sha"], first["built_by"], first["reviewed_by"]))
        self.assertEqual(self.built(), [first["title"], first["title"], lamp["title"]])  # the review sent the first one back once
        self.assertIn("“The bell: All is well” and “The rope: All is well” go with this story", self.h.notices())
        prompt = next(text for _p, role, text in self.h.prompts if role.startswith("implement"))
        self.assertIn("- #3 “The lamp: Something is missing”. The question: The lamp The answer: Something is missing", prompt)
        for text in self.h.review_prompts()[:2]:
            self.assertIn("The same change also records these answers", text)
            self.assertIn("- #2 “The bell: All is well”", text)
            self.assertNotIn("The question: The lamp", text)

    def test_an_answer_that_leaves_nothing_to_do_makes_no_story(self) -> None:
        store = DecisionStore(self.h.repo)
        asked = [{"id": name, "title": f"The {name}", "options": [{"id": "ok", "text": "It stays", "nothing_to_do": True}, {"id": "more", "text": "Something is missing"}]} for name in ("pier", "bell")]
        store.items_path.parent.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text(json.dumps(asked), encoding="utf-8")
        store.answer("pier", "ok")
        store.answer("bell", "more")
        self.plans = []
        self.go()
        self.assertEqual(self.status(), {"The bell: Something is missing": "done"}, self.h.notices())
        self.assertIn("“The pier”: It stays. That leaves nothing to do", self.h.notices())
        prompt = next(text for _p, role, text in self.h.prompts if role.startswith("implement"))
        self.assertIn("take these out of it too, and leave them otherwise):\n- `pier` — The pier: It stays", prompt)

    def test_an_answer_that_no_story_has_yet_stays_in_the_file(self) -> None:
        """The user answers while the first step of another story goes on. Its second one must not take the question out."""
        store, turn, told = DecisionStore(self.h.repo), self.turn, []
        store.items_path.parent.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": [{"id": "ok", "text": "It stays", "nothing_to_do": True}]}]), encoding="utf-8")

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement"):
                told.append("nothing left to do" in prompt)
                store.answer("beam", "ok")
            return turn(h, provider, role, prompt, out)

        self.plans, self.answers = [a_plan("Light the pier")], {"Light the pier": ["OVERSEER_NEXT: CONTINUE"]}
        self.h.new_overseer(asks)
        self.go(always=True)
        self.assertEqual((self.status(), told), ({"Light the pier": "done"}, [False, False]), self.h.notices())
        self.assertIn("“Which beam?”: It stays. That leaves nothing to do", self.h.notices())

    def test_an_answer_that_comes_during_the_review_belongs_to_the_story_that_asked(self) -> None:
        store, turn = DecisionStore(self.h.repo), self.turn

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement"):
                store.items_path.parent.mkdir(parents=True, exist_ok=True)
                store.items_path.write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": [{"id": "ok", "text": "It stays", "nothing_to_do": True}]}]), encoding="utf-8")
            elif role in REVIEW_ROLES:
                store.answer("beam", "ok")
            return turn(h, provider, role, prompt, out)

        self.plans = [a_plan("Light the pier")]
        self.h.new_overseer(asks)
        self.go(always=True)
        self.assertEqual([[one["answer"] for one in s["agreed"]] for s in self.book.read()["stories"]], [["It stays"]], self.h.notices())

    def test_who_reviews_a_picture_for_the_user_knows_what_was_noticed_before(self) -> None:
        self.book.add_ideas([("The beam hides the boat", "Seen from the pier.\nIt is too wide.", 0)], "claude", "Claude noticed it")
        self.plans, turn = [a_plan("Light the pier", "Ring the bell")], self.turn

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and title_in(prompt) == "Light the pier":
                (h.repo / "asks").mkdir()
                (h.repo / "asks" / "decisions.json").write_text(json.dumps([{"id": "beam", "title": "Which beam?", "media": "beam.png"}]), encoding="utf-8")
                (h.repo / "beam.png").write_bytes(b"PNG beam")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(asks, decisions_dir="asks")
        self.go(always=True)
        self.assertEqual(self.status(), {"The beam hides the boat": "idea", "Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        told = {title_in(text): "“The beam hides the boat”. Seen from the pier. It is too wide." in text for _p, role, text in self.h.prompts if role in REVIEW_ROLES}
        self.assertEqual(told, {"Light the pier": True, "Ring the bell": False})  # the bell shows nothing to the user

    def test_what_a_reviewer_saw_that_was_there_before_is_told_with_the_question(self) -> None:
        [idea] = self.book.add_ideas([("The beam hides the boat", "It is too wide.", 0)], "claude", "Claude noticed it")
        self.plans, turn = [a_plan("Light the pier")], self.turn

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement"):
                (h.repo / "asks").mkdir()
                (h.repo / "asks" / "decisions.json").write_text(json.dumps([{"id": "beam", "title": "Which beam?", "context": "At night.", "media": "beam.png"}]), encoding="utf-8")
                (h.repo / "beam.png").write_bytes(b"PNG beam")
            if role in REVIEW_ROLES:
                return reply(provider, role, out, f"It is as asked.\nOVERSEER_KNOWN: #{idea['id']}\nOVERSEER_REVIEW: APPROVED")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(asks, decisions_dir="asks")
        self.go(always=True)
        self.assertEqual((self.status(), self.built()), ({"The beam hides the boat": "idea", "Light the pier": "done"}, ["Light the pier"]), self.h.notices())
        [told] = self.h.ov._open_decisions()
        self.assertEqual(told["context"], f"At night.\n\nIt was there before this work, and waits by itself: “The beam hides the boat” (#{idea['id']}).")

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

    def nobody_reviews(self) -> None:
        """Codex only builds, and no other agent has quota."""
        save_team(self.h.repo, Team(None, {"codex": frozenset({"review"})}))
        self.h.ov.store.set_cooldown("antigravity", self.h.clock + 3600)

    def wait_for_a_reviewer(self) -> None:
        self.assertTrue(wait_for(lambda: (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("cause") == "review"), self.h.notices())

    def stopped_before_its_review(self, *, deliver: str = "pr") -> int:
        """The run ended while the story waited for a reviewer. There is one by now."""
        self.book.choose(deliver=deliver)
        number = self.book.add("Light the pier")["id"]
        self.nobody_reviews()
        thread = self.in_background()
        self.wait_for_a_reviewer()
        self.h.ov.handle_live_line("/stop")
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual((self.status(), self.built()), ({"Light the pier": "doing"}, ["Light the pier"]))
        self.h.clock += 3600 + 1
        self.h.new_overseer(self.turn)
        return number

    def sent_back_without_quota(self, *, always: bool, **config: object) -> None:
        """The run ended while the fix of the story waited for an agent. There is one by now."""
        self.book.add("Light the pier")

        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                for name in ("codex", "antigravity"):
                    h.ov.store.set_cooldown(name, h.clock + 3600)
                return reply_rejected(provider, role, out)
            return self.turn(h, provider, role, prompt, out)

        self.h.new_overseer(turn, **config)
        if always:
            thread = self.in_background()
            self.assertTrue(wait_for(lambda: "Everyone is out of quota" in self.h.notices()), self.h.notices())
            self.h.ov.handle_live_line("/pause")
            thread.join(30)
            self.assertFalse(thread.is_alive())
        else:
            self.go()
        self.assertEqual(self.status(), {"Light the pier": "doing"}, self.h.notices())
        self.assertNotIn("needs you", self.h.notices())
        self.h.clock += 3600 + 1
        self.h.new_overseer(self.turn)
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())

    def test_a_question_that_came_in_with_another_story_is_not_its_own(self) -> None:
        for title in ("Ring the bell", "Light the pier"):
            self.book.add(title)
        self.answers["Ring the bell"] = ["only:OVERSEER_NEXT: PAUSE_FOR_USER: High or low?"]

        def asks(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and title_in(prompt) == "Light the pier":
                (h.repo / "decisions").mkdir(exist_ok=True)
                (h.repo / "decisions" / "decisions.json").write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": [{"id": "a", "text": "White"}]}]), encoding="utf-8")
            return self.turn(h, provider, role, prompt, out)

        self.h.new_overseer(asks, decisions_dir="decisions")
        self.go()
        self.go()
        self.assertEqual(self.status(), {"Ring the bell": "waiting", "Light the pier": "done"}, self.h.notices())
        self.assertEqual(list(self.book.read()["asks"].values()), [2])
        self.book.reply(1, "Low")
        self.go()
        self.assertEqual(self.status()["Ring the bell"], "done", self.h.notices())
        self.assertEqual(list(self.book.read()["asks"].values()), [2])

    def test_who_fixes_a_story_gets_all_of_it(self) -> None:
        self.book.add("Light the pier")
        self.book.update(1, about="It is dark there. " * 200, done_when="it is lit at night", said="Which beam?\nAnswer: The amber one")
        reviews: List[str] = []

        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES and not reviews:
                reviews.append(prompt)
                return reply(provider, role, out, "The switch is upside down, see lamp.py.\n\nOVERSEER_FINDING: The lamp cannot be lit.\nOVERSEER_REVIEW: REJECTED\n")
            return self.turn(h, provider, role, prompt, out)

        self.h.new_overseer(turn)
        self.go()
        self.assertEqual(self.status(), {"Light the pier": "done"}, self.h.notices())
        [fix] = [text for _p, _role, text in self.h.prompts if "did not approve your commit" in text]
        asked = fix.split("## Current instruction")[1]
        for said, times in (("it is lit at night", 1), ("Answer: The amber one", 1), ("nothing beyond it", 1), ("see lamp.py", 1), ("The lamp cannot be lit.", 1), ("OVERSEER_FINDING", 0), ("The last review sent it back", 0)):
            self.assertEqual(asked.count(said), times, said)
        self.assertNotIn("nothing beyond it", fix.split("## Current instruction")[0])  # not a second time, without its end
        self.assertIn("feat: light the pier", fix.split("## Recent conversation memory")[1])  # what was done before is known

    def test_who_builds_a_story_does_not_read_about_the_others(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell"), NOTHING]
        turn = self.turn

        def builds(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and title_in(prompt) == "Light the pier":
                h.ov.session.append_turn(role="user", content="Commit messages without a scope, please")
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(builds)
        self.go(always=True)
        self.assertEqual(set(self.status().values()), {"done"}, self.h.notices())
        [bell] = [text for _p, role, text in self.h.prompts if role.startswith("implement") and title_in(text) == "Ring the bell"]
        self.assertIn("Commit messages without a scope, please", bell)
        planned = self.divided()[-1]
        self.assertIn("Commit messages without a scope, please", planned)
        for text in (bell, planned):
            memory = text.split("## Recent conversation memory")[1].split("## Current instruction")[0]
            self.assertNotIn("light the pier", memory.lower())

    def test_a_story_whose_fix_waits_for_quota_does_not_need_the_user(self) -> None:
        self.sent_back_without_quota(always=True)

    def test_the_same_in_a_run_that_does_not_go_on(self) -> None:
        self.sent_back_without_quota(always=False)
        self.assertRegex(self.h.notices(), r"Paused: .+ is back (at|on) ")

    def test_a_story_that_did_not_get_its_second_try_does_not_need_the_user(self) -> None:
        self.sent_back_without_quota(always=True, max_consecutive_failures=1)

    def goes_on(self, *, builds: int) -> None:
        self.go()
        story = self.book.read()["stories"][0]
        self.assertEqual((story["status"], story["unreviewed"]), ("done", ""), self.h.notices())
        self.assertEqual((len(self.built()), len(self.h.review_prompts())), (builds, 1), self.h.notices())
        self.assertEqual("It is built already" in self.h.notices(), builds == 1)

    def test_a_story_that_misses_only_its_review_is_not_built_again(self) -> None:
        self.stopped_before_its_review()
        self.goes_on(builds=1)

    def test_the_same_without_pull_requests(self) -> None:
        self.stopped_before_its_review(deliver="main")
        self.goes_on(builds=1)

    def test_what_others_merged_meanwhile_does_not_change_that(self) -> None:
        self.stopped_before_its_review()
        self.merged_by_others()
        self.goes_on(builds=1)
        self.assertIn("bell.txt", self.h.origin_files())

    def test_a_comment_on_it_goes_to_an_agent_before_the_review(self) -> None:
        self.book.comment(self.stopped_before_its_review(), "In amber, please")
        self.goes_on(builds=2)

    def merged_by_others(self) -> None:
        there = self.root / "another"
        git(self.root, "clone", "-q", str(self.h.origin), str(there))
        (there / "bell.txt").write_text("It rings\n", encoding="utf-8")
        git(there, "add", "bell.txt")
        git(there, "-c", "user.name=Ada", "-c", "user.email=ada@example.com", "commit", "-qm", "feat: a bell")
        git(there, "push", "-q", "origin", "HEAD:main")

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

    def test_what_another_story_asks_already_is_not_asked_again(self) -> None:
        self.asks_with_a_picture("asks")
        self.book.add("Paint the beam")
        self.answers["Paint the beam"] = ["OVERSEER_NEXT: PAUSE_FOR_USER: The user has to choose in `beam` first"]
        self.assertTrue(wait_for(lambda: "“Paint the beam” goes on after “Light the pier”: the choice that it needs is asked there" in self.h.notices()), self.h.notices())
        self.assertTrue(wait_for(lambda: self.phase() == "waiting"), self.h.notices())
        first, _bell, paint = self.book.read()["stories"]
        self.assertEqual((self.status()["Paint the beam"], paint["after"], paint["questions"], paint["decisions"]), ("todo", [first["id"]], [], []))
        self.assertEqual(self.built().count("Paint the beam"), 1)  # not again before the choice is made
        self.book.reply(first["id"], "amber")
        self.assertTrue(wait_for(lambda: set(self.status().values()) == {"done"}), self.h.notices())
        self.assertEqual([t for t in self.built() if t != "Ring the bell"], ["Light the pier", "Paint the beam", "Light the pier", "Paint the beam"])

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

    def signs(self, takes_out: str = "<|=>") -> None:
        """Each story writes its name at the top of the same list. The first one asks something first. An agent that brings both
        together takes out the markers that begin with one of these."""
        turn, asked = self.turn, []

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement"):
                names, title = h.repo / "names.txt", title_in(prompt)
                before = names.read_text(encoding="utf-8") if names.exists() else ""
                before = "".join(line for line in before.splitlines(True) if not (line[:1] in takes_out and line[:7] == line[0] * 7))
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
        self.assertEqual(git(self.h.origin, "show", "main:names.txt").splitlines(), ["Light the pier", "Ring the bell"])
        self.assertIn("ring-the-bell.txt", self.h.origin_files())
        [review] = self.h.review_prompts()  # it has the work of this story, and not what others did
        others = git(self.h.origin, "log", "--format=%H", "--grep=^Ring the bell$", "main")
        self.assertIn(f"Review the commits `{others}..", review)

    def test_a_conflict_that_nobody_resolved_goes_to_the_user(self) -> None:
        self.signs(takes_out="")
        self.is_left_with_its_conflict()

    def test_nor_does_one_that_left_the_text_from_before(self) -> None:
        self.signs(takes_out="<=>")
        self.is_left_with_its_conflict()

    def is_left_with_its_conflict(self) -> None:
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
        self.assertIn("The pull request has a conflict with main", self.h.notices())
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


class TestTheNextOneMeanwhile(StoryCase):
    """CI has a story, and the next one is built on top of it."""

    def setUp(self) -> None:
        super().setUp()
        self.book.choose(deliver="pr", merge="overseer")
        self.first: Tuple[Check, ...] = (Check("tests", "running"), Check("lint", "passed"))  # what CI says of the first one until the second is built
        self.then: Tuple[Check, ...] = PASSED
        self.shown: List[object] = []  # of the first one, whenever an agent began on the second
        self.when_second: Callable[[Harness], None] = lambda _h: None
        self.github.checks = lambda n, sha: self.first if n == 1 and not self.shown else self.then if n == 1 and sha == self.sha_of_the_first else PASSED
        self.sha_of_the_first = ""
        turn = self.turn

        def watched(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and "nothing beyond it" in prompt and title_in(prompt) == "Ring the bell":
                self.sha_of_the_first = self.sha_of_the_first or str(self.book.read()["stories"][0]["built"])
                wait_for(lambda: bool((self.told("ahead") or [{}])[0].get("of")) or bool(self.shown))
                self.when_second(h)
                self.shown.append(self.told("ahead"))
            return turn(h, provider, role, prompt, out)

        self.h.new_overseer(watched)

    def told(self, name: str) -> Any:
        return (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get(name)

    def commits_of(self, number: int) -> List[str]:
        """What the pull request showed when it was merged, or shows now."""
        return self.seen_in[number]

    def keeps_what_pulls_show(self) -> None:
        self.seen_in: Dict[int, List[str]] = {}
        opened = self.github.open

        def open_and_look(**what: str) -> Pull:
            pull = opened(**what)
            self.seen_in[pull.number] = git(self.h.origin, "log", "--format=%s", f"main..{what['branch']}").splitlines()
            return pull

        mocked = mock.patch.object(self.github, "open", open_and_look)
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_it_is_built_while_ci_runs_and_delivered_after_the_first_is_merged(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell", after={"Ring the bell": [1]})]  # it needs the first, and has it
        self.keeps_what_pulls_show()
        there: List[bool] = []
        self.when_second = lambda h: there.append((h.repo / "light-the-pier.txt").exists())
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual(self.shown, [[{"story": 1, "pull": 1, "done": 1, "of": 2, "back": "", "agent": True, "waits": False, "silent": False}]])
        self.assertEqual((there, self.built()), ([True], ["Light the pier", "Ring the bell"]))
        self.assertEqual(self.seen_in, {1: ["feat: light the pier"], 2: ["feat: ring the bell"]})  # and nothing of the first a second time
        self.assertEqual(git(self.h.origin, "log", "--format=%s", "-2", "main").splitlines(), ["Ring the bell", "Light the pier"])
        self.assertEqual((git(self.h.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines(), self.h.origin_ref()), (["main"], self.h.head()))
        self.assertEqual(self.github.dropped, ["overseer/light-the-pier", "overseer/ring-the-bell"])
        first, second = (re.search(r"Review the commits `(\w+)\.\.(\w+)`", text) for text in self.h.review_prompts())
        self.assertTrue(first and second and second[1] == first[2], self.h.review_prompts())  # only what it adds to the first
        self.assertIsNone(self.told("ahead"))
        self.assertEqual([s["upon"] for s in self.book.read()["stories"]], [None, None])

    def test_a_check_that_fails_meanwhile_goes_back_after_the_second_is_built(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = FAILED
        self.keeps_what_pulls_show()
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Light the pier"])
        self.assertIn("“Light the pier” goes back to an agent after this story. CI does not pass: tests", self.h.notices())
        self.assertIn("“Ring the bell” is built. It goes next, once “Light the pier” is merged", self.h.notices())
        self.assertEqual(git(self.h.origin, "log", "--format=%s", "-2", "main").splitlines(), ["Ring the bell", "Light the pier"])
        self.assertEqual(self.seen_in[2], ["feat: ring the bell"])
        self.assertEqual(git(self.h.origin, "show", "main:light-the-pier.txt"), "7")  # as the fix left it

    def test_what_others_merged_meanwhile_comes_along(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.keeps_what_pulls_show()
        self.when_second = lambda _h: self.somebody_pushes("other.txt", "theirs\n")
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual((self.built(), self.seen_in[2]), (["Light the pier", "Ring the bell"], ["feat: ring the bell"]))  # no agent had to look at it
        self.assertLessEqual({"other.txt", "light-the-pier.txt", "ring-the-bell.txt"}, set(self.h.origin_files()))

    def somebody_pushes(self, name: str, text: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            other = pathlib.Path(folder) / "other"
            git(self.h.repo, "clone", "-q", str(self.h.origin), str(other))
            (other / name).write_text(text, encoding="utf-8")
            git(other, "add", name)
            git(other, "-c", "user.name=Ada", "-c", "user.email=ada@example.com", "commit", "-qm", "Theirs")
            git(other, "push", "-q", "origin", "HEAD:main")

    def test_a_conflict_with_what_others_merged_goes_to_an_agent_and_is_reviewed(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.when_second = lambda _h: self.somebody_pushes("ring-the-bell.txt", "theirs\n") if not self.shown else None
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Ring the bell"])
        self.assertIn("still have the conflict markers of git: `ring-the-bell.txt`", [text for _p, role, text in self.h.prompts if role.startswith("implement")][-1])
        [*_, last] = self.h.review_prompts()
        merged = git(self.h.origin, "log", "--format=%H", "--grep=^Light the pier$", "main")
        self.assertIn(f"Review the commits `{merged}..", last)  # all of the story, on what is there now
        self.assertNotIn("<<<<", git(self.h.origin, "show", "main:ring-the-bell.txt"))

    def test_the_second_goes_on_without_the_first_when_that_needs_the_user(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = (Check("tests", "stopped"),)
        self.keeps_what_pulls_show()
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"}), self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Ring the bell"])
        self.assertIn("This story was built on top of “Light the pier”, and that one is not merged now", [text for _p, role, text in self.h.prompts if role.startswith("implement")][-1])
        self.assertNotIn("light-the-pier.txt", self.h.origin_files())
        self.assertEqual(self.seen_in[2][-1:], ["feat: ring the bell"])
        self.assertEqual(len(self.h.review_prompts()), 3)  # what it is without the first was reviewed too
        self.then = PASSED
        self.book.reply(1, "It runs now")
        self.assertTrue(wait_for(lambda: self.status()["Light the pier"] == "done"), self.h.notices())
        self.assertLessEqual({"light-the-pier.txt", "ring-the-bell.txt"}, set(self.h.origin_files()))

    def test_what_is_left_without_the_first_is_reviewed_also_when_the_agent_changes_nothing(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = (Check("tests", "stopped"),)
        self.answers["Ring the bell"] = ["OVERSEER_NEXT: DONE", "only:It works without that.\nOVERSEER_NEXT: DONE"]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "done"}), self.h.notices())
        [_, _, last] = self.h.review_prompts()
        self.assertIn(f"Review the commits `{git(self.h.origin, 'rev-parse', 'main~1')}..", last)  # all of the story, on the base

    def test_what_the_user_has_staged_stays_so(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        (self.h.repo / "PLAN.md").write_text("# Mine\n", encoding="utf-8")
        git(self.h.repo, "add", "PLAN.md")
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell"])
        self.assertEqual(git(self.h.repo, "status", "--porcelain", "PLAN.md"), "M  PLAN.md")
        self.assertNotEqual(git(self.h.origin, "show", "main:PLAN.md"), "# Mine")

    def test_a_run_that_ends_after_this_round_delivers_what_it_began(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell", "Paint the lamp")]
        self.when_second = lambda h: h.ov.handle_live_line("/always off") and None if not self.shown else None
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done", "Paint the lamp": "todo"}, self.h.notices())
        self.assertEqual(self.h.ov.current_branch(), "main")

    def test_one_that_needs_the_first_waits_with_it(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell", after={"Ring the bell": [1]})]
        self.then = (Check("tests", "stopped"),)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "waiting", "Ring the bell": "todo"} and self.told("phase") == "waiting"), self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell"])
        self.then = PASSED
        self.book.reply(1, "It runs now")
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done", "Ring the bell": "done"}), self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Light the pier"])  # the second was right as it is

    def test_a_comment_on_the_first_is_read_before_it_is_merged(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = (Check("tests", "running"),)
        self.when_second = lambda _h: self.book.comment(1, "Amber, please") and None if not self.shown else None
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertIn("Amber, please", [text for _p, role, text in self.h.prompts if role.startswith("implement")][-1])
        self.assertEqual(self.built()[:2], ["Light the pier", "Ring the bell"])
        self.assertIn("“Light the pier” goes back to an agent after this story. You commented on it", self.h.notices())

    def test_a_run_that_is_stopped_goes_on_with_both(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = (Check("tests", "running"),)
        self.when_second = lambda h: h.ov.handle_live_line("/stop") and None if not self.shown else None
        self.go(always=True)
        self.assertEqual((self.status(), git(self.h.repo, "branch", "--show-current")), ({"Light the pier": "doing", "Ring the bell": "doing"}, "overseer/ring-the-bell"), self.h.notices())
        self.assertIn("“Light the pier” is in its pull request, and not merged yet", self.h.notices())
        self.assertEqual(len(self.github.pulls), 1)
        self.then = PASSED
        self.h.new_overseer(self.turn)
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Ring the bell"])
        self.assertEqual(git(self.h.origin, "log", "--format=%s", "-2", "main").splitlines(), ["Ring the bell", "Light the pier"])

    def test_one_that_was_merged_when_the_run_ended_is_not_opened_again(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = (Check("tests", "running"),)
        self.when_second = lambda h: h.ov.handle_live_line("/stop") and None if not self.shown else None
        self.go(always=True)
        self.github.merge(1, git(self.h.origin, "rev-parse", "overseer/light-the-pier"))
        self.github.drop_branch("overseer/light-the-pier")
        self.h.new_overseer(self.turn)
        self.go(always=True)
        self.assertEqual((self.status(), len(self.github.pulls)), ({"Light the pier": "done", "Ring the bell": "done"}, 2), self.h.notices())

    def test_when_the_user_merges_the_next_one_is_begun_by_itself(self) -> None:
        self.book.choose(merge="you")
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        there: List[bool] = []
        self.when_second = lambda h: there.append((h.repo / "light-the-pier.txt").exists())
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "ready", "Ring the bell": "ready"}), self.h.notices())
        self.assertEqual((there, len(self.shown)), ([False], 1))
        self.assertNotIn("light-the-pier.txt", git(self.h.origin, "ls-tree", "--name-only", "overseer/ring-the-bell").splitlines())

    def test_a_merge_that_github_refuses_leaves_each_one_by_itself(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell", "Paint the lamp")]
        self.github.refuses = "Pull request 1 was not merged: a review is required"
        self.in_background()
        self.assertTrue(wait_for(lambda: set(self.status().values()) == {"ready"}), self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell", "Ring the bell", "Paint the lamp"])  # only the second was on top of another
        for name in ("ring-the-bell", "paint-the-lamp"):
            self.assertNotIn("light-the-pier.txt", git(self.h.origin, "ls-tree", "--name-only", f"overseer/{name}").splitlines())

    def test_a_question_of_the_second_does_not_keep_the_first(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.answers["Ring the bell"] = ["OVERSEER_NEXT: PAUSE_FOR_USER: How loud?"]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {"Light the pier": "done", "Ring the bell": "waiting"}), self.h.notices())
        self.book.reply(2, "Very")
        self.assertTrue(wait_for(lambda: self.status()["Ring the bell"] == "done"), self.h.notices())
        self.assertEqual(git(self.h.origin, "log", "--format=%s", "-2", "main").splitlines(), ["Ring the bell", "Light the pier"])

    def test_a_merge_that_github_shows_late_is_not_taken_out_of_the_second(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.then = (Check("tests", "running"),)
        self.github.shows_late = True
        self.github.stacks = False  # so the second waits here for the first
        run, fetched = self.h.ov._git, []

        def fetches(*args: str, **how: Any) -> Any:
            if args[0] == "fetch" and self.github.hidden:
                fetched.append(args)
                if len(fetched) == 4:
                    git(self.h.origin, *self.github.hidden)
                    self.github.shows_late = False
            return run(*args, **how)

        def checks(n: int, _sha: str) -> object:  # the first one is merged when the second waits for that
            return PASSED if n == 2 or self.book.one_is_built() else self.first

        self.github.checks = checks
        with mock.patch.object(self.h.ov, "_git", fetches):
            self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual(self.built(), ["Light the pier", "Ring the bell"])
        self.assertLessEqual({"light-the-pier.txt", "ring-the-bell.txt"}, set(self.h.origin_files()))

    def test_a_merge_commit_needs_nothing_special(self) -> None:
        self.plans = [a_plan("Light the pier", "Ring the bell")]
        self.keeps_what_pulls_show()
        self.github.as_merge_commit = True
        self.go(always=True)
        self.assertEqual(self.status(), {"Light the pier": "done", "Ring the bell": "done"}, self.h.notices())
        self.assertEqual((self.built(), self.seen_in[2]), (["Light the pier", "Ring the bell"], ["Merge main into overseer/ring-the-bell", "feat: ring the bell"]))


if __name__ == "__main__":
    unittest.main()
