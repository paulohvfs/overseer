"""What an agent that prints events does while it works, as the lines of the log of its turn, and what the user says to it
meanwhile.

Claude Code and Codex can take in a message in the middle of a turn, between two steps: Claude as a line on its stdin, and
Codex through its app server. So Overseer keeps that way open for as long as the turn runs. OpenCode only prints."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import pathlib
import queue
import threading
import time
import uuid
from typing import Any, BinaryIO, Callable, Dict, List, Mapping, Optional, TextIO, Tuple

from .messages import replies_apart

# How the log of an agent that prints events tells what it did: the tools that it used, and its own words.
TOOL_MARK, SAID_MARK = "▸ ", "◦ "
# What the label of a tool leaves out, as JSON: the command or the path it was called with, and later how it ended.
# The panel shows it; the terminal does not.
STEP_MARK = "· "
LIVE_LINE = f"{STEP_MARK}{{\"live\": true}}"  # begins a log of Codex that is written like this, and not by `codex exec`


def append_private(path: pathlib.Path, text: str) -> None:
    """Creates the file, and its directory, again when the agent removed them during the turn. JSON can carry half of
    a character, which no encoding takes: it becomes a question mark."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8", errors="replace") as fh:
        fh.write(text)


_TOOL_LABELS = {  # what the tool does, and which of its arguments tells with what
    "Read": ("Reading", "file_path"),
    "Edit": ("Editing", "file_path"),
    "Write": ("Writing", "file_path"),
    "NotebookEdit": ("Editing", "notebook_path"),
    "Grep": ("Searching", "pattern"),
    "Glob": ("Searching", "pattern"),
    "WebFetch": ("Reading", "url"),
    "WebSearch": ("Searching web:", "query"),
    "Agent": ("Agent:", "description"),
    "Task": ("Agent:", "description"),
    "Skill": ("Running skill", "skill"),
}


def _tool_label(name: str, arguments: object) -> str:
    """What a call of a tool does, on one line. A command without a description of its own is after a `$`."""

    def told(key: str) -> str:
        value = arguments.get(key) if isinstance(arguments, dict) else None
        return " ".join(value.split())[:2000] if isinstance(value, str) else ""

    if name == "Bash" and told("command"):
        return told("description") or f"$ {told('command')}"
    verb, key = _TOOL_LABELS.get(name, ("", ""))
    if told(key):
        return f"{verb} {pathlib.Path(told(key)).name if key.endswith('_path') else told(key)}"
    return f"Running {name.removeprefix('mcp__').replace('__', ' ')}"


def _step_note(**told: object) -> str:
    return STEP_MARK + json.dumps({name: value for name, value in told.items() if value not in (None, "")}, ensure_ascii=True)


def _step_details(name: str, arguments: object) -> Dict[str, str]:
    """What a tool was called with, in full where the label has only a description or the name of a file."""
    values = arguments if isinstance(arguments, dict) else {}
    details = {"tool": name}
    for key, names in (("command", ("command",)), ("path", ("file_path", "notebook_path")), ("query", ("pattern", "query", "url"))):
        value = next((values[n] for n in names if isinstance(values.get(n), str)), "")
        if value:
            details[key] = value[:4000]
    return details


@dataclasses.dataclass
class Hooks:
    """What a run asks and tells while its agent works. Overseer puts its own functions here."""

    usage: Callable[[Mapping[str, Any]], None] = lambda windows: None  # how much of the quota is used
    said: Callable[[], List[Tuple[str, str]]] = lambda: []  # what the user says to it since the last time: the id of each message, and its text
    heard: Callable[[str], None] = lambda message_id: None  # the agent has read this one
    refused: Callable[[str], None] = lambda message_id: None  # and this one it could not take
    replied: Callable[[str, int, str], None] = lambda kind, number, text: None  # what it answers: see `messages.replies_apart`


