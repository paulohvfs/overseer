"""What the user tells the agents while they work: what waits for the next step, who got it, and what they answered.

The file belongs to the user and not to a run. So a message outlives the run that it was sent to, and one that nobody has
yet can be changed or taken back from the panel and from the terminal."""

from __future__ import annotations

import contextlib
import pathlib
import re
import secrets
import time
from typing import Any, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from .live import MAX_PROMPT_CHARS, QueuedPrompt, keep_json, project_dir, read_json
from .state import encodable, guard_for

MESSAGES_NAME = "messages.json"
MAX_KEPT = 40  # with an answer, or that nobody got. Those that wait are all kept.
MAX_REPLY_CHARS = 4000
# HANDED is between the two before and after it: the agent that works has it, and reads it when its present step ends.
WAITS, HANDED, TAKEN, ANSWERED, DROPPED = "waits", "handed", "taken", "answered", "dropped"
_REPLY_RE = re.compile(r"(?im)^[ \t>#*_-]*(?P<quoted>`)?OVERSEER_(?P<kind>REPLY|LATER)[*_]*:[ \t*_]*(?:(?P<number>\d{1,3})[ \t]*\|[ \t]*)?(?P<said>.+?)(?(quoted)`?)[ \t]*$")

Message = Dict[str, Any]


class MessageGone(Exception):
    """Why a message cannot be changed any more, in words for the user."""


def _message(data: Any) -> Optional[Message]:
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k] for k in ("id", "text")):
        return None
    turns = data.get("turns")
    return {
        "id": data["id"], "text": data["text"], "state": data["state"] if data.get("state") in (HANDED, TAKEN, ANSWERED, DROPPED) else WAITS,
        "at": float(data["at"]) if isinstance(data.get("at"), (int, float)) else 0.0, "ended": float(data["ended"]) if isinstance(data.get("ended"), (int, float)) else 0.0,
        "turns": [t for t in turns if isinstance(t, dict) and isinstance(t.get("provider"), str)] if isinstance(turns, list) else [],
        **{name: str(data.get(name) or "") for name in ("to", "role", "reply", "why")}, "story": data["story"] if type(data.get("story")) is int else 0,
    }


class Told:
    """What the user told the agents, wherever it is kept: here, or with a story as its comments. It waits, the agent that works
    has it, the agent reads it, and there is an answer."""

    @contextlib.contextmanager
    def _change(self) -> Iterator[List[Message]]:
        """All of them, oldest first. What is different after the block is kept."""
        raise NotImplementedError
        yield

    def _set(self, ids: Iterable[str], **what: Any) -> None:
        wanted = set(ids)
        if wanted:
            with self._change() as found:
                for one in found:
                    if one["id"] in wanted:
                        one.update(what)

    def hand(self, one_id: str) -> bool:
        """It goes to the agent that works now. False when the user took it back at the last moment."""
        with self._change() as found:
            one = next((m for m in found if m["id"] == one_id and m["state"] in (WAITS, HANDED)), None)
            if one is not None:
                one["state"] = HANDED
        return one is not None


