"""The conversation of the user with Overseer: they say what they want in their own words, and an agent that is the product owner
finds out what that takes, and answers or proposes stories. Nothing of that is in the plan until the user adds it.

It goes by what the project says and shows, and leaves the code to the agents that build: it is asked not to open it.

The agent only reads, one turn for what the user said, in a process of its own (see `tell`). It takes no lock of the repository,
so it answers while a run goes on. The conversation is kept outside the repository, next to the stories: an agent that could
write there would add its own proposal.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import re
import secrets
import threading
import time
from typing import TYPE_CHECKING, Any, Collection, Dict, Iterator, List, Mapping, NamedTuple, Optional, Tuple

from . import costs
from .about import left_out
from .accounts import account_of, end_plan, login_answered
from .comments import text_of
from .guide import find_guide
from .hands import at_work
from .history import closing_of
from .live import load_tuning, project_dir, read_json
from .providers import make_adapters
from .quotas import ProviderQuota
from .router import select_provider
from .state import atomic_write_json, atomic_write_text, finite_number, guard_for, owner_is_running, private_dir, process_start
from .stories import (
    DRAFT_FIRST, MAX_CRITERIA, MAX_EPIC_CRITERIA, MAX_EPICS, MAX_LINE, MAX_OPTIONS, MAX_TITLE, UNFINISHED, USER, Epic, Story, StoryBook, StoryRefused, _find, _find_epic, _free_title, _join, _json_with, _long, _new, _new_epic, _news_of,
    _options, _place, _titled_text, asks_something, criteria, epic_of, one_line,
)  # fmt: skip
from .team import job_of, load_team
from .words import name_of

if TYPE_CHECKING:
    from .orchestrator import Overseer

ROLE = "product_owner"
CONVERSATION_NAME = "conversation.json"
TURNS_DIR = "talk"  # in the folder of the turns: what is there is no turn of the run, and is not listed as one
KINDS = NEW, BACKLOG, CHANGED = ("new", "from_backlog", "changed")
CAN_CHANGE = ("todo", "waiting", "proposed")
# Of what the user said. Of a proposal: open, added, left (not now), or replaced by a newer one.
WAITS, TAKEN, ANSWERED, FAILED = "waits", "taken", "answered", "failed"
OPEN, ADDED, LEFT, REPLACED = "open", "added", "left", "replaced"
MAX_KEPT = 100  # of what was said
MAX_TOLD = 14  # of that, how much the agent gets
MAX_TOLD_CHARS = 3000
MAX_ITEMS = 12
MAX_WORDS = 120  # of what the agent says to the user, next to what it proposes
MAX_SHORT = 200
MAX_TURN_FILES = 60
STARTS_SECONDS = 30.0  # until somebody has to have taken what the user said
BROKEN = "It was stopped before it could answer"


class ProposalProblem(Exception):
    """What is wrong with the answer, in words for the agent that gave it."""


class NotAnswered(Exception):
    """Why nobody answered, in words for the user."""


class Answer(NamedTuple):
    said: str  # for the user
    looked: str  # what it looked at, in a few words
    proposal: Optional[Dict[str, Any]]


# --- What the agent is asked, and what it answers -------------------------------------------------------------------


def _listed(title: str, lines: List[str]) -> List[str]:
    return ["", title, "", *(f"- {line}" for line in lines)] if lines else []


def _told_story(book: Mapping[str, Any], story: Story) -> str:
    says = {"doing": "is being built now", "waiting": "waits for the user", "ready": "is built, and waits to be merged", "proposed": "is in a plan that waits for the approval of the user"}
    of, titles = epic_of(book, story), {s["id"]: s["title"] for s in book["stories"]}
    notes = [f"in epic #{of['id']}" if of else "in no epic", says.get(story["status"], ""), f"after {', '.join(f'#{n}' for n in story['after'] if n in titles)}" if story["after"] else ""]
    return f"#{story['id']} {story['title']} ({', '.join(filter(None, notes))})"


def _as_block(proposal: Mapping[str, Any]) -> str:
    """A proposal as its agent gave it, for the one that changes it."""
    epic = proposal["epic"]
    items = [
        {name: value for name, value in {
            "what": item["what"], "story": item["story"], "title": item["title"], "about": item["about"], "done_when": item["done_when"].splitlines(), "short": item["short"],
            "after": [*(n + 1 for n in item["after"]), *(f"#{n}" for n in item["before"])], "asks": item["asks"], "options": [option["text"] for option in item["options"]], "recommended": item["recommended"],
        }.items() if value or name == "after" and item.get("new_after")}
        for item in proposal["items"]
    ]  # fmt: skip
    return json.dumps({"title": proposal["title"], "epic": "new" if proposal["new_epic"] else f"#{epic}" if epic else "none", "new_epic": proposal["new_epic"], "place": "last" if proposal["last"] else "next", "items": items}, ensure_ascii=False, indent=1)


def _told_before(said: List[Dict[str, Any]]) -> List[str]:
    became = {OPEN: "It waits for the user.", ADDED: "The user added it to the plan.", LEFT: "The user left it: not now.", REPLACED: "A newer one took its place."}
    rows = []
    for one in said:
        who = "The user" if one["by"] == USER else "Overseer"
        rows += ["", f"**{who}:**", "", *(f"> {line}".rstrip() for line in text_of(one["text"], MAX_TOLD_CHARS).splitlines())]
        if one["proposal"]:
            titles = "; ".join(item["title"] for item in one["proposal"]["items"]) or (one["proposal"]["new_epic"] or {}).get("title", "")
            rows += ["", f"It proposed: {titles}. {became[one['state']]}"]
    return rows


def organize_request(book: Mapping[str, Any], *, before: List[Dict[str, Any]], now: List[str], guide: str, problem: str = "") -> str:
    """`before` is what was said until now, and `now` what the user says and nobody answered yet."""
    stories = book["stories"]
    states = {"now": "being built now", "later": "still to come", "done": "done"}
    ideas = [f"#{s['id']} {s['title']}{': ' + one_line(s['about'], MAX_SHORT) if s['about'] else ''}" for s in stories if s["status"] == "idea"]
    waits = next((one["proposal"] for one in reversed(before) if one["proposal"] and one["state"] == OPEN), None)
    return "\n".join([
        "You are Overseer, the product owner of this project. The user is your client: they tell you what they want in their own words, and you find out what they need and make a good plan of it, in stories. Other agents build them later.",
        "",
        "This turn only reads. Change no file, build nothing and commit nothing, also when it would be quick: the user decides what goes into the plan, and until then nothing happens.",
        "Other agents may be at work in this folder right now. What is not committed there is theirs and not finished.",
        "",
        "### How you work",
        "",
        f"- Research before you answer: {f'the guide `{guide}`, ' if guide else ''}the README and the documents of the project, its pictures, the plan below with what is done already, and the messages of the last commits. Look on the web too, when you can and it helps to know how others do it.",
        "- Do not open the code, and do not search in it. How something is built is up to the agents that build it, and they read the code. When the plan depends on what only the code tells, such as whether a part is there already, do not guess: tell the user that you do not know it, and let the story say that whoever builds it finds that out first.",
        "- Think of who it is for and what they get. Say what the user did not think of and would miss, what is worth having first, and what can wait. When there is a better way to what they want, say so and why.",
        "- Say only what you found, and where it is your opinion, say that it is.",
        *_listed("### The epics, in the order in which they are built", [f"#{e['id']} {e['title']} ({states[e['state']]}){': ' + e['goal'] if e['goal'] else ''}" for e in book["epics"] if e["state"] in states]),
        *_listed("### The stories that are not finished, in their order", [_told_story(book, s) for s in stories if s["status"] in (*UNFINISHED, "proposed")]),
        *_listed("### The backlog: ideas that the agents left there", ideas),
        *_listed("### The last stories that are done", [f"#{s['id']} {s['title']}" for s in stories if s["status"] == "done"][-40:]),
        *(["", "What a story says in full is not here. When you change one, or have to know what is in it, its text is below.", *_texts_of(stories)] if any(s["status"] in CAN_CHANGE for s in stories) else []),
        *(["", "### What was said before", *_told_before(before)] if before else []),
        *(["", "### The proposal that waits for the user", "", "```json", _as_block(waits), "```", "", "What the user says now may change it. Then give the whole proposal again, as it is after that: it takes the place of this one. Leave `items` empty when it stays as it is."] if waits else []),
        "",
        "### What the user says now",
        "",
        "\n\n".join(now),
        *(["", f"Your last answer could not be used: {problem}. Answer again, complete."] if problem else []),
        "",
        "### What you can do",
        "",
        "- Only answer, when they ask something, when it is there already, or when nothing has to be done.",
        "- Propose stories. Take the least that gives them what they want: change a story that is there and nobody builds yet, or take an idea of the backlog, before you write a new one.",
        "- Propose an epic, when it is a larger result that takes many stories. It says what there will be, and an agent divides it into stories when its turn comes. The first stories can come with it.",
        "",
        "You cannot take a story out, move one or change one that is being built. If that is what they want, say so: they do that in the plan themselves. For a story that is being built or done, propose a new one after it.",
        "",
        "### What a story is",
        "",
        "- Something that works for whoever uses the project, built and checked by itself in one to three turns of an agent. It has one scope: one result, which can be reviewed, merged and undone without the others.",
        "- Its title says what is there afterwards, in a few words, and not how it is made.",
        "- `about` is for the agent who builds it without having seen this conversation, in Markdown, with the parts `## Context` (why, and what is there today), `## What to do` (what there will be and how it behaves, not how to code it) and, when somebody could expect more, `## Out of scope`. What the user said about it goes in there.",
        f"- `done_when` has 2 to {MAX_CRITERIA} sentences. Each is one thing that somebody can check by itself, with a yes or a no.",
        "- When the user has to see something before it is done, the story says what they get to see: a clip of all of it for what moves, and pictures only for what stands still.",
        DRAFT_FIRST,
        "- `after` has the numbers of the earlier ones in this list whose result it needs, and as text those of the plan that are not finished, such as `[1, \"#12\"]`. One that needs nothing has none: it may be built at the same time as another. For a story that is changed, it takes the place of all that the story waits for now.",
        "- `asks` is a question that only the user can answer and without which this story cannot be built, such as a matter of taste, of money or of accounts. "
        f"It comes with 2 to {MAX_OPTIONS} `options`, each a whole answer in a few words, and with the number of the one that you recommend. Most stories have none, and what you can find out yourself is no question.",
        "",
        "### What to answer",
        "",
        f"First what you say to the user, as a product owner speaks with a client. It has at most {MAX_WORDS} words, and more only when they ask for the details. Use short, plain sentences, without code, names of files or a list of the stories.",
        "",
        "- The first sentence has what matters most to them: the answer to what they asked, or what they have to know before all else, such as work under way that goes against what they decided.",
        "- Then what you would do, and why. What else you found is one sentence without its details: they ask when they want them.",
        "- When they have to choose a way before you can propose anything, the last sentence is that one question. It names the ways, and the one that you would take.",
        "- They see the proposal below it, so do not repeat it. Never say that something was added or will be built.",
        "",
        "Then exactly one JSON block:",
        "",
        "```json",
        '{"looked": "…", "title": "…", "epic": "#3", "new_epic": null, "place": "next",',
        ' "items": [{"what": "new", "title": "…", "short": "…", "about": "## Context\\n\\n…\\n\\n## What to do\\n\\n…", "done_when": ["…", "…"], "after": [], "asks": "…?", "options": ["…", "…"], "recommended": 1},',
        '  {"what": "from_backlog", "story": 31, "title": "…", "short": "…", "about": "…", "done_when": ["…", "…"], "after": [1]},',
        '  {"what": "changed", "story": 12, "short": "…", "about": "…", "done_when": ["…", "…"]}]}',
        "```",
        "",
        "- `looked` says in one short line what you looked at, as in “Looked at the rain, the harbor and the plan”.",
        "- `title` names the whole of it in 2 to 6 words, as in “The harbor in the rain”.",
        "- `epic` is the number of the epic that the new ones belong to, `none`, or `new`. With `new`, `new_epic` is `{\"title\": \"…\", \"goal\": \"…\", \"about\": \"…\", \"done_when\": [\"…\"]}`, and `items` may be empty.",
        "- `place` is `next`, or `last` when it can wait for all that is planned.",
        "- `short` is one sentence for the user: what they get with it, or for one that is changed what is new in it.",
        "- Of one that is changed, give the whole new text of what changes, and leave out what stays as it is.",
        "- When you only answer, `items` is empty and `new_epic` is null.",
        f"- At most {MAX_ITEMS} items. What takes more is an epic.",
        "- What you say, `looked`, `title`, `short`, `asks` and `options` are in the language in which the user writes. The stories are in the language of those that are there, or else in that of the user.",
    ])


def _texts_of(stories: List[Story]) -> List[str]:
    rows: List[str] = []
    for story in [s for s in stories if s["status"] in CAN_CHANGE][:40]:
        rows += ["", f"**#{story['id']} {story['title']}**", "", *(f"> {line}".rstrip() for line in "\n".join(filter(None, (text_of(story["about"], 1500), *(f"- {line}" for line in story["done_when"].splitlines())))).splitlines())]
    return rows


def _number(raw: Any) -> int:
    """`12`, `"12"` or `"#12"`."""
    if type(raw) is int:
        return raw
    named = re.fullmatch(r"\s*#?(\d{1,6})\s*", raw) if isinstance(raw, str) else None
    return int(named.group(1)) if named else 0


def _text(raw: Mapping[str, Any], name: str, limit: int = MAX_LINE) -> str:
    return one_line(raw.get(name), limit) if isinstance(raw.get(name), str) else ""


def _mark(story: Mapping[str, Any]) -> str:
    """What the proposal was made for: another one after the user changed the story."""
    return hashlib.sha256(json.dumps([story["title"], story["about"], story["done_when"]]).encode("ascii")).hexdigest()[:16]


def _item(book: Dict[str, Any], raw: Any, number: int) -> Dict[str, Any]:
    if not isinstance(raw, dict) or raw.get("what") not in KINDS:
        raise ProposalProblem(f"`what` of item {number} has to be one of {', '.join(f'`{kind}`' for kind in KINDS)}")
    what, there = raw["what"], None
    if what != NEW:
        try:
            there = _find(book, _number(raw.get("story")), ("idea",) if what == BACKLOG else CAN_CHANGE)
        except StoryRefused as exc:
            raise ProposalProblem(f"item {number} cannot be `{what}`: {exc}") from exc
    title, about = _titled_text(raw)
    about, done_when = _long(about), criteria(raw.get("done_when"))
    if there:
        title, about, done_when = title or there["title"], about or there["about"], done_when or there["done_when"]
    if not title or not (done_when or what == CHANGED):  # one that the user wrote may have none
        raise ProposalProblem(f"item {number} needs a `title` and a `done_when`")
    after = raw["after"] if isinstance(raw.get("after"), list) else []
    here, before = sorted({n for n in after if type(n) is int}), sorted({n for n in (_number(one) for one in after if isinstance(one, str)) if n})
    new_after = what == CHANGED and there is not None and isinstance(raw.get("after"), list) and bool(here or set(before) != set(there["after"]))
    if what == CHANGED and there and not new_after and (title, about, done_when) == (there["title"], there["about"], there["done_when"]):
        raise ProposalProblem(f"item {number} changes nothing in #{there['id']}")
    if any(not 1 <= n < number for n in here):
        raise ProposalProblem(f"`after` of item {number} may only have the numbers of items before it, and as text those of stories in the plan")
    asks = _text(raw, "asks") if what != CHANGED else ""
    options = _options(raw.get("options")) if asks else []
    if asks and not options:
        raise ProposalProblem(f"`asks` of item {number} needs at least two `options`")
    return {
        "what": what, "story": there["id"] if there else 0, "was": _mark(there) if there else "", "title": title, "short": _text(raw, "short", MAX_SHORT), "about": about, "done_when": done_when,
        "after": [n - 1 for n in here], "before": before, "new_after": new_after, "asks": asks, "options": options, "recommended": _place(raw.get("recommended"), options),
    }  # fmt: skip


def _waits_for_itself(book: Mapping[str, Any], items: List[Dict[str, Any]]) -> str:
    """The title of one that would wait for itself, through those that it waits for: none of them could ever begin."""
    names = [item["story"] or -n for n, item in enumerate(items, 1)]  # a new one has no number yet
    waits = {s["id"]: s["after"] for s in book["stories"] if s["status"] in UNFINISHED}
    waits.update({name: [*item["before"], *(names[n] for n in item["after"])] for name, item in zip(names, items) if item["what"] != CHANGED or item.get("new_after")})
    for name, item in zip(names, items):
        left, found = list(waits.get(name, ())), set()  # type: Tuple[List[int], Set[int]]
        while left:
            one = left.pop()
            if one not in found:
                found.add(one)
                left += waits.get(one, ())
        if name in found:
            return str(item["title"])
    return ""


def read_answer(text: str, book: Dict[str, Any]) -> Answer:
    """What the agent says to the user, and its proposal if there is one. Raises ProposalProblem with what is wrong with it."""
    data = _json_with(text, "items")
    if data is None and re.search(r"^```json", text, re.MULTILINE):
        raise ProposalProblem("its JSON block cannot be read, or has no list of `items`")
    said = closing_of(text, "plan")
    if data is not None and '"items"' in said:  # without a fence
        said = said[: said.index("{")].strip() if "{" in said else said
    if not said:
        raise ProposalProblem("it says nothing to the user before the JSON block")
    if data is None:
        return Answer(said, "", None)
    looked = _text(data, "looked", MAX_SHORT).replace("`", "")  # the page shows it as it shows a step, which has no marks
    given = data["new_epic"] if isinstance(data.get("new_epic"), dict) else {}
    name, about = _titled_text(given)
    new_epic = {"title": name, "goal": _text(given, "goal"), "about": about, "done_when": criteria(given.get("done_when"), MAX_EPIC_CRITERIA)} if name else None
    if not data["items"] and not new_epic:
        return Answer(said, looked, None)
    if data.get("epic") == "new" and not new_epic:
        raise ProposalProblem("`new_epic` needs a `title`")
    if len(data["items"]) > MAX_ITEMS:
        raise ProposalProblem(f"it has {len(data['items'])} items, and {MAX_ITEMS} is the most: a result that takes more is an epic")
    items = [_item(book, raw, number) for number, raw in enumerate(data["items"], 1)]
    of = [item["story"] for item in items if item["story"]]
    if len(of) != len(set(of)):
        raise ProposalProblem("a story is in it more than once")
    if circle := _waits_for_itself(book, items):
        raise ProposalProblem(f"with these `after`, “{circle}” would wait for itself")
    epic = 0 if new_epic else _number(data.get("epic"))
    try:
        if epic:
            _find_epic(book, epic, ("later", "now", "open"))
        if new_epic:
            _free_title(book, new_epic["title"])
    except StoryRefused as exc:
        raise ProposalProblem(f"it cannot go there: {exc}") from exc
    title = _text(data, "title", MAX_TITLE) or (new_epic["title"] if new_epic else items[0]["title"])
    return Answer(said, looked, {"title": title, "epic": epic, "new_epic": new_epic, "last": data.get("place") == "last", "items": items})


# --- Into the plan ----------------------------------------------------------------------------------------------------


def _refuse_if_old(book: Mapping[str, Any], proposal: Mapping[str, Any]) -> None:
    """The plan goes on while a proposal waits: a story of it may be built by now, or say something else."""
    data = dict(book)
    if proposal["epic"]:
        _find_epic(data, proposal["epic"], ("later", "now", "open"))
    if proposal["new_epic"]:
        _free_title(data, proposal["new_epic"]["title"])
    for item in proposal["items"]:
        if item["what"] != NEW:
            story = _find(data, item["story"], ("idea",) if item["what"] == BACKLOG else CAN_CHANGE)
            if _mark(story) != item["was"]:
                raise StoryRefused(f"“{story['title']}” was changed meanwhile")
    if circle := _waits_for_itself(data, proposal["items"]):
        raise StoryRefused(f"“{circle}” would wait for itself")


def out_of_date(book: Mapping[str, Any], proposal: Mapping[str, Any]) -> str:
    """Why the proposal cannot be added any more, or ""."""
    try:
        _refuse_if_old(book, proposal)
    except StoryRefused as exc:
        return str(exc)
    return ""


def add_to_plan(book: StoryBook, proposal: Mapping[str, Any], picks: Mapping[int, int]) -> Dict[str, Any]:
    """All of the proposal goes in, or nothing of it. `picks` has the option, from 1, that the user took for an item, from 0. A
    story whose question has no answer is in the plan too, and waits for it there."""
    items = proposal["items"]
    for n, option in picks.items():
        if not 0 <= n < len(items) or not 1 <= option <= len(items[n]["options"]):
            raise StoryRefused("that question is not asked any more")
    with book._change() as data:
        _refuse_if_old(data, proposal)
        epic = _add_epic(data, proposal["new_epic"], last=proposal["last"]) if proposal["new_epic"] else None
        number = epic["id"] if epic else proposal["epic"] or None
        there = {s["id"] for s in data["stories"] if s["status"] in UNFINISHED}
        made: List[Story] = []  # one for each item
        picked = []
        for n, item in enumerate(items):
            after = [*(m for m in item["before"] if m in there), *(made[m]["id"] for m in item["after"])]
            if item["what"] == CHANGED:
                story = _find(data, item["story"], CAN_CHANGE)
                before = _news_of(story)
                story.update({"title": item["title"], "about": item["about"], "done_when": item["done_when"], "with": 0, **({"after": after} if item.get("new_after") else {})})
                if story["status"] == "waiting" and not asks_something(story) and _news_of(story) != before:
                    story.update(status="todo", why="", built="")  # as when the user changes it by hand
                made.append(story)
                continue
            answer = item["options"][picks[n] - 1]["text"] if n in picks else ""
            waits = bool(item["asks"] and not answer)
            what = {
                "title": item["title"], "about": item["about"], "done_when": item["done_when"], "epic": number, "status": "waiting" if waits else "todo",
                "why": item["asks"] if waits else "", "options": item["options"] if waits else [], "recommended": item["recommended"] if waits else 0,
                "said": f"{item['asks']}\nAnswer: {answer}" if answer else "", "answered": time.time() if answer else 0.0, "after": after,
            }  # fmt: skip
            if answer:
                picked.append({"asked": item["asks"], "answer": answer})
            if item["what"] == BACKLOG:
                story = _find(data, item["story"], ("idea",))
                data["stories"].remove(story)
                story.update(what, part_of=0)
            else:
                story = _new(data, by=USER, **what)
            made.append(story)
        new = [story for story, item in zip(made, items) if item["what"] != CHANGED]
        stories = data["stories"]
        # What the user asked for goes before what the agents planned, and after what the user added before
        at = len(stories) if proposal["last"] else next((n for n, s in enumerate(stories) if s["status"] in ("todo", "proposed") and s["by"] != USER), len(stories))
        stories[at:at] = new
        return {"at": time.time(), "added": len(new), "changed": len(made) - len(new), "epic": epic["id"] if epic else 0, "waits": sum(s["status"] == "waiting" for s in new), "picked": picked, "stories": [s["id"] for s in made]}


def _add_epic(data: Dict[str, Any], told: Mapping[str, Any], *, last: bool) -> Epic:
    """The user asked for it, so it is theirs: it needs no approval when an agent divides it."""
    epics = data["epics"]
    if sum(e["state"] != "dropped" for e in epics) >= MAX_EPICS:
        raise StoryRefused(f"there are {MAX_EPICS} epics already")
    epic = _new_epic(data, told["title"], by=USER, goal=told["goal"], about=told["about"], done_when=told["done_when"])
    epics.insert(len(epics) if last else next((n for n, e in enumerate(epics) if e["state"] == "later"), len(epics)), epic)
    return epic


# --- What was said ----------------------------------------------------------------------------------------------------


def _entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict) or not all(isinstance(raw.get(name), str) for name in ("id", "by", "text", "state")):
        return None
    proposal, result = (raw[name] if isinstance(raw.get(name), dict) else None for name in ("proposal", "result"))
    whole = proposal is not None and isinstance(proposal.get("items"), list) and all(name in proposal for name in ("title", "epic", "new_epic", "last"))
    return {
        **raw, "at": finite_number(raw.get("at")) or 0.0, "why": str(raw.get("why") or ""), "agent": str(raw.get("agent") or ""), "looked": str(raw.get("looked") or ""), "took": finite_number(raw.get("took")) or 0.0,
        "log": str(raw.get("log") or ""), "proposal": proposal if whole else None, "result": result,
    }  # fmt: skip


class Conversation:
    """What the user and Overseer said in a project. The panel and the process that answers change it at the same time, so each
    change reads the file again and holds a lock, which is the one of the stories too."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        self.repo_root = repo_root
        self._directory = project_dir(repo_root)
        self._path = self._directory / CONVERSATION_NAME if self._directory else None

    def read(self) -> Dict[str, Any]:
        raw = read_json(self._path)
        data = raw if isinstance(raw, dict) else {}
        said = data["said"] if isinstance(data.get("said"), list) else []
        return {**data, "said": [one for one in map(_entry, said) if one], "turns": data["turns"] if type(data.get("turns")) is int else 0, "turn": data["turn"] if isinstance(data.get("turn"), dict) else None}

    @contextlib.contextmanager
    def _change(self) -> Iterator[Dict[str, Any]]:
        if self._directory is None or self._path is None:
            raise StoryRefused("there is no home directory to keep the conversation in")
        private_dir(self._directory)
        with guard_for(self._directory).hold():
            data = self.read()
            yield data
            data["said"] = data["said"][-MAX_KEPT:]
            atomic_write_json(self._path, data)

    # What the user does

    def say(self, text: str) -> bool:
        """Returns whether somebody has to be started who answers it."""
        text = _long(text, 20000)
        if not text:
            raise StoryRefused("write something first")
        with self._change() as data:
            data["said"].append(self._new(USER, text, WAITS))
            return not _is_answering(data)

    def again(self, one_id: str) -> bool:
        """The same once more, when nobody answered. Returns the same as `say`."""
        with self._change() as data:
            one = self._find(data, one_id)
            if one["by"] != USER or _standing(data, one)[0] != FAILED:
                raise StoryRefused("that was answered, or somebody answers it now")
            one.update(state=WAITS, why="", at=time.time())
            return not _is_answering(data)

    def leave(self, one_id: str) -> None:
        """Not now."""
        with self._change() as data:
            self._open(data, one_id)["state"] = LEFT

    def add(self, one_id: str, picks: Mapping[int, int]) -> Dict[str, Any]:
        """Its proposal goes into the plan, once, whoever else presses the button at the same time."""
        with self._change() as data:
            one = self._open(data, one_id)
            result = add_to_plan(StoryBook(self.repo_root), one["proposal"], picks)
            one.update(state=ADDED, result=result)
        return result

    def view(self, book: Mapping[str, Any]) -> Dict[str, Any]:
        """As the panel shows it. `waits` is the proposal that waits for the user."""
        data = self.read()
        titles, epics = {s["id"]: s["title"] for s in book["stories"] if s["status"] in UNFINISHED}, {e["id"]: e["title"] for e in book["epics"]}
        said = []
        for one in data["said"]:
            state, why = _standing(data, one)
            shown = {name: one[name] for name in ("id", "by", "text", "at", "agent", "looked", "took", "result")}
            if one["proposal"]:
                told = one["proposal"]
                shown["proposal"] = {
                    "title": told["title"], "epic": epics.get(told["epic"], ""), "new_epic": told["new_epic"], "last": told["last"], "after": [titles[n] for n in dict.fromkeys(n for item in told["items"] for n in item["before"]) if n in titles],
                    "items": [{name: item[name] for name in ("what", "story", "title", "short", "about", "done_when", "asks", "options", "recommended")} for item in told["items"]], "old": out_of_date(book, told) if state == OPEN else "",
                }  # fmt: skip
            said.append({**shown, "state": state, "why": why})
        waits = next((one for one in reversed(said) if one["state"] == OPEN), None)
        turn = data["turn"] if _is_answering(data) else None
        return {"said": said, "turn": {name: turn.get(name) for name in ("agent", "log", "began")} if turn else None, "waits": {"id": waits["id"], "title": waits["proposal"]["title"], **counts(waits["proposal"])} if waits else None}

    # What the process that answers does

    def take(self) -> List[str]:
        """What the user said and nobody answered yet, which this process answers now. When there is nothing, or another one
        answers already, the conversation is let go: what the user says after this starts somebody anew."""
        with self._change() as data:
            if _is_answering(data) and not _is_mine(data):
                return []
            waiting = [one for one in data["said"] if one["by"] == USER and one["state"] == WAITS]
            for one in waiting:
                one["state"] = TAKEN
            data["turn"] = {"pid": os.getpid(), "process_start": process_start(os.getpid()), "acquired_at": time.time()} if waiting else None
            data["turns"] += bool(waiting)
            return [one["id"] for one in waiting]

    def tell(self, **what: Any) -> None:
        """Who answers, and where its steps are."""
        with self._change() as data:
            if data["turn"]:
                data["turn"].update(what)

    def answered(self, ids: Collection[str], answer: Answer, **by: Any) -> str:
        with self._change() as data:
            for one in data["said"]:
                if one["id"] in ids:
                    one["state"] = ANSWERED
                elif one["state"] == OPEN and answer.proposal:
                    one["state"] = REPLACED
            made = {**self._new("overseer", answer.said, OPEN if answer.proposal else ANSWERED), "looked": answer.looked, "proposal": answer.proposal, **by}
            # After what it answers, also when the user said more meanwhile
            at = max((n for n, one in enumerate(data["said"]) if one["id"] in ids), default=len(data["said"]) - 1) + 1
            data["said"].insert(at, made)
        return str(made["id"])

    def failed(self, ids: Collection[str], why: str) -> None:
        with self._change() as data:
            for one in data["said"]:
                if one["id"] in ids and one["state"] == TAKEN:
                    one.update(state=FAILED, why=one_line(why, MAX_LINE))

    def let_go(self) -> None:
        with self._change() as data:
            data["turn"] = None if _is_mine(data) else data["turn"]

    @staticmethod
    def _new(by: str, text: str, state: str) -> Dict[str, Any]:
        return {"id": secrets.token_hex(6), "by": by, "text": text, "state": state, "at": time.time(), "why": "", "agent": "", "looked": "", "took": 0.0, "log": "", "proposal": None, "result": None}

    @staticmethod
    def _find(data: Mapping[str, Any], one_id: str) -> Dict[str, Any]:
        one = next((one for one in data["said"] if one["id"] == one_id), None)
        if one is None:
            raise StoryRefused("that is not in the conversation any more")
        return one

    def _open(self, data: Mapping[str, Any], one_id: str) -> Dict[str, Any]:
        one = self._find(data, one_id)
        if one["state"] != OPEN:
            said = {ADDED: "it is in the plan already", LEFT: "you left it before", REPLACED: "a newer proposal took its place"}
            raise StoryRefused(said.get(one["state"], "there is nothing to add"))
        return one


