"""The run that builds story by story: it divides the epics into stories, builds one story at a time with the loop of `Overseer`, and
delivers each one, straight to the branch or as a pull request that waits for CI.

A story that needs the user is set aside, so that the others go on. What was made of it waits on its own branch.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from .comments import FINDING_RULE, Comments, left_as_it_is, notes_in, to_resolve
from .decisions import _question_digest
from .forge import Check, ForgeError, GitHub, Pull, has_workflows, link_in, place_of
from .guide import NEW_GUIDE, find_guide, says_what_to_build
from .history import closing_of
from .media import Gallery, has_media
from .providers import parse_review_verdict
from .stories import (
    BRANCH_FOLDER,
    REVIEWER_RULE,
    Epic,
    PlanProblem,
    Story,
    StoryBook,
    asked_before,
    ci_problem,
    conflict_with,
    done_when_in,
    epic_of,
    goal_of,
    ideas_in,
    is_blank,
    is_heard,
    named_in,
    names_epic,
    plan_request,
    read_epics,
    read_plan,
    rules_of,
    settled_by,
    slug,
    to_divide,
    to_write_out,
    tasks_of,
    when_done,
    where_ideas_go,
    write_request,
)
from .ui import format_notice, format_rule, plain_line, supports_color
from .words import listed, name_of, plural, span

if TYPE_CHECKING:
    from .orchestrator import Overseer, TurnOutcome

CI_LOOK_SECONDS = 20.0
CI_LIMIT_SECONDS = 2 * 3600.0
CI_STARTS_SECONDS = 180.0  # how long the first check may take to show up, where the repository has workflows for it
NO_CI_SECONDS = 45.0
MERGE_LOOK_SECONDS = 300.0
REST_SECONDS = 1800.0
MAX_ASIDE = 3  # stories in a row that needed the user: then something is wrong with more than one story
MAX_CI_FIXES = 3


class StoryTurns:
    """The story that is being built, for the loop that builds it."""

    def __init__(self, overseer: "Overseer", book: StoryBook, number: int, *, may_leave: Callable[[], bool]) -> None:
        self._overseer, self._book, self.number, self.may_leave = overseer, book, number, may_leave
        self.comments = Comments(book, number)
        self.extra = ""  # what CI said
        self.result, self.why = "", ""  # built, asks or failed
        self._failures = 0

    def _story(self) -> Tuple[Dict[str, Any], Story]:
        data = self._book.read()
        return data, next(s for s in data["stories"] if s["id"] == self.number)

    @property
    def title(self) -> str:
        return str(self._story()[1]["title"])

    def goal(self, *, review: bool = False) -> str:
        data, story = self._story()
        return goal_of(story, epic_of(data, story), self.extra, titles={s["id"]: s["title"] for s in data["stories"]}, review=review)

    def settles(self) -> List[str]:
        return settled_by(self._story()[1])

    def rules(self) -> List[str]:
        data, story = self._story()
        return rules_of(story, nonstop=bool(self._overseer._always), ideas=where_ideas_go(data, self.number))

    def review_rule(self) -> str:
        return REVIEWER_RULE + where_ideas_go(self._story()[0], self.number) + FINDING_RULE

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
            self.comments.reviewed(provider, answer, approved=verdict == "APPROVED", otherwise=closing_of(answer, "review"))
        elif not review:
            self.comments.resolved(provider, answer)
        for other in self._book.leave_notes(notes_in(answer), provider, self.number):
            self._overseer._emit(format_notice(f"{name_of(provider)} left a note on “{plain_line(other['title'])}”", kind="info", about="story", more=f"/stories {other['id']}", color=supports_color(self._overseer.out)))
        new = self._book.add_ideas(ideas_in(answer), provider, f"{name_of(provider)} noticed it {'in the review of' if review else 'while building'} “{story['title']}”", self.number)
        for idea in new:
            of = next((f" for “{s['title']}”" for s in self._book.read()["stories"] if s["id"] == idea["part_of"]), "")
            self._overseer._emit(format_notice(f"An idea from {name_of(provider)}{of}: {idea['title']}", kind="info", about="idea", more="/stories ideas", color=supports_color(self._overseer.out)))

    def ends(self, outcomes: List["TurnOutcome"]) -> bool:
        """After a round: whether the loop is through with this story. Without quota it is not, and waits."""
        o, last = self._overseer, outcomes[-1] if outcomes else None
        self.result, self.why = "", ""
        if o._stop_requested or o._pause_requested or last is None or last.nobody:
            return o._stop_requested or o._pause_requested
        if last.control_signal == "PAUSE_FOR_USER":
            self.result, self.why = "asks", plain_line(last.pause_reason)
            return self.may_leave()
        if last.ok and last.status != "PAUSED" and not o.loop_failed:
            self._failures = 0
            self.result = "built" if last.control_signal != "CONTINUE" else ""
            return bool(self.result)
        self._failures += 1
        self.result, self.why = "failed", o._trouble or plain_line(last.pause_reason)
        return self._failures > 1 and self.may_leave()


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
        self._unwritten: List[int] = []  # epics that could not be written out in this run
        self._guide_done = False  # so the planner looks for what comes next by itself
        self._nothing_since = -1  # how many stories were done when nothing was left to plan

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
        problem = self._problem()
        if problem:
            o.loop_failed = True
            self._tell(f"No story was begun: {problem}", "error")
            return []
        if draw_header and supports_color(o.out):
            pf = o.preflight()
            if pf.ok:
                o._draw_header(pf)
        pushes = o.config.auto_push
        o.config.auto_push = pushes and not self.by_pull  # a pull request gets the story once, when it is approved
        try:
            self._go_on()
        finally:
            o.config.auto_push = pushes
            o._story = None
            begun = self.book.of_branch(o.current_branch())
            if begun and begun["status"] == "doing":
                self._tell(f"The checkout stays on {begun['branch']}, because “{begun['title']}” is not finished", more=f"The next run goes on with it. `git switch {begun['base']}` goes back")
        return self._outcomes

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
            self._tell(f"Pull requests go to {place.path if place else ''} as {self._github.account}{', and Overseer merges them once they pass' if self._merges else ', and you merge them'}", about="push")
        return ""

    def _go_on(self) -> None:
        o, aside = self.o, 0
        while not self._asked_to_end():
            answers = self._answers()
            self._settle()
            self._seen = self.book.stamp(), answers  # before the reading: what the user does from now on is news
            data = self.book.read()
            stories = data["stories"]
            story = None if data["changes"] else self.book.next()
            if not (story and story["status"] == "doing"):
                wanted = self._to_write_out()
                if wanted and not (self._home() and self._write(wanted)):
                    return
            if story:
                result = self._build(story)
                if result == "stopped":
                    return
                if not o._goes_on():
                    break
                aside = aside + 1 if result == "aside" else 0
                if aside >= MAX_ASIDE:
                    aside = 0
                    if not self._rest(f"{MAX_ASIDE} stories in a row need you", "stories"):
                        break
                continue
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
            if planned == "none here":  # so the epic after it has its turn
                continue
            if planned == "nothing" and waiting and o._goes_on():
                if not self._rest(self._what_waits([], waiting), "stories"):
                    break
                continue
            if planned == "nothing" or not o._goes_on():
                break
        self._home()

    @staticmethod
    def _what_waits(ready: List[Story], waiting: List[Story]) -> str:
        said = [
            *([f"{plural(len(ready), 'pull request waits', 'pull requests wait')} for you to merge"] if ready else []),
            *([f"{plural(len(waiting), 'story needs', 'stories need')} you"] if waiting else []),
        ]
        return f"{' and '.join(said) or 'What is left needs you'}, and nothing else can go on"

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
            opened, answers = o.decisions.open_and_answered()
            for story in self.book.answered([str(item.get("id")) for item in opened], answers):
                self._tell(f"“{story['title']}” goes on with your answer", "ok")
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

    def _build(self, story: Story) -> str:
        """Returns done, ready (the user merges it), aside, or stopped."""
        o = self.o
        o._emit("")
        o._emit(format_rule(f"Story: {plain_line(story['title'])}", cols=o._cols(), color=supports_color(o.out)))
        self._tell(f"The story “{story['title']}” begins" if story["status"] == "todo" else f"The story “{story['title']}” goes on", about="story")
        story = self.book.update(story["id"], status="doing", began=story["began"] or time.time(), why="", base=story["base"] or self._base)
        o.live.tell(story=story["id"], goal=story["title"])
        try:
            if self.by_pull and not self._on_branch(story):
                return "stopped"
            o._remember_destinations()
            if not self.by_pull and not self._home():
                return "stopped"
            turns = StoryTurns(o, self.book, story["id"], may_leave=self._may_leave)
            failed: Optional[Check] = None
            o._goes_into = f"refs/remotes/{self._remote}/{self._base}" if self.by_pull else ""
            result, both, fixes = "", [], 0
            while True:
                opened = set(map(_question_digest, o.decisions.load_items()))
                story = self._read(story["id"])
                if self.by_pull and (result == "conflicts" or not story["built"]):
                    both = self._bring_in(story)
                    turns.extra = conflict_with(self._base, both) if both else turns.extra
                if not (story["built"] and story["built"] == o.head_sha() and not o._dirty_agent_paths() and not turns.extra):
                    self.book.update(story["id"], built="", stage="")
                    o._story = turns
                    try:
                        self._outcomes = o._run_rounds(turns.goal(), draw_header=False, **self._options)
                        while turns.result in ("asks", "failed") and self._answered_meanwhile(story, turns, opened):
                            self._outcomes = o._run_rounds(turns.goal(), draw_header=False, **self._options)
                    finally:
                        o._story = None
                    if turns.result in ("asks", "failed") and self._may_leave():
                        asked = self._asked(story, turns, opened)
                        return "aside" if self._set_aside(story, turns.why, asked) else "stopped"
                    if turns.result != "built":
                        return "stopped"
                    if turns.extra and o.head_sha() == story["built"]:
                        return "aside" if self._set_aside(story, f"CI does not pass ({failed.name if failed else ''}), and the agent found nothing to fix", []) else "stopped"
                    left = self._still_marked(both)
                    if left:
                        return "aside" if self._set_aside(story, f"It still has conflicts with {self._base} in {listed(left)}", []) else "stopped"
                    story = self.book.update(story["id"], built=o.head_sha())
                    self.book.opened_by(story["id"], [found for found in map(_question_digest, self._open()) if found not in opened])
                result, failed, turns.extra = "comments", None, ""
                if not turns.comments.waiting():
                    if not self.by_pull:
                        return self._finish(story, None)
                    result, failed = self._deliver(story, turns.comments)
                if result == "comments":
                    if self._asked_to_end():
                        return "stopped"
                    self._tell(f"You commented on “{story['title']}”, so an agent reads that first", about="story")
                    self.book.update(story["id"], built="", stage="")
                    continue
                if failed is None and result != "conflicts":
                    return result
                if fixes == MAX_CI_FIXES:
                    break
                fixes += 1
                if failed is None:
                    self._tell(f"The pull request has a conflict with {self._base}. It goes back to an agent", "warn", about="back")
                    continue
                log = self._github.log_of(failed) if self._github else ""
                pull = self._read(story["id"])["pr"] or {"url": ""}
                turns.extra = ci_problem(failed.name, log, pull["url"])
                self._tell(f"CI does not pass: {failed.name}. It goes back to an agent", "warn", about="back")
            why = f"It still has conflicts with {self._base}" if failed is None else "CI still fails"
            return "aside" if self._set_aside(story, f"{why} after {plural(MAX_CI_FIXES, 'fix', 'fixes')}", []) else "stopped"
        finally:
            o._goes_into = ""
            o.live.tell(story=None)

    def _bring_in(self, story: Story) -> List[str]:
        """A branch that waited gets what was merged since, or its pull request would have a conflict. Returns the files
        that both changed in the same place: they are committed as git leaves them, for an agent to bring together."""
        o, there = self.o, f"refs/remotes/{self._remote}/{self._base}"
        if o._dirty_agent_paths() or not self._fetch() or o._is_settled(there, o.head_sha()):
            return []
        said = f"Merge {self._base} into {story['branch']}"
        rc, _, err = o._git("merge", "--no-edit", "-m", said, there)
        both: List[str] = []
        if rc != 0:
            both = [name for name in o._git("diff", "--name-only", "--diff-filter=U", "-z")[1].split("\0") if name]
            if not both or o._git("--literal-pathspecs", "add", "--", *both)[0] != 0 or o._git("commit", "--no-verify", "-m", f"{said}, with conflicts to resolve")[0] != 0:
                o._git("merge", "--abort")
                self._tell(f"{story['branch']} did not get what is new on {self._base}: {plain_line(err) or 'git did not merge it'}", "warn")
                return []
        self._moved()
        self._tell(f"{story['branch']} has what was merged into {self._base} since" + (f". Both changed {listed(both)}, so the agent brings that together first" if both else ""), "warn" if both else "info")
        return both

    def _still_marked(self, names: List[str]) -> List[str]:
        """Which of these files still have the markers of a conflict."""
        found = self.o._git("--literal-pathspecs", "grep", "-lzE", "^(<{7}|>{7}) ", "HEAD", "--", *names) if names else (1, "", "")
        return [name.partition(":")[2] for name in found[1].split("\0") if name] if found[0] == 0 else []

    def _read(self, number: int) -> Story:
        return next(s for s in self.book.read()["stories"] if s["id"] == number)

    def _may_leave(self) -> bool:
        """On its own branch, what is not finished waits there. Without one it would go into the next story."""
        return self.by_pull or not (self.o._dirty_agent_paths() or self.o._unapproved_commits(self.o.head_sha()))

    def _open(self) -> List[Dict[str, Any]]:
        return self.o.decisions.open_and_answered()[0]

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
            return (again or named_in(turns.why, item)) and not is_heard(book, pair)

        came = [pair for pair in self.o.decisions.open_and_answered()[1] if is_new(pair)]
        if came:
            self.book.hear(story["id"], came)
        if not came or self._asked(self._read(story["id"]), turns, opened):
            return False
        self._tell(f"“{story['title']}” goes on with your answer", "ok")
        return True

    def _set_aside(self, story: Story, why: str, asked: List[Dict[str, Any]]) -> bool:
        """`asked` are the decisions that it opened. Those that are only on its branch stay with the story."""
        o = self.o
        if self.by_pull and o._dirty_agent_paths():
            self.o._user_paths = o._user_edits(o._signatures(o._tree_status() or {}), in_doubt=True)
            saved = o._commit_tree(f"Suggested commit: WIP: {story['title']}", 0, color=supports_color(o.out))
            o._user_paths = None
            if not saved:
                return False
        if self.by_pull:
            self._keep(story["id"], asked)
        story = self.book.update(story["id"], status="waiting", why=why or "It could not be finished", decisions=[] if self.by_pull else [str(item.get("id")) for item in asked], questions=asked if self.by_pull else [], stage="")
        o.loop_failed = False
        self._tell(f"“{story['title']}” needs you: {why or 'it could not be finished'}", "warn", more="/stories shows what waits")
        if not self._home():
            return False
        if story["questions"]:
            self.book.found_at_home(story["id"], {_question_digest(item): str(item.get("id")) for item in self._open()})
        return True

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

    def _finish(self, story: Story, pull: Optional[Pull]) -> str:
        o = self.o
        if story["branch"]:
            tip = o._git("rev-parse", "--verify", "--quiet", f"refs/heads/{story['branch']}^{{commit}}")[1]
            if not self._home(update=True):
                self.book.update(story["id"], status="done", ended=time.time(), stage="", sha=pull.merged_as if pull else story["built"])
                return "stopped"
            if tip and tip == story["built"] and story["branch"].startswith(BRANCH_FOLDER):  # only what went into the pull request
                o._git("branch", "-D", story["branch"])
                if self._github and pull:
                    self._github.drop_branch(story["branch"])
        self.book.update(story["id"], status="done", ended=time.time(), stage="", why="", sha=(pull.merged_as if pull else "") or story["built"])
        data = self.book.read()
        epic = epic_of(data, story)
        mine = [s for s in data["stories"] if s["epic"] == story["epic"] and s["status"] in ("todo", "doing", "waiting", "ready", "done")]
        self._tell(f"“{story['title']}” is done." + (f" That makes {sum(s['status'] == 'done' for s in mine)} of {len(mine)} in “{epic['title']}”" if epic else ""), "ok", about="story")
        return "done"

    # --- Its branch and its pull request

    def _switch(self, *args: str) -> bool:
        rc, _, err = self.o._git("switch", *args)
        if rc != 0:
            self.o.loop_failed = True
            self._tell(f"The branch was not changed: {plain_line(err)}", "error", more="The run stops, and everything stays as it is")
            return False
        self._moved()
        return True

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
        o, there = self.o, f"refs/remotes/{self._remote}/{self._base}"
        if not self._fetch():
            return False
        head = o.head_sha()
        if o._is_settled(there, head) and not o._is_settled(head, there):
            ahead = o._git("rev-list", "--count", f"{there}..HEAD")[1]
            self._tell(f"{self._base} has {plural(int(ahead or 0), 'commit')} that {'is' if ahead == '1' else 'are'} not on {self._remote}, and every pull request would have {'it' if ahead == '1' else 'them'} too", "error", more=f"Push {self._base} first, or deliver the stories straight to it")
            o.loop_failed = True
            return False
        if not o._is_settled(there, head):
            rc, _, err = o._git("merge", "--ff-only", "--quiet", there)
            if rc != 0:
                self._tell(f"{self._base} does not follow {self._remote}/{self._base}: {plain_line(err)}", "error", more="Bring them together, and run it again")
                o.loop_failed = True
                return False
            o.store.set_agent_paths(o._dirty_agent_paths(), o.head_sha(), o.store.get_agent_signatures())
        return True

    def _on_branch(self, story: Story) -> bool:
        o = self.o
        if story["branch"] and o._git("rev-parse", "--verify", "--quiet", f"refs/heads/{story['branch']}^{{commit}}")[0] == 0:
            return o.current_branch() == story["branch"] or self._switch("--no-guess", story["branch"])
        if not self._home():
            return False
        while not self._catch_up():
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
        if not self._switch("--no-track", "-c", name):
            return False
        self.book.update(story["id"], branch=name, base=self._base)
        return True

    def _again_later(self, why: str) -> bool:
        """For what may work in a while, such as the network. Only a nonstop run waits for it."""
        if not self.o._goes_on():
            self.o.loop_failed = True
            return False
        self.o.loop_failed = False
        return self.o._wait_for_next_round(REST_SECONDS, why, "network")

    def _deliver(self, story: Story, comments: Comments) -> Tuple[str, Optional[Check]]:
        """Pushes the story, opens its pull request, waits for CI, and merges it or leaves that to the user. With
        the check that failed, when an agent has to fix it. It ends early when the user comments on the story."""
        o, sha, branch = self.o, story["built"], story["branch"]
        if o._is_settled(sha, f"refs/remotes/{self._remote}/{self._base}"):
            self._tell(f"“{story['title']}” needed no change")
            return self._finish(story, None), None
        while not o._push(sha, branch, color=supports_color(o.out)):
            if not self._again_later("The push did not get through"):
                return "stopped", None
        o.loop_failed = False
        if self._github is None:
            link = link_in(o._push_said)
            self.book.update(story["id"], status="ready", stage="merge", pr={"number": 0, "url": link})
            self._tell(f"“{story['title']}” is ready for you: {link or f'open a pull request for {branch}'}", "ok", about="push")
            return ("ready" if self._home() else "stopped"), None
        while True:
            try:
                pull = self._github.open(branch=branch, base=self._base, title=story["title"], body=self._body(story))
                break
            except ForgeError as exc:
                self._tell(str(exc), "error")
                if not self._again_later("GitHub did not take the pull request"):
                    return "stopped", None
        if not story["pr"]:
            self._tell(f"Pull request {pull.number} is open: {pull.url}", "ok", about="push")
        story = self.book.update(story["id"], pr={"number": pull.number, "url": pull.url}, stage="ci")
        verdict, seen, check = self._watch_ci(pull, sha, comments)
        if verdict in ("stopped", "failed", "conflicts", "comments"):
            return "stopped" if verdict == "failed" else verdict, check
        if verdict == "aside":
            return ("aside" if self._set_aside(story, str(seen), []) else "stopped"), None
        if isinstance(seen, Pull) and seen.state == "MERGED":
            return self._finish(story, seen), None
        if isinstance(seen, Pull) and seen.state == "CLOSED":
            self.book.update(story["id"], status="dropped", ended=time.time(), stage="")
            self._tell(f"“{story['title']}” is out of the list, because its pull request was closed")
            return ("done" if self._home() else "stopped"), None
        if comments.waiting():
            return "comments", None
        why = ""
        if self._merges:
            self.book.update(story["id"], stage="merge")
            try:
                self._github.merge(pull.number, sha)
                merged = self._github.look(pull.number)
                if merged.state == "MERGED":
                    self._tell(f"Pull request {pull.number} is merged", "ok", about="push")
                    return self._finish(story, merged), None
                why = "GitHub merges it when its own rules are met"
            except ForgeError as exc:
                why = str(exc)
        self.book.update(story["id"], status="ready", stage="merge", why=why)
        self._tell(f"Pull request {pull.number} passed and waits for you to merge it{f': {why}' if why else ''}", "warn" if why else "ok", more=pull.url)
        return ("ready" if self._home() else "stopped"), None

    def _body(self, story: Story) -> str:
        who = [f"Built by {listed([name_of(n) for n in story['built_by']])}" if story["built_by"] else "", f"reviewed by {listed([name_of(n) for n in story['reviewed_by']])}" if story["reviewed_by"] else ""]
        checks = self.o.config.verify_command.strip() if self.o.config.run_verify else ""
        lines = [
            "\n\n".join(filter(None, (story["about"], tasks_of(story, "Added later:"), when_done(story, "Done when")))) or story["title"],
            "",
            f"- {', '.join(filter(None, who))}" if any(who) else "",
            f"- `{checks}` passed before this was opened" if checks else "",
        ]
        return "\n".join(line for n, line in enumerate(lines) if line or n == 1).strip() + "\n"

    def _has_ci(self) -> bool:
        """GitHub runs the workflows of the pull request merged into its base, and the base may have got them after the
        story began."""
        if has_workflows(self.o.repo_root):
            return True
        there = f"refs/remotes/{self._remote}/{self._base}"
        folder = ":(glob).github/workflows/*"
        return self._fetch() and self.o._git("grep", "-qwE", "pull_request(_target)?", there, "--", f"{folder}.yml", f"{folder}.yaml")[0] == 0

    def _watch_ci(self, pull: Pull, sha: str, comments: Comments) -> Tuple[str, Any, Optional[Check]]:
        """Waits until CI has judged that commit: passed, failed with the check, aside with the reason, or stopped. A comment
        of the user ends it, because the commit may not be the last one then."""
        assert self._github is not None
        o, github, began = self.o, self._github, time.monotonic()
        has_ci = self._has_ci()
        starts = CI_STARTS_SECONDS if has_ci else NO_CI_SECONDS
        state: Dict[str, Any] = {"seen": None, "at": None, "errors": 0, "done": ""}

        def judged() -> bool:
            if comments.waiting():
                state["done"] = "comments"
                return True
            if state["at"] is not None and time.monotonic() - state["at"] < CI_LOOK_SECONDS:
                return False
            state["at"] = time.monotonic()
            try:
                seen = github.look(pull.number)
            except ForgeError as exc:
                state["errors"] += 1
                state["done"] = f"!{exc}" if state["errors"] >= 15 else ""
                return bool(state["done"])
            state.update(seen=seen, errors=0)
            if seen.state != "OPEN":
                state["done"] = "gone"
            elif seen.head and seen.head != sha:
                state["done"] = "" if time.monotonic() - began < 60 else "!Somebody pushed to its branch since it was approved"
            elif seen.conflicts:
                state["done"] = "conflicts"
            elif seen.checks:
                state["done"] = "" if any(c.state == "running" for c in seen.checks) else "judged"
            elif time.monotonic() - began >= starts:
                state["done"] = "none"
            running = [c.name for c in seen.checks if c.state == "running"]
            o.live.tell(detail=f"{len(seen.checks) - len(running)} of {plural(len(seen.checks), 'check')} finished" if seen.checks else "")
            return bool(state["done"])

        o.live.tell(command="")
        news = f"Waiting for CI on pull request {pull.number}"
        on_time = o._wait_for_next_round(CI_LIMIT_SECONDS, news, "ci", news, helped=judged, goes_on=lambda: not self._asked_to_end(), phase="ci")
        seen, done = state["seen"], state["done"]
        if not on_time:
            return "stopped", None, None
        if not done:
            return "aside", f"CI did not finish in {span(CI_LIMIT_SECONDS)}", None
        if done.startswith("!"):
            return "aside", done[1:], None
        if done == "gone":
            return "passed", seen, None
        if done in ("conflicts", "comments"):
            return done, seen, None
        if done == "none":
            if has_ci and self._merges:
                return "aside", f"CI did not start on pull request {pull.number}, and nothing is merged without it", None
            self._tell("This repository has no CI for pull requests, so the checks and the review here are what counts")
            return "passed", seen, None
        failed = next((c for c in seen.checks if c.state == "failed"), None)
        if failed:
            why = github.not_started(failed)
            if why:
                return "aside", f"GitHub did not run CI ({failed.name}): {why}", None
            return "failed", seen, failed
        stopped = next((c for c in seen.checks if c.state == "stopped"), None)
        if stopped:
            return "aside", f"CI was stopped before it ended: {stopped.name}", None
        self._tell("CI passed", "ok", about="checks")
        return "passed", seen, None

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
                with o._listening():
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
        """Returns planned, nothing, stopped, or `none here` when the epic turned out to have nothing to build."""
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
        while True:
            data = self.book.read()
            epic, names = to_divide(data), names_epic(data)
            what = f"“{epic['title']}” is divided into stories" if epic else "The next epic is planned"
            if what != told:
                self._tell(what, about="epic")
            told = what
            with o._listening():
                outcome = o.ask(plan_request(data, guide=guide, changes=data["changes"], problem=problem), role="plan", record_user_turn=False, gate_turn="plan")
            if self._asked_to_end():
                return "stopped"
            if outcome.nobody and o._goes_on():
                if not o._wait_for_quota():
                    return "stopped"
                continue
            if not outcome.ok or outcome.status != "DONE":
                o.loop_failed = True
                self._outcomes = [outcome]
                self._tell(f"The epic was not divided into stories: {outcome.pause_reason or outcome.status}", "error")
                return "stopped"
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
                    o.loop_failed = True
                    self._outcomes = [outcome]
                    self._tell(f"The plan could not be used: {problem}", "error")
                    return "stopped"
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
