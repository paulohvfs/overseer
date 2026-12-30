"""The program of a hand (see `hands`): it builds one story in a worktree of its own and has it reviewed. It pushes nothing, opens no
pull request and runs no checks. The run does all that, once it has put the story on top of what was built before it."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from .comments import Comments
from .config import as_told
from .decisions import DecisionStore
from .hands import DID_NAME, SETTINGS_NAME, TURNS_NAME, at_work, stories_at_work
from .live import works_for
from .pull_watch import Verdict
from .state import STATE_DIR_NAME, atomic_write_json
from .stories import Story
from .story_loop import StoryLoop, StoryTurns
from .ui import plain_line

if TYPE_CHECKING:
    from .orchestrator import Overseer, TurnOutcome

FETCH_TRIES = 4
FETCH_AGAIN_SECONDS = 3.0


class HandLoop(StoryLoop):
    """Its base is not checked out here but in the project, so between two stories HEAD is on no branch."""

    def __init__(self, overseer: "Overseer", *, story: int, base: str, remote: str, project: DecisionStore, upon: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(overseer)
        self._number, self._base, self._remote, self._project = story, base, remote, project
        self._upon = upon  # the story that this one needs and that is not merged yet, with its commit
        self.came = ""  # what became of the story, as the run counts it
        self.by_pull = self._merges = True

    def run(self, *, draw_header: bool, auto_cross_review: Optional[bool]) -> List["TurnOutcome"]:
        o = self.o
        self._options = {"max_steps": None, "auto_cross_review": auto_cross_review}
        o.config.auto_push = False
        try:
            self.came = self._build(self._read(self._number))
        finally:
            o._story = None
        return self._outcomes

    # --- What the run does later, for all of them

    @property
    def checks_in_copy(self) -> bool:
        return True

    @property
    def copy_is_known(self) -> bool:
        return True

    def _tell_checks(self) -> None:
        self.o.live.tell(place="copy")

    def check_in_copy(self) -> str:
        if self.o._story is not None:
            self.book.update(self.o._story.number, unchecked=self.o.head_sha())
        return "goes on"

    def send_checked(self) -> None:
        pass

    def _deliver(self, story: Story, comments: Comments, fixes: int) -> Tuple[str, Optional[Verdict]]:
        self.book.update(story["id"], stage="later")
        self._tell(f"“{story['title']}” is built, and goes to the others that wait for their checks", "ok", about="story")
        return ("later" if self._home() else "stopped"), None

    def _before(self, story: Story) -> Optional[Story]:
        return None

    def _open_at_home(self) -> List[Dict[str, Any]]:
        """HEAD stays on the commit of the story, so what is open here says nothing of the project: a question that only the
        story has would lose its choices, and the story would go on without an answer."""
        if _is_ignored(self.o, self.o.decisions.items_path):
            self.o.decisions.give_to(self._project)  # now, and not only when this program ends: the panel shows the choices from there
        return self._project.open_and_answered()[0]

    def _answered_meanwhile(self, story: Story, turns: StoryTurns, opened: Set[str]) -> bool:
        """What the project asked already is answered there, also while the agent here works."""
        decisions = self.o.decisions
        decisions.take_from(self._project, items=False, answers=_is_ignored(self.o, decisions.answers_path))
        return super()._answered_meanwhile(story, turns, opened)

    # --- Its branch

    def _goes_on_top_of(self) -> Optional[Tuple[int, str]]:
        return (self._upon["story"], self._upon["sha"]) if self._upon else None

    def _home(self, *, update: bool = False) -> bool:
        o, here = self.o, self.o.current_branch()
        if not here:
            return True
        if o._dirty_agent_paths():
            self._tell(f"The worktree stays on {here}, with what is not finished there", "warn")
            return False
        return self._switch("--detach", o.head_sha())

    def _catch_up(self) -> bool:
        return self._fetch() and self._switch("--detach", self._there)

    def _fetch(self) -> bool:
        """The run and the other hands do the same at times, and git lets one of them do it."""
        for left in range(FETCH_TRIES - 1, 0, -1):
            if self.o._git("fetch", "--no-tags", self._remote, self._base, timeout=600)[0] == 0:
                return True
            if self._asked_to_end():
                break
            time.sleep(FETCH_AGAIN_SECONDS / left)
        return super()._fetch()


def work(overseer: "Overseer", told: Dict[str, Any]) -> int:
    """Builds the story. What came of it is in the book of the stories."""
    project, worktree = pathlib.Path(told["project"]), pathlib.Path(told["worktree"])
    overseer.no_review = bool(told.get("no_review"))
    overseer.hand, overseer.own_second = int(told["hand"]), int(told["own_second"])
    overseer.others = lambda: at_work(project, worktree)
    overseer.messages.elsewhere = lambda: stories_at_work(project, worktree)
    overseer.session.keep_turns_in(project / STATE_DIR_NAME / "runs", TURNS_NAME.format(overseer.hand))
    for name, until in (told.get("cooldowns") or {}).items():
        overseer.store.set_cooldown(name, float(until))
    if told.get("pinned"):
        overseer.session.set_pinned_provider(str(told["pinned"]))
    decisions, theirs = overseer.decisions, DecisionStore(project, decisions_dir=overseer.config.decisions_dir)
    loops: List[HandLoop] = []
    overseer.story_loop = lambda o: loops.append(HandLoop(o, story=int(told["story"]), base=str(told["base"]), remote=str(told["remote"]), project=theirs, upon=told.get("upon"))) or loops[-1]
    decisions.take_from(theirs, items=_is_ignored(overseer, decisions.items_path), answers=_is_ignored(overseer, decisions.answers_path))
    try:
        overseer.run_autonomous_loop(always=True, stories=True, draw_header=False)
    finally:
        atomic_write_json(worktree.parent / DID_NAME, {"did": overseer._did, "steps": overseer._steps, "asks": any(loop.came == "asks" for loop in loops)})
        if _is_ignored(overseer, decisions.items_path):
            decisions.give_to(theirs)
    return 1 if overseer.loop_failed else 0


def _is_ignored(overseer: "Overseer", path: pathlib.Path) -> bool:
    """What git has comes and goes with the commits."""
    return overseer._git("ls-files", "--error-unmatch", "--", str(path))[0] != 0


def main() -> int:
    from .cli import in_terminal  # noqa: PLC0415 - it needs all of this module's siblings
    from .orchestrator import Overseer  # noqa: PLC0415

    told = json.loads(sys.argv[1])
    worktree = pathlib.Path(told["worktree"])
    works_for(worktree, pathlib.Path(told["project"]))
    overseer = Overseer(as_told(worktree, json.loads((worktree.parent / SETTINGS_NAME).read_text(encoding="utf-8"))))

    def with_the_run() -> None:
        """Nobody writes there: it ends when the run is gone. Not with `sys.stdin`, whose lock Python wants when it ends."""
        while os.read(sys.stdin.fileno(), 1):
            pass
        print(plain_line("The run is gone, so this ends too"), flush=True)
        overseer.handle_live_line("/stop")

    threading.Thread(target=with_the_run, name="overseer-run-is-there", daemon=True).start()
    return in_terminal(lambda: work(overseer, told))
