"""The stories in the terminal: how `/stories` and `overseer stories` show them, and what the user can do with them there."""

from __future__ import annotations

import re
import time
from typing import Any, Collection, Dict, List, Mapping, NamedTuple, Optional, Tuple

from .stories import DELIVERIES, MERGERS, StoryBook, StoryRefused, asks_of, view
from .ui import APP_SLUG, BOLD, DIM, FG_CYAN, FG_GRAY, FG_GREEN, FG_WHITE, FG_YELLOW, fit, fold, format_notice, pad, plain_line, provider_color, style, visible_len
from .words import clock, listed, name_of, plural

TITLE_COLUMNS = 46
# What each command takes after it, and what it does. `start` and `nonstop` begin a run, so they are not for the shell.
FORMS: Tuple[Tuple[str, str], ...] = (
    ("", "show them: what needs you, what is being built, and what comes next"),
    ("<number>", "read one: what it is about, when it is done, and what came of it"),
    ("start", "build the next story, or plan the phase when it has none"),
    ("nonstop", "build one after the other, phase after phase"),
    ("add <story>", "put a story of yours before those that the agents planned"),
    ("approve", "accept the plan of the phase"),
    ("change <what>", "have the plan made again, with what you want changed"),
    ("reply <number> [answer]", "answer a story that waits for you, or have it tried again"),
    ("remove <number>", "take a story or an idea out"),
    ("merged <number>", "say that you merged a branch that Overseer cannot look at"),
    ("ideas", "show what the agents noticed on the way"),
    ("take <number>", "make a story of an idea"),
    ("deliver <main|pr>", "send each story straight to the branch, or as a pull request"),
    ("merge <you|overseer>", "say who merges the pull requests that pass"),
)


class Doing(NamedTuple):
    """The story that a run builds now, as `live.json` tells it."""

    story: Optional[int]
    stages: List[str]
    stage: str  # one of them, or ""
    provider: str


def doing_now(live: Mapping[str, Any], book: Mapping[str, Any], *, checks: bool, review: bool, push: bool) -> Doing:
    by_pull = book["deliver"] == "pr"
    wanted = (("Write", True), ("Check", checks), ("Review", review), ("Push", push and not by_pull), ("CI", by_pull), ("Merge", by_pull))
    phase, role = live.get("phase"), str(live.get("role") or "")
    stage = {"verify": "Check", "ci": "CI"}.get(str(phase), ("Review" if "review" in role else "Write") if phase == "turn" else "")
    number = live.get("story")
    if not stage and any(s["id"] == number and s["stage"] == "merge" for s in book["stories"]):
        stage = "Merge"
    return Doing(number if type(number) is int else None, [name for name, on in wanted if on], stage, str(live.get("provider") or "") if phase == "turn" else "")


