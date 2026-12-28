"""Pluggable CLI provider adapters (Claude Code, Codex, Antigravity, OpenCode, plus custom registry)."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import math
import os
import pathlib
import re
import secrets
import signal
import subprocess
import threading
import time
from typing import Any, Callable, Collection, Dict, Iterator, List, Mapping, Optional, Set, TextIO, Tuple, Type, Union

from .acp import AcpEvents
from .environment import hidden
from .events import SAID_MARK, STEP_MARK, TOOL_MARK, CodexEvents, EventStream, Hooks, OpenCodeEvents, append_private as _append_private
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
    r"opencode go is not part of this account\b",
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


STORY_LINE_RE = re.compile(rf"(?im){SIGNAL_LEAD}OVERSEER_(?:IDEA|DONE_WHEN|REPLY|LATER|NOTE|FINDING|FIXED|LEFT){SIGNAL_COLON}.*$")  # what a turn says about the stories, and to the user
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


def _ends_a_turn(answer: str) -> bool:
    """Whether it has the line that an agent ends its turn with, so nothing more is to come."""
    return bool(parse_review_verdict(answer) or parse_control_signal(answer)[0] or _reported_status(answer)[0])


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
# Between the file of a role and the prompt. The file may be written for somebody who works without Overseer.
_WHICH_COUNTS = (
    "What is above is all of `{file}`, the file of the project for this role, so do not open it again. What follows is from Overseer. "
    "Where the two differ on who commits and pushes, on which files this turn may write, or on how the answer ends, what follows counts. Everything else above holds."
)


# How long a cancelled CLI has to exit on its own before it is killed.
_STOP_GRACE_SECONDS = 3.0
_KILL_WAIT_SECONDS = 2.0
SIGNAL_HOLD_SECONDS = 5  # how long the records of a turn, which take a moment, may keep a Ctrl+C waiting
# More than it takes to stop what is running and release the lock. A process that is still here after
# this lost the exception that was to end it: Python drops one raised inside a finalizer.
TERMINATION_GRACE_SECONDS = 15.0
_PS = "/bin/ps"  # not whatever has that name in PATH
_PS_TIMEOUT_SECONDS = 2.0
TURN_MARK = "OVERSEER_TURN"  # in the environment of all that a turn starts, however far it goes from the agent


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


def _marked(mark: str) -> Set[int]:
    """The processes that have this mark in their environment, as far as the system tells it. None when it does not."""
    said = f"{TURN_MARK}={mark}".encode()
    found: Set[int] = set()
    if os.path.isdir("/proc/self"):
        for entry in filter(str.isdigit, os.listdir("/proc")):
            with contextlib.suppress(OSError):  # it is gone, or of another user
                if said in pathlib.Path("/proc", entry, "environ").read_bytes().split(b"\0"):
                    found.add(int(entry))
        return found
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        listing = subprocess.run([_PS, "-A", "-E", "-ww", "-o", "pid=", "-o", "command="], stdin=subprocess.DEVNULL, capture_output=True, timeout=_PS_TIMEOUT_SECONDS, check=True)
        for line in listing.stdout.splitlines():
            pid = line.split(None, 1)[0] if said in line.split() else b""  # a value of several lines hides those after it
            if pid.isdigit():
                found.add(int(pid))
    return found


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
    _stop_groups([proc.pid], lambda: proc.poll() is None)


def stop_left_behind(mark: str) -> None:
    """Ends what a turn left running: a command in the background, whose shell is gone, has no parent that would lead to it. One that
    leads a session of its own stays, as a database or another service does: somebody else may use it by now."""
    if os.name != "posix":
        return
    groups = set()
    for pid in _marked(mark):
        with contextlib.suppress(OSError):  # it ended meanwhile
            if not _runs(os.getsid(pid)):
                groups.add(os.getpgid(pid))
    if groups - {os.getpgrp()}:
        _stop_groups(sorted(groups - {os.getpgrp()}), lambda: False)


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def stop_orphan(leader: int, runs: Callable[[], bool] = lambda: False) -> None:
    """The same for one that another Overseer started, and did not live to end. `runs` takes its exit code, when this process has to."""
    if os.name == "posix" and leader != os.getpgrp():
        _stop_groups([leader], runs)


def _stop_groups(groups: List[int], leader_runs: Callable[[], bool]) -> None:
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
def exit_on_termination(before: Callable[[], None] = lambda: None) -> Iterator[None]:
    """Makes SIGTERM, SIGHUP (the terminal was closed) and SIGQUIT (Ctrl+\\) end Overseer with an exception, after `before`.

    Agents, git and the verify command run in sessions of their own, which these signals do not reach.
    They are stopped, and the lock released, only by unwinding. While that happens other signals are
    ignored, Ctrl+C included: one more exception could cut it short.
    """
    previous: Dict[int, Any] = {}
    leaving_since: Optional[float] = None

    def leave(signum: int, _frame: object) -> None:
        nonlocal leaving_since
        now = time.monotonic()
        if leaving_since is not None and now - leaving_since < TERMINATION_GRACE_SECONDS:
            return
        leaving_since = now
        if signal.SIGINT not in previous:
            previous[signal.SIGINT] = signal.signal(signal.SIGINT, leave)
        before()
        raise SystemExit(128 + signum)

    if threading.current_thread() is threading.main_thread():  # the only one that may set handlers
        for name in ("SIGTERM", "SIGHUP", "SIGQUIT"):  # Windows has only the first
            signum = getattr(signal, name, None)
            if signum is not None and signal.getsignal(signum) is signal.SIG_DFL:  # `nohup` and custom handlers stay in charge
                previous[signum] = signal.signal(signum, leave)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


STAYS_SECONDS = 60.0  # how long a CLI may stay after the last word of its agent


class ProviderAdapter:
    """Base adapter for plugging any subscription CLI agent into Overseer."""

    name: str = ""
    # Executable to launch: a name looked up in PATH, or the path that make_adapters() received.
    binary: str = ""
    # True when the CLI itself writes to the `log_path` it receives in build_command.
    cli_writes_log: bool = False
    # True when the CLI prints events (see `events`), and not only its answer when it is done.
    prints_events: bool = False
    # True when it can take in what the user says in the middle of a turn. Then it gets its prompt on its stdin too.
    can_listen: bool = False
    # True when it gets its prompt there although it takes nothing in after that.
    prompt_on_stdin: bool = False
    # After how many seconds a turn is over when its model has not said or done anything. 0: it may take its whole time.
    patience: float = 0.0
    hooks: Hooks = Hooks()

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
        self.without: Collection[str] = ()  # what comes from the account of the user, and is left out in this project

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
        combined = f"Overseer · {profile.label} ({profile.describe_for(self.name)})\n\n{spec_text}\n\n---\n\n{_WHICH_COUNTS.format(file=rel)}\n\n{orig}"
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

    @property
    def listens(self) -> bool:
        return self.can_listen and self.env.get("OVERSEER_LIVE_MESSAGES", "").strip().lower() not in ("off", "no", "false", "0")

    def follow(self, role: str, printed: TextIO, log_path: pathlib.Path, hooks: Hooks) -> EventStream:
        """What reads the events of this CLI."""
        return EventStream(printed, log_path, hooks)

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
        mark = secrets.token_hex(8)
        run_env = {**self.build_env_for_role(role), TURN_MARK: mark}

        timed_out = False
        steered = False
        silent = False
        stayed = False  # the agent was through, and its CLI did not leave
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
        began = time.monotonic()
        deadline = began + timeout

        with (
            exit_on_termination(),
            _removed_on_exit(*temporaries),
            _open_private(stderr_path) as err_fh,
            _open_private(stdout_path) as out_fh,
            _open_to_read(stderr_path) as err_reader,
            _open_to_read(stdout_path) as out_reader,
        ):
            events = self.follow(role, out_reader, log_path, dataclasses.replace(self.hooks, usage=lambda windows: self.used(windows))) if self.prints_events else None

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
                    stdin=subprocess.PIPE if events is not None and (self.listens or self.prompt_on_stdin) else subprocess.DEVNULL,
                    stdout=out_fh,
                    stderr=err_fh,
                    text=True,
                )
            except (OSError, ValueError) as exc:  # ValueError: NUL byte in the prompt or in a variable
                launch_error = f"could not start the {self.name} CLI: {exc}"
            else:
                try:
                    self.started(proc.pid)
                    if events is not None and proc.stdin is not None:
                        events.begin(proc.stdin.buffer, effective_prompt.read_text(encoding="utf-8"))  # type: ignore[attr-defined]
                    through = math.inf  # when the agent said its last word
                    while proc.poll() is None:
                        if events is not None:
                            events.read()
                            events.pass_on()
                        now = time.monotonic()
                        through = min(through, now) if events is not None and events.is_over() and _ends_a_turn(events.answer()) else math.inf
                        steered = cancel_event is not None and cancel_event.is_set()
                        stayed = not steered and through <= now and now >= min(through + STAYS_SECONDS, deadline)
                        timed_out = not steered and not stayed and now >= deadline
                        silent = bool(self.patience) and events is not None and events.is_silent() and now - began >= self.patience
                        if steered or stayed or timed_out or silent:
                            stop_process_tree(proc)
                            break
                        time.sleep(0.15)
                except BaseException:
                    stop_process_tree(proc)
                    stop_left_behind(mark)
                    with contextlib.suppress(OSError):
                        _record_output(log_path, answer(), err_reader, stderr_in_log=stderr_in_log)
                    raise
                finally:
                    if events is not None:
                        events.close()
                exit_code = 0 if stayed or proc.returncode is None else proc.returncode
                if steered or stayed or timed_out or silent or not self.profile_for(role).write_access:
                    stop_left_behind(mark)

            note = ""
            if timed_out:
                note = f"\n[OVERSEER TIMEOUT after {timeout}s]\n"
            if stayed:
                note = f"\n[OVERSEER ended the {self.name} CLI: it was still there after the answer]\n"
            if launch_error:
                note = f"\n[OVERSEER {launch_error}]\n"
            # An interrupted run keeps its partial output in the log only: the answer file holds finished answers.
            stdout_full, log_text = _record_output(
                log_path, answer(), err_reader, note, stderr_in_log=stderr_in_log
            )
            if events is not None and events.error and not stayed:  # last, where the reason of a failure is looked for
                exit_code, log_text = exit_code or 1, f"{log_text}\nERROR: {events.error}\n"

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

        if silent and not timed_out:
            return ProviderResult(provider=self.name, role=role, status="SILENT", exit_code=exit_code, out_path=out_path, log_path=log_path, reason="its model did not answer")

        if not timed_out and (not out_path.exists() or out_path.stat().st_size == 0):
            _append_private(out_path, stdout_full)

        out_text = _read_text(out_path)
        result = classify_output(
            provider=self.name,
            role=role,
            exit_code=exit_code,
            out_text=out_text,
            log_text=log_text,
            out_path=out_path,
            log_path=log_path,
            timed_out=timed_out,
        )
        if result.status == "CRASH" and events is not None and events.error:
            result.reason = events.error  # its own words say more than the exit code
        return result


ACCOUNT = "account"  # among what Claude works without: the services that are connected to the account of the user


class ClaudeAdapter(ProviderAdapter):
    name = "claude"
    binary = "claude"
    prints_events = True
    can_listen = True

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
            *(["--input-format", "stream-json", "--replay-user-messages"] if self.listens else [prompt_text]),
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
        if self.without:
            off = {"enabledPlugins": {name: False for name in sorted(self.without) if name != ACCOUNT}, "disableClaudeAiConnectors": ACCOUNT in self.without}
            cmd.extend(["--settings", json.dumps({name: value for name, value in off.items() if value})])
        if resume_id:
            cmd.extend(["--resume", resume_id])
        return cmd


_TOML_STRING = r"""(?:"(?:\\.|[^"\\\n])*"|'[^'\n]*')"""
_TOML_COMMENT_RE = re.compile(rf"({_TOML_STRING})|#[^\n]*")
# In a table of its own, or in one line.
_CODEX_LEAVES_OUT_RE = re.compile(rf"shell_environment_policy(?:(?!^\s*\[)[\s\S])*?\bexclude\s*=\s*\[((?:[\s,]|{_TOML_STRING})*)\]", re.M)