class _Mouth:
    """The stdin of the CLI. It has a thread of its own: a CLI that does not read would stop Overseer too."""

    def __init__(self, pipe: BinaryIO) -> None:
        self._pipe = pipe
        self._lines: "queue.Queue[Optional[bytes]]" = queue.Queue()
        threading.Thread(target=self._write, name="overseer-to-agent", daemon=True).start()

    def say(self, event: Mapping[str, Any]) -> None:
        self._lines.put(json.dumps(event).encode("ascii") + b"\n")

    def close(self) -> None:
        self._lines.put(None)

    def _write(self) -> None:
        with contextlib.suppress(OSError, ValueError), self._pipe:  # it ended already
            for line in iter(self._lines.get, None):
                self._pipe.write(line)
                self._pipe.flush()


class _Events:
    """Follows a CLI that prints what happens as it happens, one JSON object to a line. What the agent does goes to the
    log, for the activity panel, and the answer is kept."""

    def __init__(self, printed: TextIO, log_path: pathlib.Path, hooks: Optional[Hooks] = None) -> None:
        self._printed = printed
        self._hooks = hooks or Hooks()
        self._log_path = log_path
        self._unfinished = b""
        self._session = ""
        self._said = ""  # not in the log yet: when nothing follows, it is the answer
        self._mouth: Optional[_Mouth] = None
        self._told: Dict[str, str] = {}  # by the name that the CLI has for a message: its id. Until the agent reads it.
        self._over = False  # the agent ended its turn
        self.error = ""  # why the turn failed, when the CLI says it in an event

    # --- What goes to the agent

    def begin(self, pipe: BinaryIO, prompt: str) -> None:
        """Starts the turn of a CLI that takes its prompt, and what the user says later, from its stdin."""
        self._mouth = _Mouth(pipe)
        self._start(prompt)

    def _start(self, prompt: str) -> None:
        raise NotImplementedError

    def _tell(self, message_id: str, text: str) -> None:
        raise NotImplementedError

    def _listens(self) -> bool:
        """Whether the turn is in a state to take in a message."""
        return False

    def pass_on(self) -> None:
        """Gives the agent what the user said since the last time."""
        if self._mouth is not None and self._listens():
            for message_id, text in self._hooks.said():
                self._tell(message_id, text)

    def close(self) -> None:
        """Nothing more is said. These CLIs leave when their stdin ends, and they have nothing left to do."""
        if self._mouth is not None:
            self._mouth.close()
            self._mouth = None

    def _heard(self, name: str, at: object = None) -> List[str]:
        message_id = self._told.pop(name, "")
        if not message_id:
            return []
        self._hooks.heard(message_id)
        return [*self._say(""), _step_note(heard=message_id, at=at)]

    # --- What comes from it

    def is_silent(self) -> bool:
        """Whether its model has not said or done anything yet, for a CLI that tells."""
        return False

    def is_over(self) -> bool:
        """Whether the agent ended its turn, and did not fail. Its CLI may stay: some wait for what the agent left running,
        and the turn goes on when that ends."""
        return self._over and not self.error

    def read(self, *, last: bool = False) -> None:
        """Takes in what was printed since the last time."""
        # As bytes: a read may end inside a character.
        *lines, self._unfinished = (self._unfinished + self._printed.buffer.read()).split(b"\n")  # type: ignore[attr-defined]
        if last:
            lines.append(self._unfinished)
            self._unfinished = b""
        notes = [note for line in lines for note in self.notes_of(line.decode("utf-8", "replace"))]
        if last:
            notes += self._ending()
        if notes:
            with contextlib.suppress(OSError):  # no reason to stop the agent
                append_private(self._log_path, "".join(f"{note}\n" for note in notes))

    def answer(self) -> str:
        raise NotImplementedError

    def notes_of(self, line: str) -> List[str]:
        """The lines that the log gets for this one."""
        raise NotImplementedError

    def _ending(self) -> List[str]:
        return self._say("")

    def _say(self, text: str) -> List[str]:
        """Holds this text back, and returns the line for the one that was."""
        before, self._said = self._said, " ".join(text.split())
        return [f"{SAID_MARK}{before[:2000]}"] if before else []

    def _speaks(self, text: str, at: object = None) -> List[str]:
        """The agent says this: to nobody, or in a line of its own to the user."""
        rest, replies = replies_apart(text)
        notes = self._say(rest) if rest.strip() else []
        if replies:
            notes += self._say("")
        for kind, number, said in replies:
            self._hooks.replied(kind, number, said)
            notes.append(_step_note(reply=said, kind=kind, number=number, at=at))
        return notes


