"""What an agent did in one turn, read from the log that the turn leaves in `.overseer/runs`.

The terminal shows each step as one short label. The panel also shows the command, how it ended, the files and the
images, and says in plain words what the turn amounts to.
"""

from __future__ import annotations

import collections
import datetime
import io
import json
import pathlib
import re
from typing import Any, Dict, Iterable, List, Optional

from .commands import PATCHED_RE, TOOL_KINDS, kind_of, label_of, unwrap_command
from .events import LIVE_LINE
from .providers import SAID_MARK, STEP_MARK, STORY_LINE_RE, TOOL_MARK, EventStream, parse_control_signal
from .ui import _LogTail, _unquote_arg, strip_control
from .words import listed, name_of, plural

READ_LIMIT = 8 * 1024 * 1024
MAX_ENTRIES = 1500
ASSET_SUFFIXES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
}
_ASSET_RE = re.compile(rf"[\w./~@+-]+(?:{'|'.join(re.escape(s) for s in ASSET_SUFFIXES)})(?![\w])", re.IGNORECASE)
_CODEX_MARKS = {"codex", "exec", "user", "thinking", "tokens used"}
_CODEX_END_RE = re.compile(r"^ (succeeded|failed|declined|timed out|exited (-?\d+))\b.*? in (\d+(?:\.\d+)?)(ms|s|m)\b")


def _epoch(raw: Any) -> Optional[float]:
    try:
        return datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


_PARTS_RE = re.compile(r"\n[ \t]*\n|^[ \t]*(?:[-*•]|\d+[.)])[ \t]", re.MULTILINE)  # paragraphs or a list
_SIGNAL_RE = re.compile(r"\s*\bOVERSEER_(?:STATUS|REVIEW): [A-Z_]+(?=\s|$)")  # for Overseer. The page shows the verdict in its own way.


TALK = ("say", "you", "reply")  # what is said, and no step: by the agent, by the user, and by the agent to the user


