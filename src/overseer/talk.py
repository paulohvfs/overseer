"""The messages of the user that the turn of now has: those that it began with, and those that its agent reads while it
works. The agent names one of them by its number, which is its place here. The comments on the story that is built are
among them."""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Union

from .comments import Comments
from .events import Hooks
from .live import QueuedPrompt
from .messages import Messages, meanwhile
from .words import name_of


class Talk:
    def __init__(self, messages: Messages, began_with: Iterable[str] = (), *, comments: Optional[Comments] = None, tell: Callable[[str, str], None] = lambda text, about: None, remember: Callable[[str], None] = lambda text: None) -> None:
        self._messages, self._comments = messages, comments
        self._commented: Dict[str, str] = {}  # which of the places are comments, and what they say
        self._tell, self._remember = tell, remember
        self.places = [one for one in began_with if one]  # an empty one had a message that another step gets
        self._on_the_way: Dict[str, str] = {}
        self._answered: Set[str] = set()
        self._not_here: Set[str] = set()  # the agent said that the next step gets them
        self._turn: Mapping[str, Any] = {}
        self._listens = self._writes = False
        self.added: List[str] = []  # what the agent read while it worked: it is part of its task

    @property
    def ids(self) -> List[str]:
        return [one for one in self.places if one]

    @property
    def unanswered(self) -> List[str]:
        return [one for one in self.ids if one not in self._answered]

    def add(self, ids: Iterable[str]) -> None:
        self.places += [one for one in ids if one and one not in self.places]

    def comments(self) -> List[Tuple[int, str]]:
        """Those that nobody has read, for the agent that begins now: the number of each, and what it says."""
        for one in self._comments.waiting() if self._comments else ():
            self._commented[one.id] = str(one)
            self.add([one.id])
        return [(n, self._commented[one]) for n, one in enumerate(self.places, 1) if one in self._commented and one not in self._answered]

    def _of(self, one: str) -> Union[Messages, Comments]:
        return self._comments if self._comments and one in self._commented else self._messages

    def answer(self, replies: Mapping[int, str]) -> List[str]:
        """The turn is over, with these answers: by the number of the message, or by 0 for those that got none of their own.
        Returns what was said."""
        for one in self.unanswered:
            # Without a number it may be about the message that came with a comment
            said = replies.get(self.places.index(one) + 1) or ("" if one in self._commented and len(self.ids) > 1 else replies.get(0))
            self._of(one).answered([one], {0: said or ""})
        return [replies[number] for number in sorted(replies)]

    def drop(self, why: str) -> None:
        """Nobody answers them any more. A comment stays with its story, for the next agent that works on it."""
        self._messages.drop([one for one in self.unanswered if one not in self._commented], why)
        if self._comments:
            self._comments.wait_again([one for one in self.unanswered if one in self._commented])

    def wait_again(self) -> None:
        """The next step gets them, also one with an answer: what it asks for is not there."""
        for one in self.ids:
            self._of(one).wait_again([one])

    # --- While an agent works

    def begins(self, turn: Mapping[str, Any], *, listens: bool, writes: bool) -> Hooks:
        """An agent begins with what is here. It may be another one after the first, which could not go on."""
        self._turn, self._listens, self._writes = turn, listens, writes
        for one in self.unanswered:
            self._of(one).given([one], turn)
        return Hooks(said=self._said, heard=self._heard, refused=self._refused, replied=self._replied)

    def ends(self) -> None:
        """What it did not come to read goes to the next step."""
        self._listens = False
        for message_id in list(self._on_the_way):
            self._refused(message_id)

    def takes(self, prompt: QueuedPrompt) -> bool:
        """Whether the agent that works reads this one now. A turn that only reads gets no more than what is for its agent:
        the rest is most likely work, and it can do none."""
        for_it = prompt.to == self._turn.get("provider") or (not prompt.to and self._writes)
        return self._listens and for_it and prompt.role in ("", self._turn.get("role")) and prompt.id not in self._not_here

    def _said(self) -> List[Tuple[str, str]]:
        found: List[Tuple[str, str]] = []
        for one in self._messages.waiting():
            if self.takes(one) and self._messages.hand(one.id):
                self.places.append(one.id)
                self._on_the_way[one.id] = str(one)
                found.append((one.id, meanwhile(one, len(self.places), reads_only=not self._writes)))
        for one in self._comments.waiting() if self._comments and self._listens else ():
            if one.id not in self.places and one.id not in self._not_here and self._comments and self._comments.hand(one.id):
                self.places.append(one.id)
                self._on_the_way[one.id] = self._commented[one.id] = str(one)
                found.append((one.id, meanwhile(one, len(self.places), reads_only=not self._writes, comment=True)))
        return found

    def _heard(self, message_id: str) -> None:
        text = self._on_the_way.pop(message_id, "")
        if text:
            if self._comments and message_id in self._commented:
                self._comments.given([message_id], self._turn, meanwhile=True)
            else:
                self._messages.given([message_id], self._turn)
            self.added.append(text)
            self._remember(text)
            self._tell(f"{name_of(str(self._turn.get('provider')))} reads your {'comment' if message_id in self._commented else 'message'} now", "")

    def _refused(self, message_id: str) -> None:
        if self._on_the_way.pop(message_id, ""):
            self._leave(message_id)

    def _leave(self, message_id: str, why: str = "") -> None:
        self._not_here.add(message_id)
        self.places[self.places.index(message_id)] = ""
        self._of(message_id).wait_again([message_id], why)

    def _replied(self, kind: str, number: int, said: str) -> None:
        """Without a number it is for the one that has no answer yet. With more than one of those, the end of the turn tells."""
        there = self.places[number - 1 : number] if number else self.unanswered if len(self.unanswered) == 1 else []
        message_id = there[0] if there else ""
        if not message_id:
            return
        if kind == "later":
            text = self._commented.get(message_id) or next((m["text"] for m in self._messages.all() if m["id"] == message_id), "")
            if text in self.added:
                self.added.remove(text)
            self._leave(message_id, said)
            return
        self._of(message_id).answered([message_id], {0: said})
        self._answered.add(message_id)
        self._tell(f"{name_of(str(self._turn.get('provider')))} answered you: {said}", "reply")
