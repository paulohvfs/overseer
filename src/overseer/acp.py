"""An agent that is an Agent Client Protocol server: JSON-RPC on its stdin and stdout, one message to a line. Devin is one.

What Overseer needs of it is small: one session for each turn, one prompt in it, what it does meanwhile, and an answer to
its questions, since nobody is there to press a button."""

from __future__ import annotations

import json
import pathlib
import re
import time
from typing import Any, Dict, List, Mapping, Optional, TextIO

from .events import LIVE_LINE, SAID_MARK, TOOL_MARK, Hooks, _Events, _iso, _step_details, _step_note, _tool_label

_CHANGES = ("edit", "delete", "move")  # the kinds of a tool that changes files
_TOOLS = {"read": "Read", "edit": "Edit", "execute": "Bash", "search": "Grep", "fetch": "WebFetch"}
# Why a turn stopped, for who reads the reason of a failure: see `providers.classify_output`.
_LIMIT = re.compile(r"exhausted|(?:rate|usage|quota|model|subscription)_?limit", re.I)
_LOGIN = re.compile(r"auth_?required|unauthenticated", re.I)
_SAID_NOTHING = re.compile(r"without a(?:n answer| response)|empty response", re.I)
_GO_ON = "You ended your turn without an answer. Go on where you were, and end with the answer that you were asked for."
_STOPS = {"max_tokens": "its answer became too long", "max_turn_requests": "it took too many steps", "refusal": "it refused the request", "cancelled": "it was cancelled"}


def _own_words(meta: object) -> List[str]:
    """The short words in what an agent adds to a message of the protocol, where Devin says how a turn ended."""
    if isinstance(meta, dict):
        return [word for value in meta.values() for word in _own_words(value)]
    return [meta] if isinstance(meta, str) and re.fullmatch(r"[a-z_]{4,40}", meta) else []


