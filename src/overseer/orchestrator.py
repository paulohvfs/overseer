"""Interactive multi-agent orchestrator and continuous autonomous loop."""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import difflib
import functools
import hashlib
import itertools
import os
import pathlib
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from typing import AbstractSet, Any, Callable, Container, Deque, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, TextIO, Tuple

from . import __version__, connections, costs, pace, resets
from .about import left_out, models_of
from .activity import ASSET_SUFFIXES
from .accounts import account_of, end_plan, ended_plans, keep_usage, login_answered, login_command, renew_plan
from .board import Standing, agent_rows, away_row, decision_rows, ended_rows, recap_rows, render_header, waiting_row
from .comments import LOOK, USER, to_answer, without_findings
from .config import OverseerConfig
from .copy_checks import steady
from .decisions import DecisionStore, Snapshot, _question_digest, ends_there, ensure_decisions_server, in_words
from .guide import DEFAULT_GOAL, find_guide, load_goal
from .hands import WRITES_AT_ONCE, hand_roots, told_by
from .history import Presence, done_since
from .leaks import PATCH, Found, found_in, in_short
from .live import LIVE_NAME, LiveStatus, QueuedPrompt, load_tuning, read_json, send_request, take_requests
from .messages import HOW_TO_REPLY, MessageGone, Messages, as_instruction, replies_in
from .preflight import PreflightReport, build_provider_env, email_of, forbidden_marker, identity_problem, run_preflight
from .providers import (
    ADAPTER_REGISTRY,
    REJECTED_RE,
    STORY_LINE_RE,
    ProviderAdapter,
    ProviderResult,
    extract_suggested_commit,
    make_adapters,
    parse_control_signal,
    parse_review_verdict,
    signals_held,
    start_process,
    stop_orphan,
    stop_process_tree,
)
from .quotas import UNTOLD_PAUSE_SECONDS, ProviderQuota, collect_all_quotas
from .router import VISION_CAPABLE_PROVIDERS, RouteDecision, held_until, select_provider, slower
from .session import SessionStore, SessionTurn, build_prompt, build_review_prompt, build_review_request, how_to_ask_in_a_fix, read_state_excerpt
from .specialists import SPECIALISTS, get_specialist, infer_role_from_instruction, role_after_steer
from .state import CLOCK_MARGIN_SECONDS, STATE_DIR_NAME, STATE_FILES, LockHeldError, OverseerStore, atomic_write_bytes, atomic_write_json, atomic_write_text, branch_in, commits_made_in, finite_number, git_dir, is_shallow, make_state_dir, other_worktrees, owner_is_running, process_start, worktrees_at
from .team import Team, job_of, load_team
from .ui import (
    APP_SLUG,
    LiveTerminalInput,
    LogActivityWatcher,
    Notice,
    ThinkingSpinner,
    clear_screen,
    format_headline,
    format_notice,
    format_prompt,
    format_response_block,
    format_rule,
    is_tty,
    plain_line,
    read_prompt,
    set_terminal_title,
    strip_control,
    supports_color,
    write_above_typing,
)
from .stories import SECONDS_FOR_ALL, StoryBook, as_asked, is_heard, pass_on, unsettled, view as view_stories
from .story_board import asks_row, change as change_stories, doing_now, show as show_stories
from .story_loop import StoryLoop, StoryTurns
from .talk import Talk
from .words import clock, doing, effort_of, listed, name_of, plural, sentence, span, when
from .words import why as why_words

