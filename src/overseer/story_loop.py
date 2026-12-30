"""The run that builds story by story: it divides the epics into stories, builds one story at a time with the loop of `Overseer`, and
delivers each one, straight to the branch or as a pull request that waits for CI.

A story that needs the user is set aside, so that the others go on. What was made of it waits on its own branch.

A nonstop run does not stand still while CI has a story: it builds the next one, on top of that when Overseer merges, and CI gets
that too. They are merged in the order in which they were built. The same goes for the checks here when they run in a copy of the
project: a story has its pull request once they passed, and the next one is built meanwhile. What an answer of the user asks for is one story each, but those
that only have to be recorded go together.

When the user wants several agents to build at the same time, each story goes to a hand (see `hands`). The run builds none itself
then: it puts what they built one on top of the other, has that checked, and merges it.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Mapping, Optional, Set, Tuple

from . import __version__, both_sides, copy_checks
from .comments import FINDING_RULE, LOOK, Comments, last_look, last_review, left_as_it_is, notes_in, rejections, to_resolve, who_helps
from .config import told_of
from .copy_checks import CheckRun, CopyChecks, CopyProblem
from .decisions import _question_digest, items_in
from .elsewhere import ALL, Chosen, computer_named, computers, this_computer
from .forge import ForgeError, GitHub, Pull, has_workflows, link_in, place_of
from .guide import NEW_GUIDE, find_guide, says_what_to_build
from .hands import MAX_FAILED, Hand, Hands, at_work
from .history import closing_of
from .live import project_dir
from .media import Gallery, has_media
from .mediate import ASK, HAND_OVER, TAKE_OUT, LookProblem, look_request, read_look
from .providers import parse_review_verdict
from .pull_watch import ASIDE, CHANGED, CLOSED, COMMENTS, CONFLICTS, FAILED, GOES_BACK, MERGED, PASSED, SILENT_LOOK_SECONDS, Line, PullWatch, Verdict
from .router import held_until
from .state import OverseerStore
from .stories import (
    BRANCH_FOLDER,
    REVIEWER_RULE,
    Epic,
    PlanProblem,
    Story,
    StoryBook,
    asked_before,
    checks_problem,
    ci_problem,
    conflict_beside,
    conflict_with,
    done_when_in,
    epic_of,
    goal_of,
    held_by,
    held_up,
    ideas_in,
    is_blank,
    is_heard,
    known_in,
    named_in,
    names_epic,
    nothing_new,
    only_its_review,
    plan_request,
    read_epics,
    read_plan,
    rules_of,
    seen_before,
    settled_by,
    slug,
    to_divide,
    to_write_out,
    together_with,
    tasks_of,
    when_done,
    where_ideas_go,
    with_in,
    with_others,
    without,
    write_request,
)
from .team import load_team
from .ui import format_notice, format_rule, plain_line, supports_color
from .updates import takes_over
from .words import listed, name_of, plural, span

if TYPE_CHECKING:
    from .orchestrator import Overseer, TurnOutcome

MAX_WHY = 600  # of what a story says that waits for the user
MERGE_LOOK_SECONDS = 300.0
REST_SECONDS = 1800.0
MAX_ASIDE = 3  # stories in a row that could not be finished: then something is wrong with more than one story
MAX_CI_FIXES = 3
MAX_IN_CI, IN_CI_AFTER_A_FIX = 4, 2  # pull requests at the same time: when one fails, CI has looked at those on top of it for nothing
HANDS_LOOK_SECONDS = 1.0
ROOM_LOOK_SECONDS = 10.0  # between two looks at who works and who has quota
MAX_BUILT = 2  # stories that are built and cannot go to CI yet, before no other one is begun: for each agent that builds beside the run
SAME_AGAIN_SECONDS = 10.0  # before a round of the run that changed nothing is made again
SEND_AGAIN_SECONDS = 60.0
COPIES_DIR = "copies"
MERGE_TRIES = 3  # GitHub also refuses one when something else was merged at that moment
MERGED_LOOKS, MERGED_LOOK_SECONDS = 15, 2.0  # GitHub may take a moment to see what it has just got, and shows the old state until then


class StoryTurns:
    """The story that is being built, for the loop that builds it."""

    def __init__(self, overseer: "Overseer", book: StoryBook, number: int, *, may_leave: Callable[[], bool]) -> None:
        self._overseer, self._book, self.number, self.may_leave = overseer, book, number, may_leave
        self.comments = Comments(book, number)
        self.extra = ""  # what CI said
        self.only_joins = False  # it is built, and has only to be brought together with another story
        self.approved = ""  # the commit with the story that passed its review before that
        self.both: List[str] = []  # the files that both changed
        self.result, self.why = "", ""  # built, asks or failed
        self.needs_user = ""  # why the review does not get it any further without the user
        self.asks: List[Dict[str, Any]] = []  # what the user is asked then, besides the decisions of the project
        self._failures = 0

    def _story(self) -> Tuple[Dict[str, Any], Story]:
        data = self._book.read()
        return data, next(s for s in data["stories"] if s["id"] == self.number)

    @property
    def title(self) -> str:
        return str(self._story()[1]["title"])

    def goal(self, *, review: bool = False, fix: bool = False) -> str:
        data, story = self._story()
        return goal_of(story, epic_of(data, story), self.extra, titles={s["id"]: s["title"] for s in data["stories"]}, review=review, fix=fix, others=with_others(data, self.number, review=review))

    def settles(self) -> List[str]:
        return settled_by(self._story()[1])

    def is_kept(self, answer: Mapping[str, Any]) -> bool:
        return is_heard(self._book.read(), answer)

    def rules(self) -> List[str]:
        data, story = self._story()
        return rules_of(story, nonstop=bool(self._overseer._always), ideas=where_ideas_go(data, self.number))

    def review_rule(self) -> str:
        data, story = self._story()
        asked = [item for item in self._overseer.decisions.open_and_answered()[0] if data["asks"].get(_question_digest(item), self.number) == self.number]
        shown = seen_before(data) if any(map(has_media, asked)) else ""
        meanwhile = (
            "\n\nThe checks of the project run on this commit in a copy, during your review or after it, and nothing is merged before they pass. So do not wait for them, do not run all of them yourself, "
            "and do not reject the work because their result is missing: a log in this checkout is of another commit." if story["unchecked"] else ""
        )
        return REVIEWER_RULE + where_ideas_go(data, self.number) + FINDING_RULE + shown + meanwhile

    def to_resolve(self) -> str:
        """The findings of the review that sent it back, and how the author answers them."""
        return to_resolve(self._story()[1])

    def left(self) -> List[str]:
        return left_as_it_is(self._story()[1])

    def heard(self, answer: str, provider: str, *, review: bool) -> None:
        """What a turn said besides its work: when a story of the user is done, what a review found and what became of that,
        notes for other stories, and ideas for new ones."""
        story = self._story()[1]
        self._book.wrote(self.number, provider, review=review)
        said = "" if review or story["done_when"] else done_when_in(answer)
        if said:
            self._book.update(self.number, done_when=said)
        verdict = parse_review_verdict(answer) if review else ""
        if verdict:
            self._book.update(self.number, unreviewed="", known=list(dict.fromkeys([*story["known"], *known_in(answer)])))
            self.comments.reviewed(provider, answer, approved=verdict == "APPROVED", otherwise=closing_of(answer, "review"))
        elif not review:
            self.comments.resolved(provider, answer)
        named = None if review else with_in(answer)
        joined = self._book.do_together(self.number, named) if named is not None else []
        if joined:
            names = listed([f"“{plain_line(other['title'])}”" for other in joined])
            self._overseer._emit(format_notice(f"{names} {'goes' if len(joined) == 1 else 'go'} with this story", kind="info", about="story", color=supports_color(self._overseer.out)))
        for other in self._book.leave_notes(notes_in(answer), provider, self.number):
            self._overseer._emit(format_notice(f"{name_of(provider)} left a note on “{plain_line(other['title'])}”", kind="info", about="story", more=f"/stories {other['id']}", color=supports_color(self._overseer.out)))
        new = self._book.add_ideas(ideas_in(answer), provider, f"{name_of(provider)} noticed it {'in the review of' if review else 'while building'} “{story['title']}”", self.number)
        for idea in new:
            of = next((f" for “{s['title']}”" for s in self._book.read()["stories"] if s["id"] == idea["part_of"]), "")
            self._overseer._emit(format_notice(f"An idea from {name_of(provider)}{of}: {idea['title']}", kind="info", about="idea", more="/stories ideas", color=supports_color(self._overseer.out)))

    def brings_together(self, said: str, both: List[str], built: str) -> None:
        """The next turn does that, from here. `built` is the commit with the story as it was, or "" when it was not built yet."""
        self.extra, self.only_joins, self.both = said, self.only_joins or bool(built), both
        self.approved = built if self._story()[1]["reviewed_by"] else ""

    # --- When the review sends it back again and again

    def who_helps(self) -> str:
        return who_helps(self._story()[1])

    def times_back(self) -> int:
        return len(rejections(self._story()[1]))

    def had_part(self, author: str) -> Tuple[List[str], List[str]]:
        """Who only reviewed it, and who built it, with the one that wrote last at the end."""
        story = self._story()[1]
        built = [*(name for name in story["built_by"] if name != author), author]
        return [name for name in story["reviewed_by"] if name not in built], built

    def look_request(self, target: str, author: str, *, can_hand_over: bool, problem: str) -> str:
        return look_request(self._story()[1], goal=self.goal(review=True), target=target, author=author, can_hand_over=can_hand_over, problem=problem)

    def looked(self, provider: str, answer: str, author: str, *, can_hand_over: bool) -> str:
        """An agent found out why it does not get through. Returns what is wrong with its answer, or "" when it counts."""
        try:
            look = read_look(answer, can_hand_over=can_hand_over)
        except LookProblem as exc:
            return str(exc)
        self.comments.looked(provider, look.why, choice=look.choice, how=look.how, later=[title for title, _ in look.later], instead_of=author if look.choice == HAND_OVER else "")
        self._book.add_ideas([(title, about, 0) for title, about in look.later], provider, f"It was there before “{self.title}”, whose review found it", self.number)
        if look.choice == ASK:
            self.needs_user, self.asks = look.question, [look.as_question(self.number)]
        who = name_of(provider)
        said = {ASK: f"{who} leaves it to you how it goes on", HAND_OVER: f"{who} has another agent go on with it", TAKE_OUT: f"{who} took out what was there before: {listed([title for title, _ in look.later])}"}.get(look.choice, f"{who} said how to go on")
        self._overseer._emit(format_notice(said, kind="info", about="story", more=plain_line(look.why), color=supports_color(self._overseer.out)))
        return ""

    def has_to_fix(self) -> bool:
        """Whether that agent left something to do. If not, the review only has to look again."""
        look = last_look(self._story()[1])
        return not look or bool(look["how"])

    def instead_of(self) -> List[str]:
        """Who does not go on with it while somebody else can."""
        look = last_look(self._story()[1])
        return [look["instead_of"]] if look and look["instead_of"] else []

    def is_up_to_user(self) -> None:
        """The review sent it back once more after all that."""
        story = self._story()[1]
        look, last = last_look(story), last_review(story)
        looked = f", after {name_of(look['by'])} had looked at why" if look else ""
        found = plain_line((last["found"][0]["text"] if last["found"] else last["text"]) if last else "")
        self.needs_user = f"The review sent it back again{looked}{f'. It found: {found}' if found else ''}"[:MAX_WHY]

    def waits_for_review(self, sha: str) -> None:
        """From here on only its review is missing, until there is a verdict."""
        self._book.misses_only_review(self.number, sha)

    def late(self) -> List[str]:
        """Those whose review of it did not come to an end in time."""
        return list(self._story()[1]["late"])

    def was_late(self, provider: str) -> None:
        self._book.update(self.number, late=[*(name for name in self.late() if name != provider), provider])

    def is_built(self, head: str) -> bool:
        """Whether nothing but the review of this commit is missing. Not when somebody asked for something since."""
        return not self.extra and only_its_review(self._story()[1], head) and not self.comments.waiting()

    def _is_through(self, last: "TurnOutcome") -> bool:
        """Whether a pause came when nothing was left to do for this story. Then the next run has no agent look at it again."""
        o = self._overseer
        return last.ok and last.status != "PAUSED" and last.control_signal == "DONE" and not (o.loop_failed or o._dirty_agent_paths() or o._unapproved_commits(o.head_sha()))

    def ends(self, outcomes: List["TurnOutcome"]) -> bool:
        """After a round: whether the loop is through with this story. Without quota it is not, and waits."""
        o, last = self._overseer, outcomes[-1] if outcomes else None
        self.result, self.why = "", ""
        if self.needs_user:
            self.result, self.why = "asks" if self.asks else "failed", self.needs_user
            return True
        if o._stop_requested or last is None or last.nobody or o.fix_waits or (o._pause_requested and not self._is_through(last)):
            return o._stop_requested or o._pause_requested
        if o.fix_asks or last.control_signal == "PAUSE_FOR_USER":
            self.result, self.why = "asks", plain_line(o.fix_asks or last.pause_reason)
            return self.may_leave()
        if last.ok and last.status != "PAUSED" and not o.loop_failed:
            self._failures = 0
            self.result = "built" if last.control_signal != "CONTINUE" else ""
            return bool(self.result)
        self._failures += 1
        self.result, self.why = "failed", o._trouble or plain_line(last.pause_reason)
        return self._failures > 1 and self.may_leave()

    def put_off(self) -> None:
        """The run ends before the next try, which is up to the next run then: the user has nothing to do for it."""
        if self.result == "failed":
            self.result = self.why = ""


class StoryLoop:
    def __init__(self, overseer: "Overseer", *, connect: Optional[Callable[[Any], GitHub]] = None) -> None:
        self.o = overseer
        self.book = StoryBook(overseer.repo_root)
        self._connect = connect or (lambda place: GitHub(place, overseer.repo_root).connect())
        self._github: Optional[GitHub] = None
        self._base = self._remote = ""
        self.by_pull = self._merges = False
        self._outcomes: List["TurnOutcome"] = []
        self._seen = self.book.stamp(), 0  # the stories and the answers as this run last looked at them
        self._put: List[str] = []  # the files with the changes of both that the last merge needed no agent for
        self._unwritten: List[int] = []  # epics that could not be written out in this run
        self._guide_done = False  # so the planner looks for what comes next by itself
        self._line = Line(self._look_at)  # the stories that CI has while the next one is built
        self._behind = False  # something was merged that the local base does not have
        self._in_the_way: List[str] = []  # files that keep the checkout from the branch of the story
        self._ends = False  # what the others have not finished waits for the next run
        self._room = MAX_IN_CI
        self.ci_is_there = False  # and Overseer sees what it says
        self._told_checks = "here"  # where they run, as this run last said
        self._copies: Optional[CopyChecks] = None
        self._no_copy = ""  # why they cannot run in one
        self._told_why_here = False
        self._silent = ""  # the other computer, while it does not run them
        self._send_after = 0.0  # a push that did not get through is tried again then
        self._told_no_ci = False
        self._silent = False  # the user was told that GitHub does not answer
        self._other_ci = False  # a service that nothing in the repository tells of
        self._held: Dict[int, object] = {}  # stories that are built, and how it was when they could not go to CI
        self._stood: object = None  # how everything was after the last round that only put a story off
        self._nothing_since = -1  # how many stories were done when nothing was left to plan
        self._hands = Hands(overseer.repo_root, overseer._git_bytes)
        self._hands.take_over((overseer.taken_over or {}).get("hands", []))
        self._own = 0  # the story that the run builds itself
        self._told_alone = ""  # why one agent builds after the other all the same
        self._one_more, self._look_at_room = "", 0.0  # the free agent that takes no place now, and when that is looked at again
        self._told_free = False  # the user knows of it
        self._told_held = 0  # the story of the run that others wait for, once the user knows
        self._told_first: List[int] = []  # and those that all of the list waits for
        self._aside = 0  # stories in a row that could not be finished. A question of an agent is none

    def _tell(self, text: str, kind: str = "info", *, more: str = "", about: str = "") -> None:
        self.o._emit(format_notice(text, kind=kind, more=more, about=about, color=supports_color(self.o.out)))

    def _answers(self) -> int:
        return len(self.o.decisions.open_and_answered()[1])

    def _asked_to_end(self) -> bool:
        return bool(self.o._stop_requested or self.o._pause_requested)

    # --- The run

    def run(self, *, draw_header: bool, auto_cross_review: Optional[bool]) -> List["TurnOutcome"]:
        """Builds one story, or with a nonstop run one after the other, epic after epic."""
        o = self.o
        self._options = {"max_steps": None, "auto_cross_review": auto_cross_review}
        self._show_hands()
        problem, tries = self._problem(), 0
        while problem and any(not hand.is_over for hand in self._hands.busy) and o._wait_for_next_round(SEND_AGAIN_SECONDS, problem, "network", "" if tries else None):
            problem, tries = self._problem(), tries + 1  # a moment ago all was well, and they work on meanwhile
        if problem:
            o.loop_failed = True
            self._tell(f"No story was begun: {problem}", "error")
            self._end_hands(at_once=False)
            return []
        if draw_header and supports_color(o.out):
            pf = o.preflight()
            if pf.ok:
                o._draw_header(pf)
        pushes = o.config.auto_push
        o.config.auto_push = pushes and not self.by_pull  # a pull request gets the story once, when it is approved
        o.others = lambda: at_work(o.repo_root, o.repo_root)
        o.messages.elsewhere = lambda: self._hands.stories
        went = False
        if o.taken_over:
            self._hands.ask("pause")  # each one takes the newer version after its turn: see `_take_from_hands`
            busy = len(self._hands.busy)
            self._tell(f"The run goes on with Overseer {__version__}", "ok", more=f"{plural(busy, 'agent works', 'agents work')} on, and {'' if busy == 1 else 'each '}takes it after its turn" if busy else "")
        try:
            self._go_on()
            went = True
        finally:
            self._ends = True
            wanted = went and o._renewing and o._pause_requested
            makes_room = wanted and takes_over()
            if not makes_room:
                if wanted:
                    self._tell("The newer version begins once this run is over", about="wait")
                o.live.ends(f"{'Stopped' if o._stop_requested else 'Paused'}{o._asked}" if self._asked_to_end() else "")
                self._end_hands(at_once=not went)
            o.config.auto_push = pushes
            o._story = None
            self._line.stop()
            if self._copies:
                self._copies.stop(but=self._hands.stories)
            if makes_room:
                self._take_from_hands()
                o.left = {"from": __version__, "hands": self._hands.leave()}
            else:
                self._tell_what_is_left()
        return self._outcomes

    def _tell_what_is_left(self) -> None:
        for watch in self._line.open:
            self._tell(f"“{self._read(watch.story)['title']}” is {'in its pull request, and not merged yet' if watch.number else 'built, and its checks have not passed yet'}", more="The next run goes on with it")
        begun = self.book.of_branch(self.o.current_branch())
        if begun and begun["status"] == "doing":
            self._tell(f"The checkout stays on {begun['branch']}, because “{begun['title']}” is not finished", more=f"The next run goes on with it. `git switch {begun['base']}` goes back")

    def checks_run_out(self) -> bool:
        """For a newer version that is to take the place of this run: none begin any more. Returns whether those that run are over.
        Not before they passed in a copy once: a turn waits for that, and the run ends after it."""
        return not self._copies or not self.copy_is_known or self._copies.run_out()

    def _problem(self) -> str:
        """Why no story can be delivered as the user wants it, or ""."""
        o, data = self.o, self.book.read()
        self.by_pull, self._merges = data["deliver"] == "pr", data["merge"] == "overseer"
        if not o.config.auto_commit:
            return "each one is built in commits, and automatic commits are off (`auto_commit`)"
        if is_blank(data) and not says_what_to_build(o.repo_root, find_guide(o.config)):
            return f"nothing says yet what to build here. Write it down in a guide such as `{NEW_GUIDE}`, or add an epic with `/stories epic add <title>`"
        here = o.current_branch()
        self._base = next((s["base"] for s in data["stories"] if s["branch"] and s["branch"] == here and s["base"]), here)
        if not self.by_pull:
            return ""
        if not self._base:
            return "HEAD is detached, and pull requests need a branch to go to. `git switch` goes back to one"
        self._remote = o._push_remote(self._base)
        if not self._remote:
            return "pull requests need a remote, and this repository has none"
        place = place_of(o._push_urls(self._remote)[0])
        try:
            if place is None:
                raise ForgeError(f"`{self._remote}` is not on GitHub")
            self._github = self._connect(place)
        except ForgeError as exc:
            if self._merges:
                return f"Overseer cannot merge there, because {_lower(str(exc))}. Or choose to merge the pull requests yourself"
            self._tell(f"You open the pull requests yourself: {_lower(str(exc))}", "warn", more="Overseer pushes the branch of each story, and shows the link")
        else:
            self.ci_is_there = self._has_ci()
            o.live.tell(ci=self.ci_is_there, moves=True)
            if data["checks"] == "ci" and not self.ci_is_there:
                self._tell("The checks run here all the same, because this repository has no CI for pull requests", "warn", about="checks")
            self._tell(f"Pull requests go to {place.path if place else ''} as {self._github.account}{', and Overseer merges them once they pass' if self._merges else ', and you merge them'}", about="push")
        return ""

    @property
    def checks_in_ci(self) -> bool:
        """The user may leave the checks to CI. Not where there is none that Overseer can see: then nothing would check it."""
        return self.by_pull and self.ci_is_there and self.book.read()["checks"] == "ci"

    @property
    def checks_in_copy(self) -> bool:
        """The user may have the checks run in a copy of the project, so that nobody waits for them. Only for pull requests that
        Overseer opens: it holds those back until the checks passed."""
        if not (self.by_pull and self._github) or self._no_copy or (self._copies and self._copies.problem):
            return False
        book, command = self.book.read(), self.o.config.verify_command
        return book["checks"] == "copy" and book["copy"] != {"command": command, "works": False} and not any(name in command for name in ("{plan}", "{task}"))

    @property
    def copy_is_known(self) -> bool:
        """Whether these checks passed in a copy before. Until then the agents wait for them there too."""
        return self.book.read()["copy"] == {"command": self.o.config.verify_command, "works": True}

    def _tell_checks(self) -> None:
        """Where they run, when that is another place than before."""
        o = self.o
        if not (o.config.run_verify and o.config.verify_command.strip()):
            return
        place = "copy" if self.checks_in_copy else "here" if o.checks_here else "ci"
        o.live.tell(place="first" if place == "copy" and not self.copy_is_known else place)
        on = self.book.read()["on"]
        if place == "copy" and self.copy_is_known and (on == ALL or computer_named(on)):
            free = [one.name for one in computers() if not one.rests_until()]
            place = listed([this_computer(), *free], 9) if on == ALL else on if on in free else this_computer()
            on = on if free else ""
        if place == "here" and self.book.read()["checks"] == "copy" and self.by_pull and not self._told_why_here:
            self._told_why_here = True
            why = (
                "they need to know the plan or the task" if any(name in o.config.verify_command for name in ("{plan}", "{task}")) else "Overseer does not open the pull requests here" if not self._github
                else self._no_copy or (self._copies.problem if self._copies else "") or "they failed in a copy before, and passed here"
            )  # fmt: skip
            self._tell(f"The checks run here and not in a copy, because {plain_line(why)}", "warn", about="checks")
        if place != self._told_checks:
            says = {"here": "The checks run here again, before the review", "copy": "The checks run in a copy of the project, and the agents go on meanwhile", "ci": "The checks run only in CI, as you chose"}
            self._tell(says.get(place, f"The checks run on {place}{', one story on each' if on == ALL else ''}, and the agents go on meanwhile"), about="checks")
            self._told_checks = place

    # --- The checks in a copy

    def check_in_copy(self) -> str:
        """For the loop that builds a story: its new commit is checked in a copy from now on, so that the review can begin. Returns
        "goes on", "here" when they have to run here, "tried" when they failed in the copy and were never known to pass in one, or
        "stopped". What did not pass is held back by `_deliver`."""
        turns = self.o._story
        if turns is not None:
            self._tell_checks()  # the user may have chosen another place since the story began
        if turns is None or not self.checks_in_copy:
            self.send_checked()
            return "here"
        run = self._check(turns.number, self.o.head_sha())
        self.send_checked()
        if run is None:
            return "here"
        if self.copy_is_known:
            return "goes on"
        return self._wait_for_the_first(run)

    def _wait_for_the_first(self, run: CheckRun) -> str:
        """Nobody knows yet whether these checks work in a copy at all, so the agents wait for them once."""
        o, copies = self.o, self._copies
        assert copies is not None
        o.live.tell(phase="verify", provider="", role="", detail="", command=run.command[:600])
        with o._spinner("", "In a copy of the project", stage="Check"):
            while not run.over and not o._stop_is_requested():
                copies.wait(copy_checks.POLL_SECONDS)
        o.live.tell(phase="between")
        if o._stop_is_requested():
            return "stopped"
        if run.state == copy_checks.PASSED:
            self.book.tried_in_copy(run.command, True)
            o.live.tell(place="copy")
            return "goes on"
        return "tried" if run.state == copy_checks.FAILED else "here"

    def checked_here(self, passed: bool, *, tried: bool) -> None:
        """What the checks in the checkout said about the story that is built. `tried` is when they failed in the copy just before."""
        turns = self.o._story
        if turns is None or not passed:
            return
        run = self._copies.of(turns.number) if self._copies else None
        if tried and run:
            self.book.tried_in_copy(run.command, False)
            self._tell("The checks fail in a copy of the project and pass here. So they go on here, before the review", "warn", about="checks", more="Something in the project depends on the folder it is in")
            self._runs_here()
        self._drop_checks(turns.number)

    def _drop_checks(self, number: int) -> None:
        if self._copies:
            self._copies.forget(number)
        story = self._read(number)
        if story["unchecked"] or story["mends"]:
            self.book.update(number, unchecked="", mends=None)

    def _check(self, number: int, sha: str) -> Optional[CheckRun]:
        """Begins them. None when there can be no copy."""
        o, place = self.o, project_dir(self.o.repo_root)
        try:
            if place is None:
                raise CopyProblem("there is no home directory to put it in")
            self._copies = self._copies or CopyChecks(
                o.repo_root, place / COPIES_DIR, o._git_bytes, self._checks_told, Chosen(o.repo_root, self.book, self._computer_told),
                failed=[(s["id"], s["mends"]["built"], s["mends"]["printed"], s["mends"]["copy"]) for s in self.book.read()["stories"] if s["mends"] and s["mends"]["built"] and pathlib.Path(s["mends"]["printed"]).is_file()],
            )  # fmt: skip
            self._copies.forget(number)
            self.book.update(number, unchecked=sha)
            with o._spinner("", "A copy of the project for the checks", stage="Check"):
                run = self._copies.begin(number, sha, o.config.verify_command, o.config.verify_timeout_seconds)
        except CopyProblem as exc:
            self._no_copy = str(exc)
            self._tell(f"There is no copy for the checks, so they run here: {plain_line(str(exc))}", "warn", about="checks")
            self._runs_here()
            return None
        self._show_checks()
        return run

    def _runs_here(self) -> None:
        """The user was told so just now, with the reason."""
        self._told_checks, self._told_why_here = "here", True
        self.o.live.tell(place="here")

    def _computer_told(self, what: str, name: str, why: str) -> None:
        """In the background: what became of the checks on the other computer."""
        if what == "silent":
            if self._silent != name:
                self._tell(f"The checks run here for now, because {name} cannot run them: {plain_line(why)}", "warn", about="checks", more="The next ones go there again")
            self._silent = name
            self.o.live.tell(away={"on": name, "why": plain_line(why), "at": time.time()})
            return
        if what == "fails":
            self._told_checks = "copy"
            self._tell(f"The checks fail on {name} and pass here. So they run {'without it' if self.book.read()['on'] == ALL else 'here again'}", "warn", about="checks", more=f"Something that they need may be missing on {name}. Choose it again once it is there")
        self._silent = ""
        self.o.live.tell(away=None)

    def _checks_told(self, runs: List[CheckRun]) -> None:
        """In the background: these began, or ended."""
        if not runs:
            return
        last, names = runs[-1], listed([f"“{self._read(run.story)['title']}”" for run in runs])
        where = f" on {last.on}" if last.on else ""
        if last.state == copy_checks.PASSED:
            for run in runs:
                if self._read(run.story)["unchecked"] == run.sha:
                    self.book.update(run.story, unchecked="", mends=None)
            self.o.live.checks_took(last.took)
            self._tell(f"The checks of {names} passed{where}{', all in one' if len(runs) > 1 else ''}", "ok", more="" if last.took < 1 else span(last.took), about="checks")
        elif last.state == copy_checks.FAILED:
            self._tell("\n".join([f"The checks of {names} failed{where}: {last.failure}", *self.o.end_of(last.said)]), "error", about="checks")
        elif last.state == copy_checks.WAITING and last.by_itself:
            self._tell(f"The checks of {names} failed together{where}, so each is checked by itself" if len(runs) > 1 else f"The checks of {names} failed{where}. The story under it is still checked, and that one comes first", "warn", about="checks")
        elif last.state == copy_checks.STOPPED and self._copies and self._copies.problem:
            self._tell(f"The checks could not run in a copy: {plain_line(self._copies.problem)}", "warn", about="checks")
        self._show_checks()
        self.o._wake.set()

    def _show_checks(self) -> None:
        self.o.live.tell(copies=[{"story": run.story, "state": run.state, "since": run.began, "on": run.on} for run in (self._copies.runs if self._copies else [])] or None)

    def _checks_of(self, story: Story) -> Optional[CheckRun]:
        """Those of the story in the copy. They begin again when what they said is about other files than it has now. None when they
        have to run here."""
        run = self._copies.of(story["id"]) if self._copies else None
        if run and run.state != copy_checks.STOPPED and (run.state != copy_checks.FAILED or self._same_files(run.sha, story["built"])):
            return run
        return self._check(story["id"], story["built"]) if self.checks_in_copy else None

    def _is_its_own(self, story: Story) -> bool:
        """Whether checks that fail are about this story, and not about the one that it was built on."""
        under = self.book.goes_before(story["id"]) if story["upon"] else None
        return not (under and under["unchecked"])

    def _first_to_send(self) -> Optional[PullWatch]:
        """The first story without a pull request in the line, when it can have one: its checks passed, and the one under it has its own
        or is merged."""
        line = self._line.open
        watch = next((one for one in line if not one.number), None)
        if not watch or watch.stuck or watch.verdict or not watch.checks or watch.checks.state != copy_checks.PASSED or time.monotonic() < self._send_after:
            return None
        story, under = self._read(watch.story), self.book.goes_before(watch.story)
        if story["status"] != "doing" or (self.ci_is_there and sum(bool(one.number) for one in line) >= self._room):
            return None
        below = next((one for one in line if under and one.story == under["id"]), None)
        return watch if not under or (below and below.number and not below.back and self._same_files(story["upon"]["sha"], below.sha)) else None

    def may_send(self) -> bool:
        return not self._asked_to_end() and self._first_to_send() is not None  # after a /pause it is for the next run

    def send_checked(self) -> None:
        """Opens the pull requests of what passed in the copy since. Only while no agent works: a push runs the hooks of git in the
        checkout."""
        while not self._asked_to_end():
            watch = self._first_to_send()
            if not watch:
                return
            self._line.take_out([watch])
            story = self._read(watch.story)
            if story["upon"] and not self.book.goes_before(story["id"]):
                moved = self._onto_the_base(story)
                if moved is None:  # it is not as this one knows it, so that is for the run
                    watch.verdict, watch.alone = Verdict(CHANGED), True
            else:
                moved = self._beside_what_is_merged(story)
            sent = self._send(moved, waits=False) if moved else None
            if sent:
                following = self._watch(sent, Comments(self.book, sent["id"]))
                following.fixes = watch.fixes
                self._line_up(following)
                continue
            if moved and self.o.leak:
                watch.sha, watch.verdict = moved["built"], Verdict(ASIDE, f"Its branch has {self.o.leak}")
            elif moved:
                watch.sha, self._send_after = moved["built"], time.monotonic() + SEND_AGAIN_SECONDS
            self._line_up(watch)
            return

    def _onto_the_base(self, story: Story) -> Optional[Story]:
        """The story under it is merged as one new commit. When that is all that is new there, this one goes on top of it with the files
        that it has, so its checks and its review hold. Otherwise None."""
        o, old = self.o, story["upon"]["sha"]
        under = next((s for s in self.book.read()["stories"] if s["id"] == story["upon"]["story"]), None)
        for _ in range(MERGED_LOOKS):
            if not under or under["status"] != "done" or not self._fetch():
                return None
            if o._is_settled(under["sha"], self._there):
                break
            time.sleep(MERGED_LOOK_SECONDS)
        base = o._git("rev-parse", "--verify", f"{self._there}^{{commit}}")[1]
        if self._tree(old) != self._tree(base) or self._tree(story["built"]) == self._tree(base):
            return None
        said = o._git("log", "--first-parent", "--no-merges", "--reverse", "--format=%B", story["built"], "--not", old)[1]
        # A branch that GitHub knows already only gets something new.
        parents, message = ([story["built"], base], f"Merge {self._base} into {story['branch']}") if story["pr"] else ([base], said or story["title"])
        made, problem = self._commit(f"{story['built']}^{{tree}}", message, *parents)
        ref = f"refs/heads/{story['branch']}"
        here = o.current_branch() == story["branch"]
        if problem or o._git(*(("reset", "--soft", made) if here else ("update-ref", ref, made, story["built"])))[0] != 0:
            return None
        if here:
            self._moved()
        self._made(made)
        return self.book.update(story["id"], built=made, upon=None)

    def _wait_for_checks(self, watch: PullWatch) -> str:
        """Nothing else can be done before they are over."""
        o, came = self.o, []
        o.live.tell(story=watch.story, goal=self._read(watch.story)["title"], command=o.config.verify_command[:600])

        def helped() -> bool:
            if self._came():
                came.append(watch)
            return bool(came) or watch.stuck or watch not in self._line.open

        try:
            news = f"Waiting for the checks of “{self._read(watch.story)['title']}”"
            went = o._wait_for_next_round(REST_SECONDS, news, "checks", news, helped=helped, goes_on=lambda: not self._asked_to_end(), phase="verify")
        finally:
            o.live.tell(story=None, command="")
        return "later" if went else "stopped"

    def _go_on(self) -> None:
        o, result = self.o, ""
        self._watch_again()
        while not self._asked_to_end():
            self._take_from_hands()
            self.send_checked()  # before an agent begins, which may take long
            answers = self._answers()
            self._drop_landed()
            self._follow_base()
            self._settle()
            self.book.put_back(self._hands.stories)
            self._drop_landed()  # one that needs another story first is not looked at any more either
            self._seen = self.book.stamp(), answers  # before the reading: what the user does from now on is news
            if self._aside >= MAX_ASIDE and not self._hands.busy:  # what they build now still comes in
                self._aside = 0
                if not self._rest(f"{MAX_ASIDE} stories in a row could not be finished", "failures"):
                    break
                continue
            data = self.book.read()
            stories, here = data["stories"], o.current_branch()
            staying = [s for s in stories if s["status"] == "waiting" and s["stays"]]
            if staying:
                said = f"{self._what_waits([], staying)}, because its work is on {self._base}"
                self._tell(said, "warn", more="/stories shows it")
                if not o._goes_on() or not self._rest(said, "stories", tell=False):
                    break
                continue
            story = None if data["changes"] else next((s for s in stories if s["status"] == "todo" and s["stays"]), None) or self._next()
            unfinished = bool(here != self._base and o._dirty_agent_paths())  # nothing else can go before that
            self._hand_out(also=bool(story or self._line.stuck or unfinished or self._to_write_out()))
            if self._hands.busy and not (story or self._line.stuck or unfinished or self._to_write_out()):
                if not self._wait_for_hands():
                    return
                continue
            write = o._goes_on() and bool(self._to_write_out())  # which goes before the waiting, as another story does
            taken_up = self._line.stuck or next(iter([] if write or self._may_begin(story) or self._holds_up(story) else self._line.open), None)
            if not (story or taken_up or write) and self._line.all:
                continue  # the last one was merged just now, and what comes next begins from there
            if taken_up and not unfinished:
                with self._hands_go_on(taken_up.story):
                    result = self._conclude(taken_up)
            else:
                if not (story and story["status"] == "doing"):
                    wanted = self._to_write_out()
                    if wanted and not (self._home() and self._write(wanted)):
                        return
                with self._hands_go_on(story["id"]) if story else contextlib.nullcontext():
                    result = self._build(story) if story else ""
            if result:
                if result == "stopped":
                    return
                self._no_faster_than_news(result)
                if not o._goes_on() and not self._line.open and not self.book.one_is_built() and not self._hands.busy:
                    break
                self._aside = self._aside if result in ("later", "asks") else self._aside + 1 if result == "aside" else 0
                continue
            if write and self._line.all:
                continue  # nothing is planned before that is merged
            if not self._home():
                return
            proposed = [s for s in stories if s["status"] == "proposed"]
            ready, waiting = ([s for s in stories if s["status"] == status] for status in ("ready", "waiting"))
            if proposed and not data["changes"]:
                self._tell(f"{plural(len(proposed), 'story waits', 'stories wait')} for your approval", "warn", more="/stories shows them, and /stories approve starts them")
                if not o._goes_on() or not self._rest("The plan waits for your approval", "approve", tell=False):
                    break
                continue
            earlier = [e["id"] for e in data["epics"] if e["state"] == "done"]
            behind = [s for s in stories if s["status"] in ("todo", "waiting") and s["epic"] in earlier]
            if not data["changes"] and (ready or behind or (waiting and not o._goes_on())):
                self._tell(self._what_waits(ready, waiting), "warn", more="/stories shows them")
                if not o._goes_on() or not self._rest(self._what_waits(ready, waiting), "merge" if ready else "stories", tell=False):
                    break
                continue
            done = sum(s["status"] == "done" for s in stories)
            planned = "nothing" if done == self._nothing_since and not data["changes"] and not to_divide(data) else self._plan()
            self._nothing_since = done if planned == "nothing" else -1  # nor is it asked again until there is more
            if planned == "stopped":
                return
            if planned in ("none here", "later") or self._hands.busy:  # so the epic after it has its turn, or this one again, or what began meanwhile
                continue
            if planned == "nothing" and waiting and o._goes_on():
                # The planner wrote in the list, and so may the user have meanwhile: that is looked at first.
                if self.book.stamp() == self._seen[0] and not self._rest(self._what_waits([], waiting), "stories"):
                    break
                continue
            if planned == "nothing" or not o._goes_on():
                break
        self._drop_landed()
        if self._home() and not self._asked_to_end():
            self._follow_base()

    def _no_faster_than_news(self, result: str) -> None:
        """A round that only put a story off, as the one before did, is not made again at once. That should not happen, and would
        keep the computer busy for nothing if it did."""
        stands = [[s[name] for name in ("id", "status", "stage", "built", "hand")] for s in self.book.read()["stories"]], [(watch.story, watch.sha, watch.number) for watch in self._line.all], sorted(self._hands.stories)
        same, self._stood = result == "later" and stands == self._stood, stands if result == "later" else None
        until, seen = time.monotonic() + SAME_AGAIN_SECONDS, self.book.stamp()
        while same and time.monotonic() < until and self.book.stamp() == seen and not self._asked_to_end():
            time.sleep(0.1)

    @staticmethod
    def _what_waits(ready: List[Story], waiting: List[Story]) -> str:
        said = [
            *([f"{plural(len(ready), 'pull request waits', 'pull requests wait')} for you to merge"] if ready else []),
            *([f"{plural(len(waiting), 'story needs', 'stories need')} you"] if waiting else []),
        ]
        return f"{' and '.join(said) or 'What is left needs you'}, and nothing else can go on"

    # --- Several agents that build at the same time

    def _several(self) -> bool:
        """Whether a story goes to a hand now, and the run builds none itself."""
        o, wanted = self.o, self.book.read()["agents"]
        if wanted < 2 or not o._goes_on():
            return False
        checks = o.config.run_verify and bool(o.config.verify_command.strip())
        why = (
            "that needs pull requests that Overseer merges" if not (self.by_pull and self._merges and self._github)
            else self._hands.problem or ("the checks do not run in a copy of the project" if checks and not (self.checks_in_copy or self.checks_in_ci) else "")
        )  # fmt: skip
        if why and why != self._told_alone:
            self._tell(f"One agent builds after the other, because {why}", "warn", about="story")
        self._told_alone = why
        # Until the checks passed in a copy once, the first story shows whether they do.
        return not why and (not checks or self.checks_in_ci or self.copy_is_known)

    def _for_a_hand(self, story: Story) -> bool:
        """Not what is built already, nor what is in the checkout or goes on top of another one."""
        return story["id"] != self._own and story["status"] in ("todo", "doing") and not (story["built"] or story["pr"] or story["upon"]) and not (story["branch"] and story["branch"] == self.o.current_branch())

    def _to_hand_out(self) -> Optional[Tuple[int, Story]]:
        """The number of a hand that is free, and the story for it. What it has begun goes on there, also when the user wants
        only one agent by now."""
        found, held = self._for_a_free_hand()
        self._show_held(*held)
        return found

    def _for_a_free_hand(self) -> Tuple[Optional[Tuple[int, Story]], Tuple[int, List[Story]]]:
        """Besides, when none of the others can begin yet: how many wait, and for which."""
        book, busy = self.book.read(), self._hands.busy
        if book["changes"] or self._hands.starting():  # it is not known yet which agent works there, and the next one is to be another
            return None, (0, [])
        wanted = self._places() if self._several() else 1
        below = [number for number, _ in self._to_build_on()]
        begun = next((s for s in book["stories"] if s["hand"] and s["status"] in ("todo", "doing") and s["id"] not in self._hands.stories and s["hand"] not in [hand.number for hand in busy] and self._can_go_on(book, s, below)), None)
        if begun:
            return (begun["hand"], begun) if len(busy) < wanted else None, (0, [])
        if wanted < 2 or len(busy) >= wanted or self._aside >= MAX_ASIDE:
            return None, (0, [])
        ahead = [*self._hands.stories, *(watch.story for watch in self._line.open), *(s["id"] for s in book["stories"] if not self._for_a_hand(s))]
        # One that needs no other goes first: what is under a story may change, and that is more work for it.
        story = self.book.next(ahead=ahead) or self.book.next(ahead=ahead, under=below)
        if story and self._too_many_wait(story):
            self._tell_what_holds()
            return None, (0, [])
        return ((self._hands.free(), story), (0, [])) if story else (None, held_up(book, below))

    def _to_build_on(self) -> List[Tuple[int, str]]:
        """The stories in the line that a hand can build on, each with its commit, the last one first. Not one that goes back to an
        agent, nor what is on top of that."""
        line, found = self._line.open, []
        watched = {watch.story: watch for watch in line}
        for number in reversed(self._under_the_next(line)):
            watch = watched.get(number)
            sha = watch.sha if watch else self._read(number)["built"]
            if not sha or (watch and self._fails(watch)):
                break
            found.append((number, sha))
        return found[::-1]

    @staticmethod
    def _fails(watch: PullWatch) -> bool:
        """Whether it does not get through as it is, also when the run has not taken it up again yet."""
        checks, verdict = watch.checks, watch.verdict
        return bool(watch.back or watch.stuck or (verdict and verdict.result not in (PASSED, MERGED)) or (checks and (checks.failure or checks.state in (copy_checks.FAILED, copy_checks.STOPPED))))

    @staticmethod
    def _can_go_on(book: Mapping[str, Any], story: Story, below: List[int]) -> bool:
        """Whether what was begun in a hand has what it needs: its branch has the work of the others, or they are done or in the line."""
        return bool(story["branch"] and story["status"] == "doing") or set(below).issuperset(held_by(book, story))

    def _places(self) -> int:
        """How many may build now: as many as the user chose, and one more while a free agent works and another one, which has quota
        that ends unused, has nothing to do. What is free is often slow, and would keep that one out for as long as it takes."""
        o, wanted = self.o, self.book.read()["agents"]
        if wanted < 2:  # two would get in each other's way
            return wanted
        if time.monotonic() >= self._look_at_room:
            busy, self._one_more = at_work(o.repo_root), ""
            if busy and not o.session.load().get("pinned_provider"):
                quotas = o.quotas()
                builders = {name: q for name, q in load_team(o.repo_root).quotas_for("implement", quotas).items() if q.eligible}
                free = next((name for name in busy if name in quotas and quotas[name].free), "")
                if free and any(not builders[name].free for name in builders.keys() - busy.keys() - held_until(builders).keys()):
                    self._one_more = free
            self._look_at_room = time.monotonic() + ROOM_LOOK_SECONDS
        return wanted + bool(self._one_more)

    def _clash(self, title: str, both: List[str]) -> str:
        return conflict_beside(title, both) if title else conflict_with(self._base, both)

    def _back_to_a_hand(self, story: Story, **what: Any) -> bool:
        """An agent has to go on with what is built. In the checkout everything else that is built would wait for it, so it does that
        in a worktree when there are more agents."""
        o = self.o
        if o.hand or not self._several() or o._dirty_agent_paths():
            return False
        data = self.book.read()
        number = self._hands.free([s["hand"] for s in data["stories"] if s["hand"]])
        self.book.update(story["id"], built="", stage="", **what, hand=number if number <= data["agents"] else self._hands.free())
        return True

    def _too_many_wait(self, story: Story) -> bool:
        """Whether this one is not begun because of what is built already. One that was begun goes on: a built one may wait for it."""
        begun = story["status"] == "doing" or story["branch"] or story["built"]
        return not begun and len(self._waiting_ones()) >= MAX_BUILT * max(1, self.book.read()["agents"] - 1)

    def _waiting_ones(self) -> List[Story]:
        return [s for s in self.book.read()["stories"] if s["status"] == "doing" and s["stage"] == "later"]

    def _tell_what_holds(self) -> None:
        """Once for each story that the run has itself: the others see nobody work, and nothing says why."""
        if self._own and self._own != self._told_held:
            self._told_held = self._own
            waiting = [f"“{s['title']}”" for s in self._waiting_ones()]
            self._tell(f"{listed(waiting)} {'is' if len(waiting) == 1 else 'are'} built, and can only go on once the agent is done with “{self._read(self._own)['title']}”. No other story begins before that", "warn", about="story")

    def _show_held(self, count: int, first: List[Story]) -> None:
        """The user sees agents without work, and what they have left of their quota."""
        numbers = [s["id"] for s in first]
        self.o.live.tell(held={"count": count, "by": numbers} if count else None)
        if count and numbers != self._told_first:
            self._told_first = numbers
            names = [f"“{s['title']}”{'' if s['status'] in ('doing', 'todo') else ' (it needs you)'}" for s in first]
            self._tell(f"{plural(count, 'story waits', 'stories wait')} for {listed(names)}, so no other agent can begin", about="story")

    @contextlib.contextmanager
    def _hands_go_on(self, number: int = 0) -> Iterator[None]:
        """While the run has this story itself, or an agent that plans. That may take long, so meanwhile what the hands built is taken in
        the background, and the next story is given out: when one of them is free, as soon as the user wants more agents, and when the
        user answers what a story waited for."""
        over = threading.Event()

        def look() -> None:
            seen, ready_at = None, 0.0
            while not over.wait(HANDS_LOOK_SECONDS):
                if not self.o._turn_active or self._asked_to_end():
                    continue  # the run is about to go on with what is in the checkout
                try:
                    self._pass_on_news()
                    self._take_from_hands()
                    now = self.book.stamp(), len(self._hands.busy), self._hands.starting(), self._places()
                    if now != seen and time.monotonic() >= ready_at:
                        seen = now if self._hand_out(also=True, waits=False) else None
                        ready_at = 0.0 if seen else time.monotonic() + SEND_AGAIN_SECONDS
                except Exception:  # the run comes to it after this story, and says what is wrong
                    return

        self._own = number
        thread = threading.Thread(target=look, name="overseer-hands", daemon=True)
        thread.start()
        try:
            yield
        finally:
            over.set()
            thread.join()
            self._own = 0

    def _hand_out(self, *, also: bool, waits: bool = True) -> bool:
        """Gives a story to a hand. With `also` the run has something to do itself, which may take an agent too. False when the remote
        does not answer, which it only waits for with `waits`."""
        o = self.o
        found = self._to_hand_out() if len(self._hands.busy) + also < self._places() and not self._asked_to_end() else None
        if not found:
            return True
        number, story = found
        needs = [] if story["branch"] else held_by(self.book.read(), story)
        upon = next(({"story": below, "sha": sha} for below, sha in self._to_build_on() if below in needs), None)
        if needs and not upon:  # it was merged just now, or goes back to an agent
            return True
        try:
            if not waits and o._git("fetch", "--no-tags", self._remote, self._base, timeout=60)[0] != 0:
                return False
            while waits and not self._fetch():
                if not self._again_later(f"{self._remote} does not answer"):
                    return False
            with o._spinner("", "A worktree for one more agent") if waits else contextlib.nullcontext():
                self._hands.begin(
                    number, story["id"], o._git("rev-parse", "--verify", f"{self._there}^{{commit}}")[1], of=self.book.read()["agents"], settings=told_of(o.config), base=self._base, remote=self._remote, no_review=o.no_review, upon=upon,
                    cooldowns=o.store.get_cooldowns(o._now()), pinned=str(o.session.load().get("pinned_provider") or ""),
                )  # fmt: skip
        except CopyProblem as exc:
            self._hands.problem = f"there is no worktree for another one: {plain_line(str(exc))}"
            return True
        self.book.update(story["id"], status="doing", began=story["began"] or time.time(), why="", base=story["base"] or self._base, hand=number)
        self._tell_checks()
        if self._one_more and not self._told_free and len(self._hands.busy) + also > self.book.read()["agents"]:
            self._told_free = True
            self._tell(f"One more agent builds: {name_of(self._one_more)} is free, and takes no place while another one with quota has nothing to do", about="story")
        self._show_hands()
        return True

    def _show_hands(self) -> None:
        self.o.live.tell(hands=[{"hand": hand.number, "story": hand.story, "since": hand.begun_at} for hand in self._hands.busy] or None)

    def _pass_on_news(self) -> None:
        """What happens in the hands is told here, with the story that it is about."""
        for hand, event in self._hands.news():
            if event.get("about") == "read":  # the guide, which the run told of
                continue
            text, title = plain_line(str(event.get("text") or "")), self._read(hand.story)["title"]
            self._tell(text if title in text else f"“{title}”: {text}", str(event.get("kind") or "info"), about=str(event.get("about") or ""))

    def _take_from_hands(self) -> None:
        """What they built is for the run from here on."""
        o, done = self.o, [hand for hand in self._hands.busy if hand.is_over]
        if done:
            self._pass_on_news()
        for hand in self._hands.take():
            story, told = self._read(hand.story), hand.did()
            o._steps += told.get("steps", 0)
            for name, jobs in told.get("did", {}).items():
                counts = o._did.setdefault(name, dict.fromkeys(jobs, 0))
                counts.update({job: counts[job] + n for job, n in jobs.items()})
            for name, until in OverseerStore(hand.root).get_cooldowns(o._now()).items():
                if until > o.store.get_cooldowns(o._now()).get(name, 0):
                    o.store.set_cooldown(name, until)
            if story["status"] != "doing":  # it needs the user, or is out of the list
                hand.failed, self._aside = 0, self._aside + (story["status"] == "waiting" and not told.get("asks"))
                self.book.update(story["id"], hand=0)
            elif story["built"] and story["stage"] == "later":
                hand.failed = self._aside = 0
                self.book.update(story["id"], hand=0, beside=not self._holds_up(story))  # what is on top of it comes after it, and is no news for it
            elif not (self._asked_to_end() or self._ends or hand.is_older):  # that one ended for the newer version, which goes on with the story there
                self._fell(hand, story)
        if done:
            self._show_hands()

    def _fell(self, hand: Hand, story: Story) -> None:
        """It ended in the middle of the story. What is there stays, and it goes on with that once more."""
        hand.failed += 1
        why = hand.last_words() or "its program ended"
        self._tell(f"“{story['title']}” was not finished: {why}", "warn", about="story", more="It begins again" if hand.failed < MAX_FAILED else str(hand.root))
        if hand.failed >= MAX_FAILED:
            hand.failed = 0
            self._aside += 1
            self._hold(story, f"It could not be finished: {why}. What was made is in {hand.root}", [])

    def _wait_for_hands(self) -> bool:
        """The run has nothing to do itself. False when it has to end."""
        o, answers, starting = self.o, self._seen[1], self._hands.starting()
        seen: List[Any] = [None, False]

        def more_to_do() -> bool:
            """Something for a hand or for the run came since, from the user or because of what was merged."""
            if seen[0] != (now := (self.book.stamp(), len(self._hands.busy), self._places())):
                seen[:] = [now, bool(self._to_hand_out() or self._to_write_out() or self._next())]
            return bool(seen[1])

        def helped() -> bool:
            self._pass_on_news()
            return (
                self._hands.any_over() or bool(self._line.stuck) or any(watch.landed for watch in self._line.all) or self._answers() != answers
                or (starting and not self._hands.starting()) or more_to_do()
            )  # fmt: skip

        return o._wait_for_next_round(REST_SECONDS, "", "agents", "", helped=helped, goes_on=lambda: not self._asked_to_end(), phase="agents", tick=HANDS_LOOK_SECONDS)

    def _end_hands(self, *, at_once: bool) -> None:
        """After a /pause each agent ends its turn first, as the only one does, and also when the run ends by itself. A /stop
        does not wait for that. How long a turn may take is up to the one that it is in."""
        o = self.o
        if self._hands.busy and not at_once and not o._stop_requested:
            self._hands.ask("pause")
            over = lambda: all(hand.is_over for hand in self._hands.busy)  # noqa: E731
            if not over():
                self._tell(f"{plural(len(self._hands.busy), 'agent ends its turn', 'agents end their turns')} first", about="wait", more="/stop does not wait for that")
            while not (over() or o._stop_requested):
                o._wait_for_next_round(REST_SECONDS, "", "agents", "", helped=over, goes_on=lambda: not o._stop_requested, phase="agents", tick=HANDS_LOOK_SECONDS)
        self._hands.stop()
        self._take_from_hands()
        if not at_once:
            stories = self.book.read()
            if stories["agents"] < 2:
                self._hands.clean({s["hand"] for s in stories["stories"] if s["hand"]})
        self._show_hands()

    def pass_on(self, request: Dict[str, str]) -> bool:
        """What the user tells the agents while they work in the hands. Returns whether nothing is left to do here."""
        request = {"text": "", "to": "", "role": "", "about": "", **request}
        kind = request["kind"]
        if kind == "resume":
            self._hands.ask(kind)
        if kind not in ("prompt", "steer") or not self._hands.busy:
            return False
        about = next((message for message in self.o.messages.waiting(handed=True) if message.id == request["about"]), None)
        if about and about.story:
            hand = next((hand for hand in self._hands.busy if hand.story == about.story), None)
        elif self.o._turn_active:
            return False
        else:
            hand = self._hands.working(request["to"] or (about.to if about else "")) or self._hands.working()
        if hand is None:
            return False
        self._hands.ask(kind, hand, **{name: request[name] for name in ("text", "to", "role", "about")})
        return True

    def _rest(self, why: str, cause: str, *, tell: bool = True) -> bool:
        """Waits for the user, or for a while. False when the run ends instead."""
        o, (stamp, answers), looked = self.o, self._seen, [time.monotonic()]

        def changed() -> bool:
            if cause == "merge" and time.monotonic() - looked[0] >= MERGE_LOOK_SECONDS:
                looked[0] = time.monotonic()
                self._settle()
            return self.book.stamp() != stamp or self._answers() != answers or bool(o.queued_prompt_count())

        return o._wait_for_next_round(REST_SECONDS, why, cause, None if tell else "", helped=changed)

    def _settle(self) -> None:
        """What the user did meanwhile: answers to decisions, and pull requests that were merged or closed."""
        o = self.o
        away = self.by_pull and o.current_branch() != self._base  # the open decisions are those of a story there
        if not away:
            if not self._behind:
                self.book.all_is_here()
            opened, answers = o.decisions.open_and_answered()
            for story in self.book.answered([str(item.get("id")) for item in opened], answers):
                self._tell(f"“{story['title']}” goes on with your answer", "ok")
            for one in self.book.agreed(answers):
                self._tell(f"“{one['asked']}”: {one['answer']}. That leaves nothing to do", "ok")
            for story in self.book.decided(answers):
                self._tell(f"What you decided is a story now: “{story['title']}”", "ok")
        for story in self.book.read()["stories"]:
            if story["status"] != "ready":
                continue
            number = story["pr"]["number"] if story["pr"] else 0
            if self._github and number:
                try:
                    pull = self._github.look(number)
                except ForgeError as exc:
                    self._tell(str(exc), "warn")
                    return
                if pull.state == "MERGED":
                    self._finish(story, pull)
                elif pull.state == "CLOSED":
                    self.book.update(story["id"], status="dropped", ended=time.time(), why="")
                    self._tell(f"“{story['title']}” is out of the list, because its pull request was closed")
            elif story["built"] and self._remote and self._fetch() and o._is_settled(story["built"], f"refs/remotes/{self._remote}/{story['base']}"):
                self._finish(story, None)

    # --- One story

    def _build(self, story: Story, back: Optional[Verdict] = None, fixes: int = 0) -> str:
        """Returns done, ready (the user merges it), aside, stopped, ahead (CI has it, and the next one can begin), or later (it
        waits for the one that CI has). `back` is why it goes back to an agent, for the `fixes`th time."""
        o = self.o
        if nothing_new(story):  # whatever put it back in the list: no agent begins for that
            return "asks" if self._leave_to_user(story, story["stop"]["why"], story["stop"]["asked"]) else "stopped"
        o._emit("")
        o._emit(format_rule(f"Story: {plain_line(story['title'])}", cols=o._cols(), color=supports_color(o.out)))
        if not (story["built"] and story["stage"] == "later"):  # that one only sees whether it can go to CI by now
            self._tell(f"The story “{story['title']}” begins" if story["status"] == "todo" or (self.by_pull and not story["branch"]) else f"The story “{story['title']}” goes on", about="story")
        self._tell_checks()
        story = self.book.update(story["id"], status="doing", began=story["began"] or time.time(), why="", stays=False, base=story["base"] or self._base)
        o.live.tell(story=story["id"], goal=story["title"])
        try:
            if self.by_pull and not self._on_branch(story):
                return "aside" if self._in_the_way and self._leave_to_user(story, self._what_is_in_the_way(), []) else "stopped"
            if story["aside"]:
                o.take_apart(story["aside"])
                story = self.book.update(story["id"], aside="")
            o._remember_destinations()
            if not self.by_pull and not self._home():
                return "stopped"
            turns = StoryTurns(o, self.book, story["id"], may_leave=self._may_leave)
            o._goes_into = self._there if self.by_pull else ""
            both: List[str] = []
            title = ""  # of the story that it has conflicts with, when that is not merged yet
            fixes = max(fixes, story["mends"]["times"] if story["mends"] else 0)
            while True:
                failed = back.check if back else None
                if back and back.result == COMMENTS:
                    if self._asked_to_end():
                        return "stopped"
                    self._tell(f"You commented on “{story['title']}”, so an agent reads that first", about="story")
                    self.book.update(story["id"], built="", stage="")
                elif back and back.said is not None and story["mends"] and story["mends"]["nothing"]:
                    result, back = self._once_more_here(story), None
                    if result:
                        return result
                elif back and back.result != CHANGED:
                    if fixes >= MAX_CI_FIXES:
                        self.book.update(story["id"], mends=None)
                        why = "The checks still fail" if back.said is not None else "CI still fails" if failed else f"It still has conflicts with {self._base}"
                        return "aside" if self._set_aside(story, f"{why} after {plural(MAX_CI_FIXES, 'fix', 'fixes')}", []) else "stopped"
                    fixes += 1
                    if back.said is not None:
                        turns.extra = checks_problem(o.config.verify_command, back.said, *back.left)
                        self._tell("The checks do not pass. It goes back to an agent", "warn", about="back")
                        mends = {"built": o.head_sha(), "said": back.said, "printed": back.left[0], "copy": back.left[1], "times": fixes, "nothing": False}
                        if not (story["upon"] or story["pr"]) and self._back_to_a_hand(story, mends=mends):
                            return "later" if self._home() else "stopped"
                    elif failed:
                        self._room = IN_CI_AFTER_A_FIX
                        log = self._github.log_of(failed) if self._github else ""
                        turns.extra = ci_problem(failed.name, log, (self._read(story["id"])["pr"] or {"url": ""})["url"])
                        self._tell(f"CI does not pass: {failed.name}. It goes back to an agent", "warn", about="back")
                    else:
                        self._tell(f"The pull request has a conflict with {self._base}", "warn", about="back")
                opened = self._there_before()
                story = self._read(story["id"])
                if story["joins"]:
                    title, both = story["joins"]["title"], story["joins"]["files"]
                    turns.only_joins = True
                    turns.brings_together(self._clash(title, both), both, story["joins"]["approved"])
                elif story["mends"] and story["mends"]["built"]:
                    turns.extra = checks_problem(o.config.verify_command, story["mends"]["said"], *(path if path and pathlib.Path(path).exists() else "" for path in (story["mends"]["printed"], story["mends"]["copy"])))
                elif self.by_pull and story["upon"]:
                    if not self.book.goes_before(story["id"]) and not o._dirty_agent_paths():
                        result, both = self._leave_what_is_under(story, turns)
                        if result:
                            return result
                        story = self._read(story["id"])
                elif self.by_pull and ((back and back.result == CONFLICTS) or not story["built"]):
                    at = o.head_sha()
                    both = self._bring_in(story) or both
                    if not both and only_its_review(story, at) and o.head_sha() != at:  # what came in is no work for an agent
                        self.book.misses_only_review(story["id"], o.head_sha())
                    elif not both and story["built"] == at and o.head_sha() != at and not turns.extra:  # nor is it for another review
                        story = self._goes_on_as(story, o.head_sha())
                    if both:
                        turns.brings_together(self._clash("", both), both, story["built"] or turns.approved)
                opened |= self._there_before()  # what came in with the work of others is not asked by this one
                in_copy = bool(back and back.said is not None)
                back = None
                if both and turns.only_joins and turns.extra and self._back_to_a_hand(story, leaves=[], joins={"title": title, "files": turns.both, "approved": turns.approved}):
                    return "later" if self._home() else "stopped"
                if not (story["built"] and story["built"] == o.head_sha() and not o._dirty_agent_paths() and not turns.extra):
                    self.book.update(story["id"], built="", stage="", leaves=[])
                    o._story = turns
                    try:
                        self._outcomes = o._run_rounds(turns.goal(), draw_header=False, **self._options)
                        while turns.result in ("asks", "failed") and not turns.needs_user and self._answered_meanwhile(story, turns, opened):
                            self._outcomes = o._run_rounds(turns.goal(), draw_header=False, **self._options)
                    finally:
                        o._story = None
                    if turns.needs_user and not self._may_leave():  # what was sent back is on the branch of all of them, so no other one begins
                        self._hold(story, turns.why, turns.asks, stays=True)
                        o.loop_failed = False
                        return "asks"
                    if turns.result in ("asks", "failed") and self._may_leave():
                        again, asked = self.book.stopped(story["id"], turns.why, turns.asks or self._asked(story, turns, opened))
                        if not self._set_aside(story, turns.why, asked, may_wait=turns.result == "asks" and not (again or turns.asks)):
                            return "stopped"
                        return "later" if self._read(story["id"])["status"] != "waiting" else "asks" if turns.result == "asks" else "aside"
                    if turns.result != "built":
                        return "stopped"
                    if story["mends"] and story["mends"]["built"]:
                        story = self.book.update(story["id"], mends={**story["mends"], "built": "", "said": "", "nothing": o.head_sha() == story["mends"]["built"]})
                    elif turns.extra and o.head_sha() == story["built"] and in_copy:
                        result = self._once_more_here(story)
                        if result:
                            return result
                    elif turns.extra and o.head_sha() == story["built"]:
                        return "aside" if self._set_aside(story, f"CI does not pass ({failed.name if failed else ''}), and the agent found nothing to fix", []) else "stopped"
                    left = self._still_marked(both)
                    if left:
                        return "aside" if self._set_aside(story, f"It still has conflicts with {self._base} in {listed(left)}", []) else "stopped"
                    asked = [item for item in o.decisions.load_items() if _question_digest(item) not in opened]
                    left = [item for item in self._open() if item in asked]
                    comes = self.by_pull and bool(left) and o._git("ls-files", "--error-unmatch", "--", str(o.decisions.items_path))[0] == 0  # with what is merged
                    if comes:
                        self._keep(story["id"], left)
                    story = self.book.update(story["id"], built=o.head_sha(), stop=None, unreviewed="", leaves=left if comes else [], joins=None)
                    self.book.opened_by(story["id"], [*map(_question_digest, asked)])
                    if o._pause_requested and not o.hand:
                        return "stopped"  # the next run delivers it
                turns.extra, turns.only_joins, turns.approved, title = "", False, "", ""
                if turns.comments.waiting():
                    back = Verdict(COMMENTS)
                    continue
                if not self.by_pull:
                    return self._finish(story)
                self._drop_landed()
                if story["upon"] and not self.book.goes_before(story["id"]):
                    continue  # what was under it is merged, or out of the way
                if not story["upon"] and o._is_settled(story["built"], self._there):  # nothing changed, so it waits for no other one
                    return self._deliver(story, turns.comments, fixes)[0]
                story = self._on_top_of_the_last(self._beside_what_is_merged(story))
                if story["beside"] or self._clashes(story):
                    built = story["built"]
                    story, both, title = self._join(story)
                    if both:
                        turns.brings_together(self._clash(title, both), both, built)
                        continue
                line = self._line.open
                first = self._before(story)
                if first:
                    if story["stage"] != "later":
                        self._tell(f"“{story['title']}” is built. It goes next, once " + (f"“{first['title']}” is merged" if self._merges else f"CI is through with “{first['title']}”"), "ok", about="story")
                    self.book.update(story["id"], stage="later")
                    if not self._holds_up(story):
                        self._held[story["id"]] = self._holds_back(story["id"], line)
                    return "later" if self._home() else "stopped"
                self._drop_landed()
                if story["upon"] and not self.book.goes_before(story["id"]):
                    continue
                result, back = self._deliver(story, turns.comments, fixes)
                if not back:
                    return result
        finally:
            o._goes_into = ""
            o.live.tell(story=None)

    @property
    def _there(self) -> str:
        """The base of the pull requests, as it was last seen on the remote."""
        return f"refs/remotes/{self._remote}/{self._base}"

    def _bring_in(self, story: Story) -> List[str]:
        """A branch that waited gets what was merged since, or its pull request would have a conflict. Returns the files
        that both changed in the same place: they are committed as git leaves them, for an agent to bring together."""
        o = self.o
        if o._dirty_agent_paths() or not self._fetch() or o._is_settled(self._there, o.head_sha()):
            return []
        both, problem = self._merge_into(story, self._there)
        if problem:
            self._tell(f"{story['branch']} did not get what is new on {self._base}: {problem}", "warn")
            return []
        self._moved()
        self._tell(f"{story['branch']} has what was merged into {self._base} since" + (f". Both changed {listed(both)}, so the agent brings that together first" if both else ""), "warn" if both else "info")
        return both

    def _there_before(self) -> Set[str]:
        """The decisions that are open before an agent begins. While the file has the markers of a conflict, those of both sides."""
        o = self.o
        found = {_question_digest(item) for item in o.decisions.load_items()}
        name = self._in_repo(o.decisions.items_path)
        if not found and name and self._still_marked([name]):
            found = {_question_digest(item) for side in ("HEAD^1", "HEAD^2") for item in items_in(o._git("show", f"{side}:{name}")[1]) or []}
        return found

    def _in_repo(self, path: pathlib.Path) -> str:
        name = pathlib.Path(os.path.relpath(path, self.o.repo_root.resolve())).as_posix()
        return "" if name.startswith("../") or pathlib.PurePath(name).is_absolute() else name

    def _goes_on_as(self, story: Story, made: str, **what: Any) -> Story:
        """Its branch has the work of others too since it was approved, and no agent had to bring that together. So its review holds, and
        its checks run on what it is now."""
        other = not self._same_files(story["built"], made)
        if self._copies and other:
            self._copies.forget(story["id"])
        return self.book.update(story["id"], **what, built=made, unchecked=made if story["unchecked"] or (other and self.o.checks_here) else "")

    def _made(self, commit: str) -> None:
        """The run itself made this. While nobody has it, it counts as the work of those who have a turn in another worktree now, and
        they could not review the story."""
        self.o.store.set_agent_commits({*self.o.store.get_agent_commits(), commit})

    def _put_together(self, name: str) -> bool:
        """Whether what both changed in this file is there now, without an agent. See `both_sides`."""
        o, stages = self.o, {}
        for line in o._git("--literal-pathspecs", "ls-files", "-u", "-z", "--", name)[1].split("\0"):
            mode, sha, stage = (line.partition("\t")[0].split() + ["", "", ""])[:3]
            stages[stage] = mode, sha
        if not {"2", "3"}.issubset(stages) or stages["2"][0] != stages["3"][0] or not stages["2"][0].startswith("100"):
            return False  # one of them took it away, or it is no file
        try:
            base, ours, theirs = (o._git_bytes("cat-file", "blob", stages[n][1]).stdout.decode("utf-8") if n in stages else "" for n in "123")
        except UnicodeDecodeError:
            return False
        if name in map(self._in_repo, (o.decisions.items_path, o.decisions.answers_path)):
            made = both_sides.entries(base, ours, theirs)
        elif name.lower().endswith(both_sides.NOTES):
            made = both_sides.notes(base, ours, theirs, self._merge_files)
        else:
            return False
        if made is None:
            return False
        try:
            (o.repo_root / name).write_bytes(made.encode("utf-8"))
        except OSError:
            return False
        return True

    def _merge_files(self, *args: str) -> Tuple[int, str]:
        ran = self.o._git_bytes(*args)
        return ran.returncode, ran.stdout.decode("utf-8", "replace")

    def _merge_into(self, story: Story, what: str, *how: str) -> Tuple[List[str], str]:
        """The files with conflicts that are for an agent, which are committed too, and why git did not merge at all."""
        o, said, self._put = self.o, f"Merge {self._base} into {story['branch']}", []
        rc, _, err = o._git("-c", "merge.conflictStyle=diff3", "merge", "--no-edit", *how, "-m", said, what)  # what both began from is in the conflict too
        if rc == 0:
            self._made(o.head_sha())
            return [], ""
        both = [name for name in o._git("diff", "--name-only", "--diff-filter=U", "-z")[1].split("\0") if name]
        left = [name for name in both if not self._put_together(name)]
        if both and o._git("--literal-pathspecs", "add", "--", *both)[0] == 0 and o._git("commit", "--no-verify", "-m", said + (", with conflicts to resolve" if left else ""))[0] == 0:
            self._made(o.head_sha())
            self._put = [name for name in both if name not in left]
            if self._put:
                self._tell(f"Both added something to {listed(self._put)}, and it has all of that now", about="push")
            return left, ""
        o._git("merge", "--abort")
        return [], plain_line(err) or "git did not merge it"

    def _leave_what_is_under(self, story: Story, turns: StoryTurns) -> Tuple[str, List[str]]:
        """The story was built on top of another one. That is merged now, or is out of the way: this one gets what it goes
        into in the place of that. Its branch was never pushed, so it becomes one commit there. Returns the result of the story
        when it cannot go on, and the files with conflicts. One that has a pull request already keeps it when the other one is
        merged, and gets what is new next to what it has. Without the other one it needs a new pull request."""
        o, old = self.o, story["upon"]["sha"]
        under = next((s for s in self.book.read()["stories"] if s["id"] == story["upon"]["story"]), None)
        title = under["title"] if under else "another story"
        merged, looks = False, MERGED_LOOKS if under and under["status"] == "done" else 1
        while looks and not merged:
            while not self._fetch():
                if not self._again_later(f"{self._remote} does not answer"):
                    return "stopped", []
            looks -= 1
            # Only what is there counts: taking the base as it was before would take the work of that story out of this one.
            merged = bool(under and under["status"] == "done") and o._is_settled(under["sha"] if under else "", self._there)
            if looks and not merged:
                time.sleep(MERGED_LOOK_SECONDS)
        base, work = (o._git("rev-parse", "--verify", f"{ref}^{{commit}}")[1] for ref in (self._there, "HEAD"))
        approved = bool(story["built"]) and story["built"] == work
        more = story["upon"]["made"]  # GitHub has this on its branch besides, with the same files
        if more and o._git("fetch", "--no-tags", self._remote, story["branch"], timeout=600)[0] == 0 and o._git("merge", "--ff-only", more)[0] == 0:
            work = more
        both, problem, made, pull, self._put = [], "", work, story["pr"] if self._github else None, []
        if o._is_settled(old, base):  # it was merged as it is, so git knows what both have
            if not o._is_settled(base, work):
                both, problem = self._merge_into(story, base)
                made = o.head_sha()
        elif o._is_settled(old, work):
            messages = o._git("log", "--first-parent", "--no-merges", "--reverse", "--format=%B", work, "--not", old, base)[1]
            if self._tree(old) != self._tree(base):
                # With this commit in the place of the base, git sees what is new there beyond the story under this one, and
                # not the work of that one a second time.
                _, beyond, problem = o._git("commit-tree", f"{base}^{{tree}}", "-p", old, "-m", f"{self._base}, on top of {old[:7]}")
                if beyond:
                    both, problem = self._merge_into(story, beyond, "--no-verify", "--no-gpg-sign")
            if not problem and pull and merged and self._tree("HEAD") != self._tree(base):
                made, problem = self._as_one(f"Merge {self._base} into {story['branch']}", work, base)
            elif not problem:
                if pull and not self._withdraw(story, title):
                    return "stopped", []
                made, problem = self._as_one(messages or story["title"], base)
        if problem:
            why = f"Git did not bring {self._base} into {story['branch']}: {plain_line(problem)}"
            return ("aside" if self._set_aside(story, why, []) else "stopped"), []
        self._moved()
        good = approved and merged and not both
        o._work_is_now(made, base, waits=not good, authors=story["built_by"])
        self.book.update(story["id"], upon=None, built=made if good else "", stage="")
        if good and self._put:
            self._goes_on_as(story, made)
        if merged:
            if both:
                turns.brings_together(self._clash("", both), both, work if approved else "")
            self._tell(f"“{title}” is merged, and {story['branch']} goes on from there" + (f". Both changed {listed(both)}, so the agent brings that together first" if both else ""), "warn" if both else "info")
        else:
            turns.extra = without(title, self._base, both)
            self._tell(f"“{title}” is not merged, so {story['branch']} goes on without it", "warn", more="An agent looks at what that changes")
        return "", both

    def _tree(self, commit: str) -> str:
        return self.o._git("rev-parse", "--verify", f"{commit}^{{tree}}")[1]

    def _same_files(self, one: str, other: str) -> bool:
        """Also when they are not the same commit: what CI said of the one holds for the other."""
        return one == other or bool(one and other and self._tree(one) and self._tree(one) == self._tree(other))

    def _withdraw(self, story: Story, under: str) -> bool:
        """The pull request has the work of a story that is not merged. False when the run has to end."""
        o, number = self.o, story["pr"]["number"]
        while self._github and number:
            try:
                self._github.withdraw(number, story["branch"], f"“{under}” is not merged, and this was built on top of it. The story gets a new pull request without that.")
                self._tell(f"Pull request {number} is closed, because it has the work of “{under}” too. “{story['title']}” gets a new one", about="push")
                break
            except ForgeError as exc:
                self._tell(str(exc), "warn")
                if not self._again_later("GitHub did not close the pull request"):
                    return False
        o._git("update-ref", "-d", f"refs/remotes/{self._remote}/{story['branch']}")
        self.book.update(story["id"], pr=None)
        return True

    def _as_one(self, message: str, *parents: str) -> Tuple[str, str]:
        """What is checked out becomes one commit on top of `parents`. Returns it, and why git did not do that."""
        o, tree = self.o, self._tree("HEAD")
        made, problem = parents[0], ""
        if tree != self._tree(parents[0]) or len(parents) > 1:
            made, problem = self._commit(tree, message, *parents)
            if problem:
                return "", problem
        rc, _, problem = o._git("reset", "--soft", made)
        return made, "" if rc == 0 else problem or "git did not move the branch"

    def _commit(self, tree: str, message: str, *parents: str) -> Tuple[str, str]:
        signs = ["-S"] if self.o._git("config", "--type=bool", "--get", "commit.gpgsign")[1] == "true" else []
        rc, made, problem = self.o._git("commit-tree", *signs, tree, *(part for parent in parents for part in ("-p", parent)), "-m", message)
        return (made, "") if rc == 0 else ("", problem or "git did not commit it")

    def _beside_what_is_merged(self, story: Story, *, push: bool = False) -> Story:
        """GitHub runs no CI on a pull request with a conflict. To git there is one once a story further down is merged, or
        has something new under it: that is another commit, with changes in the same places as the old ones that this story was
        built on. So it becomes a parent of this story too. Only when both have the same files: then no file of this
        story is different, and its review holds."""
        o, data = self.o, self.book.read()["stories"]
        if not (self._merges and self._github and self._github.stacks and story["built"] and story["upon"] and self.book.goes_before(story["id"])):
            return story
        below, old, new = story, "", ""
        while below["upon"] and old == new:
            old, number = below["upon"]["sha"], below["upon"]["story"]
            under = next((s for s in data if s["id"] == number), None)
            if not under:
                return story
            new, direct, below = under["sha"] if under["status"] == "done" else under["built"], below is story, under
        if not new or old == new or (not self._tree(new) and not self._fetch()) or self._tree(old) != self._tree(new) or o._is_settled(new, story["built"]):
            return story
        made, problem = self._commit(f"{story['built']}^{{tree}}", f"Bring {story['branch']} together with what was merged", story["built"], new)
        if problem:
            return story
        return self._takes(story, made, {**story["upon"], "sha": new} if direct else story["upon"], "what was merged under it next to its own work, so that CI can begin", push=push)

    def _on_top_of_the_last(self, story: Story, *, push: bool = False) -> Story:
        """CI can only have this one together with the others when it has the work of the last one there. It was built beside that, or
        that is another commit by now. When git brings both together by itself, no agent has to: CI looks at them together.
        With `push` it has a pull request already, and is after the one that it was built on."""
        line, upon, under = self._line.open, story["upon"], self.book.goes_before(story["id"])
        if not (line and self._merges and self._github and self._github.stacks and story["built"]) or self._holds_up(story):
            return story
        last = next((watch for watch in line if upon and watch.story == upon["story"]), None) if push else line[-1]
        if not last or last.back or (upon and (upon["story"], upon["sha"]) == (last.story, last.sha)):
            return story
        if not push and (self._line.stuck or (under and under["id"] not in [watch.story for watch in line])):
            return story
        rc, both, _ = self.o._git("merge-tree", "--write-tree", "--no-messages", story["built"], last.sha)  # nothing in the checkout is touched. A git before 2.38 cannot do it
        if rc != 0 or both == self._tree(last.sha):
            return story
        made, problem = self._commit(both, f"Bring {story['branch']} together with what CI has", story["built"], last.sha)
        if problem:
            return story
        return self._takes(story, made, {"story": last.story, "sha": last.sha, "made": ""}, f"the work of “{self._read(last.story)['title']}” too, so CI can have both at the same time", push=push)

    def _clashes(self, story: Story) -> bool:
        """Whether it changed the same places as what goes before it, although no other one was built at the same time: its branch waited
        for an answer, or somebody else merged something. GitHub would only find that out once it has a pull request."""
        o, line = self.o, self._line.open
        if not (self._merges and self._github) or o.hand or story["upon"] or story["pr"] or self._holds_up(story) or not (line or self._fetch()):
            return False
        return o._git("merge-tree", "--write-tree", "--no-messages", story["built"], line[-1].sha if line else self._there)[0] == 1

    def _join(self, story: Story) -> Tuple[Story, List[str], str]:
        """It was built at the same time as others, so it does not have what is merged since, nor what goes before it now. Git
        brings that together, or an agent when both changed the same places: then these files are returned, and the title of the
        story that they are from when that one is not merged yet."""
        o, line = self.o, self._line.open
        last = line[-1] if line and self._merges and self._github and self._github.stacks else None
        if story["upon"] or (line and (last is None or last.back or self._line.stuck or len(line) >= self._room)):
            return story if line and not story["upon"] else self.book.update(story["id"], beside=False), [], ""
        if not last and not self._fetch():
            return story, [], ""
        what, title = (last.sha, str(self._read(last.story)["title"])) if last else (self._there, "")
        if o._is_settled(what, story["built"]):
            return self.book.update(story["id"], beside=False), [], ""
        if not self._on_branch(story):
            return story, [], ""
        both, problem = self._merge_into(story, what)
        if problem:
            self._tell(f"{story['branch']} did not get {f'the work of “{title}”' if title else f'what is new on {self._base}'}: {problem}", "warn")
            return story, [], ""
        self._moved()
        made = o.head_sha()
        self._tell(f"{story['branch']} has {f'the work of “{title}”' if title else f'what was merged into {self._base} since'} too" + (f". Both changed {listed(both)}, so an agent brings that together" if both else ""), "warn" if both else "info", about="push")
        now = {"beside": False, "upon": {"story": last.story, "sha": last.sha, "made": ""} if last else None}
        if not both:
            return self._goes_on_as(story, made, **now), [], ""
        return self.book.update(story["id"], **now, built="", stage=""), both, title

    def _takes(self, story: Story, made: str, upon: Dict[str, Any], what: str, *, push: bool) -> Story:
        """The branch of the story goes on to the commit `made`, which it is part of. It stays as it was when git does not do that."""
        o = self.o
        self._made(made)
        if push:  # the run has only begun: no agent of it could change where the branch of this story goes
            o._remember_destinations()
            o._own_branches.add(f"refs/heads/{story['branch']}")
            if not o._push(made, story["branch"], color=supports_color(o.out)):
                o.loop_failed = False  # it goes on as it is
                return story
        here = o.current_branch() == story["branch"]
        if o._git(*(("merge", "--ff-only", "--quiet", made) if here else ("update-ref", f"refs/heads/{story['branch']}", made, story["built"])))[0] != 0 and not push:
            return story
        if here:
            self._moved()
        self._tell(f"{story['branch']} has {what}", about="push")
        return self.book.update(story["id"], built=made, upon=upon)

    def _still_marked(self, names: List[str]) -> List[str]:
        """Which of these files still have the markers of a conflict."""
        found = self.o._git("--literal-pathspecs", "grep", "-lzE", "^(<{7}|[|]{7}|>{7}) ", "HEAD", "--", *names) if names else (1, "", "")
        return [name.partition(":")[2] for name in found[1].split("\0") if name] if found[0] == 0 else []

    def _read(self, number: int) -> Story:
        return next(s for s in self.book.read()["stories"] if s["id"] == number)

    def _may_leave(self) -> bool:
        """On its own branch, what is not finished waits there. Without one it would go into the next story."""
        return self.by_pull or not (self.o._dirty_agent_paths() or self.o._unapproved_commits(self.o.head_sha()))

    def _open(self) -> List[Dict[str, Any]]:
        return self.o.decisions.open_and_answered()[0]

    def _open_at_home(self) -> List[Dict[str, Any]]:
        """The decisions that the user finds without the branch of a story."""
        return self._open()

    def _asked(self, story: Story, turns: StoryTurns, opened: Set[str]) -> List[Dict[str, Any]]:
        """The open decisions that a story waits for: those that it asked, or asks again, or names. `opened` are those from
        before it. One that failed waits for a decision only when it names it."""
        found = self._open()
        new = [item for item in found if _question_digest(item) not in opened] or [item for item in found if asked_before(story, item)] if turns.result == "asks" else []
        return new or [item for item in found if named_in(turns.why, item)]

    def _answered_meanwhile(self, story: Story, turns: StoryTurns, opened: Set[str]) -> bool:
        """The user may answer while the agent still works: then it stops for an answer that is there. Returns whether the
        story can go on with that."""
        book, now = self.book.read(), self._read(story["id"])

        def is_new(pair: Dict[str, Any]) -> bool:
            item = pair["item"]
            again = asked_before(now, item)
            if not again and _question_digest(item) not in opened:
                return True  # it asked this just now
            return not is_heard(book, pair) if again else named_in(turns.why, item)  # another story may have been made of it

        came = [pair for pair in self.o.decisions.open_and_answered()[1] if is_new(pair)]
        if came:
            self.book.hear(story["id"], came)
        if not came or self._asked(self._read(story["id"]), turns, opened):
            return False
        self._tell(f"“{story['title']}” goes on with your answer", "ok")
        return True

    def _set_aside(self, story: Story, why: str, asked: List[Dict[str, Any]], *, may_wait: bool = False) -> bool:
        """`asked` are the decisions that it opened. Those that are only on its branch stay with the story. With `may_wait`
        it goes on after the story that asks the user the same already, if there is one."""
        o = self.o
        if self.by_pull and o._dirty_agent_paths():
            self.o._user_paths = o._user_edits(o._signatures(o._tree_status() or {}), in_doubt=True)
            said = f"Suggested commit: {story['title']}"  # it may be all that the story becomes, and then it is the title on the base
            saved = o._commit_tree(said, 0, color=supports_color(o.out), goes_back=True)
            if not saved and o.refused is not None:  # it is taken apart when the story goes on, so the hooks see all of it then
                saved = o._commit_tree(said, 0, color=supports_color(o.out), past_hooks=True)
                self.book.update(story["id"], aside=saved or "")
            o._user_paths = None
            if not saved:
                return False
        others = self.book.wait_for_choices(story["id"], why, asked) if may_wait else []
        if others:
            self._tell(f"“{story['title']}” goes on after {listed(['“' + s['title'] + '”' for s in others])}: the choice that it needs is asked there", about="story")
            o.loop_failed = False
            return self._home()
        if self.by_pull:
            self._keep(story["id"], asked)
        return self._leave_to_user(story, why, asked)

    def _leave_to_user(self, story: Story, why: str, asked: List[Dict[str, Any]]) -> bool:
        story = self._hold(story, why, asked)
        self.o.loop_failed = False
        if not self._home():
            return False
        if story["questions"]:
            self.book.found_at_home(story["id"], {_question_digest(item): str(item.get("id")) for item in self._open_at_home()})
        return True

    def _hold(self, story: Story, why: str, asked: List[Dict[str, Any]], *, about: str = "", stays: bool = False) -> Story:
        """It needs the user. `stays`: what was made of it is on the branch that is checked out, where nothing goes on top of it."""
        there = set() if self.by_pull else {_question_digest(item) for item in self._open()}  # what is not among the decisions of the project stays with the story
        story = self.book.update(
            story["id"], status="waiting", why=why or "It could not be finished", decisions=[str(item.get("id")) for item in asked if _question_digest(item) in there],
            questions=[item for item in asked if _question_digest(item) not in there], stage="", stays=stays,
        )
        self._tell(f"“{story['title']}” needs you: {why or 'it could not be finished'}", "warn", more="/stories shows what waits", about=about)
        return story

    def _keep(self, number: int, asked: List[Dict[str, Any]]) -> None:
        """What the questions show goes with the branch: a copy of it stays."""
        o = self.o
        for item in asked:
            place = self.book.shown_by(number, _question_digest(item))
            if place is None or not has_media(item):
                continue
            root = o.decisions.repo_root
            gallery = Gallery(item, o.decisions.root, root)
            paths = {path.relative_to(root).as_posix(): path for path, _ in gallery.sources.values() if root in path.parents}
            listing = o._git("--literal-pathspecs", "ls-files", "-z", "--", *paths)[1] if paths else ""
            gallery.keep(place, [paths[name] for name in listing.split("\0") if name in paths])

    def _finish(self, story: Story, pull: Optional[Pull] = None) -> str:
        went = not story["branch"] or self._home(update=True)
        self._done(story, pull)
        self._drop_branches()
        return "done" if went else "stopped"

    def _drop_branches(self) -> None:
        """Of what is done, when all that they have went into the pull request."""
        o, here = self.o, self.o.current_branch()
        listing = o._git("for-each-ref", "--format=%(refname:lstrip=2) %(objectname)", f"refs/heads/{BRANCH_FOLDER}")[1]
        tips = dict(line.split(" ") for line in listing.splitlines())
        stories = self.book.read()["stories"] if tips else []
        for story in stories:
            name = story["branch"]
            if story["status"] != "done" or name not in tips or tips[name] != story["built"] or name == here or any(s["branch"] == name and s["status"] != "done" for s in stories):
                continue
            o._git("branch", "-D", name)
            if self._github and story["pr"] and story["pr"]["number"]:
                self._github.drop_branch(name)

    def _done(self, story: Story, pull: Optional[Pull]) -> None:
        joined = together_with(self.book.read(), story["id"])
        end = {"status": "done", "ended": time.time(), "sha": (pull.merged_as if pull else "") or story["built"]}
        self.book.update(story["id"], **end, stage="", why="", upon=None, beside=False, joins=None, mends=None, unchecked="", built=story["built"])
        for other in joined:
            self.book.update(other["id"], **end, began=story["began"], **{name: self._read(story["id"])[name] for name in ("pr", "built_by", "reviewed_by")})
            self._tell(f"“{other['title']}” is done with it", "ok", about="story")
        data = self.book.read()
        epic = epic_of(data, story)
        mine = [s for s in data["stories"] if s["epic"] == story["epic"] and s["status"] in ("todo", "doing", "waiting", "ready", "done")]
        self._tell(f"“{story['title']}” is done." + (f" That makes {sum(s['status'] == 'done' for s in mine)} of {len(mine)} in “{epic['title']}”" if epic else ""), "ok", about="story")

    # --- The stories that CI has while the next one is built

    def _next(self, *more: PullWatch) -> Optional[Story]:
        """`more` is what is about to go to CI."""
        line = self._line.and_also(*more)
        held = [number for number, then in self._held.items() if self._read(number)["stage"] == "later" and then == self._holds_back(number, line)]
        held += self._hands.stories
        held += [s["id"] for s in self.book.read()["stories"] if s["hand"] or (self._several() and self._for_a_hand(s))]
        story = self.book.next(here=self.o.current_branch() if self.by_pull else "", ahead=[*(watch.story for watch in line), *held], under=self._under_the_next(line))
        return None if story and self._too_many_wait(story) and not self._holds_up(story) else story

    def _waits_after(self, line: List[PullWatch]) -> List[Story]:
        """What is built and goes to CI after those in the line, each on top of the one before it."""
        found: List[Story] = []
        stories = [s for s in self.book.read()["stories"] if s["status"] == "doing" and s["stage"] == "later" and s["built"] and s["upon"]] if line and self._on_top() else []
        last = (line[-1].story, line[-1].sha) if stories else (0, "")
        while True:
            story = next((s for s in stories if s not in found and (s["upon"]["story"], s["upon"]["sha"]) == last), None)
            if not story:
                return found
            found.append(story)
            last = story["id"], story["built"]

    def _holds_back(self, number: int, line: List[PullWatch]) -> object:
        """What has to change before a story that could not go to CI is tried again: what CI has, or the story that goes before it."""
        under = self.book.goes_before(number)
        return [(watch.story, watch.sha) for watch in line], self._room, under and [under[name] for name in ("id", "status", "stage", "built", "hand")]

    def _on_top(self) -> bool:
        """Whether the next story is built on top of the one that CI has. Not when the user merges, or GitHub leaves it to them:
        then that may take long, and each pull request has to be there by itself."""
        return self._merges and not any(s["status"] == "ready" for s in self.book.read()["stories"])

    def _under_the_next(self, line: List[PullWatch]) -> List[int]:
        """The stories whose work the next one has: the last one that CI has or that waits for it, and what that was built on."""
        behind = self._waits_after(line)
        upon, found = {**{watch.story: watch.upon for watch in line}, **{s["id"]: s["upon"]["story"] for s in behind}}, []
        number = behind[-1]["id"] if behind else line[-1].story if line and self._on_top() else 0
        while number in upon:
            found.append(number)
            number = upon.pop(number)
        return found

    def _may_begin(self, story: Optional[Story]) -> bool:
        """Whether something can be done for this one while CI has another: it is built, or goes to CI too."""
        return bool(story and self.o._goes_on())

    def _holds_up(self, story: Optional[Story]) -> bool:
        """Whether what CI has can only be merged after this one."""
        return bool(story and any(watch.upon == story["id"] for watch in self._line.open))

    def _before(self, story: Story) -> Optional[Story]:
        """The one that has to be through CI before this one gets its pull request. CI may have both when the user merges, or
        when this one was built on top of the other as that is there."""
        under, line, upon = self.book.goes_before(story["id"]), self._line.open, story["upon"]
        if self._holds_up(story):  # its place is before that one
            below = next((watch for watch in line if under and watch.story == under["id"]), None)
            return None if below and upon and not below.stuck and self._same_files(upon["sha"], below.sha) else under
        if not line:
            return under
        last = line[-1]
        if len(line) < self._room and not self._line.stuck:
            if not self._merges:
                return under
            stacks = self._github is not None and self._github.stacks
            if stacks and upon and (upon["story"], upon["sha"]) == (last.story, last.sha) and self._tree(last.sha) != self._tree(story["built"]):
                return self._has_waited_longer(story, line)
        return self._read(line[0].story)

    def _has_waited_longer(self, story: Story, line: List[PullWatch]) -> Optional[Story]:
        """One that git does not bring together with what CI has: it waits until all of that is merged. What is built meanwhile
        goes after it, or it would never have its turn."""
        after = self._waits_after(line)
        return min((s for s in self.book.read()["stories"] if s["status"] == "doing" and s["stage"] == "later" and s["built"] and s["began"] < story["began"] and s not in after), key=lambda s: float(s["began"]), default=None)

    def _watch(self, story: Story, comments: Comments, checks: Optional[CheckRun] = None) -> PullWatch:
        """With `checks` it has no pull request before those passed."""
        assert self._github is not None
        if not checks:
            self.ci_is_there = self._other_ci or self._has_ci(story["built"])
            self.o.live.tell(ci=self.ci_is_there)
        watch = PullWatch(
            self._github, 0 if checks else story["pr"]["number"], story["built"], story=story["id"], upon=story["upon"]["story"] if story["upon"] else 0,
            has_ci=self.ci_is_there, needs_ci=self._merges, had_none=self._told_no_ci, commented=lambda: bool(comments.waiting()), told=lambda: None, goes_on=self.o._goes_on, checks=checks,
        )

        def told() -> None:
            self._saw(watch)
            self.o.live.tell(detail="GitHub does not answer" if watch.silent else f"{watch.done} of {plural(watch.of, 'check')} finished" if watch.of else "")

        watch.told = told
        return watch

    def _saw(self, watch: PullWatch) -> None:
        if watch.others and not self._other_ci:
            self._other_ci = self.ci_is_there = True
            self.o.live.tell(ci=True)
        if self._silent != bool(watch.silent):
            self._silent = bool(watch.silent)
            if watch.silent:
                self._tell(f"GitHub does not answer: {watch.silent}. It is asked again every {span(SILENT_LOOK_SECONDS)}, and nothing is merged until then", "warn", about="push")
            else:
                self._tell("GitHub answers again", "ok", about="push")

    def _line_up(self, watch: PullWatch) -> None:
        """It is looked at in the background from here on."""

        def told() -> None:
            self._saw(watch)
            self._show_line()

        watch.told = told
        self._line.add(watch)
        self._show_line()

    def _show_line(self) -> None:
        self.o.live.tell(ahead=[{"story": w.story, "pull": w.number, "done": w.done, "of": w.of, "back": w.back, "agent": w.to_agent, "waits": w.held, "silent": bool(w.silent)} for w in self._line.open] or None)

    def _look_at(self, watch: PullWatch) -> None:
        """In the background: whether it can be merged, or what else becomes of it."""
        if not self._ripe(watch):
            return
        story = self._read(watch.story)
        back = self._land(story, watch)
        if back:
            under = next((s for s in self.book.read()["stories"] if s["id"] == watch.upon), None)
            title = under["title"] if under else "the story under it"
            merged = back.result == CHANGED and bool(under and under["status"] == "done")
            as_it_was = bool(under and story["upon"] and self._same_files(under["built"], story["upon"]["sha"]))
            watch.to_agent = not merged
            watch.back = (
                "You commented on it" if back.result == COMMENTS else "The checks do not pass" if back.said is not None else f"CI does not pass: {back.check.name}" if back.check else f"It has a conflict with {self._base}" if back.result != CHANGED
                else f"“{title}” is not merged" if not merged else f"{self._base} has something else that is new" if as_it_was else f"“{title}” changed before it was merged"
            )  # fmt: skip
            self._tell(f"“{story['title']}” goes {('to CI' if self.ci_is_there else 'through its checks') + ' again' if merged else 'back to an agent'} after this story. {watch.back}", "info" if merged else "warn", about="again")
            watch.stuck = True
        self._show_line()
        self.o._wake.set()

    def _ripe(self, watch: PullWatch) -> bool:
        """Whether something can come of it now. One that was built on top of another has to wait for that: CI saw both
        together, so what it says may be about the other one."""
        if not watch.judged():
            return False
        story, verdict = self._read(watch.story), watch.verdict
        assert verdict is not None
        if not story["upon"] or verdict.result in (MERGED, CLOSED) or (verdict.said is not None and self.book.goes_before(watch.story) and self._is_its_own(story)):
            return True
        if self.book.goes_before(watch.story):
            return False
        if not watch.alone:
            watch.alone = True
            under = next((s for s in self.book.read()["stories"] if s["id"] == watch.upon), None)
            if not under or under["status"] != "done" or not self._same_files(under["built"], story["upon"]["sha"]):
                watch.verdict = Verdict(CHANGED)
            elif not story["upon"]["made"]:
                watch.look_again()  # it may have waited for long
                if not watch.judged():
                    return False
        verdict = watch.verdict
        if verdict and (verdict.result == CONFLICTS or verdict.never_began or (verdict.result == PASSED and verdict.pull and verdict.pull.behind)):
            watch.verdict = Verdict(CHANGED)  # it gets what is new on the base, as it does when the one under it changed. That is a new commit, so CI begins too
        return True

    def _watch_again(self) -> None:
        """What CI had when the last run ended."""
        if not (self.by_pull and self._github):
            return
        again = [s for s in self.book.read()["stories"] if s["status"] == "doing" and s["stage"] in ("ci", "merge") and s["built"] and s["pr"] and s["pr"]["number"]]
        for story in sorted(again, key=lambda s: int(s["pr"]["number"])):  # each after the one that it was built on
            if story["upon"] and not story["upon"]["made"] and self._never_began(story["pr"]["number"]):
                story = self._on_top_of_the_last(self._beside_what_is_merged(story, push=True), push=True)
            self._tell(f"Pull request {story['pr']['number']} is looked at again, for “{story['title']}”", about="push")
            watch = self._watch(story, Comments(self.book, story["id"]))
            if story["upon"] and story["upon"]["made"]:
                watch.verdict = Verdict(PASSED)  # or it would not have got that far
            self._line_up(watch)

    def _never_began(self, number: int) -> bool:
        """Whether GitHub ran no CI on it. It does not with a conflict, and does not begin when that is gone either."""
        with contextlib.suppress(ForgeError):
            seen = self._github.look(number) if self._github else None
            return bool(seen and seen.state == "OPEN" and not seen.checks and (seen.conflicts or self._has_ci()))
        return False

    def _drop_landed(self) -> None:
        """Those that CI is through with, and those that wait in the list again."""
        gone = [watch for watch in self._line.all if watch.landed or self._read(watch.story)["status"] != "doing"]
        if gone:
            self._line.take_out(gone)
            for watch in gone:
                self._went(watch)
            self._show_line()

    def _went(self, watch: PullWatch) -> None:
        if watch.landed == "done":
            self._behind, self._room = True, min(self._room + 1, MAX_IN_CI)

    def _follow_base(self) -> None:
        """What was merged in the background comes to the local base too, once that is checked out again."""
        if self._behind and self.o.current_branch() == self._base:
            self._behind = not self._catch_up()
            self.o.loop_failed = False  # it matters when a story begins from there, and is told then
            self._drop_branches()

    def _conclude(self, watch: PullWatch) -> str:
        """Nothing else can be done before that one: waits for it, or takes it up again."""
        if not watch.number and not watch.stuck:
            return self._wait_for_checks(watch)
        self._line.take_out([watch])
        self._show_line()
        if watch.landed:
            self._went(watch)
            return watch.landed
        if self.book.goes_before(watch.story) and not (watch.verdict and watch.verdict.said is not None):  # the one under it needs the user since the run looked
            self._line_up(watch)
            return "later"
        story = self._read(watch.story)
        self.o.live.tell(story=story["id"], goal=story["title"])
        try:
            result, back = self._judge(story, watch)
        finally:
            self.o.live.tell(story=None)
        return self._build(self._read(story["id"]), back, watch.fixes) if back else result

    # --- Its branch and its pull request

    def _switch(self, *args: str, for_story: bool = False) -> bool:
        """With `for_story`, files in the way keep only that story from going on. Without it the run cannot go on either."""
        problem, others = self.o._go_to(args[-1], "switch", *args)
        self._in_the_way = others if for_story else []
        if problem and not self._in_the_way:
            self.o.loop_failed = True
            self._tell(f"The branch was not changed: {problem}", "error", more="The run stops, and everything stays as it is")
        if problem:
            return False
        self._moved()
        return True

    def _what_is_in_the_way(self) -> str:
        names, where = self._in_the_way, str(self.o.repo_root) if self.o.hand else "the folder of the project"
        one = len(names) == 1
        return f"{listed(names, len(names))} in {where} {'is' if one else 'are'} not committed, and the branch of the story has {'another version of it' if one else 'other versions of them'}. Commit {'it' if one else 'them'} or move {'it' if one else 'them'} away, then try again"

    def _moved(self) -> None:
        """What the agents left in the tree is the same as before, on another commit."""
        status = self.o._tree_status() or {}
        self.o.store.set_agent_paths(self.o._dirty_agent_paths(status), self.o.head_sha(), self.o.store.get_agent_signatures())

    def _home(self, *, update: bool = False) -> bool:
        """Back on the branch where the run began. False when git does not go there."""
        o, here = self.o, self.o.current_branch()
        away = here != self._base and any(s["branch"] == here for s in self.book.read()["stories"] if s["branch"])
        if away and o._dirty_agent_paths():
            self._tell(f"The checkout stays on {here}, with what is not finished there", "warn")
            return False
        if away and not self._switch("--no-guess", self._base):
            return False
        return not update or self._catch_up()

    def _fetch(self) -> bool:
        with self.o._spinner("", f"From {self._remote}/{self._base}"):
            rc, _, err = self.o._git("fetch", "--no-tags", self._remote, self._base, timeout=600)
        if rc != 0:
            self._tell(f"{self._remote}/{self._base} could not be read: {plain_line(err)}", "warn")
        return rc == 0

    def _catch_up(self) -> bool:
        """The local branch gets what was merged, and never anything but a fast-forward."""
        o, there = self.o, self._there
        if not self._fetch():
            return False
        head = o.head_sha()
        if o._is_settled(there, head) and not o._is_settled(head, there):
            ahead = o._git("rev-list", "--count", f"{there}..HEAD")[1]
            self._tell(f"{self._base} has {plural(int(ahead or 0), 'commit')} that {'is' if ahead == '1' else 'are'} not on {self._remote}, and every pull request would have {'it' if ahead == '1' else 'them'} too", "error", more=f"Push {self._base} first, or deliver the stories straight to it")
            o.loop_failed = True
            return False
        if not o._is_settled(there, head):
            problem, _ = o._go_to(there, "merge", "--ff-only", "--quiet", there)
            if problem:
                self._tell(f"{self._base} does not follow {self._remote}/{self._base}: {problem}", "error", more="Bring them together, and run it again")
                o.loop_failed = True
                return False
            o.store.set_agent_paths(o._dirty_agent_paths(), o.head_sha(), o.store.get_agent_signatures())
        return True

    def _goes_on_top_of(self) -> Optional[Tuple[int, str]]:
        """The story that a new one begins on, and its commit."""
        line = self._line.open if self._on_top() else []
        behind = self._waits_after(line)
        return (behind[-1]["id"], behind[-1]["built"]) if behind else (line[-1].story, line[-1].sha) if line else None

    def _on_branch(self, story: Story) -> bool:
        o, self._in_the_way = self.o, []
        if story["branch"] and o._git("rev-parse", "--verify", "--quiet", f"refs/heads/{story['branch']}^{{commit}}")[0] == 0:
            return o.current_branch() == story["branch"] or self._switch("--no-guess", story["branch"], for_story=True)
        if not self._home():
            return False
        ahead = self._goes_on_top_of()
        while not ahead and not self._catch_up():
            if o.loop_failed or not self._again_later(f"{self._remote} does not answer"):
                return False
        wanted = f"{BRANCH_FOLDER}{slug(story['title']) or story['id']}"
        rc, listing, err = o._git("ls-remote", "--heads", self._remote, f"refs/heads/{wanted}*", timeout=600)
        if rc != 0:
            self._tell(f"{self._remote} does not list its branches: {plain_line(err)}", "error")
            o.loop_failed = True
            return False
        taken = {line.split("\t")[-1] for line in listing.splitlines()} | set(o._git("for-each-ref", "--format=%(refname)", f"refs/heads/{BRANCH_FOLDER}")[1].splitlines())
        name = next(n for n in (wanted, *(f"{wanted}-{i}" for i in range(2, 1000))) if f"refs/heads/{n}" not in taken)
        if not self._switch("--no-track", "-c", name, *([ahead[1]] if ahead else []), for_story=True):
            return False
        self.book.update(story["id"], branch=name, base=self._base, upon={"story": ahead[0], "sha": ahead[1], "made": ""} if ahead else None)
        return True

    def _again_later(self, why: str) -> bool:
        """For what may work in a while, such as the network. Only a nonstop run waits for it."""
        if not self.o._goes_on():
            self.o.loop_failed = True
            return False
        self.o.loop_failed = False
        return self.o._wait_for_next_round(REST_SECONDS, why, "network")

    def _once_more_here(self, story: Story) -> str:
        """The agent found nothing to fix. It may be the copy, or too much at the same time. Returns what becomes of the story when
        its checks fail here too."""
        self._tell("The agent found nothing to fix, so the checks run once more, here", about="checks")
        state, _ = self.o._check_here(color=supports_color(self.o.out))
        if state == "PASSED":
            self._drop_checks(story["id"])
            return ""
        self.book.update(story["id"], mends=None)
        return "aside" if state == "FAILED" and self._set_aside(story, "The checks do not pass, and the agent found nothing to fix", []) else "stopped"

    def _deliver(self, story: Story, comments: Comments, fixes: int) -> Tuple[str, Optional[Verdict]]:
        """Pushes the story, opens its pull request, waits for CI, and merges it or leaves that to the user. When there is
        something else to build it does not wait. With the verdict, when an agent has to go back to it."""
        o, sha, branch = self.o, story["built"], story["branch"]
        if o._is_settled(sha, self._there):
            self._tell(f"“{story['title']}” needed no change")
            self._drop_checks(story["id"])
            return self._finish(story), None
        checks = self._checks_of(story) if story["unchecked"] and not self.checks_in_ci else None
        if checks and checks.state == copy_checks.FAILED and self._is_its_own(story):
            return "", Verdict(FAILED, said=checks.said, left=checks.left)
        if checks and checks.state != copy_checks.PASSED:
            watch = self._watch(self.book.update(story["id"], stage="checks"), comments, checks)
            watch.fixes = fixes
            return self._leave_to_ci(watch, self._begins(watch)), None
        if story["unchecked"] and not checks and not self.checks_in_ci:  # there was to be a copy, and there is none
            state, said = o._check_here(color=supports_color(o.out))
            if state != "PASSED":
                return ("", Verdict(FAILED, said=said)) if state == "FAILED" else ("stopped", None)
            self._drop_checks(story["id"])
        if self._github:
            sent = self._send(story)
            if not sent:
                return self._not_sent(story), None
            watch = self._watch(sent, comments)
            watch.fixes = fixes
            begins = self._begins(watch)
            if begins or o._goes_on() or self._line.open or self.book.goes_before(story["id"]):  # the one under it may need the user since
                return self._leave_to_ci(watch, begins), None
            return self._judge(sent, watch)
        if not self._pushed(story):
            return self._not_sent(story), None
        link = link_in(o._push_said)
        self.book.update(story["id"], status="ready", stage="merge", pr={"number": 0, "url": link})
        self._tell(f"“{story['title']}” is ready for you: {link or f'open a pull request for {branch}'}", "ok", about="push")
        return ("ready" if self._home() else "stopped"), None

    def _begins(self, watch: PullWatch) -> bool:
        """Whether another story can be built while that one waits."""
        following = self._next(watch)
        return bool(following and not following["built"]) and self._may_begin(following) and not self.book.read()["changes"]

    def _pushed(self, story: Story, *, waits: bool = True) -> bool:
        o = self.o
        while not o._push(story["built"], story["branch"], color=supports_color(o.out)):
            if o.leak or not waits or not self._again_later("The push did not get through"):
                return False
        o.loop_failed = False
        return True

    def _not_sent(self, story: Story) -> str:
        """What becomes of a story that did not get to the remote. With a key or a password in its commits it waits for the user, and the others go on."""
        return "aside" if self.o.leak and self._set_aside(story, f"Its branch has {self.o.leak}", []) else "stopped"

    def _send(self, story: Story, *, waits: bool = True) -> Optional[Story]:
        """Pushes it, and opens its pull request. None when that did not work. With `waits` it is tried again for as long as the run goes on."""
        assert self._github is not None
        if not waits:  # an agent of the story that is built now does not change where the branch of this one goes
            self.o._own_branches.add(f"refs/heads/{story['branch']}")
        if not self._pushed(story, waits=waits):
            return None
        while True:
            try:
                pull = self._github.open(branch=story["branch"], base=self._base, title=story["title"], body=self._body(story))
                break
            except ForgeError as exc:
                self._tell(str(exc), "error" if waits else "warn", about="" if waits else "push")
                if not waits or not self._again_later("GitHub did not take the pull request"):
                    return None
        if not story["pr"]:
            self._tell(f"Pull request {pull.number} is open: {pull.url}", "ok", about="push")
        return self.book.update(story["id"], pr={"number": pull.number, "url": pull.url}, stage="ci")

    def _leave_to_ci(self, watch: PullWatch, begins: bool) -> str:
        self._line_up(watch)
        if not watch.number:
            self._tell(f"The checks of “{self._read(watch.story)['title']}” are not over" + (". Meanwhile the next story is built" if begins else ""), about="wait")
        elif begins or len(self._line.open) > 1:
            there = [f"pull request {w.number}" for w in self._line.open if w.number]
            said = f"CI has {listed(there)}" if self.ci_is_there else f"{listed(there).capitalize()} {'is' if len(there) == 1 else 'are'} open"
            self._tell(said + (". Meanwhile the next story is built" if begins else ""), about="wait")
        return "ahead" if self._home() else "stopped"

    def _came(self, *watch: PullWatch) -> bool:
        """Whether the user gave the run something to build since it began to wait. `watch` is not in the line then."""
        now = self.book.stamp(), self._answers()
        if now == self._seen or not self.o._goes_on():
            return False
        self._seen = now
        self._settle()  # an answer becomes a story
        return bool(self._to_write_out()) or self._may_begin(self._next(*watch))

    def _judge(self, story: Story, watch: PullWatch) -> Tuple[str, Optional[Verdict]]:
        """Waits until CI has judged it, or there is something else to build, and does what comes of that. With the verdict,
        when the run takes it up again."""
        o, came = self.o, []
        o.live.tell(command="")
        news = f"Waiting for CI on pull request {watch.number}"

        def helped() -> bool:
            if self._ripe(watch):
                return True
            if self._came(watch):
                came.append(watch)
            return bool(came)

        while not watch.landed:  # GitHub may not say what became of it
            if not self._ripe(watch) and not o._wait_for_next_round(watch.left(), news, "ci", news, helped=helped, goes_on=lambda: not self._asked_to_end(), phase="ci"):
                return "stopped", None
            if came:
                return self._leave_to_ci(watch, True), None
            news = ""  # that is told once
            if not watch.left():
                watch.verdict = watch.verdict or watch.too_long()
            back = self._land(story, watch) if watch.verdict else None
            if back:
                return "", back
        away = o.current_branch() == story["branch"]
        if watch.landed == "done":
            self._went(watch)
            self._behind = not (away and self._home(update=True))
            self._drop_branches()
            return ("stopped" if away and self._behind else "done"), None
        return (watch.landed if not away or self._home() else "stopped"), None

    def _land(self, story: Story, watch: PullWatch) -> Optional[Verdict]:
        """Does what comes of the verdict, or returns it when the run takes it up again. An agent may be at work in the checkout,
        so nothing in here touches that, and what it tells is not the trouble of the story that is built there."""
        verdict, number = watch.verdict, watch.number
        assert verdict is not None and self._github is not None
        if verdict.result == PASSED:
            if not verdict.no_ci and not watch.said_passed:
                self._tell(f"CI passed on pull request {number}", "ok", about="checks")
            elif verdict.no_ci and not self._told_no_ci:
                self._tell("This repository has no CI for pull requests, so the checks and the review here are what counts", about="checks")
            self._told_no_ci, watch.said_passed = self._told_no_ci or verdict.no_ci, True
            if Comments(self.book, story["id"]).waiting():
                verdict = watch.verdict = Verdict(COMMENTS)
        if verdict.result in GOES_BACK:
            return verdict
        story = {**story, "built": watch.sha}
        if verdict.result == ASIDE:
            self._hold(story, verdict.why, [], about="story")
            watch.landed = "aside"
            return None
        if verdict.result == CLOSED:
            self.book.update(story["id"], status="dropped", ended=time.time(), stage="")
            self._tell(f"“{story['title']}” is out of the list, because its pull request was closed")
            watch.landed = "dropped"
            return None
        try:
            seen, why = (verdict.pull, "") if verdict.result == MERGED else self._merge(story, watch) if self._merges else (None, "")
        except ForgeError as exc:
            upon = self._read(story["id"])["upon"]
            watch.ask_later(str(exc), holds=bool(upon and upon["made"]))
            return None
        if seen and seen.state == "MERGED":
            self._tell(f"Pull request {number} is merged", "ok", about="push")
            self._done(story, seen)
            watch.landed = "done"
            return None
        if seen and story["upon"] and (seen.conflicts or seen.behind):
            watch.verdict = Verdict(CHANGED)  # it needs what is new on the base first
            return watch.verdict
        if seen and seen.state == "OPEN" and seen.conflicts:  # with what was merged since CI ran
            watch.verdict = Verdict(CONFLICTS, pull=seen)
            return watch.verdict
        self.book.update(story["id"], status="ready", stage="merge", why=why)
        self._tell(f"Pull request {number} passed and waits for you to merge it{f': {why}' if why else ''}", "warn" if why else "ok", more=str((story["pr"] or {}).get("url") or ""), about="push")
        watch.landed = "ready"
        return None

    def _merge(self, story: Story, watch: PullWatch) -> Tuple[Pull, str]:
        """The pull request as GitHub shows it after that, and why it is not merged. Raises ForgeError when GitHub does not say."""
        assert self._github is not None
        self.book.update(story["id"], stage="merge")
        if watch.maybe_merged:
            seen = self._github.look(watch.number)
            if seen.state != "OPEN":
                return seen, ""
        head, said, tries = watch.sha, None, MERGE_TRIES
        if story["upon"]:  # to GitHub it has a conflict with the one under it, until it has looked at the new commit
            head, said, tries = self._next_to_what_was_merged(story, watch), self._own_message(story), MERGED_LOOKS
        while True:
            why, tries, refused = "GitHub merges it when its own rules are met", tries - 1, False
            try:
                self._github.merge(watch.number, head, said)
            except ForgeError as exc:
                why, refused = str(exc), True
            seen = self._github.look(watch.number)  # also after an error: the answer may be what got lost
            if seen.state == "MERGED" and not seen.merged_as:
                time.sleep(MERGED_LOOK_SECONDS)
                seen = self._github.look(watch.number)
            if seen.state != "OPEN" or not tries or (not story["upon"] and (not refused or seen.conflicts or seen.behind)):
                return seen, "" if seen.state == "MERGED" else why
            time.sleep(MERGED_LOOK_SECONDS)

    def _next_to_what_was_merged(self, story: Story, watch: PullWatch) -> str:
        """The commit to merge. A story is merged as one new commit, and what was built on top of it still has its old ones."""
        assert self._github is not None
        upon = story["upon"]
        if upon["made"]:
            return str(upon["made"])
        made = ""
        try:
            made = self._github.rest_on(watch.number, story["branch"], watch.sha, under=upon["sha"], merged=self._read(upon["story"])["sha"])
        except ForgeError as exc:
            self._tell(str(exc), "warn", about="push")  # it may go as it is
        if made:
            self.book.update(story["id"], upon={**upon, "made": made})
        return made or watch.sha

    def _own_message(self, story: Story) -> Tuple[str, str]:
        """GitHub would also take the messages of the story under it, whose commits are there too."""
        said = [text.strip() for text in self.o._git("log", "--first-parent", "--no-merges", "--reverse", "--format=%B%x00", f"{story['upon']['sha']}..{story['built']}")[1].split("\0") if text.strip()]
        title, _, body = said[0].partition("\n") if len(said) == 1 else (story["title"], "", "\n\n".join(f"* {text}" for text in said))
        return f"{title} (#{story['pr']['number']})", body.strip()

    def _body(self, story: Story) -> str:
        who = [f"Built by {listed([name_of(n) for n in story['built_by']])}" if story["built_by"] else "", f"reviewed by {listed([name_of(n) for n in story['reviewed_by']])}" if story["reviewed_by"] else ""]
        checks = self.o.config.verify_command.strip() if self.o.checks_here else ""
        run = self._copies.of(story["id"]) if self._copies else None
        under = self.book.goes_before(story["id"]) if story["upon"] else None
        lines = [
            "\n\n".join(filter(None, (story["about"], tasks_of(story, "Added later:"), when_done(story, "Done when")))) or story["title"],
            "",
            f"- {', '.join(filter(None, who))}" if any(who) else "",
            f"- `{checks}` passed before this was opened{', together with what was built on top of it' if run and run.together else ''}" if checks else "",
            f"- On top of #{under['pr']['number']}, which is merged first. Until then its changes show here too" if under and under["pr"] else "",
        ]
        return "\n".join(line for n, line in enumerate(lines) if line or n == 1).strip() + "\n"

    def _has_ci(self, commit: str = "HEAD") -> bool:
        """GitHub runs the workflows that are there once the pull request is merged into its base. The base may have got them, or lost
        them, after the story began."""
        if not self._fetch():
            return has_workflows(self.o.repo_root)
        code, said, _ = self.o._git("merge-tree", "--write-tree", "--no-messages", self._there, commit)
        both = [said.split("\n")[0]] if code in (0, 1) and said else [self._there, commit]  # a git before 2.38 cannot do it
        folder = ":(glob).github/workflows/*"
        return any(self.o._git("grep", "-qwE", "pull_request(_target)?", tree, "--", f"{folder}.yml", f"{folder}.yaml")[0] == 0 for tree in both)

    # --- The plan of an epic

    def _to_write_out(self) -> List[Epic]:
        return [e for e in to_write_out(self.book.read()) if e["id"] not in self._unwritten]

    def _write(self, epics: List[Epic]) -> bool:
        """An agent says in full what these epics are, or without them what comes next in the guide. They stay as they are
        when that does not work. False when the run has to end."""
        o, problem, guide = self.o, "", find_guide(self.o.config).path
        o._emit("")
        o._emit(format_rule("Epics", cols=o._cols(), color=supports_color(o.out)))
        names = listed([f"“{e['title']}”" for e in epics])
        self._tell(f"{names} {'is' if len(epics) == 1 else 'are'} written out in full" if epics else "The next epics are read from the guide and written out in full", about="epic")
        tries = 0
        while tries < 2:
            self.book.writing(epics)
            try:
                with self._hands_go_on(), o._listening():
                    outcome = o.ask(write_request(self.book.read(), epics, guide=guide, problem=problem), role="plan", record_user_turn=False, gate_turn="plan")
            finally:
                self.book.writing([])
            self._outcomes = [outcome]
            if self._asked_to_end():
                return False
            if outcome.nobody and o._goes_on():
                if not o._wait_for_quota():
                    return False
                continue
            tries += 1
            if not outcome.ok or outcome.status != "DONE":
                problem = ""
                if outcome.nobody:
                    break
                continue
            try:
                told = read_epics(outcome.response_text, [e["title"] for e in epics])
            except PlanProblem as exc:
                problem = str(exc)
                continue
            wrote = self.book.wrote_epics(told, epics, source=guide)
            self._guide_done = not epics and not wrote
            if wrote:
                self._tell("\n".join([f"{plural(len(wrote), 'epic')} written out by {name_of(outcome.provider)}", *(e["title"] for e in wrote)]), "ok", about="epic")
            return True
        self._unwritten += [e["id"] for e in epics]
        self.book.unwanted(epics)
        self._tell(f"{names or 'The epics of the guide'} could not be written out in full{f': {problem}' if problem else ''}", "warn", more="They stay as they are, and the run goes on")
        return True

    def _plan(self) -> str:
        """Returns planned, nothing, stopped, or `none here` when the epic turned out to have nothing to build. When it does not
        work, a run that goes on by itself takes a rest, and it is `later`."""
        o, problem = self.o, ""
        guide = find_guide(o.config).path
        data = self.book.read()
        wanted = self._to_write_out()
        if not data["changes"] and (wanted or (guide and not self._guide_done and to_divide(data) is None)) and not self._write(wanted):
            return "stopped"
        o._emit("")
        o._emit(format_rule("Plan", cols=o._cols(), color=supports_color(o.out)))
        told: Optional[str] = None
        tries = 0

        def give_up(why: str) -> str:
            self._outcomes = [outcome]
            if o._goes_on():
                self._seen = stamp, self._seen[1]
                if self._hands.busy:  # what they build is taken first, and then this is tried again
                    self._tell(why, "warn", about="epic")
                    return "later"
                return "later" if self._rest(why, "plan") else "stopped"
            o.loop_failed = True
            self._tell(why, "error")
            return "stopped"

        while True:
            stamp = self.book.stamp()  # what the user changes from here on is worth another try
            data = self.book.read()
            epic, names = to_divide(data), names_epic(data)
            what = f"“{epic['title']}” is divided into stories" if epic else "The next epic is planned"
            if what != told:
                self._tell(what, about="epic")
            told = what
            with self._hands_go_on(), o._listening():
                outcome = o.ask(plan_request(data, guide=guide, changes=data["changes"], problem=problem), role="plan", record_user_turn=False, gate_turn="plan")
            if self._asked_to_end():
                return "stopped"
            if outcome.nobody and o._goes_on():
                if self._hands.busy:
                    return "later"
                if not o._wait_for_quota():
                    return "stopped"
                continue
            if not outcome.ok or outcome.status != "DONE":
                tries += 1
                if not outcome.ok and not outcome.nobody and tries < 2:
                    self._tell(f"The plan was not finished ({plain_line(outcome.pause_reason or outcome.status)}), so it is asked for once more", "warn", about="epic")
                    continue
                return give_up(f"The epic was not divided into stories: {plain_line(outcome.pause_reason or outcome.status)}")
            try:
                plan = read_plan(outcome.response_text, names=names)
                now = self.book.read()
                if (to_divide(now), now["changes"]) == (epic, data["changes"]):
                    break
                problem = ""
                self._tell("You changed the epics meanwhile, so this plan is made again", "warn")
            except PlanProblem as exc:
                problem, tries = str(exc), tries + 1
                if tries >= 2:
                    return give_up(f"The plan could not be used: {problem}")
        self._outcomes = [outcome]
        if not plan.stories and not epic:
            self._tell(f"Nothing is left to plan: {plan.nothing}", "ok")
            return "nothing"
        made = self.book.planned(plan, by=outcome.provider, source=guide, approved=o._goes_on() and not data["changes"])
        if not made:
            self._tell(f"“{epic['title'] if epic else plan.epic.get('title', '')}” needs no more stories: {plan.nothing}", "ok", about="epic")
            return "none here"
        of = epic_of(self.book.read(), made[0])
        self._tell("\n".join([f"{plural(len(made), 'story', 'stories')} for “{of['title'] if of else plan.epic['title']}”", *(f"{n}  {s['title']}" for n, s in enumerate(made, 1))]), "ok", about="story")
        return "planned"


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:] if text[1:2].islower() and not text.startswith(("GitHub", "Overseer")) else text
