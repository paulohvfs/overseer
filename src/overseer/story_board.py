"""The stories and the epics in the terminal: how `/stories` and `overseer stories` show them, and what the user can do with them there."""

from __future__ import annotations

import re
import time
from typing import Any, Collection, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from .comments import HANDED, LOOK, REVIEW, WAITS, Comment, how_many
from .elsewhere import ALL, HERE, SHELLS, Unreachable, add_computer, computer_named, computers, drop_computer, leave_alone, this_computer
from .stories import AGENTS, CHECKERS, DELIVERIES, GUIDE, MERGERS, USER, StoryBook, StoryRefused, asks_of, comments_of, epic_page, stories_of, view
from .ui import APP_SLUG, BOLD, DIM, FG_CYAN, FG_GRAY, FG_GREEN, FG_RED, FG_WHITE, FG_YELLOW, fit, fold, format_notice, in_gray, pad, plain_line, provider_color, style, visible_len
from .words import clock, listed, name_of, plural

TITLE_COLUMNS = 46
# The columns of the board in the panel. In the terminal what needs the user comes first, and what is done last.
COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("hold", "On hold", "needs you"),
    ("working", "Working", ""),
    ("todo", "To do", ""),
    ("planned", "Planned", "waits for another story"),
    ("backlog", "Backlog", "for later"),
    ("done", "Done", ""),
)
# What each command takes after it, and what it does. `start` and `nonstop` begin a run, so they are not for the shell.
FORMS: Tuple[Tuple[str, str], ...] = (
    ("", "show them: what needs you, what is being built, and what comes next"),
    ("<number>", "read one: what it is about, when it is done, and what came of it"),
    ("start", "build the next story, or divide the next epic when none is left"),
    ("nonstop", "build one after the other, epic after epic"),
    ("add <story>", "put a story of yours before those that the agents planned"),
    ("approve", "accept the plan that waits for you"),
    ("change <what>", "have the plan made again, with what you want changed"),
    ("reply <number> [answer]", "answer a story that waits for you, or have it tried again"),
    ("comment <number> <text>", "say something about a story. An agent reads it before the story is delivered"),
    ("remove <number>", "take a story or an idea out"),
    ("merged <number>", "say that you merged a branch that Overseer cannot look at"),
    ("ideas", "show what the agents noticed on the way"),
    ("take <number> [story]", "add an idea to the story it belongs to, or to the one you say. With 0 it is a story of its own"),
    ("epics", "show the epics in their order, and how far each one is"),
    ("epic <number>", "read one, with its stories"),
    ("epic add <title>", "add one of yours. An agent divides it into stories when its turn comes"),
    ("epic write <number>", "have an agent write out all that it brings, or every one that is only a summary with `all`"),
    ("epic up <number>", "have it built earlier, or later with `epic down`"),
    ("epic remove <number>", "take one out, with the stories in it"),
    ("move <number> <epic>", "put a story into another epic, or into none with 0"),
    ("deliver <main|pr>", "send each story straight to the branch, or as a pull request"),
    ("merge <you|overseer>", "say who merges the pull requests that pass"),
    ("checks <here|copy|ci>", "run the checks in the project while the agents wait, in a copy while they go on, or only in CI"),
    ("agents <1|2|3>", "say how many build at the same time, each a story of its own. Overseer puts them together and merges them"),
    ("computer <name|here|all>", "have the checks in a copy run on another computer of yours, here again, or on all of them, one story on each. Also while they run"),
    ("computer add <name> <address>", "add one, by what you type after `ssh`. `computer remove <name>` takes it out"),
    ("computer hours <name> <08:00-20:00|off>", "leave it alone in these hours, Monday to Friday, because you need it for something else"),
)


class Doing(NamedTuple):
    """The story that a run builds now, as `live.json` tells it."""

    story: Optional[int]
    stages: List[str]
    stage: str  # one of them, or ""
    provider: str
    ahead: Sequence[Mapping[str, Any]] = ()  # the stories that CI has meanwhile, in the order in which they are merged
    in_order: bool = False  # Overseer merges them
    copies: Mapping[int, str] = {}  # what the checks of a story are at that run in a copy of the project meanwhile
    on: Mapping[int, str] = {}  # and the other computer that has them
    others: Mapping[int, Tuple[str, str]] = {}  # the stage and the agent of those that other agents build at the same time

    def of(self, number: int) -> Optional["Doing"]:
        """What is told of a story that somebody works on now."""
        if number in self.others:
            stage, provider = self.others[number]
            return self._replace(story=number, stage=stage, provider=provider)
        return self if self.story == number else None


def doing_now(live: Mapping[str, Any], book: Mapping[str, Any], *, checks: bool, review: bool, push: bool, hands: Sequence[Mapping[str, Any]] = ()) -> Doing:
    """`hands` is what the agents tell that build next to each other."""
    by_pull, in_copy = book["deliver"] == "pr", live.get("place") == "copy"
    wanted = (("Write", True), ("Check", checks and not in_copy), ("Review", review), ("Check", checks and in_copy), ("Push", push and not by_pull), ("CI", by_pull and live.get("ci") is not False), ("Merge", by_pull))

    def at(told: Mapping[str, Any]) -> Tuple[str, str]:
        phase, role = told.get("phase"), str(told.get("role") or "")
        return {"verify": "Check", "ci": "CI"}.get(str(phase), ("Review" if "review" in role or role == "mediate" else "Write") if phase == "turn" else ""), str(told.get("provider") or "") if phase == "turn" else ""

    stage, provider = at(live)
    number = live.get("story")
    if not stage and any(s["id"] == number and s["stage"] == "merge" for s in book["stories"]):
        stage = "Merge"
    return Doing(number if type(number) is int else None, [name for name, on in wanted if on], stage, provider, tuple(one for one in live.get("ahead") or () if isinstance(one, dict)), book["merge"] == "overseer", *({one["story"]: str(one.get(name) or "") for one in live.get("copies") or () if isinstance(one, dict) and "story" in one} for name in ("state", "on")), {hand["story"]: at(hand) for hand in hands})


