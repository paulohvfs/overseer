"""The comments on a story: what the user writes on it, what a reviewer found and what came of each finding, and what an agent
that built another story leaves for whoever builds this one.

They are kept with the story. A comment of the user is part of it, so it is not delivered before an agent has read them all."""

from __future__ import annotations

import re
import secrets
import time
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .live import QueuedPrompt
from .state import encodable
from .words import name_of

if TYPE_CHECKING:
    from .stories import StoryBook

USER = "user"
COMMENT, NOTE, REVIEW = "comment", "note", "review"
WAITS, HANDED, READ = "waits", "handed", "read"  # of the user's. HANDED: the agent that works has it, and reads it when its present step ends.
FIXED, LEFT = "fixed", "left"  # what the author did about a finding
MAX_COMMENTS = 100
MAX_COMMENT = 4000  # of the user
MAX_SAID = 20_000  # of an agent: a review without a line for each finding is kept as it is
MAX_FINDINGS = 40
MAX_NOTES = 5  # that one turn may leave
_LINE_RE = re.compile(r"(?im)^[ \t>#*_-]*(?P<quoted>`)?OVERSEER_(?P<kind>NOTE|FINDING|FIXED|LEFT)[*_]*:[ \t*_]*(?P<said>.+?)(?(quoted)`?)[ \t]*$")
_NUMBER_RE = re.compile(r"#?(\d{1,6})(?:[ \t]*\|[ \t]*|[:.,]?[ \t]+)(?=\S)")

Comment = Dict[str, Any]


def _text(value: Any) -> str:
    return encodable(str(value or "")).replace("\0", "").strip()[:MAX_SAID]


def _comment(raw: Any) -> Optional[Comment]:
    if not isinstance(raw, dict) or not all(isinstance(raw.get(name), str) and raw[name] for name in ("id", "by")):
        return None
    found = [one for one in raw["found"] if isinstance(one, dict) and one.get("text")] if isinstance(raw.get("found"), list) else []
    return {
        "id": raw["id"], "by": raw["by"], "kind": raw["kind"] if raw.get("kind") in (NOTE, REVIEW) else COMMENT, "state": raw["state"] if raw.get("state") in (WAITS, HANDED) else READ,
        **{name: _text(raw.get(name)) for name in ("text", "reader", "reply", "why")},
        **{name: float(raw[name]) if isinstance(raw.get(name), (int, float)) else 0.0 for name in ("at", "replied")},
        "from": raw["from"] if type(raw.get("from")) is int else 0,  # of a note: the story that its agent was building
        "meanwhile": raw.get("meanwhile") is True,  # it was read in the middle of a turn, and not before it
        "over": raw.get("over") is True,  # of a review: a later one approved the story
        "found": [{"text": _text(one["text"]), "did": one["did"] if one.get("did") in (FIXED, LEFT) else "", "said": _text(one.get("said")), "by": str(one.get("by") or "")} for one in found[:MAX_FINDINGS]],
    }


def comments_in(raw: Any) -> List[Comment]:
    return [one for one in map(_comment, raw if isinstance(raw, list) else []) if one][-MAX_COMMENTS:]


def new_comment(by: str, text: str, **what: Any) -> Comment:
    made = _comment({"id": secrets.token_hex(6), "by": by, "text": text, "at": time.time(), **what})
    assert made is not None
    return made


def unread(story: Mapping[str, Any]) -> List[Comment]:
    """What the user wrote on it, and no agent has read."""
    return [one for one in story["comments"] if one["by"] == USER and one["state"] != READ]


def how_many(story: Mapping[str, Any]) -> int:
    return len(story["comments"]) + sum(bool(one["reply"]) for one in story["comments"])


def last_review(story: Mapping[str, Any]) -> Optional[Comment]:
    """The one that sent the story back, unless it was approved after that."""
    found = next((one for one in reversed(story["comments"]) if one["kind"] == REVIEW), None)
    return found if found and not found["over"] else None