class Messages(Told):
    def __init__(self, repo_root: pathlib.Path) -> None:
        self._directory = project_dir(repo_root)
        self._path = self._directory / MESSAGES_NAME if self._directory else None
        self._kept: List[Message] = []  # without a home directory, for as long as this program runs
        self._seen: Tuple[Any, List[Message]] = (None, [])
        self.elsewhere: Callable[[], Collection[int]] = tuple  # the stories that others are at, next to this one

    def all(self) -> List[Message]:
        """Oldest first."""
        if self._path is None:
            return [dict(m) for m in self._kept]
        try:
            info = self._path.stat()
        except OSError:
            return []
        stamp = (info.st_mtime_ns, info.st_ino, info.st_size)
        if self._seen[0] != stamp:  # the terminal asks many times a second how many there are
            data = read_json(self._path)
            told = data.get("messages") if isinstance(data, dict) else None
            self._seen = stamp, [m for m in map(_message, told if isinstance(told, list) else []) if m]
        return [dict(m) for m in self._seen[1]]

    @contextlib.contextmanager
    def _change(self) -> Iterator[List[Message]]:
        with guard_for(self._directory or pathlib.Path("messages")).hold():
            found = self.all()
            yield found
            old = [m["id"] for m in found if m["state"] in (ANSWERED, DROPPED)][:-MAX_KEPT]
            found = [m for m in found if m["id"] not in old]
            if self._path is not None:
                try:
                    keep_json(self._path, {"schema": 1, "messages": found})
                    return
                except OSError:
                    self._path = None  # they go on in memory: a message is not worth a run
            self._kept = found

    # --- What the user does

    def add(self, text: str, *, to: str = "", role: str = "", story: int = 0, first: bool = False) -> QueuedPrompt:
        """`story` is the one that the agent is at now: the message is for the work there. `first` puts it before the others that wait."""
        made = {"id": secrets.token_hex(6), "text": encodable(text.strip())[:MAX_PROMPT_CHARS], "to": to, "role": role, "story": story, "at": time.time(), "state": WAITS, "ended": 0.0, "turns": [], "reply": "", "why": ""}
        with self._change() as found:
            at = next((n for n, m in enumerate(found) if m["state"] == WAITS), len(found)) if first else len(found)
            found.insert(at, made)
        return _prompt(made)

    def edit(self, message_id: str, text: str, *, running: bool = True) -> None:
        with self._change() as found:
            _still(found, message_id, running)["text"] = encodable(text.strip())[:MAX_PROMPT_CHARS]

    def remove(self, message_id: str, *, running: bool = True) -> Message:
        """Takes back one that nobody has, or takes out of the list one that is over."""
        with self._change() as found:
            one = next((m for m in found if m["id"] == message_id), None)
            if one is None or one["state"] not in (ANSWERED, DROPPED):
                one = _still(found, message_id, running)
            found.remove(one)
        return one

    # --- What becomes of them

    def waiting(self, *, handed: bool = False) -> List[QueuedPrompt]:
        """With `handed` also those that an agent has, and did not read yet."""
        return [_prompt(m) for m in self.all() if m["state"] == WAITS or (handed and m["state"] == HANDED)]

    def waiting_here(self) -> List[QueuedPrompt]:
        """Those that the next step of this program may get."""
        return [_prompt(m) for m in self._for_here(self.all())]

    def _for_here(self, found: List[Message]) -> List[Message]:
        """What was written to an agent at a story that goes on elsewhere is for the next step there."""
        waits = [m for m in found if m["state"] == WAITS]
        elsewhere = self.elsewhere() if any(m["story"] for m in waits) else ()
        return [m for m in waits if m["story"] not in elsewhere]

    def take(self, *, alike: bool) -> List[QueuedPrompt]:
        """The next one that waits, for the agent that begins now. With `alike` also those after it that are for the same
        agent and role."""
        if not self.waiting_here():
            return []
        taken: List[Message] = []
        with self._change() as found:
            for one in self._for_here(found):
                if taken and (not alike or (one["to"], one["role"]) != (taken[0]["to"], taken[0]["role"])):
                    break
                one["state"] = TAKEN
                taken.append(one)
        return [_prompt(m) for m in taken]

    def given(self, message_id: str, turn: Mapping[str, Any]) -> None:
        """An agent begins a turn with it, or reads it in the middle of one."""
        with self._change() as found:
            for one in found:
                if one["id"] == message_id:
                    one.update(state=TAKEN, why="", turns=[*one["turns"], {**turn, "at": time.time()}][-20:])

    def wait_again(self, ids: Iterable[str], why: str = "") -> None:
        """Nobody could do what they ask, so the next step gets them. `why` is what the agent that had it says."""
        self._set(ids, state=WAITS, why=why[:MAX_REPLY_CHARS], reply="", ended=0.0)

    def drop(self, ids: Iterable[str], why: str) -> None:
        self._set(ids, state=DROPPED, why=why, ended=time.time())

    def answered(self, message_id: str, said: str) -> None:
        """Its turn is over, also when the agent said nothing about it."""
        self._set([message_id], state=ANSWERED, reply=said[:MAX_REPLY_CHARS], ended=time.time())

    def run_begins(self, but: Iterable[str] = ()) -> None:
        """What an earlier run had taken when it died goes to this one."""
        lost = [m["id"] for m in self.all() if m["state"] in (HANDED, TAKEN) and m["id"] not in set(but)]
        self.wait_again(lost)


