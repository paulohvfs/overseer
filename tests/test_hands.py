"""Several agents that build stories at the same time, each in a worktree of its own."""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import threading
import time

from typing import Any, Callable, Dict, List, Optional
from unittest import mock

from overseer import costs, hand_loop, hands, history, live, panel, story_loop
from overseer.config import told_of
from overseer.decisions import DecisionStore, _question_digest
from overseer.providers import ProviderResult
from overseer.quotas import ProviderQuota, WindowQuota
from overseer.state import _pid_alive
from overseer.stories import questions_of, slug
from overseer.team import Team, save_team

from .helpers import Harness, git, reply, system_path, wait_for
from .test_story_run import StoryCase, a_plan, title_in

PIER, BELL, LAMP = "Light the pier", "Ring the bell", "Paint the lamp"
BEAM = {"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}, {"id": "amber", "text": "Amber"}]}


class InProcess:
    """The program of a hand as a thread, so that its agents are functions of the test."""

    def __init__(self, case: "HandCase", root: pathlib.Path, told: Dict[str, Any]) -> None:
        self.h = case.h.in_worktree(root)
        self.h.calls, self.h.prompts = case.h.calls, case.h.prompts
        self.h.new_overseer(case.builds, verify_command=case.command, **case.settings)
        self.code: Optional[int] = None
        self._thread = threading.Thread(target=self._run, args=(told,), daemon=True)
        case.programs.append(self)
        self._thread.start()

    def _run(self, told: Dict[str, Any]) -> None:
        self.code = 3
        self.code = hand_loop.work(self.h.ov, told)

    def poll(self) -> Optional[int]:
        return None if self._thread.is_alive() else self.code

    def end(self) -> None:
        self._thread.join(10)


class HandCase(StoryCase):
    command = "true"

    def setUp(self) -> None:
        super().setUp()
        self.programs: List[InProcess] = []
        self.settings: Dict[str, Any] = {}
        self.when: Dict[str, Callable[[Harness, str], object]] = {}  # by title: what happens while an agent builds it
        self.who: Dict[str, List[str]] = {}
        turn = self.turn

        def builds(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            pathlib.Path(f"{out}.log").touch()
            if role.startswith("implement") and "nothing beyond it" in prompt:
                self.who.setdefault(title_in(prompt), []).append(provider)
                self.when.get(title_in(prompt), lambda _h, _p: None)(h, prompt)
            return turn(h, provider, role, prompt, out)

        self.builds = builds
        for module, name, value in ((hands, "_Process", lambda root, told: InProcess(self, root, told)), (hand_loop, "FETCH_AGAIN_SECONDS", 0.05), ):
            patched = mock.patch.object(module, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        tick = mock.patch("overseer.story_loop.HANDS_LOOK_SECONDS", 0.02)
        tick.start()
        self.addCleanup(tick.stop)
        self.book.choose(deliver="pr", merge="overseer", checks="copy", agents=2)
        self.checks()

    def checks(self, command: str = "true") -> None:
        self.command = command
        self.h.new_overseer(self.builds, verify_command=command, **self.settings)
        self.book.tried_in_copy(command, True)

    def together(self, *titles: str) -> List[str]:
        """Each of these waits until an agent works on all of them. Returns those that did not wait in vain."""
        there, met = set(), []

        def meets(title: str) -> Callable[[Harness, str], None]:
            def wait(_h: Harness, _prompt: str) -> None:
                there.add(title)
                if wait_for(lambda: there.issuperset(titles)):
                    met.append(title)

            return wait

        self.when.update({title: meets(title) for title in titles})
        return met

    def all_done(self, *titles: str) -> None:
        said = self.h.notices() + "".join(f"\n--- hand\n{one.h.notices()}" for one in self.programs)
        self.assertEqual(self.status(), dict.fromkeys(titles, "done"), said)
        self.assertEqual(git(self.h.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines(), ["main"], said)
        self.assertEqual((self.h.origin_ref(), git(self.h.repo, "status", "--porcelain")), (self.h.head(), ""), said)
        self.assertEqual([(s["unchecked"], s["hand"], s["beside"], s["upon"], s["joins"]) for s in self.book.read()["stories"]], [("", 0, False, None, None)] * len(titles))


class TestHands(HandCase):
    def test_two_stories_are_built_at_the_same_time(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        met = self.together(PIER, BELL)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(sorted(met), [PIER, BELL])
        self.assertNotEqual(self.who[PIER], self.who[BELL])  # not the same agent twice while there is another one
        self.assertTrue({"light-the-pier.txt", "ring-the-bell.txt"}.issubset(self.h.origin_files()))
        self.assertEqual(len(self.h.review_prompts()), 2)
        self.assertEqual(live.known_projects(), [])
        self.assertEqual(self.h.notices().count("Following PLAN.md"), 1)
        self.assertIn(f"The story “{PIER}” begins", self.h.notices())
        ended = self.h.out.getvalue().split("── Done ")[1]
        self.assertIn("  2 steps, 2 commits, all approved and pushed.", ended)
        self.assertEqual((ended.count("built 1"), ended.count("reviewed 1"), ended.count("planned")), (2, 2, 1), ended)

    def test_the_run_takes_another_agent_than_one_that_writes_beside_it(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.checks("[ ! -e light-the-pier.txt ] || [ -e mended.txt ]")
        again = lambda: len(self.who.get(PIER, [])) > 1  # noqa: E731
        self.when = {BELL: lambda _h, _p: self.assertTrue(wait_for(again, 30)), PIER: lambda h, _p: again() and (h.repo / "mended.txt").write_text("1\n", encoding="utf-8")}
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((len(self.who[PIER]), len(self.who[BELL])), (2, 1))
        self.assertNotEqual(self.who[PIER][1], self.who[BELL][0])

    def test_one_agent_writes_two_stories_at_once_and_the_third_only_when_nobody_else_can(self) -> None:
        roots = [self.h.repo, *(hands.hand_root(self.h.repo, n) or self.h.repo for n in (1, 2, 3))]
        for root, who, role in zip(roots, ("claude", "codex", "codex", "claude"), ("review", "implement", "implement", "implement")):
            (root / ".overseer").mkdir(parents=True, exist_ok=True)
            (root / ".overseer" / live.LIVE_NAME).write_text(json.dumps({"phase": "turn", "provider": who, "role": role, "pid": os.getpid()}), encoding="utf-8")
        self.assertEqual(hands.at_work(self.h.repo, roots[3]), {"claude": 0, "codex": 2})
        room = {name: ProviderQuota(name, "available", WindowQuota(used, time.time() + 3600), WindowQuota(used, time.time() + 86400)) for name, used in (("claude", 80.0), ("codex", 10.0), ("antigravity", 60.0))}

        def goes_to(others: Dict[str, int], *names: str, role: str = "implement") -> Optional[str]:
            self.h.ov.others = lambda: others
            return self.h.ov._pick_provider(role=role, quotas={name: room[name] for name in names or room}, excluded=set(), pinned="", preferred=["codex"], now=time.time())[0]

        self.assertEqual(goes_to({"codex": 1}), "codex")  # it goes on with its own work
        self.assertEqual(goes_to({"codex": 2}), "antigravity")
        self.assertEqual(goes_to({"codex": 2, "antigravity": 1}), "claude")
        self.assertEqual(goes_to({"codex": 2, "claude": 1, "antigravity": 1}), "antigravity")
        self.assertEqual(goes_to({"codex": 2}, "codex"), "codex")
        self.assertEqual(goes_to({"codex": 2}, role="review"), "codex")  # a review is no story that it writes

    def fixes(self, meets: Callable[[Harness, str], object], *, checks: str = "[ ! -e light-the-pier.txt ] || [ -e mended.txt ]") -> List[str]:
        """The checks of the pier fail. `meets` is what happens in each turn that fixes that. Returns the worktrees of these turns."""
        self.plans = [a_plan(PIER, BELL)]
        self.checks(checks)
        places: List[str] = []

        def pier(h: Harness, prompt: str) -> None:
            if "the checks do not pass" in prompt:
                places.append(str(h.repo))
                meets(h, prompt)

        self.when = {PIER: pier, BELL: lambda _h, _p: self.assertTrue(wait_for(lambda: bool(places), 30))}
        return places

    def mend(self, h: Harness, text: str = "1") -> None:
        (h.repo / "mended.txt").write_text(f"{text}\n", encoding="utf-8")

    def test_what_is_built_is_merged_while_an_agent_fixes_failed_checks(self) -> None:
        merged: List[bool] = []

        def meets(h: Harness, prompt: str) -> None:
            merged.append(wait_for(lambda: self.status()[BELL] == "done", 30))
            merged.extend(pathlib.Path(path).exists() for path in re.findall(r"`(/[^`]*/copies/[^`]*)`", prompt))
            self.mend(h)

        places = self.fixes(meets)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((merged, len(places), str(self.h.repo) in places), ([True, True, True], 1, False))
        self.assertIn("mended.txt", self.h.origin_files())

    def test_failed_checks_of_a_story_with_another_one_on_top_of_it(self) -> None:
        begun, go_on = self.h.root / "begun", self.h.root / "go-on"
        wait = f"if [ -e light-the-pier.txt ] && [ ! -e ring-the-bell.txt ]; then touch {begun}; until [ -e {go_on} ]; do sleep 0.05; done; fi"
        places = self.fixes(lambda h, _p: self.mend(h), checks=f"{wait}; [ ! -e light-the-pier.txt ] || [ -e mended.txt ]")
        self.when[BELL] = lambda _h, _p: self.assertTrue(wait_for(begun.exists, 60))  # it is the second one, however fast it is
        on_top = lambda: any(s["title"] == BELL and s["upon"] for s in self.book.read()["stories"])  # noqa: E731
        met: List[bool] = []
        thread = threading.Thread(target=lambda: (met.append(wait_for(on_top, 60)), go_on.touch()))
        thread.start()
        self.go(always=True)
        thread.join()
        self.all_done(PIER, BELL)
        self.assertEqual((met, len(places), str(self.h.repo) in places), ([True], 1, False))

    def test_when_the_agent_finds_nothing_to_fix_the_checks_run_in_the_project(self) -> None:
        places, builds = [], self.builds

        def finds_nothing(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and "the checks do not pass" in prompt:
                places.append(str(h.repo))
                return reply(provider, role, out, "Nothing is wrong with it.\nOVERSEER_NEXT: DONE\n")
            return builds(h, provider, role, prompt, out)

        self.builds, self.plans = finds_nothing, [a_plan(PIER, BELL)]
        self.checks(f"[ ! -e light-the-pier.txt ] || [ \"$(pwd -P)\" = '{self.h.repo.resolve()}' ]")
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((len(places), str(self.h.repo) in places), (1, False))
        self.assertIn("The agent found nothing to fix, so the checks run once more, here", self.h.notices())

    def test_checks_that_go_on_failing_leave_the_story_to_the_user(self) -> None:
        places = self.fixes(lambda h, _p: self.mend(h, str(len(places))), checks="[ ! -e light-the-pier.txt ]")
        with mock.patch.object(story_loop, "MAX_CI_FIXES", 2):
            self.in_background()
            self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"}, 80), self.h.notices())
        [pier] = [s for s in self.book.read()["stories"] if s["title"] == PIER]
        self.assertEqual((pier["why"], pier["mends"], len(places)), ("The checks still fail after 2 fixes", None, 2), self.h.notices())

    def test_after_a_stop_failed_checks_are_fixed_where_that_was_begun(self) -> None:
        def meets(h: Harness, prompt: str) -> None:
            if len(places) == 1:
                self.h.ov.handle_live_line("/stop")
                self.assertTrue(wait_for(h.ov._stop_is_requested))
            else:
                self.mend(h)
                self.assertNotIn("/copies/", prompt)  # they are gone with the run before

        places = self.fixes(meets)
        self.go(always=True)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((len(places), len(set(places)), str(self.h.repo) in places), (2, 1, False))

    def test_an_agent_brings_together_what_both_changed(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        brought = self.h.root / "brought-together"
        self.checks(f"until [ -e {brought} ]; do sleep 0.05; done")  # so that the first is not merged before
        met = self.together(PIER, BELL)
        again: List[str] = []

        def notes(title: str) -> None:
            before = self.when[title]

            def writes(h: Harness, prompt: str) -> None:
                path = h.repo / "NOTES.txt"
                if "conflict markers" in prompt:
                    again.append(prompt)
                    path.write_text(f"{PIER}\n{BELL}\n", encoding="utf-8")
                    brought.touch()
                    return
                before(h, prompt)
                path.write_text(f"{title}\n", encoding="utf-8")

            self.when[title] = writes

        notes(PIER), notes(BELL)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((sorted(met), len(again)), ([PIER, BELL], 1), self.h.notices())
        self.assertIn("`NOTES.txt`", again[0])
        self.assertIn("was built at the same time as this story and goes before it", again[0])
        self.assertEqual(git(self.h.origin, "show", "main:NOTES.txt").splitlines(), [PIER, BELL])
        self.assertEqual(len(self.h.review_prompts()), 3)

    def test_what_both_only_added_to_needs_no_agent(self) -> None:
        self.settings = {"decisions_dir": "decisions"}
        for name, text in (("NOTES.md", "# Done\n\n- The bay\n"), ("decisions/decisions.json", "[]\n")):
            (self.h.repo / name).parent.mkdir(exist_ok=True)
            (self.h.repo / name).write_text(text, encoding="utf-8")
        git(self.h.repo, "add", "NOTES.md", "decisions")
        git(self.h.repo, "commit", "-qm", "docs: notes")
        git(self.h.repo, "push", "-q", "origin", "main")
        self.plans = [a_plan(PIER, BELL)]
        self.checks()
        met = self.together(PIER, BELL)

        def adds(title: str) -> None:
            before = self.when[title]

            def writes(h: Harness, prompt: str) -> None:
                before(h, prompt)
                with (h.repo / "NOTES.md").open("a", encoding="utf-8") as file:
                    file.write(f"- {title}\n")
                (h.repo / "decisions" / "decisions.json").write_text(json.dumps([{**BEAM, "id": slug(title), "title": f"{title}, but how?"}], indent=2) + "\n", encoding="utf-8")

            self.when[title] = writes

        adds(PIER), adds(BELL)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((sorted(met), len(self.h.review_prompts())), ([PIER, BELL], 2), self.h.notices())
        self.assertEqual(sorted(git(self.h.origin, "show", "main:NOTES.md").splitlines()[2:]), ["- Light the pier", "- Ring the bell", "- The bay"])
        asked = DecisionStore(self.h.repo, decisions_dir="decisions").load_items()
        self.assertEqual({self.book.read()["asks"][_question_digest(item)]: item["id"] for item in asked}, {1: "light-the-pier", 2: "ring-the-bell"})  # each is its own
        self.assertIn("Both added something to", self.h.notices())

    def test_more_agents_begin_while_the_only_one_works(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.book.choose(agents=1)
        begun: List[bool] = []

        def alone(h: Harness, _prompt: str) -> None:
            self.assertEqual((h.repo, self.programs), (self.h.repo, []))
            self.book.choose(agents=2)
            begun.append(wait_for(lambda: {BELL, LAMP}.issubset(self.built()), 30))  # one after the other in the hand

        self.when[PIER] = alone
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((begun, len(self.programs)), ([True], 2), self.h.notices())
        self.assertNotEqual(self.who[PIER], self.who[BELL])
        self.assertEqual(len(self.h.review_prompts()), 3)  # what the others committed meanwhile is not taken for a part of its work
        self.assertNotIn("in another worktree", self.h.notices())

    def with_the_run_busy(self, agents: int, until: Callable[[], bool]) -> List[str]:
        """What is built beside the first story, which the run has itself, while its agent works on that."""
        others = [f"Hang flag {n}" for n in range(1, 8)]
        self.plans = [a_plan(PIER, *others)]
        self.book.choose(agents=1)
        found: List[str] = []

        def slow(_h: Harness, _prompt: str) -> None:
            self.book.choose(agents=agents)
            wait_for(until, 30)
            time.sleep(0.5)  # for one more, which should not begin
            found.extend(title for title in self.built() if title != PIER)
            self.h.ov.handle_live_line("/stop")

        self.when[PIER] = slow
        self.go(always=True)
        return found

    def waiting(self) -> int:
        return sum(s["stage"] == "later" for s in self.book.read()["stories"])

    def test_more_stories_may_wait_for_the_run_when_more_agents_build(self) -> None:
        held = "“Hang flag 1” and “Hang flag 2” are built, and can only go on once the agent is done with “Light the pier”. No other story begins before that"
        self.assertEqual(len(self.with_the_run_busy(2, lambda: self.waiting() >= 2 and held in self.h.notices())), 2, self.h.notices())
        self.assertEqual(self.h.notices().count(held), 1, self.h.notices())

    def test_with_three_agents_four_stories_may_wait(self) -> None:
        self.assertIn(len(self.with_the_run_busy(3, lambda: self.waiting() >= 4)), (4, 5), self.h.notices())  # both may have begun one at the same time

    def test_what_one_that_began_meanwhile_commits_is_its_own(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.book.choose(agents=1)
        made: List[str] = []
        of_the_run: List[str] = []
        holds = self.h.ov._hold_new_commits

        def after_a_turn(*asked: Any, **more: Any) -> str:
            head = holds(*asked, **more)
            of_the_run.extend(self.h.ov.store.get_agent_commits())
            return head

        def commits(h: Harness, _prompt: str) -> None:
            (h.repo / "bell.txt").write_text("It rings\n", encoding="utf-8")
            git(h.repo, "add", "bell.txt")
            git(h.repo, "commit", "--quiet", "-m", "Hang the bell")
            made.append(git(h.repo, "rev-parse", "HEAD"))
            self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 30), self.h.notices())

        def alone(_h: Harness, _prompt: str) -> None:
            self.book.choose(agents=2)
            self.assertTrue(wait_for(lambda: bool(made), 30))

        self.when = {PIER: alone, BELL: commits}
        with mock.patch.object(self.h.ov, "_hold_new_commits", after_a_turn):
            self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertTrue(of_the_run)
        self.assertNotIn(made[0], of_the_run)

    def test_the_story_of_the_run_is_not_given_away_when_its_agent_leaves_the_branch(self) -> None:
        self.plans = [a_plan(PIER)]
        self.book.choose(agents=1)

        def leaves(h: Harness, _prompt: str) -> None:
            here = h.ov.current_branch()
            git(h.repo, "switch", "--quiet", "--detach")
            self.book.choose(agents=2)
            wait_for(lambda: bool(self.programs), 1)
            git(h.repo, "switch", "--quiet", here)

        self.when[PIER] = leaves
        self.go(always=True)
        self.all_done(PIER)
        self.assertEqual(self.programs, [])

    def test_what_is_ready_is_merged_while_an_agent_still_works(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        merged: List[bool] = []
        self.when[BELL] = lambda _h, _p: merged.append(wait_for(lambda: self.status()[PIER] == "done", 30))
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(merged, [True])
        self.assertIn("overseer/ring-the-bell has what was merged into main since too", self.h.notices())
        self.assertEqual(len(self.h.review_prompts()), 2)  # git brought it together, so nobody reads it again

    def test_stories_that_need_no_change_keep_nobody_from_the_next_one(self) -> None:
        go_on, stage, there = self.h.root / "go", "Build a stage", (BELL, LAMP, "Hang the net")
        self.plans = [a_plan(PIER, *there, stage)]
        self.checks(f"n=0; while [ -e light-the-pier.txt ] && [ ! -e {go_on} ] && [ $n -lt 300 ]; do sleep 0.02; n=$((n + 1)); done")
        begun: List[str] = []

        def after_the_checks_began(_h: Harness, _prompt: str) -> None:
            self.assertTrue(wait_for(lambda: self.book.read()["stories"][0]["stage"] == "checks", 30))

        def next_one(_h: Harness, _prompt: str) -> None:
            begun.append(self.status()[PIER])
            go_on.touch()

        self.when = {**dict.fromkeys(there, after_the_checks_began), stage: next_one}
        self.answers = {title: ["only:It is there already.\nOVERSEER_NEXT: DONE"] for title in there}
        self.go(always=True)
        self.all_done(PIER, *there, stage)
        self.assertEqual(begun, ["doing"], self.h.notices())
        self.assertIn(f"“{BELL}” needed no change", self.h.notices())
        self.assertEqual(len(self.github.pulls), 2)

    def test_what_a_built_story_leaves_to_decide_does_not_go_with_its_branch(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        go_on = self.h.root / "go-on"
        self.settings = {"decisions_dir": "decisions"}
        self.checks(f"until [ -e {go_on} ]; do sleep 0.05; done")  # so that nothing is merged before
        project, seen = panel.Project(self.h.repo), []

        def asks(h: Harness, _prompt: str) -> None:
            for name, content in (("decisions/decisions.json", json.dumps([{**BEAM, "media": "art/beam.png"}]).encode("utf-8")), ("art/beam.png", b"PNG beam")):
                (h.repo / name).parent.mkdir(exist_ok=True)
                (h.repo / name).write_bytes(content)

        def answered(_h: Harness, _prompt: str) -> None:
            told = lambda: project._decisions(project._asks(), project.live())  # noqa: E731
            self.assertTrue(wait_for(lambda: bool(told()) and not (self.h.repo / "art").exists(), 30))
            [asked] = told()
            [shown] = project.media("beam")["groups"][0]["pieces"][0]["versions"]
            seen.extend([asked["title"], project.file(shown["image"], before=False)[0]])
            project.answer("beam", "white", "", asked["question"])
            seen.append([d["answer"] for d in told()])
            go_on.touch()

        self.when = {PIER: asks, BELL: answered}
        with mock.patch.object(panel.Project, "config", lambda _self: self.h.ov.config):
            self.go(always=True)
        said = self.h.notices() + "".join(f"\n--- hand\n{one.h.notices()}" for one in self.programs)
        self.assertEqual(seen, ["Which beam?", b"PNG beam", ["white"]], said)
        self.assertEqual(self.status(), dict.fromkeys((PIER, BELL, "Which beam? White"), "done"), said)
        self.assertEqual([s["leaves"] for s in self.book.read()["stories"]], [[]] * 3)

    def test_a_conflict_with_what_is_merged_goes_to_an_agent(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        again: List[str] = []

        def writes(title: str) -> Callable[[Harness, str], None]:
            def notes(h: Harness, prompt: str) -> None:
                if "conflict markers" in prompt:
                    again.append(prompt)
                elif title == BELL:
                    self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 30))
                (h.repo / "NOTES.txt").write_text(f"{PIER}\n{BELL}\n" if again else f"{title}\n", encoding="utf-8")

            return notes

        self.when = {PIER: writes(PIER), BELL: writes(BELL)}
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(len(again), 1)
        self.assertIn("other work was merged into main", again[0])
        self.assertEqual(git(self.h.origin, "show", "main:NOTES.txt").splitlines(), [PIER, BELL])

    def clash(self, meets: Callable[[Harness], object], lamp: Callable[[Harness, str], object] = lambda _h, _p: None) -> List[str]:
        """The bell is built beside the pier and writes in the same place. `meets` is what happens in each turn that brings them together,
        until it returns something. Returns the worktrees of these turns."""
        self.plans = [a_plan(PIER, BELL, LAMP)]
        places: List[str] = []

        def pier(h: Harness, _prompt: str) -> None:
            (h.repo / "NOTES.txt").write_text(f"{PIER}\n", encoding="utf-8")

        def bell(h: Harness, prompt: str) -> None:
            if "conflict markers" not in prompt:
                self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 30))
                (h.repo / "NOTES.txt").write_text(f"{BELL}\n", encoding="utf-8")
                return
            self.assertIn("<<<<<<<", (h.repo / "NOTES.txt").read_text(encoding="utf-8"))
            places.append(str(h.repo))
            if meets(h):
                (h.repo / "NOTES.txt").write_text(f"{PIER}\n{BELL}\n", encoding="utf-8")

        self.when = {PIER: pier, BELL: bell, LAMP: lamp}
        return places

    def test_what_is_built_is_merged_while_an_agent_brings_two_others_together(self) -> None:
        began, merged = threading.Event(), []

        def meets(_h: Harness) -> bool:
            began.set()
            merged.append(wait_for(lambda: self.status()[LAMP] == "done", 30))
            return True

        places = self.clash(meets, lambda _h, _p: self.assertTrue(began.wait(30)))
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((merged, str(self.h.repo) in places), ([True], False))
        self.assertEqual(git(self.h.origin, "show", "main:NOTES.txt").splitlines(), [PIER, BELL])
        first, again = (asked for asked in self.h.review_prompts() if title_in(asked) == BELL)
        self.assertNotIn("What was approved already", first)
        approved = re.search(r"as it was at `(\w+)`.*both had changed `NOTES\.txt`", again)
        self.assertIsNotNone(approved, again)
        self.assertEqual(git(self.h.repo, "show", f"{approved[1]}:NOTES.txt"), BELL)

    def test_what_nobody_reviewed_before_is_judged_whole_when_it_was_brought_together(self) -> None:
        save_team(self.h.repo, Team(False))
        self.clash(lambda _h: save_team(self.h.repo, Team(True)) or True)
        self.go(always=True)
        self.assertTrue(self.h.review_prompts())
        self.all_done(PIER, BELL, LAMP)
        self.assertFalse([asked for asked in self.h.review_prompts() if "What was approved already" in asked])

    def test_after_a_stop_two_stories_are_brought_together_where_that_was_begun(self) -> None:
        def meets(h: Harness) -> bool:
            if len(places) == 1:
                self.h.ov.handle_live_line("/stop")
                self.assertTrue(wait_for(h.ov._stop_is_requested))
            return len(places) > 1

        places = self.clash(meets)
        self.go(always=True)
        bell = next(s for s in self.book.read()["stories"] if s["title"] == BELL)
        self.assertEqual((bell["status"], bell["joins"], bell["hand"] > 0), ("doing", {"title": "", "files": ["NOTES.txt"], "approved": bell["joins"]["approved"]}, True))
        self.assertEqual(git(self.h.repo, "show", f"{bell['joins']['approved']}:NOTES.txt"), BELL)
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual((len(places), len(set(places)), str(self.h.repo) in places), (2, 1, False))
        self.assertEqual(git(self.h.origin, "show", "main:NOTES.txt").splitlines(), [PIER, BELL])

    def brings_together(self, **took: float) -> str:
        """Who gets the conflict, when the builds of these usually take that long."""
        for name, seconds in took.items():
            for n in range(3):
                ended = self.h.clock - 3600 * n
                costs.ended(self.h.ov.quotas()[name].measured_as, "build", ended, began=ended - seconds)
        self.test_a_conflict_with_what_is_merged_goes_to_an_agent()
        return self.who[BELL][-1]

    def test_a_quick_agent_gets_the_conflict_and_not_a_slow_one(self) -> None:
        self.assertEqual(self.brings_together(codex=900, antigravity=60), "antigravity")

    def test_with_others_as_quick_it_goes_where_it_always_went(self) -> None:
        self.assertEqual(self.brings_together(codex=100, antigravity=60), "codex")

    def test_each_waits_for_a_reviewer_with_what_it_built(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        save_team(self.h.repo, Team(None, {"codex": frozenset({"review"})}))
        self.h.ov.store.set_cooldown("antigravity", self.h.clock + 3600)
        with mock.patch("overseer.orchestrator.QUOTA_LOOK_SECONDS", 0.05):
            thread = threading.Thread(target=lambda: self.go(always=True), daemon=True)
            thread.start()
            waits = lambda: [w for w in hands.told_by(self.h.repo, hands.live_of(self.h.repo)) if w.get("cause") == "review" and w["phase"] == "waiting"]  # noqa: E731
            self.assertTrue(wait_for(lambda: len(waits()) == 2, 30.0), self.h.notices())
            self.assertEqual((self.who, self.h.review_prompts()), ({PIER: ["codex"], BELL: ["codex"]}, []))
            self.assertEqual(set(self.status().values()), {"doing"})
            for one in (self, *self.programs):
                one.h.clock += 3600 + 1
            thread.join(60)
        self.assertFalse(thread.is_alive())
        self.all_done(PIER, BELL)
        self.assertEqual((self.who, len(self.h.review_prompts())), ({PIER: ["codex"], BELL: ["codex"]}, 2))

    def test_a_story_that_needs_another_one_waits_for_it(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.book.choose(agents=1)
        self.book.choose(way="stories")
        first, second = self.book.add(PIER), self.book.add(BELL)
        self.book.update(second["id"], after=[first["id"]])
        self.book.choose(agents=2)
        self.plans = []
        self.when[BELL] = lambda h, _p: self.assertTrue((h.repo / "light-the-pier.txt").exists())
        self.go(always=True)
        self.assertEqual(self.status(), {PIER: "done", BELL: "done"}, self.h.notices())
        self.assertEqual(self.built(), [PIER, BELL])

    def test_after_a_stop_each_story_goes_on_where_it_was(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        places: Dict[str, List[str]] = {PIER: [], BELL: []}
        met = self.together(PIER, BELL)

        def stops(title: str, before: Callable[[Harness, str], object]) -> Callable[[Harness, str], None]:
            def turn(h: Harness, prompt: str) -> None:
                places[title].append(str(h.repo))
                if len(places[title]) == 1:
                    before(h, prompt)
                    (h.repo / f"half-{len(title)}.txt").write_text("half\n", encoding="utf-8")
                    self.h.ov.handle_live_line("/stop")
                    self.assertTrue(wait_for(h.ov._stop_is_requested))

            return turn

        self.when = {title: stops(title, before) for title, before in self.when.items()}
        self.go(always=True)
        self.assertEqual(sorted(met), [PIER, BELL])
        self.assertEqual(set(self.status().values()), {"doing"}, self.h.notices())
        self.assertEqual(sorted(s["hand"] for s in self.book.read()["stories"]), [1, 2])
        self.assertEqual(self.h.origin_files(), ["PLAN.md", "README.md"])
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual({title: len(set(found)) for title, found in places.items()}, {PIER: 1, BELL: 1})  # in the same worktree
        self.assertTrue({f"half-{len(PIER)}.txt", f"half-{len(BELL)}.txt"}.issubset(self.h.origin_files()))

    def test_two_built_ones_do_not_shut_out_the_one_that_has_to_go_first(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        over = self.h.root / "the-checks-are-over"
        self.checks(f"until [ -e {over} ]; do sleep 0.05; done")
        self.when[LAMP] = lambda *_: self.assertTrue(wait_for(lambda: bool(self.book.read()["stories"][1]["upon"]), 30))  # so it is the last one
        first = threading.Thread(target=self.go, kwargs={"always": True}, daemon=True)
        first.start()
        self.assertTrue(wait_for(lambda: len(self.h.review_prompts()) == 3 and all(s["built"] for s in self.book.read()["stories"]), 30), self.h.notices())
        self.h.ov.handle_live_line("/stop")
        first.join(20)
        self.assertFalse(first.is_alive())
        pier, bell, lamp = self.book.read()["stories"]
        self.assertEqual((bell["upon"]["story"], lamp["upon"], lamp["stage"]), (pier["id"], None, "later"))
        # So a run leaves them that ends while an agent looks at why the checks of the first did not pass
        self.book.update(pier["id"], built="", stage="")
        self.book.update(bell["id"], stage="later")
        over.touch()
        switched, git_of = [], self.h.ov._git
        with mock.patch.object(self.h.ov, "_git", lambda *args, **more: (switched.append(args) if args[0] == "switch" else None, git_of(*args, **more))[1]):
            self.in_background()
            self.assertTrue(wait_for(lambda: set(self.status().values()) == {"done"}, 30), f"{len(switched)} times on another branch\n{self.h.notices()}")
        self.assertLess(len(switched), 30)
        self.assertEqual(self.built().count(PIER), 2)

    def test_a_round_that_changed_nothing_is_not_made_again_at_once(self) -> None:
        self.book.add("Ring the bell", "It can ring.")
        loop = story_loop.StoryLoop(self.h.ov)

        def takes(result: str) -> float:
            begins = time.monotonic()
            loop._no_faster_than_news(result)
            return time.monotonic() - begins

        with mock.patch.object(story_loop, "SAME_AGAIN_SECONDS", 1.0):
            self.assertLess(takes("later"), 0.5)
            self.assertGreaterEqual(takes("later"), 1.0)
            self.book.update(1, status="doing")
            self.assertLess(takes("later"), 0.5)
            self.assertLess(takes("merged"), 0.5)
            self.assertLess(takes("later"), 0.5)
            threading.Timer(0.2, lambda: self.book.update(1, stage="later")).start()
            self.assertLess(takes("later"), 0.9)  # news ends the wait

    def test_a_pause_lets_each_agent_end_its_turn(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.together(PIER, BELL)
        before = self.when[BELL]

        def pauses(h: Harness, prompt: str) -> None:
            before(h, prompt)
            self.h.ov.handle_live_line("/pause")

        self.when[BELL] = pauses
        self.go(always=True)
        self.assertEqual(sorted(self.built()), [PIER, BELL])
        self.assertIn("2 agents end their turns first", self.h.notices())
        self.assertEqual(self.ended(), "Paused, as you asked")
        self.assertEqual(self.h.ov.store.read_lock(), None)
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(sorted(self.built()), [PIER, BELL])  # nothing was written twice

    def ended(self) -> object:
        told = live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME)
        return told["ended"]["text"] if told and told["phase"] == "idle" else None

    def test_a_run_that_ends_by_itself_lets_each_agent_end_its_turn_and_says_why(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        met = self.together(PIER, BELL)
        meets, slow = dict(self.when), []

        def takes_longer(title: str) -> Callable[[Harness, str], None]:
            def works(h: Harness, prompt: str) -> None:
                meets[title](h, prompt)
                slow.append(wait_for(lambda: "2 agents end their turns first" in self.h.notices(), 30))
                time.sleep(1.0)  # more than twice the time that they had

            return works

        self.when.update({title: takes_longer(title) for title in (PIER, BELL)})

        waits = story_loop.StoryLoop._wait_for_hands

        def breaks(run: story_loop.StoryLoop) -> bool:
            if len(met) < 2:
                return waits(run)
            run.o.loop_failed = True
            run._tell("The disk is full", "error", more="The run stops")
            return False

        with mock.patch.object(story_loop.StoryLoop, "_wait_for_hands", breaks), mock.patch.object(story_loop, "REST_SECONDS", 0.4):
            self.go(always=True)
        self.assertEqual((sorted(self.built()), slow), ([PIER, BELL], [True, True]))
        self.assertEqual(self.ended(), "The disk is full · The run stops")
        for wrong in ("as you asked", "not finished", "stopped with the run"):
            self.assertNotIn(wrong, self.h.notices())
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(sorted(self.built()), [PIER, BELL])  # nothing was written twice

    def test_a_pause_ends_the_run_when_something_passes_its_checks_meanwhile(self) -> None:
        self.plans, go_on, passed = [a_plan(PIER, BELL)], self.root / "go", []
        self.checks(f"while [ ! -e '{go_on}' ]; do sleep 0.02; done")

        def slow(_h: Harness, _prompt: str) -> None:
            run = self.h.ov._story_loop
            wait_for(lambda: bool(run._line.open), 30)
            self.h.ov.handle_live_line("/pause")
            wait_for(lambda: "1 agent ends its turn first" in self.h.notices(), 30)
            go_on.touch()
            passed.append(wait_for(lambda: run._first_to_send() is not None, 30))

        self.when[BELL] = slow
        thread = self.in_background()
        thread.join(90)  # longer than what `slow` may wait for
        self.assertEqual((passed, thread.is_alive()), ([True], False), self.h.notices())
        self.assertEqual(self.github.pulls, {})  # that is for the next run
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(sorted(self.built()), [PIER, BELL])

    def test_a_story_that_needs_the_user_does_not_hold_the_others(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.answers = {PIER: ["OVERSEER_NEXT: PAUSE_FOR_USER: which colour does the lamp have?"]}
        run = self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done", LAMP: "done"}, 40), self.h.notices())
        [story] = [s for s in self.book.read()["stories"] if s["title"] == PIER]
        self.assertEqual((story["hand"], story["why"]), (0, "which colour does the lamp have?"))
        self.book.reply(story["id"], "Red")
        run.join(40)
        self.all_done(PIER, BELL, LAMP)

    def test_what_is_brought_into_a_story_that_waited_is_no_work_of_an_agent_beside_it(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        self.answers = {PIER: ["OVERSEER_NEXT: PAUSE_FOR_USER: which colour does the lamp have?"]}
        before: List[str] = []
        waits: List[str] = []

        def meanwhile(_h: Harness, _prompt: str) -> None:
            self.assertTrue(wait_for(lambda: (self.status()[PIER], self.status()[BELL]) == ("waiting", "done"), 40))
            [pier] = [s for s in self.book.read()["stories"] if s["title"] == PIER]
            before.extend(git(self.h.repo, "log", "--format=%H%n%s", f"main..{pier['branch']}").splitlines())
            self.book.reply(pier["id"], "Red")
            self.assertTrue(wait_for(lambda: bool(waits), 40))

        def goes_on(h: Harness, _prompt: str) -> None:
            if before:
                waits.extend({sha for record in h.ov._pending_records(h.head(), h.ov._head_ref()) for sha in record["commits"]})

        self.when = {LAMP: meanwhile, PIER: goes_on}
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(before, [*waits, PIER])
        said = "".join(one.notices() for one in (self.h, *(program.h for program in self.programs)))
        self.assertIn("has what was merged into main since", said)
        self.assertNotIn("that turn has not ended", said)
        self.assertNotIn("that no agent made", said)

    def asks_for_a_beam(self) -> None:
        """The questions of this project come with its commits. The agent that lights the pier asks one, until it is told."""
        self.settings = {"decisions_dir": "questions"}
        self.checks()
        self.answers = {PIER: ["OVERSEER_NEXT: PAUSE_FOR_USER: choose in `beam`"]}

        def asks(h: Harness, prompt: str) -> None:
            path = h.repo / "questions" / "decisions.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps([] if "White" in prompt else [BEAM]), encoding="utf-8")

        self.when[PIER] = asks

    def test_a_question_that_gets_lost_costs_one_turn_and_not_one_after_the_other(self) -> None:
        self.asks_for_a_beam()
        self.answers[PIER] *= 9
        self.plans = [a_plan(PIER, BELL)]
        with mock.patch.object(hand_loop.HandLoop, "_open_at_home", lambda loop: loop._open()):  # as if the project had it too
            self.in_background()
            choices = lambda: [[o["id"] for o in q["options"]] for s in self.book.read()["stories"] if s["title"] == PIER for q in questions_of(s)]  # noqa: E731
            kept = lambda: self.status() == {PIER: "waiting", BELL: "done"} and choices() == [["white", "amber"]]  # noqa: E731
            self.assertTrue(wait_for(lambda: len(self.who.get(PIER, [])) == 2 and kept(), 40), f"{self.status()}\n{self.h.notices()}")
            self.assertFalse(wait_for(lambda: len(self.who[PIER]) > 2, 1))

    def test_a_message_reaches_the_agent_where_it_works(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.together(PIER, BELL)
        before, found = self.when[BELL], []

        def says(h: Harness, prompt: str) -> None:
            before(h, prompt)
            if found:
                return  # the message made a second turn of the story
            who = self.who[BELL][-1]
            live.send_request(self.h.repo, "prompt", about=h.ov.messages.add("Use blue", to=who).id, to=who)
            found.append(wait_for(lambda: "Queued" in h.notices()))

        self.when[BELL] = says
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(found, [True], self.h.notices())

    def test_a_program_that_falls_twice_leaves_its_story_to_the_user(self) -> None:
        self.plans = [a_plan(PIER, BELL)]

        def falls(_h: Harness, _prompt: str) -> None:
            raise KeyboardInterrupt  # as nothing in a turn is caught

        self.when[PIER] = falls
        with mock.patch("threading.excepthook"):
            self.in_background()
            self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"}, 40), self.h.notices())
        self.assertEqual(self.built().count(PIER), 2)
        [story] = [s for s in self.book.read()["stories"] if s["title"] == PIER]
        self.assertIn("It could not be finished", story["why"])

    def test_why_a_program_ended_is_what_it_said_before_its_summary(self) -> None:
        place = self.root / "hand"
        place.mkdir()
        hand = hands.Hand(1, place / "tree")
        for said, why in (
            ("  · Reading\n  ! Git did not answer\n\n── Stopped ──── 2 min\n\n  1 step.\n  ! 1 story needs you   /stories\n", "Git did not answer"),
            ("── Turn 2 ────\n  · Reading\nValueError: no such thing\n\n", "ValueError: no such thing"), ("", ""),
        ):
            (place / hands.LOG_NAME).write_text(said, encoding="utf-8")
            self.assertEqual(hand.last_words(), why)

    def test_the_panel_and_the_terminal_show_all_of_them(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.together(PIER, BELL)
        before, seen = self.when[BELL], {}

        def looks(h: Harness, prompt: str) -> None:
            before(h, prompt)
            with mock.patch.object(panel, "owner_is_running", lambda _owner: True):
                project = panel.Project(self.h.repo)
                project._usage.get = lambda: {"quotas": self.h.ov.quotas(self.h.ov.preflight()), "env": {}, "problems": {}}  # type: ignore[method-assign]
                seen.update(project.overview(), brief=project.brief(), seen=project.seen())
                seen["turn"] = project.turn_detail(self.who[PIER][0])["turn"]
            at = self.h.out.tell()
            self.h.ov.stories_command("", color=False)
            self.h.out.seek(at)
            seen["rows"] = self.h.out.read()

        self.when[BELL] = looks
        meets = self.when[PIER]
        self.when[PIER] = lambda h, prompt: (meets(h, prompt), wait_for(lambda: "rows" in seen))  # it still works then
        self.go(always=True)
        self.all_done(PIER, BELL)
        numbers = {s["title"]: s["id"] for s in self.book.read()["stories"]}
        self.assertEqual({(w["story"], w["provider"], w["phase"], w["role"]) for w in seen["works"]}, {(numbers[title], self.who[title][0], "turn", "implement") for title in (PIER, BELL)})
        self.assertEqual({w["hand"] for w in seen["works"]}, {1, 2})
        self.assertEqual({a["name"] for a in seen["agents"] if a["state"] == "working"}, {self.who[PIER][0], self.who[BELL][0]})
        self.assertEqual([a["next"] for a in seen["agents"] if a["state"] == "working"], ["", ""])
        self.assertEqual((seen["brief"]["phase"], seen["seen"]["stuck"], seen["stories"]["agents"]), ("turn", "", 2))
        self.assertTrue(seen["turn"]["running"])
        self.assertEqual((seen["turn"]["story"], seen["turn"]["log"].split("/")[0]), (PIER, f"hand-{seen['turn']['hand']}"))
        self.assertEqual(seen["rows"].count(" writes ─ Review ─ Check ─ Merge"), 2, seen["rows"])
        self.assertNotIn("not finished", seen["rows"])
        # Afterwards each commit is told with the agent that made it
        done = history.done_since(0, self.h.repo / ".overseer", self.h.ov._git_bytes)
        self.assertEqual((done["built"], done["approved"]), (2 + sum(role == "plan" for _who, role in self.h.calls), 2))

    def test_one_agent_again_takes_the_worktrees_away(self) -> None:
        self.plans = [a_plan(PIER, BELL), a_plan(LAMP)]
        self.when[BELL] = lambda _h, _p: self.book.choose(agents=1)
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(hands.hand_roots(self.h.repo), {})
        self.assertEqual(git(self.h.repo, "worktree", "list").count("\n"), 0)

    def test_it_says_why_one_builds_after_the_other(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.book.choose(checks="here")
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(self.programs, [])
        self.assertEqual(self.h.notices().count("One agent builds after the other, because the checks do not run in a copy of the project"), 1)


# The CLI of an agent, as far as a story needs it. It builds once another one builds too, and `sleeps` it never ends.
BUILDS = r'''#!{python}
import os, pathlib, re, sys, time
args = sys.argv[1:]
if args[:1] == ["usage"]:
    sys.exit(0)
there = pathlib.Path({there!r})
prompt = " ".join(args)
if (there / "sleeps").exists():
    (there / "pid").write_text(str(os.getpid()))
    time.sleep(600)
title = (re.findall(r"nothing beyond it: \*\*(.+?)\*\*", prompt) or [""])[-1]
said = "It is fine.\n\nOVERSEER_REVIEW: APPROVED\n"
if title and "Cross-Review" not in prompt:
    name = title.lower().replace(" ", "-")
    (there / name).write_text(os.getcwd())
    until = time.time() + 30
    while time.time() < until and len(list(there.iterdir())) < 2:
        time.sleep(0.05)
    pathlib.Path(name + ".txt").write_text("%d\n" % len(list(there.iterdir())))
    said = "It is there.\n\nSuggested commit: feat: " + title.lower() + "\nOVERSEER_NEXT: DONE\n"
if "-o" in args:
    pathlib.Path(args[args.index("-o") + 1]).write_text(said)
else:
    sys.stdout.write(said)
'''


class TestAsPrograms(HandCase):
    """With the real program of a hand, and CLIs that are programs too."""

    def setUp(self) -> None:
        begins = hands._Process
        super().setUp()
        there, bins = self.h.root / "there", self.h.root / "bin"
        there.mkdir()
        bins.mkdir(exist_ok=True)
        for name in ("claude", "codex", "agy"):
            (bins / name).write_text(BUILDS.format(python=sys.executable, there=str(there)), encoding="utf-8")
            (bins / name).chmod(0o755)
        self.there = there
        for patched in (
            mock.patch.object(hands, "_Process", begins),
            mock.patch.dict("os.environ", {**self.h.env, "HOME": str(self.h.home), "PATH": f"{bins}{os.pathsep}{system_path()}", "OVERSEER_LIVE_MESSAGES": "off", "NO_COLOR": "1"}),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def said(self) -> str:
        return self.h.notices() + "".join(f"\n--- {path}\n{path.read_text(encoding='utf-8')}" for path in self.root.rglob(hands.LOG_NAME))

    def test_two_of_them_build_side_by_side(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done"}, 25), self.said())
        self.assertEqual([git(self.h.origin, "show", f"main:{name}.txt") for name in ("light-the-pier", "ring-the-bell")], ["2", "2"], self.said())
        places = {path.read_text(encoding="utf-8") for path in self.there.iterdir()}
        self.assertEqual({pathlib.Path(place).name for place in places}, {self.h.repo.name})
        self.assertEqual(len(places), 2)
        self.assertEqual({(t["hand"], t["role"]) for t in history.turns_of(self.h.repo / ".overseer") if t["role"] != "plan"}, {(1, "implement"), (1, "review"), (2, "implement"), (2, "review")})

    def test_they_have_the_settings_of_the_run_and_not_of_the_branch_that_is_checked_out(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        (self.h.repo / "overseer.json").write_text(json.dumps({"providers": {name: {"enabled": False} for name in ("claude", "codex", "antigravity")}}), encoding="utf-8")
        git(self.h.repo, "add", "overseer.json")
        git(self.h.repo, "commit", "-qm", "chore: nobody works on this branch")
        git(self.h.repo, "push", "-q", "origin", "main")
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done"}, 25), self.said())
        [kept, *_] = [path for path in self.root.rglob(hands.SETTINGS_NAME) if path.parent.parent.name == hands.HANDS_DIR]
        self.assertEqual(kept.stat().st_mode & 0o077, 0)

    def test_nothing_goes_on_without_the_run(self) -> None:
        (self.there / "sleeps").touch()
        root = hands.hand_root(self.h.repo, 1)
        assert root is not None
        story = self.book.add(PIER)
        self.book.choose(way="stories")
        many = hands.Hands(self.h.repo, self.h.ov._git_bytes)
        many.begin(1, story["id"], self.h.head(), of=1, base="main", remote="origin", settings=told_of(self.h.ov.config), no_review=False, cooldowns={}, pinned="")
        [hand] = many.busy
        self.addCleanup(hand.program.end)
        self.assertTrue(wait_for(lambda: (self.there / "pid").exists(), 30), self.said())
        [agent] = [int((self.there / "pid").read_text())]
        hand.program._proc.stdin.close()  # as when the run was killed
        self.assertTrue(wait_for(lambda: hand.is_over, 30), self.said())
        self.assertFalse(_pid_alive(agent))
        self.assertIn("The run is gone", self.said())
