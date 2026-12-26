"""What a command does, in plain words: for the terminal and the panel, which both show the steps of an agent."""

from __future__ import annotations

import pathlib
import re
import shlex
from typing import List, Tuple

from .words import listed

PATCHED_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.MULTILINE)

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
TOOL_KINDS = {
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

# With one place for it to begin, however long the words of the command are: this runs while the agent works.
_NAME = r"[\w./~-]*[\w-]\.[A-Za-z]\w{0,7}\b"
_READ_RE = re.compile(rf"(?<![\w$*.-]){_NAME}(?![/*])")
_CHANGED_RE = re.compile(rf"(?<![\w.-]){_NAME}")

_INTO_FILE_RE = re.compile(r"(?:\s+\d?>>?\s*(?:\"[^\"]*\"|'[^']*'|[^\s'\"]+))+$")

_COMMON = {
    "test": (re.compile(r"\b(?:pytest|unittest|(?:npm|pnpm|yarn|cargo|go|make)\s+(?:run\s+)?test|jest|vitest)\b", re.IGNORECASE), "Running test suite"),
    "build": (re.compile(r"\b(?:npm\s+run\s+build|pnpm\s+build|cargo\s+build|go\s+build|make)\b", re.IGNORECASE), "Building project"),
}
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
        names = [pathlib.PurePath(n).name for n in PATCHED_RE.findall(command)]
        return "edit", f"Editing {listed(names)}" if names else "Editing files"
    parts = [(_kind_of_part(part), part) for part in parts_of(command[:4000])]
    kind = min((k for k, _ in parts if k), key=_STRENGTH.index, default="run")
    of_kind = [part for k, part in parts if k == kind] or [command.strip()]
    if kind == "read":
        names = dict.fromkeys(pathlib.PurePath(n).name for part in of_kind if _program(part) in _LOOKING for n in _READ_RE.findall(part))
        git = next((found.group(1) for found in (re.match(r"git\s+(?:-C\s+\S+\s+)?(diff|log|show|status|blame)\b", part) for part in of_kind) if found), "")
        return kind, f"Reading {listed(list(names))}" if names else {"log": "Reading the git history", "status": "Looking at what changed", "": "Looking around"}.get(git, "Reading the changes")
    if kind == "search":
        wanted = re.search(r"""(['"])(.{2,400}?)\1""", of_kind[0])
        words = [re.sub(r"\\[A-Za-z]|\[[^\]]*\]|[\\^$*?()\[\]{}+]", "", word).strip(" .:\"'/") for word in re.split(r"\\?\|", wanted.group(2) if wanted and "$" not in wanted.group(2)[:2] else "")]
        words = [word for word in words if len(word) > 2]
        return kind, f"Searching for {listed(words, 2)}" if words else "Searching the code"
    if kind == "edit":
        names = [pathlib.PurePath(n).name for n in _CHANGED_RE.findall(of_kind[0])]
        verb = {"rm": "Removing", "mv": "Moving", "cp": "Copying"}.get(_program(of_kind[0]), "Editing")
        return kind, f"{verb} {listed(names, 2)}" if names else f"{verb} files"
    if kind in _COMMON and _COMMON[kind][0].search(of_kind[0]):
        return kind, _COMMON[kind][1]
    words = _INTO_FILE_RE.sub("", of_kind[0]).split()
    language = _LANGUAGES.get(_program(of_kind[0]))
    if language and len(words) > 2 and re.fullmatch(r"-[BEIOPSsuvx]+", words[1]):
        del words[1]
    if kind == "run" and language and len(words) > 1 and re.match(r"-$|-\w*[ce]$|<<", words[1]):  # the script is in the command itself
        return kind, f"Running a {language} script"
    if language and len(words) > 1 and not words[1].startswith("-"):
        words = words[1:]
    return kind, f"Running {_whole_words(' '.join([pathlib.PurePath(words[0]).name, *words[1:]]))}" if words else "Running a command"


def kind_of(tool: str, command: str) -> str:
    return _told(command)[0] if command else TOOL_KINDS.get(tool, "run")


def _whole_words(text: str, limit: int = 110) -> str:
    """As much of it as a label has room for, with no word in halves. The panel shows the whole command next to it."""
    return text if len(text) <= limit else text[: limit + 1].rsplit(" ", 1)[0][:limit]


def label_of(command: str) -> str:
    """What it does, for the user. It is short, but not cut in the middle of a word."""
    return _told(command)[1]


def unwrap_command(raw: str) -> str:
    """The script itself: codex logs `/bin/zsh -lc "<script>" in <directory>`."""
    found = re.match(r"^/(?:usr/)?bin/(?:ba|z|da)?sh\s+-\w*c\s+(.*?)(?:\s+in\s+/[^\n'\"]*)?$", raw.strip(), re.DOTALL)
    if not found:
        return raw.strip()
    script = found.group(1)
    try:
        words = shlex.split(script)
    except ValueError:  # the terminal reads it line by line, so the quote may not end here
        return re.sub(r'\\(["\\$`])', r"\1", script[1:]) if script.startswith('"') else script.strip("' ")
    return words[0] if len(words) == 1 else script.strip("'\" ")