class TurnLog:
    """Follows the log of one turn. `entries` grows with it: what the agent said, and each step with its details."""

    def __init__(self, log_path: pathlib.Path, provider: str) -> None:
        self.log_path = log_path
        self.provider = provider
        self._restart()

    def _restart(self, printed: Optional[pathlib.Path] = None) -> None:
        self.entries: List[Dict[str, Any]] = []
        self.session = ""
        self._printed = printed
        self._tail = _LogTail(printed or self.log_path)
        self._events = EventStream(io.TextIOWrapper(io.BytesIO()), self.log_path) if printed else None
        self._transcript: Optional[_LogTail] = None
        self._carry = {"log": "", "transcript": ""}
        self._steps: Dict[str, Dict[str, Any]] = {}
        self._block, self._gathered = "", []  # of `codex exec`: which part of its log this is
        self._live = self.provider != "codex"  # its log is in the marked form
        self._app_dir = str(pathlib.Path.home() / ".gemini" / "antigravity-cli")

    def _source(self) -> Optional[pathlib.Path]:
        """Before version 0.7, the log of Claude Code had no commands. While the turn runs, what the CLI prints has them."""
        printed = self.log_path.with_suffix("").with_suffix(".stdout.tmp")
        if self.provider != "claude" or not printed.is_file():
            return None
        try:
            with self.log_path.open("rb") as fh:
                return None if f"\n{STEP_MARK}".encode("utf-8") in fh.read(262144) else printed
        except OSError:
            return printed

    def refresh(self) -> None:
        source = self._source()
        if source != self._printed:
            self._restart(source)
        text, rewritten = self._tail.read(READ_LIMIT)
        if rewritten:
            self._restart(source)
            text, _ = self._tail.read(READ_LIMIT)
        for line in self._lines("log", text):
            if self._events is not None:
                for note in self._events.notes_of(line):
                    self._take_marked(note)
            elif self.provider == "codex" and not self._live and line != LIVE_LINE:
                self._take_codex(line)
            elif self.provider == "antigravity":
                self._take_agy(line)
            else:
                self._take_marked(line)
        if self._transcript is not None:
            for line in self._lines("transcript", self._transcript.read(READ_LIMIT)[0]):
                self._take_transcript(line)
        del self.entries[: max(0, len(self.entries) - MAX_ENTRIES)]

    def _lines(self, name: str, text: str) -> List[str]:
        *lines, self._carry[name] = (self._carry[name] + text).split("\n")
        return [line.rstrip("\r") for line in lines]

    # --- What each CLI writes

    def _add(self, kind: str, label: str, **details: Any) -> Dict[str, Any]:
        entry = {"n": self.entries[-1]["n"] + 1 if self.entries else 1, "kind": kind, "label": strip_control(label), **{k: v for k, v in details.items() if v}}
        self.entries.append(entry)
        return entry

    def _say(self, text: str, at: Optional[float] = None) -> None:
        """The label is all of it in one line. `text` has the lines too, for what was written as paragraphs or a list."""
        lines = [line.rstrip() for line in STORY_LINE_RE.sub("", text).splitlines() if not parse_control_signal(line)[0]]
        text = _SIGNAL_RE.sub("", " ".join(" ".join(lines).split()))
        if text and not (self.entries and self.entries[-1]["kind"] == "say" and self.entries[-1]["label"] == text):
            whole = _SIGNAL_RE.sub("", "\n".join(lines)).strip()
            self._add("say", text[:3000], at=at, text=strip_control(whole)[:3000] if _PARTS_RE.search(whole) else "")

    def _step(self, label: str, *, tool: str = "", command: str = "", path: str = "", at: Optional[float] = None) -> Dict[str, Any]:
        return self._add(kind_of(tool, command), label, tool=tool, command=strip_control(command)[:6000], path=path, at=at)

    def _take_marked(self, line: str) -> None:
        if line.startswith(SAID_MARK):
            self._say(line.removeprefix(SAID_MARK))
        elif line.startswith(TOOL_MARK):
            label = line.removeprefix(TOOL_MARK)
            command = unwrap_command(label.removeprefix("$ ")) if label.startswith("$ ") else ""
            self._step(label_of(command) if command else label, command=command)
            if not command:  # until its details come, the label is all there is
                self.entries[-1]["kind"] = _kind_of_label(label)
        elif line.startswith(STEP_MARK):
            try:
                told = json.loads(line.removeprefix(STEP_MARK))
            except ValueError:
                return
            if isinstance(told, dict) and told.get("live"):
                self._live = True
            elif isinstance(told, dict) and told.get("heard"):
                self._add("you", "", id=str(told["heard"]), at=_epoch(told.get("at")))
            elif isinstance(told, dict) and told.get("reply"):
                self._add("reply", str(told["reply"]), number=told.get("number"), later=told.get("kind") == "later", at=_epoch(told.get("at")))
            elif isinstance(told, dict):
                self._take_step(told)
        elif line.startswith("session id: "):
            self.session = line.removeprefix("session id: ").strip()

    def _take_step(self, told: Dict[str, Any]) -> None:
        name, at = str(told.get("id") or ""), _epoch(told.get("at"))
        if "ok" in told:
            entry = self._steps.pop(name, None)
            self._finish(entry, bool(told["ok"]), at)
            if entry is not None and told.get("exit"):
                entry["exit"] = told["exit"]
            if entry is not None and told.get("label"):  # what it was is known only now
                entry.update({k: strip_control(str(told[k])) for k in ("label", "tool", "query") if told.get(k)})
        elif self.entries and self.entries[-1]["kind"] not in TALK:
            entry = self.entries[-1]
            tool, command = str(told.get("tool") or ""), unwrap_command(str(told.get("command") or ""))
            entry["kind"] = kind_of(tool, command)
            entry.update({k: v for k, v in (("tool", tool), ("command", strip_control(command)), ("path", told.get("path")), ("query", told.get("query")), ("at", at)) if v})
            entry["running"] = True
            self._steps[name] = entry

    @staticmethod
    def _finish(entry: Optional[Dict[str, Any]], ok: bool, at: Optional[float]) -> None:
        if entry is not None:
            entry.pop("running", None)
            entry["ok"] = ok
            if at and entry.get("at"):
                entry["seconds"] = round(max(0.0, at - entry["at"]), 1)

    def _take_codex(self, line: str) -> None:
        if line in _CODEX_MARKS or line.startswith("file update"):
            self._end_codex_block()
            self._block, self._gathered = ("files" if line.startswith("file update") else line), []
            return
        if line.startswith("session id: ") and not self.session:
            self.session = line.removeprefix("session id: ").strip()
        if self._block == "exec":
            ended = _CODEX_END_RE.match(line)
            if ended:
                entry = self._codex_step()
                entry.pop("running", None)
                entry["ok"] = ended.group(1) == "succeeded"
                if ended.group(2):
                    entry["exit"] = int(ended.group(2))
                entry["seconds"] = round(float(ended.group(3)) * {"ms": 0.001, "s": 1, "m": 60}[ended.group(4)], 1)
                self._block = "output"
                return
            self._gathered.append(line)
            if len(self._gathered) == 1:
                self._codex_step()["running"] = True
        elif self._block == "codex":
            self._gathered.append(line)
        elif self._block == "files":
            changed = re.match(r"^[MAD]\s+(.+)$", line.strip())
            if changed:
                self._step(f"Editing {pathlib.Path(changed.group(1)).name}", tool="Edit", path=changed.group(1).strip())

    def _codex_step(self) -> Dict[str, Any]:
        """The step of the command being read. It is there from its first line, and complete when it ended."""
        command = unwrap_command("\n".join(self._gathered))
        if len(self._gathered) > 1 and self.entries and self.entries[-1].get("running"):
            self.entries.pop()
        elif self.entries and self.entries[-1].get("running") and self.entries[-1].get("command") == command:
            return self.entries[-1]
        return self._step(label_of(command), tool="exec", command=command)

    def _end_codex_block(self) -> None:
        if self._block == "codex":
            self._say("\n".join(self._gathered))

    def _take_agy(self, line: str) -> None:
        found = re.search(r"CLI app data directory:\s*(\S+)", line)
        if found:
            self._app_dir = found.group(1)
        found = re.search(r"(?:Created|Streaming) conversation\s+([0-9a-fA-F-]{8,})", line)
        if found:
            self.session = found.group(1)
            path = pathlib.Path(self._app_dir) / "brain" / self.session / ".system_generated" / "logs" / "transcript.jsonl"
            if self._transcript is None or self._transcript.path != path:
                self._transcript = _LogTail(path)

    def _take_transcript(self, line: str) -> None:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(event, dict):
            return
        at = _epoch(event.get("created_at"))
        if event.get("type") == "GENERIC":  # what a tool answered, in the order of the calls
            waiting = next((e for e in self.entries if e.get("running")), None)
            began, ended = (re.search(rf"^{word} At: (\S+)", str(event.get("content") or ""), re.MULTILINE) for word in ("Created", "Completed"))
            if waiting is not None and began:
                waiting["at"] = _epoch(began.group(1))
            self._finish(waiting, event.get("status") != "ERROR", _epoch(ended.group(1)) if ended else at)
        if event.get("type") != "PLANNER_RESPONSE":
            return
        self._say(str(event.get("thinking") or event.get("content") or ""), at)
        for call in event.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            name, args = str(call.get("name") or "a tool"), call.get("args") if isinstance(call.get("args"), dict) else {}
            command, path = _unquote_arg(args.get("CommandLine")), _unquote_arg(args.get("Path"))
            verb = {"read": "Reading", "edit": "Editing"}.get(TOOL_KINDS.get(name, ""), "")
            label = _unquote_arg(args.get("toolSummary")) or (label_of(command) if command else "")
            label = label or (f"{verb} {pathlib.Path(path).name}" if verb and path else f"Running {name.replace('_', ' ')}")
            self._step(label, tool=name, command=command, path=path, at=at)["running"] = True