class Comments:
    """Those of one story, for the agents that work on it. The first five are what `Talk` needs of its messages too."""

    def __init__(self, book: "StoryBook", number: int) -> None:
        self._book, self._number = book, number
        self._seen: Tuple[Any, List[QueuedPrompt]] = (None, [])

    def waiting(self) -> List[QueuedPrompt]:
        stamp = self._book.stamp()
        if self._seen[0] != stamp:  # it is asked many times a second while an agent works
            story = next((s for s in self._book.read()["stories"] if s["id"] == self._number), None)
            self._seen = stamp, [QueuedPrompt.of(one["text"], id=one["id"]) for one in unread(story)] if story else []
        return self._seen[1]

    def _set(self, ids: Iterable[str], **what: Any) -> None:
        with self._book.on(self._number) as story:
            for one in story["comments"]:
                if one["id"] in set(ids):
                    one.update(what)

    def given(self, ids: Sequence[str], turn: Mapping[str, Any], *, meanwhile: bool = False) -> None:
        self._set(ids, state=READ, reader=str(turn.get("provider") or ""), meanwhile=meanwhile, why="")

    def hand(self, comment_id: str) -> bool:
        """It goes to the agent that works now. False when the user took it back at the last moment."""
        with self._book.on(self._number) as story:
            one = next((c for c in unread(story) if c["id"] == comment_id), None)
            if one is not None:
                one["state"] = HANDED
        return one is not None

    def wait_again(self, ids: Iterable[str], why: str = "") -> None:
        self._set(ids, state=WAITS, reader="", why=_text(why), reply="", replied=0.0)

    def answered(self, ids: Sequence[str], replies: Mapping[int, str]) -> None:
        for place, comment_id in enumerate(ids, 1):
            said = _text(replies.get(place) or replies.get(0))
            if said:
                self._set([comment_id], reply=said, replied=time.time())

    def reviewed(self, provider: str, answer: str, *, approved: bool, otherwise: str = "") -> None:
        """A review is over. One that sends the story back becomes a comment, with `otherwise` when it has no line for each finding."""
        with self._book.on(self._number) as story:
            before = last_review(story)
            if approved:
                if before:
                    before["over"] = True
                return
            found = [{"text": said} for said in _said("FINDING", answer)]
            if found or otherwise.strip():
                story["comments"].append(new_comment(provider, "" if found else otherwise, kind=REVIEW, found=found))

    def resolved(self, provider: str, answer: str) -> None:
        """What the author did about the findings of the last review."""
        did = [(n, state, said) for state in (FIXED, LEFT) for n, said in _numbered(state.upper(), answer)]
        if not did:
            return
        with self._book.on(self._number) as story:
            found = (last_review(story) or {"found": []})["found"]
            for n, state, said in did:
                if 1 <= n <= len(found):
                    found[n - 1].update(did=state, said=said, by=provider)


# --- What the agents write ---------------------------------------------------------------------------------------------


def _said(kind: str, text: str) -> List[str]:
    """What the lines of this kind say, without the number that some put before it."""
    found = [re.sub(r"\A`([^`]+)`\Z", r"\1", m["said"].strip().rstrip("*_").strip()) for m in _LINE_RE.finditer(text) if m["kind"].upper() == kind]
    return [said for said in found if said and not re.match(r"(?:#?\S+[ \t]*\|?[ \t]*)?<[^>]*>$", said)]  # as in what it was asked


def _numbered(kind: str, text: str) -> List[Tuple[int, str]]:
    found = [(_NUMBER_RE.match(said), said) for said in _said(kind, text)]
    return [(int(number[1]), said[number.end():]) for number, said in found if number]


def notes_in(text: str) -> List[Tuple[int, str]]:
    """What a turn leaves for other stories: the number of each, and the words."""
    return _numbered("NOTE", text)[:MAX_NOTES]


