"""A newer Overseer than the one that runs: how the panel hears of it, takes it when the user says so, and has the runs go
on with it."""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from importlib import metadata
from typing import Any, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Tuple

from . import __version__
from .live import LIVE_NAME, keep_json, read_json, user_state_dir
from .quotas import end_queries
from .state import _ps

PACKAGE = pathlib.Path(__file__).resolve().parent
DISTRIBUTION = "overseer-cli"
PLACE = "https://github.com/paulohvfs/overseer"
LATEST = "https://api.github.com/repos/paulohvfs/overseer/releases/latest"
OFF = "OVERSEER_NO_UPDATE_CHECK"
UPDATED_FROM = "OVERSEER_UPDATED_FROM"  # told to the panel that takes the place of this one
LEFT_BY_RUN = "OVERSEER_LEFT_BY_RUN"  # and to the run that does: what the older one left to it
LOOK_SECONDS = 6 * 3600.0
RETRY_SECONDS = 900.0
FOLLOW_SECONDS = 2.0
COMMAND_SECONDS = 300
MAX_ANSWER_BYTES = 1_000_000
MAX_NEWS_CHARS = 40_000
UNHEARD_SECONDS = 60.0
_VERSION = re.compile(r"v?(\d+(?:\.\d+){0,3})(?:[-.]?([a-z]+)\.?(\d*))?", re.I)


class CannotUpdate(Exception):
    """What to tell the user."""


class Way(NamedTuple):
    """How this Overseer was installed, as far as it can be told."""

    folder: Optional[pathlib.Path]  # the checkout
    commands: Tuple[Tuple[str, ...], ...]  # what brings it up to date
    alone: bool  # whether the panel may run them


def installed(package: pathlib.Path = PACKAGE) -> str:
    """The version of the files, which may have changed since this program was started from them."""
    try:
        found = re.search(r'^__version__ = "([\w.+-]{1,40})"', (package / "__init__.py").read_text(encoding="utf-8"), re.M)
    except (OSError, ValueError):
        return ""
    return found.group(1) if found else ""


def order(version: str) -> Tuple[Any, ...]:
    """To compare versions: 0.16.0-preview2 comes after 0.15.0, and before 0.16.0. What is no version comes first."""
    found = _VERSION.fullmatch(version.strip())
    if not found:
        return ((), 0, "", 0)
    numbers = tuple(int(n) for n in found.group(1).split("."))
    return ((*numbers, *(0,) * (4 - len(numbers))), 0 if found.group(2) else 1, (found.group(2) or "").lower(), int(found.group(3) or 0))


def _fetch(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "overseer", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=10) as reply:
        return json.loads(reply.read(MAX_ANSWER_BYTES))


def way_of(package: pathlib.Path = PACKAGE) -> Way:
    unknown = Way(None, (), False)
    try:
        found = metadata.distribution(DISTRIBUTION)
        source = json.loads(found.read_text("direct_url.json") or "{}")
        url, editable = str(source.get("url") or ""), (source.get("dir_info") or {}).get("editable") is True
        folder = pathlib.Path(urllib.request.url2pathname(url[len("file://") :])) if url.startswith("file://") else None
        ours = folder / "src" / "overseer" if folder and editable else pathlib.Path(str(found.locate_file("overseer")))
        if not folder or not (folder / ".git").exists() or not ours.is_dir() or not ours.samefile(package):
            return unknown
    except (metadata.PackageNotFoundError, OSError, ValueError, AttributeError, TypeError):
        return unknown
    pull = ("git", "-C", str(folder), "pull", "--ff-only")
    if editable:
        return Way(folder, (pull,), True)
    pipx = shutil.which("pipx") if (pathlib.Path(sys.prefix) / "pipx_metadata.json").is_file() else None
    if pipx:
        return Way(folder, (pull, ("pipx", "upgrade", pathlib.Path(sys.prefix).name)), True)
    return Way(folder, (pull, (sys.executable, "-m", "pip", "install", str(folder))), False)


def _run(command: Iterable[str]) -> str:
    """What the command says. It asks nothing: nobody sits at a terminal."""
    try:
        done = subprocess.run(
            list(command), capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=COMMAND_SECONDS, cwd=str(PACKAGE.parent), env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CannotUpdate(str(exc)) from exc
    if done.returncode:
        said = [line.strip() for line in (done.stderr or done.stdout).splitlines() if line.strip()]
        raise CannotUpdate(" ".join(said[-3:])[:600] or f"{shlex.join(command)} failed")
    return done.stdout


def _starts() -> None:
    """The panel gives its place to the new version only when that one can run here."""
    try:
        said = _run([sys.executable, "-c", "import overseer.cli, overseer.tell; print(overseer.__version__)"]).strip()
    except CannotUpdate as exc:
        raise CannotUpdate(f"The new version does not start: {exc}") from exc
    if said != installed():
        raise CannotUpdate(f"Python finds {said or 'no version'} here, and not {installed()}.")


def restart(**told: str) -> None:
    """This process becomes the version that is installed now, with the same arguments and the same terminal. `told` goes into its
    environment."""
    end_queries()
    os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, **told})