class CodexAdapter(ProviderAdapter):
    """With `codex exec` it takes no message before its turn ends. So the turn runs in its app server when that works here."""

    name = "codex"
    binary = "codex"
    prints_events = True
    can_listen = True
    _by_exec = False

    @property
    def listens(self) -> bool:
        return super().listens and not self._by_exec

    def _settings(self, role: str) -> Tuple[str, str, str]:
        profile = self.profile_for(role)
        return profile.codex_model, self.env.get("OVERSEER_CODEX_EFFORT", profile.codex_effort), self.env.get("OVERSEER_CODEX_SANDBOX", profile.codex_sandbox)

    def follow(self, role: str, printed: TextIO, log_path: pathlib.Path, hooks: Hooks) -> CodexEvents:  # type: ignore[override]
        model, effort, sandbox = self._settings(role)
        thread = {"cwd": str(self.repo_root), "approvalPolicy": "never", "sandbox": sandbox, **({"model": model} if model else {})}
        self._turn = CodexEvents(printed, log_path, hooks, thread=thread, effort=effort)
        return self._turn

    def run(self, role: str, prompt_path: pathlib.Path, out_path: pathlib.Path, resume_id: Optional[str] = None, timeout: int = 1800, cancel_event: Optional[threading.Event] = None) -> ProviderResult:
        if self.listens and not resume_id:
            result = super().run(role, prompt_path, out_path, timeout=timeout, cancel_event=cancel_event)
            if self._turn.began or result.status != "CRASH" or result.exit_code == 127:
                return result
        self._by_exec = True
        self.prints_events = False
        try:
            return super().run(role, prompt_path, out_path, resume_id=resume_id, timeout=timeout, cancel_event=cancel_event)
        finally:
            self._by_exec = False
            self.prints_events = True

    def _leaves_out(self) -> List[str]:
        """Codex gives its commands a copy of the user's shell, made with the files that every terminal reads: what is hidden would come
        back from there. This setting takes the place of the user's own, so what that one leaves out goes along."""
        names = [json.dumps(name) for name in hidden()]
        if not names:
            return []
        account = self.env.get("CODEX_HOME") or os.path.join(self.env.get("HOME") or os.path.expanduser("~"), ".codex")
        for folder in (pathlib.Path(account), self.repo_root / ".codex"):
            text = _TOML_COMMENT_RE.sub(lambda found: found[1] or "", _read_text(folder / "config.toml"))
            names += [name for listed in _CODEX_LEAVES_OUT_RE.findall(text) for name in re.findall(_TOML_STRING, listed)]
        return ["-c", f"shell_environment_policy.exclude=[{', '.join(dict.fromkeys(names))}]"]

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        if self.listens and not resume_id:
            return [self.binary, "app-server", *self._leaves_out()]
        prompt_text = prompt_path.read_text(encoding="utf-8")
        model, effort, sandbox = self._settings(role)
        cmd = [
            self.binary,
            "exec",
            *self._leaves_out(),
            "-C",
            str(self.repo_root),
            "-s",
            sandbox,
            "-c",
            f'model_reasoning_effort="{effort}"',
            *(["-m", model] if model else []),
            "-o",
            str(out_path),
            prompt_text,
        ]
        if resume_id:
            cmd = [self.binary, "exec", "resume", *self._leaves_out(), resume_id, "-o", str(out_path), prompt_text]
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