def _kind_of_label(label: str) -> str:
    """For a log without the details: the label often begins with what the step does."""
    word = label.split(" ", 1)[0].lower()
    for kind, words in (
        ("read", "reading read inspect show list check view look see open confirm review"),
        ("search", "searching search find locate grep match"),
        ("edit", "editing writing edit write update fix add remove create record rename delete"),
        ("test", "test verify"),
        ("agent", "agent:"),
    ):
        if word in words.split():
            return kind
    return "test" if re.search(r"\b(tests?|smokes?|suite)\b", label.lower()) else "run"


# --- What it amounts to ------------------------------------------------------------------------------------------


def files_of(entries: Iterable[Dict[str, Any]]) -> List[str]:
    """The files that the agent said it edited, the last one first."""
    found: Dict[str, None] = {}
    for entry in entries:
        if entry["kind"] == "edit":
            for path in ([entry["path"]] if entry.get("path") else []) + PATCHED_RE.findall(entry.get("command", "")):
                found.pop(path, None)
                found[path] = None
    return list(reversed(found))


def assets_of(entries: Iterable[Dict[str, Any]], repo_root: pathlib.Path) -> List[pathlib.Path]:
    """The images and sounds that the steps name, when they are there: the last one first."""
    found: Dict[pathlib.Path, None] = {}
    for entry in entries:
        for name in ([entry["path"]] if entry.get("path") else []) + _ASSET_RE.findall(entry.get("command", "")):
            path = pathlib.Path(name).expanduser()
            path = path if path.is_absolute() else repo_root / path
            try:
                if path.suffix.lower() in ASSET_SUFFIXES and path.is_file():
                    path = path.resolve()
                    found.pop(path, None)
                    found[path] = None
            except OSError:
                continue
    return list(reversed(found))


