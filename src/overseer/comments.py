"""The comments on a story: what the user writes on it, what a reviewer found and what came of each finding, what an agent that
built another story leaves for whoever builds this one, and what one said that looked at why the review keeps sending it back.

They are kept with the story. A comment of the user is part of it, so it is not delivered before an agent has read them all."""

from __future__ import annotations

import contextlib
import re
import secrets
import time
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from .live import QueuedPrompt
from .messages import HANDED, WAITS, Told
from .state import encodable
from .words import name_of

if TYPE_CHECKING:
    from .stories import StoryBook

USER = "user"
COMMENT, NOTE, REVIEW, LOOK = "comment", "note", "review", "look"  # look: see `mediate`
READ = "read"  # of the user's, after WAITS and HANDED. Those of an agent are nothing else.
FIXED, LEFT = "fixed", "left"  # what the author did about a finding
REJECTIONS = 3  # in a row, before somebody has to look at why
MAX_COMMENTS = 100
MAX_COMMENT = 4000  # of the user
MAX_SAID = 20_000  # of an agent: a review without a line for each finding is kept as it is
MAX_FINDINGS = 40
MAX_NOTES = 5  # that one turn may leave
_LINE_RE = re.compile(r"(?im)^[ \t>#*_-]*(?P<quoted>`)?OVERSEER_(?P<kind>NOTE|FINDING|FIXED|LEFT)[*_]*:[ \t*_]*(?P<said>.+?)(?(quoted)`?)[ \t]*$")
_NUMBER_RE = re.compile(r"#?(\d{1,6})(?:[ \t]*\|[ \t]*|[:.,]?[ \t]+)(?=\S)")

Comment = Dict[str, Any]


def text_of(value: Any, limit: int = MAX_SAID) -> str:
    return encodable(str(value or "")).replace("\0", "").strip()[:limit]