class EventStream(_Events):
    """Claude Code, with `--output-format stream-json`. Lines that are no events are the answer of a CLI that does not know
    that format."""

    def __init__(self, printed: TextIO, log_path: pathlib.Path, hooks: Optional[Hooks] = None) -> None:
        super().__init__(printed, log_path, hooks)
        self._plain: List[str] = []
        self._answers: Optional[List[str]] = None  # one for each result; None before the first
        self._repeated: List[str] = []  # the messages that Claude printed again: they are in what it reads next

    def _start(self, prompt: str) -> None:
        self._write(prompt, str(uuid.uuid4()))

    def _tell(self, message_id: str, text: str) -> None:
        name = str(uuid.uuid4())
        self._told[name] = message_id
        self._write(text, name)

    def _write(self, text: str, name: str) -> None:
        if self._mouth is not None:
            self._mouth.say({"type": "user", "message": {"role": "user", "content": text}, "parent_tool_use_id": None, "uuid": name})

    def _listens(self) -> bool:
        return bool(self._session) and self._answers is None

    def answer(self) -> str:
        return "\n".join(self._plain) if self._answers is None else "\n\n".join(self._answers)

    def _ending(self) -> List[str]:
        # Without an answer in events, the plain lines are messages of the CLI.
        return [*self._say(""), *(line for line in (self._plain if self._answers is not None else ()) if line.strip())]

    def notes_of(self, line: str) -> List[str]:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            event = None
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(event, dict) or not isinstance(kind, str):
            self._plain.append(line)
            return []
        if kind == "system":
            return self._system(event)
        if kind == "result":
            return self._result(event)
        if kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            windows = info.get("unifiedWindows") if isinstance(info, dict) else None
            if isinstance(windows, dict):
                self._hooks.usage(windows)
            return []
        self._over = self._over and kind not in ("assistant", "user")
        message, at = event.get("message"), event.get("timestamp")
        blocks = message.get("content") if kind in ("assistant", "user") and isinstance(message, dict) else None
        if kind == "user" and event.get("isReplay"):
            if event.get("uuid") in self._told:
                self._repeated.append(str(event["uuid"]))
            return []
        if kind == "user":  # what the tools answered
            return [
                _step_note(id=block.get("tool_use_id"), at=at, ok=not block.get("is_error"))
                for block in (blocks if isinstance(blocks, list) else ())
                if isinstance(block, dict) and block.get("type") == "tool_result"
            ]
        own = not event.get("parent_tool_use_id")  # and not of an agent of the agent
        notes: List[str] = []
        if kind == "assistant" and own:
            for name in self._repeated:
                notes += self._heard(name, at)
            self._repeated.clear()
        for block in blocks if isinstance(blocks, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = str(block.get("name") or "a tool")
                notes += [
                    *self._say(""),
                    f"{TOOL_MARK}{_tool_label(name, block.get('input'))}",
                    _step_note(id=block.get("id"), at=at, **_step_details(name, block.get("input"))),
                ]
            text = block.get("text") or block.get("thinking")
            if isinstance(text, str) and text.strip() and own:
                notes += self._speaks(text, at) if block.get("text") else self._say(text)
        return notes

    def _system(self, event: Dict[str, Any]) -> List[str]:
        session = event.get("session_id")
        if event.get("subtype") == "init" and isinstance(session, str) and session != self._session:
            self._session = session
            return [f"session id: {session}"]
        if event.get("subtype") == "api_retry":
            return [f"{TOOL_MARK}The API did not answer: trying again ({event.get('attempt')} of {event.get('max_retries')})"]
        return []

    def _result(self, event: Dict[str, Any]) -> List[str]:
        """The end of a turn of the agent. Another may follow, as when something that it left running ended, or for a
        message that came too late for this one."""
        text, errors, covers = event.get("result"), event.get("errors"), event.get("user_message_uuids")
        notes = [note for name in (covers if isinstance(covers, list) else ()) for note in self._heard(str(name))]
        self._answers, self._over = self._answers or [], True
        if isinstance(text, str) and text.strip():
            self._answers.append(text)
            if self._said in " ".join(text.split()):
                self._said = ""
        self.close()
        return [*notes, *self._say(""), *(f"error: {' '.join(str(error).split())}" for error in (errors if isinstance(errors, list) else ()))]


class OpenCodeEvents(_Events):
    """OpenCode, with `run --format json`. It prints a step when the step is over, with when it began."""

    # Its tools do the same as those of Claude Code, under other names.
    _TOOLS = {
        "shell": "Bash", "bash": "Bash", "read": "Read", "write": "Write", "edit": "Edit", "patch": "Edit", "apply_patch": "Edit",
        "grep": "Grep", "glob": "Glob", "webfetch": "WebFetch", "websearch": "WebSearch", "task": "Agent", "agent": "Agent", "skill": "Skill",
    }
    _ARGUMENTS = {"path": "file_path", "filePath": "file_path", "name": "skill"}
    # What the kind of an error means, for who reads the reason of a failure: see `providers.classify_output`.
    _LIMITS = ("provider.go-limit", "provider.free-limit", "provider.rate-limit", "provider.quota", "provider.budget-limit", "provider.model-budget-limit")
    _MEANS = {**{kind: "usage limit reached" for kind in _LIMITS}, "provider.auth": "authentication failed", "provider.go-access": "OpenCode Go is not part of this account"}

    def __init__(self, printed: TextIO, log_path: pathlib.Path, hooks: Optional[Hooks] = None) -> None:
        super().__init__(printed, log_path, hooks)
        self._plain: List[str] = []
        self._message = ""  # the last one that it began, and what it said there
        self._texts: List[str] = []

    def answer(self) -> str:
        """What it said in its last message. What came before told of the work."""
        return "\n\n".join(self._texts) or "\n".join(self._plain)

    def _ending(self) -> List[str]:
        if self._said and self._said in " ".join(self.answer().split()):
            self._said = ""
        return self._say("")

    def notes_of(self, line: str) -> List[str]:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            event = None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            self._plain.append(line)
            return []
        notes: List[str] = []
        session = event.get("sessionID")
        if isinstance(session, str) and session and session != self._session:
            self._session = session
            notes.append(f"session id: {session}")
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        # A step that called no tool is the last one.
        self._over = event["type"] == "step_finish" and part.get("reason") == "stop"
        if event["type"] == "error":
            notes += self._failed(event.get("error"))
        elif event["type"] == "tool_use":
            notes += self._used(part)
        elif event["type"] == "text" and isinstance(part.get("text"), str) and part["text"].strip():
            if part.get("messageID") != self._message:
                self._message, self._texts = str(part.get("messageID")), []
            self._texts.append(part["text"])
            notes += self._speaks(part["text"], _iso(event.get("timestamp")))
        return notes

    def _used(self, part: Mapping[str, Any]) -> List[str]:
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        name = str(part.get("tool") or "a tool")
        given = state.get("input") if isinstance(state.get("input"), dict) else {}
        tool, arguments = self._TOOLS.get(name, name), {self._ARGUMENTS.get(key, key): value for key, value in given.items()}
        span = state.get("time") if isinstance(state.get("time"), dict) else {}
        about = state.get("metadata")
        inner = about.get("metadata") if isinstance(about, dict) else None
        code = inner.get("exit") if isinstance(inner, dict) else None  # of a command, which is over in any case
        return [
            *self._say(""),
            f"{TOOL_MARK}{_tool_label(tool, arguments)}",
            _step_note(id=part.get("id"), at=_iso(span.get("start")), **_step_details(tool, arguments)),
            _step_note(id=part.get("id"), at=_iso(span.get("end")), ok=state.get("status") != "error" and code in (None, 0), exit=code or None),
        ]

    def _failed(self, error: object) -> List[str]:
        told = error if isinstance(error, dict) else {}
        kind, said = str(told.get("type") or ""), " ".join(str(told.get("message") or "it stopped without a reason").split())
        means = self._MEANS.get(kind, "usage limit reached" if told.get("status") == 429 else "")
        self.error = f"{means}: {said}" if means else said
        return [*self._say(""), f"error: {said}"]


class CodexEvents(_Events):
    """Codex, through its app server: JSON-RPC, one message to a line. Its CLI calls that experimental, so `began` tells
    whether the turn came to run at all, and a turn that did not is given to `codex exec`."""

    HELLO, THREAD, TURN = 1, 2, 3  # the first requests; the ones after them give it messages

    def __init__(self, printed: TextIO, log_path: pathlib.Path, hooks: Optional[Hooks] = None, *, thread: Optional[Mapping[str, Any]] = None, effort: str = "") -> None:
        super().__init__(printed, log_path, hooks)
        self._thread, self._effort, self._prompt = dict(thread or {}), effort, ""
        self._turn = ""
        self._last = ""  # what it said last, which is the answer
        self._asked = self.TURN
        self._names: Dict[int, str] = {}  # by the number of a request: the message that it gave
        self.began = False

    def _start(self, prompt: str) -> None:
        self._prompt = prompt
        self._ask(self.HELLO, "initialize", {"clientInfo": {"name": "overseer", "title": "Overseer", "version": "1"}})
        if self._mouth is not None:
            self._mouth.say({"method": "initialized"})
        self._ask(self.THREAD, "thread/start", self._thread)

    def _ask(self, number: int, method: str, params: Mapping[str, Any]) -> None:
        if self._mouth is not None:
            self._mouth.say({"id": number, "method": method, "params": params})

    def _tell(self, message_id: str, text: str) -> None:
        self._asked += 1
        self._told[message_id], self._names[self._asked] = message_id, message_id
        self._ask(self._asked, "turn/steer", {"threadId": self._session, "expectedTurnId": self._turn, "input": [{"type": "text", "text": text}], "clientUserMessageId": message_id})

    def _listens(self) -> bool:
        return bool(self._turn) and not self._over

    def answer(self) -> str:
        return self._last

    def notes_of(self, line: str) -> List[str]:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return []
        if not isinstance(event, dict):
            return []
        method, params = event.get("method"), event.get("params")
        if isinstance(method, str) and "id" in event:
            self._decline(event["id"], method)
            return []
        if isinstance(method, str):
            return self._notice(method, params) if isinstance(params, dict) else []
        return self._response(event)

    def _decline(self, number: object, method: str) -> None:
        """A question of Codex. It gets none of these when nothing needs an approval, and nobody is there to answer."""
        if self._mouth is not None:
            answer: Dict[str, Any] = {"error": {"code": -32601, "message": "Overseer does not answer this"}}
            if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                answer = {"result": {"decision": "decline"}}
            elif method == "mcpServer/elicitation/request":
                answer = {"result": {"action": "decline"}}
            self._mouth.say({"id": number, **answer})

    def _response(self, event: Dict[str, Any]) -> List[str]:
        number, result, error = event.get("id"), event.get("result"), event.get("error")
        if number in self._names:
            message_id = self._names.pop(number)
            if isinstance(error, dict) and self._told.pop(message_id, ""):
                self._hooks.refused(message_id)
            return []
        if number not in (self.HELLO, self.THREAD, self.TURN):
            return []
        if isinstance(error, dict):
            return self._fail(error.get("message"))
        found = result if isinstance(result, dict) else {}
        if number == self.THREAD:
            self._session = str((found.get("thread") or {}).get("id") or "")
            self._ask(self.TURN, "turn/start", {"threadId": self._session, "input": [{"type": "text", "text": self._prompt}], **({"effort": self._effort} if self._effort else {})})
            return [LIVE_LINE, f"session id: {self._session}"]
        if number == self.TURN and not self._over:
            self._turn, self.began = str((found.get("turn") or {}).get("id") or ""), True
        return []

    def _fail(self, message: object) -> List[str]:
        self.error = " ".join(str(message or "Codex did not say why").split())
        self._over = True
        self.close()
        return [*self._say(""), f"ERROR: {self.error}"]

    def _notice(self, method: str, params: Dict[str, Any]) -> List[str]:
        if params.get("threadId") != self._session:  # of an agent of the agent
            return []
        if method == "error" and not params.get("willRetry"):
            self.error = " ".join(str((params.get("error") or {}).get("message") or "").split())
        elif method == "error":
            return [f"{TOOL_MARK}The API did not answer: trying again"]
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("status") == "failed":
                return self._fail((turn.get("error") or {}).get("message") or self.error)
            self._over, self.error = True, ""
            if self._said in " ".join(self._last.split()):
                self._said = ""
            self.close()
            return self._say("")
        elif method in ("item/started", "item/completed") and isinstance(params.get("item"), dict):
            ended = method == "item/completed"
            return self._item(params["item"], ended, _iso(params.get("completedAtMs" if ended else "startedAtMs")))
        return []

    def _item(self, item: Dict[str, Any], ended: bool, at: str) -> List[str]:
        kind, name = item.get("type"), str(item.get("id") or "")
        if kind == "userMessage":
            return self._heard(str(item.get("clientId") or ""), at)
        if kind == "agentMessage":
            text = str(item.get("text") or "")
            if not ended or not text.strip():
                return []
            self._last = text
            return self._speaks(text, at)
        if kind == "fileChange":
            if not ended:
                return []
            notes = self._say("")
            for number, change in enumerate(item.get("changes") or ()):
                path = str(change.get("path") or "") if isinstance(change, dict) else ""
                one = f"{name}-{number}"
                notes += [f"{TOOL_MARK}Editing {pathlib.Path(path).name}", _step_note(id=one, at=at, tool="Edit", path=path), _step_note(id=one, at=at, ok=item.get("status") == "completed")]
            return notes
        if kind == "commandExecution":
            command = str(item.get("command") or "")
            label, details = f"$ {' '.join(command.split())[:2000]}", {"tool": "exec", "command": command[:4000]}
        elif kind == "mcpToolCall":
            label, details = f"Running {item.get('server')} {item.get('tool')}", {"tool": str(item.get("tool") or "")}
        elif kind == "webSearch":
            label, details = _web_step(item)
        else:
            return []
        if ended:
            code = item.get("exitCode")
            late = {"label": label, **details} if kind == "webSearch" and details.get("query") else {}
            return [_step_note(id=name, at=at, ok=item.get("status") in (None, "completed") and code in (None, 0), exit=code or None, **late)]
        return [*self._say(""), f"{TOOL_MARK}{label}", _step_note(id=name, at=at, **details)]


def _web_step(item: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
    """What Codex does on the web. It tells what it looked for, or which page it opened, only once that is over."""
    action = item.get("action") if isinstance(item.get("action"), dict) else {}
    tool = "WebFetch" if action.get("type") in ("openPage", "findInPage") else "WebSearch"
    wanted = action.get("url") if tool == "WebFetch" else action.get("query")
    query = " ".join(str(wanted or item.get("query") or "").split())[:2000]
    return (_tool_label(tool, {"url": query, "query": query}) if query else "Searching the web"), {"tool": tool, "query": query}


def _iso(milliseconds: object) -> str:
    if not isinstance(milliseconds, (int, float)):
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(milliseconds / 1000)) + f".{int(milliseconds) % 1000:03d}Z"