def story_rows(told: Mapping[str, Any], *, opened: Collection[str], now: float, cols: int, doing: Optional[Doing] = None, shell: bool = False, color: bool = True) -> List[str]:
    """`told` is what `stories.view` makes of them, and `opened` has the decisions without an answer."""
    command = f"{APP_SLUG} stories" if shell else "/stories"
    soft = in_gray(color)

    def bold(text: str, tone: str = FG_WHITE) -> str:
        return style(text, BOLD, tone, enabled=color)

    epics = {epic["id"]: epic for epic in told["epics"]}
    epic = epics.get(told["epic"])
    of, count = (named(epic), epic) if epic else ("", told)
    rows = fold(f"  {bold('Stories')}   {soft(' · '.join(filter(None, (of, '{} of {} done'.format(count['done'], count['total']) if count['total'] else ''))) or 'none yet')}", cols - 1, hang=2)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for story in told["stories"]:
        groups.setdefault(story["column"], []).append(story)
    digits = max((len(story_id(s)) for s in told["stories"]), default=1)
    under = " " * (digits + 6)

    def line(sign: str, story: Mapping[str, Any], title: str, tail: str, wide: int) -> List[str]:
        return _line(f"{sign} {soft(story_id(story).rjust(digits))}", title, tail, wide, len(under), cols)

    def elsewhere(story: Mapping[str, Any]) -> str:
        epic = "" if story["epic"] == told["epic"] or not epics else f"epic {epics[story['epic']]['number']}" if story["epic"] else "no epic"
        return ", ".join(filter(None, (epic, plural(story["comments"], "comment") if story.get("comments") else "")))

    for column, name, means in COLUMNS:
        group = sorted(groups.get(column) or [], key=lambda story: not story["next"])
        wide = min(TITLE_COLUMNS, max((visible_len(plain_line(s["title"])) for s in group), default=0))
        rows += ["", f"  {bold(name)} {soft(' · '.join(filter(None, (str(len(group)), means))))}"] if group else []
        for story in group:
            title, pull = plain_line(story["title"]), story["pr"]
            number = f"pull request {pull['number']}" if pull and pull["number"] else ""
            if story["status"] == "waiting":
                decided = opened and not set(opened).isdisjoint(story["decisions"])
                asks = asked_by(story)
                rows += line(bold("!", FG_YELLOW), story, bold(title, FG_YELLOW), plain_line(asks["title"]) + soft(f"  {elsewhere(story)}" if elsewhere(story) else ""), wide)
                rows += option_rows(asks, under, cols=cols, color=color)
                answer = f"<{', '.join(plain_line(option['id']) for option in asks['options'])}, or in words>" if asks["options"] else "<answer>"
                rows += fold(f"{under}{soft((f'{APP_SLUG} decisions' if shell else '/decisions') if decided else f'{command} reply {story_id(story)} {answer}')}", cols - 1)
            elif story["status"] == "ready":
                why = f"{plain_line(story['why'])}. " if story["why"] else ""
                rows += line(bold("!", FG_YELLOW), story, bold(title, FG_YELLOW), f"{why}{number.capitalize() or 'Its branch'} waits for you to merge it", wide)
                rows += fold(f"{under}{soft(plain_line(pull['url']) if pull and pull['url'] else plain_line(story['branch']))}", cols - 1)
                if not number:
                    rows += fold(f"{under}{soft(f'{command} merged {story_id(story)}, once it is')}", cols - 1)
            elif story["with"]:
                rows += line(style("◈", FG_CYAN, enabled=color), story, bold(title), soft(", ".join(filter(None, (f"goes with “{plain_line(story['with']['title'])}”", elsewhere(story))))), wide)
            elif column == "working":
                here = doing.of(story["id"]) if doing else None
                rows += line(style("◈", provider_color(here.provider) if here and here.provider else FG_CYAN, enabled=color), story, bold(title), soft(", ".join(filter(None, (number, elsewhere(story))))), wide)
                in_ci = _in_ci(doing, story["id"]) if doing else ""
                if doing and in_ci:
                    stage = "Merge" if story["stage"] == "merge" or "CI" not in doing.stages else "CI"
                    rows += [f"{under}{_path(doing._replace(stage=stage if number else 'Check', provider=''), story['id'], color=color)}", *fold(f"{under}{soft(in_ci)}", cols - 1)]
                elif doing and story["stage"] == "later":
                    rows += fold(f"{under}{soft('It is built, and waits for its turn' + (' in CI' if 'CI' in doing.stages else ''))}", cols - 1)
                else:
                    rows += [f"{under}{_path(here, story['id'], color=color)}"] if here else [f"{under}{soft('It is not finished. The next run goes on with it')}"]
            elif column != "done":
                held = f"after {listed([plain_line(name) for name in story['after']])}" if story["after"] else ""
                rows += line(soft("○"), story, style(title, FG_WHITE, enabled=color), soft(", ".join(filter(None, ("next" if story["next"] else held, elsewhere(story))))), wide)
            else:
                when_ = f"{number} · merged {clock(story['ended'], now)}" if number else f"{story['sha'][:7] + ' · ' if story['sha'] else ''}done {clock(story['ended'], now)}"
                rows += line(style("✓", FG_GREEN, enabled=color), story, style(title, FG_WHITE, enabled=color), soft(", ".join(filter(None, (when_, elsewhere(story))))), wide)
    if told["proposed"]:
        rows += ["", *plan_rows(told, cols=cols, command=command, color=color)]
    if told["ideas"]:
        rows += ["", *fold(f"  {soft('{} from the agents: {} ideas'.format(plural(len(told['ideas']), 'idea'), command))}", cols - 1)]
    if not (told["stories"] or told["proposed"]):
        start = f"{APP_SLUG} continue --stories" if shell else "/stories start"
        rows += ["", *fold(f"  {soft(f'{start} divides the next epic and shows you the stories. {command} add puts one of yours in')}", cols - 1)]
    coming = next((epic for epic in told["epics"] if epic["state"] == "later"), None)
    if coming and not told["proposed"]:
        rows += ["", *fold(f"  {soft(f'Then comes {named(coming)}   {command} epics')}", cols - 1)]
    return [fit(row, cols) for row in rows]


