"""Atomic persistence, cooldowns, and the repository lock under <repo>/.overseer/."""

from __future__ import annotations

import contextlib
import copy
import json
import math
import os
import pathlib
import re
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

SCHEMA_VERSION = 1
CLOCK_MARGIN_SECONDS = 60.0  # for a clock that was set between two moments that are compared
LOCK_ATTEMPTS = 5  # only a system without fcntl can need more than two
_COMMIT_ID_RE = re.compile(r"[0-9a-f]{40,64}")
# What this module and the others write in `.overseer`.
STATE_DIR_NAME = ".overseer"
STATE_FILES = (
    ".gitignore",
    "agy_usage_cache.json",
    "agy_usage_cache.tmp",
    "opencode_usage_cache.json",
    "opencode_usage_cache.tmp",
    "devin_usage_cache.json",
    "devin_usage_cache.tmp",
    "devin_plan_usage_cache.json",
    "devin_plan_usage_cache.tmp",
    "answers.json",
    "answers.lock",
    "live.json",
    "lock.json",
    "overseer-answers.json",
    "runs",
    "session.json",
    "state.json",
)
# The keys of state.json that decide what is reviewed and pushed. Only the holder of the repository lock
# writes them, and they have a copy in the git directory (GATE_COPY_NAME).
REVIEW_KEYS = ("pending_reviews", "commit_marks", "pending_review_base", "review_unknown", "approved_heads", "unpushed_heads", "agent_commits", "open_turn")
GATE_KEYS = (*REVIEW_KEYS, "agent_paths", "agent_paths_head", "agent_paths_at", "agent_signatures", "verify_signatures", "unapproved_authors")
GATE_COPY_NAME = "overseer-gate.json"
# What the Overseers in the other worktrees of the repository have to know of it. Each writes a file of its own
# in this directory of the git directory they share, where it outlives the worktree.
SHARED_KEYS = ("pending_reviews", "commit_marks", "approved_heads", "agent_commits", "open_turn")
SHARED_DIR_NAME = "overseer-pending"


class LockHeldError(RuntimeError):
    """Raised when another Overseer process already holds the repository lock."""


class StateDirError(RuntimeError):
    """Raised when `.overseer`, or something Overseer writes in it, is a link out of the repository."""


def _links_outside(repo_root: pathlib.Path) -> Iterator[Tuple[pathlib.Path, str]]:
    """The paths Overseer writes to that lead out of the repository, and where they lead."""
    state_dir = repo_root / ".overseer"
    for path in (state_dir, *(state_dir / name for name in STATE_FILES)):
        real = os.path.realpath(path)
        if path.is_symlink() and repo_root not in pathlib.Path(real).parents:
            yield path, real


def refuse_links_outside(repo_root: pathlib.Path) -> None:
    """A cloned repository may bring `.overseer` as a link: Overseer would write wherever it points."""
    for path, real in _links_outside(repo_root):
        raise StateDirError(
            f"{path.relative_to(repo_root)} leads out of the repository, to {real}, and Overseer writes there. "
            "Remove the link and run again."
        )


def git_dir(repo_root: pathlib.Path) -> Optional[pathlib.Path]:
    """What `git rev-parse --git-dir` answers, or None outside a repository. Each linked worktree has its own.
    Git is not asked, because this is needed every time the state is read."""
    path = repo_root / os.environ.get("GIT_DIR", ".git")
    if path.is_file():  # a linked worktree or a submodule: it says `gitdir: <path>`
        with contextlib.suppress(OSError):
            target = os.fsdecode(path.read_bytes()).partition("gitdir:")[2].strip()
            path = repo_root / target if target else path
    return path if path.is_dir() else None


def _shared_file(directory: pathlib.Path) -> pathlib.Path:
    """Where the worktree with this git directory writes what the others have to know."""
    try:  # only that of a linked worktree has this file
        common = directory / (directory / "commondir").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return directory / SHARED_DIR_NAME / "main.json"
    return common.resolve() / SHARED_DIR_NAME / f"worktree-{directory.name}.json"


def _linked_worktrees(common: pathlib.Path) -> Dict[pathlib.Path, bool]:
    """The git directories of the linked worktrees, and whether each is still there. The directory stays when
    somebody deleted the worktree by hand, until `git worktree prune`."""
    found = {}
    for linked in common.glob("worktrees/*"):
        if linked.is_dir():
            where = _text_of(linked / "gitdir")  # the `.git` there, which may be relative to this directory
            found[linked] = not where or (linked / where.strip()).exists() or (linked / "locked").exists()
    return found