def takes_over() -> bool:
    """Whether the version that is installed now starts here, and takes what a run leaves to it."""
    try:
        return _run([sys.executable, "-c", "import overseer.tell, overseer.updates; print(overseer.updates.LEFT_BY_RUN)"]).strip() == LEFT_BY_RUN
    except CannotUpdate:
        return False


def news(text: str, since: str, until: str) -> str:
    """The parts of a changelog about what came after `since`, up to `until`."""
    parts = re.split(r"^(?=## )", text, flags=re.M)[1:]
    titles = [re.match(r"## \[?([^\]\s]+)", part) for part in parts]
    told = [part.strip() for part, title in zip(parts, titles) if title and order(since) < order(title.group(1)) <= order(until)]
    if not told and parts and "unreleased" in parts[0].splitlines()[0].lower():
        told = [parts[0].strip()]
    return "\n\n".join(told)[:MAX_NEWS_CHARS]


class Updates:
    """What the panel knows of newer versions, and does about them."""

    def __init__(self, fetch: Callable[[str], Any] = _fetch, package: pathlib.Path = PACKAGE) -> None:
        base = user_state_dir()
        self._path = base / "updates.json" if base else None
        self._fetch, self._package = fetch, package
        self._lock = threading.Lock()
        self._kept: Dict[str, Any] = {}
        self._busy = False
        self._trouble = ""
        self._by_panel: Dict[int, bool] = {}  # by process: it was started from a page and has no terminal
        self.leave: Optional[Callable[[], None]] = None  # closes this panel, to be started again
        self.again = False
        kept = read_json(self._path)
        if isinstance(kept, dict):
            self._kept = kept

    def _keep(self, **changed: Any) -> None:
        with self._lock:
            self._kept.update(changed)
            with contextlib.suppress(OSError):
                keep_json(self._path, self._kept)

    # --- What there is

    def look(self, now: Optional[float] = None) -> None:
        """Asks GitHub for the last release, some times a day at most. No answer is no news."""
        now = time.time() if now is None else now
        due = self._kept.get("next_look")
        if os.environ.get(OFF) or (isinstance(due, (int, float)) and now < due <= now + LOOK_SECONDS):
            return
        try:
            told = self._fetch(LATEST)
            version, page = str(told["tag_name"]).lstrip("v"), str(told.get("html_url") or "")
            if not order(version)[0]:
                raise ValueError(version)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._keep(next_look=now + RETRY_SECONDS)
            return
        self._keep(next_look=now + LOOK_SECONDS, release={"version": version, "page": page if page.startswith(f"{PLACE}/") else PLACE, "text": str(told.get("body") or "")[:MAX_NEWS_CHARS]})

    def _release(self) -> Dict[str, str]:
        """The last release, when it is newer than what is installed."""
        found = self._kept.get("release")
        if os.environ.get(OFF) or not isinstance(found, dict) or not isinstance(found.get("version"), str) or order(found["version"]) <= max(order(installed(self._package)), order(__version__)):
            return {}
        return {name: str(found.get(name) or "") for name in ("version", "page", "text")}

    def older_runs(self, projects: Iterable[Any]) -> List[Any]:
        """The runs that go on until somebody ends them, with a version that is not the one of this panel. A run in a
        terminal is not among them: nobody else can start it there again."""
        return [project for project, live in self._endless(projects) if live.get("version") != __version__]

    def _endless(self, projects: Iterable[Any]) -> List[Tuple[Any, Dict[str, Any]]]:
        """With what they tell."""
        found = []
        for project in projects:
            live = read_json(project.state_dir / LIVE_NAME)
            if isinstance(live, dict) and live.get("always") and live.get("loop") and project.running() and self._started_here(live.get("pid")):
                found.append((project, live))
        return found

    def _started_here(self, pid: Any) -> bool:
        if not isinstance(pid, int):
            return False
        if pid not in self._by_panel:
            self._by_panel[pid] = "overseer.tell" in _ps("command", pid)
        return self._by_panel[pid]

    def told(self, projects: Iterable[Any]) -> Optional[Dict[str, Any]]:
        """What the page says about it, or nothing. `runs` are those that come along, and `meanwhile` is whether their agents work on."""
        def those(some: Iterable[Tuple[Any, Any]]) -> Dict[str, Any]:
            found = list(some)
            return {"runs": [project.config().project_name for project, _ in found], "meanwhile": all(live.get("renews") and live.get("hands") for _, live in found)}

        projects = list(projects)
        ready, release = installed(self._package), self._release()
        going_on = [(p, {**(read_json(p.state_dir / LIVE_NAME) or {}), "renews": self._renewing()[p.id].get("way") == "renew"}) for p in projects if p.id in self._renewing()]
        what: Dict[str, Any] = {"busy": self._busy, "trouble": self._trouble, "from": __version__}
        if ready and ready != __version__:
            return {**what, "kind": "ready", "to": ready, **those(self._endless(projects))}
        if release:
            way = way_of(self._package)
            commands = " && ".join(shlex.join(command) for command in way.commands) or f"See {PLACE}#install"
            return {**what, "kind": "release", "to": release["version"], "page": release["page"], "alone": way.alone, "command": commands, **those(self._endless(projects) if way.alone else [])}
        if going_on:
            return {**what, "kind": "renewing", "to": __version__, **those(going_on)}
        older = [(project, live) for project, live in self._endless(projects) if live.get("version") != __version__]
        if older or self._trouble:
            return {**what, "kind": "runs", "to": __version__, **those(older)}
        return None

    def news(self) -> Dict[str, str]:
        ready, release = installed(self._package), self._release()
        if release and ready == __version__:
            return {"version": release["version"], "text": release["text"], "page": release["page"]}
        text = ""
        with contextlib.suppress(OSError, ValueError):  # only a checkout has it
            text = news((self._package.parents[1] / "CHANGELOG.md").read_text(encoding="utf-8"), __version__, ready)
        return {"version": ready, "text": text, "page": ""}

    # --- What is done about it

    def take(self, projects: Iterable[Any]) -> None:
        """Installs what is new and gives the place of this panel to it. When that was done already, it is for the runs."""
        projects = list(projects)
        with self._lock:
            if self._busy:
                return
            self._busy, self._trouble = True, ""
        if installed(self._package) == __version__ and not self._release():
            self.bring_along(projects)
            self._busy = False
            return
        threading.Thread(target=self._take, name="overseer-update", daemon=True).start()

    def _take(self) -> None:
        try:
            if installed(self._package) == __version__:
                self._install()
            _starts()
            self.again = True
            if self.leave:
                self.leave()
        except CannotUpdate as exc:
            self._trouble, self._busy = str(exc), False

    def _install(self) -> None:
        way = way_of(self._package)
        if not way.alone or way.folder is None:
            raise CannotUpdate("Overseer cannot tell how it was installed here.")
        if _run(["git", "-C", str(way.folder), "status", "--porcelain", "--untracked-files=no"]).strip():
            raise CannotUpdate(f"{way.folder} has changes that are not committed. Commit them, or take them out, and try again.")
        for command in way.commands:
            _run(command)
        if installed(self._package) == __version__:
            raise CannotUpdate(f"{way.folder} has nothing newer on the branch that is checked out.")

    # --- The runs

    def _renewing(self) -> Dict[str, Any]:
        found = self._kept.get("renew")
        return found if isinstance(found, dict) else {}

    def bring_along(self, projects: Iterable[Any]) -> None:
        """The runs that still have an older version get this one. The panel that has just taken the place of the older one finds them
        itself: that one has their version, and until it is gone it would take them off any list as done."""
        self._keep(renew={**self._renewing(), **{p.id: {"pid": 0, "at": 0.0, "heard": False} for p in self.older_runs(projects)}})

    def follow(self, projects: Iterable[Any]) -> None:
        """Has each of these runs give its place to the version of this panel (see `overseer.tell`). One that cannot do that ends after
        its step, and is started again. One that the user stopped, paused, or let go on, meanwhile is left alone."""
        waiting = self._renewing()
        if not waiting:
            return
        left = {}
        for project in projects:
            about = waiting.get(project.id)
            if isinstance(about, dict):
                try:
                    more = self._next(project, about)
                except Exception as exc:  # the run of one project must not keep the others waiting
                    self._trouble, more = f"{project.config().project_name} did not start again: {exc}", None
                if more:
                    left[project.id] = more
        if left != waiting:
            self._keep(renew=left)

    @staticmethod
    def _next(project: Any, about: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """What is still to do about this run, or None."""
        live = read_json(project.state_dir / LIVE_NAME)
        if not isinstance(live, dict):
            return None
        heard = bool(live.get("renewing")) if about.get("way") == "renew" else live.get("pausing") == "pause"
        if project.running():
            if live.get("version") == __version__ or not live.get("always"):
                return None
            if about.get("pid") != live.get("pid"):
                if about.get("pid"):
                    return None  # another one, which somebody else started
                way = "renew" if live.get("renews") else "pause"
                project.control(way)
                return {"pid": live.get("pid"), "at": time.time(), "heard": False, "way": way}
            if about.get("heard"):
                return dict(about) if heard else None
            return {**about, "heard": heard} if heard or time.time() - float(about.get("at") or 0) < UNHEARD_SECONDS else None
        if about.get("pid") != live.get("pid") or not heard:
            return None
        project.begin("" if live.get("stories") else str(live.get("goal") or ""), None, True, way="stories" if live.get("stories") else "")
        return None

    def keep_looking(self, projects: Callable[[], Iterable[Any]], closed: threading.Event) -> None:
        while not closed.wait(FOLLOW_SECONDS):
            self.look()
            with contextlib.suppress(Exception):
                self.follow(projects())