def _line(begin: str, title: str, tail: str, wide: int, hang: int, cols: int) -> List[str]:
    """One row, or the tail under the title where the two do not fit next to each other."""
    whole = f"  {begin}  {pad(title, wide) if tail else title}{'   ' + tail if tail else ''}"
    return [whole] if visible_len(whole) < cols else [*fold(f"  {begin}  {title}", cols - 1, hang=hang - 2), *(fold(f"{' ' * hang}{tail}", cols - 1) if tail else [])]


def far(epic: Mapping[str, Any]) -> str:
    """How far an epic is, in a few words."""
    count = f"{epic['done']} of {epic['total']} done" if epic["total"] and epic["state"] != "later" else plural(epic["total"], "story", "stories") + " so far" if epic["total"] else ""
    needs = f"{epic['needs']} {'needs' if epic['needs'] == 1 else 'need'} you" if epic["needs"] else ""
    return ", ".join(filter(None, (count, needs, "more to come" if epic["more"] else "", f"{plural(epic['ideas'], 'idea')} to add or dismiss" if epic["ideas"] else "")))


def epic_rows(told: Mapping[str, Any], *, cols: int, shell: bool, color: bool) -> List[str]:
    command = f"{APP_SLUG} stories" if shell else "/stories"
    epics = told["epics"]
    soft = in_gray(color)

    rows = [f"  {style('Epics', BOLD, FG_WHITE, enabled=color)}   {soft('{} of {} done'.format(sum(e['state'] == 'done' for e in epics), len(epics)) if epics else 'none yet')}"]
    wide, digits = min(TITLE_COLUMNS, max((visible_len(plain_line(e["title"])) for e in epics), default=0)), len(str(len(epics)))
    first = next((e for e in epics if e["state"] == "later"), None)
    rows += [""] if epics else []
    for epic in epics:
        sign = {"done": style("✓", FG_GREEN, enabled=color), "now": style("◈", FG_CYAN, enabled=color), "open": style("!", BOLD, FG_YELLOW, enabled=color), "later": soft("○")}[epic["state"]]
        title = style(plain_line(epic["title"]), *((BOLD,) if epic["state"] == "now" else ()), FG_WHITE, enabled=color)
        tail = ", ".join(filter(None, ("next" if epic is first else "", far(epic), "yours" if epic["by"] == USER and epic["state"] == "later" else "", _writing(epic))))
        rows += _line(f"{sign} {soft(str(epic['number']).rjust(digits))}", title, soft(tail) if tail else "", wide, digits + 6, cols)
    says = f"{command} epic <number> reads one, {command} epic add <title> adds one of yours" if epics else f"The phases of the guide become epics with the first plan. {command} epic add <title> adds one of yours"
    return [fit(row, cols) for row in (*rows, "", *fold(f"  {soft(says)}", cols - 1))]


def _writing(epic: Mapping[str, Any]) -> str:
    """What an agent still has to say about an epic that is not built yet."""
    return "being written out" if epic["writing"] else "will be written out" if epic["write"] else "only a summary" if epic["bare"] and epic["state"] == "later" else ""


def one_epic(told: Mapping[str, Any], number: int, page: Mapping[str, Any], *, cols: int, color: bool) -> List[str]:
    """What an epic says, how much of it is true already, and its stories. `number` is its place in the list, and `page`
    is what `epic_page` gives."""
    epic, stories = told["epics"][number - 1], page["stories"]
    by = "yours" if epic["by"] == USER else "from the guide" if epic["by"] == GUIDE else f"proposed by {name_of(epic['by'])}"
    state = {"done": "done", "now": "being built now", "open": "waits for you", "later": "still to come"}[epic["state"]]
    rows = fold(f"  {style(named(epic), BOLD, FG_WHITE, enabled=color)}   {style(' · '.join(filter(None, (state, far(epic), by, _writing(epic)))), FG_GRAY, enabled=color)}", cols - 1, hang=2)
    rows += ["", *fold(f"  {plain_line(epic['goal'])}", cols - 1)] if epic["goal"] else []
    rows += ["", *(row for line in epic["about"].splitlines() for row in (fold("  " + _markdown(line, color=color), cols - 1) if line.strip() else [""]))] if epic["about"] else []
    rows += _checks([(one["text"], one["met"]) for one in page["criteria"]], cols=cols, color=color)
    digits = max((len(story_id(s)) for s in stories), default=1)
    rows += ["", f"  {style('Stories', BOLD, enabled=color)}"] if stories else []
    for story in stories:
        sign = {"done": style("✓", FG_GREEN, enabled=color), "doing": style("◈", FG_CYAN, enabled=color), "todo": style("○", FG_GRAY, enabled=color)}.get(story["status"], style("!", BOLD, FG_YELLOW, enabled=color))
        rows += _line(f"{sign} {style(story_id(story).rjust(digits), FG_GRAY, enabled=color)}", style(plain_line(story["title"]), FG_WHITE, enabled=color), "", 0, digits + 6, cols)
    if epic["state"] == "later":
        rows += ["", *fold(f"  {style('An agent divides it into stories when its turn comes', FG_GRAY, enabled=color)}", cols - 1)]
    return rows