def branch_in(repo_root: pathlib.Path) -> str:
    """The full name of the checked-out branch, as it is written in HEAD, or "" where only git can tell: when there is none,
    when it is another name of a branch, and when the repository keeps them in another way. Git is not asked, because this is
    needed at every step of a turn."""
    directory = git_dir(repo_root)
    found = re.fullmatch(r"ref: (refs/heads/[^\n]+)\n", _text_of(directory / "HEAD") or "") if directory else None
    if not directory or not found or found[1] == "refs/heads/.invalid":
        return ""
    return "" if (_text_of(_shared_file(directory).parent.parent / found[1]) or "").startswith("ref:") else found[1]


def is_shallow(repo_root: pathlib.Path) -> bool:
    """Whether this may be a clone without its older commits: what git says of the history changes when they come."""
    directory = git_dir(repo_root)
    return directory is None or (_shared_file(directory).parent.parent / "shallow").exists()


def worktrees_at(repo_root: pathlib.Path, roots: Iterable[pathlib.Path]) -> List[str]:
    """The worktrees of the repository in these folders, named as in `other_worktrees`."""
    directory = git_dir(repo_root)
    common = _shared_file(directory).parent.parent.resolve() if directory else None
    places = [place.resolve() for place in map(git_dir, roots) if place and common]
    return sorted(place.relative_to(common).as_posix() for place in places if common and common in place.parents)


def other_worktrees(repo_root: pathlib.Path) -> List[str]:
    """The other worktrees of the repository, each by its git directory under the common one ("." for the main one)."""
    directory = git_dir(repo_root)
    if directory is None:
        return []
    common = _shared_file(directory).parent.parent
    places = {common, *(linked for linked, there in _linked_worktrees(common).items() if there)}
    return sorted(place.relative_to(common).as_posix() for place in places if place.resolve() != directory.resolve())


# Not a rebase, and not a cherry-pick: what they made is of whoever wrote the commits.
_COMMITTED_RE = re.compile(r"(?:commit(?: \((?:initial|merge|amend)\))?|revert):|(?:merge|pull)\b.*: Merge made by")


def commits_made_in(repo_root: pathlib.Path, worktrees: Iterable[str]) -> Set[str]:
    """What git noted as committed in these worktrees (as in `other_worktrees`). With `core.logAllRefUpdates` off, nothing."""
    directory = git_dir(repo_root)
    made: Set[str] = set()
    for place in worktrees if directory else ():
        there: Set[str] = set()
        for line in (_text_of(_shared_file(directory).parent.parent / place / "logs" / "HEAD") or "").splitlines():
            commits, _, what = line.partition("\t")
            old, new, *_ = [*commits.split(" ", 2), "", ""]
            if _COMMITTED_RE.match(what) and (old in there or not what.startswith("commit (amend)")):
                there.add(new)
        made |= there
    return made


class DirGuard:
    """Makes a read-change-write of the files in one `.overseer` directory atomic.

    Every write replaces the whole file, and three parties change the same ones: the main thread, the
    thread that reads live commands, and other Overseer processes (`overseer quotas` while a loop runs).
    Without this the last to write erases what the others saved. It is held for milliseconds, never while
    an agent runs: that is what the repository lock is for, whose count for this process is kept here.
    """

    def __init__(self, root: pathlib.Path) -> None:
        self._root = root
        self._mutex = threading.RLock()
        self._held = False
        self.lock_depth = 0
        self.lock_payload: Dict[str, Any] = {}
        self.leaves_lock = False
        # The state, and the texts of the copy in the git directory and of what the other worktrees read, as this
        # process last read or wrote them while it holds the repository lock.
        self.kept_state: Optional[Dict[str, Any]] = None
        self.kept_copy: Optional[str] = None
        self.kept_shared: Optional[str] = None

    @contextlib.contextmanager
    def hold(self) -> Iterator[None]:
        with self._mutex:
            if self._held:
                yield
                return
            fd = -1
            self._held = True
            try:
                if fcntl is not None:
                    # The directory itself: there is no extra file to create or clean up. When it does not
                    # exist, or its file system has no locks, only the threads of this process are kept apart.
                    with contextlib.suppress(OSError):
                        fd = os.open(self._root, os.O_RDONLY)
                        fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                self._held = False
                if fd >= 0:
                    # Not only `close`: a child being started right now has a copy of the descriptor.
                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)


_guards: Dict[str, DirGuard] = {}


def guard_for(root: pathlib.Path) -> DirGuard:
    """The guard of a directory, the same one for every store of this process."""
    return _guards.setdefault(str(root), DirGuard(root))


def encodable(text: str) -> str:
    """`text` with U+FFFD in place of what UTF-8 cannot hold. Lone surrogates come from a byte of argv or
    stdin that is not UTF-8, and from half an emoji in JSON."""
    return re.sub(r"[\ud800-\udfff]", "\ufffd", text)


