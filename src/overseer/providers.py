"""Pluggable CLI provider adapters (Claude Code, Codex, Antigravity, plus custom registry)."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import pathlib
import re
import signal
import subprocess
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set, TextIO, Tuple, Type, Union

from .specialists import ROLE_ALIASES, SpecialistProfile, get_specialist
from .state import atomic_write_text

# A phrase such as "rate limit" only reads as an error when the message stops there or says what
# happened to it: "rate limit exceeded", but not "rate limit middleware".
_PHRASE_END = r"(?=[\s_-]*(?:$|[^\w\s]|exceeded|reached|hit|error|has\b|for\b|resets?\b|until\b))"

# Messages a CLI prints in place of an answer, addressed to the account owner. They are specific
# enough to be recognised without an "error:" prefix, even as the whole output of a run that exited 0.
LIMIT_BANNERS = (
    rf"you(?:['’]ve| have) (?:hit|reached) your (?:[\w'’-]+ ){{0,4}}limit{_PHRASE_END}",
    rf"you(?:['’]re| are) (?:now )?out of (?:[\w-]+ ){{0,2}}(?:usage|credits){_PHRASE_END}",
    rf"your (?:org|organization|workspace|account) is out of (?:[\w-]+ ){{0,2}}(?:usage|credits){_PHRASE_END}",
    rf"(?:claude (?:ai |code )?usage limit|(?:individual|third-party) quota) reached{_PHRASE_END}",
)
AUTH_BANNERS = (
    r"(?:not logged in|(?:session|login) expired|login reached its time limit|invalid api key|(?:oauth|access|refresh) token)\b"
    r"[^\n]{0,200}(?:run /login|sign in again|log in again)",
    r"failed to authenticate: (?:oauth|your claude\.ai login|this login)\b",
    r"your (?:(?:access |refresh )?token|authentication session) could not be refreshed",
)

# Not a limit that comes back by itself: the account has no plan that includes the CLI.
PLAN_BANNERS = (
    r"claude code can['’]t use your claude subscription\b",
    r"to use codex with your chatgpt plan, upgrade to\b",
)

# Technical wording, also common in code and prose: only looked for in a provider's own error message.
RATE_LIMIT_PATTERNS = (
    r"\b(?:http(?:/[\d.]+)?|status|code|error|rejected)\W{0,3}(?:code\W{0,3})?429\b",
    rf"(?:\b429\W{{1,3}})?too many requests{_PHRASE_END}",
    rf"(?<!\w)rate[\s_-]*limit(?:s|ed)?{_PHRASE_END}",
    rf"usage limit{_PHRASE_END}",
    rf"quota (?:has been )?(?:exceeded|reached|exhausted){_PHRASE_END}",
    rf"exceeded your (?:current )?quota{_PHRASE_END}",
    rf"hit your limit{_PHRASE_END}",
    rf"resource(?:_| has been )exhausted{_PHRASE_END}",
)
AUTH_ERROR_PATTERNS = (
    rf"not logged in{_PHRASE_END}",
    rf"authentication[\s_](?:failed|error){_PHRASE_END}",
    rf"failed to authenticate{_PHRASE_END}",
    rf"invalid api key{_PHRASE_END}",
    rf"(?<!\w)unauthorized{_PHRASE_END}",
    r"(?:please |(?<=\S ))re-?authenticate",
)

# (status, reason, banner regex, regex for the text of an error message)
_ERROR_KINDS = tuple(
    (status, reason, re.compile("|".join(banners), re.I), re.compile("|".join(banners + patterns), re.I))
    for status, reason, banners, patterns in (
        ("PLAN_ENDED", "the plan of the account ended", PLAN_BANNERS, ()),
        ("RATE_LIMIT", "rate limit / quota reached", LIMIT_BANNERS, RATE_LIMIT_PATTERNS),
        ("AUTH_ERROR", "provider authentication error", AUTH_BANNERS, AUTH_ERROR_PATTERNS),
    )
)

# Where a message starts, past icons, quotes and a `program:` prefix. Diff lines never qualify.
_MESSAGE_START = re.compile(r"[^\w+@-]*(?:[\w.-]+:\s+)?")
_ERROR_LINE = re.compile(
    r"(?![+@-])(?:[EF]\d{4} "
    r"|.{0,60}?(?:\b\w*(?i:error|failed|fatal)\s*(?::\s+\S|\(\d{3}\b)|\b(?:ERROR|FATAL|AGY_ERROR)\b))"
)
# How the log of an agent that prints events tells what it did: the tools that it used, and its own words.
TOOL_MARK, SAID_MARK = "▸ ", "◦ "
# What the label of a tool leaves out, as JSON: the command or the path it was called with, and later how it ended.
# The panel shows it; the terminal does not.
STEP_MARK = "· "
# glog info/warning lines: routine noise (agy logs "not logged into Antigravity" on every run).
_ROUTINE_LOG_LINE = re.compile(rf"[IWD]\d{{4}} \d\d:|{TOOL_MARK}|{SAID_MARK}|{STEP_MARK}")
# The message that explains why a CLI stopped is at the end of its log; what comes before it is the
# transcript of the work (diffs, sources, test output).
_ERROR_TAIL_LINES = 20

# In the order in which they count when a reply reports several.
STATUS_TOKENS = ("NEEDS_CONTEXT", "BLOCKED", "DONE_WITH_CONCERNS", "DONE")


@dataclasses.dataclass
class ProviderResult:
    provider: str
    role: str
    status: str  # DONE | DONE_WITH_CONCERNS | NEEDS_CONTEXT | BLOCKED | RATE_LIMIT | AUTH_ERROR | PLAN_ENDED | TIMEOUT | CRASH
    exit_code: int
    out_path: pathlib.Path
    log_path: pathlib.Path
    session_id: str = ""
    suggested_commit: str = ""
    reason: str = ""
    retry_after_seconds: Optional[float] = None


def _extract_session_id(log_text: str) -> str:
    """The id a CLI prints on a line of its own (`session id: 0199...`) in its log.

    The answer is never searched: it is model output, where `session_id = ...` is just code.
    """
    m = re.search(
        r"(?im)^[ \t]*(?:session|conversation)[ _-]*id[ \t]*[:=][ \t]*(?=[a-z._-]*\d)([a-z0-9][a-z0-9._-]{5,})[ \t]*$",
        log_text,
    )
    return m.group(1) if m else ""


# Models decorate signal lines (backticks, bold, indentation, a trailing period); tolerate that
# around the label and the token, but still require the signal to start its line. `\b` does not end a
# token here: the underscore of _italics_ counts as part of the word.
SIGNAL_LEAD = r"^[ \t>#*`_-]*"
SIGNAL_COLON = r"[ \t*`_]*:[ \t*`_]*"
_CONTROL_RE = re.compile(
    rf"(?im){SIGNAL_LEAD}OVERSEER_NEXT{SIGNAL_COLON}(CONTINUE|DONE|PAUSE_FOR_USER)(?![a-z0-9])[ \t*`_]*(.*)$"
)


def parse_control_signal(text: str) -> Tuple[str, str]:
    """Returns the last control signal of the reply and the note written after it, if any.

    CONTINUE and DONE take a note only behind punctuation, as in `DONE (goal completed)`: a sentence
    such as "DONE when the tests pass" is not a signal. PAUSE_FOR_USER takes any text, because missing
    it would publish work that waits for the user.
    """
    found = "", ""
    for match in _CONTROL_RE.finditer(text):
        signal, note = match.group(1).upper(), match.group(2)
        if signal == "PAUSE_FOR_USER" or not note.strip() or note[0] in ":.(-–—":
            found = signal, re.sub(r"^[:.–—-]", "", note).strip().rstrip("*`_. ")
    return found


STORY_LINE_RE = re.compile(rf"(?im){SIGNAL_LEAD}OVERSEER_(?:IDEA|DONE_WHEN|REPLY){SIGNAL_COLON}.*$")  # what a turn says about the stories, and to the user
REJECTED_RE = re.compile(rf"(?im){SIGNAL_LEAD}OVERSEER_REVIEW{SIGNAL_COLON}REJECTED(?![a-z0-9])")
# Narrower than the others, because it releases a push: no quote, list, diff or indented code marker
# before it, and nothing after it.
APPROVED_RE = re.compile(rf"(?i)^ {{0,3}}(?:#+ +)?[*`_]*OVERSEER_REVIEW{SIGNAL_COLON}APPROVED[\s*`_.]*$")


_CONTROL_LINE = re.compile(r"[\s>*_`-]*OVERSEER_[A-Z]+\s*:")
_LIST_MARKER = r"(?:[-*+•]|\d+[.)])\s+"
_COMMIT_LABEL = re.compile(
    rf"\s*(?:#{{1,6}}\s+|{_LIST_MARKER})?(?P<open>[*_`]*)"
    r"(?P<label>suggested\s+commit(?:\s+message)?|commit(?:\s+message|\s+sugerido)?)"
    r"(?P<close>[*_`]*)\s*:(?P<value>.*)",
    re.I,
)
_CONVENTIONAL_HEADER = re.compile(r"[a-z]+(?:\([^)]*\))?!?:\s*\S")


def _message_below(lines: List[str]) -> str:
    """The message when the label stands alone and the text comes under it, maybe in a code block."""
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith(("```", "~~~")):
            return "" if _CONTROL_LINE.match(stripped) else re.sub(rf"^{_LIST_MARKER}", "", stripped)
    return ""


def _strip_markdown_wrapping(value: str) -> str:
    """Removes decoration around the whole message; inline code inside it is part of the message."""
    while True:
        value = value.strip()
        code = re.match(r"(`{1,2})(.+?)\1", value)
        if code and _CONVENTIONAL_HEADER.match(code.group(2).strip()):
            return code.group(2).strip()  # `feat: add x` (a remark after it is not the message)
        wrapped = re.fullmatch(r"(`{1,2}|\*\*|__|[*_\"'])(.+)\1", value)
        if not wrapped or wrapped.group(1) in wrapped.group(2):
            return value
        value = wrapped.group(2)


def extract_suggested_commit(text: str) -> str:
    """The message of the first `Suggested commit: <message>` line, without markdown decoration.

    Accepts a list marker or heading, and bold or code around the label, the message or both.
    Returns "" when no line carries a message.
    """
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        m = _COMMIT_LABEL.match(line)
        if not m:
            continue
        value = m.group("value").strip()
        if m.group("open") and not m.group("close"):
            # Decoration opened before the label closes right after the colon or at the end of the line.
            closing = m.group("open")[::-1]
            if value.startswith(closing):
                value = value[len(closing) :]
            elif value.endswith(closing):
                value = value[: -len(closing)]
        value = _strip_markdown_wrapping(value) or _strip_markdown_wrapping(_message_below(lines[idx + 1 :]))
        # A bare "Commit:" also introduces a sha or a remark ("Commit: left to Overseer").
        if value and (m.group("label").lower() != "commit" or _CONVENTIONAL_HEADER.match(value)):
            return value
    return ""


def _banner_kind(line: str) -> Tuple[str, str]:
    start = _MESSAGE_START.match(line).end()  # type: ignore[union-attr]
    for status, reason, banner, _ in _ERROR_KINDS:
        if banner.match(line, start):
            return status, reason
    return "", ""


def _error_kind(lines: List[str]) -> Tuple[str, str]:
    """(status, reason) of the last provider error in `lines`, or two empty strings.

    Technical wording counts only in a line that is itself an error message: one with an error prefix,
    or the final line when it starts with that wording.
    """
    for idx, line in enumerate(reversed(lines)):
        kind = _banner_kind(line)
        if kind[0]:
            return kind
        is_error = _ERROR_LINE.match(line)
        if not is_error and idx > 0:
            continue
        start = _MESSAGE_START.match(line).end()  # type: ignore[union-attr]
        for status, reason, _, message in _ERROR_KINDS:
            if message.search(line) if is_error else message.match(line, start):
                return status, reason
    return "", ""


def _provider_error(*, answer: str, log_text: str, failed: bool) -> Tuple[str, str]:
    """Limit or authentication error reported by the CLI itself, as (status, reason).

    The answer is model output and may legitimately talk about "429", "rate limit" or "unauthorized",
    so in it only a banner that replaces the answer counts or, when the run failed, its closing line.
    """
    answer_lines = [ln.strip() for ln in answer.splitlines() if ln.strip()]
    if 0 < len(answer_lines) <= 3:
        kind = _banner_kind(answer_lines[0])
        if kind[0]:
            return kind
    if not failed:
        return "", ""
    kind = _error_kind(answer_lines[-1:])
    if kind[0]:
        return kind
    log_lines = [ln.strip() for ln in log_text.splitlines() if ln.strip()]
    return _error_kind([ln for ln in log_lines if not _ROUTINE_LOG_LINE.match(ln)][-_ERROR_TAIL_LINES:])


_STATUS_NAMES = "|".join(STATUS_TOKENS)
# What may stand between the token and the reason. Without it ("STATUS: BLOCKED pauses the loop") the line
# is prose, and "STATUS: BLOCKED | DONE" lists the possible states.
_REASON_SEPARATOR = (
    r"(?:[:;\u2013\u2014\u2192]|(?<=\s)-+>?|-+>?(?=\s)|\.(?=[\s*`_])|(?=[(\[])"
    rf"|[,|](?![\s*`_]*(?:or\s+[*`_]*)?(?:{_STATUS_NAMES})))"
)
_STATUS_LABEL = r"[\s>#*`_-]*(?i:status)[*`_]*\s*:[\s*`_]*"
_LABELLED_STATUS = re.compile(
    rf"{_STATUS_LABEL}(?P<token>{_STATUS_NAMES})[\s*`_]*(?:(?:\.[\s*`_.]*)?|{_REASON_SEPARATOR}(?P<reason>.*))"
)
# In the opening and the closing line, where a report stands, these two need no separator: missing one would
# publish work that waits for the user.
_STOPPING_STATUS = re.compile(
    rf"{_STATUS_LABEL}(?P<token>NEEDS_CONTEXT|BLOCKED)(?!\w)"
    rf"(?![\s*`_]*(?:[/|,]|or\s)[\s*`_]*(?:or\s+[*`_]*)?(?:{_STATUS_NAMES}))(?P<reason>.*)"
)
# "`STATUS: BLOCKED` - pauses the loop" explains the marker instead of using it.
_EXPLAINED_STATUS = re.compile(rf"[^`\w]*`(?i:status)\s*:\s*(?:{_STATUS_NAMES})`[\s*`_.]*[^\s*`_.]")
_BARE_STATUS = re.compile(rf" {{0,3}}(?:#+ +)?[*`_]*({_STATUS_NAMES})[*`_.]*\s*")
_FENCE = re.compile(r"\s*(`{3,}|~{3,})([^`]*)")


def next_fence(fence: str, line: str) -> str:
    """The code fence that is open after `line`, when `fence` ("" for none) was open before it."""
    match = _FENCE.fullmatch(line)
    if match and not fence:
        return match.group(1)
    return "" if match and match.group(1).startswith(fence) and not match.group(2).strip() else fence


def _in_code_block(lines: List[str]) -> bool:
    """Whether a fenced code block is still open after these lines."""
    fence = ""
    for line in lines:
        fence = next_fence(fence, line)
    return bool(fence)


def parse_review_verdict(text: str) -> str:
    """Returns APPROVED, REJECTED or "" (no verdict).

    Fails closed: a rejection line counts wherever it is, even with text after it, and an approval
    counts only as the closing line of the reply, outside any quote or code block. Elsewhere it may be
    a line the reviewer is only talking about.
    """
    if REJECTED_RE.search(text or ""):
        return "REJECTED"
    *body, closing = (text or "").rstrip().split("\n")
    return "APPROVED" if APPROVED_RE.match(closing) and not _in_code_block(body) else ""


def _lines_outside_code_blocks(text: str) -> List[str]:
    kept: List[str] = []
    block: List[str] = []
    fence = ""
    for line in text.splitlines():
        before, fence = fence, next_fence(fence, line)
        if fence and not before:
            block = []
        elif fence:
            block.append(line)
        elif not before:
            kept.append(line)
    # A block that never closes would hide the rest of the report, status line included.
    return kept + block if fence else kept


def _clean_reason(text: str) -> str:
    """The reason without the brackets around it or the end of a decoration that began before it."""
    text = text.strip()
    for mark in ("**", "`", "*"):  # not "_", which is part of names such as API_KEY
        if text.count(mark) % 2 == 0:
            continue
        if text.endswith(mark):
            text = text[: -len(mark)].rstrip()
        elif text.startswith(mark):
            text = text[len(mark) :].lstrip()
    bracketed = re.fullmatch(r"[(\[]([^()\[\]]*)[)\]]\.?", text)
    return bracketed.group(1).strip() if bracketed else text


def _reported_status(answer: str) -> Tuple[str, str]:
    """The status the agent reported and the reason it gave on the same line, or two empty strings.

    `STATUS: <token>` counts on any line, alone or followed by a separator and the reason. A bare token,
    or a reason without a separator, is a report only in the opening or the closing line; elsewhere (a
    list of state names, quoted output) it is content, like a word inside prose.
    """
    lines = [ln for ln in _lines_outside_code_blocks(answer) if ln.strip()]
    body = [ln for ln in lines if not _CONTROL_LINE.match(ln) and not _COMMIT_LABEL.match(ln)]
    ends = body[:1] + body[-1:]
    labelled = [
        _LABELLED_STATUS.fullmatch(ln) or (_STOPPING_STATUS.fullmatch(ln) if ln in ends else None)
        for ln in lines
        if not _EXPLAINED_STATUS.match(ln)
    ]
    bare = [_BARE_STATUS.fullmatch(ln) for ln in ends]
    reported = [(m.group("token"), _clean_reason(m.group("reason") or "")) for m in labelled if m]
    reported += [(m.group(1), "") for m in bare if m]
    for token in STATUS_TOKENS:
        reasons = [reason for name, reason in reported if name == token]
        if reasons:
            return token, next(filter(None, reasons), "")
    return "", ""


def classify_output(
    *,
    provider: str,
    role: str,
    exit_code: int,
    out_text: str,
    log_text: str,
    out_path: pathlib.Path,
    log_path: pathlib.Path,
    timed_out: bool = False,
) -> ProviderResult:
    session_id = _extract_session_id(log_text)
    suggested_commit = extract_suggested_commit(out_text)

    if timed_out:
        return ProviderResult(
            provider=provider,
            role=role,
            status="TIMEOUT",
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason="execution timed out",
        )

    answered = bool(out_text.strip())
    error_status, error_reason = _provider_error(
        answer=out_text, log_text=log_text, failed=exit_code != 0 or not answered
    )
    if error_status:
        return ProviderResult(
            provider=provider,
            role=role,
            status=error_status,
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason=error_reason,
        )

    if exit_code != 0 or not answered:
        return ProviderResult(
            provider=provider,
            role=role,
            status="CRASH",
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason=f"provider exited with code {exit_code}" + ("" if answered else " without an answer"),
        )

    token, token_reason = _reported_status(out_text)
    if token:
        return ProviderResult(
            provider=provider,
            role=role,
            status=token,
            exit_code=0,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            suggested_commit=suggested_commit,
            reason=f"report indicated {token}" + (f": {token_reason}" if token_reason else ""),
        )

    return ProviderResult(
        provider=provider,
        role=role,
        status="DONE",
        exit_code=0,
        out_path=out_path,
        log_path=log_path,
        session_id=session_id,
        suggested_commit=suggested_commit,
        reason="completed with exit 0",
    )


# Roles the loop derives on its own use the spec of the role they come from.
_BASE_ROLES = {"implement_strong": "implement", "re_review": "review", "final_review": "review"}


# How long a cancelled CLI has to exit on its own before it is killed.
_STOP_GRACE_SECONDS = 3.0
_KILL_WAIT_SECONDS = 2.0
SIGNAL_HOLD_SECONDS = 5  # how long the records of a turn, which take a moment, may keep a Ctrl+C waiting
_PS = "/bin/ps"  # not whatever has that name in PATH
_PS_TIMEOUT_SECONDS = 2.0


def _open_private(path: pathlib.Path) -> TextIO:
    """Opens an empty file that only the owner can read. A file left by an earlier run is removed
    instead of truncated, because it would keep its old mode."""
    path.unlink(missing_ok=True)
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8")


def _open_to_read(path: pathlib.Path) -> TextIO:
    """Opened before the CLI starts, it can still be read after an agent that cleans ignored files
    (`git clean -fdx`) removed it. It has a position of its own: the CLI keeps writing at the end."""
    return path.open("r", encoding="utf-8", errors="ignore")


def _read_text(path: pathlib.Path) -> str:
    """Empty when the file is gone: an agent can clean ignored files, this turn's included."""
    return path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else ""


