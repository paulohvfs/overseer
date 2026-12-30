"""Some pull requests in CI at the same time: each is on top of the one before, and all of them change the same place of a file."""

from __future__ import annotations

import pathlib
import re
import subprocess
import unittest
from typing import Any, Callable, Dict, List, Set, Tuple
from unittest import mock

from overseer import live, pull_watch, story_loop
from overseer.forge import Check, ForgeError, Pull
from overseer.providers import ProviderResult

from .helpers import Harness, git, wait_for
from .test_story_run import FAILED, PASSED, StoryCase, a_plan, title_in

RUNNING = (Check("tests", "running"),)
PIER, BELL, LAMP = "Light the pier", "Ring the bell", "Paint the lamp"


class TestTwoInCI(StoryCase):
    def setUp(self) -> None:
        super().setUp()
        (self.h.repo / "NEWS.txt").write_text("News\n", encoding="utf-8")
        git(self.h.repo, "add", "NEWS.txt")
        git(self.h.repo, "commit", "-qm", "docs: what is new")
        git(self.h.repo, "push", "-q", "origin", "main")
        self.book.choose(deliver="pr", merge="overseer")
        self.says: Dict[int, Callable[[str], Tuple[Check, ...]]] = {1: lambda _sha: PASSED if len(self.github.pulls) > 1 else RUNNING}  # by pull request; the others pass
        self.github.checks = lambda number, sha: self.says.get(number, lambda _sha: PASSED)(sha)
        self.shows: Dict[int, List[str]] = {}  # the commits that a pull request had when it was opened
        self.heads: Dict[int, List[str]] = {}  # what CI had to look at, one after the other
        self.when: Dict[str, Callable[[], object]] = {}  # by title: what happens while an agent builds it
        self.without_news: Set[str] = set()  # titles of stories that change nothing that others change too
        self.rewrites = False  # whether an agent that goes back to a story changes its line of the news too
        self.ahead: Dict[str, List[Dict[str, Any]]] = {}  # by title: what CI had when an agent began with it
        opened, merge, turn = self.github.open, self.github.merge, self.turn

        def opens(**what: str) -> Pull:
            pull = opened(**what)
            self.heads.setdefault(pull.number, []).append(git(self.h.origin, "rev-parse", what["branch"]))
            self.shows.setdefault(pull.number, git(self.h.origin, "log", "--format=%s", f"main..{what['branch']}").splitlines())
            return pull

        def news(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and "nothing beyond it" in prompt:
                title = title_in(prompt)
                self.ahead.setdefault(title, (live.read_json(h.repo / ".overseer" / live.LIVE_NAME) or {}).get("ahead") or [])
                self.when.get(title, lambda: None)()
                if title in self.without_news:
                    return turn(h, provider, role, prompt, out)
                file = h.repo / "NEWS.txt"
                there = re.sub(r"(?ms)^<<<<<<<.*?^=======\n(.*?)^>>>>>>>.*?\n", r"\1", file.read_text(encoding="utf-8"))  # of a conflict it takes what was merged
                lines = [line for line in there.splitlines() if not (self.rewrites and line.startswith(title))]
                if not any(line.startswith(title) for line in lines):
                    lines.append(f"{title} {len(h.calls)}")
                file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return turn(h, provider, role, prompt, out)

        self.merge = merge
        self.github.open = opens  # type: ignore[method-assign]
        self.turn_with_news = news
        self.h.new_overseer(news)

    def news(self, where: str = "main") -> List[str]:
        return [line.rsplit(" ", 1)[0] for line in git(self.h.origin, "show", f"{where}:NEWS.txt").splitlines()[1:]]

    def log(self) -> List[str]:
        return git(self.h.origin, "log", "--reverse", "--format=%s", "main~3..main").splitlines()

    def all_done(self, *titles: str) -> None:
        self.assertEqual(self.status(), dict.fromkeys(titles, "done"), self.h.notices())
        self.assertEqual(self.news(), list(titles))
        self.assertEqual(git(self.h.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines(), ["main"])
        self.assertEqual((self.h.origin_ref(), git(self.h.repo, "status", "--porcelain")), (self.h.head(), ""))

    def test_the_third_is_built_while_ci_has_two(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP, after={BELL: [1], LAMP: [2]})]
        self.says[1] = self.says[2] = lambda _sha: PASSED if LAMP in self.built() else RUNNING
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(self.built(), [PIER, BELL, LAMP])
        self.assertEqual([(w["story"], w["pull"]) for w in self.ahead[LAMP]], [(1, 1), (2, 2)])
        self.assertEqual((self.shows[1], self.shows[2]), (["feat: light the pier"], ["feat: ring the bell", "feat: light the pier"]))
        self.assertIn("- On top of #1, which is merged first", str(self.github.pulls[2]["body"]))
        self.assertNotIn("On top of", str(self.github.pulls[1]["body"]))
        self.assertEqual(self.log(), ["Light the pier", "feat: ring the bell (#2)", str(git(self.h.origin, "log", "-1", "--format=%s", "main"))])  # one commit for each
        self.assertEqual([len(heads) for heads in self.heads.values()], [1, 1, 1])  # CI looked at each of them once
        self.assertIn("CI has pull request 1 and pull request 2. Meanwhile the next story is built", self.h.notices())
        self.assertEqual(len(self.h.review_prompts()), 3)

    def merged_while_the_third_is_built(self) -> List[int]:
        """The first one is merged while an agent builds the third, and CI has the second one until it has the third too."""
        looked: List[int] = []
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.says[1] = lambda _sha: PASSED if LAMP in self.ahead else RUNNING
        self.says[2] = lambda _sha: PASSED if looked else RUNNING
        self.says[3] = lambda _sha: looked.append(3) or PASSED  # type: ignore[func-returns-value]
        self.when[LAMP] = lambda: self.assertTrue(wait_for(lambda: 1 in self.landed()))
        return looked

    def test_one_that_was_merged_meanwhile_does_not_keep_ci_from_the_next(self) -> None:
        self.merged_while_the_third_is_built()
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == dict.fromkeys((PIER, BELL, LAMP), "done"), 60), self.h.notices())
        self.assertTrue(wait_for(lambda: self.news("main") == [PIER, BELL, LAMP]))
        self.assertEqual((self.built(), [len(heads) for heads in self.heads.values()]), ([PIER, BELL, LAMP], [1, 1, 1]))
        self.assertEqual(self.log(), ["Light the pier", "feat: ring the bell (#2)", "feat: paint the lamp (#3)"])
        self.assertNotIn("goes to CI again", self.h.notices())
        self.assertEqual(len(self.h.review_prompts()), 3)

    def test_a_run_that_begins_again_lets_ci_begin_with_what_had_a_conflict(self) -> None:
        looked = self.merged_while_the_third_is_built()
        with mock.patch.object(story_loop.StoryLoop, "_beside_what_is_merged", lambda _self, story, **_how: story):
            thread = self.in_background()
            self.assertTrue(wait_for(lambda: any(w["story"] == 3 and w["waits"] for w in self.line())), self.h.notices())
            self.h.ov.handle_live_line("/stop")
            thread.join(30)
        self.assertEqual((looked, self.status()), ([], {PIER: "done", BELL: "doing", LAMP: "doing"}))
        self.h.new_overseer(self.turn_with_news)
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((self.built(), len(self.github.pulls)), ([PIER, BELL, LAMP], 3))
        self.assertIn("overseer/paint-the-lamp has what was merged under it next to its own work, so that CI can begin", self.h.notices())

    def line(self) -> List[Dict[str, Any]]:
        return (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("ahead") or []

    def count_open(self) -> List[int]:
        """How many pull requests were open each time that one was opened."""
        found: List[int] = []
        opened = self.github.open

        def opens(**what: str) -> Pull:
            pull = opened(**what)
            found.append(sum(p["state"] == "OPEN" for p in self.github.pulls.values()))
            return pull

        self.github.open = opens  # type: ignore[method-assign]
        return found

    def test_four_go_through_ci_together_and_the_fifth_waits(self) -> None:
        titles = [PIER, BELL, LAMP, "Hang the flags", "Paint the boats"]
        self.plans = [a_plan(*titles)]
        self.says = dict.fromkeys(range(1, 5), lambda _sha: PASSED if (len(self.github.pulls) > 3 and self.book.one_is_built()) or self.github.merged_heads else RUNNING)
        found = self.count_open()
        self.go(always=True)
        self.all_done(*titles)
        self.assertEqual((max(found), self.built(), [len(heads) for heads in self.heads.values()]), (4, titles, [1] * 5), self.h.notices())
        self.assertIn("“Paint the boats” is built. It goes next, once “Light the pier” is merged", self.h.notices())

    def test_after_one_failed_there_are_fewer_until_some_are_merged(self) -> None:
        titles = [PIER, BELL, LAMP, "Hang the flags"]
        self.plans = [a_plan(*titles)]
        self.says[1] = lambda sha: FAILED if sha == self.heads[1][0] else PASSED if len(self.github.pulls) > 1 and self.book.one_is_built() else RUNNING
        self.says[2] = lambda _sha: PASSED if 1 in self.landed() else RUNNING
        found = self.count_open()
        self.go(always=True)
        self.all_done(*titles)
        self.assertEqual(max(found), 2, self.h.notices())
        self.assertEqual(self.built().count(PIER), 2)

    def landed(self) -> List[int]:
        return [number for number, pull in self.github.pulls.items() if pull["state"] == "MERGED"]

    def test_while_one_waits_for_ci_the_next_one_is_built_on_top_of_it(self) -> None:
        titles = [PIER, BELL, LAMP, "Hang the flags", "Paint the boats"]
        self.plans = [a_plan(*titles, after={"Hang the flags": [3]})]
        self.says = dict.fromkeys((1, 2), lambda _sha: PASSED if "Hang the flags" in self.built() or self.landed() else RUNNING)
        waited: List[List[str]] = []
        self.when["Paint the boats"] = lambda: waited.append([s["title"] for s in self.book.read()["stories"] if s["stage"] == "later"])
        found = self.count_open()
        with mock.patch.object(story_loop, "MAX_IN_CI", 2):
            self.go(always=True)
        self.all_done(*titles)
        self.assertEqual((max(found), self.built(), [len(heads) for heads in self.heads.values()]), (2, titles, [1] * 5), self.h.notices())
        self.assertLess(len(waited[0]), 2)  # with two of them that wait, no other one is begun
        self.assertEqual(self.h.notices().count("“Paint the lamp” is built"), 1)

    def paused(self, until: Callable[[], bool]) -> None:
        """A run goes on until then, and ends. Another one can begin after that."""
        thread = self.in_background()
        self.assertTrue(wait_for(until), self.h.notices())
        self.h.ov.handle_live_line("/stop")
        thread.join(30)
        self.h.new_overseer(self.turn_with_news)

    def test_what_was_built_goes_to_ci_when_the_run_begins_again(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda _sha: RUNNING
        with mock.patch.object(story_loop, "MAX_IN_CI", 1):
            self.paused(self.book.one_is_built)
        self.assertEqual(len(self.github.pulls), 1)
        self.says[1] = lambda _sha: PASSED if len(self.github.pulls) > 1 else RUNNING
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.built(), [PIER, BELL])

    def beside_each_other(self) -> None:
        """The second story is built on top of the first one, and the third has its branch there too. Nobody begins it before the run ends."""
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.says[1] = lambda _sha: RUNNING
        with mock.patch.object(story_loop, "MAX_IN_CI", 1), mock.patch.object(story_loop.StoryLoop, "_waits_after", lambda _self, _line: []), mock.patch.object(story_loop, "MAX_BUILT", 1):
            with mock.patch.object(story_loop.StoryLoop, "_on_top_of_the_last", lambda _self, story, **_how: story):
                self.paused(lambda: self.book.one_is_built())
        second = self.book.read()["stories"][1]
        git(self.h.repo, "branch", "overseer/paint-the-lamp", second["upon"]["sha"])
        self.book.update(3, branch="overseer/paint-the-lamp", base="main", upon=second["upon"])

    def test_what_was_built_beside_another_one_goes_to_ci_with_it(self) -> None:
        self.without_news = {LAMP}
        self.beside_each_other()
        self.says[1] = lambda _sha: PASSED if len(self.github.pulls) > 2 else RUNNING
        self.go(always=True)
        self.assertEqual((self.status(), self.news()), (dict.fromkeys((PIER, BELL, LAMP), "done"), [PIER, BELL]), self.h.notices())
        self.assertEqual((self.built(), [len(heads) for heads in self.heads.values()]), ([PIER, BELL, LAMP], [1] * 3))
        self.assertIn("overseer/paint-the-lamp has the work of “Ring the bell” too, so CI can have both at the same time", self.h.notices())
        self.assertEqual(self.log(), ["Light the pier", "feat: ring the bell (#2)", "feat: paint the lamp (#3)"])
        self.assertIn("paint-the-lamp.txt", self.h.origin_files())

    def test_with_a_conflict_it_waits_until_an_agent_can_bring_both_together(self) -> None:
        self.beside_each_other()
        self.says[1] = lambda _sha: PASSED if self.book.read()["stories"][2]["stage"] == "later" or self.landed() else RUNNING
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((self.built(), len(self.github.pulls)), ([PIER, BELL, LAMP, LAMP], 3))

    def test_meanwhile_the_next_one_is_built_and_goes_after_it(self) -> None:
        self.beside_each_other()
        self.plans = []
        self.without_news = {"Hang the flags"}
        self.book.add("Hang the flags")
        self.says[1] = lambda _sha: PASSED if self.landed() or sum(s["stage"] == "later" for s in self.book.read()["stories"]) == 2 else RUNNING
        self.go(always=True)
        self.assertEqual((set(self.status().values()), self.built()), ({"done"}, [PIER, BELL, LAMP, "Hang the flags", LAMP]), self.h.notices())
        self.assertIn("“Hang the flags” is built. It goes next, once “Paint the lamp” is merged", self.h.notices())
        self.assertEqual([self.github.pulls[n]["branch"] for n in sorted(self.github.pulls)][2:], ["overseer/paint-the-lamp", "overseer/hang-the-flags"])

    def test_one_that_was_on_hold_goes_to_ci_with_the_others_again(self) -> None:
        self.without_news = {PIER}
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda _sha: RUNNING
        self.paused(lambda: len(self.github.pulls) == 1)
        first = self.book.read()["stories"][0]
        git(self.h.repo, "switch", "-q", "main")
        self.book.update(1, status="waiting", stage="", why="CI did not start on pull request 1", built=first["built"])

        def checks(_sha: str) -> Tuple[Check, ...]:
            if self.status()[PIER] == "waiting":
                self.book.reply(1, "")
            return PASSED if len(self.heads[1]) > 1 else RUNNING

        self.says = {2: checks}
        self.go(always=True)
        self.assertEqual((self.status(), self.built()), ({PIER: "done", BELL: "done"}, [PIER, BELL]), self.h.notices())
        self.assertIn("overseer/light-the-pier has the work of “Ring the bell” too, so CI can have both at the same time", self.h.notices())
        self.assertEqual(len(self.github.pulls), 2)

    def test_ci_that_never_began_begins_with_what_is_new_under_it(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda _sha: RUNNING
        self.says[2] = lambda sha: () if sha == self.heads[2][0] else PASSED
        self.paused(lambda: len(self.line()) == 2 or (len(self.line()) == 1 and len(self.github.pulls) == 2))
        first = self.book.read()["stories"][0]
        git(self.h.repo, "switch", "-q", first["branch"])
        (self.h.repo / "rope.txt").write_text("Rope\n", encoding="utf-8")
        git(self.h.repo, "add", "rope.txt")
        git(self.h.repo, "commit", "-qm", "fix: a rope")
        git(self.h.repo, "push", "-q", "origin", first["branch"])
        self.book.update(1, built=self.h.head())
        git(self.h.repo, "switch", "-q", "main")
        self.says[1] = lambda _sha: PASSED if self.github.ran.intersection([git(self.h.origin, "rev-parse", "overseer/ring-the-bell", check=False)]) - {self.heads[2][0]} or self.landed() else RUNNING
        with mock.patch.object(story_loop.StoryLoop, "_has_ci", lambda *_: True):
            self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built(), len(self.github.pulls)), ([PIER, BELL], 2))
        self.assertIn("overseer/ring-the-bell has the work of “Light the pier” too, so CI can have both at the same time", self.h.notices())
        self.assertNotIn("goes to CI again", self.h.notices())
        self.assertIn("rope.txt", self.h.origin_files())

    def test_ci_that_never_began_begins_once_the_one_under_it_is_merged(self) -> None:
        """There was a conflict when it was pushed, and that is gone: GitHub does not begin by itself then."""
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda _sha: PASSED if len(self.github.pulls) > 1 else RUNNING
        self.says[2] = lambda sha: () if sha == self.heads[2][0] else PASSED
        with mock.patch.object(story_loop.StoryLoop, "_has_ci", lambda *_: True), mock.patch.object(pull_watch, "CI_STARTS_SECONDS", 0.2), mock.patch.object(self.github, "clash", lambda _pull, _sha: False):
            self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built(), len(self.heads[2])), ([PIER, BELL], 2), self.h.notices())
        self.assertNotIn("needs you", self.h.notices())

    def test_with_no_room_for_a_third_it_waits(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.says[1] = self.says[2] = lambda _sha: PASSED if self.book.one_is_built() or self.github.merged_heads else RUNNING
        found = self.count_open()
        with mock.patch.object(story_loop, "MAX_IN_CI", 2):
            self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(max(found), 2)
        self.assertIn("“Paint the lamp” is built. It goes next, once “Light the pier” is merged", self.h.notices())

    def test_what_the_user_adds_while_ci_has_the_last_one_is_built_at_once(self) -> None:
        self.plans = [a_plan(PIER)]
        added: List[bool] = []

        def checks(_sha: str) -> Tuple[Check, ...]:
            if not added and self.phase() == "ci":
                added.append(True)
                self.book.add(BELL)
            return PASSED if len(self.github.pulls) > 1 else RUNNING

        self.says[1] = checks
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual([(w["story"], w["pull"]) for w in self.ahead[BELL]], [(1, 1)])
        self.assertIn("CI has pull request 1. Meanwhile the next story is built", self.h.notices())

    def test_where_the_last_commit_needs_checks_ci_looks_again(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.github.needs_checks = True
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built(), len(self.heads[2])), ([PIER, BELL], 2))  # no agent had to do anything
        self.assertIn("“Light the pier” is merged, and overseer/ring-the-bell goes on from there", self.h.notices())
        self.assertEqual(git(self.h.origin, "merge-base", "--is-ancestor", *self.heads[2]), "")  # nothing was taken back on GitHub

    def test_github_may_show_the_old_conflict_for_a_while(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.github.slow = 5
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built(), len(self.heads[2])), ([PIER, BELL], 1), self.h.notices())  # CI did not have to look again

    def test_what_others_merged_meanwhile_comes_along(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        rest_on = self.github.rest_on
        asked: List[str] = []
        self.github.rest_on = lambda *args, **how: asked.append(rest_on(*args, **how)) or asked[-1]  # type: ignore[method-assign, func-returns-value]

        def merges(number: int, sha: str, said: Any = None) -> None:
            if number == 1:  # somebody was faster, and changed something else
                tip = git(self.h.origin, "rev-parse", "main")
                blob = git(self.h.origin, "hash-object", "-w", str(self.h.repo / "PLAN.md"))
                listing = git(self.h.origin, "ls-tree", "main") + f"\n100644 blob {blob}\ttheirs.txt\n"
                tree = subprocess.run(["git", "-C", str(self.h.origin), "mktree"], input=listing, capture_output=True, text=True, check=True).stdout.strip()
                git(self.h.origin, "update-ref", "refs/heads/main", git(self.h.origin, "-c", "user.name=Ada", "-c", "user.email=a@b.c", "commit-tree", tree, "-p", tip, "-m", "Theirs"))
            self.merge(number, sha, said)

        self.github.merge = merges  # type: ignore[method-assign]
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((asked, self.built(), len(self.heads[2])), ([""], [PIER, BELL], 2))  # the files are not the ones that CI saw
        self.assertIn("“Ring the bell” goes to CI again after this story. main has something else that is new", self.h.notices())
        self.assertIn("theirs.txt", self.h.origin_files())

    def test_when_the_first_has_to_be_fixed_the_second_gets_that(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda sha: RUNNING if len(self.github.pulls) == 1 else FAILED if sha == self.heads[1][0] else PASSED
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.built(), [PIER, BELL, PIER])
        self.assertIn("“Ring the bell” goes to CI again after this story. “Light the pier” changed before it was merged", self.h.notices())
        self.assertEqual((len(self.heads[2]), len(self.github.pulls)), (2, 2))
        self.assertEqual(git(self.h.origin, "show", "main:light-the-pier.txt"), git(self.h.origin, "show", f"{self.heads[1][1]}:light-the-pier.txt"))  # as the fix left it

    def test_without_the_first_the_second_gets_a_new_pull_request(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        stopped = [True]
        self.says[1] = lambda _sha: RUNNING if len(self.github.pulls) == 1 else (Check("tests", "stopped"),) if stopped[0] else PASSED
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"}, 60), self.h.notices())
        self.assertEqual((self.github.withdrawn, self.built()), ([2], [PIER, BELL, BELL]))
        self.assertEqual((self.news(), "light-the-pier.txt" in self.h.origin_files()), ([BELL], False))
        self.assertEqual([title for title in self.shows[3] if "light" in title], [])
        self.assertIn("Pull request 2 is closed, because it has the work of “Light the pier” too. “Ring the bell” gets a new one", self.h.notices())
        stopped[0] = False
        self.book.reply(1, "It runs now")
        self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 60), self.h.notices())  # and it was not taken for merged
        self.assertEqual(sorted(self.news()), sorted([PIER, BELL]))

    def test_one_that_needs_the_first_waits_with_it_and_keeps_its_pull_request(self) -> None:
        self.plans = [a_plan(PIER, BELL, after={BELL: [1]})]
        self.rewrites = True  # where the second one added its own
        stopped = [True]
        self.says[1] = lambda _sha: RUNNING if len(self.github.pulls) == 1 else (Check("tests", "stopped"),) if stopped[0] else PASSED
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "todo"} and self.phase() == "waiting"), self.h.notices())
        self.assertEqual((live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("ahead"), None)
        stopped[0] = False
        self.book.reply(1, "It runs now")
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done"}), self.h.notices())
        self.assertEqual((self.built(), len(self.github.pulls), self.news()), ([PIER, BELL, PIER, BELL], 2, [PIER, BELL]))
        self.assertIn("“Light the pier” is merged, and overseer/ring-the-bell goes on from there. Both changed NEWS.txt, so the agent brings that together first", self.h.notices())
        self.assertEqual(git(self.h.origin, "show", "main:NEWS.txt").splitlines()[1], git(self.h.origin, "show", f"{self.heads[1][1]}:NEWS.txt").splitlines()[1])

    def test_a_check_that_fails_for_both_is_first_a_matter_of_the_first(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda sha: RUNNING if len(self.github.pulls) == 1 else FAILED if sha == self.heads[1][0] else PASSED
        self.says[2] = lambda sha: FAILED if sha == self.heads[2][0] else PASSED
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.built(), [PIER, BELL, PIER])  # the second needed nothing of its own

    def test_a_check_that_fails_only_for_the_second(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.says[2] = lambda sha: FAILED if sha == self.heads[2][0] else PASSED
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built(), len(self.github.pulls)), ([PIER, BELL, BELL], 2))
        self.assertIn("AssertionError: the lamp is off", [text for _p, role, text in self.h.prompts if role.startswith("implement")][-1])

    def test_a_comment_on_the_second_is_read_before_it_is_merged(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        said: List[bool] = []

        def checks(_sha: str) -> Tuple[Check, ...]:
            if len(self.github.pulls) < 2:
                return RUNNING
            if not said:
                said.append(True)
                self.book.comment(2, "Softer, please")
            return PASSED

        self.says[1] = checks
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.built(), [PIER, BELL, BELL])
        self.assertIn("Softer, please", [text for _p, role, text in self.h.prompts if role.startswith("implement")][-1])

    def test_a_run_that_was_stopped_looks_at_both_again(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.says[1] = self.says[2] = lambda _sha: RUNNING
        self.when[LAMP] = lambda: self.h.ov.handle_live_line("/stop")
        self.go(always=True)
        self.assertEqual(self.status(), {PIER: "doing", BELL: "doing", LAMP: "doing"}, self.h.notices())
        for title in (PIER, BELL):
            self.assertIn(f"“{title}” is in its pull request, and not merged yet", self.h.notices())
        self.says.clear()
        self.when.clear()
        self.h.new_overseer(self.turn_with_news)
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(([len(heads) for heads in self.heads.values()], len(self.github.pulls)), ([1, 1, 1], 3))

    def test_what_went_wrong_in_the_background_is_done_again(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        broke: List[int] = []
        self.when[LAMP] = lambda: self.assertTrue(wait_for(lambda: bool(broke)))

        def merges(number: int, sha: str, said: Any = None) -> None:
            if number == 2 and not broke:
                broke.append(number)
                raise RuntimeError("the computer went to sleep")
            self.merge(number, sha, said)

        self.github.merge = merges  # type: ignore[method-assign]
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((broke, self.built()), ([2], [PIER, BELL, LAMP]))

    def test_github_may_be_away_when_the_second_is_merged(self) -> None:
        for got_through in (True, False):
            with self.subTest(got_through=got_through):
                self.setUp()
                self.plans = [a_plan(PIER, BELL)]
                look, tries, silent = self.github.look, [], []  # type: Any, List[int], List[int]

                def merges(number: int, sha: str, said: Any = None, there: bool = got_through, tries: List[int] = tries, silent: List[int] = silent) -> None:
                    if number == 2:
                        tries.append(number)
                    if number == 2 and len(tries) == 1:
                        silent.extend((1, 1))
                        if there:
                            self.merge(number, sha, said)
                        raise ForgeError("Pull request 2 was not merged: error connecting to api.github.com")
                    self.merge(number, sha, said)

                def looks(number: int, look: Any = look, silent: List[int] = silent) -> Pull:
                    if number == 2 and silent:
                        silent.pop()
                        raise ForgeError("GitHub does not show pull request 2: error connecting to api.github.com")
                    return look(number)

                self.github.merge, self.github.look = merges, looks  # type: ignore[method-assign]
                self.go(always=True)
                self.all_done(PIER, BELL)
                self.assertEqual((self.built(), len(self.github.merged_heads), [len(heads) for heads in self.heads.values()]), ([PIER, BELL], 2, [1, 1]))

    def test_one_that_was_not_merged_in_the_end_goes_on_from_what_github_has(self) -> None:
        self.plans = [a_plan(PIER, BELL)]

        def merges(number: int, sha: str, said: Any = None) -> None:
            if number == 2 and self.github.refuses:
                raise ForgeError(self.github.refuses)
            self.merge(number, sha, said)

        self.github.merge = merges  # type: ignore[method-assign]
        self.says[1] = lambda _sha: self.refuse_from_now_on() if len(self.github.pulls) > 1 else RUNNING
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "ready"}), self.h.notices())
        self.github.refuses = ""
        self.book.comment(2, "Softer, please")
        self.assertTrue(wait_for(lambda: self.status()[BELL] == "done"), self.h.notices())
        self.assertEqual((self.built(), self.news(), len(self.github.pulls)), ([PIER, BELL, BELL], [PIER, BELL], 2))

    def refuse_from_now_on(self) -> Tuple[Check, ...]:
        merge = self.merge

        def first_only(number: int, sha: str, said: Any = None) -> None:
            merge(number, sha, said)
            self.github.refuses = "Pull request 2 was not merged: a review is required"

        if not self.github.refuses and not self.github.merged_heads:
            self.merge = first_only
        return PASSED

    def test_one_without_a_change_of_its_own_needs_no_pull_request(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.says[1] = lambda _sha: PASSED if self.book.one_is_built() else RUNNING
        self.answers[BELL] = ["only:It rings already.\nOVERSEER_NEXT: DONE"]
        self.h.new_overseer(self.turn)
        self.go(always=True)
        self.assertEqual((self.status(), len(self.github.pulls)), ({PIER: "done", BELL: "done"}, 1), self.h.notices())
        self.assertIn("“Ring the bell” needed no change", self.h.notices())

    def test_when_the_user_merges_each_one_is_there_by_itself(self) -> None:
        self.book.choose(merge="you")
        self.plans = [a_plan(PIER, BELL)]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "ready", BELL: "ready"}), self.h.notices())
        self.assertEqual((self.shows[2], self.built()), (["feat: ring the bell"], [PIER, BELL]))

    def test_where_a_rebase_is_all_that_is_allowed_they_go_one_by_one(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.github.stacks = False
        self.says[1] = lambda _sha: PASSED if self.book.one_is_built() else RUNNING
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.shows[2], ["feat: ring the bell"])


if __name__ == "__main__":
    unittest.main()