def private_dir(path: pathlib.Path) -> None:
    """Creates a directory that other users cannot enter, or closes one that an earlier version left open.
    What Overseer writes has a private mode of its own, but what the agents and their CLIs write there does not."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.chmod(0o700)


def make_state_dir(root: pathlib.Path) -> None:
    """Creates `.overseer` with the file that keeps it (prompts, answers, session memory, logs) out of git.

    A self-ignoring directory needs no change to the repository's .gitignore, and without it every turn
    would look as if it had changed something, and be committed."""
    private_dir(root)
    marker = root / ".gitignore"
    with contextlib.suppress(OSError):
        if not marker.exists():
            marker.write_text("# Overseer local state: never commit.\n*\n", encoding="utf-8")


def atomic_write_text(path: pathlib.Path, content: str) -> None:
    atomic_write_bytes(path, encodable(content).encode("utf-8"))


def atomic_write_bytes(path: pathlib.Path, content: bytes) -> None:
    """Replaces the file, readable by the user only, or leaves it as it was."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: pathlib.Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True


def _windows_pid_alive(pid: int) -> bool:
    """`os.kill(pid, 0)` is no question on Windows: 0 is CTRL_C_EVENT there, and it reaches the process."""
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return kernel32.GetLastError() == 5  # ERROR_ACCESS_DENIED: it exists, and is somebody else's
    code = ctypes.c_ulong()
    kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def process_start(pid: int) -> str:
    """When a process started, in a form that is only good to compare, or "" when it cannot be told.

    The system reuses PIDs: only together with this does one identify a process.
    """
    try:
        # Linux: clock ticks since that boot. The date `ps` derives from them moves when the clock is set.
        fields = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
        return f"{pathlib.Path('/proc/sys/kernel/random/boot_id').read_text(encoding='utf-8').strip()}:{fields[19]}"
    except (OSError, IndexError):
        pass
    return _ps("lstart", pid)