BRANCH_PREFIX = "refs/heads/"
REMOTE_PREFIX = "refs/remotes/"
DETACHED = "HEAD"  # stands for a branch where the checkout is on none
# A changed file is recognised by its content up to this size, and by size and mtime above it.
HASH_LIMIT_BYTES = 1024 * 1024
# Hooks run inside `git commit` and `git push`, and a push also waits for the network.
GIT_TIMEOUT_SECONDS = 300
GIT_PUSH_TIMEOUT_SECONDS = 600
TIMEOUT_EXIT_CODE = 124  # what timeout(1) returns
NOT_RUN_EXIT_CODE = 127  # what a shell returns for a command that it cannot run
VERIFY_POLL_SECONDS = 0.2  # how long a /stop typed during the verify command waits to be seen
# What a user's git settings (an external diff, no prefixes, colors) would change in a patch.
PATCH_OPTIONS = ("--binary", "--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "-U3", "--submodule=short")
_TASK_NUMBER = r"#?[0-9]+(?:\.[0-9]+)*[a-z]?\b(?!%|\.[0-9])"
_NEXT_TASK = r"[ \t]*(?:(?:,[ \t]*)?(?:(?:and|e)[ \t]+)?(?:and|or|then|to|through|until|plus|e|ou|depois|a|at[eé])\b|[,&+–-]|\.\.)[ \t]*"
# "Task 2, 14 tests passed": the second number counts something. "Task 2/5" is the second of five.
_COUNTED = (
    r"[ \t]+(?:(?:new|more|other|unit|failing|mais|nov[oa]s)[ \t]+)*(?!(?:as|is|this|plus|os|d[ao]s|n[ao]s|mas|depois|antes|always)\b)"
    r"(?:[a-z]\w*s|file|test|commit|arquivo|teste|passed|failed|skipped|added|changed)\b"
)
TASK_RE = re.compile(
    rf"(?i)\b(?:(?:task|tarefa)\s+({_TASK_NUMBER}(?:{_NEXT_TASK}{_TASK_NUMBER}(?!{_COUNTED}))*)|"
    rf"(?:tasks|tarefas)(:?)\s+({_TASK_NUMBER}(?:(?:{_NEXT_TASK}|/){_TASK_NUMBER})*))"
)
# A login is solved outside Overseer in a moment. Until then, each try costs a turn that fails at once.
LOGIN_COOLDOWN_SECONDS = 60
PANEL_POLL_SECONDS = 0.5
# `always`: how long until it looks for quota again, how long it rests when rounds bring nothing, and how often it looks
# for an answer to a decision while it rests.
QUOTA_LOOK_SECONDS = 600.0
BACK_MARGIN_SECONDS = 5.0  # after a limit starts again
BROKEN_SECONDS = 600.0  # that the others go before an agent whose program ended without an answer
LOOK_TRIES = 2  # for an agent to say in a form that can be read why a story keeps coming back
HOOK_TRIES = 2  # for an agent to fix what a hook of the repository found, or to take out a key, before somebody has to look
LOOKED_THROUGH = 500  # files or commits that git shows at once
NO_SECRET = "If it is none, name the file in `secrets_allowed_in` of `overseer.json`"
FRUITLESS_REST_SECONDS = 1800.0
MAX_REST_SECONDS = 7200.0  # when agents wait for the user: an answer ends the rest, and until then a round finds nothing new
WAIT_TICK_SECONDS = 5.0
# How a turn ends that says nothing of what one usually takes.
UNMEASURED_ENDS = ("STEERED", "CRASH", "TIMEOUT", "AUTH_ERROR", "PLAN_ENDED")
SHOWN_OUTPUT_LINES = 3  # the last ones, of checks that failed
_COMMIT_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")  # its full name
_BEHIND_RE = re.compile(r"\[rejected\][^\n]*\((?:fetch first|non-fast-forward)\)")
MAX_STEER_RESTARTS = 20  # of one turn; a person steers a few times, so this only ends a runaway caller
MARKED_FILES = 2000  # of one commit, in the saved record: it is read and written all the time
EMPTY_TREES = {40: "4b825dc642cb6eb9a060e54bf8d69288fbee4904", 64: "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"}
MIXED = "mixed:"  # before the signature of a file that has edits of the user in it too
UNTRACKED = "untracked:"  # before that of one that is as it was, but no longer in the index
EMPTY_BLOBS = (b"e69de29bb2d1d6434b8b29ae775ad8c2e48c5391", b"473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813")
History = Dict[str, List[str]]  # commit id -> its parents


@contextlib.contextmanager
def stay_awake() -> Iterator[None]:
    """A Mac that nobody touches goes to sleep, and the agents with it. While the loop runs only the screen may. `-w` ends
    it with Overseer, also when Overseer is killed."""
    process = None
    if sys.platform == "darwin":
        with contextlib.suppress(OSError):
            process = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
    try:
        yield
    finally:
        if process is not None:
            process.terminate()
            process.wait()


def _content_of(signature: str) -> str:
    """What of the signature of a file tells its content in any place: not the mode, and of a file above
    HASH_LIMIT_BYTES the size. "" when there is none, or nothing in it: every empty file is like any other."""
    signature = signature.removeprefix(MIXED).removeprefix(UNTRACKED)
    kind, _, rest = signature.partition(":")
    if kind in ("link", "commit"):
        return signature
    return "" if rest == hashlib.sha256().hexdigest() else rest.partition(":")[0]


class Mark(NamedTuple):
    """What tells a commit when it comes back under another id."""

    by: str  # who wrote it and when: an amend, a rebase and a cherry-pick keep that
    files: AbstractSet[str]  # each file it changes with the new content: a squash and a commit made anew have those
    partial: bool = False  # some are not in `files`


def _digest(*parts: bytes) -> str:
    return hashlib.sha256(b"\0".join(parts)).hexdigest()[:16]


class GitDidNotAnswer(Exception):
    """Git failed at a question that decides what may be pushed. Its silence is not an answer: read as "nothing
    waits for approval", it would let a rejected commit go up."""


def _read_marks(listing: bytes) -> Dict[str, Mark]:
    """From `git diff-tree -c -z`, which lists of a merge only the files that differ from all of its parents."""
    marks: Dict[str, Mark] = {}
    files: Set[str] = set()
    fields = iter(listing.split(b"\0"))
    for field in map(bytes.strip, fields):
        if field.startswith(b"commit "):
            files = set()
            marks[field[7:].decode()] = Mark(_digest(next(fields), next(fields), next(fields)), files)
        elif field.startswith(b":"):  # a colon, a mode and a blob for each parent, and then the new ones
            parents, path = field.count(b":"), next(fields)
            *ids, _status = field.lstrip(b":").split()
            old, new = ids[parents + 1 : -1], ids[-1]
            if new in old:
                files.add(_digest(path, ids[parents]))  # only the mode changed
            elif new not in EMPTY_BLOBS or any(blob.strip(b"0") for blob in old):  # any two new empty files are the same
                files.add(_digest(path, new))
    return marks


@dataclasses.dataclass(frozen=True)
class Command:
    form: str
    summary: str
    where: str  # "prompt" (nothing is running), "run" (a turn or the loop is running) or "both"

    @property
    def usage(self) -> str:
        """The form with the names of the providers, which may be registered after this module is imported.
        An argument is allowed only when it shows one."""
        return self.form.replace("<provider>", "|".join(ADAPTER_REGISTRY))


# Every command there is. Both help texts come from here, and so does the answer to a line that starts
# with `/` and cannot run where it was typed: such a line never goes to an agent.
COMMANDS: Dict[str, Command] = {
    command.usage.split()[0]: command
    for command in (
        Command("/continue [goal]", "start the loop: build, check, review, push, and again", "prompt"),
        Command("/steer <instruction>", "turn the agent around now (short form: !<instruction>)", "run"),
        Command("/pause", "pause after this step", "run"),
        Command("/resume", "go on without the pause, or try again now", "run"),
        Command("/stop", "stop the agent and the loop now", "run"),
        Command("/always [on|off]", "keep the loop going: wait for quota, and begin again", "run"),
        Command("/queue [edit <n> <text> | remove <n> | clear]", "show or change what waits for the next step", "both"),
        Command("/recap [all]", "tell what was done while you were away", "both"),
        Command("/quotas", "show what each agent has left, and until when", "both"),
        Command("/reset [codex]", "show the free resets of the quota, or use one now", "both"),
        Command("/decisions", "show what waits for your answer", "both"),
        Command("/answer <id> <option> [note]", "answer one of them", "both"),
        Command("/stories [command]", "show the stories, add one, or have them built: /stories help", "both"),
        Command("/connections [command]", "show what the agents reach through MCP, or add a service", "both"),
        Command("/switch [<provider>|auto]", "choose who gets the turns", "both"),
        Command("/role [name|auto]", "choose what a turn is for", "prompt"),
        Command("/roles", "list those, with the model and effort of each", "prompt"),
        Command("/status", "tell what runs, and what waits", "both"),
        Command("/clear", "clear the screen and show the agents", "prompt"),
        Command("/new", "forget this conversation and begin another", "prompt"),
        Command("/help", "list the commands", "both"),
        Command("/exit", "leave Overseer", "prompt"),
    )
}


def parse_command(line: str) -> Tuple[str, str]:
    """Returns the name and the argument of a command line, or ("", "") when the line is a prompt."""
    if line.lower() in ("exit", "quit"):
        return "/exit", ""
    if not line.startswith("/"):
        return "", ""
    name, *argument = line.split(maxsplit=1)
    name = name.lower()
    return "/exit" if name == "/quit" else name, "".join(argument)


def command_meant(word: str, names: Iterable[str]) -> str:
    """Which of these names a single word probably stands for, mistyped or in Portuguese, or ""."""
    close = difflib.get_close_matches({"cota": "quotas", "cotas": "quotas"}.get(word.lower(), word.lower()), sorted(names), n=1, cutoff=0.75)
    return "".join(close)


def _usages(*where: str) -> List[Command]:
    return [command for command in COMMANDS.values() if command.where in where]


def _help(title: str, commands: List[Command], *, cols: int) -> str:
    wide = max(len(command.usage) for command in commands) + 2
    if cols < wide + 40:  # each on a line of its own, with what it does under it
        return "\n".join([title, *(row for c in commands for row in (f"  {c.usage}", f"    {c.summary}"))])
    return "\n".join([title, *(f"  {c.usage:<{wide}}{c.summary}" for c in commands)])


def interrupted_notice(dropped: int, *, color: bool) -> str:
    """After Ctrl+C. What was typed for the work that it ended must not run later."""
    without = f", without the {'prompt' if dropped == 1 else f'{dropped} prompts'} that waited" if dropped else ""
    return format_notice(f"Interrupted: back at the prompt{without}", kind="warn", color=color)


@dataclasses.dataclass
class TurnOutcome:
    ok: bool
    provider: str
    response_text: str
    status: str  # DONE | PAUSED | ERROR
    switched_from: str = ""  # provider that hit a limit in this turn and was replaced
    pause_reason: str = ""
    control_signal: str = ""  # CONTINUE | DONE | PAUSE_FOR_USER
    recovery_patch: Optional[pathlib.Path] = None
    # What a read-only role (review, explore) changed in the working tree: should always be empty.
    read_only_writes: List[str] = dataclasses.field(default_factory=list)
    steers: List[str] = dataclasses.field(default_factory=list)  # that changed the task of a finished turn
    nobody: bool = False  # no agent could take the turn


def _name_paths(paths: List[str], limit: int = 5) -> str:
    """A short, printable list of paths: file names may carry control or undecodable characters."""
    shown = ", ".join("".join(c if c.isprintable() else "?" for c in path) for path in paths[:limit])
    return f"{shown} (+{len(paths) - limit} more)" if len(paths) > limit else shown


def _in_parts(names: List[str]) -> Iterator[List[str]]:
    return (names[n : n + LOOKED_THROUGH] for n in range(0, len(names), LOOKED_THROUGH))


def _named_tasks(text: str) -> List[str]:
    """The different task numbers a text names ("task 2", "tarefas 1 a 3"), in their order. Of a range, its ends;
    and "…" when it speaks of several and only one number was understood."""
    found: List[str] = []
    for one, colon, several in TASK_RE.findall(text):
        numbers = re.findall(_TASK_NUMBER, (one or several).lower())
        if several and len(numbers) == 1:
            numbers = [] if colon else [*numbers, "…"]  # "remaining tasks: 5" is how many they are
        found += (number.lstrip("#") for number in numbers)
    return list(dict.fromkeys(found))


def _plan_rank(path: str) -> Tuple[bool, bool, str]:
    """Of several markdown files, the highest is the likeliest to be the plan of the work."""
    date = re.search(r"\d{4}-\d{2}-\d{2}", path)
    return path.startswith(("docs/plans/", "docs/planos/")), path.lower().endswith(("plan.md", "plano.md")), date.group() if date else ""


def _fill_placeholders(command: str, values: Dict[str, str]) -> str:
    """Replaces each placeholder with its value, which the shell must read as plain text.

    The values come from an agent's reply. Quoting alone is not enough when the command already has
    quotes around the placeholder ('{plan}'): they would pair with the added ones and leave the value
    outside, so the open quotes are closed before the value and opened again after it.
    """
    filled: List[str] = []
    quote = ""  # the quote that is open at this point of the command
    for part in re.split(r"(\{plan\}|\{task\}|\\[\\'\"]|['\"])", command):
        if part in values:
            quoted = shlex.quote(values[part])
            part = quoted if quoted == values[part] else f"{quote}{quoted}{quote}"
        elif quote == "'":
            if part in ("'", "\\'"):  # a backslash escapes nothing inside single quotes
                quote = ""
        elif part in ("'", '"') and quote in ("", part):
            quote = "" if quote else part
        filled.append(part)
    return "".join(filled)


class Fixed(NamedTuple):
    outcome: TurnOutcome
    sha: str  # of its commit, or "" when nothing is committed by itself


class Overseer:
    """Core multi-agent orchestrator: quota routing, failover, mandatory cross-review, and live chat."""

    def __init__(
        self,
        config: OverseerConfig,
        *,
        out_stream: Optional[TextIO] = None,
        home_dir: Optional[pathlib.Path] = None,
        base_env: Optional[Dict[str, str]] = None,
        adapters: Optional[Dict[str, ProviderAdapter]] = None,
        agy_usage_runner: Optional[Callable[[Dict[str, str]], Tuple[int, str]]] = None,
        now_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.config = config
        self.repo_root = config.repo_root
        self.store = OverseerStore(self.repo_root, on_set_aside=self._warn_set_aside)
        self.session = SessionStore(self.repo_root, on_set_aside=self._warn_set_aside)
        self.decisions = DecisionStore(self.repo_root, decisions_dir=config.decisions_dir)
        self.out = out_stream or sys.stdout
        self.home_dir = home_dir
        self.base_env = base_env
        self._custom_adapters = adapters
        self._agy_usage_runner = agy_usage_runner
        self._now = now_fn or time.time

        self._live_lock = threading.Lock()
        self.messages = Messages(self.repo_root)
        self._talk = Talk(self.messages)
        self._immediate_steer: Deque[str] = collections.deque()
        self._cancel_event = threading.Event()
        # True while an agent runs: only then is there something for /steer to redirect.
        self._turn_active = False
        self._pause_requested = False
        self._stop_requested = False
        self._always: Optional[bool] = None  # whether the loop goes on after a round; None outside a loop
        self._waits_for = ""  # what the last round of a loop that goes on stopped for
        self._story: Optional[StoryTurns] = None  # the one that is being built, in a run that goes story by story
        self._goes_into = ""  # the published branch that its pull request goes into
        self._trouble = ""  # the last thing that went wrong, as the user was told
        self.refused: Optional[str] = None  # what a hook of the repository said when it did not let the last commit through, or what that would have given away
        self._keys: List[Found] = []  # the keys and passwords because of which that commit was not made
        self.leak = ""  # why the last push did not happen, when it would have published one. Another try does not help then
        self.fix_waits = False  # what the checks or the review found waits for an agent that can fix it
        self.fix_asks = ""  # what the agent that fixes the story needs the user for
        self._push_said = ""  # by the server, on the last push
        self._story_loop: Optional[StoryLoop] = None
        self.story_loop: Callable[["Overseer"], StoryLoop] = StoryLoop
        self.hand = 0  # the number of this one, when it builds a story for a run in a worktree of its own
        self.own_second = 0  # in which it commits then, of `SECONDS_FOR_ALL`
        self.may_renew = False  # whether a newer version can take the place of this run, see `overseer.tell`
        self._renewing = False  # the user wants that, and nothing that works now is cut off for it
        self.left: Optional[Dict[str, Any]] = None  # what the newer one has to know, once this run made room for it
        self.taken_over: Optional[Dict[str, Any]] = None  # what an older one left to this run
        self.others: Callable[[], Mapping[str, int]] = dict  # the agents that work now next to this one, for the same run: see `at_work`
        self._broke: Dict[str, float] = {}  # agents whose program ended without an answer, and when
        self._slow: Set[str] = set()  # those whose last review took longer than it may
        self._blind_models: Optional[Set[str]] = None  # those of OpenCode that take no pictures, once it said so
        self._waiting = False  # between two rounds
        self._try_now = False
        self._asked_to_try = False
        self._wake = threading.Event()  # something changed for a loop that waits
        # True when the last autonomous loop ended on a failed verify/review gate.
        self.loop_failed = False
        # Uncommitted paths with work of the user when the loop started; None outside a loop.
        self._user_paths: Optional[Set[str]] = None
        self._known_marks: Dict[str, Mark] = {}  # a commit does not change
        self._took_user_files = False  # a commit has some of them, which the user has to know before a push
        self.left_uncommitted: List[str] = []  # what the agents changed since `ask` was called
        self._destinations: Dict[str, List[str]] = {}  # push addresses of each remote when the loop started
        self._start_remote = ("", "")  # the branch the loop started on, and its remote
        self._start_refs: Optional[Set[str]] = None  # all branches there were then, of the remotes too
        self._own_branches: Set[str] = set()  # that branch, and those the agents made and this loop published
        self._warned_of_tracked_state = False
        self._warned_agent_files = ""
        self._active_spinner: Optional[ThinkingSpinner] = None
        self._live_input: Optional[LiveTerminalInput] = None
        self._live_status = "Between turns"
        self._quota_reader: Optional[threading.Thread] = None
        self.live = LiveStatus(self.store.root, __version__)
        self._panel_depth = 0
        self.no_review = False  # the command line said so, for this run
        self.presence = Presence(self.repo_root)
        self._told_team = ""
        self._working: Dict[str, str] = {}  # who has the turn, and what it does with it
        self._did: Dict[str, Dict[str, int]] = {}  # in this run, by agent: how many turns it built, reviewed and planned
        self._steps = 0
        self._last_of: Dict[str, str] = {}  # job -> who had it last, in this run
        self._unmeasured: Dict[str, costs.Turn] = {}  # by provider, until it tells what it has left
        self._merge_bases: Dict[Tuple[str, ...], Tuple[int, str]] = {}  # what git said of these commits

    def _git(self, *args: str, timeout: Optional[float] = None) -> Tuple[int, str, str]:
        proc = self._git_bytes(*args, timeout=timeout)
        # A diff or a hook may print bytes that are not UTF-8.
        out, err = (raw.decode("utf-8", "replace").strip() for raw in (proc.stdout, proc.stderr))
        return proc.returncode, out, err

    def _git_bytes(
        self, *args: str, stdin: Optional[bytes] = None, timeout: Optional[float] = None, index: Optional[pathlib.Path] = None
    ) -> "subprocess.CompletedProcess[bytes]":
        return steady(self._git_once)(*args, stdin=stdin, timeout=timeout, index=index)

    def _git_once(self, *args: str, stdin: Optional[bytes], timeout: Optional[float], index: Optional[pathlib.Path]) -> "subprocess.CompletedProcess[bytes]":
        """Runs git with bytes in and out: file names and patches must keep their exact bytes.

        It cannot wait for somebody at the keyboard: no credential prompt, no stdin, and no controlling
        terminal (its own session), which is where ssh asks for passphrases and host keys. Past the
        timeout, git and what it started are ended and the exit code is TIMEOUT_EXIT_CODE. When git cannot
        be started it is NOT_RUN_EXIT_CODE: callers handle a git that failed, not an exception. `index` is
        used in place of the repository's own.
        """
        limit = GIT_TIMEOUT_SECONDS if timeout is None else timeout
        # Files instead of pipes: a process that a hook leaves in the background keeps a pipe open, and
        # reading it to the end would wait for that process and not for git.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            command_line = ["git", "-C", str(self.repo_root), *args]
            try:
                proc = start_process(
                    command_line,
                    stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                    stdout=out,
                    stderr=err,
                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **({"GIT_INDEX_FILE": str(index)} if index else {})},
                )
            except (OSError, ValueError) as exc:  # no git in PATH, arguments too long, a NUL in one of them
                message = f"git could not run: {exc}"
                return subprocess.CompletedProcess(command_line, NOT_RUN_EXIT_CODE, b"", message.encode("utf-8", "replace"))
            try:
                proc.communicate(stdin, timeout=limit)
            except subprocess.TimeoutExpired:
                stop_process_tree(proc)
                command = next((arg for arg in args if not arg.startswith("-")), "")
                message = f"git {command} timed out after {limit:g} s and was ended"
                return subprocess.CompletedProcess(proc.args, TIMEOUT_EXIT_CODE, b"", message.encode())
            except BaseException:
                stop_process_tree(proc)  # Ctrl-C does not reach a process in another session
                raise
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(proc.args, proc.returncode, out.read(), err.read())

    def _git_raw(self, *args: str) -> bytes:
        return self._git_bytes(*args).stdout

    def _git_on_paths(self, paths: Iterable[str], *args: str) -> "subprocess.CompletedProcess[bytes]":
        """Runs a git command on exactly these paths: no globs, no pathspec magic, no argv limit."""
        return self._git_bytes(
            "--literal-pathspecs",
            *args,
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            stdin=self._path_list(paths),
        )

    @staticmethod
    def _path_list(paths: Iterable[str]) -> bytes:
        return b"".join(os.fsencode(path) + b"\0" for path in paths)

    def head_sha(self) -> str:
        rc, out, _ = self._git("rev-parse", "HEAD")
        return out if rc == 0 else ""

    def git_status_short(self) -> str:
        # The short format, minus what the user's own `status.*` and color settings would change in it.
        rc, out, _ = self._git("status", "--porcelain=v1", "--untracked-files=normal")
        return out if rc == 0 else ""

    def _tree_status(self) -> Optional[Dict[str, str]]:
        """Path -> two-letter status of everything uncommitted, or None when git cannot tell.

        Every option a personal git configuration could change is given explicitly. Left out, because
        an automatic commit must never carry them: Overseer's own files (its state, the user's
        answers to decisions) and untracked nested repositories (worktrees, clones). `D?` is a file that
        left the index and is on disk, not ignored: git lists it twice.
        """
        proc = self._git_bytes(
            "--no-optional-locks",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--no-renames",
            "--ignore-submodules=dirty",
        )
        if proc.returncode != 0:
            return None
        own = {STATE_DIR_NAME}
        with contextlib.suppress(ValueError):
            own.add(self.decisions.answers_path.relative_to(self.repo_root).as_posix())
        status: Dict[str, str] = {}
        for entry in os.fsdecode(proc.stdout).split("\0"):
            code, path = entry[:2], entry[3:]
            if not path or path.endswith("/") or path in own or path.startswith(f"{STATE_DIR_NAME}/"):
                continue
            status[path] = "D?" if path in status else code
        return status

    def _nested_repositories(self) -> Set[str]:
        """The untracked directories that are git repositories of their own: git does not look into them."""
        others = os.fsdecode(self._git_raw("ls-files", "--others", "--exclude-standard", "-z"))
        return {path for path in others.split("\0") if path.endswith("/")}

    def _changed_paths(self, base: str, tip: str, *, there: bool = False) -> Optional[Set[str]]:
        """Paths that differ between two commits ("" is the empty history), or None when git cannot tell. With
        `there`, only those that the second one has."""
        listing = ("diff-tree", "-r", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", *(["--diff-filter=d"] if there else []), base) if base else ("ls-tree", "-r", "--name-only", "-z")
        proc = self._git_bytes(*listing, tip)
        return set(os.fsdecode(proc.stdout).split("\0")) - {""} if proc.returncode == 0 else None

    def _go_to(self, tip: str, *args: str) -> Tuple[str, List[str]]:
        """Takes the checkout to `tip` with this git command. Returns why git did not go there, and the files that are in the way.

        Git stops at a file that is not committed here and is at `tip` too, also when both are the same, such as one that a
        tool of an agent wrote into this folder from another copy of the project. Those go into the index: git takes them for
        the ones that it wants, and they never leave the disk."""
        rc, _, err = self._git(*args)
        same, others = self._in_the_way(tip) if rc != 0 else ([], [])
        if same and not others and self._git_on_paths(same, "add").returncode == 0:
            rc, _, err = self._git(*args)
            if rc != 0:
                self._git_on_paths(same, "reset", "--quiet")
        return "" if rc == 0 else plain_line(err) or f"git ended with exit code {rc}", others

    def _in_the_way(self, tip: str) -> Tuple[List[str], List[str]]:
        """What is not committed here and differs between this commit and `tip`: the files that are already as they are at
        `tip`, and the others."""
        names = sorted(set(self._tree_status() or {}) & (self._changed_paths("HEAD", tip) or set()))
        if not names:
            return [], []
        with tempfile.TemporaryDirectory() as td:
            index = pathlib.Path(td) / "index"
            for run in (
                lambda: self._git_bytes("read-tree", tip, index=index),
                lambda: self._git_bytes("update-index", "--add", "--remove", "--replace", "-z", "--stdin", stdin=self._path_list(names), index=index),
                lambda: self._git_bytes("diff-index", "--cached", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", tip, index=index),
            ):
                done = run()
                if done.returncode != 0:
                    return [], names
        differ = set(os.fsdecode(done.stdout).split("\0"))
        return [name for name in names if name not in differ], [name for name in names if name in differ]

    def _path_signature(self, path: str) -> str:
        """Identifies what is at `path` now, so that two snapshots tell whether a turn touched it."""
        full = self.repo_root / path
        try:
            info = os.lstat(full)
        except OSError:
            return "D"
        if stat.S_ISDIR(info.st_mode):  # a submodule: the commit it is at is all this repository records
            return f"commit:{self._git('-C', path, 'rev-parse', 'HEAD')[1]}"
        with contextlib.suppress(OSError):
            if stat.S_ISLNK(info.st_mode):
                return f"link:{os.readlink(full)}"
            if stat.S_ISREG(info.st_mode) and info.st_size <= HASH_LIMIT_BYTES:
                return f"{info.st_mode & 0o111:o}:{hashlib.sha256(full.read_bytes()).hexdigest()}"
        return f"{info.st_mode:o}:{info.st_size}:{info.st_mtime_ns}"

    def _signatures(self, status: Dict[str, str]) -> Dict[str, str]:
        signatures = {path: self._path_signature(path) for path in status}
        for path, code in status.items():
            if code[0] == "D" and signatures[path] != "D":
                signatures[path] = f"{UNTRACKED}{signatures[path]}"  # the file is the same: only the index changed
        return signatures

    def _tree_snapshot(self) -> Optional[Dict[str, str]]:
        status = self._tree_status()
        return None if status is None else self._signatures(status)

    def _user_edits(self, tree: Dict[str, str], head: str = "", *, in_doubt: bool = False) -> Set[str]:
        """Which paths of a snapshot, taken at the commit `head`, have something that neither an agent nor the
        verify command left there: only the user changed them, or somebody did after those. Older versions
        recorded no signature: no telling. `in_doubt` adds the files of no agent that changed while the verify
        command ran: the user may have done it, and is asked before an agent publishes them."""
        agents, left, verified = self._dirty_agent_paths(tree, head), self.store.get_agent_signatures(), self.store.get_verify_signatures()
        return {
            path
            for path, signature in tree.items()
            if (verified.get(path) != signature or (in_doubt and path not in agents))
            and (path not in agents or left.get(path, signature) != signature)
        }

    def _exchanged_paths(self) -> Set[str]:
        """The questions and the answers in a `decisions_dir`: both sides change them, as they are meant to."""
        return {os.path.relpath(path, self.repo_root) for path in (self.decisions.items_path, self.decisions.answers_path)}

    def _pause_on_user_edits(self, edits: Set[str], tree: Dict[str, str], *, color: bool) -> None:
        """Tells of the files with edits both of the user and of an agent, none of which may be committed unasked.
        To run the loop again is a yes to them as they are now, and not to a later edit."""
        paths, head = self._dirty_agent_paths(tree), self.head_sha()
        self.store.set_agent_paths(paths, head, {**self.store.get_agent_signatures(), **{path: tree[path] for path in edits}})
        self._emit(format_notice(f"You and an agent both changed {_name_paths(sorted(edits))}, and a commit takes a file whole: nothing was committed, and the run stops here", kind="warn", more="Take your edits out if they must stay yours, or run the loop again to let the files go in as they are now", color=color))

    def _note_side_effects(self, before: Optional[Dict[str, str]], edits: Optional[Set[str]] = None) -> None:
        """Records what the verify command, or a hook of git, changed since this snapshot. It is not told from what
        the user did in the meantime, but a file that had edits of the user before (`edits`) stays theirs."""
        after = self._tree_snapshot() if before is not None else None
        if before is None or after is None:
            return
        edits = self._user_edits(before) if edits is None else edits
        left = {path: signature for path, signature in self.store.get_verify_signatures().items() if path in after}
        left.update({path: signature for path, signature in after.items() if before.get(path) != signature and path not in edits})
        self.store.set_verify_signatures(left)

    def _dirty_agent_paths(self, status: Optional[Iterable[str]] = None, head: str = "") -> List[str]:
        """Paths the agents changed that are still uncommitted: what the next automatic commit takes.

        A path that somebody committed as the agents left it is no longer theirs: if it is dirty again, that is
        newer work of the user. When only a part of it was committed, or others changed the file in the meantime,
        the rest is still in there. One that a commit took out of the repository is to stay out. When git cannot
        tell what is uncommitted, all of them are returned: taking them for clean would end a step as if it had
        changed nothing.
        """
        recorded, recorded_head = self.store.get_agent_paths()
        if not recorded:
            return []
        if status is None:
            status = self._tree_status()
            if status is None:
                return sorted(recorded)
        dirty = set(status)
        head = head or self.head_sha()
        if recorded_head and head and head != recorded_head:
            left, verified = self.store.get_agent_signatures(), self.store.get_verify_signatures()
            committed = dirty.intersection(recorded, self._changed_paths(recorded_head, head) or ())
            there = self._changed_paths(recorded_head, head, there=True) or set() if committed else set()
            for path in committed:
                was = left.get(path, "").removeprefix(MIXED)
                if path not in there or (was != self._path_signature(path) and (was in ("", "D") or self._is_there_as(head, path, {was, verified.get(path)}))):
                    dirty.discard(path)
        return sorted(dirty.intersection(recorded))

    def _is_there_as(self, commit: str, path: str, signatures: AbstractSet[Optional[str]], *, clean: bool = False) -> bool:
        """Whether this commit has at `path` what one of these signatures tells, whatever its mode. Of a file above
        HASH_LIMIT_BYTES they do not tell enough: no. When what is on disk is `clean`, git is not asked."""
        now = self._path_signature(path) if clean else "D"
        content = self._git_bytes("cat-file", "--filters", f"{commit}:{path}") if now == "D" else None  # as a checkout would write it
        if content is None:
            found = {now, now.rpartition(":")[2]}
        elif content.returncode == 0:
            found = {hashlib.sha256(content.stdout).hexdigest(), f"link:{os.fsdecode(content.stdout)}"}
        else:
            found = {f"commit:{self._git('rev-parse', f'{commit}:{path}')[1]}"}  # a submodule
        return any(signature and not found.isdisjoint((signature, signature.rpartition(":")[2])) for signature in signatures)

    def _as_left(self, paths: Iterable[str]) -> Set[Optional[str]]:
        """The signatures of these files as an agent left them, and as the verify command did after it."""
        left, verified = self.store.get_agent_signatures(), self.store.get_verify_signatures()
        return {signature for path in paths for signature in (left.get(path, "").removeprefix(MIXED), verified.get(path))}

    def _hold_commits_of_the_user(self) -> None:
        """What the agents left uncommitted may be in a commit by now, because the user made one. Nobody approved
        it, so that commit waits for the review."""
        recorded, since = self.store.get_agent_paths()
        here, head = self._checked_out() if recorded else ("", "")
        if not head or head == since:
            return
        status = self._tree_status()
        if status is None:
            raise GitDidNotAnswer("git does not tell what is uncommitted")
        authors = self.store.get_unapproved_authors()
        tracking = self._push_tracking(here)[1] if authors else ""
        asked = [head, *([f"^{since}"] if since else [])], self.store.agent_paths_since(), *([tracking] if tracking else [])
        made = self._made_here(*asked) if authors else {}
        new = self._made_here(*asked, older=False) if made else {}
        # Git forgets a commit after an amend. Without it there is more to hold, and nothing else to compare with.
        before = since if made and since and not self._is_gone(since) else ""
        changed = self._changed_by(set(new), before) if new else set()
        older = made.keys() - new.keys()
        if older:  # by their dates, which may be made up: one that has a file as the agents left it is newer
            differ, there = self._changed_paths(before, head), self._changed_paths(before, head, there=True)
            if differ is None or there is None:
                raise GitDidNotAnswer("git does not list the files of a commit")
            as_left = {
                path for path in differ.intersection(recorded) - changed
                if (self._is_there_as(head, path, self._as_left([path]), clean=path not in status) if path in there else "D" in self._as_left([path]))
            }
            theirs = {sha for sha, paths in self._changes_of(older).items() if paths & as_left} if as_left else set()
            if theirs:
                new, changed = {**new, **{sha: made[sha] for sha in theirs}}, changed | as_left
        if new and (not changed.isdisjoint(recorded) or self._may_have_moved(recorded, before, head, changed, dirty=status)):
            record = {"ref": here, "base": self._before(set(new), new), "commits": sorted(new), "authors": authors}
            self._save_records([*self.store.get_pending_reviews(), record])
        self.store.set_agent_paths(self._dirty_agent_paths(status), head, self.store.get_agent_signatures())

    def _may_have_moved(self, recorded: Iterable[str], since: str, head: str, changed: Set[str], *, dirty: Container[str] = ()) -> bool:
        """Whether a new file of the agents is gone, and one of the paths `changed` from `since` to this commit was
        added, or has what it had, or its name: that may be the file. Git never had it, and cannot tell."""
        gone = self._gone_from_disk(recorded)
        if not gone:
            return False
        was, now = self._changed_paths("", since) if since else set(), self._changed_paths("", head)
        if was is None or now is None:
            raise GitDidNotAnswer("git does not list the files of a commit")
        gone = gone - was - now
        if not gone or not changed.isdisjoint(now - was):
            return bool(gone)
        # Or it took the place of a file that was there.
        contents, names = {signature for signature in self._as_left(gone) if signature and _content_of(signature)}, {pathlib.PurePath(path).name for path in gone}
        return any(pathlib.PurePath(path).name in names or self._is_there_as(head, path, contents, clean=path not in dirty) for path in changed & now)

    def _gone_from_disk(self, paths: Iterable[str]) -> Set[str]:
        """Which of these paths nothing has under that very name: where the file system ignores case, a file is also
        found under the name it had before."""
        listed: Dict[pathlib.Path, Set[str]] = {}

        def is_there(path: str) -> bool:
            place = self.repo_root
            if not os.path.lexists(place / path):
                return False
            for name in pathlib.PurePath(path).parts:
                if place not in listed:
                    try:
                        listed[place] = {unicodedata.normalize("NFC", entry) for entry in os.listdir(place)}
                    except OSError:
                        return True
                if unicodedata.normalize("NFC", name) not in listed[place]:
                    return False
                place = place / name
            return True

        return {path for path in paths if not is_there(path)}

    def _under_another_name(self, gone: Dict[str, str], paths: Iterable[str], commits: Iterable[Tuple[str, Set[str]]] = ()) -> Set[str]:
        """Which of these paths may be a file that is `gone` from its place, given with its signature: they have what
        it had or, when it is nowhere on disk, its name. One that got another name and other content is not told.
        The same of what these `commits` changed, where the branch that is checked out has no such file."""
        if not gone:
            return set()
        contents = {_content_of(signature) for signature in gone.values()} - {""}
        names = {pathlib.PurePath(path).name for path in self._gone_from_disk(gone)}
        there = {path: self._path_signature(path) for path in paths}
        found = {path for path, now in there.items() if now != "D" and (pathlib.PurePath(path).name in names or _content_of(now) in contents)}
        for sha, changed in commits:
            for path in changed:
                if there.get(path) == "D" and self._git("cat-file", "-e", f"{sha}:{path}")[0] == 0:
                    if pathlib.PurePath(path).name in names or self._is_there_as(sha, path, {signature for signature in gone.values() if _content_of(signature)}):
                        found.add(path)
        return found

    def _restore_own_files(self, decisions: Snapshot, *, color: bool) -> None:
        """Undoes what a turn did to Overseer's own files, usually by cleaning the repository
        (`git clean -fdx`). `decisions` is what the user's questions and answers were before it."""
        # The lock tells that all of the directory went: nothing else deletes it during a turn.
        wiped = not self.store.lock_path.exists()
        damaged = self.store.restore_gate()
        self.session.restore()
        notices = self.decisions.restore(decisions, wiped=wiped)
        self._ensure_state_dir_ignored()
        if wiped or damaged:
            self._emit(format_notice(f"Overseer's own records in {STATE_DIR_NAME}/ were changed or deleted during the turn, and are back as they were", kind="warn", color=color))
        for notice in notices:
            self._emit(format_notice(sentence(plain_line(notice)), kind="warn", color=color))

    def _new_turn(self, authors: Iterable[str], *, tree: Optional[Dict[str, str]] = None, writes: bool = True) -> Dict[str, Any]:
        """What tells later what a turn, or a commit of Overseer's own, changed. It is saved as the open turn
        before that starts: when Overseer does not live to record the results, the next run does."""
        # A loop can stop here. Without gates it also runs where there is no repository, and nothing to ask.
        may_stop = self._user_paths is not None and git_dir(self.repo_root) is not None
        branches, elsewhere = self._branch_heads()
        try:
            ref, head = self._checked_out()
        except GitDidNotAnswer:
            if may_stop:
                raise
            ref = self._head_ref()
            head = (branches or {}).get(ref, "")
        turn: Dict[str, Any] = {"ref": ref, "head": head, "tree": tree, "authors": sorted(set(authors)), "writes": writes, "branches": branches, "elsewhere": elsewhere, "worktrees": other_worktrees(self.repo_root), "at": int(time.time())}
        try:
            self._hold_commits_of_the_user()
        except GitDidNotAnswer:
            if may_stop:
                raise
            turn["head"] = self.store.get_agent_paths()[1]  # the turn began there, for the question of what is new
        if head and branches is None and may_stop:
            raise GitDidNotAnswer("git does not list the branches")
        still_open = self.store.get_open_turn()
        if still_open:  # git did not tell what that one changed: the question stays where it began
            turn.update({key: still_open[key] for key in ("ref", "head", "branches", "elsewhere", "worktrees", "tree", "at") if still_open.get(key) is not None})
            turn["authors"] = sorted({*turn["authors"], *still_open["authors"]})
        return turn

    @staticmethod
    def _stopped_for_user(result: ProviderResult, out_path: pathlib.Path) -> bool:
        said = out_path.read_text(encoding="utf-8", errors="ignore") if out_path.is_file() else ""
        return result.status in ("BLOCKED", "NEEDS_CONTEXT") or parse_control_signal(said)[0] == "PAUSE_FOR_USER"

    def _track_turn(self, turn: Dict[str, Any]) -> List[str]:
        """Compares the tree, HEAD and the branches with what they were before a turn, and closes it.

        What a role with write access changed joins the persisted agents' paths. What a read-only role
        changed is only returned: nobody asked for it, so it must not travel in someone else's commit.
        Commits made during the turn, whatever the role, wait for approval. Its authors are the provider and
        those of what was uncommitted before it: the provider may have committed their work too.
        """
        head_before, before, authors, writes = turn["head"], turn["tree"], turn["authors"], turn["writes"]
        edits = self._user_edits(before, head_before) if before else set()
        uncommitted = self._user_edits(before, head_before, in_doubt=True) if before else set()
        known = set(self.store.get_agent_commits())
        after = self._tree_snapshot()
        turn["changed"] = before is None or after != before
        try:
            head = self._hold_new_commits(head_before, authors, turn)
            told = bool(head) or not head_before or self._git("rev-parse", "--verify", "--quiet", "HEAD")[0] == 1  # no commit yet
        except GitDidNotAnswer:
            head, told = self.head_sha(), False
        turn["changed"] |= head != head_before
        # What the user had not committed and is not there any more: the agent may have moved it.
        gone = {p: before[p] for p in uncommitted if before[p] != "D" and p not in (after or ())} if before else {}
        missing = self._gone_from_disk(gone)  # the others are clean: committed where they are, or taken back
        gone = {p: was for p, was in gone.items() if p in missing or self._path_signature(p) != was.removeprefix(UNTRACKED)}
        self._check_taken(uncommitted, gone, set(self.store.get_agent_commits()) - known, head_before, authors)
        strayed: List[str] = []
        if before is not None and after is not None:
            touched = sorted(p for p in {*before, *after} if before.get(p) != after.get(p))
            if writes:
                left = self.store.get_agent_signatures()
                moved = self._under_another_name({p: gone[p] for p in edits.intersection(gone)}, touched)
                left.update({p: f"{MIXED if p in edits or p in moved else ''}{after[p]}" for p in touched if p in after})
                self.left_uncommitted = sorted({*self.left_uncommitted, *touched}.intersection(after))
                self.store.set_agent_paths({*self._dirty_agent_paths(after), *(p for p in touched if p in after)}, head, left)
            if touched if writes else set(touched).intersection(self._dirty_agent_paths(after)):
                self.store.set_unapproved_authors(authors)
            if not writes:
                strayed = ["HEAD", *touched] if head != head_before else touched
        elif before is not after and not writes:
            strayed = ["(git status failed)"]  # a git that stopped answering proves nothing
        if told and (after is not None or before is None):
            self.store.set_open_turn(None)  # otherwise git did not tell, and the next turn asks again
        return strayed

    def _check_taken(self, edits: Set[str], gone: Dict[str, str], commits: Set[str], head_before: str, authors: List[str]) -> None:
        """Whether an agent committed what the user had left uncommitted, as `git add -A` does, maybe after it moved
        the file: `gone` has the signatures of those that are not in their place."""
        if self._user_paths is not None:
            edits = edits & self._user_paths  # in a loop, the verify command leaves files too
        if not edits or not commits:
            return
        with contextlib.suppress(GitDidNotAnswer):
            changed = self._changed_by(commits, head_before)
            moved = {path: gone[path] for path in edits.intersection(gone)}
            edits = (edits & changed) | self._under_another_name(moved, changed, self._changes_of(commits).items() if moved else ())
        self._tell_taken(listed([name_of(a) for a in authors]), edits)

    def _changed_by(self, commits: Set[str], before: str) -> Set[str]:
        """The paths that one of these commits changes, and not to what the commit `before` them has: an amend, a
        merge or a rebase has that again. Of a merge, those that differ from all of its parents."""
        changes = self._changes_of(commits)
        beyond = self._changes_of(commits, before) if before else changes
        return set().union(*(paths & beyond.get(sha, set()) for sha, paths in changes.items()))

    def _changes_of(self, commits: Iterable[str], parent: str = "") -> Dict[str, Set[str]]:
        """The paths that each of these commits changes, or that differ from this one `parent`."""
        listing = self._git_bytes(
            "diff-tree", "--stdin", "-r", "-c", "--root", "--name-only", "--no-renames", "--ignore-submodules=none", "-z", "--format=//%H",
            stdin="".join(f"{sha} {parent}\n" for sha in commits).encode(),
        )
        if listing.returncode != 0:
            raise GitDidNotAnswer(plain_line(listing.stderr.decode("utf-8", "replace")) or "git does not tell what the commits change")
        found: Dict[str, Set[str]] = collections.defaultdict(set)
        # A commit, an empty line and its paths, or not at all when it changes nothing.
        for entry in os.fsdecode(listing.stdout).split("//")[1:]:  # which no path has
            sha, *paths = entry.split("\0")
            found[sha].update({path.removeprefix("\n") if n == 0 else path for n, path in enumerate(paths)} - {""})
        return found

    def _tell_taken(self, who: str, paths: Iterable[str]) -> None:
        taken = sorted(paths)
        if taken:
            self._took_user_files = True
            formatted = "" if self.store.get_verify_signatures().keys().isdisjoint(taken) else ", or that the checks or a hook had changed"
            self._emit(format_notice(f"A commit of {who} has files that you had not committed{formatted}: {_name_paths(taken)}. They are not pushed now", kind="warn", more="Take them out of the commit if they must stay yours: the next run goes on with them in it", color=supports_color(self.out)))

    def _git_is_silent(self, *, color: bool) -> bool:
        """Whether git does not tell any more what a turn changed. The loop has to fail then: "nothing
        changed" would end it as if the goal had been reached."""
        if not self.store.get_open_turn() and self._tree_status() is not None:
            return False
        self.loop_failed = True
        detail = plain_line(self._git("status")[2]) or "it did not say why"
        self._emit(format_notice(f"Git did not answer after the last turn ({detail}), so what it changed is not known. Nothing is approved, and the run stops here", kind="error", more="Repair the repository and run the loop again: it takes up what the turn left", color=color))
        return True

    def _note_agent(self, turn: Dict[str, Any], pid: int) -> None:
        start = process_start(pid)
        if start:
            self.store.set_open_turn({**turn, "agent": {"pid": pid, "start": start}})

    def _note_usage(self, account: str, windows: Mapping[str, Any]) -> None:
        keep_usage(account, windows, now=self._now())

    def tell_uncommitted(self, command: str, *, color: bool) -> None:
        """After a plain prompt: what the agent changed is on no commit, and which command goes on from there."""
        if not self.left_uncommitted or not self.config.auto_commit:
            return
        steps = ["commits", "runs the checks", "has another agent review the commit", "pushes it"]
        wanted = (True, self.config.run_verify and self.config.verify_command.strip(), self.reviews_are_on(), self.config.auto_push)
        steps = [step for step, on in zip(steps, wanted) if on]
        then = " and ".join(filter(None, (", ".join(steps[:-1]), steps[-1])))
        self._emit(format_notice(f"Not committed: {_name_paths(self.left_uncommitted)}", kind="info", more=f"`{command} <goal>` goes on from here: it {then}", color=color))

    def _finish_open_turn(self, *, color: bool) -> None:
        """Records the results of a turn, or a commit, that nobody could record when it ended: Overseer was
        killed, or git did not answer."""
        turn = self.store.get_open_turn()
        if not turn:
            return
        agent = turn.get("agent")
        if agent and process_start(agent["pid"]) == agent["start"]:
            self._emit(format_notice(f"{listed([name_of(a) for a in turn['authors']])} still worked for an earlier run, which was killed (PID {agent['pid']}): stopping it", kind="warn", color=color))
            stop_orphan(agent["pid"])
        if turn.get("shared"):  # of a worktree that was here before this one: only its commits are left
            records = self._records_of_turn(turn, "HEAD" if self._head_ref() == DETACHED else "", self.store.read_other_worktrees().get("agent_commits", ()))
            self._save_records([*self.store.get_pending_reviews(), *records])
            self.store.set_agent_commits({*self.store.get_agent_commits(), *(sha for record in records for sha in record["commits"])})
            self.store.set_open_turn(None)
            return
        known = self._dirty_agent_paths()
        self._track_turn({**turn, "worktrees": []})  # by now the user may have taken what it made to one of them
        claimed = [path for path in self._dirty_agent_paths() if path not in known]
        if claimed:
            self._emit(format_notice(f"A turn of {listed([name_of(a) for a in turn['authors']])} ended without a record of what it changed, because Overseer was killed or Git did not answer. What changed since it began counts as the agent's, your own edits too: {_name_paths(claimed)}", kind="warn", color=color))

    # ----- What waits for approval. A push sends the whole branch, so the gate has to know of every commit
    # in its history that no gate approved, whichever branch or run it comes from.

    def _head_ref(self) -> str:
        """Full name of the checked-out branch, or DETACHED."""
        # Not `--short`: with a tag of the same name it answers `heads/<branch>`, which as a push target
        # is another branch.
        ref = branch_in(self.repo_root)
        if ref:
            return ref
        rc, out, _ = self._git("symbolic-ref", "--quiet", "HEAD")
        return out if rc == 0 and out else DETACHED

    def _branch_heads(self) -> Tuple[Optional[Dict[str, str]], List[str]]:
        """The commit of each branch, local or seen on a remote, or None when git cannot tell, and which of them
        other worktrees have checked out: what moves those is somebody else's work."""
        here = self._head_ref()
        heads: Dict[str, str] = {}
        elsewhere: List[str] = []
        rc, listing, _ = self._git("for-each-ref", "--format=%(refname) %(objectname) %(worktreepath)", BRANCH_PREFIX, REMOTE_PREFIX)
        if rc != 0:
            return None, []
        for line in listing.splitlines():
            ref, _, rest = line.partition(" ")
            heads[ref], _, worktree = rest.partition(" ")
            if worktree and ref != here:
                elsewhere.append(ref)
        return heads, elsewhere

    def _known_branch_heads(self) -> Tuple[Dict[str, str], List[str]]:
        heads, elsewhere = self._branch_heads()
        if heads is None:
            raise GitDidNotAnswer("git does not list the branches")
        return heads, elsewhere

    def _checked_out(self) -> Tuple[str, str]:
        """The branch, or DETACHED, and the commit there, or "" before the first one."""
        rc, ref, why = self._git("symbolic-ref", "--quiet", "HEAD")
        if rc not in (0, 1):
            raise GitDidNotAnswer(plain_line(why) or "git does not name the branch")
        head = self.head_sha()
        if not head and self._git("rev-parse", "--verify", "--quiet", "HEAD")[0] != 1:
            raise GitDidNotAnswer(plain_line(self._git("rev-parse", "HEAD")[2]) or "git does not name the last commit")
        return ref or DETACHED, head

    def _merge_base(self, *args: str) -> Tuple[int, str]:
        """The exit code and the answer of `git merge-base`. Between commits it is always the same, and it is asked at every
        step of a turn, so git is asked once. A branch moves, and a shallow clone may get more history."""
        lasting = all(arg.startswith("--") or _COMMIT_RE.fullmatch(arg) for arg in args) and not is_shallow(self.repo_root)
        if lasting and args in self._merge_bases:
            return self._merge_bases[args]
        rc, out, _ = self._git("merge-base", *args)
        if lasting and rc in (0, 1):  # with any other, git did not find a commit or did not answer
            self._merge_bases[args] = rc, out
        return rc, out

    def _is_ancestor(self, base: str, tip: str) -> bool:
        """Whether `tip` was built on `base` ("" is the empty history before the first commit)."""
        # 1 is a no and 128 an unknown commit; a git that did not answer must not count as either.
        return not base or self._merge_base("--is-ancestor", base, tip)[0] not in (1, 128)

    def _is_settled(self, sha: str, tip: str) -> bool:
        """The same question about something that takes commits out of a review: only a clear yes counts."""
        return bool(sha) and self._merge_base("--is-ancestor", sha, tip)[0] == 0

    def _common_base(self, *commits: str) -> str:
        """Best commit that all of these were built on; "", the empty history, when there is none or git cannot tell."""
        rc, out = self._merge_base("--octopus", *commits) if all(commits) else (1, "")
        return out if rc == 0 else ""

    def _after_published(self, base: str, tip: str, published: List[str]) -> str:
        """Where the history of `tip` leaves these published commits, when that is later than `base`; otherwise `base`."""
        rc, later, _ = self._git("merge-base", tip, *published) if published else (1, "", "")
        return later if rc == 0 and (not base or self._is_settled(base, later)) else base

    def _list_commits(self, commits: Iterable[str], *args: str) -> List[str]:
        """`git rev-list` from these commits. Those that no longer exist are skipped."""
        lines = "".join(f"{sha}\n" for sha in commits)
        if not lines:
            return []
        proc = self._git_bytes("rev-list", "--ignore-missing", "--stdin", *args, stdin=lines.encode())
        if proc.returncode != 0:
            raise GitDidNotAnswer(plain_line(proc.stderr.decode("utf-8", "replace")) or f"git rev-list ended with exit code {proc.returncode}")
        return proc.stdout.decode("utf-8", "replace").splitlines()

    def _rev_list(self, commits: Iterable[str], *args: str) -> Optional[List[str]]:
        """The same, or None when git failed, where that has an answer of its own."""
        try:
            return self._list_commits(commits, *args)
        except GitDidNotAnswer:
            return None

    def _history(self, commits: Iterable[str], *args: str) -> History:
        """The same commits, each with its parents."""
        rows = (line.partition("\0") for line in self._list_commits(commits, *args, "--format=%H%x00%P"))
        return {sha: parents.split() for sha, found, parents in rows if found}

    def _made_here(self, asked: List[str], began: Optional[int], *published: str, older: bool = True) -> History:
        """Which of the commits that `git rev-list` finds from `asked` nobody published: those on no remote, and those
        committed here since `began` that are only on other branches of one, as a backup or a pull request. What is
        on its default branch, or on these `published` ones, is out. Without `older`, all from before `began` are too."""
        unseen = self._history(asked, "--not", "--remotes")
        if not began:  # an older version did not record it
            return unseen
        rows = [line.split("\0") for line in self._list_commits(asked, "--not", "--remotes=*/HEAD", *published, "--format=%H%x00%P%x00%ct%x00%ce") if "\0" in line]
        recent = {sha for sha, _, when, _ in rows if int(when) >= began - CLOCK_MARGIN_SECONDS}
        # Who fetches gets new commits of others too. Without an answer they are taken for made here.
        me = email_of(self._git("var", "GIT_COMMITTER_IDENT")[1]) if recent - unseen.keys() else ""
        return {
            sha: parents.split() for sha, parents, _, email in rows
            if (sha in unseen and (older or sha in recent)) or (sha in recent and me in ("", email.lower()))
        }

    def _marks(self, commits: Iterable[str]) -> Dict[str, Mark]:
        """What tells each of these commits. One that git does not have any more has what was saved of it, and
        is left out when nothing was."""
        asked = set(commits)
        unread = asked.difference(self._known_marks)
        if unread:
            listing = self._git_bytes(
                "diff-tree", "--stdin", "--always", "-r", "-c", "--root", "--no-renames", "--no-abbrev", "--ignore-submodules=none", "-z",
                "--format=commit %H%x00%an%x00%ae%x00%aI", stdin="".join(f"{sha}\n" for sha in unread).encode(),
            )
            if listing.returncode != 0:
                raise GitDidNotAnswer(plain_line(listing.stderr.decode("utf-8", "replace")) or "git does not tell what the commits change")
            self._known_marks.update(_read_marks(listing.stdout))
        if not asked <= self._known_marks.keys():
            for saved in (self.store.read_other_worktrees().get("commit_marks", {}), self.store.get_commit_marks()):
                for sha in asked.intersection(saved).difference(self._known_marks):
                    mark = saved[sha]
                    self._known_marks[sha] = Mark(mark["by"], frozenset(mark["files"]), bool(mark.get("partial")))
        return {sha: self._known_marks[sha] for sha in asked.intersection(self._known_marks)}

    def _rewritten(self, commits: Iterable[str], history: History, exact: Iterable[Dict[str, Any]] = ()) -> Dict[str, Set[str]]:
        """What this history has of these commits: as they are, rewritten, or one of their files as they left it.
        Each with those that it may come from. That is enough to go on waiting, and not to be approved. Of the
        commits in `exact` records only the files that are left there tell."""
        origins: Dict[str, Set[str]] = {}
        for record in exact:
            for sign in record.get("left", ()):
                origins.setdefault(sign, set()).update(record["commits"])
        for sha, mark in self._marks(commits).items():
            for sign in (mark.by, *mark.files):
                origins.setdefault(sign, set()).add(sha)
        if not origins:
            return {}
        found = {sha: set().union(*(origins.get(sign, ()) for sign in (mark.by, *mark.files))) for sha, mark in self._marks(history).items()}
        return {sha: old for sha, old in found.items() if old}

    def _all_there(self, commits: Iterable[str], history: History, files: Optional[AbstractSet[str]] = None) -> Dict[str, Set[str]]:
        """Which of these commits this history has as they are, rewritten, or with every file as they left it,
        in one commit or in several: approving it approves them. Each with the files that it does not have so,
        which an approval does not cover. `files` are those that count, when not all of the history do."""
        old, new = self._marks(commits), self._marks(history).values()
        by = {mark.by for mark in new}
        there = set().union(*(mark.files for mark in new)) if files is None else files
        found: Dict[str, Set[str]] = {}
        for sha, mark in old.items():
            if sha in history:
                found[sha] = set()
            elif mark.by in by or (mark.files and not mark.partial and there.issuperset(mark.files)):
                found[sha] = set(mark.files).difference(there)
        return found

    def _files_that_differ(self, base: str, tip: str) -> AbstractSet[str]:
        """The files of `tip` that `base` has not, or not so, as the marks of a commit have them; none when git has
        forgotten `base`, as it does with what is on no branch any more: then nothing counts as approved by them."""
        proc = self._git_bytes("diff-tree", "-r", "--no-renames", "--no-abbrev", "--ignore-submodules=none", "-z", base or EMPTY_TREES[len(tip)], tip)
        if proc.returncode != 0:
            if base and self._is_gone(base):
                return frozenset()
            raise GitDidNotAnswer(plain_line(proc.stderr.decode("utf-8", "replace")) or "git does not tell what the commits change")
        return _read_marks(b"commit both\0\0\0\0" + proc.stdout)["both"].files

    def _is_gone(self, sha: str) -> bool:
        """Whether git has forgotten this commit. `rev-list` does not tell: the commit-graph may still list it."""
        rc, _, why = self._git("cat-file", "-e", sha)
        if rc not in (0, 1):
            raise GitDidNotAnswer(plain_line(why) or "git does not tell whether it has a commit")
        return rc == 1

    def _is_there_still(self, base: str, commit: str, tip: str) -> bool:
        """Whether `tip` has the files that were changed from `base` to this `commit` as they were there."""
        return self._files_that_differ(base, commit) <= self._files_that_differ(base, tip)

    def _save_records(self, records: List[Dict[str, Any]]) -> None:
        """With what tells their commits later, for git forgets a commit that is on no branch."""
        marks = self._marks({sha for record in records if not record.get("exact") for sha in record["commits"]})
        saved: Dict[str, Dict[str, Any]] = {}
        for sha, mark in marks.items():
            saved[sha] = {"by": mark.by, "files": sorted(mark.files)[:MARKED_FILES]}
            if mark.partial or len(mark.files) > MARKED_FILES:
                saved[sha]["partial"] = True
        self.store.set_pending_reviews(records, saved)

    def _before(self, commits: Set[str], history: History) -> str:
        """Best commit that all of these, taken from this history, were built on."""
        return self._common_base(*{parent for sha in commits for parent in history[sha] or [""]}.difference(commits))

    def _outside(self, commits: Iterable[str], tip: str) -> Set[str]:
        """Which of these commits are not in the history of `tip`."""
        asked = set(commits)
        outside = asked.intersection(self._list_commits(asked, "--not", tip))
        return asked - (asked - outside).intersection(self._list_commits(asked - outside, "--no-walk"))

    def _in_other_branches(self, commits: Iterable[str], sha: str) -> Set[str]:
        """Which of these commits are in a local branch that does not have `sha`; all when git cannot tell."""
        asked = set(commits)
        rc, heads, _ = self._git("for-each-ref", f"--no-contains={sha}", "--format=^%(objectname)", "refs/heads") if asked else (0, "", "")
        if rc == 0 and not heads:
            return set()
        beyond = self._rev_list([*asked, *heads.split()]) if rc == 0 else None
        return asked if beyond is None else asked.difference(beyond)

    def _rewritten_elsewhere(self, commits: Set[str], sha: str) -> Set[str]:
        """Which of these commits a local branch without `sha` has in a rewritten form."""
        rc, heads, _ = self._git("for-each-ref", f"--no-contains={sha}", "--format=%(objectname)", "refs/heads") if commits else (0, "", "")
        if rc != 0:
            return commits
        return set().union(*self._rewritten(commits, self._history(heads.split(), "--not", sha)).values())

    def _hold_new_commits(self, head_before: str, authors: Iterable[str], turn: Optional[Dict[str, Any]] = None) -> str:
        """Records that what was committed since `head_before` has no approval yet, and returns HEAD.

        With the `turn`, also what was committed on another of its `branches` meanwhile: it may work on one and
        come back, or make a worktree for it. Not on those that another worktree had checked out then (`elsewhere`;
        an older version recorded no commit for them), nor what was committed in one of those `worktrees` since, or in
        that of a hand, which may have begun during the turn.
        """
        turn = turn or {}
        branches, elsewhere = turn.get("branches"), turn.get("elsewhere") or ()
        head, here = self.head_sha(), self._head_ref()
        moved = {here: (head_before, head)} if head and head != head_before else {}
        now: Dict[str, str] = {} if branches is None else self._known_branch_heads()[0]
        theirs = {*elsewhere, *(ref for ref, sha in (branches or {}).items() if not sha)}
        for ref, tip in now.items():
            start = (branches or {}).get(ref, head_before or tip)
            if ref.startswith(BRANCH_PREFIX) and ref != here and ref not in theirs and start != tip:
                moved[ref] = (start, tip)
        if not moved:
            return head
        known = [f"^{sha}" for sha in {head_before, *(branches or {}).values()} if sha]
        known += [f"^{now[ref]}" for ref in theirs if ref in now]
        news = {ref: set(self._made_here([tip, *known], turn.get("at"))) for ref, (_, tip) in moved.items()}
        shared = self._other_worktrees(news.get(here, ()))
        records = self.store.get_pending_reviews()
        known_records = [*records, *shared.get("pending_reviews", [])]
        waiting = {sha for record in known_records for sha in record["commits"]}
        made: Set[str] = set()
        by_others = {*shared["recorded"]}
        if moved.keys() - {here}:
            of_hands = worktrees_at(self.repo_root, (root for root in hand_roots(self.repo_root).values() if root.resolve() != self.repo_root.resolve()))
            by_others |= commits_made_in(self.repo_root, {*(turn.get("worktrees") or ()), *of_hands})
        for ref, (start, tip) in moved.items():
            # The Overseers of other worktrees know what they made, and git what the user did there.
            others = set() if ref == here else news[ref] & by_others
            made.update(news[ref] - others)
            if ref != here and not news[ref] - others:
                continue  # a new name, or another place, for commits that were there before
            # Not simply `start`: an amend, a rebase or a checkout leaves it out of the new history.
            base = self._common_base(start, tip)
            if branches and ref not in branches:
                # What was on a remote before the turn is no news in a branch that did not exist then. In one that
                # did, it is: an agent may have published it itself, with no review, and merge it only now.
                base = self._after_published(base, tip, [sha for name, sha in branches.items() if name.startswith(REMOTE_PREFIX)])
            if base == tip:
                continue  # it only went back, or adds nothing to what was published
            commits = self._history([tip, *([f"^{base}"] if base else [])])
            for sha in others:
                commits.pop(sha, None)
            # Who wrote a commit that waits has a part in what was made of it.
            wrote = {*authors, *self._authors_of(self._rewritten(waiting, commits), known_records)}
            for record in records:
                if record["ref"] == ref and self._is_ancestor(record["base"], tip):
                    # The older base stays: moving it forward would let its commits go along unseen.
                    record["commits"] = sorted({*record["commits"], *commits})
                    record["authors"] = sorted({*record["authors"], *wrote})
                    break
            else:
                records.append({"ref": ref, "base": base, "commits": sorted(commits), "authors": sorted(wrote)})
        self._save_records(records)
        self.store.set_agent_commits({*self.store.get_agent_commits(), *made})
        return head

    @staticmethod
    def _authors_of(rewritten: Dict[str, Set[str]], records: List[Dict[str, Any]]) -> Set[str]:
        old = {sha for shas in rewritten.values() for sha in shas}
        return {name for record in records if old.intersection(record["commits"]) for name in record["authors"]}

    def _other_worktrees(self, mine: Iterable[str] = ()) -> Dict[str, Any]:
        """What the Overseers of the other worktrees of this repository know: SHARED_KEYS, with one more record for
        each turn that did not end there; `recorded` has the commits without those of such a turn, which may be of
        another. `mine` are commits that this one just found out to be of its own turn."""
        shared = self.store.read_other_worktrees()
        if "review_unknown" in shared:
            raise GitDidNotAnswer("the record that the Overseer of another worktree left in the git directory cannot be read")
        shared["recorded"] = shared.get("agent_commits", [])
        made = {*shared["recorded"], *mine}
        for place, turn in shared.pop("open_turns"):
            for record in self._records_of_turn(turn, place, known=made):
                shared["pending_reviews"] = [*shared.get("pending_reviews", ()), {**record, "open": True}]
                shared["agent_commits"] = sorted({*shared.get("agent_commits", ()), *record["commits"]})
        return shared

    def _records_of_turn(self, turn: Dict[str, Any], place: str = "", known: Iterable[str] = ()) -> List[Dict[str, Any]]:
        """The record of what was committed since a turn of another worktree began, which nobody made: it is still
        running, or its Overseer was killed. `place` is the HEAD of that worktree, "" when it was removed, and
        `known` are commits that some Overseer knows of."""
        branches, elsewhere, ref = turn["branches"], turn.get("elsewhere") or (), turn.get("ref", "")
        tips = {place} if place else set()
        if branches is not None:
            heads = {name: sha for name, sha in self._known_branch_heads()[0].items() if name.startswith(BRANCH_PREFIX)}
            # What its own branch had may be only where somebody took it to, once that is gone.
            gone = ref not in heads if ref.startswith(BRANCH_PREFIX) else not place
            tips.update(sha for name, sha in heads.items() if branches.get(name, "new") and (gone or name not in elsewhere))
        since = {turn["head"], *(branches or {}).values()} - {""}
        known_before = [f"^{sha}" for sha in sorted(since)]
        history = self._history([*sorted(tips), *known_before], "--not", "--remotes")
        own = place or heads.get(ref, "") if branches is not None else place
        if own:  # somebody may have pushed its branch, for a backup
            history.update(self._made_here([own, *known_before], turn.get("at")))
        commits = set(history).difference(known, self.store.get_agent_commits())
        return [{"ref": "", "base": self._before(commits, history), "commits": sorted(commits), "authors": turn["authors"]}] if commits else []

    def _waiting_elsewhere(self) -> List[Dict[str, Any]]:
        return self._other_worktrees().get("pending_reviews", [])

    def _pending_records(self, tip: str, here: str) -> List[Dict[str, Any]]:
        """The records with something in the history of `tip`, checked out as `here`: those of that branch,
        those of others whose commits came along (a branch made on top, a merge, a reset), and one more for
        what somebody rewrote before it came. Also those of the other worktrees."""
        shared = self._other_worktrees()
        foreign = shared.get("pending_reviews", [])
        records = [*self.store.get_pending_reviews(), *foreign]
        if not records:
            return []
        if not tip:
            self._checked_out()  # there may be a commit, and git did not tell
            return []
        remote, tracking = self._push_tracking(here)
        approved = self.store.get_approved_heads()
        heads = {*approved.values(), *shared["approved_heads"]}
        settled = sorted(heads - self._outside(heads, tip))
        # Of what another branch of the remote has, only the default one is out: a pull request waits for people.
        default = self._default_branch(remote)
        if default:
            settled.append(default)
        # By the base, not by the commits: the user may have amended or rebased them.
        own = [record for record in records if record["ref"] == here and self._is_ancestor(record["base"], tip)]
        if foreign and approved.get(here) in settled:
            # Only the other worktree changes its records: an approval here leaves them as they were. What was made
            # there on top of what is approved here is newer.
            head = approved[here]
            own = [
                record for record in own
                if record not in foreign or record["base"] == head or not self._is_ancestor(record["base"], head)
                or not self._list_commits([head, *(f"^{sha}" for sha in record["commits"] if sha != head)])
            ]
        carried = {sha for record in records if record not in own for sha in record["commits"]}
        carried -= self._outside(carried, tip)
        for sha in settled:
            carried = self._outside(carried, sha)
        found = [record for record in records if record in own or carried.intersection(record["commits"])]

        start = self._common_base(*{record["base"] for record in records})
        history = self._history([tip, *(f"^{known}" for known in (start, tracking, *settled) if known)])
        exact = [record for record in records if record.get("exact")]
        rewritten = self._rewritten({sha for record in records if record not in exact for sha in record["commits"]}, history, exact)
        if rewritten:
            found.append({"ref": here, "base": self._before(set(rewritten), history), "commits": sorted(rewritten), "authors": sorted(self._authors_of(rewritten, records))})
        return found

    def _something_waits(self) -> bool:
        return bool(self.store.get_pending_reviews() or self.store.get_unknown_heads() or self._waiting_elsewhere())

    def _unknown_history(self, tip: str, ref: str) -> Tuple[bool, str]:
        """Whether the history of `tip` has commits that a lost record leaves in doubt, and the ref of the
        push destination of the branch `ref`, which is all there is to compare with ("" without one)."""
        heads = self.store.get_unknown_heads()
        if not heads or not tip:
            return False, ""
        remote, tracking = self._push_tracking(ref)
        # A new branch has no destination yet: what matters there is what is nowhere on the remote.
        known = [tracking] if tracking else [f"--remotes={remote}" if remote else "--remotes"]
        approved = self.store.get_approved_heads().get(ref, "")
        if self._is_settled(approved, tip):
            known.append(approved)
        doubtful = self._rev_list(set(heads.values()), "--count", "--not", *known)
        elsewhere = self._rev_list(set(heads.values()), "--count", "--not", *known, tip)
        return doubtful is None or doubtful != elsewhere, tracking

    def _pending_review_base(self, tip: str, here: str = "", records: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
        """Where what waits for approval in the history of `tip` starts, or None when nothing does. `here` is the
        branch, when it is not the one that is checked out, and `records` are its `_pending_records`, when they are known."""
        if not self._something_waits():
            return None
        here = here or self._head_ref()
        bases = [record["base"] for record in (self._pending_records(tip, here) if records is None else records)]
        unknown, tracking = self._unknown_history(tip, here)
        if unknown and tracking:
            bases.append(tracking)
        if not bases:
            return None
        start = tip
        for base in bases:
            start = self._common_base(start, base)
        approved = self.store.get_approved_heads().get(here, "")
        if self._is_settled(approved, tip) and (not start or self._is_settled(start, approved)):
            start = approved
        # What the branch of a story got from there since is no work of the story
        rc, merged, _ = self._git("merge-base", tip, self._goes_into) if self._goes_into else (1, "", "")
        return merged if rc == 0 and start and not self._is_settled(merged, start) else start

    def _unapproved_commits(self, tip: str, here: str = "", records: Optional[List[Dict[str, Any]]] = None) -> str:
        """Everything up to `tip` that no gate approved, as a revision range, or "" when there is nothing."""
        base = self._pending_review_base(tip, here, records)
        if base is None or base == tip:
            return ""
        return f"{base}..{tip}" if base else tip

    def _uncommitted_authors(self, status: Optional[Iterable[str]] = None) -> List[str]:
        return self.store.get_unapproved_authors() if self._dirty_agent_paths(status) else []

    def _unapproved_authors(self) -> List[str]:
        """Who wrote what still waits for approval, committed or not, or [] when nothing does.

        Not only the provider of the last turn: a fix, a failover or a later step may come from another
        one, and the work of the first is still in what the review releases.
        """
        head, here = self.head_sha(), self._head_ref()
        records = self._pending_records(head, here)
        committed = records if records and self._unapproved_commits(head, here, records) else []
        return sorted({*self._uncommitted_authors(), *(name for record in committed for name in record["authors"])})

    def _approve(self, sha: str, ref: str, *, released: bool = False, published: bool = False) -> None:
        """Nothing in the history of `sha` waits any more on the branch `ref`.

        Other branches keep what waits there, even the same commits: here they may be fine only because of
        the fix on top of them. `released` is for commits that the user let through with the gates off, or
        `published`: then it makes no difference what they could be compared with.
        """
        head, old = self.head_sha(), self.store.get_pending_reviews()
        start = None if published else self._pending_review_base(sha, ref)
        covered = {} if start is None else self._history([sha, *([f"^{start}"] if start else [])])
        in_covered: Set[str] = set().union(*(mark.files for mark in self._marks(covered).values()))
        here: Set[str] = set()
        settled: Dict[str, Set[str]] = {}  # with the files that were not there as those commits left them
        shown: Dict[str, AbstractSet[str]] = {}
        for record in old:
            # Of the branch, and those that are on none any more: what was made of them may be approved here. What
            # they were built on was not: that a file goes back to what it was may be what was rejected. Nor what
            # others published and took back since. So the files that count are those of the commits that this
            # approval lets through, and those that are there in the end.
            if record["ref"] in ("", ref):
                base = record["base"]
                history = self._history([sha, *([f"^{base}"] if base else [])])
                if base not in shown:
                    shown[base] = in_covered | self._files_that_differ(base, sha)
                for commit, left in self._all_there(record["commits"], history, shown[base]).items():
                    settled[commit] = settled.get(commit, left) & left
                here.update(history)
        # A branch made before the approval may have the rejected commits without their fix, or as they were
        # before an amend. There only the commits themselves tell.
        asked = settled.keys() - {sha}
        exact = {commit for record in old if record.get("exact") for commit in record["commits"]} - {sha}
        waits = self._in_other_branches(asked, sha) | self._rewritten_elsewhere(asked | exact, sha)
        records = []
        for record in old:
            commits = set(record["commits"])
            if record["ref"] == ref and self._is_ancestor(record["base"], sha):
                left = self._outside(commits, sha)
                ahead = left - self._outside(left, head)
                if ahead:  # it goes on waiting
                    records.append({**record, "base": sha, "commits": sorted(ahead)})
                record, commits = {**record, "ref": ""}, commits - ahead
            if not record["ref"]:
                done = (commits & settled.keys()) - waits
                if record.get("exact") and commits.isdisjoint(waits):
                    record = {**record, "left": sorted(set(record.get("left", ())).difference(shown.get(record["base"], ())))}
                rewritten = done - here
                if rewritten:  # what was made of them is approved, and they may come back as they were
                    missing = set().union(*(settled[commit] for commit in rewritten))
                    if record.get("exact"):
                        missing &= set(record.get("left", ()))  # which 0.3.1 did not record
                    records.append({**record, "commits": sorted(rewritten), "exact": True, "left": sorted(missing)})
                commits -= done
            if commits:
                records.append({**record, "commits": sorted(commits)})
        # What git, or the record of another worktree, does not tell has to come out before anything is saved.
        waiting = {commit for record in [*records, *self._waiting_elsewhere()] for commit in record["commits"]}
        # What others had published and was covered too, as the pull request with the same changes. This branch may
        # never be merged as it is, and the next one is made from there. Not when the files that it changes were
        # changed again on top of it: that may be the fix, which is not there.
        out = covered.keys() - set(self._list_commits([sha], "--not", "--remotes")) if covered and (waiting or self.store.get_unknown_heads()) else set()
        tops = out.difference(*(covered[commit] for commit in out))
        tops = {top for top in tops if self._is_there_still(self._common_base(start or "", top), top, sha)}
        self._save_records(records)

        unknown, tracking = self._unknown_history(sha, ref)
        if unknown and not tracking and not released:
            return
        heads = self.store.get_unknown_heads()
        if ref in heads and self._is_settled(heads[ref], sha):
            # Kept for a branch that was made on top of it since: that one is in doubt too.
            doubtful = self._rev_list([heads[ref]], "--not", "--remotes")
            if doubtful is not None and not self._in_other_branches(doubtful, sha):
                del heads[ref]
                self.store.set_unknown_heads(heads)
        approved = self.store.get_approved_heads()
        mine = approved.get(ref, "")
        if self._is_settled(mine, head) and (self._is_settled(sha, mine) or (published and not self._is_settled(mine, sha))):
            return  # what others or the user published is behind what was approved already, or beside it
        covered_before = {commit for name, commit in approved.items() if name.startswith(f"{ref}^")}
        approved = {name: commit for name, commit in approved.items() if name.partition("^")[0] != ref}
        if unknown or waiting or (heads and ref in self.store.get_approved_heads()):
            approved[ref] = sha
            tops |= {old for old in covered_before if not any(self._is_settled(old, top) for top in tops)}
            approved.update({f"{ref}^{n}": top for n, top in enumerate(sorted(tops))})
        self.store.set_approved_heads(approved)

    def _work_is_now(self, sha: str, base: str, *, waits: bool, authors: Iterable[str]) -> None:
        """The branch that is checked out has this commit now, on top of `base`, in the place of all that was made on it.
        It waits for approval when it has to, or when some of that did."""
        ref, records = self._head_ref(), self.store.get_pending_reviews()
        mine = [record for record in records if record["ref"] == ref]
        kept = [record for record in records if record["ref"] != ref]
        if (waits or mine) and sha != base:
            kept.append({"ref": ref, "base": base, "commits": [sha], "authors": sorted({*authors, *(name for record in mine for name in record["authors"])})})
        self._save_records(kept)
        self.store.set_agent_commits({*self.store.get_agent_commits(), sha} - {base})

    def _follow_rewrites(self) -> None:
        """An amend or a rebase gives what waits new ids, and may leave its base out of the history. What the
        branch has now in the place of those commits goes on waiting, also when it was made anew."""
        records = self.store.get_pending_reviews()
        if not records:
            return
        here, head = self._checked_out()
        heads, elsewhere = self._known_branch_heads()
        tips = {**heads, **dict.fromkeys(elsewhere, ""), here: head}
        followed: List[Dict[str, Any]] = []
        for record in records:
            if record["ref"].startswith(BRANCH_PREFIX) and record["ref"] not in tips:
                record = {**record, "ref": ""}  # the branch is gone: an approval anywhere has to count
            now = self._in_their_place(record, tips.get(record["ref"], ""))
            if now is None:
                followed.append(record)
                continue
            # Another branch may still have the old ones.
            followed.append({**record, "ref": "", "commits": sorted(set(record["commits"]).difference(now["commits"]))})
            if now["commits"]:
                followed.append(now)
        self._save_records(followed)

    def _in_their_place(self, record: Dict[str, Any], tip: str) -> Optional[Dict[str, Any]]:
        """The record with what its branch, now at `tip`, has instead of the commits that are gone from there, or
        None when none is, or nothing took their place."""
        gone = self._outside(record["commits"], tip) if tip else set()
        if not gone:
            return None
        stay = set(record["commits"]) - gone
        base = self._common_base(record["base"], tip)
        since = [tip, *([f"^{base}"] if base else [])]
        history = self._history(since)
        rewritten = self._rewritten(gone, history)
        remote, tracking = self._push_tracking(record["ref"])
        waiting = self._outside(rewritten, tracking) if tracking else set(rewritten)
        unseen = gone - self._all_there(gone, history).keys()
        if not unseen and not waiting:  # the user published them
            return {**record, "commits": sorted(stay)}
        waiting.update(self._list_commits(since, "--not", f"--remotes={remote}" if remote else "--remotes"))
        if not waiting:
            return None
        waiting |= stay
        # When all were recognised, what others published before them has no part in it.
        return {**record, "base": base if unseen else self._before(waiting.intersection(history), history), "commits": sorted(waiting)}

    def _review_target(self, tip: str) -> str:
        """What the reviewer has to judge: all that an approval lets through, not only the last commit."""
        parts: List[str] = []
        commits = self._unapproved_commits(tip)
        if commits:
            look = f"`git log {commits}`, `git diff {commits}`" if ".." in commits else f"`git log -p {commits}`"
            parts.append(f"the commits `{commits}` ({look})")
        if self._dirty_agent_paths():
            parts.append("the uncommitted changes in the working tree (`git status`, `git diff`)")
        return " and ".join(parts) or f"commit `{tip}`"

    def _approved_before(self, tip: str) -> Dict[str, Any]:
        """What of a story passed its review before it was brought together with other work, for the next reviewer."""
        story = self._story
        if not (story and story.only_joins and story.approved and story.approved != tip and self._is_settled(story.approved, tip)):
            return {}
        return {"approved": story.approved, "both": story.both}

    def _settle_lost_records(self) -> None:
        """Gives a branch to what has none: the single base an older version kept for the repository, and
        the doubt that a lost state file leaves."""
        old_base, unknown = self.store.get_old_pending_base(), self.store.review_is_unknown()
        if old_base is None and not unknown:
            return
        here, head = self._checked_out()
        rc, listing, why = self._git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")
        if rc != 0:
            raise GitDidNotAnswer(plain_line(why) or "git does not list the branches")
        heads = {ref: sha for ref, _, sha in (line.partition(" ") for line in listing.splitlines())}
        if head:
            heads[here] = head
        doubtful: Set[str] = set()
        if old_base is not None:
            # On which branch it was rejected is not known: on any that was built on the same commit.
            records = self.store.get_pending_reviews()
            for ref, sha in heads.items():
                commits = self._list_commits([sha, *([f"^{old_base}"] if old_base else [])])
                if commits and self._is_ancestor(old_base, sha):
                    records.append({"ref": ref, "base": old_base, "commits": sorted(commits), "authors": self.store.get_unapproved_authors()})
                    doubtful.update(commits)
            self._save_records(records)
            self.store.drop_old_pending_base()
        if unknown:
            self.store.set_unknown_heads(heads)
            doubtful.update(self._list_commits(set(heads.values()), "--not", "--remotes"))
        if self._git("for-each-ref", "--count=1", "refs/remotes")[1]:
            # Any of these may be an agent's. Without a remote there is no push that would ask.
            self.store.set_agent_commits({*self.store.get_agent_commits(), *doubtful})

    def _resume_pending_review(self, *, gated: bool, color: bool) -> None:
        """At the start of a loop: which commits of earlier turns still wait for an approval."""
        known = self.store.read_other_worktrees().get("agent_commits", ())
        self.store.adopt_shared(functools.partial(self._records_of_turn, known=known))
        self._settle_lost_records()
        self._follow_rewrites()
        if self._something_waits():
            here, head = self._checked_out()
        else:  # nothing to lose, and without gates the loop also runs where there is no repository
            here, head = self._head_ref(), self.head_sha()
        remote, tracking = self._push_tracking(here)
        # What the user pushed by hand is out: rejecting it again would only block every later step. So is what
        # people merged into the default branch.
        for known in filter(None, (tracking, self._default_branch(remote))) if self._something_waits() else ():
            published = self._common_base(head, known)
            if published:
                self._approve(published, here, released=True, published=True)
        if tracking:
            made = self.store.get_agent_commits()
            beyond = self._rev_list(made, "--not", tracking)
            if beyond is not None:
                self.store.set_agent_commits(set(made).intersection(beyond))
        unknown = self._unknown_history(head, here)[0]
        if not gated:
            if unknown:
                self._approve(head, here, released=True)  # what the refusal of a push tells the user to do
            return
        records = self.store.get_pending_reviews()
        waiting = self._pending_records(head, here)
        lost = [record for record in records if record["ref"] == here and record not in waiting]
        if lost:
            for record in lost:
                record["ref"] = ""  # still known by its commits, if they come back
            self._save_records(records)
            self._emit(format_notice("The commits that an earlier run left without approval are not in this branch any more (rewritten, or on another branch), so they are not reviewed here", kind="warn", color=color))
        commits = self._unapproved_commits(head)
        if commits:
            base = commits.partition("..")[0] if ".." in commits else ""
            count = self._git("rev-list", "--count", commits)[1]
            self._emit(format_notice(f"{plural(int(count or 0), 'earlier commit')} since {base[:7] or 'the first one'} {'has' if count == '1' else 'have'} no approval yet, and will be in the next review", kind="info", color=color))
            if unknown:
                self._emit(format_notice("The record of who wrote them was lost too, so one of the authors may review them", kind="warn", color=color))
            for record in waiting:
                if record.get("open"):
                    self._emit(format_notice(f"Among them is what was committed since a turn of {listed([name_of(a) for a in record['authors']])} began in another worktree, and that turn has not ended", kind="info", more="If Overseer was killed there, run the loop there once, or remove that worktree: until then new branches count as the agent's work", color=color))
        doubt = self._nothing_to_compare_with(head, here) if self.config.auto_push else ""
        if doubt:
            self._emit(format_notice(f"The next push will be refused: {doubt}", kind="warn", color=color))

    # ----- The push.

    def current_branch(self) -> str:
        """Short name of the checked-out branch, or "" on a detached HEAD."""
        ref = self._head_ref()
        return ref[len(BRANCH_PREFIX) :] if ref.startswith(BRANCH_PREFIX) else ""

    def _push_remote(self, branch: str) -> str:
        """Where the user's git configuration sends this branch (`branch.<name>.pushRemote`,
        `remote.pushDefault`, `branch.<name>.remote`), else `origin`; "" when there is no `origin`."""
        _, name, _ = self._git("for-each-ref", "--format=%(push:remotename)", f"{BRANCH_PREFIX}{branch}")
        # "." is this repository: the branch follows another local one, and pushing there publishes nothing.
        if name and name != ".":
            return name
        return "origin" if "origin" in self._git("remote")[1].splitlines() else ""

    def _push_tracking(self, ref: str) -> Tuple[str, str]:
        """The remote a branch is pushed to, and the local ref that says where its destination was when it
        was last seen; "" for what does not exist."""
        if not ref.startswith(BRANCH_PREFIX):
            return "", ""
        branch = ref[len(BRANCH_PREFIX) :]
        remote = self._push_remote(branch)
        tracking = f"refs/remotes/{remote}/{branch}"
        known = remote and self._git("rev-parse", "--verify", "--quiet", f"{tracking}^{{commit}}")[0] == 0
        return remote, tracking if known else ""

    def _default_branch(self, remote: str) -> str:
        """The local ref that says where the default branch of this remote was when it was last seen, or ""."""
        ref = f"{REMOTE_PREFIX}{remote}/HEAD"
        return ref if remote and self._git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")[0] == 0 else ""

    def _nothing_to_compare_with(self, sha: str, ref: str) -> str:
        """Why the commits up to `sha` cannot be pushed after the record of what was approved was lost, and
        what to do about it, or ""."""
        unknown, tracking = self._unknown_history(sha, ref)
        remote = self._push_tracking(ref)[0] if unknown else ""
        if tracking or not remote:
            return ""  # without a remote, or a branch, there is no push to begin with
        branch = ref[len(BRANCH_PREFIX) :]
        return (
            f"the record of which commits were approved was lost, and there is no {remote}/{branch} to tell which ones are new. "
            f"If the branch is on the remote, run `git fetch {remote}`. If not, look at `git log` and publish it yourself once "
            f"(`git push -u {remote} {branch}`), or accept what is there with one run without gates (--no-verify --no-review)"
        )

    def _push_urls(self, remote: str) -> List[str]:
        rc, urls, _ = self._git("remote", "get-url", "--push", "--all", remote)
        return urls.splitlines() if rc == 0 else [remote]  # git also takes an address where a name goes

    def _remember_destinations(self) -> None:
        """Where pushes go is the user's choice, made before the agents of this loop could change it."""
        ref, branch = self._head_ref(), self.current_branch()
        current = self._push_remote(branch) if branch else ""
        names = {*self._git("remote")[1].splitlines(), *([current] if current else [])}
        self._destinations = {name: self._push_urls(name) for name in names}
        self._start_remote = (ref, current)
        rc, listing, _ = self._git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
        self._start_refs = set(listing.splitlines()) if rc == 0 else None
        self._own_branches = {ref}

    def _destination_problem(self, ref: str, remote: str) -> str:
        start_ref, start_remote = self._start_remote
        if ref == start_ref and start_remote and remote != start_remote:
            changed = f"the branch now goes to `{remote}` instead of `{start_remote}`"
        elif self._destinations.get(remote) != self._push_urls(remote):
            changed = f"the address of `{remote}` changed"
        elif ref not in self._own_branches:
            return self._other_branch_problem(ref, remote)
        else:
            return ""
        return f"{changed} after the loop started. If that is what you want, run the loop again"

    def _other_branch_problem(self, ref: str, remote: str) -> str:
        """Why the branch that an agent switched to must not get the push, or "" for one that is new."""
        branch, start = ref[len(BRANCH_PREFIX) :], self._start_remote[0]
        if self._start_refs is None or not {ref, f"refs/remotes/{remote}/{branch}"}.isdisjoint(self._start_refs):
            why = "which was there before the loop started"
        else:
            # The remote may have a branch of that name that was never fetched.
            answers = {self._git("ls-remote", "--exit-code", "--heads", url, ref)[0] for url in self._push_urls(remote)}
            if answers == {2}:  # there is none
                return ""
            why = f"which `{remote}` has already" if answers <= {0, 2} else f"and `{remote}` does not tell whether it has that branch already"
        moved = f"the checkout moved from {start[len(BRANCH_PREFIX) :] if start != DETACHED else 'a detached HEAD'} to {branch}"
        return f"{moved}, {why}. If it may be published there, run the loop again on {branch}"

    def _identity_problem(self) -> str:
        return identity_problem(self.config.forbidden_email_markers, self._git)

    def _refusal(self, sha: str, ref: str, going: Optional[List[str]]) -> str:
        """Why this push must not happen, or "". `going` are the commits it would publish."""
        if self.store.get_open_turn():
            return "git did not answer after the last turn, so what it changed is not known"
        doubt = self._nothing_to_compare_with(sha, ref)
        if doubt:
            return doubt
        markers = self.config.forbidden_email_markers
        if not markers:
            return ""
        # Again, although the turn began with the same check: an agent may have changed it since.
        problem = self._identity_problem()
        if problem:
            return problem
        listing = None
        if going is not None:
            made = {*self.store.get_agent_commits(), *self._other_worktrees().get("agent_commits", [])}.intersection(going)
            listing = self._rev_list(made, "--no-walk", "--format=%H%x00%ae%x00%ce")
        if listing is None:
            return "git does not list the commits to push, and their authors have to be checked"
        for line in listing:
            commit, *emails = line.split("\0")
            for who, email in zip(("author", "committer"), emails):
                marker = forbidden_marker(email, markers)
                if marker:
                    return f"commit {commit[:7]} has the {who} email '{email}', which matches forbidden marker '{marker}'"
        return ""

    def _keys_in_commits(self, commits: List[str]) -> Optional[List[Found]]:
        """What looks like a key or a password in any of these commits, also when a later one takes it out again. None when git does
        not show them."""
        return self._look_through(self._git_bytes("-c", "core.quotePath=false", "diff-tree", "--stdin", "-r", "--root", "--cc", *PATCH, stdin="".join(f"{sha}\n" for sha in some).encode()) for some in _in_parts(commits))

    def _keys_in_files(self, paths: List[str]) -> Optional[List[Found]]:
        """The same in what a commit of these files would add. Git knows the new ones already."""
        base = self.head_sha() or self._git("hash-object", "-t", "tree", "--stdin")[1]  # before the first commit, the empty tree
        return self._look_through(self._git_bytes("-c", "core.quotePath=false", "--literal-pathspecs", "diff", *PATCH, base, "--", *some) for some in _in_parts(paths))

    def _look_through(self, shown: Iterable["subprocess.CompletedProcess[bytes]"]) -> Optional[List[Found]]:
        found: List[Found] = []
        for patch in shown:
            if patch.returncode != 0:
                return None
            found += found_in(patch.stdout.decode("utf-8", "replace"), self.config.secrets_allowed_in)
        return found

    def _push_options(self) -> List[str]:
        """Overrides the settings that would publish more than the commit: tags, and commits of submodules,
        of which a review sees only the id. The latter are refused instead of left out, because the commit
        would point to something nobody else has."""
        mode = self._git("config", "--get", "push.recurseSubmodules")[1]
        if not mode and self._git("config", "--type=bool", "--get", "submodule.recurse")[1] == "true":
            mode = "on-demand"
        return ["--no-follow-tags", *(["--recurse-submodules=check"] if mode in ("on-demand", "only") else [])]

    def _push(self, sha: str, branch: str, *, color: bool) -> bool:
        """Pushes the commit to the branch of the same name, never another one: on a feature branch, its
        upstream or the default branch as the target would publish unmerged work. It is the approved commit
        that goes up, by its id: HEAD may have moved since."""
        remote, ref = self._push_remote(branch), f"{BRANCH_PREFIX}{branch}"
        self.leak = ""
        if remote:
            going = self._rev_list([sha], "--not", f"--remotes={remote}")
            refusal = self._destination_problem(ref, remote) or self._refusal(sha, ref, going)
            if not refusal:
                keys = None if going is None else self._keys_in_commits(going)
                if keys:
                    self.leak = f"{in_short(keys)}. Take it out of the commits too, because a push publishes them all. {NO_SECRET}"
                refusal = self.leak or ("git does not show what this push would publish, and that is looked through for keys and passwords" if keys is None else "")
            if refusal:
                others_go_on = self.leak and self._story_loop and self._story_loop.by_pull
                self._emit(format_notice(f"Not pushed: {refusal}", kind="error", more=f"{sha[:7]} stays here{'' if others_go_on else ', and the run stops'}", color=color))
                return False
            made = set(self.store.get_agent_commits())
            others = [commit for commit in going or [] if commit not in made.union(self._other_worktrees().get("agent_commits", []))]
            if others:
                self._emit(format_notice(f"{plural(len(others), 'commit')} that no agent made {'goes' if len(others) == 1 else 'go'} along with this push: {_name_paths([commit[:7] for commit in others])}", kind="info", color=color))
            before = self._tree_snapshot() if self.config.auto_commit else None
            with self._spinner("", f"To {remote}/{branch}", stage="Push"):
                rc, _, err = self._git("push", *self._push_options(), remote, f"{sha}:{ref}", timeout=GIT_PUSH_TIMEOUT_SECONDS)
            self._push_said = err
            self._note_side_effects(before)
            if rc == 0:
                self._own_branches.add(ref)
                self.store.set_unpushed_head(ref, "")
                self.store.set_agent_commits(made.difference(going or []))
                self._emit(format_notice(f"Pushed {plural(len(going), 'commit') if going else sha[:7]} to {remote}/{branch}", kind="ok", about="push", color=color))
                return True
        else:
            err = f"no remote is configured for `{branch}` and there is no `origin`"
        why, do = (f"{branch} changed on {remote} meanwhile", ". Pull, and run the loop again") if _BEHIND_RE.search(err) else (err, ", and the run stops")
        self._emit(format_notice(f"Not pushed: {why}", kind="error", more=f"{sha[:7]} stays here{do}", color=color))
        return False

    def _push_what_was_left(self, *, color: bool) -> bool:
        """At the start of a loop: pushes the commit that an earlier run approved and could not publish.
        False when that fails again: the next approved commit would not get through either."""
        ref, branch, head = self._head_ref(), self.current_branch(), self.head_sha()
        sha = self.store.get_unpushed_heads().get(ref, "")
        if not branch or not self._is_settled(sha, head):
            return True  # nothing, or it is not in this history any more
        tracking = self._push_tracking(ref)[1]
        if tracking and self._is_settled(sha, tracking):
            self.store.set_unpushed_head(ref, "")  # the user did it
            return True
        left = f"{sha[:7]} was approved in an earlier run and not pushed"
        if not self.config.auto_push:
            self._emit(format_notice(f"{left}. Pushing is off, so it stays here", kind="info", color=color))
            return True
        if head != sha or self._unapproved_commits(head):
            self._emit(format_notice(f"{left}. There are newer commits, so it goes with the next approved push", kind="info", color=color))
            return True
        self._emit(format_notice(f"{left}, so it goes first", kind="info", more="--no-push goes on without it", color=color))
        return self._push(sha, branch, color=color)

    def _ensure_state_dir_ignored(self) -> None:
        with contextlib.suppress(OSError):
            make_state_dir(self.repo_root / STATE_DIR_NAME)

    def _warn_of_tracked_state(self, *, color: bool) -> None:
        """An ignored file that git tracks already, as after the automatic commits of older versions, stays
        tracked. Untracking it changes the user's index, so that is left to them."""
        if self._warned_of_tracked_state:
            return
        self._warned_of_tracked_state = True
        own = [f"{STATE_DIR_NAME}/{name}" for name in STATE_FILES if name != ".gitignore"]
        if self._git_raw("ls-files", "-z", "--", *own):
            self._emit(format_notice(f"Git tracks files of {STATE_DIR_NAME}/ (prompts, answers, session memory): they show up as changes, a push publishes them, and `git stash` or `git reset --hard` puts old versions back", kind="warn", more=f"To stop that: git rm -r -q --cached {STATE_DIR_NAME} && git commit -m 'Stop tracking Overseer state'", color=color))

    def _warn_of_missing_agent_files(self, pf: PreflightReport, *, color: bool) -> None:
        detail = next((chk.detail for chk in pf.checks if chk.name == "agent_files"), "")
        if detail and detail != self._warned_agent_files:
            self._emit(format_notice(sentence(plain_line(detail)), kind="warn", color=color))
        self._warned_agent_files = detail

    def preflight(self) -> PreflightReport:
        return run_preflight(self.config, base_env=self.base_env, home_dir=self.home_dir)

    def quotas(self, pf: Optional[PreflightReport] = None, *, wait: bool = False) -> Dict[str, ProviderQuota]:
        """`wait` when somebody asked for the numbers. A turn does with those of a few minutes ago: were they
        wrong, it fails over."""
        report = pf or self.preflight()
        now = self._now()
        self.store.clear_expired_cooldowns(now)
        ended = ended_plans(self.config, report.provider_env, home_dir=self.home_dir, now=now)
        pf_status = {
            p: (
                report.provider_ok(p) and p not in ended,
                next((c.detail for c in report.checks if c.name == f"provider_{p}"), ""),
            )
            for p in report.provider_env
        }
        quotas = collect_all_quotas(
            self.config,
            home_dir=self.home_dir,
            cache_dir=self.store.root,
            cooldowns=self.store.get_cooldowns(now),
            preflight_status=pf_status,
            provider_envs=report.provider_env,
            now=now,
            agy_runner=self._agy_usage_runner,
            wait=wait,
        )
        for name in self.store.failed_logins(now):
            if name in quotas and quotas[name].status == "cooldown":
                quotas[name].status = "login_failed"
                command = login_command(name, self.config, account_of(name, self.config, report.provider_env.get(name, {}), self.home_dir), home_dir=self.home_dir)
                quotas[name].reason = f"login failed, log in again with {f'`{command}`' if command else 'its own CLI'} (tried again after a minute, or at once with /switch {name})"
        for name, plan in ended.items():
            quotas[name] = ProviderQuota(provider=name, status="unpaid", reason=plan.reason)
        for name, quota in quotas.items():
            windows = quota.windows()
            quota.account = account_of(name, self.config, report.provider_env.get(name, {}), self.home_dir)
            account = quota.measured_as
            if windows and not quota.stale:
                pace.note(account, windows, now=now, read_at=quota.read_at)
            turn = self._unmeasured.get(name)
            if turn and quota.read_at is not None and quota.read_at >= turn.ended - costs.JUST_BEFORE_SECONDS and self._unmeasured.pop(name, None):
                costs.learn(account, turn, windows)
            quota.costs, quota.lately, quota.seconds = costs.usual(account), costs.lately(account), costs.seconds(account)
        return quotas

    def current_route(self, quotas: Dict[str, ProviderQuota], now: float) -> Tuple[RouteDecision, RouteDecision]:
        """Who implements and who reviews if a turn starts now, the user's pin included."""
        pinned = str(self.session.load().get("pinned_provider") or "")
        team = load_team(self.repo_root)
        builders, reviewers = team.quotas_for("implement", quotas), team.quotas_for("review", quotas)
        if pinned in builders and builders[pinned].eligible:
            implement = RouteDecision(provider=pinned, reason=f"pinned by user ({pinned})")
        else:
            implement = select_provider("implement", builders, now=now)
        review = select_provider("review", reviewers, implementer_provider=implement.provider or "", now=now)
        if implement.provider and not review.provider:
            review = self._pick_author("review", reviewers, [implement.provider], now=now)
        return implement, review

    def reviews_are_on(self) -> bool:
        """The command line goes before the panel, and the panel before overseer.json."""
        chosen = load_team(self.repo_root).review
        return not self.no_review and (self.config.cross_review if chosen is None else chosen)

    @property
    def checks_here(self) -> bool:
        """Whether `verify_command` runs before a commit is reviewed, and not only in the CI of its pull request."""
        return self.config.run_verify and bool(self.config.verify_command.strip()) and not (self._story_loop and self._story_loop.checks_in_ci)

    def _only_to_review(self) -> str:
        """Who built what this story has, when only its review is missing: an earlier run ended before that, or nobody could
        do it. An agent that builds would find nothing to do."""
        if not self._story or not self._story.is_built(self.head_sha()) or self._dirty_agent_paths():
            return ""
        authors = self._unapproved_authors()
        return authors[-1] if authors else ""

    def _tell_team(self, *, review: bool, color: bool) -> None:
        """What the user chose in the panel holds for the terminal too, where nothing else shows it."""
        team = load_team(self.repo_root)
        verify = self.checks_here
        off = [name for name, settings in self.config.providers.items() if not settings.enabled]
        words = team.in_words([name for name in self.preflight().provider_env if name not in off], review=review, verify=verify, push=self.config.auto_push) if team != Team() else ""
        if words != self._told_team:
            self._emit(format_notice(f"Your choice in the panel: {words.rstrip('.')}" if words else "The choices in the panel are gone: overseer.json holds again", kind="info", color=color))
            self._told_team = words
        self.live.tell(review=review, no_review=self.no_review, checks=verify)

    def standing(self, quotas: Dict[str, ProviderQuota], now: float) -> Standing:
        """What the terminal tells of the agents besides their quotas."""
        implement, review = self.current_route(quotas, now)
        builders = load_team(self.repo_root).quotas_for("implement", quotas)
        codex = quotas.get(resets.PROVIDER)
        free = resets.in_words(codex.account, now) if codex is not None and codex.account else None
        return Standing(
            builds=implement.provider or "", reviews=(review.provider or "") if self.reviews_are_on() else "", working=self._working,
            held=held_until(builders), resets={resets.PROVIDER: free} if free else {},
        )

    def _show_quotas(self, *, color: bool) -> None:
        quotas, now = self.quotas(wait=True), self._now()
        self._emit("\n".join(agent_rows(quotas, self.standing(quotas, now), now=now, cols=self._cols(), detail=True, color=color)))

    def _later(self, doing_it: Callable[[], None], *, color: bool) -> None:
        """For what may take 20 s, such as `agy usage`, while something runs: the thread that reads the keyboard cannot
        wait for it, because the next line may be a /stop."""
        if self._quota_reader is not None and self._quota_reader.is_alive():
            self._emit(format_notice("Already reading the quotas", kind="info", color=color))
            return

        def run() -> None:
            try:
                doing_it()
            except Exception as exc:
                self._emit(format_notice(f"Could not read the quotas: {plain_line(exc)}", kind="error", color=color))

        self._quota_reader = threading.Thread(target=run, daemon=True)
        self._quota_reader.start()

    def reset_command(self, argument: str, *, shell: bool = False, color: bool) -> bool:
        """Without a name it only tells: a free reset is used once, and only when somebody says so. Returns False when
        the one that was asked for was not used."""
        target = argument.lower() or resets.PROVIDER
        env = build_provider_env(resets.PROVIDER, self.config, base_env=self.base_env, home_dir=self.home_dir)
        account, now = account_of(resets.PROVIDER, self.config, env, self.home_dir), time.time()
        there = resets.free_resets(account, now)
        if target != resets.PROVIDER:
            where = {"claude": "`/limit-reset` in Claude Code", "antigravity": "`/usage` in agy"}.get(target)
            if where:
                self._emit(format_notice(f"Only a person can use those of {name_of(target)}: {where} shows them", kind="info", color=color))
            else:
                self._usage("/reset", color=color)
            return False
        if not there:
            self._emit(format_notice("Codex has no free reset now", kind="info", color=color))
            return not argument
        if not argument:
            command = f"{APP_SLUG} reset" if shell else "/reset"
            until = f". {'It expires' if len(there) == 1 else 'The first expires'} {clock(there[0]['until'], now)}" if there[0]["until"] else ""
            self._emit(format_notice(f"Codex has {plural(len(there), 'free reset')}{until}", kind="info", about="reset", more=f"{command} {resets.PROVIDER} uses {'it' if len(there) == 1 else 'one'} now", color=color))
            return True
        try:
            resets.use_reset(self.config, env, account, by_user=True)
        except resets.CannotReset as exc:
            self._emit(format_notice(sentence(str(exc)), kind="warn", color=color))
            return False
        self._emit(format_notice("The free reset is used, and the quota of Codex begins again", kind="ok", about="reset", color=color))
        if self._waiting:  # for somebody who can work
            self.handle_live_line("/resume")
        return True

    def connections_command(self, argument: str, *, shell: bool = False, running: bool = False, color: bool) -> bool:
        """The services that the agents reach through MCP. Each CLI keeps its own, for the account that works here."""
        clis = []
        for provider in connections.PROVIDERS:
            with contextlib.suppress(connections.NotConnected):
                clis.append(connections.cli_of(provider, self.config, build_provider_env(provider, self.config, base_env=self.base_env, home_dir=self.home_dir)))
        return connections.in_terminal(clis, argument, say=self._emit, command=f"{APP_SLUG} connections" if shell else "/connections", running=running, cols=self._cols(), color=color)

    def _cols(self) -> int:
        return shutil.get_terminal_size((80, 24)).columns

    def _open_decisions(self) -> List[Dict[str, Any]]:
        book = StoryBook(self.repo_root).read()
        return [as_asked(book, item) for item in unsettled(book, self.decisions.open_and_answered()[0])]

    def _waits(self, *, shell: bool = False, color: bool) -> List[str]:
        """What waits for the user: decisions, and stories."""
        opened, cols = self._open_decisions(), self._cols()
        stories = asks_row(view_stories(StoryBook(self.repo_root).read()), {str(item["id"]) for item in opened}, cols=cols, shell=shell, color=color)
        return [*waiting_row(opened, cols=cols, shell=shell, color=color), *stories]

    def stories_command(self, argument: str, *, shell: bool = False, running: bool = False, color: bool) -> bool:
        """Shows the stories, or does what the user wants with them. Returns whether it went well."""
        book = StoryBook(self.repo_root)
        told, lock = read_json(self.store.root / LIVE_NAME), self.store.read_lock()
        here = isinstance(told, dict) and lock is not None and told.get("pid") == lock.get("pid") and (self._always is not None or owner_is_running(lock))
        doing = doing_now(told, book.read(), checks=bool(told.get("checks", self.config.run_verify and self.config.verify_command.strip())), review=self.reviews_are_on(), push=self.config.auto_push, hands=told_by(self.repo_root, told)) if here else None
        opened = {str(item["id"]) for item in self._open_decisions()}
        rows = show_stories(book, argument, opened=opened, doing=doing, cols=self._cols(), shell=shell, color=color)
        if rows is not None:
            self._emit("\n".join(rows))
            return True
        went, said = change_stories(book, argument, shell=shell, running=running or here, color=color)
        self._emit(said)
        self._wake.set()  # a run may wait for this
        return went

    def _tell_missed(self, *, color: bool) -> None:
        """At the start of a session: what was done while the user was away, and what waits for them."""
        now, cols = time.time(), self._cols()
        since = self.presence.gone_since(now)
        rows = away_row(done_since(since, self.store.root, self._git_bytes), now=now, cols=cols, color=color) if since is not None else []
        rows += self._waits(color=color)
        if rows:
            self._emit("\n".join([*rows, ""]))
        self._emit(format_notice("/continue starts the loop · /help lists the commands · or just say what you want", color=color))
        self._emit("")

    def _recap_command(self, argument: str, *, color: bool) -> None:
        if argument.lower() not in ("", "all"):
            self._usage("/recap", color=color)
            return
        self._emit(self.recap(every=bool(argument), color=color))

    def recap(self, *, every: bool = False, shell: bool = False, color: bool) -> str:
        """What was done since the user left, or in the last run when they did not leave."""
        now, cols = time.time(), self._cols()
        live = read_json(self.store.root / LIVE_NAME)
        since = self.presence.away_since(now) or (finite_number(live.get("began")) if isinstance(live, dict) else None)
        done = done_since(since, self.store.root, self._git_bytes) if since is not None else None
        rows = recap_rows(done, now=now, cols=cols, every=every, color=color) if done and done["work"] else [
            format_notice(f"Nothing was done since {clock(since, now)}" if since is not None else "No agent has worked here yet", color=color)
        ]
        waiting = self._waits(shell=shell, color=color)
        return "\n".join([*rows, *(["", *waiting] if waiting else [])])

    def _tell_answer(self, outcome: TurnOutcome, *, color: bool) -> None:
        shown = format_response_block(outcome.provider, outcome.response_text, color=color)
        if shown:  # not when it only had lines for Overseer
            self._emit(shown)

    def _emit(self, msg: str) -> None:
        if isinstance(msg, Notice):
            self.live.note(msg.text, msg.kind, msg.about)
            if msg.kind in ("warn", "error") and msg.about in ("", "back"):
                self._trouble = re.sub(r",? (?:so|and) the run (?:stops|ends)(?: here)?$", "", plain_line(msg.text))
            if is_tty(self.out):  # a file keeps each on one line
                msg = msg.within(self._cols())
        sp = self._active_spinner
        if sp is not None:
            sp.write_above(msg)
        elif not write_above_typing(msg):
            print(msg, file=self.out, flush=True)

    def _warn_set_aside(self, path: pathlib.Path, aside: pathlib.Path) -> None:
        if path == self.session.session_path:
            lost = "the conversation memory starts over"
        elif not self.store.review_is_unknown():
            lost = "the provider cooldowns start over"
        else:
            lost = "provider cooldowns, and which changes are the agents' or were approved, are not known any more: the next review covers all the unpushed commits, and what the agents left uncommitted counts as yours"
        message = f"{path.name} was not valid and is now {aside.name}: {lost}"
        if self.out is sys.stdout and self._live_input is None and self._active_spinner is None:
            # Outside a turn stdout may be the JSON of `overseer status --json`.
            print(format_notice(message, kind="warn", color=supports_color(sys.stderr)), file=sys.stderr, flush=True)
        else:
            self._emit(format_notice(message, kind="warn", color=supports_color(self.out)))

    def _redraw_spinner(self) -> None:
        sp = self._active_spinner
        if sp is not None:
            sp.trigger_redraw()

    def _current_input_preview(self) -> str:
        live = self._live_input
        return live.current_buffer() if live is not None else ""

    def queued_prompt_count(self) -> int:
        return len(self.messages.waiting_here())

    def enqueue_prompt(self, text: str, *, to: str = "", role: str = "") -> int:
        """`to` and `role` are the agent and the role that the user chose for it, in the panel."""
        if text.strip():
            self.messages.add(text, to=to, role=role)
            self._wake.set()
        return self.queued_prompt_count()

    def drain_queued_prompts(self, why: str = "it was taken out of the queue") -> List[str]:
        items: List[str] = [*self.messages.waiting()]
        self.messages.drop([self._id_of(item) for item in items], why)
        return items

    @staticmethod
    def _id_of(prompt: str) -> str:
        return prompt.id if isinstance(prompt, QueuedPrompt) else ""

    @staticmethod
    def _meant_for(prompt: str) -> Tuple[str, str]:
        return (prompt.to, prompt.role) if isinstance(prompt, QueuedPrompt) else ("", "")

    def _put_down(self, outcome: Optional[TurnOutcome], *, in_loop: bool) -> None:
        """What became of the messages that the agent had, once its turn is over."""
        talk, self._talk = self._talk, Talk(self.messages)
        talk.ends()
        if outcome is None or self._stop_is_requested():
            talk.drop("it was stopped before an answer")
        elif outcome.nobody or (in_loop and not outcome.ok):
            talk.wait_again()
        elif not outcome.ok:
            talk.drop(plain_line(outcome.pause_reason) or "the turn failed")
        elif talk.unanswered:
            replies = replies_in(outcome.response_text)
            if not replies and not in_loop:  # a chat: all of it is the answer
                replies = {0: STORY_LINE_RE.sub("", outcome.response_text).strip()}
            said = plain_line(" ".join(talk.answer(replies)))
            if in_loop:
                self._emit(format_notice(f"{name_of(outcome.provider)} answered you: {said}" if said else f"{name_of(outcome.provider)} is done with your message", kind="ok", about="reply", color=supports_color(self.out)))

    def _choice_of_user(self, prompt: str) -> Dict[str, str]:
        """What `ask` needs to give a queued prompt to the agent, and in the role, that the user chose for it."""
        to, role = self._meant_for(prompt)
        choice = {"role": role} if role in SPECIALISTS else {}
        if to:
            quota = self.quotas().get(to)
            if quota is not None and quota.eligible:
                choice.update(forced_provider=to, forced_reason=f"the prompt is for {to}")
            else:
                why = plain_line(quota.reason) if quota is not None else "it is not one of the agents here"
                self._emit(format_notice(f"The prompt was for {name_of(to)}, which cannot take it now ({why}): another agent gets it", kind="warn", color=supports_color(self.out)))
        return choice

    @contextlib.contextmanager
    def _with_panel(self) -> Iterator[None]:
        """While Overseer works, the panel sees what it does, and what the user asks there is carried out."""
        self._panel_depth += 1
        if self._panel_depth > 1:  # a turn of the loop
            try:
                yield
            finally:
                self._panel_depth -= 1
            return
        done = threading.Event()

        def serve() -> None:
            while not done.wait(PANEL_POLL_SECONDS):
                requests: List[Dict[str, Any]] = []
                with contextlib.suppress(OSError):
                    requests = take_requests(self.repo_root)
                for request in requests:
                    with contextlib.suppress(Exception):  # the next request may be a /stop
                        self._serve_panel(request)
                with contextlib.suppress(Exception):
                    self._make_room()

        def after_reset() -> None:
            self._emit(format_notice("Codex had a free reset that was about to expire. It is used now, and the quota begins again", kind="ok", about="reset", color=supports_color(self.out)))
            if self._waiting:  # for somebody who can work
                self.handle_live_line("/resume")

        def places() -> List[Tuple[OverseerConfig, Dict[str, Dict[str, str]], Callable[[], None]]]:
            return [(self.config, {resets.PROVIDER: build_provider_env(resets.PROVIDER, self.config, base_env=self.base_env, home_dir=self.home_dir)}, after_reset)]

        self.live.start()
        if not self.hand and self.taken_over is None:  # the others may have some of them now
            self.messages.run_begins(self._talk.ids)
        self.live.tell(messages=True)
        reader = threading.Thread(target=serve, name="overseer-panel-requests", daemon=True)
        reader.start()
        if not self.hand:
            threading.Thread(target=resets.keep_looking, args=(places, done), name="overseer-resets", daemon=True).start()
        try:
            yield
        finally:
            done.set()
            reader.join(timeout=2.0)
            self._panel_depth -= 1
            if self.left is None:
                self.live.end()
            else:
                self.live.leave()
                if self._stop_requested or not self._renewing:  # which the user asked for when this run had made room already
                    with contextlib.suppress(OSError, ValueError):
                        send_request(self.repo_root, "stop" if self._stop_requested else "pause")

    def _serve_panel(self, request: Dict[str, Any]) -> None:
        """One request of the panel, in the way of the same command typed in the terminal."""
        kind, text = request["kind"], " ".join(request["text"].split()) if request["kind"] == "steer" else request["text"].strip()
        color = supports_color(self.out)
        if self._story_loop and self._story_loop.pass_on(request):
            return
        if kind in ("pause", "resume", "stop"):
            self.handle_live_line(f"/{kind}")
            self.live.tell(pausing=kind if kind != "resume" else "", renewing=self._renewing)
        elif kind == "renew":
            if self.may_renew and not (self._renewing or self._stop_is_requested()):
                self._renewing = True
                self.live.tell(renewing=True)
                self._emit(format_notice("A newer version takes over once the checks that run now are over", kind="info", about="wait", more="The agents work on meanwhile", color=color))
        elif kind == "always":
            self.handle_live_line(f"/always {text}")
        elif request["about"]:  # it is among the messages already
            # An agent that listens may have it by now, and not have read it yet
            said = next((m for m in self.messages.waiting(handed=True) if m.id == request["about"]), None)
            if said is not None:
                self._wake.set()
                if kind == "steer" and said.story not in self.messages.elsewhere() and self._steer(said, color=color):
                    pass
                elif not self._talk.takes(said):  # the agent that works now reads it, and Overseer tells when
                    self._emit(format_notice(f"Queued{f' for {name_of(said.to)}' if said.to else ''}, from the panel: {plain_line(said)}", kind="ok", color=color))
                self._redraw_spinner()
        elif kind == "steer" and text:
            self.handle_live_line(f"/steer {text}")
        elif kind == "prompt" and text:
            to = f" for {name_of(request['to'])}" if request["to"] else ""
            self.enqueue_prompt(text, to=request["to"], role=request["role"])
            self._emit(format_notice(f"Queued{to}, from the panel: {plain_line(text)}", kind="ok", color=color))
            self._redraw_spinner()

    def _make_room(self) -> None:
        """For the newer version that the user wants: as with a /pause, but only once no checks run, and those that build beside this run
        do not hear of it (see `StoryLoop.run`)."""
        if self._renewing and self._story_loop and self._story_loop.checks_run_out():
            with self._live_lock:
                self._pause_requested = self._pause_requested or self._renewing
            self._wake.set()

    @property
    def _asked(self) -> str:
        """Who has it end. One that builds beside a run ends with that, which the user may not have asked for."""
        return " with the run" if self.hand else " for the newer version" if self._renewing else ", as you asked"

    def _stop_is_requested(self) -> bool:
        with self._live_lock:
            return self._stop_requested

    def _clear_stop_and_pause(self) -> None:
        """/stop and /pause are about what is running when they are typed, not about what comes next."""
        with self._live_lock:
            self._stop_requested = self._pause_requested = self._renewing = False

    def _begin_turn(self) -> bool:
        """Opens the window in which /stop and /steer cancel the agent. Returns False when a /stop came
        before it: clearing the event without looking would lose that /stop."""
        with self._live_lock:
            if self._stop_requested:
                return False
            self._cancel_event.clear()
            self._turn_active = True
            return True

    def _end_turn(self) -> List[str]:
        """Closes that window and returns the steers typed in it. None is left behind, where it would
        restart some later turn."""
        with self._live_lock:
            self._turn_active = False
            steers = list(self._immediate_steer)
            self._immediate_steer.clear()
            return steers

    def _stages(self) -> List[str]:
        """What a step of the loop goes through. A turn on its own has none."""
        checks = self.checks_here
        by_pull = bool(self._story_loop and self._story_loop.by_pull)
        loop = self._story_loop
        in_copy, ci = bool(loop and loop.checks_in_copy and loop.copy_is_known), bool(loop and loop.by_pull and loop.ci_is_there)
        wanted = (("Write", True), ("Check", checks and not in_copy), ("Review", self.reviews_are_on()), ("Check", in_copy), ("Push", self.config.auto_push), ("CI", ci), ("Merge", by_pull))
        return [name for name, on in wanted if on] if self._always is not None else []

    @contextlib.contextmanager
    def _spinner(self, provider: str, message: str, *, stage: str = "", waits_since: Optional[float] = None) -> Iterator[ThinkingSpinner]:
        stages = self._stages() if stage else ()
        sp = ThinkingSpinner(
            self.out,
            provider,
            message,
            stages=stages,
            stage=stage if stages else "",
            input_preview_fn=self._current_input_preview,
            queued_count_fn=self.queued_prompt_count,
            waits_since=waits_since,
        )
        self._active_spinner = sp
        try:
            with sp:
                yield sp
        finally:
            self._active_spinner = None

    def _command_applies(self, name: str, argument: str, *, running: bool, color: bool) -> bool:
        """Says why a command line cannot run here, when it cannot."""
        command = COMMANDS.get(name)
        if command is None:
            problem, more = f"There is no command `{name}`, so nothing was sent", "/help lists the commands. A prompt cannot start with `/`"
        elif running and command.where == "prompt":
            problem, more = f"`{name}` works only at the prompt", "/stop or Ctrl+C ends this run and brings the prompt back"
        elif not running and command.where == "run":
            problem, more = f"`{name}` works only while an agent works, and none does now", ""
        elif argument and " " not in command.usage:
            # Most likely a prompt that happens to start with the name of a command, as in "/new feature".
            problem, more = f"`{name}` takes nothing after it, so nothing was done", "A prompt cannot start with `/`"
        else:
            return True
        self._emit(format_notice(problem, kind="warn", more=more, color=color))
        return False

    def _usage(self, name: str, *, color: bool) -> None:
        self._emit(format_notice(f"Usage: {COMMANDS[name].usage}", kind="warn", color=color))

    def _switch_command(self, argument: str, *, color: bool) -> None:
        target = argument.lower() or "auto"
        if target == "auto":
            self.session.set_pinned_provider("")
            self._emit(format_notice("The quota decides again who works", kind="ok", color=color))
        elif target in ADAPTER_REGISTRY:
            env = build_provider_env(target, self.config, base_env=self.base_env, home_dir=self.home_dir)
            plan = ended_plans(self.config, {target: env}, home_dir=self.home_dir, now=self._now()).get(target)
            if plan and plan.by_user:
                self._emit(format_notice(f"{name_of(target)} gets no turn: {plan.reason}", kind="warn", more="Bring it back there first", color=color))
                return
            if plan:
                renew_plan(target, plan.account)
            self.session.set_pinned_provider(target)
            self._emit(format_notice(f"{name_of(target)} gets the turns from now on, while it can", kind="ok", more="/switch auto lets the quota decide", color=color))
            if self.store.clear_failed_login(target):
                self._emit(format_notice("The next turn tries its login again", kind="info", color=color))
        else:
            self._usage("/switch", color=color)
            return

    def _steer(self, prompt: str, *, color: bool) -> bool:
        """Turns the agent that works now around with this. Returns False when none does."""
        with self._live_lock:
            steering = self._turn_active and not self._stop_requested
            if steering:
                self._immediate_steer.append(prompt)
                # Under the lock, or it could reach the turn after the one the steer was typed in.
                self._cancel_event.set()
        if steering:
            self._emit(format_notice("Turning the agent around now", kind="ok", color=color))
        return steering

    def _queue_command(self, argument: str, *, color: bool) -> None:
        items = self.messages.waiting()
        action, _, rest = argument.partition(" ")
        number, _, text = rest.strip().partition(" ")
        chosen = items[int(number) - 1 : int(number)] if number.isdecimal() and int(number) else []
        action, text = action.lower(), text.strip()
        try:
            if action == "clear" and not rest:
                for item in items:
                    self.messages.remove(item.id)
                self._emit(format_notice("Nothing is queued any more", kind="ok", color=color))
            elif action == "remove" and chosen and not text:
                self.messages.remove(chosen[0].id)
                self._emit(format_notice(f"Taken out of the queue: {plain_line(chosen[0])}", kind="ok", color=color))
            elif action == "edit" and chosen and text:
                self.messages.edit(chosen[0].id, text)
                self._emit(format_notice(f"Number {number} in the queue says now: {plain_line(text)}", kind="ok", color=color))
            elif action in ("remove", "edit") and number.isdecimal() and (text or action == "remove"):
                self._emit(format_notice(f"There is no number {number} in the queue", kind="warn", more="/queue shows them", color=color))
            elif action:
                self._usage("/queue", color=color)
            elif not items:
                self._emit(format_notice("Nothing is queued", kind="info", color=color))
            else:
                for idx, item in enumerate(items, 1):
                    self._emit(f"  {idx}  {f'{name_of(item.to)}: ' if item.to else ''}{item}")
        except MessageGone as exc:
            self._emit(format_notice(sentence(str(exc)), kind="warn", color=color))

    def _discard_queue_on_interrupt(self, *, color: bool) -> None:
        """What was typed for the work that Ctrl+C ended must not run later."""
        self._emit("\n" + interrupted_notice(len(self.drain_queued_prompts("the run was stopped")), color=color))

    def _show_decisions_url(self, *, color: bool) -> None:
        try:
            url = ensure_decisions_server(
                self.repo_root, decisions_dir=self.config.decisions_dir, port=self.config.decisions_port
            )
            self._emit(format_notice(f"Decisions in the browser: {url}", kind="info", color=color))
        except RuntimeError as exc:
            self._emit(format_notice(sentence(str(exc)), kind="warn", color=color))

    def _warn_unread_answers(self, *, color: bool) -> bool:
        warning = self.decisions.unread_warning()
        if warning:
            self._emit(format_notice(warning, kind="warn", color=color))
        return bool(warning)

    def _decisions_command(self, *, color: bool) -> bool:
        """Returns whether there was any decision to list."""
        unread = self._warn_unread_answers(color=color)
        open_items, answered = self.decisions.open_and_answered()
        open_items = unsettled(StoryBook(self.repo_root).read(), open_items)
        rows = self.told_decisions(open_items, answered, color=color)
        if not rows:
            if not unread:
                self._emit(format_notice("No decision waits for you", kind="ok", color=color))
            return False
        self._emit("\n".join(rows))
        return True

    def told_decisions(self, open_items: List[Dict[str, Any]], answered: List[Dict[str, Any]], *, shell: bool = False, color: bool) -> List[str]:
        """Those that wait, and those that an agent did not apply yet."""
        book = StoryBook(self.repo_root).read()
        rows = decision_rows([as_asked(book, item) for item in open_items], cols=self._cols(), shell=shell, color=color)
        for pair in answered:
            if ends_there(**pair) and is_heard(book, pair):
                continue
            option, note = (str(next((pair["answer"][k] for k in keys if pair["answer"].get(k)), "")) for keys in (("option", "opcao", "escolha"), ("note", "nota", "texto")))
            told = f"{option} ({note})" if option and note else option or note
            rows.append(format_notice(f"{plain_line(in_words(pair['item'])['title'])}: {plain_line(told)}", kind="ok", more="answered", color=color))
        return rows

    def _answer_command(self, argument: str, *, color: bool) -> None:
        parts = argument.split(maxsplit=2)
        if len(parts) < 2:
            self._usage("/answer", color=color)
            return
        try:
            entry = self.decisions.answer_typed(*parts)
            pass_on(self.decisions, parts[0])
            if entry.get("warning"):
                self._emit(format_notice(plain_line(entry["warning"]), kind="warn", color=color))
            self._emit(format_notice(f"Answered {entry['item_id']}: {plain_line(entry['option'] or entry['note'])}", kind="ok", color=color))
        except KeyError as exc:
            self._emit(format_notice(plain_line(exc), kind="error", color=color))

    def _typed_live(self, raw: str) -> None:
        self.presence.typed(time.time())
        self.handle_live_line(raw)

    def handle_live_line(self, raw: str) -> None:
        """Handles a user prompt or command typed while a turn or the loop is running."""
        text = raw.strip()
        if not text:
            return
        color = supports_color(self.out)
        self._emit(f"› {text}")
        name, argument = ("/steer", text[1:].strip()) if text.startswith("!") else parse_command(text)
        if name in ("", "/steer") and (argument if name else text) and self._story_loop and self._story_loop.pass_on({"kind": "steer", "text": argument} if name else {"kind": "prompt", "text": text}):
            return  # to the agent that works in a worktree of its own, which says what becomes of it
        if not name:
            pos = self.enqueue_prompt(text)
            if self._talk.takes(QueuedPrompt.of(text)):
                self._redraw_spinner()
                return
            self._emit(format_notice(f"Queued for the next step{f', number {pos}' if pos > 1 else ''}" if self._always is not None else f"Queued: it runs after this turn{f', number {pos}' if pos > 1 else ''}", kind="ok", color=color))
            self._redraw_spinner()
            return
        if not self._command_applies(name, argument, running=True, color=color):
            return

        if name == "/pause":
            with self._live_lock:
                self._pause_requested, self._renewing = True, False
            self._wake.set()
            self._emit(format_notice("Pausing after this step", kind="warn", about="wait", more="/resume goes on", color=color))
        elif name == "/resume":
            with self._live_lock:
                stopping = self._stop_requested
                self._pause_requested = stopping
                trying = self._try_now = self._waiting and not stopping
            if trying:  # maybe because the user logged in again
                for provider in self.store.failed_logins(self._now()):
                    self.store.clear_failed_login(provider)
            self._wake.set()
            if stopping:
                self._emit(format_notice("Already stopping: /stop cannot be taken back", kind="warn", color=color))
            elif trying:
                self._emit(format_notice("Trying again now", kind="ok", color=color))
            else:
                self._emit(format_notice("Going on, without a pause", kind="ok", color=color))
        elif name == "/stop":
            with self._live_lock:
                self._stop_requested = True
                self._pause_requested, self._renewing = True, False
                # It also stops what was typed before it and has not run yet; what is typed after it is new work.
                dropped = sum(1 for steer in self._immediate_steer if not self._id_of(steer))
                self._immediate_steer.clear()
                self._cancel_event.set()
            self._wake.set()
            dropped += len(self.drain_queued_prompts("the run was stopped"))
            self._emit(format_notice("Stopping now", kind="warn", color=color))
            if dropped:
                self._emit(format_notice(f"{plural(dropped, 'prompt')} from before /stop {'is' if dropped == 1 else 'are'} dropped", kind="warn", color=color))
        elif name == "/always":
            if argument.lower() not in ("", "on", "off"):
                self._usage("/always", color=color)
                return
            with self._live_lock:
                in_loop = self._always is not None
                if in_loop:
                    self._always = argument.lower() != "off"
            if not in_loop:
                self._emit(format_notice("This is a single turn and not the loop: nothing goes on after it", kind="warn", color=color))
                return
            self._wake.set()
            self.live.tell(always=self._always)
            self._emit(format_notice("The loop keeps going until the work is done or you stop it" if self._always else "The loop ends when this round does", kind="ok", color=color))
        elif name == "/steer":
            if not argument:
                self._usage("/steer", color=color)
                return
            if self._steer(argument, color=color):
                return
            self.enqueue_prompt(argument)
            self._emit(format_notice("No agent works right now, so it goes into the next step", kind="warn", color=color))
            self._redraw_spinner()
        elif name == "/help":
            self._emit(_help("A line without `/` is a message. Claude and Codex read it while they build, and anybody else in the next step. `!` before it turns the agent around now.", _usages("run", "both"), cols=self._cols()))
        elif name == "/status":
            with self._live_lock:
                paused = self._pause_requested
            waits = [plural(count, "queued prompt") for count in [self.queued_prompt_count()] if count]
            self._emit(format_notice(". ".join([self._live_status, *waits, *(["Pausing after this step"] if paused else [])]), kind="info", color=color))
        elif name == "/quotas":
            self._later(functools.partial(self._show_quotas, color=color), color=color)
        elif name == "/reset":
            self._later(functools.partial(self.reset_command, argument, color=color), color=color)
        elif name == "/recap":
            self._recap_command(argument, color=color)
        elif name == "/connections":
            self._later(functools.partial(self.connections_command, argument, running=True, color=color), color=color)
        elif name == "/decisions":
            if self._decisions_command(color=color):
                self._show_decisions_url(color=color)
        elif name == "/answer":
            self._answer_command(argument, color=color)
        elif name == "/stories":
            if argument.lower() in ("start", "nonstop"):
                self._emit(format_notice("A run is going on already", kind="warn", more="/always on keeps it going" if self._always is not None else "/stop ends it", color=color))
            else:
                self.stories_command(argument, running=True, color=color)
        elif name == "/switch":
            self._switch_command(argument, color=color)
        elif name == "/queue":
            self._queue_command(argument, color=color)

    def _save_recovery_patch(self, turn_num: int, reason: str) -> Optional[pathlib.Path]:
        status = self.git_status_short()
        if not status.strip():
            return None
        # One diff against HEAD (staged + unstaged, in an order `git apply` accepts), plus every
        # untracked file as an addition: new files are usually most of an interrupted turn.
        tracked = self._git_raw("diff", *PATCH_OPTIONS, "HEAD")
        others = os.fsdecode(self._git_raw("ls-files", "--others", "--exclude-standard", "-z"))
        untracked = b"".join(
            self._git_raw("diff", *PATCH_OPTIONS, "--no-index", "--", "/dev/null", name) for name in others.split("\0") if name
        )
        self.session.ensure_turns_dir()
        ts_label = time.strftime("%Y%m%d-%H%M%S", time.localtime(self._now()))
        patch_path = self.session.turns_dir / f"turn-{turn_num}-recovery-{ts_label}.patch"
        header = "\n".join(
            [
                f"# Recovery snapshot ({reason}) — restore with: git apply <this file>",
                f"# HEAD: {self.head_sha()}",
                *[f"#   {line}" for line in status.splitlines()],
                "",
                "",
            ]
        )
        atomic_write_bytes(patch_path, header.encode("utf-8") + tracked + untracked)
        return patch_path

    def _tell_left(self, provider: str, status: str, told: Dict[str, ProviderQuota], after: str, *, color: bool) -> None:
        """Why an agent does not go on with the turn, and who does."""
        name, quota, now, more = name_of(provider), told.get(provider), self._now(), ""
        if status == "PLAN_ENDED":
            said, more = f"The plan of {name} ended", f"/switch {provider} tries it again"
        elif status == "AUTH_ERROR":
            command = login_command(provider, self.config, quota.account, home_dir=self.home_dir) if quota is not None and quota.account else ""
            said, more = f"{name} is logged out", f"Log in with {f'`{command}`' if command else 'its own CLI'}: it comes back by itself"
        elif status != "RATE_LIMIT":
            said = f"{name} failed: {plain_line(status).rstrip('.')}"
        else:
            back = quota.back_at(now) if quota is not None else None
            said = f"{name} is at its limit{f' until {clock(back, now)}' if back else ''}"
        self._emit(format_notice(f"{said}. {name_of(after)} takes over" if after else said, kind="warn", more=more, color=color))

    def _broken(self) -> Set[str]:
        """The agents that go last for a while. It is no limit: when nobody else can work, one of them is tried again."""
        return {name for name, at in self._broke.items() if self._now() - at < BROKEN_SECONDS}

    def _late(self) -> Set[str]:
        """Those whose last review did not end in time, and those whose review of this story did not, whichever run that was in."""
        return self._slow | set(self._story.late() if self._story else ())

    def _too_slow_now(self, role: str, quotas: Dict[str, ProviderQuota], told: Dict[str, ProviderQuota], authors: Iterable[str]) -> Set[str]:
        """Who goes last because the turn is only to bring two stories together: that is little work, and the stories after it
        wait. An author that is slow goes last too, as long as somebody is left to review what another one writes in it."""
        if not (self._story and self._story.only_joins) or job_of(role) != "build":
            return set()
        slow, wrote = slower(quotas, "build"), set(authors)
        quick = {name for name, q in quotas.items() if q.eligible} - slow
        review = {name for name, q in load_team(self.repo_root).quotas_for("review", told).items() if q.eligible} - wrote
        return slow if any(review - {name} for name in quick) else slow - wrote

    def _pick_author(
        self, role: str, quotas: Dict[str, ProviderQuota], authors: List[str], *, tried: Iterable[str] = (), now: float
    ) -> RouteDecision:
        """Who reviews when nobody but the authors is left. The one that wrote last, which comes last in
        `authors`, reviews only when the others cannot either."""
        decision = select_provider(role, quotas, exclude={*tried, authors[-1]}, now=now)
        return decision if decision.provider else select_provider(role, quotas, exclude=tried, now=now)

    def _pick_provider(
        self,
        *,
        role: str,
        quotas: Dict[str, ProviderQuota],
        excluded: Set[str],
        pinned: str,
        preferred: Iterable[str],
        now: float,
        slow: AbstractSet[str] = frozenset(),
    ) -> Tuple[Optional[str], str]:
        profile = get_specialist(role)
        # An excluded one needs no notice: its failure, or its part in the work under review, was already told.
        if pinned and pinned not in excluded:
            q = quotas.get(pinned)
            vision_ok = (not profile.requires_vision) or (pinned in VISION_CAPABLE_PROVIDERS)
            if q is not None and q.eligible and vision_ok:
                return pinned, f"pinned by user ({pinned})"
            if q is None:
                why = "it is not one of the agents here"
            elif not q.eligible:
                why = q.reason
            else:
                why = "this turn needs to look at pictures, and it cannot"
            self._emit(format_notice(f"You pinned {name_of(pinned)}, but it cannot take this turn: {plain_line(why)}", kind="warn", color=supports_color(self.out)))
        broken, others = self._broken(), self.others()
        full = {name for name, writes in others.items() if writes >= WRITES_AT_ONCE} if job_of(role) == "build" else set()
        first = {name: quotas[name] for name in preferred if name in quotas and name not in broken | slow | full}
        if first:
            decision = select_provider(role, first, exclude=excluded, now=now)
            if decision.provider:
                return decision.provider, f"author of the work that waits for approval, {decision.reason}"
        for last in ({*others} | broken | slow, full | broken | slow, broken | slow, broken, set()):  # one agent can work in more places, when nobody else can
            decision = select_provider(role, quotas, exclude={*excluded, *last}, now=now)
            if decision.provider:
                break
        return decision.provider, decision.reason

    def ask(
        self,
        user_message: str,
        *,
        role: str = "",
        forced_provider: str = "",
        forced_reason: str = "",
        autonomous_step: Optional[int] = None,
        record_user_turn: bool = True,
        exclude_providers: Iterable[str] = (),
        prefer_providers: Iterable[str] = (),
        gate_turn: str = "",
        given: Sequence[str] = (),
    ) -> TurnOutcome:
        """Runs one turn, for the messages of the user in `given` if there are any. The rest is as in `_ask`."""
        in_loop = autonomous_step is not None or bool(gate_turn)
        self._talk = Talk(
            self.messages, map(self._id_of, given or [user_message]), comments=self._story.comments if self._story else None,
            tell=lambda text, about: self._emit(format_notice(plain_line(text), kind="ok", about=about, color=supports_color(self.out))),
            remember=lambda text: self.session.append_turn(role="user", content=text, head_sha=self.head_sha(), story=self._story_number),
        )
        outcome: Optional[TurnOutcome] = None
        try:
            outcome = self._ask(
                user_message, role=role, forced_provider=forced_provider, forced_reason=forced_reason, autonomous_step=autonomous_step, record_user_turn=record_user_turn,
                exclude_providers=exclude_providers, prefer_providers=prefer_providers, gate_turn=gate_turn,
            )
            return outcome
        finally:
            self._put_down(outcome, in_loop=in_loop)

    def _ask(
        self,
        user_message: str,
        *,
        role: str,
        forced_provider: str,
        forced_reason: str,
        autonomous_step: Optional[int],
        record_user_turn: bool,
        exclude_providers: Iterable[str],
        prefer_providers: Iterable[str],
        gate_turn: str,
    ) -> TurnOutcome:
        """Runs one turn. `exclude_providers` are used only when nobody else is left: the
        cross-review passes the authors here, the one that wrote last at the end.
        `prefer_providers` go before the others while they have quota, but not before the user's pin.
        `gate_turn` is "review", "mediate" or "fix" for the turns of the loop's gate, which are not a chat."""
        self.left_uncommitted = []
        if self._live_input is None:
            # Called on its own. The loop and the REPL clear these themselves, once for all their turns.
            self._clear_stop_and_pause()
        self._ensure_state_dir_ignored()
        pf = self.preflight()
        if not pf.ok:
            reasons = "; ".join(c.detail for c in pf.checks if c.fatal and not c.ok)
            return TurnOutcome(ok=False, provider="", response_text="", status="PAUSED", pause_reason=f"Overseer cannot run here: {reasons}")

        adapters = self._custom_adapters or make_adapters(
            self.repo_root, pf.provider_env, agent_files=self.config.agent_files, binaries=pf.provider_binary
        )
        color = supports_color(self.out)

        with self.store.acquire_lock(), self._with_panel():
            self._warn_of_tracked_state(color=color)
            self._warn_of_missing_agent_files(pf, color=color)
            self._finish_open_turn(color=color)
            self.session.prune_turns_dir()
            sess_data = self.session.load()
            pinned = str(sess_data.get("pinned_provider", ""))
            pinned_role = str(sess_data.get("pinned_role", ""))
            effective_role = role or pinned_role or infer_role_from_instruction(
                user_message, autonomous=(autonomous_step is not None)
            )
            profile = get_specialist(effective_role)
            if profile.requires_vision and not (role or pinned_role) and not any(pf.provider_ok(name) for name in VISION_CAPABLE_PROVIDERS):
                # A guess from one word, and nobody here can take that role.
                effective_role, profile = "chat", get_specialist("chat")
            recent_before = self._what_was_said(gate_turn)

            if record_user_turn:
                said = [m["text"] for m in self.messages.all() if m["id"] in self._talk.ids]  # without how to answer, which is for this turn alone
                turn_num = self.session.append_turn(role="user", content="\n\n".join(said) or user_message, head_sha=self.head_sha(), story=self._story_number, goal=self._story is not None and not said)
            else:
                turn_num = int(sess_data.get("turn_count", 0)) + 1

            authors = [p for p in exclude_providers if p]
            tried: Set[str] = set()
            switched_from = switch_reason = ""
            left = ""  # why the agent before this one could not go on, until the user hears of it
            last_patch: Optional[pathlib.Path] = None
            read_only_writes: List[str] = []
            active_message = user_message
            applied_steers: List[str] = []
            told_read_only = bool(role or pinned_role) or autonomous_step is not None  # or it is no guess
            max_attempts = len(adapters) + 4
            failovers = 0
            steer_restarts = 0

            def interrupted(provider: str, reason: str) -> TurnOutcome:
                return TurnOutcome(
                    ok=True,
                    provider=provider,
                    response_text="",
                    status="PAUSED",
                    switched_from=switched_from,
                    pause_reason=reason,
                    recovery_patch=last_patch,
                    read_only_writes=read_only_writes,
                )

            def with_steers() -> str:
                """The task with all that the user said since: a review turn has no conversation memory to find it in."""
                return (
                    "Live mid-turn steer from the user (highest priority — pivot immediately, keeping any useful work already on disk):\n"
                    + "\n".join(applied_steers)
                    + f"\n\n{HOW_TO_REPLY if self._talk.unanswered else ''}Previous task context: {user_message}"
                )

            while failovers < max_attempts:
                if self._stop_is_requested():
                    return interrupted("", f"stopped{self._asked}")
                told = self.quotas(pf)
                quotas = load_team(self.repo_root).quotas_for(effective_role, told)
                blind = self._blind(effective_role, quotas) if gate_turn == "review" else set()
                if forced_provider in quotas and quotas[forced_provider].status == "unpaid" and forced_provider not in tried:
                    tried.add(forced_provider)
                    self._emit(format_notice(f"{name_of(forced_provider)} cannot take this: {quotas[forced_provider].reason}", kind="warn", color=color))
                if forced_provider and forced_provider not in tried:
                    prov, reason = forced_provider, forced_reason or f"forced provider ({forced_provider})"
                else:
                    late = self._late() if gate_turn == "review" else set()
                    pick = functools.partial(
                        self._pick_provider,
                        role=effective_role,
                        quotas=quotas,
                        pinned=pinned,
                        preferred=prefer_providers,
                        now=self._now(),
                        slow=blind or self._too_slow_now(effective_role, quotas, told, prefer_providers),
                    )
                    prov, reason = pick(excluded=tried | late | set(authors))
                    if authors and not prov:
                        decision = self._pick_author(effective_role, quotas, authors, tried=tried | late, now=self._now())
                        prov, reason = decision.provider, decision.reason
                    if late and not prov:
                        prov, reason = pick(excluded=tried | set(authors))
                if left:
                    self._tell_left(switched_from, left, told, prov if prov in adapters else "", color=color)
                    left = ""
                if not prov or prov not in adapters:
                    return TurnOutcome(
                        ok=False,
                        provider="",
                        response_text="",
                        status="PAUSED",
                        switched_from=switched_from,
                        pause_reason=reason or "no agent can take the turn",
                        recovery_patch=last_patch,
                        nobody=True,
                    )


                # Before the prompt tells which ones are answered: the agent may erase what comes after that.
                decisions = self.decisions.snapshot()
                guide = find_guide(self.config)
                state_excerpt = read_state_excerpt(self.repo_root, guide.path)
                if gate_turn == "review":
                    prompt_text = build_review_prompt(
                        project_name=self.config.project_name,
                        provider=prov,
                        head_sha=self.head_sha(),
                        request=active_message,
                        state_excerpt=state_excerpt,
                        seconds=min(self.config.provider_timeout_seconds, self.config.review_timeout_seconds),
                    )
                else:
                    decisions_excerpt = self.decisions.summary_for_prompt(self._story.settles(), self._story.is_kept) if self._story else self.decisions.summary_for_prompt(() if gate_turn == "plan" else None)
                    if decisions_excerpt:
                        self._warn_unread_answers(color=color)
                    commented = to_answer(self._talk.comments()) if self._story and profile.write_access else []
                    in_step = autonomous_step is not None
                    prompt_text = build_prompt(
                        project_name=self.config.project_name,
                        user_message=active_message if in_step or not commented else "\n".join([active_message, "", *commented]),
                        provider=prov,
                        recent_turns=recent_before,
                        head_sha=self.head_sha(),
                        git_status_short=self.git_status_short(),
                        state_excerpt=state_excerpt,
                        guide_path=guide.path,
                        decisions_excerpt=decisions_excerpt,
                        switched_from=switched_from,
                        switch_reason=switch_reason,
                        recovery_patch_path=last_patch,
                        autonomous_step=autonomous_step,
                        in_loop=gate_turn in ("fix", "plan", "mediate"),
                        read_only=not profile.write_access,
                        auto_commit=self.config.auto_commit,
                        auto_push=self.config.auto_push,
                        decisions_file=self._decisions_file(),
                        nonstop=bool(self._always) and self._story is None,
                        waits_for=self._waits_for if autonomous_step == 1 else "",
                        story_rules=[*self._story.rules(), *commented] if self._story and in_step else (),
                    )
                self.session.ensure_turns_dir()
                prompt_path = self.session.turns_dir / f"turn-{turn_num}-{prov}-prompt.md"
                out_path = self.session.turns_dir / f"turn-{turn_num}-{prov}-out.md"
                log_path = pathlib.Path(f"{out_path}.log")
                atomic_write_text(prompt_path, prompt_text)
                # Turn numbers repeat (after /new, a crash or a steer): the activity watcher would skip
                # as much of the new log as the old one was long.
                with contextlib.suppress(OSError):
                    log_path.unlink()

                adapters[prov].tuning = load_tuning(self.repo_root).get(prov, {})
                adapters[prov].without = left_out(prov, self.config, adapters[prov].env, load_team(self.repo_root).without.get(prov, ()))
                model_and_effort = adapters[prov].profile_for(profile.role).describe_for(prov)
                does = doing(prov, profile.role, gate=gate_turn, authors=authors)
                job = "review" if job_of(profile.role) == "review" else "build"
                because = "nobody else can right now" if prov in authors else why_words(reason) if prov != self._last_of.get(job) else ""
                self._emit(format_headline(prov, does, more=" · ".join(filter(None, (effort_of(model_and_effort), because))), kind="warn" if prov in authors else "info", color=color))
                if prov in blind:
                    self._emit(format_notice(f"{name_of(prov)} cannot look at the pictures of this work: {model_and_effort.partition('/')[0]} takes only text. Nobody else can review it now", kind="warn", more="Another model for it is on its page in the panel", color=color))
                self._last_of[job] = prov  # one that goes on with the same job needs no reason again
                self._live_status = f"{name_of(prov)} {does}"
                self._working = {prov: "answering" if profile.role == "chat" else "reviewing" if job_of(profile.role) == "review" else "building"}

                if not (told_read_only or profile.write_access):
                    told_read_only = True
                    self._emit(format_notice(f"This turn is read-only: its role, {profile.role}, was guessed from your text", kind="info", more="To let it edit, /steer it, or pin another role with /role before you ask", color=color))
                tree = self._tree_snapshot()
                nested = self._nested_repositories() if profile.write_access else set()
                turn = self._new_turn([*self._uncommitted_authors(tree), prov], tree=tree, writes=profile.write_access)
                if not self._begin_turn():
                    return interrupted(prov, f"stopped{self._asked}")
                # With the turn before this one still to be read, nobody can tell what each of them took.
                before = told[prov].windows() if self._unmeasured.pop(prov, None) is None and prov in told else {}
                open_before = set(map(_question_digest, self.decisions.load_items()))
                began = self._now()
                try:
                    self.store.set_open_turn(turn)
                    self.live.tell(
                        phase="turn",
                        provider=prov,
                        role=profile.role,
                        detail=model_and_effort,
                        gate=gate_turn,
                        authors=authors,
                        turn=turn_num,
                        log=self.session.log_name(log_path),
                        why=reason,
                        listens=adapters[prov].listens,
                        asked=sorted(open_before),
                        **({"step": autonomous_step} if autonomous_step is not None else {}),
                        **({} if self._panel_depth > 1 else {"goal": user_message[:2000], "loop": False}),
                    )
                    adapters[prov].hooks = self._talk.begins(
                        {"provider": prov, "role": profile.role, "log": self.session.log_name(log_path), "story": self._story.number if self._story else 0}, listens=adapters[prov].listens, writes=profile.write_access
                    )
                    with contextlib.suppress(OSError):  # only for the panel
                        atomic_write_json(
                            out_path.with_suffix(".turn.json"),
                            {"role": profile.role, "detail": model_and_effort, "gate": gate_turn, "authors": authors, "step": autonomous_step, "story": self._story.title if self._story else "", "own_second": self.own_second, "at": time.time()},
                        )
                    with self._spinner(prov, "Thinking", stage="Review" if gate_turn in ("review", "mediate") else "" if gate_turn == "plan" else "Write") as sp:
                        adapters[prov].started = functools.partial(self._note_agent, turn)  # type: ignore[method-assign]
                        adapters[prov].used = functools.partial(self._note_usage, account_of(prov, self.config, pf.provider_env.get(prov, {}), self.home_dir))  # type: ignore[method-assign]
                        with LogActivityWatcher(log_path, prov, sp, color=color):
                            try:
                                # An earlier answer under this name must not pass for this one, and an
                                # adapter with its own `run` may not remove it.
                                out_path.unlink(missing_ok=True)
                                result: ProviderResult = adapters[prov].run(
                                    role=effective_role,
                                    prompt_path=prompt_path,
                                    out_path=out_path,
                                    timeout=min(self.config.provider_timeout_seconds, self.config.review_timeout_seconds if gate_turn in ("review", "mediate") else sys.maxsize),
                                    cancel_event=self._cancel_event,
                                )
                            except (OSError, ValueError) as exc:
                                # The CLI is missing or not executable, or the prompt does not fit in
                                # its arguments (too long, or with a NUL, which is a ValueError).
                                result = ProviderResult(
                                    prov, effective_role, "CRASH", -1, out_path, log_path, reason=f"the agent could not run: {exc}"
                                )
                finally:
                    with signals_held():
                        steers = self._end_turn()
                        self._talk.ends()
                        self._working = {}
                        self.live.tell(phase="between", provider=prov)
                        self._restore_own_files(decisions, color=color)
                        # Also on Ctrl-C: what an interrupted agent left on disk is still the agent's.
                        strayed = self._track_turn(turn)
                if strayed:
                    read_only_writes.extend(p for p in strayed if p not in read_only_writes)
                    self._emit(format_notice(f"Files changed while {name_of(prov)} was only to read ({profile.role}): {_name_paths(strayed)}", kind="warn", more="They stay as they are, out of the commits", color=color))
                made = sorted(self._nested_repositories() - nested) if profile.write_access else []
                if made:
                    self._emit(format_notice(f"The turn left a Git repository of its own inside this one: {_name_paths(made)}", kind="warn", more="It stays out of the commits, and nobody reviews it", color=color))
                set_terminal_title(f"Overseer · {name_of(prov)}", self.out)
                asked_only = profile.write_access and not turn["changed"] and set(map(_question_digest, self.decisions.load_items())) <= open_before and self._stopped_for_user(result, out_path)
                if (profile.write_access or profile.requires_cross_review) and result.status not in UNMEASURED_ENDS and not asked_only:
                    ended = self._now()
                    if prov in told and told[prov].account:
                        costs.ended(told[prov].measured_as, job_of(profile.role), ended, began=began)
                    if before:
                        self._unmeasured[prov] = costs.Turn(job_of(profile.role), before, began, ended)
                        self.quotas(pf)

                heard, self._talk.added = self._talk.added, []
                applied_steers += [f"- {one}" for one in heard]
                if result.status == "STEERED":
                    if self._stop_is_requested():
                        return interrupted(prov, f"stopped{self._asked}")
                    if steers and steer_restarts < MAX_STEER_RESTARTS:
                        steer_restarts += 1
                        steer_text = "\n".join(f"- {s}" for s in steers)
                        self._talk.add(map(self._id_of, steers))
                        applied_steers.append(steer_text)
                        if not (role or pinned_role) and autonomous_step is None:
                            # What the agent may do was a guess from the first prompt: the newest word counts.
                            for steer in steers:
                                effective_role = role_after_steer(effective_role, steer)
                            profile = get_specialist(effective_role)
                        last_patch = self._save_recovery_patch(turn_num, "live user steer")
                        self.session.append_turn(role="user", content=steer_text, head_sha=self.head_sha(), story=self._story_number)
                        recent_before = self._what_was_said(gate_turn)
                        active_message = with_steers()
                        self._emit(format_notice("The turn begins again with what you said", kind="ok", color=color))
                        continue
                if steers:
                    for steer in steers:  # one that came from the panel is among those that wait already
                        if not self._id_of(steer):
                            self.enqueue_prompt(steer)
                    self._emit(format_notice("The turn ended before that could change it, so it goes into the next step", kind="warn", color=color))
                if result.status == "STEERED":
                    return interrupted(prov, f"{name_of(prov)} was interrupted before it finished")

                if result.status not in ("CRASH", "TIMEOUT", "PLAN_ENDED"):  # these say nothing of the login
                    login_answered(prov, account_of(prov, self.config, pf.provider_env.get(prov, {}), self.home_dir), result.status != "AUTH_ERROR", now=self._now())
                if result.status in ("RATE_LIMIT", "AUTH_ERROR", "PLAN_ENDED"):
                    login = result.status != "RATE_LIMIT"
                    if result.status == "PLAN_ENDED":
                        with contextlib.suppress(OSError):  # then it is tried again after the cooldown, as a login is
                            end_plan(prov, account_of(prov, self.config, pf.provider_env.get(prov, {}), self.home_dir), by_user=False, now=self._now())
                    cooldown = result.retry_after_seconds or (UNTOLD_PAUSE_SECONDS if prov in quotas and quotas[prov].untold else self.config.rate_limit_cooldown_seconds)
                    if login:
                        cooldown = min(cooldown, LOGIN_COOLDOWN_SECONDS)
                    self.store.set_cooldown(prov, self._now() + cooldown, login=login)
                    last_patch = self._save_recovery_patch(turn_num, f"failover {prov} ({result.status})")
                    tried.add(prov)
                    failovers += 1
                    switched_from = prov
                    switch_reason = result.reason
                    left = result.status
                    active_message = with_steers() if applied_steers else active_message
                    continue

                response_text = out_path.read_text(encoding="utf-8", errors="ignore").strip() if out_path.is_file() else ""
                if result.status not in ("CRASH", "TIMEOUT"):
                    self._broke.pop(prov, None)
                    self._slow.discard(prov)
                else:
                    last_patch = self._save_recovery_patch(turn_num, f"error {prov} ({result.status})")
                    self._broke[prov] = self._now()
                    slow = result.status == "TIMEOUT" and gate_turn == "review"
                    if slow:
                        self._slow.add(prov)
                        if self._story:
                            self._story.was_late(prov)
                    others = {*tried, *authors, *self._broken()}  # and never one that wrote what it would review
                    quotas = load_team(self.repo_root).quotas_for(effective_role, self.quotas(pf))
                    after = select_provider(effective_role, quotas, exclude={*others, *(self._late() if gate_turn == "review" else ())}, now=self._now()).provider
                    if slow and authors and not after:  # it would take as long again
                        after = self._pick_author(effective_role, quotas, authors, tried={*tried, *self._broken()}, now=self._now()).provider
                    after = after or select_provider(effective_role, quotas, exclude=others, now=self._now()).provider
                    if (gate_turn or autonomous_step is not None) and after:
                        tried.add(prov)
                        failovers += 1
                        switched_from, switch_reason, left = prov, result.reason, result.reason or "it gave no answer"
                        active_message = with_steers() if applied_steers else active_message
                        continue
                    return TurnOutcome(
                        ok=False,
                        provider=prov,
                        response_text=response_text,
                        status="ERROR",
                        switched_from=switched_from,
                        pause_reason=f"{name_of(prov)}: {result.reason}",
                        recovery_patch=last_patch,
                    )

                signal, detail = parse_control_signal(response_text)
                done = self._did.setdefault(prov, {"built": 0, "reviewed": 0, "planned": 0})
                job = "planned" if profile.role == "plan" else "reviewed" if job_of(profile.role) == "review" else "built"
                done[job] += 1
                if response_text:
                    self.session.append_turn(
                        role="assistant",
                        content=response_text,
                        provider=prov,
                        head_sha=self.head_sha(),
                        provider_session_id=result.session_id,
                        story=self._story_number,
                    )
                if self._story and gate_turn != "mediate":  # that one is no review, and is read by who asked for it
                    self._story.heard(response_text, prov, review=job == "reviewed")
                blocked = result.status in ("BLOCKED", "NEEDS_CONTEXT")
                if signal == "PAUSE_FOR_USER" or blocked:
                    question = detail if signal == "PAUSE_FOR_USER" else ""
                    status_reason = f"{name_of(prov)}: {result.reason}" if blocked and result.reason else f"{name_of(prov)} answered {result.status}"
                    return TurnOutcome(
                        ok=True,
                        provider=prov,
                        response_text=response_text,
                        status="PAUSED",
                        switched_from=switched_from,
                        pause_reason=question or status_reason,
                        control_signal=signal or "PAUSE_FOR_USER",
                        recovery_patch=last_patch,
                        read_only_writes=read_only_writes,
                        steers=applied_steers,
                    )
                return TurnOutcome(
                    ok=True,
                    provider=prov,
                    response_text=response_text,
                    status="DONE",
                    switched_from=switched_from,
                    control_signal=signal,
                    recovery_patch=last_patch,
                    read_only_writes=read_only_writes,
                    steers=applied_steers,
                )

            return TurnOutcome(
                ok=False,
                provider="",
                response_text="",
                status="PAUSED",
                switched_from=switched_from,
                pause_reason="every agent is at its limit, or failed",
                recovery_patch=last_patch,
                nobody=True,
            )

    def _wait_for_own_second(self) -> None:
        """Two commits of the same author and second look like one that was made anew (see `Mark`). So those that commit next to each
        other each have a second of their own."""
        while self.own_second and (time.time() % SECONDS_FOR_ALL) // 0.5 != 2 * (self.own_second % SECONDS_FOR_ALL):
            time.sleep(0.02)

    def _has_commit_hook(self) -> bool:
        folder = self.repo_root / self._git("rev-parse", "--git-path", "hooks")[1]
        return any(os.access(folder / name, os.X_OK) for name in ("pre-commit", "prepare-commit-msg", "commit-msg"))

    def _fix_to_commit(self, message: str) -> str:
        """What an agent is asked when a hook did not let the commit with this message through, or when it has a key or a password."""
        said = (self.refused or "").strip()
        if self._keys:
            return (
                f"Your work was not committed, because it has what looks like a key or a password:\n{said}\n"
                "Take it out of the files, and have the program read it from its environment or from a file that Git ignores. In a test or an example, write something that nobody can take for a real one, "
                "or have the test make one while it runs. Do not split or encode it to get it through. Do not repeat its value, neither in your answer nor in another file. "
                "Leave edits in the working tree (do NOT run git commit/push). "
                f"When it has to be there because it is public, leave it as it is and say so: whether it may stay is up to the user. Return with `Suggested commit: <message>`{f', such as `{message}`' if message else ''}."
            )
        return (
            "A hook of this repository did not let `git commit` through. " + (f"It said:\n```\n{said[-4000:]}\n```\n" if said else "It said nothing, so read the hook. ")
            + "Fix the root cause, not the hook, and leave edits in the working tree (do NOT run git commit/push). Your work is still there, not committed. "
            + (f"The message was `{message}`. Return with `Suggested commit: <message>`: the same one, unless the hook did not accept it." if message else "Return with `Suggested commit: <message>`.")
        )

    def take_apart(self, sha: str) -> None:
        """The commit that put work aside past the hooks is none any more: its changes are in the working tree, and the next commit
        has them, with the hooks."""
        if self.head_sha() != sha:
            return
        paths, authors = sorted(self._changed_paths(f"{sha}^", sha) or ()), self._unapproved_authors()
        if self._git("reset", "--quiet", "--mixed", f"{sha}^")[0] == 0:
            status = self._tree_status() or {}
            self.store.set_agent_paths(paths, self.head_sha(), self._signatures({path: status[path] for path in paths if path in status}))
            self.store.set_unapproved_authors(authors)

    def _commit_tree(self, response_text: str, step: int, *, color: bool, past_hooks: bool = False, goes_back: bool = False) -> Optional[str]:
        """Commits the paths the agents changed and nothing else: whatever else is uncommitted, staged
        or not, stays as it is. Returns HEAD, "" when auto-commit is off, or None when the commit failed, or
        one has files of the user: nothing may be reviewed or pushed then, and the caller has to pause. When a hook did not let it
        through, or when the commit would have a key or a password, `refused` has what was said, and with `goes_back` an agent gets
        that instead of the user. What is put aside `past_hooks` is not looked through: it stays here, and is taken apart later."""
        self.refused, self._keys = None, []
        if self._took_user_files:
            return None
        if not self.config.auto_commit:
            return ""
        self._ensure_state_dir_ignored()
        self._finish_open_turn(color=color)
        self._wait_for_own_second()

        def failed(what: str, detail: str) -> None:
            self._emit(format_notice(f"{what} failed: {detail}", kind="error", color=color))
            self._emit(format_notice("The run stops here. What the step changed stays in the working tree, for the next commit", kind="warn", color=color))
            self._trouble = plain_line(f"{what} failed: {detail}")  # that is what somebody has to see to

        status = self._tree_status()
        if status is None:
            failed("git commit", "git status does not work in this repository")
            return None
        paths = self._dirty_agent_paths(status)
        if not paths:
            return self.head_sha()
        # One line without control characters: git takes it as an argument, which cannot carry a NUL.
        msg = plain_line(extract_suggested_commit(response_text)) or f"chore(overseer): autonomous step {step}"
        before = self._signatures(status)
        of_the_user = self._user_edits(before)
        edits = of_the_user.intersection(paths) - self._exchanged_paths()
        if edits:
            self._pause_on_user_edits(edits, before, color=color)
            return None
        authors, base = self._uncommitted_authors(status), self.head_sha()
        verified = self.store.get_verify_signatures()
        # `commit --only` reads tracked paths straight from the working tree, but it needs git to know
        # the new ones, and `add` refuses a deletion that is already staged: so only the new ones.
        untracked = [path for path in paths if status[path] == "??"]
        if untracked:
            added = self._git_on_paths(untracked, "add", "-A")
            if added.returncode != 0:
                failed("git add", added.stderr.decode("utf-8", "replace").strip())
                return None
        # The turn began with the same check, but an agent may have changed the configuration since.
        problem = self._identity_problem()
        if problem:
            failed("git commit", problem)
            return None
        keys = [] if past_hooks else self._keys_in_files(paths)
        if keys is None:
            failed("git diff", "it does not show what the commit would have, and that is looked through for keys and passwords")
            return None
        if keys:
            self.refused, self._keys = "\n".join(f"- {key}" for key in keys[:20]), keys
            if goes_back:
                self._emit(format_notice(f"Not committed: {in_short(keys)}. It goes back to an agent", kind="warn", about="back", color=color))
            else:
                failed("git commit", f"{in_short(keys)}. {NO_SECRET}")
            return None
        left_index = [path for path in paths if status[path] == "D?"]
        dropped = self._only_left_the_index(left_index, set(paths))
        kept = [path for path in left_index if path not in dropped]
        unlisted = [path for path in paths if "D" in status[path] and (status[path] != "D?" or path in dropped)]
        # Found on disk although it is deleted: one that only left the index, one seen through a link that took
        # the place of its directory, or the old name of a rename where the file system ignores case.
        if not any(os.path.lexists(self.repo_root / path) for path in unlisted):
            unlisted = []
        turn = self._new_turn(authors)
        self.store.set_open_turn(turn)
        try:
            if unlisted:
                commit = self._commit_unlisted(unlisted, [path for path in paths if path not in unlisted], msg)
            else:
                commit = self._git_on_paths(paths, "commit", "--only", *(["--no-verify"] if past_hooks else []), "-m", msg)
        finally:
            with signals_held():
                # Also on Ctrl-C: the commit may be made already, and only a hook running.
                self._track_turn(turn)
        if commit.returncode != 0:
            dry_run = None if unlisted else self._git_on_paths(paths, "commit", "--only", "--dry-run")
            if dry_run and dry_run.returncode == 1 and not dry_run.stderr.strip():
                # Nothing to commit: these paths differ from HEAD in the index only.
                self.store.set_agent_paths([], self.head_sha())
                return self.head_sha()
            # What a hook did to the files before it refused them is no edit of the user.
            now = self._signatures({path: status[path] for path in paths})
            self.store.set_agent_paths(paths, base, {**self.store.get_agent_signatures(), **now})
            detail = (commit.stderr.strip() or commit.stdout.strip()).decode("utf-8", "replace")
            if commit.returncode == 1 and self._has_commit_hook():  # what git itself has to say comes with another code
                self.refused = "\n".join(filter(None, (part.strip().decode("utf-8", "replace") for part in (commit.stdout, commit.stderr))))
            if self.refused is not None and goes_back:
                self._emit(format_notice(f"A hook of the repository did not let the commit through{f': {detail}' if detail else ''}. It goes back to an agent", kind="warn", about="back", color=color))
            else:
                failed("git commit", detail)
            return None
        sha = self.head_sha()
        # A pre-commit hook adds files, rewritten or new ones, to the temporary index of the commit; without
        # this the real one would keep what it had, staged as a reversal of the commit.
        added = (self._changed_paths(base, sha) or set()).difference(paths)
        self._git_on_paths([*paths, *(p for p in added if status.get(p, " ")[0] in " ?")], "reset", "-q")
        self.store.set_agent_paths([], sha)
        self.store.set_verify_signatures({path: signature for path, signature in verified.items() if path not in paths})
        self._note_side_effects(before, of_the_user)
        self._emit(format_notice(f"Committed {sha[:7]}", kind="ok", about="commit", more=msg, color=color))
        if not verified.keys().isdisjoint(paths):
            self._emit(format_notice(f"This commit may also have what changed while the checks or a hook ran, by them or by you, in files the agents changed too: {_name_paths(sorted(verified.keys() & set(paths)))}", kind="warn", color=color))
        if dropped:
            self._emit(format_notice(f"This commit takes files out of the repository that stay on disk, where Git does not ignore them: {_name_paths(dropped)}", kind="warn", color=color))
        if kept:
            self._emit(format_notice(f"Still in the repository, although the step took them out of the index: {_name_paths(kept)}. Their content changed, or the commit adds it under another name too: they may have been moved, and put back", kind="warn", more="To take them out, run `git rm --cached` and commit", color=color))
        self._tell_taken("a hook", added.intersection(self._user_paths or ()))
        return None if self._took_user_files else sha

    def _only_left_the_index(self, paths: List[str], step: Set[str]) -> List[str]:
        """Which of these files, on disk and staged for deletion, the commit of the paths of a step has to take
        out of the repository. Not one with other content than before, nor one that the step adds under
        another name: that may have been moved, and somebody put a file in its old place. The index is the same
        when a third file with that content was moved, so in doubt the file stays."""
        if not paths:
            return []
        fields = os.fsdecode(self._git_raw("diff-index", "--cached", "--diff-filter=A", "--no-renames", "-z", "HEAD")).split("\0")
        moved = collections.Counter(entry.split()[3] for entry, path in zip(fields[::2], fields[1::2]) if path in step)
        dropped = []
        for path in paths:
            full = self.repo_root / path
            if full.is_symlink():
                blob = self._git_bytes("hash-object", "--stdin", stdin=os.fsencode(os.readlink(full))).stdout
            else:
                blob = self._git_raw("hash-object", "--", path)
            if blob != self._git_raw("rev-parse", f"HEAD:{path}"):
                continue
            content = blob.decode().strip()
            if moved[content] and full.lstat().st_size:  # any two empty files are the same
                moved[content] -= 1  # each new name is that of one file
            else:
                dropped.append(path)
        return dropped

    def _commit_unlisted(self, unlisted: List[str], others: List[str], msg: str) -> "subprocess.CompletedProcess[bytes]":
        """Commits that these files left the index, although they are on disk, together with the other paths.

        `commit --only` cannot: it takes every path as it is on disk. This does the same with an index of
        its own, and like `--only` it neither concludes a merge or a cherry-pick nor goes on while the real
        index, which has to follow the commit, is locked.
        """
        unfinished = [name for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD") if self._git("rev-parse", "--verify", "--quiet", name)[0] != 1]
        lock = self.repo_root / self._git("rev-parse", "--git-path", "index.lock")[1]
        if unfinished or lock.exists():
            what = f"{lock} exists: another git command is running, or one was killed" if lock.exists() else f"{unfinished[0]} exists: finish or abort that first"
            return subprocess.CompletedProcess([], 128, b"", what.encode("utf-8", "replace"))
        with tempfile.TemporaryDirectory() as td:
            index = pathlib.Path(td) / "index"
            for run in (
                lambda: self._git_bytes("read-tree", "HEAD", index=index),
                lambda: self._git_bytes("update-index", "--force-remove", "-z", "--stdin", stdin=self._path_list(unlisted), index=index),
                lambda: self._git_bytes("update-index", "--add", "--remove", "--replace", "-z", "--stdin", stdin=self._path_list(others), index=index),
                lambda: self._git_bytes("commit", "-m", msg, index=index),
            ):
                done = run()
                if done.returncode != 0:
                    break
        return done

    def _named_plan(self, text: str) -> str:
        """The markdown file of the repository that a text names, the likeliest plan when it names several.
        The state file says where the work is, and is not a plan of it."""
        root, found = self.repo_root.resolve(), []
        state_file = os.path.realpath(root / self.config.state_file)
        for word in re.split(r"[\s\0`\"'()]+|(?<=\.md)(?!\w)", text):
            word = word[-1024:] if word.endswith(".md") else ""
            # What stands before the path may be glued to it: `@docs/plan.md`, `**docs/plan.md**`.
            for start in re.finditer(r"(?<![\w./-])[\w./]", word):
                path = os.path.realpath(root / word[start.start() :])
                if path != state_file and os.path.isfile(path) and root in pathlib.Path(path).parents:
                    found.append(pathlib.Path(path).relative_to(root).as_posix())
                    break
        return max(found, key=_plan_rank, default="")

    def _verify_values(self, asked: List[str], reply: str, *, color: bool) -> Tuple[str, str]:
        """What {plan} and {task} stand for in this step, "" for what is not known.

        `asked` is what the user asked for, the newest first, and it decides: an agent that mentions another
        task would have that one verified. The reply counts only for a task that the goal leaves to the
        agent ("task by task"), and neither counts when it names several.
        """
        plan = next(filter(None, map(self._named_plan, asked)), "")
        tasks, source = next(filter(None, map(_named_tasks, asked)), []), "the goal"
        if not tasks:
            tasks, source = _named_tasks(reply), "the agent's reply"
        if self.checks_here and "{task}" in self.config.verify_command and tasks:
            if len(tasks) > 1:
                self._emit(format_notice(f"{sentence(source)} names more than one task ({', '.join(tasks)}), so which one to check is not known", kind="warn", color=color))
            else:
                self._emit(format_notice(f"{{task}} is {tasks[0]}, from {source}", kind="info", color=color))
        return plan, tasks[0] if len(tasks) == 1 else ""

    def _run_verify(self, *, plan_file: str = "", task_id: str = "", color: bool) -> Tuple[str, str]:
        """The checks of what was just committed, as in `_check_here`. In a copy they begin only, and that counts as PASSED: the
        stories hold back what does not pass there."""
        stories = self._story_loop
        if not self.checks_here:
            if stories:
                stories.send_checked()
            return "PASSED", ""
        how = stories.check_in_copy() if stories else "here"
        if how == "goes on":
            return "PASSED", ""
        if how == "stopped":
            self._emit(format_notice(f"The checks stopped{self._asked}, so nothing is approved", kind="warn", color=color))
            return "NO_RESULT", ""
        state, tail = self._check_here(plan_file=plan_file, task_id=task_id, color=color)
        if stories:
            stories.checked_here(state == "PASSED", tried=how == "tried")
        return state, tail

    @staticmethod
    def end_of(said: str) -> List[str]:
        """The last lines of what a command printed, to show them."""
        return [line for line in strip_control(said).splitlines() if line.strip()][-SHOWN_OUTPUT_LINES:]

    def _check_here(self, *, plan_file: str = "", task_id: str = "", color: bool) -> Tuple[str, str]:
        """Runs `verify_command` in the checkout, and returns its state and the end of its output.

        PASSED is the only state that opens the gate. FAILED, which includes the timeout, is something an
        agent can fix. NO_RESULT is not: the command could not run, or /stop ended it.
        """
        raw_cmd = self.config.verify_command.strip()
        values = {"{plan}": plan_file, "{task}": task_id}
        missing = " and ".join(name for name, value in values.items() if name in raw_cmd and not value)
        if missing:
            self._emit(format_notice(f"The checks could not run: there is no {missing} for `{raw_cmd}`. Nothing is approved, and the run stops here", kind="warn", more="Name it in the goal, or use --no-verify", color=color))
            return "NO_RESULT", ""
        cmd = _fill_placeholders(raw_cmd, values)
        before = self._tree_snapshot() if self.config.auto_commit else None
        limit = self.config.verify_timeout_seconds
        timed_out = False
        # Files instead of pipes, as for git: a process left in the background must not hold the loop.
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out, tempfile.TemporaryFile(
            "w+", encoding="utf-8", errors="replace"
        ) as err:
            began = time.monotonic()
            self.live.tell(phase="verify", provider="", role="", detail="", command=cmd[:600])
            self._live_status = "The checks run"
            with self._spinner("", cmd, stage="Check"):
                try:
                    proc = start_process(
                        cmd, shell=True, cwd=str(self.repo_root), stdin=subprocess.DEVNULL, stdout=out, stderr=err
                    )
                except OSError as exc:
                    self._emit(format_notice(f"The checks could not run: {exc}. Nothing is approved, and the run stops here", kind="error", color=color))
                    return "NO_RESULT", ""
                deadline = time.monotonic() + limit
                try:
                    while proc.poll() is None and not timed_out and not self._stop_is_requested():
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            proc.wait(timeout=VERIFY_POLL_SECONDS)
                        timed_out = proc.returncode is None and time.monotonic() >= deadline
                finally:
                    if proc.returncode is None:  # /stop, the timeout, or Ctrl-C, which does not reach another session
                        stop_process_tree(proc)
                    with signals_held():
                        self._note_side_effects(before)
            out.seek(0)
            err.seek(0)
            tail = (out.read() + "\n" + err.read()).strip()
        self.live.tell(phase="between")
        took = time.monotonic() - began
        if not (timed_out or self._stop_is_requested()):
            self.live.checks_took(took)
        if self._stop_is_requested():
            self._emit(format_notice(f"The checks stopped{self._asked}, so nothing is approved", kind="warn", color=color))
            return "NO_RESULT", tail[-2000:]
        if timed_out:
            failure = f"timed out after {limit} s and was ended"
            tail += f"\n[the command {failure}]"
        else:
            failure = f"exit {proc.returncode}" if proc.returncode else ""
        said = self.end_of(tail) if failure else []
        self._emit(format_notice("\n".join([f"The checks failed: {failure}", *said]) if failure else "The checks passed", kind="error" if failure else "ok", more="" if failure or took < 1 else span(took), color=color))
        return "FAILED" if failure else "PASSED", tail[-2000:]

    def _decisions_file(self) -> str:
        return os.path.relpath(self.decisions.items_path, self.repo_root.resolve())

    @property
    def _story_number(self) -> int:
        return self._story.number if self._story else 0

    def _what_was_said(self, gate_turn: str) -> List[SessionTurn]:
        """The memory of the conversation for a turn. A planner reads the stories themselves."""
        return self.session.recent_turns(story=self._story_number if self._story or gate_turn == "plan" else None)

    def _not_again(self) -> List[str]:
        """Who does not go on with the story while somebody else can. What the user pinned counts more."""
        return self._story.instead_of() if self._story and not self.session.load().get("pinned_provider") else []

    def _fix(self, request: str, role: str, step: int, *, by: List[str], color: bool, hook_tries: int = HOOK_TRIES, message: str = "") -> Optional[Fixed]:
        """Has an agent fix what the checks, the review or a hook found, and commits it. None when the run cannot go on with it.
        When nobody can take it, a run that goes on by itself waits here: the one that is back gets what was found. `message` is
        that of the commit when the agent gives none."""
        while True:
            # The memory of the conversation has only the beginning of a long story, without when it is done and what the user said.
            whole = f"### The story that this work is for\n\n{self._story.goal(fix=True)}\n\n### What to fix in it now\n\n{request}\n\n{how_to_ask_in_a_fix(self._decisions_file())}" if self._story else request
            outcome = self.ask(whole, role=role, record_user_turn=False, prefer_providers=by, exclude_providers=self._not_again(), gate_turn="fix")
            if not (outcome.nobody and self._goes_on()) or self._somebody_can_build() or not self._wait_for_quota():
                break
        self.fix_waits = outcome.nobody
        self._tell_answer(outcome, color=color)
        if outcome.nobody:
            if not (self._stop_requested or self._pause_requested):
                self._tell_pause(outcome.pause_reason, nobody=True, color=color)
            return None
        if self._story and outcome.control_signal == "PAUSE_FOR_USER" and not self._stop_is_requested():
            self.fix_asks = outcome.pause_reason  # as when a step asks: what it changed stays with the story until the answer is there
            self._tell_pause(outcome.pause_reason, nobody=False, color=color)
            return None
        if not outcome.ok or outcome.status != "DONE" or self._stop_is_requested():
            self._emit(format_notice(f"The fix was not finished ({outcome.pause_reason or 'stopped' + self._asked}), so the run stops here", kind="warn", color=color))
            return None
        self._emit("")
        message = extract_suggested_commit(outcome.response_text) or message
        sha = self._commit_tree(f"Suggested commit: {message}" if message else outcome.response_text, step, color=color, goes_back=hook_tries > 0)
        if sha is None and self.refused is not None and hook_tries > 0:
            return self._fix(self._fix_to_commit(message), "implement", step, by=by, color=color, hook_tries=hook_tries - 1, message=message)
        # Without a commit the last one is the one that was not approved: it must not pass for the fix.
        return None if sha is None else Fixed(outcome, sha)

    def run_autonomous_loop(
        self,
        goal: str = "",
        *,
        max_steps: Optional[int] = None,
        draw_header: bool = True,
        auto_cross_review: Optional[bool] = None,
        always: bool = False,
        stories: bool = False,
    ) -> List[TurnOutcome]:
        """Runs steps until the goal is done or something needs the user. The repository stays locked for
        the whole run: commits, verify and push happen between turns, and another Overseer that got in
        there would work in the same tree. With `always` it then waits, and begins again (see `_run_rounds`).
        With `stories` the goal is one story after the other (see `StoryLoop`)."""
        self.loop_failed = False
        self._clear_stop_and_pause()  # before the panel can ask for one: from then on it is about this run
        kept = "" if goal.strip() or stories else load_goal(self.repo_root)
        goal = goal.strip() or kept or DEFAULT_GOAL
        try:
            with self.store.acquire_lock(), self._with_panel(), stay_awake():
                self._always = always
                if kept:
                    self._emit(format_notice(f"Goal: {plain_line(kept)[:300]}", kind="info", color=supports_color(self.out)))
                guide = find_guide(self.config)
                if guide.path and not guide.configured:
                    self._emit(format_notice(f"Following {plain_line(guide.path)}", kind="info", about="read", color=supports_color(self.out)))
                self.live.tell(loop=True, goal="" if stories else goal[:2000], max_steps=max_steps, always=always, stories=stories, renews=self.may_renew)
                self._story_loop = self.story_loop(self) if stories else None
                self._did, self._last_of, self._steps, began, start = {}, {}, 0, self._now(), self.head_sha()
                try:
                    if self._story_loop:
                        outcomes = self._story_loop.run(draw_header=draw_header, auto_cross_review=auto_cross_review)
                    else:
                        begun = StoryBook(self.repo_root).of_branch(self.current_branch())
                        if begun:
                            self._emit(format_notice(f"This goes into {begun['branch']}, the branch of the story “{begun['title']}”", kind="warn", more=f"/stop and `git switch {begun['base']}` for another", color=supports_color(self.out)))
                        outcomes = self._run_rounds(goal, max_steps=max_steps, draw_header=draw_header, auto_cross_review=auto_cross_review)
                    if self.left is None:
                        self._tell_end(outcomes, began, start, color=supports_color(self.out))
                    else:
                        self.store.leave_lock()
                    return outcomes
                finally:
                    self._user_paths = None
                    self._always = None
                    self._waits_for = ""
                    self._story_loop = None
        except LockHeldError as exc:
            self.loop_failed = True
            self._emit(format_notice(str(exc), kind="warn", color=supports_color(self.out)))
            return []
        except GitDidNotAnswer as exc:
            self.loop_failed = True
            self._emit(format_notice(f"Git did not answer ({exc}), so what waits for approval is not known. Nothing more is run or pushed, and the run stops here", kind="error", more="Repair the repository and run the loop again", color=supports_color(self.out)))
            return []

    def _tell_end(self, outcomes: List[TurnOutcome], began: float, start: str, *, color: bool) -> None:
        """What the run amounts to. Why it ended was told already."""
        if not self._did:
            return

        def count(*args: str) -> int:
            rc, out, _ = self._git("rev-list", "--count", *args)
            return int(out) if rc == 0 and out.isdigit() else 0

        head, cols, now = self.head_sha(), self._cols(), self._now()
        waiting = self._unapproved_commits(head) if head else ""
        commits = count(head, *([f"^{start}"] if start else [])) if head else 0
        rows = ended_rows(
            self._did, steps=self._steps, commits=commits, waiting=count(waiting) if waiting else 0, gated="Review" in self._stages(),
            pushed=bool(self._git("for-each-ref", "--count=1", REMOTE_PREFIX)[1]) and not count(head, "--not", "--remotes"), cols=cols, color=color,
        )
        last = outcomes[-1] if outcomes else None
        fine = last is not None and last.ok and last.status != "PAUSED" and not (self.loop_failed or self._stop_requested or self._pause_requested)
        rule = format_rule("Done" if fine else "Paused" if self._pause_requested and not self._stop_requested else "Stopped", tail=span(now - began), cols=cols, color=color)
        self._emit("\n".join(["", rule, "", *rows, *self._waits(color=color), ""]))

    def _run_rounds(
        self, goal: str, *, max_steps: Optional[int], draw_header: bool, auto_cross_review: Optional[bool]
    ) -> List[TurnOutcome]:
        """One round of steps, or with `always` one after the other. Then the loop ends when a round finds nothing left
        to do, or when the user stops or pauses it. Without quota it waits. Any other end of a round gets one more try
        at once, and after that one from time to time, because each may cost a turn. Returns the turns of the last round.
        A story ends it too, when it is built or needs the user."""
        color = supports_color(self.out)
        fruitless = 0
        for number in itertools.count(1):
            before, answers = self.head_sha(), len(self.decisions.open_and_answered()[1])
            self.loop_failed, self.fix_waits, self.fix_asks = False, False, ""
            outcomes = self._run_locked_loop(goal, max_steps=max_steps, draw_header=draw_header, auto_cross_review=auto_cross_review)
            self._user_paths = None
            if self._story and self._story.ends(outcomes):
                break
            if not self._goes_on():
                break
            last = outcomes[-1] if outcomes else None
            went_well = last is not None and last.ok and last.status != "PAUSED" and not self.loop_failed
            advanced = self.head_sha() != before
            if went_well and last and last.control_signal != "CONTINUE" and not advanced and not self.queued_prompt_count():
                self._emit(format_notice("Nothing is left to do, so the run ends here", kind="ok", color=color))
                break
            # An answer that came during the round is something to go on with, as a commit is.
            fruitless = 0 if advanced or len(self.decisions.open_and_answered()[1]) != answers else fruitless + 1
            self._waits_for = plain_line(self.fix_asks or (last.pause_reason if last and last.control_signal == "PAUSE_FOR_USER" else ""))[:300]
            on_time = True
            if not self._somebody_can_build():
                fruitless = 0
                on_time = self._wait_for_quota()
            elif fruitless >= 2:
                rest = min(FRUITLESS_REST_SECONDS * 2 ** (fruitless - 2), MAX_REST_SECONDS) if self._waits_for else FRUITLESS_REST_SECONDS
                on_time = self._wait_for_next_round(rest, "Two rounds in a row brought no commit", "fruitless")
            if not on_time or not self._goes_on():
                if self._story:
                    self._story.put_off()
                break
            if len(self.decisions.open_and_answered()[1]) != answers:
                self._waits_for = ""  # it may have waited for just that
            self._emit(format_notice("Another round begins", kind="info", color=color))
            self.live.tell(phase="between", step=None, max_steps=None)
            max_steps, draw_header = None, False
        return outcomes

    def _wait_for_quota(self) -> bool:
        """Until somebody can build again. False when the run ends instead."""
        told, since, on_time = "", time.monotonic(), True
        while on_time and not self._somebody_can_build():
            locked = sorted(self.store.failed_logins(self._now()))
            why = f"{listed([name_of(n) for n in locked])} need{'s' if len(locked) == 1 else ''} a new login, and nobody else can work now" if locked else self._out_of_quota()
            news = f"{why}. {self._first_back() or f'Overseer looks again every {span(QUOTA_LOOK_SECONDS)}'}"
            soonest = min(self._back().values(), default=float("inf")) - self._now() + BACK_MARGIN_SECONDS
            on_time = self._wait_for_next_round(min(QUOTA_LOOK_SECONDS, max(soonest, BACK_MARGIN_SECONDS)), why, "login" if locked else "quota", news if news != told else "", since)
            told = "" if self._asked_to_try else news  # it looks from time to time, and says it again only when asked
        return on_time

    def _out_of_quota(self) -> str:
        """Who has none left. Not everyone, when the user chose that one who has some does not build."""
        quotas = self.quotas()
        builds = load_team(self.repo_root).quotas_for("implement", quotas)
        out = [name_of(name) for name, quota in builds.items() if quota.status not in ("left_out", "unpaid", "unavailable")]
        if not out or not any(builds[name].status == "left_out" and quota.status == "available" for name, quota in quotas.items()):
            return "Everyone is out of quota"
        return f"{listed(out)} {'is' if len(out) == 1 else 'are'} out of quota, and nobody else builds"

    def _goes_on(self) -> bool:
        with self._live_lock:
            return bool(self._always) and not (self._stop_requested or self._pause_requested)

    def _tell_pause(self, reason: str, *, nobody: bool, color: bool) -> None:
        """A run that goes on by itself does not pause when nobody can work: it waits, and that is told next."""
        nobody = nobody and not self._somebody_can_build()
        if not (nobody and self._goes_on()):
            back = self._first_back() if nobody else ""
            self._emit(format_notice(f"Paused: {reason}{f'. {back}' if back else ''}", kind="warn", color=color))

    def _somebody_can_build(self) -> bool:
        # With nobody to work there is time to wait for what the CLIs say of their quota.
        return bool(self.current_route(self.quotas(wait=True), self._now())[0].provider)

    def _back(self, role: str = "implement") -> Dict[str, float]:
        """When each agent that may do this can work again, as far as that is known."""
        now = self._now()
        locked = self.store.failed_logins(now)  # back when the user logs in, and not when the next try is due
        quotas = load_team(self.repo_root).quotas_for(role, self.quotas())
        return {name: at for name, quota in quotas.items() if name not in locked and (at := quota.back_at(now)) is not None}

    def _first_back(self, role: str = "implement") -> str:
        """Who can work before the others, when nobody can now, or nothing when that is not known."""
        now, back = self._now(), self._back(role)
        if not back:
            return ""
        first = min(back, key=lambda name: back[name])
        return f"{name_of(first)} is back {when(back[first], now)}"

    def _shows_pictures(self) -> bool:
        """Whether a picture or a clip is in what waits for approval."""
        tip = self.head_sha()
        base = self._pending_review_base(tip)
        paths = {*self._dirty_agent_paths(), *((self._changed_paths(base, tip, there=True) if base is not None and base != tip else None) or ())}
        return any(ASSET_SUFFIXES.get(pathlib.PurePath(path).suffix.lower(), "").startswith(("image/", "video/")) for path in paths)

    def _blind(self, role: str, quotas: Dict[str, ProviderQuota]) -> Set[str]:
        """Who could not look at the pictures of the work that waits for approval, with the model that it has for this role. Only
        OpenCode has such models, and says which ones they are."""
        if not ("opencode" in quotas and quotas["opencode"].eligible and self._shows_pictures()):
            return set()
        if self._blind_models is None:
            models = models_of("opencode", self.config, self.preflight().provider_env.get("opencode", {}))
            self._blind_models = {model["id"] for model in models if model.get("blind")} if models else None
        profile = get_specialist(role)
        has = profile.tuned_for("opencode", load_tuning(self.repo_root).get("opencode", {}).get(profile.role, {})).model_and_effort("opencode")[0]
        return {"opencode"} if has in (self._blind_models or ()) else set()

    def _pick_reviewer(self, role: str, authors: List[str], sent_back_by: str) -> RouteDecision:
        """Who sent it back knows what it asked for, so it goes first. One that cannot look at the pictures of the work goes after
        those that can. Those that wrote in it go last, and after them only one that did not come to an end with a review. When
        there is nobody, the CLIs are asked for what they have left now."""
        late = self._late()
        for wait in (False, True):
            quotas = load_team(self.repo_root).quotas_for(role, self.quotas(wait=wait))
            blind = self._blind(role, quotas)
            for others in ({*authors, *late, *blind, *self._broken()}, {*authors, *late, *blind}, {*authors, *late}):
                same = {name: quota for name, quota in quotas.items() if name == sent_back_by}
                decision = select_provider(role, same, exclude=others, now=self._now())
                if not decision.provider:
                    decision = select_provider(role, quotas, exclude=others, now=self._now())
                if decision.provider:
                    break
            if not decision.provider:
                decision = self._pick_author(role, quotas, authors, tried=late, now=self._now())
            if not decision.provider and late:
                decision = select_provider(role, quotas, exclude=authors, now=self._now())
            if decision.provider:
                break
        return decision

    def _look_into_it(self, sha: str, author: str, *, color: bool) -> bool:
        """The review sends the story back again and again, so an agent finds out why and says how it goes on: one that had no
        part in it, or else one that only reviewed it. Returns whether that is known now. When nobody can say it, the run goes
        on as if nobody had been asked."""
        story = self._story
        assert story is not None
        reviewed, built = story.had_part(author)
        quotas, team, now = self.quotas(), load_team(self.repo_root), self._now()
        can_hand_over = not self.session.load().get("pinned_provider") and bool(select_provider("implement_strong", team.quotas_for("implement_strong", quotas), exclude={author, *self._broken()}, now=now).provider)
        free, chosen = team.quotas_for("mediate", quotas), ""
        for others in ({*reviewed, *built, *self._broken()}, {*reviewed, *built}, {*built}, {author}, set()):
            chosen = select_provider("mediate", free, exclude=others, now=now).provider or ""
            if chosen:
                break
        if not chosen:
            return False
        self._emit(format_notice(f"The review sent it back {plural(story.times_back(), 'time')} in a row, so {'another agent' if chosen != author else name_of(author)} looks at why", kind="info", about="story", color=color))
        problem = ""
        for _ in range(LOOK_TRIES):
            outcome = self.ask(
                story.look_request(self._review_target(sha), author, can_hand_over=can_hand_over, problem=problem),
                role="mediate", forced_provider=chosen, forced_reason="" if chosen in (*reviewed, *built) else "it had no part in the story", record_user_turn=False, exclude_providers=[*reviewed, *built], gate_turn="mediate",
            )
            if self._stop_is_requested():
                return False
            if not outcome.ok or not outcome.response_text:
                problem = outcome.pause_reason or "it gave no answer"
                break
            problem = story.looked(outcome.provider, outcome.response_text, author, can_hand_over=can_hand_over)
            if not problem:
                return True
            chosen = outcome.provider
        self._emit(format_notice(f"Nobody could say why it keeps coming back ({plain_line(problem)}), so it goes on as before", kind="warn", color=color))
        return False

    def _review(
        self, request: Callable[[], str], *, role: str, authors: List[str], sent_back_by: str, wanted: Callable[[], bool], color: bool
    ) -> Optional[TurnOutcome]:
        """The turn of a reviewer. When nobody can take it, a run that goes on by itself waits for one: what is built stays
        built, and another turn of its author would find nothing to do. None when there is no review in the end."""
        told, since = "", time.monotonic()
        while True:
            chosen = self._pick_reviewer(role, authors, sent_back_by)
            if chosen.provider:
                outcome = self.ask(
                    request(),
                    role=role,
                    forced_provider=chosen.provider,
                    forced_reason="no other provider is left" if chosen.provider in authors else f"cross-review (implementer: {', '.join(authors)})",
                    record_user_turn=False,
                    exclude_providers=authors,
                    gate_turn="review",
                )
                if not (outcome.nobody and self._goes_on()) or self._pick_reviewer(role, authors, sent_back_by).provider:
                    return outcome
                since = time.monotonic()  # its quota ended in the middle of it, and it was the last one
            elif not self._goes_on():
                back = self._first_back(role)
                self._emit(format_notice(f"Paused: {chosen.reason}{f'. {back}' if back else ''}", kind="warn", color=color))
                return None
            told = self._wait_for_reviewer(role, authors, sent_back_by, wanted, told, since)
            if not (self._goes_on() and wanted()):
                return None

    def _wait_for_reviewer(self, role: str, authors: List[str], sent_back_by: str, wanted: Callable[[], bool], told: str, since: float) -> str:
        """Until somebody can review, or the user wants no review any more. Returns what was told of it."""
        team, looked = load_team(self.repo_root), time.monotonic()

        def helped() -> bool:
            nonlocal looked
            if load_team(self.repo_root) != team or not wanted():
                return True
            if time.monotonic() - looked < QUOTA_LOOK_SECONDS:
                return False
            looked = time.monotonic()
            return bool(self._pick_reviewer(role, authors, sent_back_by).provider)

        back = self._back(role)
        first = min(back, key=lambda name: back[name], default="")
        why = f"Nobody can review before {name_of(first)} is back" if first else "Nobody can review now"
        news = f"Nobody can review now. {self._first_back(role) or f'Overseer looks again every {span(QUOTA_LOOK_SECONDS)}'}"
        seconds = max(back[first] - self._now() + BACK_MARGIN_SECONDS, BACK_MARGIN_SECONDS) if first else QUOTA_LOOK_SECONDS
        self._wait_for_next_round(seconds, why, "review", news if news != told else "", since, helped=helped)
        return "" if self._asked_to_try else news

    @contextlib.contextmanager
    def _listening(self) -> Iterator[LiveTerminalInput]:
        """What is typed meanwhile is about what runs."""
        if self._live_input is not None:  # in the middle of a step, which listens already
            yield self._live_input
            return
        with LiveTerminalInput(self._typed_live, on_buffer_change=self._redraw_spinner) as live:
            self._live_input = live
            try:
                yield live
            finally:
                self._live_input = None
                self._live_status = "Between turns"

    def _wait_for_next_round(
        self, seconds: float, why: str, cause: str, news: Optional[str] = None, since: Optional[float] = None, *,
        helped: Optional[Callable[[], bool]] = None, goes_on: Optional[Callable[[], bool]] = None, phase: str = "waiting", tick: float = 0.0,
    ) -> bool:
        """Waits, and returns False when the loop ends instead. The user may cut it short, and so do an answer to a
        pending decision and a new prompt where they can help: not when nobody can work. `news` is what is told of it,
        and nothing when it is empty. `since` is when the wait began, if this one goes on with another. `helped` says
        when there is something to go on with, and `goes_on` whether the run does, when it is not as usual. It is asked
        every `tick` seconds."""
        goes_on = goes_on or self._goes_on
        color = supports_color(self.out)
        until, deadline = time.time() + seconds, time.monotonic() + seconds
        answers = len(self.decisions.open_and_answered()[1])
        with self._live_lock:
            self._waiting, self._try_now, self._asked_to_try = True, False, False
        if news is None:
            news = f"{why}. Next try {when(until)}, in {span(seconds)}"
        if news:
            soon = phase in ("ci", "verify")
            self._emit(format_notice(news, kind="info" if soon else "warn", about="wait", more="/stop ends the run" if soon else "/resume tries now, /stop ends the run", color=color))
        self.live.tell(phase=phase, provider="", role="", detail=why if phase == "waiting" else "", cause=cause, until=until)
        stage, began = {"ci": "CI", "verify": "Check"}.get(phase, ""), time.monotonic() if since is None else since
        try:
            with self._listening():
                while True:
                    with self._spinner("", "Waiting", stage=stage, waits_since=began):
                        while not (self._story_loop and self._story_loop.may_send()):
                            self._wake.clear()
                            if not goes_on():
                                if not self._renewing:  # then the run tells what comes of it
                                    self._emit(format_notice(f"{'It' if self.hand else 'The run'} ends here{self._asked}", kind="warn", color=color))
                                return False
                            left = deadline - time.monotonic()
                            if helped:
                                ready = helped()
                            else:
                                ready = cause == "fruitless" and bool(self.queued_prompt_count() or len(self.decisions.open_and_answered()[1]) != answers)
                            if left <= 0 or self._try_now or ready:
                                return True
                            self._wake.wait(min(left, tick or WAIT_TICK_SECONDS))
                    self._story_loop.send_checked()  # whatever it waits for, what passed its checks does not
        finally:
            with self._live_lock:
                self._asked_to_try, self._waiting, self._try_now = self._try_now, False, False

    def _run_locked_loop(
        self, goal: str, *, max_steps: Optional[int], draw_header: bool, auto_cross_review: Optional[bool]
    ) -> List[TurnOutcome]:
        outcomes: List[TurnOutcome] = []
        consecutive_errors = 0
        color = supports_color(self.out)

        def review_wanted() -> bool:  # the user may change it in the panel at any time
            return self.reviews_are_on() if auto_cross_review is None else auto_cross_review

        cross_review = review_wanted()

        with_header = draw_header and color
        pf = self.preflight() if with_header or cross_review else None
        if pf is not None and with_header and pf.ok:
            self._draw_header(pf)

        self._ensure_state_dir_ignored()
        verify_on = self.config.run_verify and bool(self.config.verify_command.strip())
        tree = self._tree_status()
        if tree is None and (cross_review or verify_on):
            self.loop_failed = True
            self._emit(format_notice(f"No agent was run: `git status` does not work in {self.repo_root}, and without it nobody can tell what an agent changed, so there would be no checks and no review", kind="error", more="Run it inside a Git repository, or turn both off (--no-verify --no-review)", color=color))
            return outcomes
        for chk in pf.checks if pf is not None and cross_review else ():
            if chk.name == "cross_review" and not chk.ok:
                self._emit(format_notice(sentence(plain_line(chk.detail)), kind="warn", color=color))
        self._warn_of_tracked_state(color=color)
        self._took_user_files = False
        self._finish_open_turn(color=color)
        if self._took_user_files:
            self.loop_failed = True
            return outcomes
        if tree is not None:
            self._hold_commits_of_the_user()
        dirty = self._signatures(tree or {})
        left_by_agents = self._dirty_agent_paths(dirty)
        self._user_paths = self._user_edits(dirty, in_doubt=True)
        if self.config.auto_commit:
            untouched = self._user_paths.difference(left_by_agents)
            if untouched:
                verified = self.store.get_verify_signatures()
                formatted = sum(path in verified and verified[path] == dirty.get(path) for path in untouched)  # and not edited after that
                whose = f"{plural(len(untouched), 'file')} that changed while the checks or a hook ran" if formatted == len(untouched) else f"{plural(len(untouched), 'changed file')} of yours{f', {formatted} of them changed while the checks or a hook ran,' if formatted else ''}"
                self._emit(format_notice(f"{whose} {'stays as it is' if len(untouched) == 1 else 'stay as they are'}, out of the commits", kind="info", color=color))
            if left_by_agents:
                self._emit(format_notice(f"{plural(len(left_by_agents), 'file')} from earlier turns {'goes' if len(left_by_agents) == 1 else 'go'} into the next commit", kind="info", color=color))
            edited = self._user_paths.intersection(left_by_agents) - self._exchanged_paths()
            if edited:  # before a turn is spent on what cannot be committed
                self.loop_failed = True
                self._pause_on_user_edits(edited, dirty, color=color)
                return outcomes
        self._resume_pending_review(gated=cross_review or verify_on, color=color)
        self._remember_destinations()
        if not self._push_what_was_left(color=color):
            self.loop_failed = True
            return outcomes

        def writers() -> List[str]:
            # Work that waits for approval goes on with its authors while they have quota: each provider
            # that writes in it is one less that may review it, and with two providers none would be left.
            return [name for name in self._unapproved_authors() if name not in self._not_again()] if cross_review else []

        live = LiveTerminalInput(self._typed_live, on_buffer_change=self._redraw_spinner)
        with live:
            self._live_input = live
            if live.active:
                self._emit(format_notice("While they work: type to add something, /pause, or /stop", kind="info", color=color))
            try:
                for step in itertools.count(1) if max_steps is None else range(1, max_steps + 1):
                    with self._live_lock:
                        if self._stop_requested or self._pause_requested:
                            self._emit(format_notice(f"{'Stopped' if self._stop_requested else 'Paused'}{self._asked}", kind="warn", color=color))
                            break

                    if self._story:
                        goal = self._story.goal()  # the user, or the turn before, may have said more about it
                    queued = self.messages.take(alike=True)
                    asked = ["\n".join(queued), goal]
                    if queued:
                        self._emit(format_notice(f"{'What you typed goes' if len(queued) == 1 else f'Your {len(queued)} prompts go'} into step {step}", kind="ok", color=color))
                        step_goal = f"Live user instruction (highest priority):\n{as_instruction(queued)}\n\nContinuous goal: {goal}"
                        record_turn = True
                    else:
                        step_goal = goal
                        record_turn = step == 1

                    cross_review = review_wanted()
                    self._emit("")
                    self._tell_team(review=cross_review, color=color)
                    self._steps += 1
                    name = f"Step {step}" if max_steps is None else f"Step {step} of {max_steps}"
                    self._emit(Notice.of(format_rule(name, tail=clock(self._now(), self._now()), cols=self._cols(), color=color), f"{name} started", about="step"))
                    built_by = self._only_to_review() if step == 1 and not queued else ""
                    if built_by:
                        self._emit(format_notice("It is built already, so it goes on with the review", kind="info", color=color))
                        outcome = TurnOutcome(ok=True, provider=built_by, response_text="", status="DONE", control_signal="DONE")
                    else:
                        outcome = self.ask(
                            step_goal,
                            autonomous_step=step,
                            record_user_turn=record_turn,
                            prefer_providers=writers(),
                            exclude_providers=self._not_again(),
                            given=queued,
                            **(self._choice_of_user(queued[0]) if queued else {}),
                        )
                    outcomes.append(outcome)

                    self._tell_answer(outcome, color=color)

                    if self._took_user_files:
                        self.loop_failed = True
                    if tree is not None:
                        self._git_is_silent(color=color)
                    if not outcome.ok:
                        if outcome.status == "PAUSED":
                            self._tell_pause(outcome.pause_reason, nobody=outcome.nobody, color=color)
                            break
                        consecutive_errors += 1
                        self._emit(format_notice(f"Step {step} failed: {outcome.pause_reason}", kind="error", color=color))
                        if consecutive_errors >= self.config.max_consecutive_failures:
                            self._emit(format_notice(f"{plural(consecutive_errors, 'step')} failed in a row, so the run stops here", kind="error", color=color))
                            self._trouble = plain_line(outcome.pause_reason)  # that is what somebody has to see to
                            break
                        if self.loop_failed:
                            break
                        continue

                    if self.loop_failed:
                        break
                    consecutive_errors = 0
                    # Also what earlier turns left without approval, as commits or in the tree.
                    changed = bool(self._dirty_agent_paths() or self._unapproved_commits(self.head_sha()))
                    impl_provider = outcome.provider

                    # A step that was stopped, or that waits for the user, is not finished work: its
                    # changes stay in the tree and go into the commit of the step that finishes them.
                    finished = (
                        not self._stop_is_requested()
                        and outcome.status == "DONE"
                        and outcome.control_signal != "PAUSE_FOR_USER"
                    )
                    committed_sha = ""
                    commit_branch = ""
                    if changed and finished:
                        self._emit("")
                        new_sha = self._commit_tree(outcome.response_text, step, color=color, goes_back=True)
                        if new_sha is None and self.refused is not None:
                            message = extract_suggested_commit(outcome.response_text)
                            mended = self._fix(self._fix_to_commit(message), "implement", step, by=writers(), color=color, hook_tries=HOOK_TRIES - 1, message=message)
                            if mended:
                                new_sha, impl_provider = mended.sha, mended.outcome.provider or impl_provider
                                outcome.steers.extend(mended.outcome.steers)
                        if new_sha is None:
                            self.loop_failed = True
                            break
                        if new_sha and not self._unapproved_commits(new_sha):
                            changed = False  # only the index differed: nothing to review
                        else:
                            committed_sha = new_sha
                            commit_branch = self.current_branch()
                    elif self.config.auto_commit and self._dirty_agent_paths():
                        self._emit(format_notice("The step did not finish: what it changed stays in the working tree, for the commit of the next one", kind="warn", color=color))

                    # The gate: verify (when configured) and cross-review (when enabled) must both
                    # pass before a push. `gate_ok` starts False whenever something changed, so
                    # every path that leaves the gate early (stop, pause, crash, no verdict) is a
                    # non-approval.
                    gate_ok = not changed
                    gate_ran = False
                    # The commit the gates look at, and its branch.
                    judged_sha, judged_ref = committed_sha or self.head_sha(), self._head_ref()

                    if changed and finished:
                        cross_review = review_wanted()
                        self._tell_team(review=cross_review, color=color)
                        if not (cross_review or verify_on):
                            gate_ok = True  # the user turned both gates off
                        elif not impl_provider:
                            gate_ran = True
                        else:
                            gate_ran = True
                            plan_file, task_id = self._verify_values([*reversed(outcome.steers), *asked], outcome.response_text, color=color)
                            # The reviewer may also be told of a plan that only the agent named.
                            reviewed_plan = plan_file or self._named_plan(outcome.response_text)
                            if not any(_plan_rank(reviewed_plan)[:2]):
                                reviewed_plan = ""
                            rounds = max(1, self.config.max_consecutive_failures)
                            rejections = 0  # the other rounds ended in a failed verify
                            findings = sent_back_by = ""  # of the last rejection
                            said_meanwhile = list(outcome.steers)
                            as_it_was = False  # nothing changed since the last review, which looks again
                            for review_round in itertools.count(1):  # up to `rounds`, which may become more
                                judged_sha, judged_ref = committed_sha or self.head_sha(), self._head_ref()
                                if self._stop_is_requested():
                                    self._emit(format_notice(f"Stopped{self._asked}, before the checks and the review, so nothing is approved", kind="warn", color=color))
                                    break
                                ver_state, ver_tail = ("PASSED", "") if as_it_was else self._run_verify(plan_file=plan_file, task_id=task_id, color=color)
                                as_it_was = False
                                if ver_state == "NO_RESULT":
                                    break  # nothing for an agent to fix
                                if ver_state != "PASSED":
                                    if review_round >= rounds:
                                        failures = review_round - rejections
                                        self._emit(format_notice(f"The checks failed{f' {failures} times' if failures > 1 else ''}, so the run stops here", kind="error", color=color))
                                        break
                                    fixed = self._fix(
                                        f"Verification command `{self.config.verify_command}` failed:\n```\n{ver_tail}\n```\nFix the root cause, leave edits in the working tree (do NOT run git commit/push), and return with `Suggested commit: <message>`.",
                                        "implement_strong", step, by=writers(), color=color,
                                    )
                                    if fixed is None:
                                        break
                                    # `outcome` stays the step's own turn: its control signal says whether the
                                    # loop goes on, and a fix turn is not asked for one.
                                    impl_provider = fixed.outcome.provider or impl_provider
                                    said_meanwhile += fixed.outcome.steers
                                    committed_sha = fixed.sha or committed_sha
                                    continue

                                cross_review = review_wanted()  # the checks may have taken long
                                self._tell_team(review=cross_review, color=color)
                                if not cross_review:
                                    gate_ok = True
                                    break

                                rev_role = "re_review" if rejections else "review"
                                authors = self._unapproved_authors() or [impl_provider]
                                authors = sorted(authors, key=lambda name: name == impl_provider)  # who wrote last goes last
                                if self._story:
                                    self._story.waits_for_review(judged_sha)
                                rev_out = self._review(
                                    lambda: build_review_request(
                                        task=step_goal.replace(goal, self._story.goal(review=True)) if self._story else step_goal,
                                        extra_rule=self._story.review_rule() if self._story else "",
                                        target=self._review_target(judged_sha),
                                        task_done=outcome.control_signal != "CONTINUE",
                                        plan_file=reviewed_plan,
                                        previous_findings=findings,
                                        left=self._story.left() if self._story else (),
                                        said=said_meanwhile,
                                        **self._approved_before(judged_sha),
                                    ),
                                    role=rev_role, authors=authors, sent_back_by=sent_back_by, wanted=review_wanted, color=color,
                                )  # fmt: skip
                                if rev_out is None:
                                    gate_ok = not (review_wanted() or self._stop_is_requested())  # the user may have turned it off meanwhile
                                    break
                                self._tell_answer(rev_out, color=color)
                                if self._story_loop:
                                    self._story_loop.send_checked()  # what passed in the copy meanwhile
                                if not rev_out.ok or rev_out.status != "DONE":
                                    why = rev_out.pause_reason or rev_out.status
                                    self._emit(format_notice(f"The review was not finished ({why}). Nothing is approved, and the run stops here", kind="warn", color=color))
                                    break
                                if rev_out.read_only_writes:
                                    # What it judged is not what is on disk now, and it was asked to change nothing.
                                    self._emit(format_notice("The review does not count, because files changed while it ran. Nothing is approved, and the run stops here", kind="warn", color=color))
                                    break
                                verdict = parse_review_verdict(rev_out.response_text)
                                if verdict == "APPROVED":
                                    gate_ok = True
                                    if rev_out.provider in authors:
                                        self._emit(format_notice(f"Approved by {name_of(rev_out.provider)}, which wrote {'it' if authors == [rev_out.provider] else 'part of it'}. No other agent reviewed it", kind="warn", color=color))
                                    else:
                                        self._emit(format_notice(f"Approved by {name_of(rev_out.provider)}", kind="ok", color=color))
                                    break
                                if not verdict:
                                    # Neither an approval nor a list of findings: nothing for an agent to fix.
                                    self._emit(format_notice("The review did not end with its verdict, an `OVERSEER_REVIEW:` line. Nothing is approved, and the run stops here", kind="warn", color=color))
                                    break
                                rejections += 1
                                # Without its verdict line: a reviewer that repeats it would reject by quoting.
                                findings, sent_back_by = REJECTED_RE.sub("", rev_out.response_text), rev_out.provider
                                helps = self._story.who_helps() if self._story else ""
                                sent_back = format_notice(f"Sent back by {name_of(rev_out.provider)}", kind="warn", about="back", color=color)
                                if helps:
                                    self._emit(sent_back)
                                if self._story and helps == USER:
                                    self._story.is_up_to_user()
                                    break
                                looked = helps == LOOK and self._look_into_it(judged_sha, impl_provider, color=color)
                                if self._stop_is_requested() or (self._story and self._story.needs_user):
                                    break
                                if looked:
                                    rounds = review_round + max(1, self.config.max_consecutive_failures)  # they begin anew with that
                                    if self._story and not self._story.has_to_fix():
                                        as_it_was = True
                                        continue
                                if review_round >= rounds:
                                    self._emit(format_notice(f"Sent back {f'{rejections} times, the last time ' if rejections > 1 else ''}by {name_of(rev_out.provider)}, so the run stops here", kind="warn", about="back", color=color))
                                    break

                                fix_role = "implement_strong" if review_round >= 2 or looked else "implement"
                                if not helps:
                                    self._emit(sent_back)
                                each = self._story.to_resolve() if self._story else ""
                                fixed = self._fix(
                                    f"The cross-review did not approve your commit. Its findings:\n\n{without_findings(rev_out.response_text) if each else rev_out.response_text.strip()}\n\n"
                                    + ("Go on as the instruction above says. What it leaves out stays as it is, and you say so in the line of that finding. Then " if looked else "Fix all Critical and Important items, ")
                                    + "re-run tests, leave edits in the working tree (do NOT run git commit/push), and reply with `Suggested commit: <message>`."
                                    + (f"\n\nThe same findings by number:\n\n{each}" if each else ""),
                                    fix_role, step, by=writers(), color=color,
                                )
                                if fixed is None:
                                    break
                                impl_provider = fixed.outcome.provider or impl_provider
                                said_meanwhile += fixed.outcome.steers
                                committed_sha = fixed.sha or committed_sha

                    if gate_ran and gate_ok and self._git_is_silent(color=color):
                        gate_ok = False
                    if changed and finished and gate_ok:
                        with signals_held():
                            self._approve(judged_sha, judged_ref, released=not gate_ran)
                            self.store.set_unapproved_authors([])
                            # Not when a fix went to another branch: the user has to look at that one first.
                            if committed_sha and commit_branch and judged_ref == f"{BRANCH_PREFIX}{commit_branch}":
                                if self.config.auto_push or judged_ref in self.store.get_unpushed_heads():
                                    self.store.set_unpushed_head(judged_ref, judged_sha)  # until the push below, or a later one
                            if self._head_ref() == judged_ref:
                                # A commit that appeared while the gates ran (the verify command, the user) was not judged.
                                try:
                                    self._hold_new_commits(judged_sha, [])
                                except GitDidNotAnswer:  # the next run asks again
                                    self.store.set_open_turn({"head": judged_sha, "branches": None, "tree": None, "authors": [], "writes": False})
                                    raise

                    if gate_ran and not gate_ok:
                        self.loop_failed = True
                        if committed_sha and self.config.auto_push:
                            self._emit(format_notice(f"Not pushed: {committed_sha[:7]} was not approved, and stays here", kind="warn", color=color))
                        break

                    if committed_sha and self.config.auto_push:
                        branch = self.current_branch()
                        if not gate_ok:
                            self._emit(format_notice(f"Not pushed: the turn stopped before {committed_sha[:7]} was checked and reviewed", kind="warn", color=color))
                        elif branch != commit_branch:
                            # The verify command or an agent switched branches during the gate. A fix may
                            # sit on either one, and the next step would go on from the wrong one.
                            self.loop_failed = True
                            self._emit(format_notice(f"Not pushed: the checkout moved from {commit_branch or 'a detached HEAD'} to {branch or 'a detached HEAD'} after the step's commit", kind="error", more=f"{committed_sha[:7]} stays here, and the run stops", color=color))
                            break
                        elif not branch:
                            self.loop_failed = True
                            self._emit(format_notice(f"Not pushed: HEAD is detached, so there is no branch to push to", kind="error", more=f"{committed_sha[:7]} stays here, and the run stops. `git switch -c <name>` makes one", color=color))
                            break
                        elif self._stop_is_requested():
                            self._emit(format_notice(f"Not pushed: stopped{self._asked}", kind="warn", more=f"{committed_sha[:7]} stays here, and goes with the next push", color=color))
                        elif not self._push(committed_sha, branch, color=color):
                            self.loop_failed = True
                            break

                    with self._live_lock:
                        should_pause = self._pause_requested or self._stop_requested
                    if should_pause:
                        self._emit(format_notice(f"{'Stopped' if self._stop_requested else 'Paused'}{self._asked}", kind="warn", color=color))
                        break

                    if self.queued_prompt_count() > 0:
                        continue
                    if outcome.status == "PAUSED":
                        self._emit(format_notice(f"Paused: {outcome.pause_reason}", kind="warn", color=color))
                        break
                    if outcome.control_signal == "DONE":
                        self._emit(format_notice("The agent says that the story is built" if self._story else "The agent says that the goal is reached", kind="ok", color=color))
                        break
                    if outcome.control_signal != "CONTINUE":
                        self._emit(format_notice("The agent did not say what comes next, so the run ends here", kind="warn", color=color))
                        break
                else:
                    self._emit(format_notice(f"That was {'the step' if max_steps == 1 else f'the last of the {max_steps} steps'} you asked for", kind="ok", color=color))
            finally:
                self._live_input = None
                self._live_status = "Between turns"

        kept = self.queued_prompt_count()
        if kept:
            self._emit(format_notice(f"{plural(kept, 'queued prompt')} that this run did not use {'stays' if kept == 1 else 'stay'} for the next one", kind="info", more="/queue shows them", color=color))
        return outcomes

    def _draw_header(self, pf: PreflightReport) -> None:
        color = supports_color(self.out)
        clear_screen(self.out)
        quotas, now = self.quotas(pf), self._now()
        standing = self.standing(quotas, now)
        set_terminal_title(f"Overseer · {name_of(standing.builds) or 'waiting'}", self.out)
        self._emit(render_header(quotas, standing, project_name=self.config.project_name, branch=self.current_branch(), now=now, cols=self._cols(), color=color))
        self._emit("")

    def told_status(self, *, color: bool) -> List[str]:
        """What a session holds, for when nothing runs."""
        data, now = self.session.load(), self._now()
        turns = data.get("turn_count", 0)
        # From files, so each stays on one line.
        last, pinned, role = (plain_line(data.get(name) or "") for name in ("active_provider", "pinned_provider", "pinned_role"))
        told = [
            f"{plural(turns, 'message')} in this conversation{f'. {name_of(last)} had the last turn' if last else ''}" if turns else "This conversation has not begun",
            f"{name_of(pinned)} gets the turns while it can: /switch auto lets the quota decide" if pinned else "The quota decides who works: /switch names one",
            *([f"Every turn is {role}: /role auto takes it from your text"] if role else []),
        ]
        logins = self.store.failed_logins(now)
        said = [format_notice(text, color=color) for text in told]
        for name, until in sorted(self.store.get_cooldowns(now).items()):
            who = name_of(plain_line(name))
            said.append(format_notice(f"{who} needs a new login" if name in logins else f"{who} rests until {clock(until, now)}", kind="warn", color=color))
        return said

    def run_repl(self, input_fn: Callable[[str], str] = read_prompt, *, draw_initial_header: bool = True) -> int:
        color = supports_color(self.out)
        pf = self.preflight()
        if not pf.ok:
            problems = [f"{chk.name}: {plain_line(chk.detail)}" for chk in pf.checks if not chk.ok]
            self._emit(format_notice("\n".join(["Overseer cannot run here:", *problems]), kind="error", color=color))
            return 1

        if draw_initial_header:
            self._draw_header(pf)
            if self.config.decisions_dir:
                self._show_decisions_url(color=color)
            self._tell_missed(color=color)

        while True:
            try:
                raw = input_fn(format_prompt(color=color)).strip()
            except (EOFError, KeyboardInterrupt):
                self._emit("\n" + format_notice("Closed", kind="info", color=color))
                return 0
            if not raw:
                continue
            self.presence.typed(time.time())
            name, argument = parse_command(raw)
            if name and not self._command_applies(name, argument, running=False, color=color):
                continue
            if name == "/exit":
                self._emit(format_notice("Closed", kind="info", color=color))
                return 0
            if name == "/clear":
                self._draw_header(pf)
                continue
            if name == "/help":
                for title, commands in (("Commands:", _usages("prompt", "both")), ("While an agent works:", _usages("run"))):
                    self._emit(_help(title, commands, cols=self._cols()))
                continue
            if name == "/queue":
                self._queue_command(argument, color=color)
                continue
            if name == "/quotas":
                self._show_quotas(color=color)
                continue
            if name == "/reset":
                self.reset_command(argument, color=color)
                continue
            if name == "/recap":
                self._recap_command(argument, color=color)
                continue
            if name == "/connections":
                self.connections_command(argument, color=color)
                continue
            if name == "/roles":
                for p in SPECIALISTS.values():
                    self._emit(f"  {p.role:<18s} claude={p.claude_model}/{p.claude_effort:<6s} codex={p.codex_effort:<6s} agy={p.agy_model:<24s} opencode={p.describe_for('opencode'):<14s} devin={p.describe_for('devin')}")
                continue
            if name == "/role":
                target = argument.lower() or "auto"
                if target == "auto":
                    self.session.set_pinned_role("")
                    self._emit(format_notice("The role is taken from your text again", kind="ok", color=color))
                elif target in SPECIALISTS:
                    self.session.set_pinned_role(target)
                    self._emit(format_notice(f"Every turn is {target} from now on", kind="ok", more="/role auto takes it from your text again", color=color))
                else:
                    self._emit(format_notice(f"The roles are: auto, {', '.join(SPECIALISTS)}", kind="warn", color=color))
                continue
            if name == "/switch":
                self._switch_command(argument, color=color)
                continue
            if name == "/decisions":
                if self._decisions_command(color=color):
                    self._show_decisions_url(color=color)
                continue
            if name == "/answer":
                self._answer_command(argument, color=color)
                continue
            if name == "/stories":
                if argument.lower() not in ("start", "nonstop"):
                    self.stories_command(argument, color=color)
                    continue
                StoryBook(self.repo_root).choose(way="stories")
                try:
                    self.run_autonomous_loop(always=argument.lower() == "nonstop", stories=True, draw_header=False)
                except KeyboardInterrupt:
                    self._discard_queue_on_interrupt(color=color)
                continue
            if name == "/new":
                self.session.reset()
                self._draw_header(pf)
                self._emit(format_notice("This conversation is forgotten: the next one begins", kind="ok", color=color))
                continue
            if name == "/status":
                self._emit("\n".join(self.told_status(color=color)))
                continue
            if name == "/continue":
                if argument.lower() == "help":
                    self._usage("/continue", color=color)
                    continue
                goal = argument
                try:
                    self.run_autonomous_loop(goal, draw_header=False)
                except KeyboardInterrupt:
                    self._discard_queue_on_interrupt(color=color)
                continue

            meant = "" if len(raw.split()) > 1 else command_meant(raw, (c.usage.split()[0][1:] for c in _usages("prompt", "both")))
            if meant:  # it may be an answer to the agent too, so it goes
                self._emit(format_notice(f"`{raw}` goes to the agent as a prompt, for one turn. The command is `/{meant}`", kind="info", color=color))
            current_prompt = raw
            while current_prompt:
                self._clear_stop_and_pause()
                live = LiveTerminalInput(self._typed_live, on_buffer_change=self._redraw_spinner)
                with live:
                    self._live_input = live
                    try:
                        outcome = self.ask(current_prompt, **self._choice_of_user(current_prompt))
                    except KeyboardInterrupt:
                        self._discard_queue_on_interrupt(color=color)
                        outcome = None
                        break
                    except LockHeldError as exc:
                        self._emit(format_notice(sentence(str(exc)), kind="warn", color=color))
                        outcome = None
                        break
                    finally:
                        self._live_input = None
                        self._live_status = "Between turns"
                if outcome is None:
                    break
                self._tell_answer(outcome, color=color)
                if not outcome.ok or outcome.status == "PAUSED":
                    self._emit(format_notice(sentence(outcome.pause_reason), kind="warn", color=color))
                else:
                    self.tell_uncommitted("/continue", color=color)
                with self._live_lock:
                    # /stop has already dropped what was typed before it: what is left came after.
                    pause = self._pause_requested and not self._stop_requested
                waiting = self.queued_prompt_count()
                if pause and waiting:
                    self._emit(format_notice(f"Paused, as you asked. {plural(waiting, 'queued prompt')} {'runs' if waiting == 1 else 'run'} after your next one", kind="warn", more="/queue shows them", color=color))
                    break
                current_prompt = next(iter(self.messages.take(alike=False)), "")
                if current_prompt:
                    self._emit(f"\n{format_prompt(color=color)}{plain_line(current_prompt)}")