def _checks(lines: Sequence[Tuple[str, bool]], *, cols: int, color: bool) -> List[str]:
    """What has to be true in the end, each with whether it is."""
    signs = {True: style("✓", FG_GREEN, enabled=color), False: style("○", FG_GRAY, enabled=color)}
    return ["", f"  {style('Done when', BOLD, enabled=color)}", *(row for line, met in lines for row in fold(f"  {signs[met]} {plain_line(line)}", cols - 1, hang=2))] if lines else []


def named(epic: Mapping[str, Any]) -> str:
    return f"Epic {epic['number']}: {plain_line(epic['title'])}"


def story_id(story: Mapping[str, Any]) -> str:
    return str(story["id"])


def _path(doing: Doing, number: int, *, color: bool) -> str:
    """The way of a story, with who is at it now. The checks in a copy run at the same time as its review."""
    who, check = name_of(doing.provider), doing.copies.get(number, "")
    says = {"Write": f"{who} writes" if who else "Write", "Check": "Checks run", "Review": f"{who} reviews" if who else "Review", "CI": "CI runs", "Merge": "Merging"}
    at = doing.stages.index(doing.stage) if doing.stage in doing.stages else -1
    shown = [style(name, FG_GREEN, enabled=color) if n < at else style(says.get(name, name), BOLD, FG_WHITE, enabled=color) if n == at else style(name, FG_GRAY, enabled=color) for n, name in enumerate(doing.stages)]
    if check and doing.stage in ("Review", "Check") and "Check" in doing.stages:
        word, tones = {"running": (f"Checks run on {plain_line(doing.on[number])}" if doing.on.get(number) else "Checks run", (BOLD, FG_WHITE)), "passed": ("Check", (FG_GREEN,)), "failed": ("Checks failed", (BOLD, FG_RED))}.get(check, ("Checks wait", (FG_WHITE,)))
        shown[doing.stages.index("Check")] = style(word, *tones, enabled=color)
    return style(" ─ ", FG_GRAY, enabled=color).join(shown)


def _in_ci(doing: Doing, number: int) -> str:
    """How far a story is that CI has while another one is built, or "" when it has not."""
    at = next((n for n, one in enumerate(doing.ahead) if one.get("story") == number), -1)
    if at < 0:
        return ""
    one, before = doing.ahead[at], doing.ahead[at - 1] if at else None
    if one.get("back"):
        again = "It goes to CI again" if "CI" in doing.stages else "Its checks run again"
        return f"{plain_line(one['back'])}. {again if one.get('agent') is False else 'An agent goes back to it'} after the story that is built now"
    if not one.get("pull"):
        return {"running": f"Its checks run on {plain_line(doing.on[number])}" if doing.on.get(number) else "Its checks run in a copy of the project", "passed": "Its checks passed, and its pull request opens next", "failed": "Its checks failed", "stopped": "Its checks begin again once the story under it is fixed"}.get(doing.copies.get(number, ""), "Its checks wait for their turn")
    if "CI" not in doing.stages:
        return f"It is merged after pull request {before['pull']}" if before and before.get("pull") else "It is about to be merged"
    if one.get("silent"):
        return "GitHub does not answer. It is asked again every few minutes"
    waits = f", and pull request {doing.ahead[at - 1]['pull']} goes first" if at and doing.in_order and one["of"] == one["done"] else ""
    if one.get("of"):
        return f"{one['done']} of {plural(one['of'], 'check')} finished{waits}"
    return f"CI begins once pull request {doing.ahead[at - 1]['pull']} is merged" if at and one.get("waits") else "CI is about to begin"


def asked_by(story: Mapping[str, Any]) -> Mapping[str, Any]:
    """What a story asks now: the first decision that is only on its branch, or else its own question."""
    return story["questions"][0] if story.get("questions") else {**story, "title": story.get("asks") or story["why"], "context": "", "media": False}


def option_rows(asks: Mapping[str, Any], under: str, *, cols: int, color: bool) -> List[str]:
    """The answers that a question offers, and where to see what it is about."""
    rows: List[str] = []
    wide = max((visible_len(plain_line(option["id"])) for option in asks["options"]), default=0)
    for option in asks["options"]:
        best = option["id"] == asks["recommended"]
        text = plain_line(option["text"]) + (" (recommended)" if best and not color else "")
        rows += fold(f"{under}{style(pad(plain_line(option['id']), wide), BOLD, enabled=color)}  {style(text, FG_GREEN if best else FG_WHITE, enabled=color)}", cols - 1, hang=wide + 2)
    if asks.get("media"):
        rows += fold(f"{under}{style(f'It has pictures, clips or sounds. See them in the panel: {APP_SLUG} panel', FG_GRAY, enabled=color)}", cols - 1)
    return rows