class AcpEvents(_Events):
    HELLO, SESSION, MODE, TURN, AGAIN = 1, 2, 3, 4, 5

    def __init__(self, printed: TextIO, log_path: pathlib.Path, hooks: Optional[Hooks] = None, *, cwd: str = "", mode: str = "", writes: bool = False) -> None:
        super().__init__(printed, log_path, hooks)
        self._cwd, self._mode, self._writes, self._prompt = cwd, mode, writes, ""
        self._chunks: List[str] = []  # of the message that it says now
        self._message: object = None
        self._last = ""  # what it said last, which is the answer
        self._calls: Dict[str, Dict[str, Any]] = {}  # of its tools: what is known of each one that is not over
        self._means = ""  # what stopped it, when it says so before the turn ends
        self._works = False  # its model said or did something

    # --- What goes to it

    def _start(self, prompt: str) -> None:
        self._prompt = prompt
        able = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}  # it does that itself
        self._ask(self.HELLO, "initialize", {"protocolVersion": 1, "clientCapabilities": able, "clientInfo": {"name": "overseer", "title": "Overseer", "version": "1"}})

    def _ask(self, number: int, method: str, params: Mapping[str, Any]) -> None:
        if self._mouth is not None:
            self._mouth.say({"jsonrpc": "2.0", "id": number, "method": method, "params": params})

    def _begin(self, number: int = TURN, text: str = "") -> None:
        self._ask(number, "session/prompt", {"sessionId": self._session, "prompt": [{"type": "text", "text": text or self._prompt}]})

    def _go_on(self) -> List[str]:
        """Its model ended the turn and said nothing. It still knows what it did, and nobody else would."""
        self._begin(self.AGAIN, _GO_ON)
        return [*self._message_ends(), *self._say(""), "It ended its turn without an answer, so it is asked to go on"]

    def _decide(self, number: object, method: str, params: Mapping[str, Any]) -> None:
        """A question of the agent. It may do its work, and one that only reads may not change files."""
        if self._mouth is None:
            return
        answer: Dict[str, Any] = {"error": {"code": -32601, "message": "Overseer does not do this"}}
        if method == "session/request_permission":
            call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            kind = call.get("kind") or self._calls.get(str(call.get("toolCallId")), {}).get("kind")
            wanted = ("allow_once", "allow_always") if self._writes or kind not in _CHANGES else ("reject_once", "reject_always")
            options = {option.get("kind"): option.get("optionId") for option in params.get("options") or () if isinstance(option, dict)}
            chosen = next((options[name] for name in wanted if options.get(name)), None)
            answer = {"result": {"outcome": {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}}}
        self._mouth.say({"jsonrpc": "2.0", "id": number, **answer})

    # --- What comes from it

    def is_silent(self) -> bool:
        return not self._works

    def answer(self) -> str:
        return "".join(self._chunks).strip() or self._last

    def _ending(self) -> List[str]:
        notes = self._message_ends()
        if self._said and self._said in " ".join(self._last.split()):
            self._said = ""
        return [*notes, *self._say("")]

    def notes_of(self, line: str) -> List[str]:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return []
        if not isinstance(event, dict):
            return []
        method, params = event.get("method"), event.get("params")
        if not isinstance(method, str):
            return self._response(event)
        told = params if isinstance(params, dict) else {}
        if "id" in event:
            self._decide(event["id"], method, told)
        elif method == "session/update" and told.get("sessionId") == self._session and isinstance(told.get("update"), dict):
            return self._update(told["update"])
        return []

    def _response(self, event: Dict[str, Any]) -> List[str]:
        number, result, error = event.get("id"), event.get("result"), event.get("error")
        if number not in (self.HELLO, self.SESSION, self.MODE, self.TURN, self.AGAIN):
            return []
        if isinstance(error, dict) and number == self.TURN and self._mouth is not None and _SAID_NOTHING.search(str(error.get("message"))):
            return self._go_on()
        if isinstance(error, dict) and number != self.MODE:  # without the mode it asks for each step, and gets an answer
            return self._fail(error.get("message"), _own_words(error.get("data")))
        found = result if isinstance(result, dict) else {}
        if number == self.HELLO:
            self._ask(self.SESSION, "session/new", {"cwd": self._cwd, "mcpServers": []})
        elif number == self.SESSION:
            self._session = str(found.get("sessionId") or "")
            if self._mode:
                self._ask(self.MODE, "session/set_mode", {"sessionId": self._session, "modeId": self._mode})
            else:
                self._begin()
            return [LIVE_LINE, f"session id: {self._session}"]
        elif number == self.MODE:
            self._begin()
        elif not self._over:
            stopped, words = str(found.get("stopReason") or ""), _own_words(found.get("_meta"))
            if stopped in _STOPS or (not self.answer() and (self._means or self._meaning(words))):
                return self._fail(_STOPS.get(stopped), words)
            self._over = True
            notes = self._ending()
            self.close()
            return notes
        return []

    @staticmethod
    def _meaning(words: List[str]) -> str:
        told = " ".join(words)
        return "usage limit reached" if _LIMIT.search(told) else "authentication failed" if _LOGIN.search(told) else ""

    def _fail(self, message: object, words: List[str]) -> List[str]:
        said, means = " ".join(str(message or "").split()), self._meaning(words) or self._means
        self.error = ": ".join(filter(None, (means, said))) or "it did not say why it stopped"
        self._over = True
        self.close()
        return [*self._message_ends(), *self._say(""), f"ERROR: {self.error}"]

    def _update(self, update: Dict[str, Any]) -> List[str]:
        kind, content = update.get("sessionUpdate"), update.get("content")
        text = content.get("text") if isinstance(content, dict) else None
        self._works = self._works or kind in ("agent_thought_chunk", "agent_message_chunk", "tool_call", "tool_call_update")
        if kind == "agent_thought_chunk":  # never its answer, so it is not held back
            thought = " ".join(text.split()) if isinstance(text, str) else ""
            return [*self._message_ends(), *self._say(""), f"{SAID_MARK}{thought[:2000]}"] if thought else []
        if kind == "agent_message_chunk":
            notes = self._message_ends() if update.get("messageId") != self._message else []
            self._message = update.get("messageId")
            if isinstance(text, str):
                self._chunks.append(text)
            return notes
        if kind in ("tool_call", "tool_call_update"):
            return [*self._message_ends(), *self._call(update)]
        self._means = self._means or self._meaning(_own_words(update.get("_meta")))
        return []

    def _message_ends(self) -> List[str]:
        text, self._chunks = "".join(self._chunks).strip(), []
        if not text:
            return []
        self._last = text
        return self._speaks(text, _iso(time.time() * 1000))

    def _call(self, update: Dict[str, Any]) -> List[str]:
        """A tool is told of once it is known what it is called with, and again when it is over."""
        name, at = str(update.get("toolCallId") or ""), _iso(time.time() * 1000)
        call = self._calls.setdefault(name, {})
        call.update({key: value for key, value in update.items() if value not in (None, "", [], {})})
        over = call.get("status") in ("completed", "failed")
        notes: List[str] = []
        if not call.get("told") and (over or call.get("status") == "in_progress" or call.get("rawInput")):
            call["told"] = True
            tool, given = _TOOLS.get(str(call.get("kind")), ""), self._given(call)
            label = _tool_label(tool, given) if tool and given else " ".join(str(call.get("title") or "Using a tool").split())[:2000]
            notes += [*self._say(""), f"{TOOL_MARK}{label}", _step_note(id=name, at=at, **_step_details(tool or "tool", given))]
        if over:
            code = self._exit_code(call)
            notes.append(_step_note(id=name, at=at, ok=call["status"] == "completed" and code in (None, 0), exit=code or None))
            del self._calls[name]
        return notes

    @staticmethod
    def _given(call: Mapping[str, Any]) -> Dict[str, str]:
        """What it was called with, under the names that the labels have for it."""
        raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
        places = [each for name in ("locations", "content") for each in call.get(name) or () if isinstance(each, dict)]
        path = next((each["path"] for each in places if isinstance(each.get("path"), str)), raw.get("file_path") or raw.get("path"))
        command = raw.get("command")
        given = {
            "file_path": path,
            "command": " ".join(map(str, command)) if isinstance(command, list) else command,
            "pattern": raw.get("pattern") or raw.get("query"),
            "url": raw.get("url"),
        }
        return {key: value for key, value in given.items() if isinstance(value, str) and value}

    @staticmethod
    def _exit_code(call: Mapping[str, Any]) -> Optional[int]:
        for told in (call.get("rawOutput"), call.get("_meta")):
            for key, value in told.items() if isinstance(told, dict) else ():
                if re.search(r"exit_?code$", key, re.I) and isinstance(value, int):
                    return value
        return None