def _append_private(path: pathlib.Path, text: str) -> None:
    """Creates the file, and its directory, again when the agent removed them during the turn. JSON can carry half of
    a character, which no encoding takes: it becomes a question mark."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8", errors="replace") as fh:
        fh.write(text)


@contextlib.contextmanager
def _removed_on_exit(*paths: pathlib.Path) -> Iterator[None]:
    try:
        yield
    finally:
        for path in paths:
            with contextlib.suppress(OSError):  # must not replace the exception that is on its way out
                path.unlink(missing_ok=True)


def _record_output(
    log_path: pathlib.Path, stdout: TextIO, stderr: TextIO, note: str = "", *, stderr_in_log: bool
) -> Tuple[str, str]:
    """Adds what the CLI printed to the log, then `note`. Returns its stdout and the log as it was
    before stdout was copied there: stdout is the answer, not a provider message."""
    stdout_text = stdout.read()
    if not stderr_in_log or not log_path.is_file():
        _append_private(log_path, stderr.read())
    log_text = _read_text(log_path)
    added = ("\n" + stdout_text if stdout_text else "") + note
    if added:
        _append_private(log_path, added)
    return stdout_text, log_text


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


class EventStream:
    """Follows a CLI that prints what happens as it happens, one JSON object to a line (Claude Code, with
    `--output-format stream-json`). What the agent does goes to the log, for the activity panel, and the answer
    is kept. Lines that are no events are the answer of a CLI that does not know that format."""

    def __init__(self, printed: TextIO, log_path: pathlib.Path, tell_usage: Callable[[Mapping[str, Any]], None] = lambda windows: None) -> None:
        self._printed = printed
        self._tell_usage = tell_usage
        self._log_path = log_path
        self._unfinished = b""
        self._session = ""
        self._said = ""  # not in the log yet: when nothing follows, it is the answer
        self._plain: List[str] = []
        self._answers: Optional[List[str]] = None  # one for each result; None before the first

    def read(self, *, last: bool = False) -> None:
        """Takes in what was printed since the last time."""
        # As bytes: a read may end inside a character.
        *lines, self._unfinished = (self._unfinished + self._printed.buffer.read()).split(b"\n")  # type: ignore[attr-defined]
        if last:
            lines.append(self._unfinished)
            self._unfinished = b""
        notes = [note for line in lines for note in self.notes_of(line.decode("utf-8", "replace"))]
        if last:
            notes += self._say("")
            if self._answers is not None:  # then these are messages of the CLI
                notes += [line for line in self._plain if line.strip()]
        if notes:
            with contextlib.suppress(OSError):  # no reason to stop the agent
                _append_private(self._log_path, "".join(f"{note}\n" for note in notes))

    def answer(self) -> str:
        return "\n".join(self._plain) if self._answers is None else "\n\n".join(self._answers)

    def _say(self, text: str) -> List[str]:
        """Holds this text back, and returns the line for the one that was."""
        before, self._said = self._said, " ".join(text.split())
        return [f"{SAID_MARK}{before[:2000]}"] if before else []

    def notes_of(self, line: str) -> List[str]:
        """The lines that the log gets for this one."""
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
                self._tell_usage(windows)
            return []
        message = event.get("message")
        blocks = message.get("content") if kind in ("assistant", "user") and isinstance(message, dict) else None
        if kind == "user":  # what the tools answered
            return [
                _step_note(id=block.get("tool_use_id"), at=event.get("timestamp"), ok=not block.get("is_error"))
                for block in (blocks if isinstance(blocks, list) else ())
                if isinstance(block, dict) and block.get("type") == "tool_result"
            ]
        notes: List[str] = []
        for block in blocks if isinstance(blocks, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = str(block.get("name") or "a tool")
                notes += [
                    *self._say(""),
                    f"{TOOL_MARK}{_tool_label(name, block.get('input'))}",
                    _step_note(id=block.get("id"), at=event.get("timestamp"), **_step_details(name, block.get("input"))),
                ]
            text = block.get("text") or block.get("thinking")
            if isinstance(text, str) and text.strip() and not event.get("parent_tool_use_id"):  # not of an agent of the agent
                notes += self._say(text)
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
        """The end of a turn of the agent. Another may follow, as when something that it left running ended."""
        text, errors = event.get("result"), event.get("errors")
        self._answers = self._answers or []
        if isinstance(text, str) and text.strip():
            self._answers.append(text)
            if self._said in " ".join(text.split()):
                self._said = ""
        return [*self._say(""), *(f"error: {' '.join(str(error).split())}" for error in (errors if isinstance(errors, list) else ()))]


def _with_descendants(groups: List[int]) -> List[int]:
    """These process groups, then those of everything that descends from their members: an agent CLI
    gives the commands it runs a group or a session of their own. When `ps` cannot tell, only the first."""
    try:
        listing = subprocess.run(
            [_PS, "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_SECONDS,
            check=True,
        )
        rows = [(int(pid), int(parent), int(group)) for pid, parent, group in map(str.split, listing.stdout.splitlines())]
    except (OSError, ValueError, subprocess.SubprocessError):
        return groups
    found = dict.fromkeys(groups)
    members: Set[int] = set()
    grew = True
    while grew:
        new = [(pid, group) for pid, parent, group in rows if pid not in members and (group in found or parent in members)]
        members.update(pid for pid, _ in new)
        found.update(dict.fromkeys(group for _, group in new))
        grew = bool(new)
    found.pop(os.getpgrp(), None)  # they are in other sessions, so it cannot be there: never to be risked
    return list(found)


def _group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except (ProcessLookupError, PermissionError):  # macOS answers EPERM when only zombies are left
        return False
    return True


def stop_process_tree(proc: "subprocess.Popen[Any]") -> None:
    """Ends a process started in a session of its own and whatever it started (tests, dev servers).
    Waits for all of them, so nothing is still writing to the repository when the next turn begins.

    SIGTERM goes first because git removes its lock files on it: a leftover `index.lock` would block
    every later git command in the repository.
    """
    if os.name != "posix":
        proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(_KILL_WAIT_SECONDS)
        return
    _stop_groups(proc.pid, lambda: proc.poll() is None)


def stop_orphan(leader: int) -> None:
    """The same for one that another Overseer started, and did not live to end."""
    if os.name == "posix" and leader != os.getpgrp():
        _stop_groups(leader, lambda: False)


def _stop_groups(leader: int, leader_runs: Callable[[], bool]) -> None:
    groups = [leader]

    def send(signum: int) -> None:
        for group in groups:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signum)

    def alive() -> bool:
        running = leader_runs()  # asked every time: it also takes the exit code of a child
        # One that is gone is forgotten: its number may be given to a process that is not ours.
        groups[:] = filter(_group_alive, groups)
        return running or bool(groups)

    def wait(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while alive() and time.monotonic() < deadline:
            time.sleep(0.05)

    try:
        groups = _with_descendants(groups)  # before the signal: what loses its parent cannot be found any more
        send(signal.SIGTERM)
        wait(_STOP_GRACE_SECONDS)
    finally:  # one more Ctrl+C must not spare a process that ignores SIGTERM
        if alive():
            try:
                groups = _with_descendants(groups)
            finally:
                send(signal.SIGKILL)
                wait(_KILL_WAIT_SECONDS)


@contextlib.contextmanager
def signals_held() -> Iterator[None]:
    """Makes what would end Overseer wait until the block is done: cut short, it would leave commits or files
    of an agent without a record. When the block hangs, one more signal after SIGNAL_HOLD_SECONDS ends it;
    the next run then finds the open turn."""
    if threading.current_thread() is not threading.main_thread():  # the only one that gets signals
        yield
        return
    held: List[Tuple[int, float]] = []
    previous: Dict[int, Any] = {}

    def release() -> None:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

    def hold(signum: int, _frame: object) -> None:
        held.append((signum, time.monotonic()))
        if len(held) > 1 and held[-1][1] - held[0][1] >= SIGNAL_HOLD_SECONDS:
            release()
            signal.raise_signal(signum)

    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):  # Windows has only the first two
        signum = getattr(signal, name, None)
        if signum is not None and signal.getsignal(signum) not in (None, signal.SIG_IGN):
            previous[signum] = signal.signal(signum, hold)
    try:
        yield
    finally:
        release()
        for signum in sorted({signum for signum, _ in held}, key=signal.SIGINT.__eq__):
            signal.raise_signal(signum)  # Ctrl+C last: at the prompt it does not end Overseer, the others do


def start_process(command: Union[str, List[str]], **options: Any) -> "subprocess.Popen[Any]":
    """Popen in a session of its own. A signal that comes while the process starts waits until there is
    something to stop: an exception inside Popen would leave it running."""
    proc = None
    try:
        with signals_held():
            proc = subprocess.Popen(command, start_new_session=os.name == "posix", **options)
        return proc
    except BaseException:
        if proc is not None:
            stop_process_tree(proc)
        raise


@contextlib.contextmanager
def _exit_on_termination() -> Iterator[None]:
    """The CLI runs in its own session, so closing the terminal does not reach it. While it runs, the
    signals that would kill Overseer on the spot raise SystemExit instead, and the CLI is stopped on
    the way out."""
    previous = {}
    if os.name == "posix" and threading.current_thread() is threading.main_thread():

        def leave(signum: int, _frame: object) -> None:
            raise SystemExit(128 + signum)

        for signum in (signal.SIGHUP, signal.SIGTERM, signal.SIGQUIT):
            if signal.getsignal(signum) is signal.SIG_DFL:  # `nohup` and custom handlers stay in charge
                previous[signum] = signal.signal(signum, leave)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


class ProviderAdapter:
    """Base adapter for plugging any subscription CLI agent into Overseer."""

    name: str = ""
    # Executable to launch: a name looked up in PATH, or the path that make_adapters() received.
    binary: str = ""
    # True when the CLI itself writes to the `log_path` it receives in build_command.
    cli_writes_log: bool = False
    # True when the CLI prints events (see EventStream), and not only its answer when it is done.
    prints_events: bool = False

    def __init__(
        self,
        repo_root: pathlib.Path,
        env: Dict[str, str],
        *,
        agent_files: Optional[Dict[str, str]] = None,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.env = dict(env)
        self.agent_files = dict(agent_files or {})
        # Role -> model and effort that the user chose in the panel for this agent.
        self.tuning: Mapping[str, Mapping[str, str]] = {}

    def profile_for(self, role: str) -> SpecialistProfile:
        profile = get_specialist(role)
        return profile.tuned_for(self.name, self.tuning.get(profile.role, {}))

    def _prepare_role_prompt(self, role: str, prompt_path: pathlib.Path, out_path: pathlib.Path) -> pathlib.Path:
        canonical = ROLE_ALIASES.get(role, role)
        candidates = (role, canonical, _BASE_ROLES.get(canonical, ""))
        rel = next((self.agent_files[r] for r in candidates if self.agent_files.get(r)), "")
        if not rel:
            return prompt_path
        spec_path = self.repo_root / rel
        if not spec_path.is_file():
            return prompt_path
        spec_text = spec_path.read_text(encoding="utf-8", errors="ignore").strip()
        if spec_text.startswith("---"):
            parts = spec_text.split("---", 2)
            if len(parts) == 3:
                spec_text = parts[2].strip()
        if not spec_text:
            return prompt_path
        orig = prompt_path.read_text(encoding="utf-8")
        profile = self.profile_for(role)
        combined = f"Overseer · {profile.label} ({profile.describe_for(self.name)})\n\n{spec_text}\n\n---\n\n{orig}"
        enriched = out_path.with_name(f"{out_path.stem}.role-prompt.md")
        atomic_write_text(enriched, combined)
        return enriched

    def build_env_for_role(self, role: str) -> Dict[str, str]:
        return dict(self.env)

    def started(self, pid: int) -> None:
        """Called by `run` with the process of the CLI. Overseer puts its own function here, to find an agent that
        goes on working after Overseer was killed."""

    def used(self, windows: Mapping[str, Any]) -> None:
        """Called by `run` when the CLI says how much of its quota is used. Overseer puts its own function here too."""

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        raise NotImplementedError

    def run(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Turn numbers repeat (after /new, or when a turn recorded no answer): never let a stale
        # answer file from an earlier run be read back as this run's output. The empty file is there
        # for the CLIs that write their answer themselves: they keep its private mode.
        _open_private(out_path).close()
        log_path = pathlib.Path(f"{out_path}.log")
        effective_prompt = self._prepare_role_prompt(role, prompt_path, out_path)
        cmd = self.build_command(role, effective_prompt, out_path, log_path, resume_id=resume_id)
        run_env = self.build_env_for_role(role)

        timed_out = False
        steered = False
        launch_error = ""
        exit_code = 0
        stdout_path = out_path.with_name(f"{out_path.stem}.stdout.tmp")
        # Two writers with their own offsets in one file overwrite each other, so stderr goes to the log
        # only when nothing else is written there; otherwise it is appended after the process ends.
        stderr_path = log_path
        stderr_in_log = not (self.cli_writes_log or self.prints_events)
        if not stderr_in_log:
            _open_private(log_path).close()
            stderr_path = out_path.with_name(f"{out_path.stem}.stderr.tmp")
        temporaries = [path for path in (stdout_path, stderr_path) if path != log_path]
        deadline = time.monotonic() + timeout

        with (
            _exit_on_termination(),
            _removed_on_exit(*temporaries),
            _open_private(stderr_path) as err_fh,
            _open_private(stdout_path) as out_fh,
            _open_to_read(stderr_path) as err_reader,
            _open_to_read(stdout_path) as out_reader,
        ):
            events = EventStream(out_reader, log_path, lambda windows: self.used(windows)) if self.prints_events else None

            def answer() -> TextIO:
                if events is None:
                    return out_reader
                events.read(last=True)
                return io.StringIO(events.answer())

            try:
                proc = start_process(
                    cmd,
                    cwd=str(self.repo_root),
                    env=run_env,
                    # The terminal belongs to Overseer's live input, and a CLI that reads an open pipe
                    # to its end would hang.
                    stdin=subprocess.DEVNULL,
                    stdout=out_fh,
                    stderr=err_fh,
                    text=True,
                )
            except (OSError, ValueError) as exc:  # ValueError: NUL byte in the prompt or in a variable
                launch_error = f"could not start the {self.name} CLI: {exc}"
            else:
                try:
                    self.started(proc.pid)
                    while proc.poll() is None:
                        if events is not None:
                            events.read()
                        steered = cancel_event is not None and cancel_event.is_set()
                        timed_out = not steered and time.monotonic() >= deadline
                        if steered or timed_out:
                            stop_process_tree(proc)
                            break
                        time.sleep(0.15)
                except BaseException:
                    stop_process_tree(proc)
                    with contextlib.suppress(OSError):
                        _record_output(log_path, answer(), err_reader, stderr_in_log=stderr_in_log)
                    raise
                exit_code = proc.returncode if proc.returncode is not None else 0

            note = ""
            if timed_out:
                note = f"\n[OVERSEER TIMEOUT after {timeout}s]\n"
            if launch_error:
                note = f"\n[OVERSEER {launch_error}]\n"
            # An interrupted run keeps its partial output in the log only: the answer file holds finished answers.
            stdout_full, log_text = _record_output(
                log_path, answer(), err_reader, note, stderr_in_log=stderr_in_log
            )

        if launch_error:
            return ProviderResult(
                provider=self.name,
                role=role,
                status="CRASH",
                exit_code=127,
                out_path=out_path,
                log_path=log_path,
                reason=launch_error,
            )

        if steered:
            return ProviderResult(
                provider=self.name,
                role=role,
                status="STEERED",
                exit_code=exit_code,
                out_path=out_path,
                log_path=log_path,
                reason="interrupted by live user steer",
            )

        if not timed_out and (not out_path.exists() or out_path.stat().st_size == 0):
            _append_private(out_path, stdout_full)

        out_text = _read_text(out_path)
        return classify_output(
            provider=self.name,
            role=role,
            exit_code=exit_code,
            out_text=out_text,
            log_text=log_text,
            out_path=out_path,
            log_path=log_path,
            timed_out=timed_out,
        )


class ClaudeAdapter(ProviderAdapter):
    name = "claude"
    binary = "claude"
    prints_events = True

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = self.profile_for(role)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        model = self.env.get("OVERSEER_CLAUDE_MODEL", profile.claude_model)
        effort = self.env.get("OVERSEER_CLAUDE_EFFORT", profile.claude_effort)
        cmd = [
            self.binary,
            "-p",
            prompt_text,
            "--model",
            model,
            "--effort",
            effort,
            "--permission-mode",
            "bypassPermissions" if profile.write_access else "plan",
            "--output-format",  # the default one prints nothing until the end
            "stream-json",
            "--verbose",  # which that one asks for
        ]
        if resume_id:
            cmd.extend(["--resume", resume_id])
        return cmd


class CodexAdapter(ProviderAdapter):
    name = "codex"
    binary = "codex"

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = self.profile_for(role)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        effort = self.env.get("OVERSEER_CODEX_EFFORT", profile.codex_effort)
        sandbox = self.env.get("OVERSEER_CODEX_SANDBOX", profile.codex_sandbox)
        cmd = [
            self.binary,
            "exec",
            "-C",
            str(self.repo_root),
            "-s",
            sandbox,
            "-c",
            f'model_reasoning_effort="{effort}"',
            *(["-m", profile.codex_model] if profile.codex_model else []),
            "-o",
            str(out_path),
            prompt_text,
        ]
        if resume_id:
            cmd = [self.binary, "exec", "resume", resume_id, "-o", str(out_path), prompt_text]
        return cmd


class AntigravityAdapter(ProviderAdapter):
    name = "antigravity"
    binary = "agy"
    cli_writes_log = True

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = self.profile_for(role)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        model = self.env.get("OVERSEER_AGY_MODEL", profile.agy_model)
        cmd = [
            self.binary,
            "-p",
            prompt_text,
            "--dangerously-skip-permissions",
            "--model",
            model,
            "--log-file",
            str(log_path),
        ]
        if resume_id:
            cmd.extend(["--conversation", resume_id])
        return cmd


ADAPTER_REGISTRY: Dict[str, Type[ProviderAdapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "antigravity": AntigravityAdapter,
}


def register_provider(name: str, adapter_cls: Type[ProviderAdapter]) -> None:
    """Registers a custom CLI adapter so Overseer can route to additional agents."""
    ADAPTER_REGISTRY[name.strip().lower()] = adapter_cls


def make_adapters(
    repo_root: pathlib.Path,
    provider_envs: Dict[str, Dict[str, str]],
    *,
    agent_files: Optional[Dict[str, str]] = None,
    binaries: Optional[Dict[str, str]] = None,
) -> Dict[str, ProviderAdapter]:
    """Builds one adapter per registered provider. `binaries` maps a provider to the executable its
    adapter must launch (the one preflight approved); the others keep their default name."""
    adapters = {
        name: cls(repo_root, provider_envs.get(name, {}), agent_files=agent_files)
        for name, cls in ADAPTER_REGISTRY.items()
    }
    # Set from outside the constructor so custom adapters with their own __init__ keep working.
    for name, path in (binaries or {}).items():
        if path and name in adapters:
            adapters[name].binary = path
    return adapters