def plan_rows(told: Mapping[str, Any], *, cols: int, command: str, color: bool) -> List[str]:
    """A plan that waits until the user has read it."""
    proposed = told["proposed"]
    by = f"{'proposed' if told['is_new'] else 'planned'} by {name_of(told['planned_by'])}{'' if told['is_new'] or not told['source'] else ' from ' + plain_line(told['source'])}"
    rows = fold(f"  {style(plural(len(proposed), 'story', 'stories') + ' to approve', BOLD, FG_YELLOW, enabled=color)}   {style(by, FG_GRAY, enabled=color)}", cols - 1, hang=2)
    wide = max(len(story_id(s)) for s in proposed)
    under = " " * (wide + 4)
    for story in proposed:
        rows += ["", *fold(f"  {style(story_id(story).rjust(wide), FG_GRAY, enabled=color)}  {style(plain_line(story['title']), BOLD, FG_WHITE, enabled=color)}", cols - 1, hang=wide + 2)]
        lines = story["done_when"].splitlines()
        rows += fold(f"{under}{style(f'Done when {plain_line(lines[0])}' if len(lines) == 1 else plural(len(lines), 'thing') + ' to be true when it is done', FG_GRAY, enabled=color)}", cols - 1)
        if story["after"]:
            rows += [f"{under}{style('After ' + listed([story_id(proposed[n - 1]) for n in story['after']], limit=12), FG_GRAY, enabled=color)}"]
        if story["asks"]:
            rows += fold(f"{under}{style('! Needs you: ' + plain_line(story['asks']), FG_YELLOW, enabled=color)}", cols - 1)
    if told["changes"]:
        return [*rows, "", *fold(f"  {style('Your changes go to the planner: ' + plain_line(told['changes']), FG_GRAY, enabled=color)}", cols - 1)]
    return [*rows, "", *fold(f"  {style(f'{command} approve accepts them, {command} change <what> has them planned again, {command} <number> shows all of one', FG_GRAY, enabled=color)}", cols - 1)]


LOOKED = {
    "go_on": "looked at why it kept coming back, and said how to go on",
    "other_builder": "looked at why it kept coming back, and has another agent go on",
    "take_out": "looked at why it kept coming back, and took out what was there before",
    "ask": "looked at why it kept coming back, and asks you",
}


def comment_rows(story: Mapping[str, Any], comments: Sequence[Comment], *, cols: int, color: bool) -> List[str]:
    """What was said about a story, the first thing first."""
    if not comments:
        return []
    now = time.time()
    soft = in_gray(color)

    def said(text: str, indent: str = "    ") -> List[str]:
        return [row for line in text.splitlines() for row in (fold(indent + _markdown(line, color=color), cols - 1) if line.strip() else [""])]

    rows = ["", f"  {style('Comments', BOLD, enabled=color)} {soft(str(how_many({'comments': comments})))}"]
    for one in comments:
        mine = one["by"] == USER
        what = "reviewed it and sent it back" if one["kind"] == REVIEW else LOOKED.get(one["choice"], "looked at why it kept coming back") if one["kind"] == LOOK else f"left this while it built “{plain_line(one['from']['title'])}”" if one["from"] else ""
        who = style("You" if mine else name_of(one["by"]), BOLD, FG_WHITE if mine else provider_color(one["by"]), enabled=color)
        rows += ["", *fold(f"  {who} {soft(' · '.join(filter(None, (what, clock(one['at'], now)))))}", cols - 1, hang=2), *said(one["text"])]
        rows += [row for text in (one["how"], *(f"Now an idea of its own: {title}" for title in one["later"])) if text for row in ("", *said(text))]
        for n, found in enumerate(one["found"], 1):
            rows += fold(f"    {n}. {plain_line(found['text'])}", cols - 1, hang=3)
            if found["did"]:
                fixed = found["did"] == "fixed"
                rows += fold(f"       {style('✓' if fixed else '–', FG_GREEN if fixed else FG_GRAY, enabled=color)} {'Fixed' if fixed else 'Not changed'}. {soft(plain_line(found['said']))}", cols - 1, hang=2)
        if one["reply"]:
            answered = " · ".join(("answered", clock(one["replied"], now)))
            rows += ["", *fold(f"    {style(name_of(one['reader']), BOLD, provider_color(one['reader']), enabled=color)} {soft(answered)}", cols - 1, hang=2), *said(one["reply"], "      ")]
        elif mine and story["status"] != "done":
            state = "an agent has it" if one["state"] == HANDED else "not read yet" if one["state"] == WAITS else f"{name_of(one['reader'])} read it"
            rows += [f"    {soft(state)}"]
        elif mine and one["state"] in (WAITS, HANDED):
            rows += fold(f"    {soft('nobody read it before the story was done')}", cols - 1)
    return rows


