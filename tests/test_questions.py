"""A question from beginning to end: the user sees it once in the panel, with its choices, and it is gone after the answer.

Where it lies and when the answer comes makes no difference to the user, but it does to the code. Each test here is one such way."""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Tuple

from overseer import panel
from overseer.decisions import DecisionStore
from overseer.stories import StoryRefused, questions_of

from .helpers import Harness, git, wait_for
from .test_hands import BEAM, BELL, PIER, HandCase
from .test_story_run import a_plan

LASTS = 0.4  # what the panel shows for a shorter time is on its way from one state to the next
ASKED = [("Which beam?", ["white", "amber"])]


class Watched:
    """What waits for the user in the panel, as its overview counts it, and each change of it that lasted."""

    def __init__(self, project: panel.Project) -> None:
        self.project, self.states = project, []  # type: Tuple[panel.Project, List[List[Tuple[str, List[str]]]]]
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._look, daemon=True)
        self._thread.start()

    def now(self) -> List[Dict[str, Any]]:
        book = panel.StoryBook(self.project.root)
        found, waiting = [], [s for s in book.read()["stories"] if s["status"] == "waiting"]
        decisions = [d for d in self.project._decisions(self.project._asks(), self.project.live()) if not d["answer"]]
        for story in waiting:
            own = [d for d in decisions if d["id"] in story["decisions"]] or [{**q, "story": story["id"]} for q in questions_of(story)]
            found += own or [{"title": story["why"], "options": [], "story": story["id"]}]
        return found + [d for d in decisions if not any(d["id"] in s["decisions"] for s in waiting)]

    def _look(self) -> None:
        since, before = time.monotonic(), None
        while not self._over.wait(0.03):
            state = [(d["title"], [o["id"] for o in d["options"]]) for d in self.now()]
            if state != before:
                since, before = time.monotonic(), state
            elif time.monotonic() - since > LASTS and state != (self.states or [None])[-1]:
                self.states.append(state)

    def end(self) -> None:
        self._over.set()
        self._thread.join(10)


class TestQuestion(HandCase):
    def follow(self, *, agents: int, in_git: bool, in_project: bool = False, during: bool) -> None:
        """An agent that lights the pier asks for a beam. `in_project`: the project asks that already, and the agent waits for it.
        `during`: the answer comes while an agent works, the one that asks when the user can see the question then."""
        self.settings = {"decisions_dir": "questions" if in_git else ""}
        self.checks()
        self.book.choose(agents=agents)
        self.plans = [a_plan(PIER, BELL)]
        self.answers = {PIER: ["OVERSEER_NEXT: PAUSE_FOR_USER: choose in `beam`"]}
        (self.h.repo / "overseer.json").write_text(json.dumps(self.settings), encoding="utf-8")  # the panel reads it there
        if in_project:
            (self.h.repo / "questions").mkdir()
            (self.h.repo / "questions" / "decisions.json").write_text(json.dumps([BEAM]), encoding="utf-8")
        git(self.h.repo, "add", ".")
        git(self.h.repo, "commit", "-q", "-m", "chore: where the questions are")
        git(self.h.repo, "push", "-q", "origin", "main")
        answered = threading.Event()

        def asks(h: Harness, prompt: str) -> None:
            path = DecisionStore(h.repo, decisions_dir=self.settings["decisions_dir"]).items_path
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps([] if "White" in prompt else [BEAM]), encoding="utf-8")
            if in_project and during:
                answered.wait(40)

        def rings(_h: Harness, _prompt: str) -> None:
            if during:
                answered.wait(40)

        self.when = {PIER: asks, BELL: rings}
        watched = Watched(panel.Project(self.h.repo))
        self.addCleanup(watched.end)
        self.in_background()
        said = lambda: f"{self.status()}\n{watched.states}\n{self.h.notices()}"  # noqa: E731
        expected = {PIER: "doing" if in_project else "waiting", BELL: "doing"} if during else {PIER: "waiting", BELL: "done"}
        if during and in_project and agents == 1:
            expected[BELL] = "todo"
        self.assertTrue(wait_for(lambda: self.status() == expected and watched.states[-1:] == [ASKED], 40), said())
        self.assertTrue(wait_for(lambda: self.is_taken(watched), 10), said())
        answered.set()
        self.assertTrue(wait_for(lambda: set(self.status().values()) == {"done"} and watched.states[-1] == [], 40), said())
        watched.end()
        self.assertEqual([state for state in watched.states if state], [ASKED], said())
        self.assertEqual(len(self.who[PIER]), 2, said())  # one that asks, and one that has the answer

    def is_taken(self, watched: Watched) -> bool:
        """The user answers where the panel asks. Once more, when the question went from the story to the project at that moment."""
        [asked] = watched.now()
        try:
            if "story" in asked:
                self.book.reply(asked["story"], "", "white", asked["question"])
            else:
                watched.project.answer("beam", "white", "", asked["question"])
        except (StoryRefused, panel.Refused):
            return False
        return True

    def test_on_the_branch_with_one_agent(self) -> None:
        self.follow(agents=1, in_git=True, during=False)

    def test_on_the_branch_with_one_agent_while_it_works(self) -> None:
        self.follow(agents=1, in_git=True, during=True)

    def test_on_the_branch_with_more_agents(self) -> None:
        self.follow(agents=2, in_git=True, during=False)

    def test_on_the_branch_with_more_agents_while_one_works(self) -> None:
        self.follow(agents=2, in_git=True, during=True)

    def test_outside_of_git_with_one_agent(self) -> None:
        self.follow(agents=1, in_git=False, during=False)

    def test_outside_of_git_with_one_agent_while_it_works(self) -> None:
        self.follow(agents=1, in_git=False, during=True)

    def test_outside_of_git_with_more_agents(self) -> None:
        self.follow(agents=2, in_git=False, during=False)

    def test_outside_of_git_with_more_agents_while_one_works(self) -> None:
        self.follow(agents=2, in_git=False, during=True)

    def test_in_the_project_with_one_agent(self) -> None:
        self.follow(agents=1, in_git=True, in_project=True, during=False)

    def test_in_the_project_with_one_agent_while_it_works(self) -> None:
        self.follow(agents=1, in_git=True, in_project=True, during=True)

    def test_in_the_project_with_more_agents(self) -> None:
        self.follow(agents=2, in_git=True, in_project=True, during=False)

    def test_in_the_project_with_more_agents_while_they_work(self) -> None:
        self.follow(agents=2, in_git=True, in_project=True, during=True)