def story_rows(told: Mapping[str, Any], *, opened: Collection[str], now: float, cols: int, doing: Optional[Doing] = None, shell: bool = False, color: bool = True) -> List[str]:
    """`told` is what `stories.view` makes of them, and `opened` has the decisions without an answer."""
    command = f"{APP_SLUG} stories" if shell else "/stories"

    def soft(text: str) -> str:
        return style(text, FG_GRAY, enabled=color)

    def bold(text: str, tone: str = FG_WHITE) -> str:
        return style(text, BOLD, tone, enabled=color)

    at = next((n for n, p in enumerate(told["phases"]) if p["state"] == "now"), None)
    of = f"{plain_line(told['phases'][at]['title'])}{f', phase {at + 1} of ' + str(len(told['phases'])) if len(told['phases']) > 1 else ''}" if at is not None else ""
    rows = fold(f"  {bold('Stories')}   {soft(' · '.join(filter(None, (of, '{} of {} done'.format(told['done'], told['total']) if told['total'] else ''))) or 'none yet')}", cols - 1, hang=2)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for story in told["stories"]:
        groups.setdefault("waiting" if story["status"] == "ready" else story["status"], []).append(story)

    def line(sign: str, title: str, tail: str, wide: int) -> List[str]:
        name = pad(title, wide) if tail else title
        whole = f"  {sign} {name}{'   ' + tail if tail else ''}"
        return [whole] if visible_len(whole) < cols else [*fold(f"  {sign} {title}", cols - 1, hang=2), *(fold(f"    {tail}", cols - 1) if tail else [])]

    for status in ("waiting", "doing", "todo", "done"):
        group = groups.get(status) or []
        wide = min(TITLE_COLUMNS, max((visible_len(plain_line(s["title"])) for s in group), default=0))
        rows += [""] if group else []
        for story in group:
            title, pull = plain_line(story["title"]), story["pr"]
            number = f"pull request {pull['number']}" if pull and pull["number"] else ""
            if story["status"] == "waiting":
                decided = opened and not set(opened).isdisjoint(story["decisions"])
                rows += line(bold("!", FG_YELLOW), bold(title, FG_YELLOW), plain_line(story["why"]), wide)
                rows += option_rows(story, "    ", cols=cols, color=color)
                answer = f"<{', '.join(option['id'] for option in story['options'])}, or in words>" if story["options"] else "<answer>"
                rows += fold(f"    {soft((f'{APP_SLUG} decisions' if shell else '/decisions') if decided else f'{command} reply {story_id(story)} {answer}')}", cols - 1)
            elif story["status"] == "ready":
                why = f"{plain_line(story['why'])}. " if story["why"] else ""
                rows += line(bold("!", FG_YELLOW), bold(title, FG_YELLOW), f"{why}{number.capitalize() or 'Its branch'} waits for you to merge it", wide)
                rows += fold(f"    {soft(plain_line(pull['url']) if pull and pull['url'] else plain_line(story['branch']))}", cols - 1)
                if not number:
                    rows += fold(f"    {soft(f'{command} merged {story_id(story)}, once it is')}", cols - 1)
            elif status == "doing":
                here = doing is not None and doing.story == story["id"]
                rows += line(style("◈", provider_color(doing.provider) if here and doing and doing.provider else FG_CYAN, enabled=color), bold(title), soft(number), wide)
                rows += [f"    {_path(doing, color=color)}"] if here and doing else [f"    {soft('It is not finished. The next run goes on with it')}"]
            elif status == "todo":
                held = f"after {listed([plain_line(name) for name in story['after']])}" if story["after"] else ""
                rows += line(soft("○"), style(title, FG_WHITE, enabled=color), soft("next" if story["next"] else held), wide)
            else:
                when_ = f"{number} · merged {clock(story['ended'], now)}" if number else f"{story['sha'][:7] + ' · ' if story['sha'] else ''}done {clock(story['ended'], now)}"
                rows += line(style("✓", FG_GREEN, enabled=color), style(title, FG_WHITE, enabled=color), soft(when_), wide)
    if told["proposed"]:
        rows += ["", *plan_rows(told, cols=cols, command=command, color=color)]
    if told["ideas"]:
        rows += ["", *fold(f"  {soft('{} from the agents: {} ideas'.format(plural(len(told['ideas']), 'idea'), command))}", cols - 1)]
    if not (told["stories"] or told["proposed"]):
        start = f"{APP_SLUG} continue --stories" if shell else "/stories start"
        rows += ["", *fold(f"  {soft(f'{start} plans the next phase and shows it to you. {command} add puts one of yours in')}", cols - 1)]
    return [fit(row, cols) for row in rows]


def story_id(story: Mapping[str, Any]) -> str:
    return str(story["id"])


def _path(doing: Doing, *, color: bool) -> str:
    """The way of a story, with who is at it now."""
    who = name_of(doing.provider)
    says = {"Write": f"{who} writes" if who else "Write", "Check": "Checks run", "Review": f"{who} reviews" if who else "Review", "CI": "CI runs", "Merge": "Merging"}
    at = doing.stages.index(doing.stage) if doing.stage in doing.stages else -1
    shown = [style(name, FG_GREEN, enabled=color) if n < at else style(says.get(name, name), BOLD, FG_WHITE, enabled=color) if n == at else style(name, FG_GRAY, enabled=color) for n, name in enumerate(doing.stages)]
    return style(" ─ ", FG_GRAY, enabled=color).join(shown)


def option_rows(story: Mapping[str, Any], under: str, *, cols: int, color: bool) -> List[str]:
    """The answers that the question of a story offers."""
    rows: List[str] = []
    for option in story["options"]:
        best = option["id"] == story["recommended"]
        text = plain_line(option["text"]) + (" (recommended)" if best and not color else "")
        rows += fold(f"{under}{style(option['id'], BOLD, enabled=color)}  {style(text, FG_GREEN if best else FG_WHITE, enabled=color)}", cols - 1, hang=len(under) + 3)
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