def counts(proposal: Mapping[str, Any]) -> Dict[str, int]:
    changed = sum(item["what"] == CHANGED for item in proposal["items"])
    return {"new": len(proposal["items"]) - changed, "changed": changed, "epics": int(bool(proposal["new_epic"])), "asks": sum(bool(item["asks"]) for item in proposal["items"])}


def _is_mine(data: Mapping[str, Any]) -> bool:
    return bool(data["turn"]) and data["turn"].get("pid") == os.getpid()


def _is_answering(data: Mapping[str, Any]) -> bool:
    return bool(data["turn"]) and (_is_mine(data) or owner_is_running(data["turn"]))


def _standing(data: Mapping[str, Any], one: Mapping[str, Any]) -> Tuple[str, str]:
    """What becomes of it. When the process that had it is gone, nobody answers it any more."""
    if one["by"] == USER and not _is_answering(data) and (one["state"] == TAKEN or (one["state"] == WAITS and time.time() - one["at"] > STARTS_SECONDS)):
        return FAILED, BROKEN
    return one["state"], one["why"]


# --- The turn ---------------------------------------------------------------------------------------------------------


def who_answers(repo_root: pathlib.Path, told: Dict[str, ProviderQuota], tried: Collection[str] = (), *, now: Optional[float] = None) -> Tuple[Optional[str], str]:
    """Who has quota left, and first who has nothing to do now. Whoever may review may do this, and else whoever may build."""
    team, busy, reason = load_team(repo_root), set(at_work(repo_root)), ""
    for role in (ROLE, "plan"):
        quotas = team.quotas_for(role, told)
        for others in (busy, set()):
            decision = select_provider(role, quotas, exclude={*tried, *others}, now=now)
            if decision.provider:
                return decision.provider, ""
            reason = reason or decision.reason
    return None, reason