def _comment(raw: Any) -> Optional[Comment]:
    if not isinstance(raw, dict) or not all(isinstance(raw.get(name), str) and raw[name] for name in ("id", "by")):
        return None
    found = [one for one in raw["found"] if isinstance(one, dict) and one.get("text")] if isinstance(raw.get("found"), list) else []
    return {
        "id": raw["id"], "by": raw["by"], "kind": raw["kind"] if raw.get("kind") in (NOTE, REVIEW, LOOK) else COMMENT, "state": raw["state"] if raw.get("state") in (WAITS, HANDED) else READ,
        **{name: text_of(raw.get(name)) for name in ("text", "reader", "reply", "why", "choice", "how", "instead_of")},  # the last three are of a look: instead_of is who does not go on with it
        **{name: float(raw[name]) if isinstance(raw.get(name), (int, float)) else 0.0 for name in ("at", "replied")},
        "from": raw["from"] if type(raw.get("from")) is int else 0,  # of a note: the story that its agent was building
        "meanwhile": raw.get("meanwhile") is True,  # it was read in the middle of a turn, and not before it
        "over": raw.get("over") is True,  # of a review, or a look: a later review approved the story
        "later": [text_of(title) for title in raw["later"] if isinstance(title, str)] if isinstance(raw.get("later"), list) else [],  # of a look: what it took out of the story
        "found": [{"text": text_of(one["text"]), "did": one["did"] if one.get("did") in (FIXED, LEFT) else "", "said": text_of(one.get("said")), "by": str(one.get("by") or "")} for one in found[:MAX_FINDINGS]],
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


def since_approved(story: Mapping[str, Any]) -> List[Comment]:
    """What was said since a review approved it, or all of it."""
    last = max((n for n, one in enumerate(story["comments"]) if one["over"]), default=-1)
    return list(story["comments"][last + 1:])


def rejections(story: Mapping[str, Any]) -> List[Comment]:
    """The reviews that sent it back since then."""
    return [one for one in since_approved(story) if one["kind"] == REVIEW]


def who_helps(story: Mapping[str, Any]) -> str:
    """Who has to see to a story that a review has just sent back: LOOK for an agent that finds out why, the USER, or "" for
    nobody yet. The agent is asked once. When its word does not help either, it is up to the user, whose own word begins the
    count anew."""
    times = 0
    for one in reversed(since_approved(story)):
        if one["by"] == USER or one["at"] <= story["answered"]:
            break
        if one["kind"] == LOOK:
            return USER if times else ""
        times += one["kind"] == REVIEW
    return "" if times < REJECTIONS else USER if last_look(story) else LOOK


def last_look(story: Mapping[str, Any]) -> Optional[Comment]:
    return next((one for one in reversed(story["comments"]) if one["kind"] == LOOK), None)


class Comments(Told):
    """Those of one story, for the agents that work on it."""

    def __init__(self, book: "StoryBook", number: int) -> None:
        self._book, self._number = book, number
        self._seen: Tuple[Any, List[QueuedPrompt]] = (None, [])

    @contextlib.contextmanager
    def _change(self) -> Iterator[List[Comment]]:
        with self._book.on(self._number) as story:
            yield story["comments"]

    def waiting(self) -> List[QueuedPrompt]:
        stamp = self._book.stamp()
        if self._seen[0] != stamp:  # it is asked many times a second while an agent works
            story = next((s for s in self._book.read()["stories"] if s["id"] == self._number), None)
            self._seen = stamp, [QueuedPrompt.of(one["text"], id=one["id"]) for one in unread(story)] if story else []
        return self._seen[1]

    def given(self, comment_id: str, turn: Mapping[str, Any]) -> None:
        self._set([comment_id], state=READ, reader=str(turn.get("provider") or ""), meanwhile=turn.get("meanwhile") is True, why="")

    def wait_again(self, ids: Iterable[str], why: str = "") -> None:
        self._set(ids, state=WAITS, reader="", why=text_of(why), reply="", replied=0.0)

    def answered(self, comment_id: str, said: str) -> None:
        if text_of(said):
            self._set([comment_id], reply=text_of(said), replied=time.time())

    def reviewed(self, provider: str, answer: str, *, approved: bool, otherwise: str = "") -> None:
        """A review is over. One that sends the story back becomes a comment, with `otherwise` when it has no line for each finding."""
        with self._book.on(self._number) as story:
            before = last_review(story)
            if approved:
                if before:
                    before["over"] = True
                    for one in story["comments"]:
                        one["over"] = one["over"] or one["kind"] == LOOK
                return
            found = [{"text": said} for said in _said("FINDING", answer)]
            if found or otherwise.strip():
                story["comments"].append(new_comment(provider, "" if found else otherwise, kind=REVIEW, found=found))

    def looked(self, provider: str, why: str, **what: Any) -> None:
        with self._book.on(self._number) as story:
            story["comments"].append(new_comment(provider, why, kind=LOOK, **what))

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


def told_to_builder(story: Mapping[str, Any], titles: Mapping[int, str], *, findings: bool = True) -> List[str]:
    """What is part of the goal. The comments that no agent has read yet come with how to answer them: see `to_answer`."""
    notes = [f"{name_of(one['by'])}{f', from “{titles[number]}”' if (number := one['from']) in titles else ''}: {one['text']}" for one in story["comments"] if one["kind"] == NOTE]
    parts = said_by_user(story, replies=True)
    if notes:
        parts.append("Agents that built other stories left these notes for whoever builds this one. They are hints and no part of the story, so check that they still hold:\n\n" + _points(notes))
    last = last_review(story)
    if findings and last and any(not one["did"] for one in last["found"]):
        parts.append("The last review sent it back, and some of its findings have no answer yet:\n\n" + to_resolve(story, but_done=True))
    return parts


def said_by_user(story: Mapping[str, Any], *, replies: bool = False) -> List[str]:
    said = [one["text"] + (f"\n(An agent answered: {one['reply']})" if replies and one["reply"] else "") for one in story["comments"] if one["by"] == USER and one["state"] == READ]
    return ["The user commented on it. What they ask for there is part of the story, and a later comment counts more than an earlier one:\n\n" + _points(said)] if said else []


def said_by_look(story: Mapping[str, Any], *, review: bool) -> List[str]:
    """What the agent decided that looked at why the review keeps sending it back, for the next one that builds it or reviews it."""
    look = last_look(story)
    if not look:
        return []
    parts, who = [], name_of(look["by"])
    if look["how"]:
        said = (
            f"The review sent it back several times, so {who} looked at why, and gave the author the instruction below. It settles what the author and the reviews did not agree on, so do not ask for the opposite of it. "
            "It does not say that the work is right: that is for you to judge, as always." if review else
            f"The review sent it back several times, so {who} looked at why. Go on as it says below. That counts more than what the reviews before it found, and less than what the user says."
        )
        parts.append(f"{said}\n\n" + "\n".join(f"> {line}".rstrip() for line in look["how"].splitlines()))
    if look["later"]:
        parts.append(
            f"{who} found that these faults were there before this story. They are ideas of their own now and no part of it, so {'they are no reason to send it back' if review else 'leave them as they are'}:\n\n{_points(look['later'])}"
        )
    return parts


def to_resolve(story: Mapping[str, Any], *, but_done: bool = False) -> str:
    """The findings by their number, and how to say what became of each."""
    last = last_review(story)
    found = [(n, one["text"]) for n, one in enumerate(last["found"], 1) if not (but_done and one["did"])] if last else []
    return f"{_points([text for _, text in found], [f'{n}.' for n, _ in found])}\n\n{_RESOLVE}" if found else ""


def without_findings(answer: str) -> str:
    """A review for an author who gets its lines about the findings by number too."""
    return _LINE_RE.sub(lambda line: "" if line["kind"].upper() == "FINDING" else line[0], answer).strip()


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