def one_story(told: Mapping[str, Any], number: int, *, cols: int, shell: bool, color: bool) -> List[str]:
    """All that there is about one story, or nothing when it is not among those that are shown."""
    proposed = {s["id"]: n for n, s in enumerate(told["proposed"], 1)}
    story = next((s for s in (*told["stories"], *told["proposed"], *told["ideas"]) if s["id"] == number), None)
    if story is None:
        return []

    def soft(text: str) -> str:
        return style(text, FG_GRAY, enabled=color)

    status = "proposed" if number in proposed else story["status"]
    after = [story_id(told["proposed"][n - 1]) for n in story["after"]] if number in proposed else [plain_line(name) for name in story["after"]]
    says = {"proposed": "waits for your approval", "waiting": "needs you", "ready": "waits for you to merge it", "doing": "is being built", "todo": "next" if story.get("next") else "in the list", "idea": "an idea, not in the list yet", "done": f"done {clock(story.get('ended') or 0, time.time())}"}
    rows = fold(f"  {style(plain_line(story['title']), BOLD, FG_WHITE, enabled=color)}   {soft(says[status])}", cols - 1, hang=2)
    question = story["asks"] if number in proposed else story["why"] if status == "waiting" else ""
    if question:
        rows += ["", *fold(f"  {style('! ' + plain_line(question), FG_YELLOW, enabled=color)}", cols - 1, hang=4), *option_rows(story, "    ", cols=cols, color=color)]
    if story["about"]:
        rows += ["", *(row for line in story["about"].splitlines() for row in (fold("  " + _markdown(line, color=color), cols - 1) if line.strip() else [""]))]
    if story["done_when"]:
        sign = style("✓", FG_GREEN, enabled=color) if status == "done" else soft("○")
        rows += ["", f"  {style('Done when', BOLD, enabled=color)}", *(row for line in story["done_when"].splitlines() for row in fold(f"  {sign} {plain_line(line)}", cols - 1, hang=4))]
    if story.get("said"):
        rows += ["", f"  {style('What you said', BOLD, enabled=color)}", *(row for line in story["said"].splitlines() for row in fold(f"  {plain_line(line)}", cols - 1))]
    pull = story.get("pr")
    facts = [
        plain_line(story["why"]) if status == "idea" else "",
        f"after {listed(after)}" if after else "",
        f"built by {listed([name_of(n) for n in story['built_by']])}" if story.get("built_by") else "",
        f"reviewed by {listed([name_of(n) for n in story['reviewed_by']])}" if story.get("reviewed_by") else "",
        plain_line(pull["url"]) if pull and pull["url"] else "",
    ]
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
        rows += fold(f"    {style('{0} take {1}, or {0} remove {1}'.format(command, idea['id']), DIM, FG_GRAY, enabled=color)}", cols - 1)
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
    needs_number = word in ("reply", "remove", "merged", "take")
    if not form or (needs_number and not first.isdigit()) or (word in ("add", "change", "deliver", "merge") and not rest):
        return False, format_notice(f"Usage: {form}" if form else f"There is no `{plain_line(f'{command} {word}')}`", kind="warn", more="" if form else f"{command} help tells what there is", color=color)
    try:
        if word == "add":
            story = book.add(rest)
            return well(f"Added “{story['title']}”", "" if running else f"{begins} builds it")
        if word == "approve":
            count = book.approve()
            return well(f"{plural(count, 'story is', 'stories are')} in the list now", "" if running else f"{begins} builds the first")
        if word == "change":
            book.ask_changes(rest)
            return well("The plan is made again with that", "" if running else f"{begins} does it")
        if word == "deliver" or word == "merge":
            wanted = {"overseer": "overseer", "you": "you", "me": "you", "pull": "pr", "prs": "pr"}.get(first.lower(), first.lower())
            if wanted not in (DELIVERIES if word == "deliver" else MERGERS):
                return False, format_notice(f"Usage: {form}", kind="warn", color=color)
            book.choose(**{word: wanted})
            says = {"main": "Each story goes straight to the branch", "pr": "Each story goes into a pull request of its own", "you": "You merge the pull requests", "overseer": "Overseer merges a pull request once it passes"}
            return well(says[wanted], "From the next run on" if running else "")
        number = int(first)
        if word == "take":
            return well(f"“{book.take(number)['title']}” is at the end of the list")
        if word == "reply":
            return well(f"“{book.reply(number, said)['title']}” goes on{' with your answer' if said else ''}", "" if running else f"{begins} does it")
        title = next((s["title"] for s in book.read()["stories"] if s["id"] == number), "")
        if word == "remove":
            book.remove(number)
            return well(f"“{title}” is out of the list")
        book.merged_by_hand(number)
        return well(f"“{title}” is done")
    except StoryRefused as exc:
        text = str(exc)
        return False, format_notice(f"{text[:1].upper()}{text[1:]}", kind="warn", color=color)


def show(book: StoryBook, argument: str, *, opened: Collection[str], doing: Optional[Doing], cols: int, shell: bool, color: bool) -> Optional[List[str]]:
    """What to print for a command that only shows something, or None when it is one that changes something."""
    word = argument.strip().lower()
    if word == "help":
        return [usage(shell=shell, cols=cols)]
    told = view(book.read())
    if word == "":
        return story_rows(told, opened=opened, now=time.time(), cols=cols, doing=doing, shell=shell, color=color)
    if word.isdigit():
        return one_story(told, int(word), cols=cols, shell=shell, color=color) or [format_notice(f"There is no story {int(word)}", kind="warn", color=color)]
    if word == "ideas":
        return idea_rows(told, cols=cols, shell=shell, color=color) or [format_notice("The agents left no idea so far", color=color)]
    return None