def _ps(field: str, pid: int) -> str:
    """What `ps` says of a process, or "" when it cannot tell."""
    if os.name != "posix":
        return ""
    try:
        proc = subprocess.run(
            ["ps", "-o", f"{field}=", "-p", str(pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            # The same text whatever the language and the time zone of whoever asks.
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC0"},
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return " ".join(proc.stdout.split()) if proc.returncode == 0 else ""


def _process_age(pid: int) -> Optional[float]:
    """For how many seconds a process has existed, or None when it cannot be told."""
    fields = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", _ps("etime", pid))  # [[days-]hours:]minutes:seconds
    if not fields:
        return None
    days, hours, minutes, seconds = (int(value or 0) for value in fields.groups())
    return float(((days * 24 + hours) * 60 + minutes) * 60 + seconds)


def owner_is_running(owner: Dict[str, Any]) -> bool:
    """Whether the process that wrote this lock is still there. In doubt, it is."""
    pid = owner.get("pid")
    if not isinstance(pid, int) or pid == os.getpid() or not _pid_alive(pid):
        return False
    recorded = owner.get("process_start")
    if recorded:
        return process_start(pid) in ("", recorded)
    # Older versions recorded only when they took the lock: a process that started after that is another one.
    taken, age = finite_number(owner.get("acquired_at")), _process_age(pid)
    return taken is None or age is None or time.time() - age <= taken + CLOCK_MARGIN_SECONDS


def finite_number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _are_commits(raw: Any) -> bool:
    return isinstance(raw, list) and all(isinstance(sha, str) and _COMMIT_ID_RE.fullmatch(sha) for sha in raw)


def _is_base(raw: Any) -> bool:
    """A commit, or "" for what comes before the first one of the repository."""
    return isinstance(raw, str) and (not raw or bool(_COMMIT_ID_RE.fullmatch(raw)))


def _is_pending_review(raw: Any) -> bool:
    return (
        isinstance(raw, dict)
        and isinstance(raw.get("ref"), str)
        and _is_base(raw.get("base"))
        and _are_commits(raw.get("commits"))
        and _are_names(raw.get("authors"))
        and _are_names(raw.get("left", []))
    )


def _are_names(raw: Any) -> bool:
    return isinstance(raw, list) and all(isinstance(name, str) for name in raw)


def _are_marks(raw: Any) -> bool:
    return isinstance(raw, dict) and all(
        _are_commits([sha])
        and isinstance(mark, dict)
        and isinstance(mark.get("by"), str)
        and _are_names(mark.get("files"))
        for sha, mark in raw.items()
    )


def _commit_map(raw: Any) -> Dict[str, str]:
    return {ref: sha for ref, sha in raw.items() if _are_commits([sha])} if isinstance(raw, dict) else {}


def _is_open_turn(raw: Any) -> bool:
    if not isinstance(raw, dict) or not _is_base(raw.get("head")) or not isinstance(raw.get("writes"), bool):
        return False
    branches, tree, agent = raw.get("branches"), raw.get("tree"), raw.get("agent")
    return (
        _are_names(raw.get("authors"))
        and _are_names(raw.get("elsewhere", []))
        and _are_names(raw.get("worktrees", []))
        and isinstance(raw.get("ref", ""), str)
        and isinstance(raw.get("at", 0), int)
        and (branches is None or (isinstance(branches, dict) and all(map(_is_base, branches.values()))))
        and (tree is None or (isinstance(tree, dict) and all(isinstance(signature, str) for signature in tree.values())))
        and (agent is None or (isinstance(agent, dict) and isinstance(agent.get("pid"), int) and agent["pid"] > 1 and isinstance(agent.get("start"), str)))
    )


def _check_review_keys(state: Dict[str, Any]) -> None:
    """Whatever is not as this module writes it makes all of it worthless: taking a damaged record for an
    empty one would let a rejected commit pass for one that nobody has to look at."""
    pending, base, unknown = (state.get(key) for key in ("pending_reviews", "pending_review_base", "review_unknown"))
    if (
        (pending is None or (isinstance(pending, list) and all(map(_is_pending_review, pending))))
        and (base is None or _is_base(base))
        and _are_marks(state.get("commit_marks", {}))
        and (unknown is None or unknown is True or (isinstance(unknown, dict) and _commit_map(unknown) == unknown))
        and _are_commits(state.get("agent_commits", []))
        and (state.get("open_turn") is None or _is_open_turn(state["open_turn"]))
    ):
        return
    for key in REVIEW_KEYS:
        state.pop(key, None)
    state["review_unknown"] = True


def _text_of(path: pathlib.Path) -> Optional[str]:
    """What the file says, None when there is none, or "" when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ""


def _read_shared(path: pathlib.Path) -> Dict[str, Any]:
    """What the Overseer of a worktree wrote for the others: SHARED_KEYS, or `review_unknown` when it cannot be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        data = None
    shared = {key: data[key] for key in SHARED_KEYS if key in data} if isinstance(data, dict) else {"review_unknown": True}
    _check_review_keys(shared)
    for record in shared.get("pending_reviews") or []:
        if not record["ref"].startswith("refs/heads/"):
            record["ref"] = ""  # the detached HEAD of that worktree is not that of another one
    return shared


def _add_shared(state: Dict[str, Any], shared: Dict[str, Any]) -> None:
    records = state.get("pending_reviews") or []
    records = [*records, *(record for record in shared.get("pending_reviews") or [] if record not in records)]
    added = {
        "pending_reviews": records,
        "commit_marks": {**shared.get("commit_marks", {}), **state.get("commit_marks", {})},
        "approved_heads": {**_commit_map(shared.get("approved_heads")), **_commit_map(state.get("approved_heads"))},
        "agent_commits": sorted({*shared.get("agent_commits", []), *state.get("agent_commits", [])}),
        "review_unknown": shared.get("review_unknown") or state.get("review_unknown"),
        "open_turn": state.get("open_turn") or shared.get("open_turn"),
    }
    state.update({key: value for key, value in added.items() if value})


def _replace_gate(state: Dict[str, Any], records: Dict[str, Any]) -> None:
    for key in GATE_KEYS:
        state.pop(key, None)
        if key in records:
            state[key] = records[key]


SetAsideHandler = Callable[[pathlib.Path, pathlib.Path], None]


def read_json_or_set_aside(path: pathlib.Path, on_set_aside: Optional[SetAsideHandler] = None) -> Optional[Dict[str, Any]]:
    """Reads a JSON object; a file that is unreadable or not an object is moved aside
    (`<name>.corrupt-<timestamp>`) and None is returned, so a truncated state file never
    locks the user out of every command. `on_set_aside` is told the file and its new name."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    name = f"{path.name}.corrupt-{int(time.time())}"
    aside = path.with_name(name)
    copies = 1
    while aside.exists():
        copies += 1
        aside = path.with_name(f"{name}-{copies}")
    try:
        path.replace(aside)
    except OSError:
        return None
    if on_set_aside is not None:
        on_set_aside(path, aside)
    return None


class OverseerStore:
    """Manages persistent local state, cooldowns, and the repository lock in <repo>/.overseer/."""

    def __init__(self, repo_root: pathlib.Path, *, on_set_aside: Optional[SetAsideHandler] = None) -> None:
        self.repo_root = repo_root.resolve()
        refuse_links_outside(self.repo_root)
        self.root = self.repo_root / ".overseer"
        self.state_path = self.root / "state.json"
        self.lock_path = self.root / "lock.json"
        self._on_set_aside = on_set_aside
        self._guard = guard_for(self.root)

    def ensure_dirs(self) -> None:
        make_state_dir(self.root)

    def load_state(self) -> Dict[str, Any]:
        copied = True
        with self._guard.hold():
            existed = self.state_path.is_file()
            kept = copy.deepcopy(self._guard.kept_state)
            # With a copy in memory nothing is lost, and there is nothing to tell the user about.
            tell = self._on_set_aside if kept is None else None
            data = read_json_or_set_aside(self.state_path, tell) if existed else None
            if data is None and kept is not None:
                data = kept
            elif kept is None:
                # A set-aside file with no other after it: it was lost just now, or by a process that ended
                # before it wrote another.
                lost = data is None and (existed or any(self.root.glob(f"{self.state_path.name}.corrupt-*")))
                data = data or {"updated_at": time.time()}
                copied = self._apply_gate_copy(data, lost=lost)
            else:
                # Under the lock only this process writes these. A different value comes from an agent, or
                # from something it left in the verify command or in a hook.
                _replace_gate(data, kept)
        _check_review_keys(data)
        directory = git_dir(self.repo_root)
        if directory and kept is None and (not copied or data.get("review_unknown") is True):
            # It outlives the records of this worktree: deleted by hand, or with one of the same name before it.
            shared = _read_shared(_shared_file(directory))
            if shared.get("open_turn"):  # a turn there is no turn here: what is checked out may be something else
                shared["open_turn"]["shared"] = True
            _add_shared(data, shared)
        data.setdefault("schema_version", SCHEMA_VERSION)
        raw = data.get("cooldowns")
        cooldowns = {name: finite_number(until) for name, until in raw.items()} if isinstance(raw, dict) else {}
        data["cooldowns"] = {name: until for name, until in cooldowns.items() if until is not None}
        return data

    def save_state(self, state: Dict[str, Any]) -> None:
        self.ensure_dirs()
        state["schema_version"] = SCHEMA_VERSION
        state["updated_at"] = time.time()
        with self._guard.hold():
            copied, shared = self._write_gate_copy(state), self._share(state)
            # ASCII escapes, unlike atomic_write_json: `agent_paths` may hold file names that are not valid
            # UTF-8, and those can only be written, and read back unchanged, as escapes.
            atomic_write_text(self.state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")
            if self._guard.kept_state is not None:
                self._guard.kept_state = copy.deepcopy(state)
                self._guard.kept_copy, self._guard.kept_shared = copied, shared

    def _apply_gate_copy(self, state: Dict[str, Any], *, lost: bool) -> bool:
        """Takes the gate's records from the git directory, where they survive what empties `.overseer` or
        puts an old version of it back (`git clean -fdx`, `git stash`, `git reset --hard`, a pull). Returns
        whether there was a copy."""
        text = self._read_gate_copy()
        if text is None:
            # Nothing was waiting, or an older version wrote the state, or this is not a git repository.
            if lost:
                state["review_unknown"] = True
            return False
        try:
            gate = json.loads(text)
        except ValueError:
            gate = None
        if not isinstance(gate, dict):
            # state.json may be an old version of it: it does not tell either.
            gate = {**{key: state[key] for key in GATE_KEYS if key in state and key not in REVIEW_KEYS}, "review_unknown": True}
        _replace_gate(state, gate)
        return True

    def _read_gate_copy(self) -> Optional[str]:
        directory = git_dir(self.repo_root)
        return _text_of(directory / GATE_COPY_NAME) if directory else None

    def _read_own_share(self) -> Optional[str]:
        directory = git_dir(self.repo_root)
        return _text_of(_shared_file(directory)) if directory else None

    @staticmethod
    def _gate_copy_text(state: Dict[str, Any]) -> Optional[str]:
        """What the copy has to hold: None, no copy, while nothing waits."""
        gate = {key: state[key] for key in GATE_KEYS if state.get(key) not in (None, [], {})}
        return json.dumps(gate, sort_keys=True) + "\n" if gate else None

    def _write_gate_copy(self, state: Dict[str, Any]) -> Optional[str]:
        """Brings the copy up to date and returns its text. It goes before state.json: a process that ends
        between the two leaves the newer records in the copy, which is the one that counts. For the same
        reason a failure to replace an old copy cannot be passed over."""
        directory, text, current = git_dir(self.repo_root), self._gate_copy_text(state), self._read_gate_copy()
        if directory is None or text == current:
            return current
        path = directory / GATE_COPY_NAME
        if text is None:
            path.unlink()
            return None
        try:
            atomic_write_text(path, text)
        except OSError:
            if current is not None:
                raise
            return None  # a read-only git directory takes no commits either, and state.json has the records
        return text

    def _share(self, state: Dict[str, Any]) -> Optional[str]:
        """Brings what the other worktrees read up to date, and returns its text."""
        directory = git_dir(self.repo_root)
        if directory is None:
            return None
        path, shared = _shared_file(directory), {key: state[key] for key in SHARED_KEYS if state.get(key)}
        if "open_turn" in shared:
            shared["open_turn"] = {**shared["open_turn"], "tree": None}  # only its commits can come to another worktree
        text, current = json.dumps(shared, sort_keys=True) + "\n" if shared else None, _text_of(path)
        if text == current:
            return text
        try:
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(exist_ok=True)
                atomic_write_text(path, text)
        except OSError:
            if current is not None:  # as for the copy of the gate
                raise
            return None
        return text

    def _shared_by_others(self) -> Iterator[Tuple[pathlib.Path, Optional[pathlib.Path], Dict[str, Any]]]:
        """The file of each other worktree, its git directory, or None when it was removed, and what they know there.
        A file that is lost or damaged is no loss while that directory has its copy of the gate's records."""
        directory = git_dir(self.repo_root)
        if directory is None:
            return
        own = _shared_file(directory)
        common = own.parent.parent
        places: Dict[pathlib.Path, Optional[pathlib.Path]] = {path: None for path in own.parent.glob("*.json")}
        places[_shared_file(common)] = common
        places.update({own.parent / f"worktree-{linked.name}.json": linked for linked, there in _linked_worktrees(common).items() if there})
        places.pop(own, None)
        for path, place in sorted(places.items()):
            shared, copy_path = _read_shared(path), (place or path) / GATE_COPY_NAME
            if place and (not shared or "review_unknown" in shared) and copy_path.exists():
                shared = _read_shared(copy_path)
            yield path, place, shared

    def read_other_worktrees(self) -> Dict[str, Any]:
        """What the Overseers of the other worktrees shared, together: SHARED_KEYS, but for `approved_heads`
        only the commits; `open_turns`, each after the name that git has for the HEAD there ("" when the worktree
        was removed); and `review_unknown` when one of the files cannot be read."""
        together: Dict[str, Any] = {"approved_heads": set(), "open_turns": []}
        for path, place, shared in self._shared_by_others():
            together["approved_heads"].update(_commit_map(shared.pop("approved_heads", None)).values())
            turn, name = shared.pop("open_turn", None), path.stem.partition("worktree-")[2]
            if turn:
                together["open_turns"].append(("" if place is None else f"worktrees/{name}/HEAD" if name else "main-worktree/HEAD", turn))
            _add_shared(together, shared)
        return together

    def adopt_shared(self, record_of: Callable[[Dict[str, Any]], List[Dict[str, Any]]]) -> None:
        """Takes over what a worktree that was removed left waiting, which nobody else would follow; and, of a file
        that cannot be read, the doubt. If there is an Overseer in that worktree, it writes the file again.
        `record_of` makes the records of a turn that was open there."""
        with self._guard.hold():
            taken, state = [], self.load_state()
            for path, place, shared in self._shared_by_others():
                if "review_unknown" in shared or place is None:
                    turn = shared.pop("open_turn", None)
                    for record in record_of(turn) if turn else ():
                        shared["pending_reviews"] = [*(shared.get("pending_reviews") or []), record]
                        shared["agent_commits"] = [*shared.get("agent_commits", ()), *record["commits"]]
                    _add_shared(state, shared)
                    taken.append((path, place))
            if taken:
                self.save_state(state)
            for path, place in taken:
                if place is None:
                    path.unlink(missing_ok=True)
                else:  # without it the damaged copy there would tell of the same doubt again
                    path.parent.mkdir(exist_ok=True)
                    atomic_write_text(path, json.dumps({"agent_commits": []}) + "\n")

    def restore_gate(self) -> bool:
        """Writes back what somebody else deleted or changed in the gate's records while this process holds
        the repository, and returns whether there was anything to write."""
        guard = self._guard
        with guard.hold():
            kept = guard.kept_state
            if kept is None:
                return False
            # There was none of these when this process started.
            for path, _ in _links_outside(self.repo_root):
                path.unlink()
            if self.root.is_file():
                self.root.unlink()
            try:
                disk = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                disk = None
            if isinstance(disk, dict):
                damaged = any(disk.get(key) != kept.get(key) for key in GATE_KEYS)
            else:
                damaged = self.state_path.is_file() or any(kept.get(key) for key in (*GATE_KEYS, "cooldowns"))
            found = self._read_gate_copy()
            damaged = damaged or found != guard.kept_copy or self._read_own_share() != guard.kept_shared
            guard.kept_shared = self._share(kept)
            if damaged or found != self._gate_copy_text(kept):
                self.save_state(self.load_state())
            if guard.lock_depth and not self.lock_path.exists():
                self.ensure_dirs()
                with contextlib.suppress(FileExistsError):
                    self._write_lock(guard.lock_payload)
            return damaged

    def get_cooldowns(self, now: Optional[float] = None) -> Dict[str, float]:
        ts = time.time() if now is None else now
        return {name: until for name, until in self.load_state()["cooldowns"].items() if until > ts}

    def set_cooldown(self, provider: str, until_ts: float, *, login: bool = False) -> None:
        """`login`: it is not a limit, but a login that failed."""
        with self._guard.hold():
            state = self.load_state()
            state["cooldowns"][provider] = float(until_ts)
            if login:
                raw = state.get("login_failures")
                state["login_failures"] = {**(raw if isinstance(raw, dict) else {}), provider: float(until_ts)}
            self.save_state(state)

    def failed_logins(self, now: Optional[float] = None) -> Set[str]:
        """The providers in cooldown because their login failed. A later cooldown has another end."""
        raw = self.load_state().get("login_failures")
        failures = raw if isinstance(raw, dict) else {}
        return {name for name, until in self.get_cooldowns(now).items() if failures.get(name) == until}

    def clear_failed_login(self, provider: str) -> bool:
        """Lets the provider be tried again now. Returns False when its login is not what keeps it out."""
        with self._guard.hold():
            if provider not in self.failed_logins():
                return False
            state = self.load_state()
            del state["cooldowns"][provider]
            self.save_state(state)
            return True

    def clear_expired_cooldowns(self, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else now
        with self._guard.hold():
            state = self.load_state()
            cleaned = {name: until for name, until in state["cooldowns"].items() if until > ts}
            if cleaned != state["cooldowns"]:
                state["cooldowns"] = cleaned
                self.save_state(state)

    def get_agent_paths(self) -> Tuple[List[str], str]:
        """Paths the agents changed and nobody committed yet, and the HEAD they were recorded at."""
        state = self.load_state()
        raw = state.get("agent_paths")
        head = state.get("agent_paths_head")
        return (
            [p for p in raw if isinstance(p, str) and p] if isinstance(raw, list) else [],
            head if isinstance(head, str) and _COMMIT_ID_RE.fullmatch(head) else "",
        )

    def _signatures(self, key: str) -> Dict[str, str]:
        raw = self.load_state().get(key)
        return {path: value for path, value in raw.items() if isinstance(value, str)} if isinstance(raw, dict) else {}

    def get_agent_signatures(self) -> Dict[str, str]:
        """What the content of these paths was when the agents left them, as far as it was recorded."""
        return self._signatures("agent_signatures")

    def get_verify_signatures(self) -> Dict[str, str]:
        """The same of what the verify command changed, a formatter for example, and nobody committed yet."""
        return self._signatures("verify_signatures")

    def set_verify_signatures(self, signatures: Dict[str, str]) -> None:
        self._put(verify_signatures=signatures)

    def set_agent_paths(self, paths: Iterable[str], head_sha: str, signatures: Optional[Dict[str, str]] = None) -> None:
        recorded = sorted(set(paths))
        left = {path: value for path, value in (signatures or {}).items() if path in recorded}
        with self._guard.hold():
            since = self.agent_paths_since() if self.get_agent_paths()[0] else int(time.time())
            self._put(agent_paths=recorded, agent_paths_head=head_sha if recorded else "", agent_paths_at=since if recorded else None, agent_signatures=left)

    def agent_paths_since(self) -> Optional[int]:
        """When the first of these paths was recorded, or None when an older version did it."""
        since = self.load_state().get("agent_paths_at")
        return since if isinstance(since, int) else None

    def _put(self, **values: Any) -> None:
        """Saves these keys; an empty value removes the key."""
        with self._guard.hold():
            state = self.load_state()
            if all((state.get(key) or None) == (value or None) for key, value in values.items()):
                return
            for key, value in values.items():
                state.pop(key, None)
                if value:
                    state[key] = value
            self.save_state(state)

    def get_pending_reviews(self) -> List[Dict[str, Any]]:
        """The commits that no gate approved yet, one record per branch they were made on:

        `ref` is that branch ("" when only the commits still tell where they are), `base` its commit before
        the first of them ("" when that is the first one of the repository), `commits` their ids, and
        `authors` the providers that wrote them, none of which may review them. With `exact` true, what was
        made of them by an amend or a rebase is approved, and only the commits as they were still wait, with the
        files in `left`, which were not in what was approved (as in `get_commit_marks`).
        """
        return self.load_state().get("pending_reviews") or []

    def set_pending_reviews(self, records: List[Dict[str, Any]], marks: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self._put(pending_reviews=records, commit_marks=marks or {})

    def get_commit_marks(self) -> Dict[str, Dict[str, Any]]:
        """What tells the commits that wait when they come back under another id, also when git has lost them:
        `by`, who wrote it and when, `files`, each that it changes with its new content, and `partial` when they
        are not all there. All of it as digests."""
        return self.load_state().get("commit_marks") or {}

    def get_old_pending_base(self) -> Optional[str]:
        """The single base that an older version kept for the whole repository."""
        return self.load_state().get("pending_review_base")

    def drop_old_pending_base(self) -> None:
        with self._guard.hold():
            state = self.load_state()
            if "pending_review_base" in state:
                del state["pending_review_base"]
                self.save_state(state)

    def review_is_unknown(self) -> bool:
        """Whether the records of the gate were lost, and nobody noted yet which commits that touches."""
        return self.load_state().get("review_unknown") is True

    def get_unknown_heads(self) -> Dict[str, str]:
        """Where each branch was when those records were lost: up to there any commit may be a rejected one."""
        return _commit_map(self.load_state().get("review_unknown"))

    def set_unknown_heads(self, heads: Dict[str, str]) -> None:
        self._put(review_unknown=heads)

    def get_approved_heads(self) -> Dict[str, str]:
        """Per branch, the last approved commit, kept while anything still waits elsewhere."""
        return _commit_map(self.load_state().get("approved_heads"))

    def set_approved_heads(self, heads: Dict[str, str]) -> None:
        self._put(approved_heads=heads)

    def get_unpushed_heads(self) -> Dict[str, str]:
        """Per branch, the approved commit that a push should have published and did not."""
        return _commit_map(self.load_state().get("unpushed_heads"))

    def set_unpushed_head(self, ref: str, sha: str) -> None:
        with self._guard.hold():
            heads = self.get_unpushed_heads()
            heads.pop(ref, None)
            self._put(unpushed_heads={**heads, ref: sha} if sha else heads)

    def get_agent_commits(self) -> List[str]:
        """Commits that Overseer or an agent made and that were not published, as far as it knows."""
        return self.load_state().get("agent_commits") or []

    def set_agent_commits(self, commits: Iterable[str]) -> None:
        self._put(agent_commits=sorted(set(commits)))

    def get_unapproved_authors(self) -> List[str]:
        """Providers that wrote what is still uncommitted; those of the commits are in their records."""
        raw = self.load_state().get("unapproved_authors")
        return sorted({p for p in raw if isinstance(p, str) and p}) if isinstance(raw, list) else []

    def set_unapproved_authors(self, providers: Iterable[str]) -> None:
        self._put(unapproved_authors=sorted(set(providers)))

    def get_open_turn(self) -> Optional[Dict[str, Any]]:
        """The turn, or the commit of Overseer's own, that began and whose results are not recorded yet:

        `ref`, the branch, `head`, `branches` (also those of remotes) and `tree` (the signature of each uncommitted
        path) are what they were before it, `elsewhere` the branches that other worktrees had checked out, `authors`
        who would have written what is new, `writes` whether it was allowed to, and `at` when it began. `worktrees`
        are those (see `other_worktrees`). `shared` is true for the turn of a worktree that had the name of this one.
        `agent` has the `pid` of the process that works in it and its `start`, once it runs.
        """
        return self.load_state().get("open_turn")

    def set_open_turn(self, turn: Optional[Dict[str, Any]]) -> None:
        self._put(open_turn=turn)

    def read_lock(self) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(self.lock_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @contextlib.contextmanager
    def acquire_lock(self) -> Iterator[Dict[str, Any]]:
        """Holds the repository for this process, or raises LockHeldError.

        Reentrant: the loop takes it for all its steps, and the turns inside only count, so the end of a
        turn does not release what the loop holds.
        """
        self.ensure_dirs()
        guard = self._guard
        with guard.hold():
            if not guard.lock_depth:
                guard.lock_payload = self._create_lock()
            guard.lock_depth += 1
        try:
            with guard.hold():
                if guard.kept_state is None:
                    guard.kept_state, guard.kept_copy, guard.kept_shared = self.load_state(), self._read_gate_copy(), self._read_own_share()
                    self.restore_gate()  # when a file was damaged, so that the next process knows it too
            yield guard.lock_payload
        finally:
            with guard.hold():
                guard.lock_depth -= 1
                if not guard.lock_depth:
                    with contextlib.suppress(OSError):
                        self.restore_gate()
                    guard.kept_state = None
                    stays, guard.leaves_lock = guard.leaves_lock, False
                    # Somebody may have deleted the file, and another process have made its own.
                    if not stays and self.read_lock() == guard.lock_payload:
                        with contextlib.suppress(OSError):
                            self.lock_path.unlink()

    def leave_lock(self) -> None:
        """This process becomes another Overseer, which takes the lock for its own. Until then nobody else gets in."""
        self._guard.leaves_lock = True

    def _create_lock(self) -> Dict[str, Any]:
        payload = {
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "acquired_at": time.time(),
            "process_start": process_start(os.getpid()),
        }
        for _ in range(LOCK_ATTEMPTS):
            try:
                self._write_lock(payload)
            except FileExistsError:
                owner = self.read_lock()
                if owner is None:
                    # Damaged, or, where the guard cannot keep processes apart, not written yet.
                    time.sleep(0.05)
                    owner = self.read_lock() or {}
                if owner_is_running(owner):
                    raise LockHeldError(
                        f"Overseer is already running in this repo (PID {owner['pid']}, host {owner.get('hostname')}). "
                        f"If it is not, delete {self.lock_path}"
                    ) from None
                # Left by a process that was killed. Under the guard nobody else can have replaced it since.
                try:
                    self.lock_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    raise LockHeldError(f"the lock of this repo cannot be replaced: {exc}") from exc
                continue
            return payload
        raise LockHeldError("another Overseer is starting in this repo: try again")

    def _write_lock(self, payload: Dict[str, Any]) -> None:
        fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
