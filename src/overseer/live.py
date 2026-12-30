"""What a running Overseer and the panel tell each other.

Overseer says what it does in `<repo>/.overseer/live.json`. What the user says in the panel goes the other way through
files outside the repository: what an agent may write in there must not pass for a word of the user.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import os
import pathlib
import secrets
import threading
import time
from typing import Any, Deque, Dict, Iterable, List, Optional

from .specialists import EFFORTS, SPECIALISTS
from .state import atomic_write_json, encodable, private_dir, process_start

LIVE_NAME = "live.json"
LIVE_SCHEMA = 1
MAX_EVENTS = 60
MAX_PROJECTS = 40
# What the panel may ask of a running Overseer. Each is also a command of the terminal.
REQUESTS = ("prompt", "steer", "pause", "resume", "stop", "always", "renew")
MAX_PROMPT_CHARS = 20_000
# A request that nobody took: the Overseer it was for has ended. It must not reach one that starts much later.
REQUEST_SECONDS = 120.0


def user_state_dir() -> Optional[pathlib.Path]:
    """Where Overseer keeps what is of the user and not of one repository, or None when there is no home."""
    base = os.environ.get("XDG_STATE_HOME", "")
    if base and os.path.isabs(base):
        return pathlib.Path(base) / "overseer"
    home = pathlib.Path(os.path.expanduser("~"))
    return home / ".local" / "state" / "overseer" if home.is_dir() else None


def project_id(repo_root: pathlib.Path) -> str:
    return hashlib.sha256(os.fsencode(str(repo_root.resolve()))).hexdigest()[:16]


_WORKTREE_OF: Dict[pathlib.Path, pathlib.Path] = {}  # a worktree that a run made for one more agent -> the project


def works_for(worktree: pathlib.Path, project: pathlib.Path) -> None:
    """From here on that worktree has the stories, the team and the messages of the project, and only its own requests."""
    _WORKTREE_OF[worktree.resolve()] = project.resolve()


def project_dir(repo_root: pathlib.Path) -> Optional[pathlib.Path]:
    base, root = user_state_dir(), repo_root.resolve()
    return base / "projects" / project_id(_WORKTREE_OF.get(root, root)) if base else None


def _inbox(repo_root: pathlib.Path) -> Optional[pathlib.Path]:
    root = repo_root.resolve()
    directory = root.parent if root in _WORKTREE_OF else project_dir(root)
    return directory / "inbox" if directory else None


def read_json(path: Optional[pathlib.Path]) -> Any:
    """The content, or None. Unlike the stores, it never moves a damaged file: the panel only looks."""
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError, RecursionError):
        return None


def keep_json(path: Optional[pathlib.Path], data: Any) -> None:
    """Writes a file of the user where nobody else can read it. Without a home directory there is no `path`, and nothing to keep it in."""
    if path is None:
        raise OSError("there is no home directory to keep this in")
    base = user_state_dir()
    for folder in reversed([p for p in path.parents if base in (p, *p.parents)] or [path.parent]):
        private_dir(folder)
    atomic_write_json(path, data)


# --- The projects that the panel lists ---------------------------------------------------------------------------


def known_projects() -> List[pathlib.Path]:
    """The repositories where Overseer ran, the last one first. One that is gone is left out."""
    base = user_state_dir()
    data = read_json(base / "projects.json" if base else None)
    paths = [pathlib.Path(p) for p in data if isinstance(p, str)] if isinstance(data, list) else []
    return [p for p in paths if p.is_absolute() and p.is_dir()]


def _save_projects(paths: Iterable[pathlib.Path]) -> None:
    base = user_state_dir()
    if base:
        keep_json(base / "projects.json", [str(p) for p in paths][:MAX_PROJECTS])


def remember_project(repo_root: pathlib.Path) -> None:
    root = repo_root.resolve()
    before = known_projects()
    if before[:1] != [root]:
        with contextlib.suppress(OSError):  # only the list of the panel
            _save_projects([root, *(p for p in before if p != root)])


def forget_project(repo_root: pathlib.Path) -> None:
    _save_projects(p for p in known_projects() if p != repo_root)


# --- Model and effort that the user chose for an agent in a role ---------------------------------------------------

Tuning = Dict[str, Dict[str, Dict[str, str]]]  # provider -> role -> {"model": ..., "effort": ...}


def load_tuning(repo_root: pathlib.Path) -> Tuning:
    directory = project_dir(repo_root)
    data = read_json(directory / "tuning.json" if directory else None)
    found: Tuning = {}
    for provider, roles in data.items() if isinstance(data, dict) else ():
        for role, choice in roles.items() if isinstance(roles, dict) else ():
            if role in SPECIALISTS and isinstance(choice, dict):
                kept = {k: v for k, v in choice.items() if k in ("model", "effort") and isinstance(v, str) and v}
                if kept.get("effort") and kept["effort"] not in EFFORTS:
                    del kept["effort"]
                if kept:
                    found.setdefault(provider, {})[role] = kept
    return found


def save_tuning(repo_root: pathlib.Path, provider: str, role: str, choice: Dict[str, str]) -> Tuning:
    """Records the choice for one role, or for every role with "*". An empty value goes back to the default."""
    directory = project_dir(repo_root)
    tuning = load_tuning(repo_root)
    roles = tuning.setdefault(provider, {})
    for name in SPECIALISTS if role == "*" else (role,):
        roles[name] = {k: v for k, v in {**roles.get(name, {}), **choice}.items() if v}
    kept = {p: {r: c for r, c in given.items() if c} for p, given in tuning.items()}
    keep_json(directory / "tuning.json" if directory else None, {p: given for p, given in kept.items() if given})
    return load_tuning(repo_root)


# --- What the user asks in the panel -------------------------------------------------------------------------------


def send_request(repo_root: pathlib.Path, kind: str, *, text: str = "", to: str = "", role: str = "", about: str = "") -> str:
    """Leaves a request for the Overseer that runs in the repository, and returns its id. `about` is a message of the user."""
    inbox = _inbox(repo_root)
    if kind not in REQUESTS or inbox is None:
        raise ValueError(f"unknown request: {kind}")
    # By name they are in the order in which they were made.
    name = f"{time.time_ns():020d}-{secrets.token_hex(4)}"
    keep_json(inbox / f"{name}.json", {"id": name, "kind": kind, "text": encodable(text)[:MAX_PROMPT_CHARS], "to": to, "role": role, "about": about, "at": time.time()})
    return name


def take_requests(repo_root: pathlib.Path) -> List[Dict[str, Any]]:
    """The requests that wait, oldest first. Each is returned once; those that got old are dropped."""
    inbox = _inbox(repo_root)
    taken: List[Dict[str, Any]] = []
    if inbox is None:
        return taken
    for path in sorted(inbox.glob("*.json")):
        data = read_json(path)
        try:
            path.unlink()
        except OSError:
            continue  # it would be taken again and again
        if isinstance(data, dict) and data.get("kind") in REQUESTS and isinstance(data.get("at"), (int, float)):
            if abs(time.time() - data["at"]) <= REQUEST_SECONDS:
                taken.append({**data, **{k: str(data.get(k) or "") for k in ("id", "text", "to", "role", "about")}})
    return taken


class QueuedPrompt(str):
    """A prompt that waits for the next step, and which agent and role the user wants for it."""

    to: str = ""
    role: str = ""
    id: str = ""  # among the messages of the user
    story: int = 0  # the one that its agent was at when the user wrote it

    @classmethod
    def of(cls, text: str, *, to: str = "", role: str = "", id: str = "", story: int = 0) -> "QueuedPrompt":
        prompt = cls(text)
        prompt.to, prompt.role, prompt.id, prompt.story = to, role, id, story
        return prompt


# --- What Overseer tells the panel ---------------------------------------------------------------------------------


class LiveStatus:
    """Writes `live.json`. A panel is optional, so no error in here may stop a turn."""

    def __init__(self, state_dir: pathlib.Path, version: str) -> None:
        self._path = state_dir / LIVE_NAME
        self._lock = threading.Lock()
        self._events: Deque[Dict[str, Any]] = collections.deque(maxlen=MAX_EVENTS)
        self._cause: Optional[Dict[str, Any]] = None  # why it ends, once that is known
        self._told: Dict[str, Any] = {"schema": LIVE_SCHEMA, "version": version, "phase": "idle", "comments": True}  # one without `comments` drops those of a story when it writes the list
        self._on = False
        before = read_json(self._path)
        took = before.get("checks_took") if isinstance(before, dict) else None
        if isinstance(took, (int, float)):  # the next run says how long to expect, too
            self._told["checks_took"] = took

    def start(self) -> None:
        with self._lock:
            self._on = True
            self._events.clear()
            self._cause = None
            self._told.update(pid=os.getpid(), process_start=process_start(os.getpid()), phase="starting", since=time.time(), began=time.time())
            for name in ("provider", "role", "detail", "gate", "turn", "log", "why", "step", "max_steps", "goal", "loop", "command", "ended", "pausing", "always", "until", "cause", "stories", "story", "ahead", "copies", "place", "away", "moves", "ci", "hands", "held", "asked", "renews", "renewing"):
                self._told.pop(name, None)
            self._write()

    def tell(self, **what: Any) -> None:
        """Changes some of what is told. A new phase begins now."""
        with self._lock:
            if "phase" in what:
                what.setdefault("since", time.time())
            self._told.update(what)
            self._write()

    def checks_took(self, seconds: float) -> None:
        self.tell(checks_took=round(seconds, 1))

    def note(self, text: str, kind: str, about: str = "") -> None:
        """Something that Overseer also said in the terminal. Older versions told no `about`, and other words."""
        with self._lock:
            self._events.append({"at": time.time(), "kind": kind, "about": about, "text": text[:600]})
            self._write()

    def ends(self, why: str = "") -> None:
        """It ends for this, or for what was told last. What is told from here on only says how."""
        with self._lock:
            self._cause = {"at": time.time(), "kind": "warn", "about": "", "text": why} if why else self._last()

    def _last(self) -> Optional[Dict[str, Any]]:
        return next((event for event in reversed(self._events) if event["about"] not in ("agent", "step")), None)

    def end(self) -> None:
        with self._lock:
            self._told.update(phase="idle", since=time.time(), ended=self._cause or self._last())
            self._write()
            self._on = False

    def leave(self) -> None:
        """It does not end: another Overseer takes its place, and tells the rest."""
        with self._lock:
            self._on = False

    def _write(self) -> None:
        # Not when an agent deleted the directory: it is made again with the mode and the .gitignore that it needs. Nor
        # when it put a link in its place, which leads out of the repository.
        if self._on and self._path.parent.is_dir() and not self._path.parent.is_symlink():
            with contextlib.suppress(OSError, ValueError):
                atomic_write_json(self._path, {**self._told, "events": list(self._events), "updated_at": time.time()})