# --- What they are told ------------------------------------------------------------------------------------------------


NOTE_RULE = (
    " What whoever builds one of these has to know, and will not see from the code by themselves, goes into a line of its own: `OVERSEER_NOTE: #12 | <one to three sentences for them>`. "
    "It is for what saves them a mistake or work that is done already, so most turns have none, and it is no report of what you did."
)
FINDING_RULE = (
    " When you reject the work, say each Critical or Important issue once more in a line of its own before the verdict, in the order from above: `OVERSEER_FINDING: <what is wrong and when one sees it, in one or two plain sentences for the user, without code>`. "
    "They are in the language of the story."
)
_RESOLVE = (
    "Say what became of each, in a line of its own: `OVERSEER_FIXED: <its number> | <what is different now>`. When one is wrong, or asks for what the story does not need, you may leave it: "
    "`OVERSEER_LEFT: <its number> | <why>`. The reviewer reads that reason and decides. The user reads these lines too: one plain sentence each, in the language of the story."
)


def _points(texts: Iterable[str], signs: Optional[Iterable[str]] = None) -> str:
    signs = iter(signs) if signs is not None else None
    found = []
    for text in texts:
        sign = next(signs) if signs is not None else "-"
        found.append(f"{sign} " + text.replace("\n", f"\n{' ' * (len(sign) + 1)}"))
    return "\n".join(found)


def told_to_builder(story: Mapping[str, Any], titles: Mapping[int, str]) -> List[str]:
    """What is part of the goal. The comments that no agent has read yet come with how to answer them: see `to_answer`."""
    notes = [f"{name_of(one['by'])}{f', from “{titles[number]}”' if (number := one['from']) in titles else ''}: {one['text']}" for one in story["comments"] if one["kind"] == NOTE]
    parts = said_by_user(story, replies=True)
    if notes:
        parts.append("Agents that built other stories left these notes for whoever builds this one. They are hints and no part of the story, so check that they still hold:\n\n" + _points(notes))
    last = last_review(story)
    if last and any(not one["did"] for one in last["found"]):
        parts.append("The last review sent it back, and some of its findings have no answer yet:\n\n" + to_resolve(story, but_done=True))
    return parts


def said_by_user(story: Mapping[str, Any], *, replies: bool = False) -> List[str]:
    said = [one["text"] + (f"\n(An agent answered: {one['reply']})" if replies and one["reply"] else "") for one in story["comments"] if one["by"] == USER and one["state"] == READ]
    return ["The user commented on it. What they ask for there is part of the story, and a later comment counts more than an earlier one:\n\n" + _points(said)] if said else []


def to_resolve(story: Mapping[str, Any], *, but_done: bool = False) -> str:
    """The findings by their number, and how to say what became of each."""
    last = last_review(story)
    found = [(n, one["text"]) for n, one in enumerate(last["found"], 1) if not (but_done and one["did"])] if last else []
    return f"{_points([text for _, text in found], [f'{n}.' for n, _ in found])}\n\n{_RESOLVE}" if found else ""


def left_as_it_is(story: Mapping[str, Any]) -> List[str]:
    """For the reviewer: the findings that the author did not follow, and why. What the author says to have fixed is not
    told: a review goes by the code."""
    last = last_review(story)
    return [f"{one['text']}\nThe author: {one['said']}" for one in (last["found"] if last else []) if one["did"] == LEFT]


def to_answer(comments: Sequence[Tuple[int, str]]) -> List[str]:
    """The comments that the agent is the first to read, each with its number."""
    if not comments:
        return []
    return [
        "- The user commented on the story, and you are the first to read it. What they ask for is part of the story. Answer each comment in a line of its own when you are done: `OVERSEER_REPLY: <its number> | <what you did about it, or why not, or the answer to a question, in one to three plain sentences in the language of the comment>`.",
        *(f"  {n}. " + text.replace("\n", "\n     ") for n, text in comments),
    ]