def _prompt(message: Mapping[str, Any]) -> QueuedPrompt:
    return QueuedPrompt.of(message["text"], to=message["to"], role=message["role"], id=message["id"], story=message["story"])


def _still(found: List[Message], message_id: str, running: bool) -> Message:
    one = next((m for m in found if m["id"] == message_id), None)
    if one is None:
        raise MessageGone("this message is not in the list any more")
    if one["state"] in (HANDED, TAKEN) and running:
        raise MessageGone("an agent has this message already")
    if one["state"] in (ANSWERED, DROPPED):
        raise MessageGone("this message was answered already" if one["state"] == ANSWERED else "this message does not wait any more")
    return one


# --- What the agents are asked, and what they answer ------------------------------------------------------------------


_ANSWER = "The user reads it as your answer: write it in the language of the message, in one to three plain sentences, and say what you did about it, or why not, or what the answer is when it was a question."
HOW_TO_REPLY = f"When you are done, answer the user in a line of its own: `OVERSEER_REPLY: <answer>`. {_ANSWER}\n\n"


def as_instruction(prompts: Sequence[str]) -> str:
    """The messages as the user wrote them, and how to answer."""
    if len(prompts) == 1:
        return f"- {prompts[0]}\n\n{HOW_TO_REPLY}".rstrip()
    numbered = "\n".join(f"{n}. {prompt}" for n, prompt in enumerate(prompts, 1))
    return f"{numbered}\n\nWhen you are done, answer each of them in a line of its own: `OVERSEER_REPLY: <its number> | <answer>`. {_ANSWER}"


def meanwhile(prompt: str, number: int, *, reads_only: bool, comment: bool = False) -> str:
    """A message for an agent in the middle of its turn."""
    parts = [
        "The user comments on the story while you work on it. What they ask for there is part of it:" if comment else "The user says this to you while you work:",
        prompt,
        f"First answer in a line of its own, before you go on: `OVERSEER_REPLY: {number} | <answer>`. {_ANSWER.replace('say what you did about it', 'say what you do about it')}",
        "Then go on with what you were doing. Where the message changes that, the message counts.",
    ]
    if reads_only:
        parts[3] = (
            "Then go on with what you were doing. This turn only reads, so change no file for it: when the message asks for a change that you cannot make here, "
            f"write `OVERSEER_LATER: {number} | <to the user, one sentence: who gets it>` in place of the answer, and the next step gets it."
        )
    return "\n\n".join(parts)


def replies_apart(text: str) -> Tuple[str, List[Tuple[str, int, str]]]:
    """What an agent said without the lines that are for the user, and those: "reply" or "later", the number of the message,
    and the words."""
    found: List[Tuple[str, int, str]] = []
    for match in _REPLY_RE.finditer(text):
        said = match["said"].strip().rstrip("*_").strip()
        if said and not re.fullmatch(r"<[^>]*>", said):
            found.append((match["kind"].lower(), int(match["number"] or 0), said))
    return _REPLY_RE.sub("", text), found


def replies_in(text: str) -> Dict[int, str]:
    found: Dict[int, List[str]] = {}
    for kind, number, said in replies_apart(text)[1]:
        if kind == "reply":
            found.setdefault(number, []).append(said)
    return {number: "\n\n".join(said) for number, said in found.items()}
