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
import shlex
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .events import LIVE_LINE
from .providers import SAID_MARK, STEP_MARK, STORY_LINE_RE, TOOL_MARK, EventStream, parse_control_signal
from .ui import _LogTail, _unquote_arg, strip_control, summarize_exec_command
from .words import listed, plural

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
_PATCHED_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.MULTILINE)
_CODEX_MARKS = {"codex", "exec", "user", "thinking", "tokens used"}
_CODEX_END_RE = re.compile(r"^ (succeeded|failed|declined|timed out|exited (-?\d+))\b.*? in (\d+(?:\.\d+)?)(ms|s|m)\b")

# What a command is, by the first of these that it matches. A chain of commands is the strongest of its parts.
_KINDS = tuple(
    (kind, re.compile(pattern, re.IGNORECASE))
    for kind, pattern in (
        ("edit", r"\*\*\* (?:Begin Patch|Add File|Update File)|^apply_patch\b|^sed\s+(?:-\w+\s+)*-i|^perl\s+-\w*i|^tee\s|^cat\s*>|^(?:rm|mv|cp|patch)\s"),
        ("git", r"^git\s+(?:-\S+\s+(?:/\S+\s+)?)*(?!diff|show|log|status|grep|blame|branch|rev-parse|ls-files|worktree\s+list)[a-z]"),
        ("read", r"^git\s"),
        ("test", r"\b(pytest|unittest|jest|vitest|rspec|gut|gdunit4?|smoke\w*|(?:npm|pnpm|yarn|cargo|go|make)\s+(?:run\s+)?test\w*|run_tests?\w*|verificar|verify)\b|\btest_\w+\.py\b"),
        ("build", r"\b((?:npm|pnpm|yarn)\s+(?:run\s+)?build|cargo\s+build|go\s+build|xcodebuild|gradle|--export\S*)\b|^make\b"),
        ("web", r"^(?:curl|wget)\b"),
    )
)
_STRENGTH = ("edit", "test", "build", "git", "web", "run", "search", "read")
_TOOL_KINDS = {
    "Read": "read", "Grep": "search", "Glob": "search", "Edit": "edit", "Write": "edit", "NotebookEdit": "edit", "WebFetch": "web",
    "WebSearch": "web", "Agent": "agent", "Task": "agent", "Skill": "skill", "read_file": "read", "edit_file": "edit",
    "write_file": "edit", "search_web": "web", "grep_search": "search", "find_by_name": "search", "list_dir": "read",
}


# Programs that only look. What they look for may be the name of a test, or `make`.
_LOOKING = {**dict.fromkeys(("rg", "grep", "ag", "fd", "find"), "search"), **dict.fromkeys(("cat", "sed", "head", "tail", "ls", "wc", "tree", "jq", "awk", "stat", "file", "less", "sort", "uniq", "cut", "diff", "nl", "sips", "identify", "cmp", "du"), "read")}
# They only prepare or tie together the others.
_GLUE = {"", ":", "cd", "pwd", "echo", "printf", "set", "export", "true", "false", "test", "[", "[[", "for", "do", "done", "if", "then", "else", "fi", "while", "sleep", "mkdir", "local", "source", "{", "}", "(", ")"}
_LEADING_RE = re.compile(r"^(?:\s|[({]\s|(?:do|then|else|if|time|nohup|env|sudo|exec|command)\s|timeout\s+\S+\s|\w+=(?:\"[^\"]*\"|'[^']*'|\$\([^)]*\)|[^\s;]*)(?=\s|$))+")


# A file there is a note of the agent to itself, and no edit of the project. A variable almost always names such a place.
_SCRATCH_RE = re.compile(r"""["']?(?:\$|/tmp/|/private/tmp/|/var/folders/)""")


_LANGUAGES = {"python": "Python", "python3": "Python", "node": "Node", "ruby": "Ruby", "perl": "Perl", "sh": "shell", "bash": "shell", "zsh": "shell"}


def parts_of(command: str) -> List[str]:
    """The commands of a chain or a script, up to its first here-document: the text of that is not a command."""
    parts, part, quote, i = [], "", "", 0
    while i < len(command):
        char = command[i]
        if char == "\\" and quote != "'":
            part, i = part + command[i : i + 2], i + 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif command.startswith("<<", i) and not command.startswith("<<<", i):
            part += command[i:].split("\n", 1)[0]
            break
        elif char in ";\n|" or command.startswith("&&", i):
            parts.append(part)
            part, i = "", i + (2 if command[i : i + 2] in ("&&", "||") else 1)
            continue
        part += char
        i += 1
    return [found for found in (_LEADING_RE.sub("", p).strip() for p in [*parts, part]) if found]


def _program(part: str) -> str:
    return pathlib.PurePosixPath((part.split() or [""])[0]).name