def _times(number: int) -> str:
    return {1: "once", 2: "twice"}.get(number, f"{number} times")


def headline(who: str, role: str, *, gate: str = "", authors: Iterable[str] = (), step: Optional[int] = None, done: bool = False) -> str:
    """One sentence on what the turn is for."""
    names = [a for a in authors if a.lower() != who.lower()]
    whose = f"{listed([name_of(n) for n in names])}'s" if names else "the"
    be = "was" if done else "is"
    what = {
        "chat": "talking with you",
        "implement": "building the next piece",
        "implement_strong": "working on a hard piece",
        "review": f"reviewing {whose} work",
        "re_review": f"checking whether {whose} fixes hold",
        "final_review": "doing the final review of the whole block",
        "visual": "checking how it looks on screen",
        "explore": "looking around the code without changing it",
        "investigate": "tracking down a problem",
        "plan": "planning the next stories",
        "mediate": "looking at why the review keeps sending it back",
        "product_owner": "making stories of what you want",
    }.get(role, "working")
    if gate == "fix":
        what = "fixing what the review or the tests found"
    elif role in ("implement", "implement_strong") and step:
        what += f" (step {step})"
    return f"{who} {be} {what}."


def summarize(entries: List[Dict[str, Any]], *, running: bool, answer: str = "") -> Dict[str, Any]:
    """The turn in plain words, from what it did: no model is asked, so this costs no quota."""
    steps = [e for e in entries if e["kind"] not in TALK]
    counts = collections.Counter(e["kind"] for e in steps)
    failed = [e for e in steps if e.get("ok") is False]
    files = files_of(entries)
    did: List[str] = []
    looked = counts["read"] + counts["search"]
    if looked:
        did.append(f"looked things up {_times(looked)}")
    if files:
        did.append(f"edited {listed([pathlib.Path(f).name for f in files])}")
    elif counts["edit"]:
        did.append(f"made {plural(counts['edit'], 'edit')}")
    if counts["test"]:
        did.append(f"ran the checks {_times(counts['test'])}")
    if counts["build"]:
        did.append(f"built the project {_times(counts['build'])}")
    if counts["agent"]:
        did.append(f"called {plural(counts['agent'], 'helper')}")
    if counts["web"]:
        did.append(f"went to the web {_times(counts['web'])}")
    other = counts["run"] + counts["git"] + counts["skill"]
    if other:
        did.append(f"ran {plural(other, 'other command')}")
    sentences: List[str] = []
    if did:
        sentences.append(f"{'So far it' if running else 'It'} {listed(did, 9)}.")
    if failed:
        last = failed[-1]
        sentences.append(f"{plural(len(failed), 'step')} did not work{', the last one' if len(failed) > 1 else ''}: {last['label'][:90]}.")
    current = next((e for e in reversed(steps) if e.get("running")), None) if running else None
    whole = " ".join(answer.split())
    said = [e.get("text") or e["label"] for e in entries if e["kind"] == "say" and not (whole and e["label"][:200] in whole)]
    return {
        "sentences": sentences,
        "now": {"label": current["label"], "command": current.get("command", ""), "kind": current["kind"], "at": current.get("at")} if current else None,
        "said": said[-1] if said else "",
        "counts": {**counts, "steps": len(steps), "failed": len(failed)},
        "files": files[:60],
    }


def chapters_of(entries: List[Dict[str, Any]], answer: str = "") -> List[Dict[str, Any]]:
    """The steps under what was said before them: the agent's own words tell why it does them. A message that it read, with
    its `id`, and what it answered to it are among them. `answer` is how the turn ended: some logs have it too."""
    chapters: List[Dict[str, Any]] = []
    for entry in entries:
        if entry["kind"] in TALK:
            chapters.append({"n": entry["n"], "kind": entry["kind"], "said": entry.get("text") or entry["label"], "at": entry.get("at"), **{k: entry[k] for k in ("id", "number", "later") if k in entry}, "steps": []})
        else:
            if not chapters:
                chapters.append({"n": 0, "kind": "say", "said": "", "at": entry.get("at"), "steps": []})
            chapters[-1]["steps"].append(entry)
    whole = " ".join(answer.split())
    while whole and chapters and chapters[-1]["kind"] == "say" and not chapters[-1]["steps"] and " ".join(chapters[-1]["said"].split())[:200] in whole:
        chapters.pop()
    return chapters