def _prune(folder: pathlib.Path) -> None:
    with contextlib.suppress(OSError):
        for path in sorted(folder.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)[MAX_TURN_FILES:]:
            path.unlink()


def _ask(overseer: "Overseer", conversation: Conversation, turn: int, request: str, tried: List[str]) -> Dict[str, Any]:
    """One turn of whoever can take it, and of the next one when that one breaks off. Raises NotAnswered when nobody is left."""
    root, config, pf = overseer.repo_root, overseer.config, overseer.preflight()
    if not pf.ok:
        raise NotAnswered("; ".join(c.detail for c in pf.checks if c.fatal and not c.ok))
    adapters = overseer._custom_adapters or make_adapters(root, pf.provider_env, agent_files=config.agent_files, binaries=pf.provider_binary)
    overseer._ensure_state_dir_ignored()
    overseer.store.ensure_dirs()
    folder = overseer.session.turns_dir / TURNS_DIR
    private_dir(folder.parent)
    private_dir(folder)
    _prune(folder)
    broke = ""
    while True:
        told = overseer.quotas(pf)
        name, why = who_answers(root, told, tried, now=overseer._now())
        if not name or name not in adapters:
            raise NotAnswered(broke or why)
        account, adapter = account_of(name, config, pf.provider_env.get(name, {}), overseer.home_dir), adapters[name]
        adapter.tuning = load_tuning(root).get(name, {})
        adapter.without = left_out(name, config, adapter.env, load_team(root).without.get(name, ()))
        adapter.used = lambda windows, account=account: overseer._note_usage(account, windows)  # type: ignore[method-assign]
        prompt, out = (folder / f"turn-{turn}-{name}-{kind}.md" for kind in ("prompt", "out"))
        for path in (out, pathlib.Path(f"{out}.log")):
            path.unlink(missing_ok=True)
        atomic_write_text(prompt, request)
        began = time.time()
        conversation.tell(agent=name, log=f"{TURNS_DIR}/{out.name}.log", began=began)
        try:
            result = adapter.run(role=ROLE, prompt_path=prompt, out_path=out, timeout=min(config.provider_timeout_seconds, config.review_timeout_seconds), cancel_event=threading.Event())
        except (OSError, ValueError) as exc:
            status, reason = "CRASH", f"it could not run: {exc}"
        else:
            status, reason = result.status, result.reason
        if status not in ("CRASH", "TIMEOUT", "PLAN_ENDED"):  # these say nothing of the login
            login_answered(name, account, status != "AUTH_ERROR", now=overseer._now())
        if status == "PLAN_ENDED":
            with contextlib.suppress(OSError):
                end_plan(name, account, by_user=False, now=overseer._now())
        if told[name].account:
            costs.ended(told[name].measured_as, job_of(ROLE), overseer._now(), began=overseer._now() - (time.time() - began))
        text = out.read_text(encoding="utf-8", errors="ignore").strip() if out.is_file() else ""
        if status not in ("CRASH", "TIMEOUT", "PLAN_ENDED", "AUTH_ERROR", "RATE_LIMIT", "STEERED", "SILENT") and text:
            return {"text": text, "agent": name, "log": f"{TURNS_DIR}/{out.name}.log", "took": time.time() - began}
        broke = f"{name_of(name)}: {reason or 'it gave no answer'}"
        tried.append(name)