class OpenCodeAdapter(ProviderAdapter):
    """With a server of its own for each turn: the one that OpenCode shares between its windows may be of another version,
    and what listens on its port may be another program."""

    name = "opencode"
    binary = "opencode"
    prints_events = True

    def build_env_for_role(self, role: str) -> Dict[str, str]:
        # By itself it also reads the instructions and the skills that the user wrote for Claude Code, those for every
        # project too. They are for another agent, and maybe for other work. An update waits until no turn runs.
        return {"OPENCODE_DISABLE_CLAUDE_CODE": "1", "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1", **super().build_env_for_role(role)}

    def follow(self, role: str, printed: TextIO, log_path: pathlib.Path, hooks: Hooks) -> OpenCodeEvents:  # type: ignore[override]
        return OpenCodeEvents(printed, log_path, hooks)

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = self.profile_for(role)
        model, effort = profile.model_and_effort(self.name)
        model = self.env.get("OVERSEER_OPENCODE_MODEL", f"{model}#{effort}" if effort else model)
        return [
            self.binary,
            "run",
            "--standalone",
            "--auto",
            "--format",
            "json",
            "--model",
            model,
            "--agent",
            "build" if profile.write_access else "plan",
            *(["--session", resume_id] if resume_id else ["--title", f"Overseer · {profile.label}", "--archived"]),
            "--",
            prompt_path.read_text(encoding="utf-8"),
        ]