def one_story(told: Mapping[str, Any], number: int, *, comments: Sequence[Comment] = (), cols: int, shell: bool, color: bool) -> List[str]:
    """All that there is about one story, or nothing when it is not among those that are shown."""
    proposed = {s["id"]: n for n, s in enumerate(told["proposed"], 1)}
    story = next((s for s in (*told["stories"], *told["proposed"], *told["ideas"]) if s["id"] == number), None)
    if story is None:
        return []
    soft = in_gray(color)

    status = "proposed" if number in proposed else story["status"]
    after = [story_id(told["proposed"][n - 1]) for n in story["after"]] if number in proposed else [plain_line(name) for name in story["after"]]
    says = {"proposed": "waits for your approval", "waiting": "needs you", "ready": "waits for you to merge it", "doing": "is being built", "todo": "next" if story.get("next") else "is done together with another story" if story.get("with") else "in the list", "idea": "an idea, not in the list yet", "done": f"done {clock(story.get('ended') or 0, time.time())}"}
    rows = fold(f"  {style(plain_line(story['title']), BOLD, FG_WHITE, enabled=color)}   {soft(says[status])}", cols - 1, hang=2)
    asks = asked_by(story)
    if asks["title"] and (number in proposed or status == "waiting"):
        rows += ["", *fold(f"  {style('! ' + plain_line(asks['title']), FG_YELLOW, enabled=color)}", cols - 1, hang=2), *(fold(f"    {plain_line(asks['context'])}", cols - 1) if asks["context"] else []), *option_rows(asks, "    ", cols=cols, color=color)]
    if story["about"]:
        rows += ["", *(row for line in story["about"].splitlines() for row in (fold("  " + _markdown(line, color=color), cols - 1) if line.strip() else [""]))]
    if story.get("tasks"):
        rows += ["", f"  {style('Tasks', BOLD, enabled=color)}"]
        for task in story["tasks"]:
            rows += [*fold(f"  {style('✓' if status == 'done' else '○', FG_GREEN if status == 'done' else FG_GRAY, enabled=color)} {plain_line(task['title'])}", cols - 1, hang=4), *(row for line in filter(str.strip, task["about"].splitlines()) for row in fold(f"    {soft(plain_line(line))}", cols - 1))]
    rows += _checks([(line, status == "done") for line in story["done_when"].splitlines()], cols=cols, color=color)
    if story.get("said"):
        rows += ["", f"  {style('What you said', BOLD, enabled=color)}", *(row for line in story["said"].splitlines() for row in fold(f"  {plain_line(line)}", cols - 1))]
    pull = story.get("pr")
    epic = next((epic for epic in told["epics"] if epic["id"] == story.get("epic")), None)
    facts = [
        named(epic) if epic else "",
        plain_line(story["why"]) if status == "idea" else "",
        f"after {listed(after)}" if after else "",
        f"goes with “{plain_line(story['with']['title'])}”" if story.get("with") else "",
        f"built by {listed([name_of(n) for n in story['built_by']])}" if story.get("built_by") else "",
        f"reviewed by {listed([name_of(n) for n in story['reviewed_by']])}" if story.get("reviewed_by") else "",
        plain_line(pull["url"]) if pull and pull["url"] else "",
    ]
    if status not in ("proposed", "idea"):
        rows += comment_rows(story, comments, cols=cols, color=color)
    return [*rows, *(["", *fold(f"  {soft(' · '.join(filter(None, facts)))}", cols - 1)] if any(facts) else [])]


def _markdown(line: str, *, color: bool) -> str:
    heading = re.match(r"#{1,6}\s+(.+)", line)
    return style(plain_line(heading[1]), BOLD, enabled=color) if heading else plain_line(line)


def idea_rows(told: Mapping[str, Any], *, cols: int, shell: bool, color: bool) -> List[str]:
    command = f"{APP_SLUG} stories" if shell else "/stories"
    rows: List[str] = []
    for idea in told["ideas"]:
        rows += fold(f"  {style('+', FG_CYAN, enabled=color)} {style(plain_line(idea['title']), BOLD, FG_WHITE, enabled=color)}", cols - 1, hang=2)
        for line in filter(str.strip, (*idea["about"].splitlines(), idea["why"])):
            rows += fold(f"    {style(plain_line(line), FG_GRAY, enabled=color)}", cols - 1)
        if idea["part_of"]:
            rows += fold(f"    {style('It belongs to {}, “{}”'.format(idea['part_of']['id'], plain_line(idea['part_of']['title'])), FG_WHITE, enabled=color)}", cols - 1)
        alone = "{0} take {1} 0 for a story of its own, ".format(command, idea["id"]) if idea["part_of"] else ""
        rows += fold(f"    {style('{0} take {1}, {2}or {0} remove {1}'.format(command, idea['id'], alone), DIM, FG_GRAY, enabled=color)}", cols - 1)
    return rows


def asks_row(told: Mapping[str, Any], opened: Collection[str], *, cols: int, shell: bool = False, color: bool = True) -> List[str]:
    """That stories wait for the user, with the first of them. Those that wait for a decision are told as decisions."""
    asks = list(asks_of(told, opened).values())
    if not asks:
        return []
    first = asks[0]
    count = "" if len(asks) == 1 else f"{style(f'! {len(asks)} stories need you', BOLD, FG_YELLOW, enabled=color)}   "
    said = f"{style('! ', BOLD, FG_YELLOW, enabled=color) if len(asks) == 1 else ''}{style(plain_line(first), FG_WHITE, enabled=color)}"
    return fold(f"  {count}{said}   {style(f'{APP_SLUG} stories' if shell else '/stories', FG_GRAY, enabled=color)}", cols - 1, hang=2)


def usage(*, shell: bool, cols: int) -> str:
    command = f"{APP_SLUG} stories" if shell else "/stories"
    forms = [(f"{command} {form}".rstrip(), what) for form, what in FORMS if not (shell and form in ("start", "nonstop"))]
    wide = max(len(form) for form, _ in forms) + 2
    if cols < wide + 40:
        return "\n".join(row for form, what in forms for row in (*fold(f"  {form}", cols - 1, hang=2), *fold(f"    {what}", cols - 1)))
    return "\n".join(row for form, what in forms for row in fold(f"  {form:<{wide}}{what}", cols - 1, hang=wide))