def answer_all(overseer: "Overseer") -> int:
    """Answers what the user said, and what they say meanwhile, until nothing is left. Returns how many answers there were."""
    root, answers = overseer.repo_root, 0
    conversation, book = Conversation(root), StoryBook(root)
    try:
        while ids := conversation.take():
            try:
                _answer(overseer, conversation, book, ids)
                answers += 1
            except NotAnswered as exc:
                conversation.failed(ids, str(exc))
            except BaseException:
                conversation.failed(ids, BROKEN)
                raise
    finally:
        with contextlib.suppress(StoryRefused, OSError):
            conversation.let_go()
    return answers


def _answer(overseer: "Overseer", conversation: Conversation, book: StoryBook, ids: List[str]) -> None:
    data, problem, tried = conversation.read(), "", []
    now = [one["text"] for one in data["said"] if one["id"] in ids]
    before = [one for one in data["said"] if one["id"] not in ids and one["state"] in (ANSWERED, OPEN, ADDED, LEFT, REPLACED)][-MAX_TOLD:]
    guide = find_guide(overseer.config).path
    for _ in range(2):
        told = _ask(overseer, conversation, data["turns"], organize_request(book.read(), before=before, now=now, guide=guide, problem=problem), tried)
        try:
            # The plan may have gone on while the agent looked, so what it says is read for the plan as it is now
            conversation.answered(ids, read_answer(told.pop("text"), book.read()), **told)
            return
        except ProposalProblem as exc:
            problem = str(exc)
    raise NotAnswered(f"{name_of(told['agent'])} gave an answer that could not be used: {problem}")