def _kind_of_part(part: str) -> str:
    """What one command of a chain does. Empty when it only ties the others together."""
    program = _program(part)
    if program in _GLUE:
        return ""
    found = next((kind for kind, pattern in _KINDS if pattern.search(part)), "run")
    if found == "edit" and not part.startswith("apply_patch"):
        into = re.search(r">\s*(\S+)", part)
        target = into.group(1) if into else part.split()[-1]
        if _SCRATCH_RE.match(target) and not (program in ("sed", "perl") and "$" in target[:2]):  # `sed -i … $file` in a loop
            return ""
    return found if found == "edit" else _LOOKING.get(program, found)


def _told(command: str) -> Tuple[str, str]:
    """What a command does, and a short label for it."""
    if "*** Begin Patch" in command:
        names = [pathlib.PurePath(n).name for n in _PATCHED_RE.findall(command)]
        return "edit", f"Editing {listed(names)}" if names else "Editing files"
    parts = [(_kind_of_part(part), part) for part in parts_of(command[:4000])]
    kind = min((k for k, _ in parts if k), key=_STRENGTH.index, default="run")
    of_kind = [part for k, part in parts if k == kind] or [command.strip()]
    if kind == "read":
        names = dict.fromkeys(pathlib.PurePath(n).name for part in of_kind if _program(part) in _LOOKING for n in re.findall(r"(?<![\w$*])[\w./~-]*[\w-]+\.[A-Za-z]\w{0,7}\b(?![/*])", part))
        git = next((found.group(1) for found in (re.match(r"git\s+(?:-C\s+\S+\s+)?(diff|log|show|status|blame)\b", part) for part in of_kind) if found), "")
        return kind, f"Reading {listed(list(names))}" if names else {"log": "Reading the git history", "status": "Looking at what changed", "": "Looking around"}.get(git, "Reading the changes")
    if kind == "search":
        wanted = re.search(r"""(['"])(.{2,400}?)\1""", of_kind[0])
        words = [re.sub(r"\\[A-Za-z]|\[[^\]]*\]|[\\^$*?()\[\]{}+]", "", word).strip(" .:\"'/") for word in re.split(r"\\?\|", wanted.group(2) if wanted and "$" not in wanted.group(2)[:2] else "")]
        words = [word for word in words if len(word) > 2]
        return kind, f"Searching for {listed(words, 2)}" if words else "Searching the code"
    if kind == "edit":
        names = [pathlib.PurePath(n).name for n in re.findall(r"[\w./~-]*[\w-]+\.[A-Za-z]\w{0,7}\b", of_kind[0])]
        verb = {"rm": "Removing", "mv": "Moving", "cp": "Copying"}.get(_program(of_kind[0]), "Editing")
        return kind, f"{verb} {listed(names, 2)}" if names else f"{verb} files"
    words = of_kind[0].split()
    language = _LANGUAGES.get(_program(of_kind[0]))
    if kind == "run" and language and len(words) > 1 and re.match(r"-$|-\w*[ce]$|<<", words[1]):  # the script is in the command itself
        return kind, f"Running a {language} script"
    if len(words) > 1 and re.fullmatch(r"(?:ba|z)?sh|python3?|node", words[0]) and not words[1].startswith("-"):
        words = words[1:]
    label = summarize_exec_command(of_kind[0], known_only=True) if kind in ("test", "build") else ""
    return kind, label or f"Running {_whole_words(' '.join([pathlib.PurePath(words[0]).name, *words[1:]]))}" if words else "Running a command"


def kind_of(tool: str, command: str) -> str:
    return _told(command)[0] if command else _TOOL_KINDS.get(tool, "run")


def _whole_words(text: str, limit: int = 110) -> str:
    """As much of it as fits, with no word in halves. The panel shows the command next to it."""
    return text if len(text) <= limit else text[: limit + 1].rsplit(" ", 1)[0][:limit]


def label_of(command: str) -> str:
    return _told(command)[1]


def unwrap_command(raw: str) -> str:
    """The script itself: codex logs `/bin/zsh -lc "<script>" in <directory>`."""
    found = re.match(r"^/(?:usr/)?bin/(?:ba|z|da)?sh\s+-\w*c\s+(.*?)(?:\s+in\s+/[^\n'\"]*)?$", raw.strip(), re.DOTALL)
    if not found:
        return raw.strip()
    try:
        words = shlex.split(found.group(1))
    except ValueError:
        words = []
    return words[0] if len(words) == 1 else found.group(1).strip("'\" ")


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
            verb = {"read": "Reading", "edit": "Editing"}.get(_TOOL_KINDS.get(name, ""), "")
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
            for path in ([entry["path"]] if entry.get("path") else []) + _PATCHED_RE.findall(entry.get("command", "")):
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
    whose = f"{listed([n.capitalize() for n in names])}'s" if names else "the"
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