SILENT_SECONDS, ASKS = 300.0, 3  # how long a model that did nothing yet is waited for, and how often it is asked


class DevinAdapter(ProviderAdapter):
    """The free models of Devin. Through its server for editors: with `devin -p` nothing can be seen before the end. It has an
    agent of its own for reviews, which reads and runs commands and cannot edit."""

    name = "devin"
    binary = "devin"
    prints_events = True
    prompt_on_stdin = True
    _again = 0

    def run(self, role: str, prompt_path: pathlib.Path, out_path: pathlib.Path, resume_id: Optional[str] = None, timeout: int = 1800, cancel_event: Optional[threading.Event] = None) -> ProviderResult:
        """Now and then its server takes a request and says nothing for 20 minutes. As long as nothing was done, asking again loses
        nothing. The last time it waits as long as the turn may take: a model may need that."""
        ends = time.monotonic() + timeout
        for self._again in range(ASKS):
            self.patience = SILENT_SECONDS if self._again < ASKS - 1 else 0.0
            result = super().run(role, prompt_path, out_path, resume_id=resume_id, timeout=max(1, round(ends - time.monotonic())), cancel_event=cancel_event)
            if result.status != "SILENT":
                break
        return result

    def follow(self, role: str, printed: TextIO, log_path: pathlib.Path, hooks: Hooks) -> AcpEvents:  # type: ignore[override]
        if self._again:
            _append_private(log_path, f"{TOOL_MARK}Its model did not answer: asking again ({self._again + 1} of {ASKS})\n")
        profile = self.profile_for(role)
        # Its other modes ask for each command. Planning is the one job without edits that is no review.
        mode = "bypass" if profile.write_access or profile.requires_cross_review else "ask"
        return AcpEvents(printed, log_path, hooks, cwd=str(self.repo_root), mode=mode, writes=profile.write_access)

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = self.profile_for(role)
        return [
            self.binary,
            "acp",
            "--process-model=in-process",  # in its background program the work would go on after the turn
            "--model",
            self.env.get(f"OVERSEER_{self.name.upper()}_MODEL", getattr(profile, f"{self.name}_model")),
            *(["--agent-type", "review"] if profile.requires_cross_review else []),
        ]


class DevinPlanAdapter(DevinAdapter):
    """The models that take from the plan. As an agent of its own it rests by itself once the plan is used up, and may review what
    the free ones wrote."""

    name = "devin_plan"


ADAPTER_REGISTRY: Dict[str, Type[ProviderAdapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "antigravity": AntigravityAdapter,
    "opencode": OpenCodeAdapter,
    "devin": DevinAdapter,
    "devin_plan": DevinPlanAdapter,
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
