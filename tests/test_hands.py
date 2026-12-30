"""Several agents that build stories at the same time, each in a worktree of its own."""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from unittest import mock

from overseer import costs, hand_loop, hands, history, live, orchestrator, panel, story_loop
from overseer.config import told_of
from overseer.decisions import DecisionStore, _question_digest
from overseer.providers import ProviderResult
from overseer.pull_watch import FAILED, PASSED, Verdict
from overseer.quotas import ProviderQuota, WindowQuota
from overseer.state import _pid_alive
from overseer.stories import questions_of, slug
from overseer.team import Team, save_team

from .helpers import Harness, git, reply, system_path, wait_for, write_claude_quota
from .test_story_run import StoryCase, a_plan, title_in

PIER, BELL, LAMP = "Light the pier", "Ring the bell", "Paint the lamp"
BEAM = {"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}, {"id": "amber", "text": "Amber"}]}


def until_there(path: pathlib.Path) -> str:
    """Checks that wait for this. They give up after a minute or two: a test that fails or is stopped does not end them."""
    return f"n=0; until [ -e {path} ] || [ $n -ge 1200 ]; do n=$((n+1)); sleep 0.05; done"


class InProcess:
    """The program of a hand as a thread, so that its agents are functions of the test."""

    def __init__(self, case: "HandCase", root: pathlib.Path, told: Dict[str, Any]) -> None:
        self.case = case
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

    def stays(self) -> Dict[str, int]:
        return {"pid": self.case.programs.index(self), "pipe": 0}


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
        for module, name, value in (
            (hands, "_Process", lambda root, told: InProcess(self, root, told)), (hands, "_Left", lambda pid, _pipe: self.programs[pid]), (hand_loop, "FETCH_AGAIN_SECONDS", 0.05), (story_loop, "takes_over", lambda: True),
        ):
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

    def test_they_commit_also_when_their_numbers_are_higher_than_there_are_agents(self) -> None:
        """The worktrees before theirs have work in them that is not committed, such as that of stories that wait."""
        others = hands.Hands(self.h.repo, self.h.ov._git_bytes)
        for number in (1, 2, 3):
            root = hands.hand_root(self.h.repo, number)
            others._make(root, self.h.head())
            (root / "half.txt").write_text("half\n", encoding="utf-8")
        self.plans = [a_plan(PIER, BELL)]
        met = self.together(PIER, BELL)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done"}, 30), self.h.notices())
        self.assertEqual(sorted(met), [PIER, BELL])
        self.assertEqual({(t["hand"], t["own_second"]) for t in history.turns_of(self.h.repo / ".overseer") if t["role"] != "plan"}, {(4, 1), (5, 2)})
        reviewed = [re.search(r"Current HEAD: `(\w+)`", prompt)[1] for prompt in self.h.review_prompts()]
        self.assertEqual(sorted(int(git(self.h.repo, "show", "-s", "--format=%ct", sha)) % 4 for sha in reviewed), [1, 2])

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

    def with_a_free_one(self) -> None:
        """Antigravity, as Devin is with the models that are free for an account. Codex has quota, and Claude is at its limit."""
        read = orchestrator.collect_all_quotas

        def told(*args: Any, **more: Any) -> Dict[str, ProviderQuota]:
            quotas = read(*args, **more)
            quotas["antigravity"].free = True
            return quotas

        for module, name, value in ((orchestrator, "collect_all_quotas", told), (story_loop, "ROOM_LOOK_SECONDS", 0.0)):
            patched = mock.patch.object(module, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def test_one_more_builds_beside_a_free_agent_once_another_one_has_quota(self) -> None:
        self.with_a_free_one()
        self.plans = [a_plan(PIER, BELL, LAMP)]
        met = self.together(PIER, BELL, LAMP)
        self.in_background()
        self.assertTrue(wait_for(lambda: len(self.who) == 2), self.h.notices())
        time.sleep(0.5)  # for one more, which should not begin
        self.assertEqual(sorted(sum(self.who.values(), [])), ["antigravity", "codex"])
        write_claude_quota(self.h.home, 10.0, 10.0)
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done", LAMP: "done"}), self.h.notices())
        self.assertEqual((sorted(met), self.who[LAMP]), (sorted([PIER, BELL, LAMP]), ["claude"]))
        self.assertEqual(self.h.notices().count("One more agent builds: Antigravity is free, and takes no place while another one with quota has nothing to do"), 1, self.h.notices())

    def test_when_a_free_agent_takes_no_place(self) -> None:
        self.with_a_free_one()
        loop = story_loop.StoryLoop(self.h.ov)

        def places(*busy: str, agents: int = 2) -> int:
            self.book.choose(agents=agents)
            with mock.patch.object(story_loop, "at_work", lambda _root: dict.fromkeys(busy, 1)):
                return loop._places()

        self.assertEqual((places("antigravity"), places("antigravity", agents=3)), (3, 4))
        self.assertEqual((places(), places("codex")), (2, 2))  # no free one works
        self.assertEqual(places("antigravity", "codex"), 2)  # and nobody else has quota
        self.assertEqual(places("antigravity", agents=1), 1)
        save_team(self.h.repo, Team(spared={"codex": frozenset({"build"})}))
        self.assertEqual(places("antigravity"), 2)
        save_team(self.h.repo, Team())
        self.h.ov.session.save({**self.h.ov.session.load(), "pinned_provider": "antigravity"})
        self.assertEqual(places("antigravity"), 2)  # it would get that story too

    def test_four_that_work_have_a_second_each(self) -> None:
        some = hands.Hands(self.h.repo, self.h.ov._git_bytes, lambda _root, _told: mock.Mock(poll=lambda: None))
        for number in (1, 2, 3, 4):
            some.begin(number, number, self.h.head(), of=3, settings={})
        self.assertEqual([hand.own_second for hand in some.busy], [1, 2, 3, 4])
        clock = [100.9]
        with mock.patch("overseer.orchestrator.time") as patched:
            patched.time.side_effect = lambda: clock[0]
            patched.sleep.side_effect = lambda _seconds: clock.__setitem__(0, clock[0] + 0.1)
            for second, at in ((4, 104), (1, 105), (3, 107)):
                self.h.ov.own_second = second
                self.h.ov._wait_for_own_second()
                self.assertEqual(int(clock[0]), at)
                clock[0] = at + 0.9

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
        wait = f"if [ -e light-the-pier.txt ] && [ ! -e ring-the-bell.txt ]; then touch {begun}; {until_there(go_on)}; fi"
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
        places, merged, builds = [], [], self.builds

        def finds_nothing(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role.startswith("implement") and "the checks do not pass" in prompt:
                places.append(str(h.repo))
                merged.append(wait_for(lambda: self.status()[BELL] == "done", 30))  # else its checks would fail with the file of the pier
                return reply(provider, role, out, "Nothing is wrong with it.\nOVERSEER_NEXT: DONE\n")
            return builds(h, provider, role, prompt, out)

        self.builds, self.plans = finds_nothing, [a_plan(PIER, BELL)]
        self.when[BELL] = lambda _h, _p: self.assertTrue(wait_for(lambda: bool(places), 30))
        self.checks(f"[ ! -e light-the-pier.txt ] || [ \"$(pwd -P)\" = '{self.h.repo.resolve()}' ]")
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((len(places), str(self.h.repo) in places, merged), (1, False, [True]))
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
        self.checks(until_there(brought))  # so that the first is not merged before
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
        self.checks(until_there(go_on))  # so that nothing is merged before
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
        self.before = "Nobody\n"
        (self.h.repo / "NOTES.txt").write_text(self.before, encoding="utf-8")
        git(self.h.repo, "add", "NOTES.txt")
        git(self.h.repo, "commit", "-qm", "docs: who is there")
        git(self.h.repo, "push", "-q", "origin", "main")

        def pier(h: Harness, _prompt: str) -> None:
            (h.repo / "NOTES.txt").write_text(f"{PIER}\n", encoding="utf-8")

        def bell(h: Harness, prompt: str) -> None:
            if "conflict markers" not in prompt:
                self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 30))
                (h.repo / "NOTES.txt").write_text(f"{BELL}\n", encoding="utf-8")
                return
            self.assertRegex((h.repo / "NOTES.txt").read_text(encoding="utf-8"), f"(?s)<<<<<<<.*{BELL}\n\\|\\|\\|\\|\\|\\|\\|.*{self.before}=======\n{PIER}\n>>>>>>>")
            self.assertIn("the text as it was before either of them changed it", prompt)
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

    def in_a_row(self, *titles: str) -> List[int]:
        """Each of these needs the one before it."""
        self.plans = []
        self.book.choose(agents=1)
        self.book.choose(way="stories")
        numbers = [self.book.add(title)["id"] for title in titles]
        for number, before in zip(numbers[1:], numbers):
            self.book.update(number, after=[before])
        self.book.choose(agents=2)
        return numbers

    def checks_wait(self, *, passes: str = "true") -> Tuple[pathlib.Path, pathlib.Path]:
        """Those of the pier alone wait for the second of these files, and make the first one when they begin."""
        begun, go_on = self.h.root / "begun", self.h.root / "go-on"
        self.checks(f"if [ -e light-the-pier.txt ] && [ ! -e ring-the-bell.txt ] && [ ! -e mended.txt ]; then touch {begun}; {until_there(go_on)}; fi; {passes}")
        self.addCleanup(go_on.touch)
        return begun, go_on

    def test_a_story_begins_on_top_of_the_one_it_needs_while_that_is_checked(self) -> None:
        pier, bell = self.in_a_row(PIER, BELL)
        begun, go_on = self.checks_wait()
        seen: List[object] = []

        def rings(h: Harness, _prompt: str) -> None:
            now = self.book.read()["stories"]
            seen.append((begun.exists(), self.status()[PIER], (h.repo / "light-the-pier.txt").exists(), h.repo != self.h.repo, now[1]["upon"]["story"], now[1]["upon"]["sha"] == now[0]["built"]))
            go_on.touch()

        self.when[BELL] = rings
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(seen, [(True, "doing", True, True, pier, True)], self.h.notices())
        self.assertEqual(self.built(), [PIER, BELL])
        first, second = (re.search(r"Review the commits `(\w+)\.\.(\w+)`", text) for text in self.h.review_prompts())
        self.assertTrue(first and second and second[1] == first[2], self.h.review_prompts())  # only what it adds to the first
        self.assertEqual(git(self.h.origin, "log", "--format=%s", "-2", "main").splitlines(), [BELL, PIER])

    def test_when_the_one_under_it_is_fixed_it_gets_that_without_an_agent(self) -> None:
        self.in_a_row(PIER, BELL)
        _, go_on = self.checks_wait(passes="[ ! -e light-the-pier.txt ] || [ -e mended.txt ]")
        fixed, places = [], []

        def lights(h: Harness, prompt: str) -> None:
            if "the checks do not pass" in prompt:
                places.append(h.repo)
                self.mend(h)

        def rings(_h: Harness, _prompt: str) -> None:
            go_on.touch()
            fixed.append(wait_for(lambda: self.status()[PIER] == "done", 60))

        self.when = {PIER: lights, BELL: rings}
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((self.built(), fixed, len(places), self.h.repo in places), ([PIER, BELL, PIER], [True], 1, False), self.h.notices())
        self.assertTrue({"light-the-pier.txt", "mended.txt", "ring-the-bell.txt"}.issubset(self.h.origin_files()))

    def test_nothing_begins_on_top_of_one_that_does_not_get_through(self) -> None:
        pier, bell, lamp = self.in_a_row(PIER, BELL, LAMP)
        loop = story_loop.StoryLoop(self.h.ov)
        loop._merges = True
        shas = {pier: "a" * 40, bell: "b" * 40}

        def below(**second: Any) -> List[int]:
            passes = {"back": "", "stuck": False, "verdict": None, "checks": mock.Mock(state="running", failure=""), "landed": ""}
            loop._line._all = [mock.Mock(story=pier, upon=0, sha=shas[pier], **passes), mock.Mock(story=bell, upon=pier, sha=shas[bell], **{**passes, **second})]
            found = loop._to_build_on()
            self.assertEqual(found, [(number, shas[number]) for number, _ in found])
            return [number for number, _ in found]

        self.assertEqual(below(), [bell, pier])
        self.assertEqual(below(verdict=Verdict(PASSED)), [bell, pier])
        for wrong in ({"back": "CI does not pass"}, {"stuck": True}, {"verdict": Verdict(FAILED)}, {"checks": mock.Mock(state="failed", failure="")}, {"checks": mock.Mock(state="waiting", failure="exit code 1")}):
            self.assertEqual(below(**wrong), [pier], wrong)
        self.book.update(lamp, status="ready")  # GitHub leaves one to the user, which may take long
        self.assertEqual(below(), [])

    def test_one_on_top_of_a_story_that_needs_the_user_is_built_and_waits_with_it(self) -> None:
        self.in_a_row(PIER, BELL)
        _, go_on = self.checks_wait(passes="[ ! -e light-the-pier.txt ] || [ -e mended.txt ]")
        shown: List[str] = []

        def rings(_h: Harness, _prompt: str) -> None:
            go_on.touch()
            self.assertTrue(wait_for(lambda: self.status()[PIER] == "waiting", 60), self.h.notices())
            time.sleep(0.3)
            shown.append(self.status()[BELL])

        self.when[BELL] = rings
        with mock.patch.object(story_loop, "MAX_CI_FIXES", 0):
            self.in_background()
            self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "todo"} and self.book.read()["stories"][1]["built"], 60), self.h.notices())
            self.assertEqual((shown, self.built()), (["doing"], [PIER, BELL]))
            self.when = {PIER: lambda h, _p: self.mend(h)}
            self.book.reply(1, "Mend it")
            self.assertTrue(wait_for(lambda: set(self.status().values()) == {"done"}, 60), self.h.notices())
        self.assertEqual(self.built(), [PIER, BELL, PIER])  # the bell was right as it is
        self.assertTrue({"mended.txt", "ring-the-bell.txt"}.issubset(self.h.origin_files()))

    def test_after_a_stop_what_is_on_top_of_another_one_goes_on(self) -> None:
        self.in_a_row(PIER, BELL)
        _, go_on = self.checks_wait()
        places: List[pathlib.Path] = []

        def rings(h: Harness, _prompt: str) -> None:
            places.append(h.repo)
            if len(places) == 1:
                self.h.ov.handle_live_line("/stop")
                self.assertTrue(wait_for(h.ov._stop_is_requested))

        self.when[BELL] = rings
        self.go(always=True)
        self.assertEqual(self.status(), {PIER: "doing", BELL: "doing"}, self.h.notices())
        go_on.touch()
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((len(places), len(set(places))), (2, 1))

    def test_one_that_needs_no_other_goes_before_one_on_top(self) -> None:
        self.in_a_row(PIER, BELL)
        self.book.add(LAMP)
        _, go_on = self.checks_wait()
        self.when = {PIER: lambda _h, _p: self.assertTrue(wait_for(lambda: LAMP in self.built(), 30)), BELL: lambda _h, _p: go_on.touch()}
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(self.built(), [PIER, LAMP, BELL])

    def test_it_says_when_every_other_story_waits_for_those_under_way(self) -> None:
        self.plans = []
        self.book.choose(agents=1)
        self.book.choose(way="stories")
        first, second, third = (self.book.add(title) for title in (PIER, BELL, LAMP))
        self.book.update(second["id"], after=[first["id"]])
        self.book.update(third["id"], after=[second["id"]])
        self.book.choose(agents=2)
        said, seen = "2 stories wait for “Light the pier”, so no other agent can begin", []

        def held() -> Optional[Dict[str, Any]]:
            found: Optional[Dict[str, Any]] = json.loads((self.h.repo / ".overseer" / live.LIVE_NAME).read_text(encoding="utf-8")).get("held")
            return found

        self.when[PIER] = lambda _h, _p: seen.append((wait_for(lambda: said in self.h.notices()), held()))
        self.when[LAMP] = lambda _h, _p: seen.append((wait_for(lambda: held() is None), None))  # nothing is left that could wait
        self.go(always=True)
        self.all_done(PIER, BELL, LAMP)
        self.assertEqual(seen, [(True, {"count": 2, "by": [first["id"]]}), (True, None)], self.h.notices())
        self.assertEqual((self.h.notices().count(said), self.h.notices().count("1 story waits for “Ring the bell”, so no other agent can begin")), (1, 1), self.h.notices())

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
        self.checks(until_there(over))
        self.when[BELL] = lambda *_: self.assertTrue(wait_for(lambda: bool(self.book.read()["stories"][0]["built"]), 30))  # so the pier is the first one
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

    def renew(self, run: threading.Thread) -> Dict[str, Any]:
        """The run makes room for a newer version, which is another Overseer here and not the same process. Returns what it left."""
        before = self.h.ov
        before.may_renew = True
        live.send_request(self.h.repo, "renew")
        run.join(60)
        self.assertFalse(run.is_alive(), self.h.notices())
        self.assertIsNotNone(before.left, self.h.notices())
        self.assertEqual((before.store.read_lock() or {})["pid"], os.getpid())  # nobody else gets in between
        self.assertNotEqual(self.phase(), "idle")
        self.said_before = self.h.notices()
        self.h.new_overseer(self.builds, verify_command=self.command, **self.settings)
        self.h.ov.taken_over = json.loads(json.dumps(before.left))
        return self.h.ov.taken_over

    def ends_well(self, run: threading.Thread) -> None:
        """Both are done, and nothing is left of them once the run is over."""
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "done", BELL: "done"} and self.h.origin_ref() == self.h.head(), 60), self.h.notices())
        self.h.ov.handle_live_line("/pause")
        run.join(30)
        self.all_done(PIER, BELL)

    def test_the_agents_work_on_while_a_newer_version_takes_over(self) -> None:
        self.plans, self.answers = [a_plan(PIER, BELL)], {PIER: ["OVERSEER_NEXT: CONTINUE"]}
        met, over, stopped = self.together(PIER, BELL), threading.Event(), []
        meets = dict(self.when)

        def works(title: str) -> Callable[[Harness, str], None]:
            def turn(h: Harness, prompt: str) -> None:
                meets[title](h, prompt)
                over.wait(60)
                stopped.append(h.ov._stop_is_requested())

            return turn

        self.when = {title: works(title) for title in (PIER, BELL)}
        run = self.in_background()
        self.assertTrue(wait_for(lambda: len(met) == 2, 30), self.h.notices())
        left = self.renew(run)
        self.assertEqual([(one["hand"], one["story"]) for one in left["hands"]], [(1, 1), (2, 2)])
        for wrong in ("end their turns first", "Paused", "ends here", "The next run goes on with it"):
            self.assertNotIn(wrong, self.said_before)
        run = self.in_background()
        there = lambda: [one["story"] for one in (live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}).get("hands") or []]  # noqa: E731
        self.assertTrue(wait_for(lambda: "The run goes on with Overseer" in self.h.notices() and there() == [1, 2], 30), self.h.notices())
        self.assertEqual(len(self.programs), 2)
        self.assertIn("2 agents work on, and each takes it after its turn", self.h.notices())
        over.set()
        self.ends_well(run)
        self.assertEqual((sorted(self.built()), stopped), ([PIER, PIER, BELL], [False] * 3))  # nothing was written twice
        first, second = (self.programs[n].h.repo for n in (0, 1))
        self.assertEqual([program.h.repo for program in self.programs], [first, second, first])  # with the newer version, where it was
        self.assertNotIn("not finished", self.h.notices())

    def test_a_newer_version_waits_for_the_checks_that_run_and_makes_none_again(self) -> None:
        self.plans, go_on, ran = [a_plan(PIER, BELL)], self.root / "go", self.root / "ran"
        self.checks(f"ls light* ring* 2>/dev/null | tr '\\n' ' ' >> '{ran}'; echo >> '{ran}'; while [ ! -e '{go_on}' ]; do sleep 0.02; done")
        over = threading.Event()
        self.when[BELL] = lambda _h, _p: over.wait(60)
        run = self.in_background()
        self.assertTrue(wait_for(ran.exists, 30), self.h.notices())
        self.h.ov.may_renew = True
        live.send_request(self.h.repo, "renew")
        self.assertTrue(wait_for(lambda: "A newer version takes over once" in self.h.notices(), 30))
        run.join(1.5)
        self.assertTrue(run.is_alive(), self.h.notices())
        go_on.touch()
        self.renew(run)
        run = self.in_background()
        self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 60), self.h.notices())
        self.assertEqual(ran.read_text(encoding="utf-8").split("\n"), ["light-the-pier.txt ", ""])
        over.set()
        self.ends_well(run)

    def test_what_failed_checks_left_stays_for_the_agent_when_a_newer_version_takes_over(self) -> None:
        there: List[bool] = []

        def meets(h: Harness, prompt: str) -> None:
            left = [pathlib.Path(path) for path in re.findall(r"`(/[^`]+/copies/[^`]+)`", prompt)]
            there.append(len(left) == 2 and all(path.exists() for path in left))
            self.assertTrue(wait_for(lambda: "The run goes on with Overseer" in self.h.notices(), 60))
            there.append(all(path.exists() for path in left))
            self.mend(h)

        places = self.fixes(meets)
        run = self.in_background()
        self.assertTrue(wait_for(lambda: bool(there), 60), self.h.notices())
        self.renew(run)
        self.ends_well(self.in_background())
        self.assertEqual((there, len(places), [*(self.root / "state").glob("**/copies/*")]), ([True, True], 1, []))

    def test_the_user_can_pause_a_run_that_makes_room_for_a_newer_version(self) -> None:
        self.plans, go_on, ran = [a_plan(PIER, BELL)], self.root / "go", self.root / "ran"
        self.checks(f"touch '{ran}'; while [ ! -e '{go_on}' ]; do sleep 0.02; done")

        def pauses(_h: Harness, _prompt: str) -> None:
            self.assertTrue(wait_for(ran.exists, 30))  # until then the newer version takes over at once
            self.h.ov.may_renew = True
            live.send_request(self.h.repo, "renew")
            wait_for(lambda: self.h.ov._renewing, 30)
            live.send_request(self.h.repo, "pause")
            wait_for(lambda: "1 agent ends its turn first" in self.h.notices(), 30)

        self.when[BELL] = pauses
        run = self.in_background()
        run.join(90)
        self.assertFalse(run.is_alive(), self.h.notices())
        self.assertEqual((self.h.ov.left, self.ended(), self.h.ov.store.read_lock()), (None, "Paused, as you asked", None), self.h.notices())

    def test_a_stop_that_comes_when_the_run_has_made_room_is_for_the_newer_version(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        met = self.together(PIER, BELL)
        ended, meets = [], dict(self.when)

        def works(title: str) -> Callable[[Harness, str], None]:
            def turn(h: Harness, prompt: str) -> None:
                meets[title](h, prompt)
                ended.append(wait_for(h.ov._stop_is_requested, 60))

            return turn

        self.when = {title: works(title) for title in (PIER, BELL)}
        run = self.in_background()
        self.assertTrue(wait_for(lambda: len(met) == 2, 30), self.h.notices())
        before = self.h.ov

        def stopped_now() -> bool:
            live.send_request(self.h.repo, "stop")
            return wait_for(lambda: before._stop_requested, 30)

        with mock.patch.object(story_loop, "takes_over", stopped_now):
            self.renew(run)
        self.assertEqual(ended, [])
        run = self.in_background()
        run.join(60)
        self.assertFalse(run.is_alive(), self.h.notices())
        self.assertEqual((ended, self.ended(), self.h.ov.store.read_lock()), ([True, True], "Stopped, as you asked", None), self.h.notices())

    def test_a_run_whose_newer_version_does_not_start_lets_the_agents_end_their_turns(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.together(PIER, BELL)
        before = self.when[BELL]

        def renews(h: Harness, prompt: str) -> None:
            before(h, prompt)
            self.h.ov.may_renew = True
            live.send_request(self.h.repo, "renew")
            wait_for(lambda: "2 agents end their turns first" in self.h.notices(), 30)

        self.when[BELL] = renews
        with mock.patch.object(story_loop, "takes_over", lambda: False):
            self.go(always=True)
        self.assertEqual((self.h.ov.left, self.ended(), self.h.ov.store.read_lock()), (None, "Paused for the newer version", None), self.h.notices())
        self.assertIn("The newer version begins once this run is over", self.h.notices())
        self.assertTrue((live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {})["renewing"])  # so the panel starts it again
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

    def while_it_plans(self, meanwhile: Callable[[], object], *, writes: bool = False) -> None:
        """This happens once, while an agent divides the next epic, or before that writes out what comes next in the guide."""
        left = [meanwhile]

        def plans(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role == "plan" and not self.plans and writes == ("### The epics to write" in prompt) and left:
                left.pop()()
            return self.builds(h, provider, role, prompt, out)

        self.h.new_overseer(plans, verify_command=self.command, **self.settings)

    def goes_on_with_the_answer(self, *, writes: bool) -> None:
        self.plans = [a_plan(PIER)]
        self.answers = {PIER: ["OVERSEER_NEXT: PAUSE_FOR_USER: which colour does the lamp have?"]}
        seen: List[Any] = []

        def answers() -> None:
            seen.append(self.status())
            self.book.reply(1, "Red")
            seen.append(wait_for(lambda: self.book.read()["stories"][0]["stage"] == "later", 20))

        self.while_it_plans(answers, writes=writes)
        self.go(always=True)
        self.assertEqual(seen, [{PIER: "waiting"}, True], self.h.notices())  # it is built, and merged once the plan is there
        self.all_done(PIER)

    def test_a_story_goes_on_with_the_answer_while_an_agent_divides_an_epic(self) -> None:
        self.goes_on_with_the_answer(writes=False)

    def test_a_story_goes_on_with_the_answer_while_an_agent_writes_epics_out(self) -> None:
        self.goes_on_with_the_answer(writes=True)

    def test_a_run_with_nothing_left_to_plan_stays_for_a_story_that_began_meanwhile(self) -> None:
        self.plans = [a_plan(PIER)]
        planned, began = threading.Event(), []

        def adds() -> None:
            self.book.add(BELL)
            began.append(wait_for(lambda: BELL in self.built(), 20))
            planned.set()

        def slow(_h: Harness, _prompt: str) -> None:
            planned.wait(20)
            time.sleep(0.5)  # for the run to end, which it should not

        self.when[BELL] = slow
        self.while_it_plans(adds)
        self.go(always=True)
        self.assertEqual(began, [True], self.h.notices())
        self.all_done(PIER, BELL)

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
            who, story = self.who[BELL][-1], h.ov._story.number
            live.send_request(self.h.repo, "prompt", about=h.ov.messages.add("Use blue", to=who, story=story).id, to=who)
            found.append(wait_for(lambda: "Queued" in h.notices()))

        self.when[BELL] = says
        self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual(found, [True], self.h.notices())

    @contextlib.contextmanager
    def panel(self) -> Iterator[panel.Project]:
        """It sees the run, although that is this program too, and starts none."""
        project = panel.Project(self.h.repo)
        with mock.patch.object(project, "_usage", mock.Mock(get=lambda: None)), mock.patch.object(panel, "owner_is_running", lambda _owner: True), mock.patch.object(panel.tell, "start"):
            yield project

    def asked_with(self, message: str) -> List[str]:
        """The stories that somebody built with this message."""
        return [title_in(prompt) for _name, role, prompt in self.h.prompts if role.startswith("implement") and message in prompt]

    def test_a_message_is_for_the_story_that_its_agent_is_at(self) -> None:
        self.plans = [a_plan(PIER, BELL)]
        self.together(PIER, BELL)
        both, sent = self.when[BELL], []

        def says(h: Harness, prompt: str) -> None:
            both(h, prompt)
            if not sent:  # the other one ends its step first, and the same agent reviews there
                sent.append(project.send(self.who[BELL][-1], "", "Use blue", "next"))
                sent.append(wait_for(lambda: self.status()[PIER] == "done", 40))

        self.when[BELL] = says
        with self.panel() as project:
            self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((sent, self.asked_with("Use blue")), (["queued", True], [BELL]))

    def test_who_is_interrupted_is_the_agent_that_the_user_wrote_to(self) -> None:
        self.plans = [a_plan(PIER)]
        works, stopped = threading.Event(), []

        def rings(h: Harness, _prompt: str) -> None:
            if not works.is_set():
                works.set()
                stopped.append(wait_for(h.ov._cancel_event.is_set, 20))

        def interrupts() -> None:  # while the run has an agent of its own, which plans
            self.book.add(BELL)
            self.assertTrue(works.wait(20))
            self.assertEqual(project.send(self.who[BELL][-1], "", "Use blue", "now"), "steered")
            self.assertTrue(wait_for(lambda: bool(stopped), 30))
            stopped.append(self.h.ov._cancel_event.is_set())

        self.when[BELL] = rings
        self.while_it_plans(interrupts)
        with self.panel() as project:
            self.go(always=True)
        self.all_done(PIER, BELL)
        self.assertEqual((stopped, self.asked_with("Use blue")), ([True, False], [BELL]))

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
def _gone(pid: int) -> bool:
    """Whether this child is over. It takes the exit code."""
    return os.waitpid(pid, os.WNOHANG)[0] == pid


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
    with (there.parent / "turns").open("a") as turns:
        turns.write("%d\n" % os.getpid())
    while (there.parent / "hold").exists():
        time.sleep(0.05)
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


# A run as the panel starts it, with a GitHub that is not there. It begins in the same way as the newer version.
RUN = """
import os, pathlib, sys
told = dict(os.environ)  # which the tests take out, with all that the user has set
from unittest import mock
from overseer import orchestrator, pull_watch, story_loop, tell
from overseer.forge import Place
from tests.test_story_run import FakeGitHub
github = FakeGitHub(pathlib.Path({origin!r}))
for module, name, value in (
    (story_loop, "GitHub", lambda _place, _root: github), (story_loop, "place_of", lambda _url: Place("github.com", "a/b")), (story_loop, "MERGE_LOOK_SECONDS", 0.05), (story_loop, "MERGED_LOOK_SECONDS", 0.01),
    (story_loop, "HANDS_LOOK_SECONDS", 0.02), (orchestrator, "WAIT_TICK_SECONDS", 0.02), (pull_watch, "CI_LOOK_SECONDS", 0.01), (pull_watch, "NO_CI_SECONDS", 0.05), (pull_watch, "CI_STARTS_SECONDS", 0.05),
):
    mock.patch.object(module, name, value).start()
os.environ.update(told)
sys.exit(tell.main())
"""


class TestAsPrograms(HandCase):
    """With the real program of a hand, and CLIs that are programs too."""

    def setUp(self) -> None:
        begins, left = hands._Process, hands._Left
        super().setUp()
        there, bins = self.h.root / "there", self.h.root / "bin"
        there.mkdir()
        bins.mkdir(exist_ok=True)
        for name in ("claude", "codex", "agy"):
            (bins / name).write_text(BUILDS.format(python=sys.executable, there=str(there)), encoding="utf-8")
            (bins / name).chmod(0o755)
        self.there = there
        for patched in (
            mock.patch.object(hands, "_Process", begins), mock.patch.object(hands, "_Left", left),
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

    def sleeps(self) -> Tuple[hands.Hands, int]:
        """A hand whose agent is in a long turn, and the process of that one."""
        (self.there / "sleeps").touch()
        story = self.book.add(PIER)
        self.book.choose(way="stories")
        many = hands.Hands(self.h.repo, self.h.ov._git_bytes)
        many.begin(1, story["id"], self.h.head(), of=1, base="main", remote="origin", settings=told_of(self.h.ov.config), no_review=False, cooldowns={}, pinned="")
        [hand] = many.busy
        self.addCleanup(hand.program.end)
        self.assertTrue(wait_for(lambda: (self.there / "pid").exists(), 30), self.said())
        return many, int((self.there / "pid").read_text())

    def test_nothing_goes_on_without_the_run(self) -> None:
        many, agent = self.sleeps()
        [hand] = many.busy
        hand.program._proc.stdin.close()  # as when the run was killed
        self.assertTrue(wait_for(lambda: hand.is_over, 30), self.said())
        self.assertFalse(_pid_alive(agent))
        self.assertIn("The run is gone", self.said())

    @unittest.skipUnless(os.name == "posix", "a program becomes another one")
    def test_one_that_was_left_to_a_newer_version(self) -> None:
        for how in ("ends", "is gone"):
            with self.subTest(how):
                (self.there / "pid").unlink(missing_ok=True)
                before, agent = self.sleeps()
                [left] = before.leave()
                before.busy[0].program._proc.stdin.close()  # as the other program does, which has only the pipe that was left to it
                after = hands.Hands(self.h.repo, self.h.ov._git_bytes)
                after.take_over([left])
                [hand] = after.busy
                self.assertEqual((hand.number, hand.story, hand.own_second, hand.is_over, hand.is_older), (1, left["story"], 1, False, True))
                self.assertFalse(wait_for(lambda: hand.is_over, 1.5), self.said())
                self.assertTrue(_pid_alive(agent))
                if how == "ends":
                    after.stop()
                else:
                    os.close(left["pipe"])
                    self.assertTrue(wait_for(lambda: _gone(left["pid"]), 30), self.said())
                    self.assertIn("The run is gone", self.said())
                self.assertTrue(wait_for(lambda: not _pid_alive(agent), 30))

    @unittest.skipUnless(os.name == "posix", "a program becomes another one")
    def test_a_run_becomes_the_newer_version_while_its_agents_work_on(self) -> None:
        package, said, hold = self.root / "src" / "overseer", self.root / "said.txt", self.there.parent / "hold"
        shutil.copytree(pathlib.Path(hands.__file__).parent, package, ignore=shutil.ignore_patterns("__pycache__"))
        settings = {"verify_command": "true", "providers": {"claude": {"enabled": False}}}  # that one gets its prompt in another way
        (self.h.repo / "overseer.json").write_text(json.dumps(settings), encoding="utf-8")
        git(self.h.repo, "add", "overseer.json")
        git(self.h.repo, "commit", "-qm", "chore: the checks")
        git(self.h.repo, "push", "-q", "origin", "main")
        for title in (PIER, BELL):
            self.book.add(title, "it can be seen")
        self.book.choose(way="stories")
        hold.touch()
        (self.root / "run.py").write_text(RUN.format(origin=str(self.h.origin)), encoding="utf-8")
        paths = {"PYTHONPATH": os.pathsep.join((str(package.parent), str(pathlib.Path(__file__).resolve().parents[1])))}
        with said.open("w") as out:
            run = subprocess.Popen([sys.executable, str(self.root / "run.py"), str(self.h.repo), "--stories", "always"], env={**os.environ, **paths}, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
        self.addCleanup(run.wait, 30)
        self.addCleanup(run.terminate)

        def until(what: Callable[[], object]) -> None:
            self.assertTrue(wait_for(lambda: bool(what()), 60), said.read_text(encoding="utf-8") + self.said())

        told = lambda: live.read_json(self.h.repo / ".overseer" / live.LIVE_NAME) or {}  # noqa: E731
        turns = lambda: (self.there.parent / "turns").read_text().split() if (self.there.parent / "turns").exists() else []  # noqa: E731
        until(lambda: len(turns()) == 2)
        agents, first = turns(), package / "__init__.py"
        first.write_text(re.sub(r"__version__ = .*", '__version__ = "99.1.0"', first.read_text(encoding="utf-8")), encoding="utf-8")
        live.send_request(self.h.repo, "renew")
        until(lambda: told().get("version") == "99.1.0" and len(told().get("hands") or []) == 2)
        self.assertEqual((told()["pid"], run.poll(), [_pid_alive(int(pid)) for pid in agents]), (run.pid, None, [True, True]))
        hold.unlink()
        until(lambda: self.status() == {PIER: "done", BELL: "done"})
        self.assertEqual(turns(), agents)  # nobody had to begin again
        live.send_request(self.h.repo, "stop")
        self.assertEqual((run.wait(60), told()["phase"], self.h.ov.store.read_lock()), (0, "idle", None), said.read_text(encoding="utf-8"))