def _change_computer(book: StoryBook, rest: str, *, command: str, running: bool, color: bool) -> Tuple[bool, str]:
    """Where the checks in a copy run. Without a name it shows the computers."""

    def told(kind: str, text: str, more: str = "") -> Tuple[bool, str]:
        return kind != "warn", format_notice(text, kind=kind, more=more, color=color)

    data, here = book.read(), this_computer()
    word, _, said = rest.partition(" ")
    name, _, address = said.strip().rpartition(" ")
    if not rest:
        rows = [f"{one.name}   {one.address}{f' · {kind}' if (kind := dict(SHELLS)[one.shell]) else ''}{' · the checks run there' if data['on'] in (one.name, ALL) else ''}{f' · left alone {one.hours}, Monday to Friday' if one.hours else ''}" for one in computers()]
        return told("info", "\n".join(["Computers for the checks", *rows]) if rows else f"The checks run on {here}, and no other computer is added", f"{command} computer add <name> <address> adds one")
    if word.lower() == "hours":
        try:
            made = leave_alone(name, "" if address.lower() == "off" else address or "none")
        except ValueError as exc:
            return told("warn", plain_line(str(exc))[:1].upper() + plain_line(str(exc))[1:], f"{command} computer hours <name> 08:00-20:00")
        return told("ok", f"No checks go to {made.name} {made.hours}, Monday to Friday" if made.hours else f"Checks go to {made.name} at any time")
    if word.lower() in ("add", "remove"):
        if word.lower() == "remove":
            return told("ok", f"{said.strip()} is off the list", f"The checks run on {here}" if data["on"].lower() == said.strip().lower() or (data["on"] == ALL and len(computers()) == 1) else "") if drop_computer(said.strip()) else told("warn", f"There is no computer with the name {plain_line(said) or '?'}")
        if not name:
            return told("warn", f"Usage: {command} computer add <name> <address>", "The address is what you type after `ssh`")
        try:
            made = add_computer(name, address)
        except ValueError as exc:
            return told("warn", str(exc))
        except Unreachable as exc:
            return told("warn", f"{plain_line(name)} is not added: {plain_line(str(exc))}")
        return told("ok", f"{made.name} answers, and is added", f"{command} computer {made.name} has the checks run there")
    on = "" if rest.lower() in (HERE, here.lower()) else rest
    book.choose(on=on)
    more = "" if data["checks"] == "copy" else f"That is for checks in a copy: {command} checks copy"
    chosen = computer_named(on)
    where = f"{listed([here, *(one.name for one in computers())], 9)}, one story on each" if on.lower() == ALL else chosen.name if chosen else here
    return told("ok", f"The checks run on {where}{' from now on' if running else ''}", more)


def change(book: StoryBook, argument: str, *, shell: bool = False, running: bool = False, color: bool = True) -> Tuple[bool, str]:
    """Does what the user typed after `stories`, unless it only asks to see something. Returns whether it went well, and
    what to tell about it."""
    word, _, rest = argument.strip().partition(" ")
    word, rest = word.lower(), rest.strip()
    first, _, said = rest.partition(" ")
    command = f"{APP_SLUG} stories" if shell else "/stories"
    begins = f"{APP_SLUG} continue --stories" if shell else "/stories start"

    def well(text: str, more: str = "") -> Tuple[bool, str]:
        return True, format_notice(text, kind="ok", more=more, color=color)

    form = next((f"{command} {form}" for form, _ in FORMS if form.split(" ")[0] == word and word), "")
    needs_number = word in ("reply", "comment", "remove", "merged", "take", "move")
    if not form or (needs_number and not first.isdigit()) or (word in ("add", "change", "deliver", "merge", "checks", "agents") and not rest) or (word == "comment" and not said.strip()):
        return False, format_notice(f"Usage: {form}" if form else f"There is no `{plain_line(f'{command} {word}')}`", kind="warn", more="" if form else f"{command} help tells what there is", color=color)
    try:
        if word == "epic":
            return _change_epic(book, first.lower(), said.strip(), command=command, color=color)
        if word == "add":
            story = book.add(rest)
            return well(f"Added “{story['title']}”", "" if running else f"{begins} builds it")
        if word == "approve":
            count = book.approve()
            return well(f"{plural(count, 'story is', 'stories are')} in the list now", "" if running else f"{begins} builds the first")
        if word == "change":
            book.ask_changes(rest)
            return well("The plan is made again with that", "" if running else f"{begins} does it")
        if word == "computer":
            return _change_computer(book, rest, command=command, running=running, color=color)
        if word in ("deliver", "merge", "checks"):
            wanted = {"overseer": "overseer", "you": "you", "me": "you", "pull": "pr", "prs": "pr"}.get(first.lower(), first.lower())
            if wanted not in {"deliver": DELIVERIES, "merge": MERGERS, "checks": CHECKERS}[word]:
                return False, format_notice(f"Usage: {form}", kind="warn", color=color)
            book.choose(**{word: wanted})
            says = {"main": "Each story goes straight to the branch", "pr": "Each story goes into a pull request of its own", "you": "You merge the pull requests", "overseer": "Overseer merges a pull request once it passes",
                    "here": "The checks run in the project, and the agents wait for them", "copy": "The checks of a pull request run in a copy of the project, and the agents go on meanwhile", "ci": "The checks of a pull request run only in CI"}
            return well(says[wanted], "" if not running else "From the next checks on" if word == "checks" else "From the next run on")
        if word == "agents":
            if first not in [str(count) for count in AGENTS]:
                return False, format_notice(f"Usage: {form}", kind="warn", color=color)
            book.choose(agents=int(first))
            told, alone = book.read(), first == "1"
            needs = "" if alone else "It takes pull requests that Overseer merges" if (told["deliver"], told["merge"]) != ("pr", "overseer") else "It takes checks in a copy of the project or in CI" if told["checks"] == "here" else ""
            return well("One agent builds after the other" if alone else f"Up to {first} agents build at the same time, each a story of its own", needs or ("From the next story on" if running else "" if alone else "In a nonstop run"))
        number = int(first)
        if word == "move":
            if not said.strip().isdigit():
                return False, format_notice(f"Usage: {form}", kind="warn", more=f"{command} epics shows their numbers", color=color)
            story, epic = book.move(number, _epic_id(book, int(said)) if int(said) else 0)
            where = f"in “{epic['title']}”" if epic else "in no epic"
            return well(f"“{story['title']}” is {where} now")
        if word == "take":
            if said.strip() and not said.strip().isdigit():
                return False, format_notice(f"Usage: {form}", kind="warn", color=color)
            wanted = int(said) if said.strip() else next((s["part_of"] for s in book.read()["stories"] if s["id"] == number), 0)
            story = book.take(number, int(said) if said.strip() else None)
            if story["id"] != number:
                return well(f"It is a task of “{story['title']}” now", f"{command} {story['id']} shows it")
            return well(f"“{story['title']}” is at the end of the list", f"Story {wanted} has begun already, so this is one of its own" if wanted else "")
        if word == "reply":
            story = book.reply(number, said)
            if story["questions"]:
                return well("Your answer is kept", f"“{story['title']}” asks something else too: {command} {number}")
            return well(f"“{story['title']}” goes on{' with your answer' if said else ''}", "" if running else f"{begins} does it")
        if word == "comment":
            story = book.comment(number, said)
            if story["status"] == "done":
                then = f"It is done, so this only stays there. {command} add <story> has something changed"
            elif story["status"] == "waiting":
                then = f"It still waits for your answer: {command} reply {number} <answer>"
            else:
                then = "" if running else f"{begins} has an agent read it"
            return well(f"Your comment is on “{story['title']}”", then)
        title = next((s["title"] for s in book.read()["stories"] if s["id"] == number), "")
        if word == "remove":
            book.remove(number)
            return well(f"“{title}” is out of the list")
        book.merged_by_hand(number)
        return well(f"“{title}” is done")
    except StoryRefused as exc:
        text = str(exc)
        return False, format_notice(f"{text[:1].upper()}{text[1:]}", kind="warn", color=color)


