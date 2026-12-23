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
STATE_FILES = (
    ".gitignore",
    "agy_usage_cache.json",
    "agy_usage_cache.tmp",
    "answers.json",
    "answers.lock",
    "lock.json",
    "overseer-answers.json",
    "runs",
    "session.json",
    "state.json",
)
# The keys of state.json that decide what is reviewed and pushed. Only the holder of the repository lock
# writes them, and they have a copy in the git directory (GATE_COPY_NAME).
REVIEW_KEYS = ("pending_reviews", "pending_review_base", "review_unknown", "approved_heads", "unpushed_heads", "agent_commits", "open_turn")
GATE_KEYS = (*REVIEW_KEYS, "agent_paths", "agent_paths_head", "agent_signatures", "unapproved_authors")
GATE_COPY_NAME = "overseer-gate.json"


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
        # The state, and the text of the copy in the git directory, as this process last read or wrote them
        # while it holds the repository lock.
        self.kept_state: Optional[Dict[str, Any]] = None
        self.kept_copy: Optional[str] = None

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


def _process_start(pid: int) -> str:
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
        return _process_start(pid) in ("", recorded)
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
        and isinstance(raw.get("authors"), list)
        and all(isinstance(name, str) for name in raw["authors"])
    )


def _commit_map(raw: Any) -> Dict[str, str]:
    return {ref: sha for ref, sha in raw.items() if _are_commits([sha])} if isinstance(raw, dict) else {}


def _is_open_turn(raw: Any) -> bool:
    if not isinstance(raw, dict) or not _is_base(raw.get("head")) or not isinstance(raw.get("writes"), bool):
        return False
    authors, branches, tree = raw.get("authors"), raw.get("branches"), raw.get("tree")
    return (
        isinstance(authors, list)
        and all(isinstance(name, str) for name in authors)
        and (branches is None or (isinstance(branches, dict) and all(map(_is_base, branches.values()))))
        and (tree is None or (isinstance(tree, dict) and all(isinstance(signature, str) for signature in tree.values())))
    )


def _check_review_keys(state: Dict[str, Any]) -> None:
    """Whatever is not as this module writes it makes all of it worthless: taking a damaged record for an
    empty one would let a rejected commit pass for one that nobody has to look at."""
    pending, base, unknown = (state.get(key) for key in ("pending_reviews", "pending_review_base", "review_unknown"))
    if (
        (pending is None or (isinstance(pending, list) and all(map(_is_pending_review, pending))))
        and (base is None or _is_base(base))
        and (unknown is None or unknown is True or (isinstance(unknown, dict) and _commit_map(unknown) == unknown))
        and _are_commits(state.get("agent_commits", []))
        and (state.get("open_turn") is None or _is_open_turn(state["open_turn"]))
    ):
        return
    for key in REVIEW_KEYS:
        state.pop(key, None)
    state["review_unknown"] = True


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
                self._apply_gate_copy(data, lost=lost)
            else:
                # Under the lock only this process writes these. A different value comes from an agent, or
                # from something it left in the verify command or in a hook.
                _replace_gate(data, kept)
        _check_review_keys(data)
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
            copied = self._write_gate_copy(state)
            # ASCII escapes, unlike atomic_write_json: `agent_paths` may hold file names that are not valid
            # UTF-8, and those can only be written, and read back unchanged, as escapes.
            atomic_write_text(self.state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")
            if self._guard.kept_state is not None:
                self._guard.kept_state = copy.deepcopy(state)
                self._guard.kept_copy = copied

    def _apply_gate_copy(self, state: Dict[str, Any], *, lost: bool) -> None:
        """Takes the gate's records from the git directory, where they survive what empties `.overseer` or
        puts an old version of it back (`git clean -fdx`, `git stash`, `git reset --hard`, a pull)."""
        text = self._read_gate_copy()
        if text is None:
            # Nothing was waiting, or an older version wrote the state, or this is not a git repository.
            if lost:
                state["review_unknown"] = True
            return
        try:
            gate = json.loads(text)
        except ValueError:
            gate = None
        if not isinstance(gate, dict):
            # state.json may be an old version of it: it does not tell either.
            gate = {**{key: state[key] for key in GATE_KEYS if key in state and key not in REVIEW_KEYS}, "review_unknown": True}
        _replace_gate(state, gate)

    def _read_gate_copy(self) -> Optional[str]:
        """The text of the copy, None when there is none, or "" when it cannot be read."""
        directory = git_dir(self.repo_root)
        try:
            return (directory / GATE_COPY_NAME).read_text(encoding="utf-8") if directory else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return ""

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
            damaged = damaged or found != guard.kept_copy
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

    def get_agent_signatures(self) -> Dict[str, str]:
        """What the content of these paths was when the agents left them, as far as it was recorded."""
        raw = self.load_state().get("agent_signatures")
        return {path: value for path, value in raw.items() if isinstance(value, str)} if isinstance(raw, dict) else {}

    def set_agent_paths(self, paths: Iterable[str], head_sha: str, signatures: Optional[Dict[str, str]] = None) -> None:
        recorded = sorted(set(paths))
        left = {path: value for path, value in (signatures or {}).items() if path in recorded}
        self._put(agent_paths=recorded, agent_paths_head=head_sha if recorded else "", agent_signatures=left)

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
        made of them by an amend or a rebase is approved, and only the commits as they were still wait.
        """
        return self.load_state().get("pending_reviews") or []

    def set_pending_reviews(self, records: List[Dict[str, Any]]) -> None:
        self._put(pending_reviews=records)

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

        `head`, `branches` (also those of remotes) and `tree` (the signature of each uncommitted path) are what
        they were before it, `authors` who would have written what is new, and `writes` whether it was allowed to.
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
                    guard.kept_state, guard.kept_copy = self.load_state(), self._read_gate_copy()
                    self.restore_gate()  # when a file was damaged, so that the next process knows it too
            yield guard.lock_payload
        finally:
            with guard.hold():
                guard.lock_depth -= 1
                if not guard.lock_depth:
                    with contextlib.suppress(OSError):
                        self.restore_gate()
                    guard.kept_state = None
                    # Somebody may have deleted the file, and another process have made its own.
                    if self.read_lock() == guard.lock_payload:
                        with contextlib.suppress(OSError):
                            self.lock_path.unlink()

    def _create_lock(self) -> Dict[str, Any]:
        payload = {
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "acquired_at": time.time(),
            "process_start": _process_start(os.getpid()),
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
