"""A run of stories whose checks run in a copy of the project: the agents go on, and nothing gets a pull request before it passed."""

from __future__ import annotations

import os
import pathlib
import re
import time
import unittest
from typing import Any, Callable, Dict, List
from unittest import mock

from overseer import live, story_loop
from overseer.elsewhere import add_computer
from overseer.forge import Pull
from overseer.providers import ProviderResult

from .helpers import REVIEW_ROLES, Harness, git, reply, wait_for
from .test_elsewhere import cut, fake_ssh
from .test_story_run import FAILED, PASSED, StoryCase, a_plan, title_in

PIER, BELL, LAMP = "Light the pier", "Ring the bell", "Paint the lamp"


class TestChecksMeanwhile(StoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.book.choose(deliver="pr", merge="overseer", checks="copy")
        self.ran, self.go_on = self.root / "checks.log", self.root / "go"
        self.when: Dict[str, Callable[[], object]] = {}  # by title: what happens while an agent builds it
        self.opened: List[str] = []  # what was built already when a pull request was opened
        opened, turn = self.github.open, self.turn

        def opens(**what: str) -> Pull:
            self.opened.append(f"{what['title']} after {len(self.built())}")
            return opened(**what)

        def builds(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and "nothing beyond it" in prompt:
                self.when.get(title_in(prompt), lambda: None)()
            return turn(h, provider, role, prompt, out)

        self.github.open = opens  # type: ignore[method-assign,assignment]
        self.builds = builds
        self.checks()

    def checks(self, command: str = "true", *, known: bool = True) -> None:
        """Each time that they run they note what is there."""
        whole = f"ls *-*.txt | tr '\\n' ' ' >> '{self.ran}'; pwd >> '{self.ran}'; {command}"
        self.h.new_overseer(self.builds, verify_command=whole)
        if known:
            self.book.tried_in_copy(whole, True)

    def held(self, name: str = "light-the-pier.txt", *, by: str = "ring-the-bell.txt") -> str:
        """Checks that wait, when only the first one is there."""
        return f"if [ -e {name} ] && [ ! -e {by} ]; then while [ ! -e '{self.go_on}' ]; do sleep 0.02; done; fi"

    def looked(self) -> List[str]:
        return [line.rpartition(" ")[0] for line in self.ran.read_text(encoding="utf-8").splitlines()] if self.ran.exists() else []

    def live(self, name: str) -> Any:
        return (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get(name)

    def all_done(self, *titles: str) -> None:
        self.assertEqual(self.status(), dict.fromkeys(titles, "done"), self.h.notices())
        self.assertEqual(git(self.h.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines(), ["main"])
        self.assertEqual((self.h.origin_ref(), git(self.h.repo, "status", "--porcelain")), (self.h.head(), ""))
        self.assertEqual(git(self.h.repo, "worktree", "list").count("\n"), 0)
        self.assertEqual([s["unchecked"] for s in self.book.read()["stories"]], [""] * len(titles))

    def test_the_next_story_is_built_while_they_run(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks(self.held())
        seen: List[Any] = []

        def meanwhile() -> None:
            [at] = self.live("copies")
            seen.append((len(self.github.pulls), (at["story"], at["state"], time.time() - at["since"] < 60), self.live("place"), self.live("ci"), [(one["story"], one["pull"]) for one in self.live("ahead") or []]))
            self.go_on.touch()

        self.when[BELL] = meanwhile
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(seen, [(0, (1, "running", True), "copy", False, [(1, 0)])])
        self.assertEqual((self.built(), len(self.h.review_prompts())), ([PIER, BELL], 2))
        self.assertIn("The checks of “Light the pier” are not over. Meanwhile the next story is built", self.h.notices())
        self.assertIn("The checks of “Light the pier” passed", self.h.notices())
        self.assertEqual(git(self.h.origin, "log", "--reverse", "--format=%s", "main~2..main").splitlines(), [PIER, git(self.h.origin, "log", "-1", "--format=%s", "main")])
        self.assertIn("passed before this was opened", str(self.github.pulls[1]["body"]))
        self.assertNotIn(str(self.h.repo), [line.rpartition(" ")[2] for line in self.ran.read_text(encoding="utf-8").splitlines()])

    def an_epic_added_during(self, *stories: str) -> List[str]:
        """The user adds one while the first story is built. Returns how that story was when an agent wrote the epic out."""
        self.plans = [a_plan(*stories), a_plan(LAMP)]
        self.when = {PIER: lambda: self.book.add_epic("The fair")}
        seen: List[str] = []
        builds = self.builds

        def plans(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "plan" and "**The fair**" in prompt.partition("### The epics to write")[2]:
                seen.append(self.status()[PIER])
                self.go_on.touch()
            return builds(h, provider, role, prompt, out)

        self.builds = plans
        self.checks(f"n=0; while [ -e light-the-pier.txt ] && [ ! -e '{self.go_on}' ] && [ $n -lt 300 ]; do sleep 0.02; n=$((n + 1)); done")
        self.go(always=True)
        self.all_done(*stories, LAMP)
        return seen

    def test_an_epic_is_written_out_while_they_run(self) -> None:
        self.assertEqual(self.an_epic_added_during(PIER, BELL), ["doing"], self.h.notices())

    def test_an_epic_is_written_out_while_they_run_when_no_story_is_left(self) -> None:
        self.assertEqual(self.an_epic_added_during(PIER), ["doing"], self.h.notices())

    def test_a_story_that_passed_goes_on_top_of_what_was_merged_as_it_is(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.checks(self.held("ring-the-bell.txt", by="paint-the-lamp.txt"))
        self.when[LAMP] = lambda: (self.assertTrue(wait_for(lambda: self.status()[PIER] == "done")), self.go_on.touch())
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((self.built(), len(self.h.review_prompts())), ([PIER, BELL, LAMP], 3))
        self.assertEqual(git(self.h.origin, "log", "--reverse", "--format=%an %s", "main~3..main~1").splitlines()[1].split(" ", 1)[1], "Ring the bell")
        self.assertNotIn("goes to CI again", self.h.notices())

    def answered_meanwhile(self, notes: str) -> List[str]:
        """The second story has a branch from before the first one, and both write in the same file. Returns how the first one was
        when an agent brought them together."""
        (self.h.repo / notes).write_text("Notes\n", encoding="utf-8")
        git(self.h.repo, "add", notes)
        git(self.h.repo, "commit", "-qm", "docs: notes")
        git(self.h.repo, "push", "-q", "origin", "main")
        for title in (BELL, PIER):
            self.book.add(title)
        self.plans, self.answers[BELL], again, builds = [], ["only:OVERSEER_NEXT: PAUSE_FOR_USER: High or low?"], [], self.builds

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            title, path = title_in(prompt) if role.startswith("implement") else "", h.repo / notes
            if title and "conflict markers" in prompt:
                again.append(self.status()[PIER])
                self.go_on.touch()
                path.write_text(f"Notes\n{PIER}\n{BELL}\n", encoding="utf-8")
            elif title and not self.answers.get(title):
                path.write_text(f"{path.read_text(encoding='utf-8')}{title}\n", encoding="utf-8")
                if title == BELL and notes.endswith(".md"):
                    self.go_on.touch()
            if title == PIER:
                self.book.reply(1, "Low")
            return builds(h, provider, role, prompt, out)

        self.builds = writes
        self.checks(f"cat {notes} | tr '\\n' ' ' >> '{self.ran}.notes'; n=0; while ! grep -q '{BELL}' {notes} && [ ! -e '{self.go_on}' ] && [ $n -lt 300 ]; do sleep 0.02; n=$((n + 1)); done")
        self.go(always=True)
        self.all_done(BELL, PIER)
        self.assertEqual(git(self.h.repo, "show", f"origin/main:{notes}"), f"Notes\n{PIER}\n{BELL}", self.h.notices())
        self.assertEqual(self.opened, [f"{PIER} after {len(self.built())}", f"{BELL} after {len(self.built())}"])  # each once
        self.assertIn(f"Notes {PIER} {BELL} ", pathlib.Path(f"{self.ran}.notes").read_text(encoding="utf-8"))  # they were checked together
        return again

    def test_what_clashes_with_a_story_in_its_checks_goes_to_an_agent_at_once(self) -> None:
        self.assertEqual(self.answered_meanwhile("notes.txt"), ["doing"], self.h.notices())

    def test_notes_that_both_only_added_to_go_to_nobody(self) -> None:
        self.assertEqual(self.answered_meanwhile("notes.md"), [])
        self.assertEqual((self.built(), len(self.h.review_prompts())), ([BELL, PIER, BELL], 2), self.h.notices())
        self.assertIn("Both added something to notes.md, and it has all of that now", self.h.notices())

    def test_nothing_that_fails_gets_a_pull_request(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks("if [ -e light-the-pier.txt ] && [ ! -e mended.txt ]; then echo the lamp is off; exit 4; fi")
        left: List[str] = []

        def mends() -> None:
            if self.built().count(PIER) > 1:
                (self.h.repo / "mended.txt").write_text("1\n", encoding="utf-8")
                printed, copy = re.findall(r"`(/[^`]*/copies/[^`]*)`", self.h.prompts[-1][2])
                left.extend([pathlib.Path(printed).read_text(encoding="utf-8"), *sorted(one.name for one in pathlib.Path(copy).glob("*-*.txt"))])

        self.when[PIER] = mends
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built().count(PIER), left[:2]), (2, ["the lamp is off\n", "light-the-pier.txt"]))
        again = [text for _p, role, text in self.h.prompts if role.startswith("implement") and "nothing beyond it" in text and title_in(text) == PIER][1]
        self.assertIn("the checks do not pass", again)
        self.assertIn("the lamp is off", again)
        self.assertIn("mended.txt", self.h.origin_files())
        self.assertTrue(all(int(one.rpartition(" ")[2]) > 1 for one in self.opened), self.opened)
        self.assertIn("The checks of “Light the pier” failed: exit 4", self.h.notices())

    def test_a_story_on_top_of_one_that_fails_waits_for_it(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks(f"{self.held()}; if [ -e light-the-pier.txt ] && [ ! -e mended.txt ]; then exit 4; fi")
        self.when[PIER] = lambda: (self.h.repo / "mended.txt").write_text("1\n", encoding="utf-8") if self.built().count(PIER) > 1 else None
        self.when[BELL] = lambda: (self.go_on.touch(), self.assertTrue(wait_for(lambda: any(one["back"] for one in self.live("ahead") or []))))
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.built(), [PIER, BELL, PIER])
        self.assertIn("“Light the pier” goes back to an agent after this story. The checks do not pass", self.h.notices())

    def test_nobody_reviews_or_builds_before_they_passed_once_in_a_copy(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks(known=False)
        self.go(always=True)
        self.all_done(PIER, BELL)
        book = self.book.read()
        self.assertEqual((book["copy"], self.live("place")), ({"command": self.h.ov.config.verify_command, "works": True}, "copy"))
        self.assertEqual(len(self.looked()), 2)

    def test_checks_that_need_the_folder_of_the_project_run_there(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks(f"test \"$(pwd -P)\" = '{self.h.repo.resolve()}'", known=False)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.book.read()["copy"], {"command": self.h.ov.config.verify_command, "works": False})
        self.assertEqual(len(self.looked()), 3)  # both places for the first story
        self.assertEqual(self.built(), [PIER, BELL])
        self.assertIn("The checks fail in a copy of the project and pass here. So they go on here, before the review", self.h.notices())
        self.book.choose(checks="copy")
        self.assertIsNone(self.book.read()["copy"])

    def test_they_run_on_another_computer(self) -> None:
        fake_ssh(self.root)
        patched = mock.patch.dict(os.environ, {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"})
        patched.start()
        self.addCleanup(patched.stop)
        add_computer("PC", "pc")
        self.plans = [a_plan(PIER, BELL)]
        self.checks(self.held())
        self.book.choose(on="PC")
        seen: List[Any] = []

        def meanwhile() -> None:
            self.assertTrue(wait_for(lambda: self.ran.exists()))
            seen.extend([self.live("copies")[0]["on"], self.live("place")])
            (self.root / "away").touch()  # it goes away in the middle, which its connection notices
            cut(self.root)
            self.assertTrue(wait_for(lambda: self.live("away") and [one["on"] for one in self.live("copies") or ()] == [""]))  # it tells the one and then the other
            seen.extend([self.live("away")["on"], self.live("copies")[0]["on"]])
            (self.root / "away").unlink()
            self.go_on.touch()

        self.when[BELL] = meanwhile
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((seen, self.live("away")), (["PC", "copy", "PC", ""], None))
        said = self.h.notices()
        for text in ("The checks run on PC, and the agents go on meanwhile", "The checks run here for now, because PC cannot run them: the connection ended before the checks did", "The checks of “Ring the bell” passed on PC"):
            self.assertIn(text, said)

    def test_they_say_why_they_run_in_the_project(self) -> None:
        self.plans = [a_plan(PIER)]
        self.book.tried_in_copy(self.h.ov.config.verify_command, False)
        self.go(always=True)
        self.all_done(PIER)
        self.assertIn("The checks run here and not in a copy, because they failed in a copy before, and passed here", self.h.notices())
        self.assertEqual((self.looked(), self.live("place"), self.live("copies")), (["light-the-pier.txt"], "here", None))

    def test_whether_there_is_ci_is_known_from_what_is_merged(self) -> None:
        repo = self.h.repo
        workflow = repo / ".github" / "workflows" / "ci.yml"
        loop = story_loop.StoryLoop(self.h.ov)
        loop._base, loop._remote = "main", "origin"

        def on(branch: str, triggers: str) -> None:
            git(repo, "checkout", "-q", branch)
            workflow.parent.mkdir(parents=True, exist_ok=True)
            workflow.write_text(f"on: {triggers}\n", encoding="utf-8")
            git(repo, "add", ".github")
            git(repo, "commit", "-qm", triggers)
            git(repo, "push", "-q", "origin", branch)

        self.assertFalse(loop._has_ci())
        git(repo, "branch", "-q", "before")
        on("main", "pull_request")
        self.assertTrue(loop._has_ci("before"))  # the base got one after the story began
        git(repo, "branch", "-q", "story", "main")
        on("main", "workflow_dispatch")
        self.assertFalse(loop._has_ci("story"))  # and lost it, although the branch still has it
        git(repo, "branch", "-q", "other", "main")
        on("other", "[pull_request, push]")
        self.assertTrue(loop._has_ci("other"))  # the story brings it

    def test_what_a_run_did_not_wait_for_is_checked_by_the_next(self) -> None:
        self.plans = [a_plan(PIER)]
        self.checks(self.held())
        thread = self.in_background()
        self.assertTrue(wait_for(lambda: self.phase() == "verify" and self.live("cause") == "checks", 60), self.h.notices())
        self.h.ov.handle_live_line("/stop")
        thread.join(30)
        self.assertEqual((self.github.pulls, self.book.read()["stories"][0]["unchecked"] != ""), ({}, True))
        self.assertIn("“Light the pier” is built, and its checks have not passed yet", self.h.notices())
        self.assertEqual(git(self.h.repo, "worktree", "list").count("\n"), 0)
        self.go_on.touch()
        self.checks(self.held())
        self.go(always=True)
        self.all_done(PIER)
        self.assertEqual((self.built(), len(self.h.review_prompts()), len(self.looked())), ([PIER], 1, 2))

    def test_what_passed_before_a_run_began_again_goes_before_other_work(self) -> None:
        self.plans = [a_plan(PIER)]
        self.checks(self.held())
        thread = self.in_background()
        self.assertTrue(wait_for(lambda: self.phase() == "verify" and self.live("cause") == "checks", 60), self.h.notices())
        self.h.ov.handle_live_line("/stop")
        thread.join(30)
        self.go_on.touch()
        self.book.update(1, unchecked="")
        self.book.update(self.book.add(BELL)["id"], status="doing", began=1.0)  # which was begun before it
        self.checks()
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.opened, [f"{PIER} after 1", f"{BELL} after 2"])

    def test_when_nothing_is_to_be_fixed_they_run_once_more_here(self) -> None:
        self.plans = [a_plan(PIER)]
        self.checks(f"test \"$(pwd -P)\" = '{self.h.repo.resolve()}'")
        turn = self.builds

        def finds_nothing(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and self.built().count(PIER) > 1:
                return reply(provider, role, out, "Nothing is wrong with it.\nOVERSEER_NEXT: DONE\n")
            return turn(h, provider, role, prompt, out)

        command = self.h.ov.config.verify_command
        self.h.new_overseer(finds_nothing, verify_command=command)
        self.go(always=True)
        self.all_done(PIER)
        self.assertIn("The agent found nothing to fix, so the checks run once more, here", self.h.notices())

    def test_a_reviewer_does_not_wait_for_them(self) -> None:
        self.plans = [a_plan(PIER)]
        self.checks(self.held())
        turn = self.builds

        def reviews(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                self.go_on.touch()
            return turn(h, provider, role, prompt, out)

        command = self.h.ov.config.verify_command
        self.h.new_overseer(reviews, verify_command=command)
        self.go(always=True)
        self.all_done(PIER)
        self.assertIn("do not reject the work because their result is missing", self.h.review_prompts()[0])

    def test_one_story_at_a_time_is_merged_too(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks("sleep 0.5")
        self.go()
        self.book.approve()
        self.go()
        self.assertEqual(self.status(), {PIER: "done", BELL: "todo"}, self.h.notices())

    def test_ci_comes_after_them(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks(self.held())
        self.when[BELL] = self.go_on.touch
        seen: List[int] = []
        self.github.checks = lambda number, sha: seen.append(number) or (FAILED if number == 1 and self.built().count(PIER) < 2 else PASSED)  # type: ignore[func-returns-value]
        with mock.patch.object(story_loop.StoryLoop, "_has_ci", lambda *_: True):
            self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built().count(PIER), 1 in seen), (2, True))
        self.assertIn("CI does not pass: tests", self.h.notices())

    def test_the_user_may_merge_them(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.book.choose(merge="you")
        self.checks(self.held())
        self.when[BELL] = self.go_on.touch
        thread = self.in_background()
        self.assertTrue(wait_for(lambda: set(self.status().values()) == {"ready"}, 60), self.h.notices())
        self.h.ov.handle_live_line("/stop")
        thread.join(30)
        self.assertEqual(sorted(str(pull["title"]) for pull in self.github.pulls.values()), [PIER, BELL])

    def test_a_comment_sends_back_what_waits_for_its_checks(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks(self.held())
        self.when[BELL] = lambda: (self.book.comment(1, "Make it green"), self.assertTrue(wait_for(lambda: any(one["back"] for one in self.live("ahead") or []))), self.go_on.touch())
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.built(), [PIER, BELL, PIER])
        self.assertTrue(all(int(one.rpartition(" ")[2]) == 3 for one in self.opened), self.opened)


if __name__ == "__main__":
    unittest.main()