def _epic_id(book: StoryBook, number: int) -> int:
    """The user counts the epics as the list shows them."""
    epics = view(book.read())["epics"]
    if not 1 <= number <= len(epics):
        raise StoryRefused(f"there is no epic {number}")
    return int(epics[number - 1]["id"])


def _change_epic(book: StoryBook, word: str, rest: str, *, command: str, color: bool) -> Tuple[bool, str]:
    every = word == "write" and rest.lower() == "all"
    if word not in ("add", "write", "up", "down", "remove") or not rest or (word != "add" and not rest.isdigit() and not every):
        form = {"add": "add <title>", "write": "write <number>", "up": "up <number>", "down": "down <number>", "remove": "remove <number>"}.get(word, "<number>")
        return False, format_notice(f"Usage: {command} epic {form}", kind="warn", more=f"{command} epics shows their numbers", color=color)
    if word == "add":
        title, _, about = rest.partition(" | ")
        epic, said = book.add_epic(title, about), "Added"
    elif word == "write":
        wanted = book.ask_to_write(0 if every else _epic_id(book, int(rest)))
        names = listed([f"“{epic['title']}”" for epic in wanted])
        return True, format_notice(f"An agent writes {names} out before the next story", kind="ok", more=f"{command} epics", color=color)
    elif word == "remove":
        epic, said = book.remove_epic(_epic_id(book, int(rest))), "Taken out"
    else:
        epic, said = book.move_epic(_epic_id(book, int(rest)), up=word == "up"), "Moved"
    place = next((e["number"] for e in view(book.read())["epics"] if e["id"] == epic["id"]), 0)
    return True, format_notice(f"{said}: “{epic['title']}”" + (f" is epic {place} now" if place else ""), kind="ok", more=f"{command} epics", color=color)


def show(book: StoryBook, argument: str, *, opened: Collection[str], doing: Optional[Doing], cols: int, shell: bool, color: bool) -> Optional[List[str]]:
    """What to print for a command that only shows something, or None when it is one that changes something."""
    word = argument.strip().lower()
    if word == "help":
        return [usage(shell=shell, cols=cols)]
    data = book.read()
    told = view(data)
    kind, _, which = word.partition(" ")
    if word == "epics":
        return epic_rows(told, cols=cols, shell=shell, color=color)
    if kind == "epic" and which.strip().isdigit():
        number = int(which)
        if not 1 <= number <= len(told["epics"]):
            return [format_notice(f"There is no epic {number}", kind="warn", color=color)]
        return one_epic(told, number, epic_page(data, told["epics"][number - 1]["id"]), cols=cols, color=color)
    if word == "":
        return story_rows(told, opened=opened, now=time.time(), cols=cols, doing=doing, shell=shell, color=color)
    if word.isdigit():
        every = [story for number in (0, *(epic["id"] for epic in told["epics"])) for story in stories_of(data, number)]
        return one_story({**told, "stories": every}, int(word), comments=comments_of(data, int(word)), cols=cols, shell=shell, color=color) or [format_notice(f"There is no story {int(word)}", kind="warn", color=color)]
    if word == "ideas":
        return idea_rows(told, cols=cols, shell=shell, color=color) or [format_notice("The agents left no idea so far", color=color)]
    return None
