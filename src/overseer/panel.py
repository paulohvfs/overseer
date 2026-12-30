"""The panel: a page on this machine that shows what every Overseer does, agent by agent, and takes the user's word to them.

It reads what Overseer leaves in the repositories, so it also shows one that was already running. It is a process of its own:
opening, closing or losing it changes nothing in the work.
"""

from __future__ import annotations

import contextlib
import hmac
import http.server
import io
import itertools
import json
import mimetypes
import os
import pathlib
import re
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple

from . import __version__, connections, resets, tell
from .about import Models, Text, extras_of, instructions_of, models_of, read_text, skills_of
from .accounts import account_of, end_plan, ended_plans, login_answered, login_command, lost_logins, measured_as, renew_plan
from .activity import ASSET_SUFFIXES, TurnLog, assets_of, chapters_of, headline, summarize
from .alerts import Alerts, CannotAlert, Seen, digest_of, watch
from .clips import Clips, Copies, about_clip, part_of
from .comments import REJECTIONS
from .config import ConfigError, OverseerConfig, load_config
from .decisions import DEFAULT_HOST, AnswerRefused, DecisionStore, _bind_server, _question_digest
from .first_use import INSTALL, Trial, clean_command, find_command, first_sentence, keep_command, note, said_so_far
from .elsewhere import ALL, SHELLS, Unreachable, add_computer, ask_computer, computer_named, computers, drop_computer, leave_alone, this_computer
from .forge import has_workflows, home_of
from .guide import DEFAULT_GOAL, NEW_GUIDE, find_guide, load_goal, next_tasks, read_guide, save_goal, says_what_to_build, writing_request
from .hands import told_by
from .history import REVIEWS, closing_of, commits_of, done_since, turns_of
from .links import add_link, drop_link, is_link, links_of
from .live import LIVE_NAME, MAX_PROMPT_CHARS, forget_project, keep_json, known_projects, load_tuning, project_id, read_json, remember_project, save_tuning, send_request, user_state_dir
from .media import Gallery, Source, has_media, packed_file
from .messages import ANSWERED, HANDED, TAKEN, WAITS, MessageGone, Messages
from .orchestrator import BRANCH_PREFIX, DETACHED, REMOTE_PREFIX, Overseer
from .organize import FAILED, Conversation
from .pace import even_use, pace
from .quotas import FIVE_HOUR_MINUTES, MONTHLY_MINUTES, WEEKLY_MINUTES, ProviderQuota, window_tag
from .pages import KINDS, POLICY, PREFIX, PageRefused, add_page, drop_page, file_at, found_pages, pages_of
from .preflight import NATIVE_BINARIES, build_provider_env, find_executable
from .resources import resources
from .router import held_until, select_provider
from .signed_in import has_login, signed_in_as
from .specialists import EFFORTS, SPECIALISTS
from .state import owner_is_running, process_start
from .stories import USER, StoryBook, StoryRefused, as_asked, as_decision, asks_of, comments_of, epic_page, is_blank, is_heard, left_on_branches, pass_on, questions_of, unsettled, view
from .team import JOBS, Team, load_team, save_team
from .ui import plain_line
from .updates import UPDATED_FROM, Updates, restart
from .words import name_of, runs_on

DEFAULT_PANEL_PORT = 4820
WEB_DIR = pathlib.Path(__file__).resolve().parent / "panel_web"
QUOTA_SECONDS = 15.0
NEWS_SECONDS = 600.0  # after that, a free reset that was used is told on the page and not in an alert
CHANGES_SECONDS = 5.0
SIGNED_IN_SECONDS = 120.0
OWNER_SECONDS = 3.0
MAX_BODY = 256 * 1024
KEYS_KEPT = 12
# Where people keep their repositories. Not the home directory itself, nor its Documents: macOS asks before a program looks there.
USUAL_FOLDERS = ("Projects", "projects", "Developer", "code", "Code", "src", "dev", "repos", "git", "work", "workspace")
MAX_FOUND = 60
MAX_ASSET_BYTES = 40 * 1024 * 1024
MAX_ASSETS = 60
COMMITS_KEPT = 40
MAX_PATCH_BYTES = 400_000
MAX_PATCH_LINES = 400  # of one file
MAX_TALK_STEPS = 8  # of the agent that answers the user now
# When to say that a run may be stuck. A command may well take long, such as a build; an agent that says nothing seldom does.
QUIET_SECONDS = 600.0
COMMAND_SECONDS = 1800.0
# What the page gets of each agent that works now
WORK = ("hand", "story", "phase", "provider", "role", "detail", "gate", "authors", "log", "why", "since", "began", "listens", "until", "cause")
# Agents write much of what is shown. The page builds it from text, and may load or run nothing that is not served here.
_PAGE_POLICY = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
_NO_PAGE = b"""<!doctype html><html lang="en"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Not here any more</title>
<p>This page is not here any more. Its file may be gone, or it was taken off the list. <a href="/">Open the panel</a> to see the pages that it has.</p></html>"""


class Refused(Exception):
    """A request that cannot be carried out, with what to tell the user."""

    def __init__(self, message: str, code: int = 400) -> None:
        super().__init__(message)
        self.code = code


class _Keys:
    """The keys that open the panel. The browser keeps its key, so that the same address works again on another day. Here
    only the digest of each is kept: an agent that reads the file cannot speak in the name of the user."""

    def __init__(self) -> None:
        base = user_state_dir()
        self._path = base / "panel.json" if base else None
        self._own: List[str] = []  # also when there is no home to keep them in
        self._seen: Set[str] = set()
        self._lock = threading.Lock()

    def _kept(self) -> Dict[str, Any]:
        data = read_json(self._path)
        return data if isinstance(data, dict) else {}

    def _listed(self, name: str) -> List[str]:
        kept = self._kept().get(name)
        return [d for d in (kept if isinstance(kept, list) else ()) if isinstance(d, str)]

    def _digests(self) -> List[str]:
        return [*self._own, *self._listed("keys"), *self._listed("browsers")]

    def _save(self, **changed: Any) -> None:
        with contextlib.suppress(OSError):  # then this key lasts as long as this panel
            keep_json(self._path, {**self._kept(), **changed})

    def new(self) -> str:
        key = secrets.token_urlsafe(24)
        digest = digest_of(key)
        self._save(keys=list(dict.fromkeys([digest, *self._own, *self._listed("keys")]))[:KEYS_KEPT])
        self._own = [digest]
        return key

    def opens(self, key: str) -> bool:
        given = digest_of(key)
        fits = any([hmac.compare_digest(given.encode("ascii"), digest.encode("utf-8", "replace")) for digest in self._digests()])
        if fits:
            self._used(given)
        return fits

    def _used(self, digest: str) -> None:
        """Each start of the panel prints new keys, and the old ones go. One that a browser uses stays: an installed app has
        no address bar to paste another link in."""
        with self._lock:
            if digest not in self._seen:
                self._seen.add(digest)
                self._save(
                    browsers=list(dict.fromkeys([digest, *self._listed("browsers")]))[:KEYS_KEPT],
                    keys=[d for d in self._listed("keys") if d != digest],
                )

    def tell_port(self, port: int) -> None:
        self._save(panel={"pid": os.getpid(), "process_start": process_start(os.getpid()), "port": port})

    def open_port(self) -> int:
        """Where another panel of this user listens now, or 0."""
        found = self._kept().get("panel")
        port = found.get("port") if isinstance(found, dict) else None
        return port if isinstance(port, int) and owner_is_running(found) else 0


class _Kept:
    """A value that is made again when it is older than `seconds`. While it is, the one before it is returned."""

    def __init__(self, make: Callable[[], Any], seconds: float, *, first_wait: float) -> None:
        self._make, self._seconds, self._first_wait = make, seconds, first_wait
        self._lock = threading.Lock()
        self._value: Any = None
        self._made = -1e9
        self._worker: Optional[threading.Thread] = None

    def get(self) -> Any:
        with self._lock:
            old = time.monotonic() - self._made > self._seconds
            if old and (self._worker is None or not self._worker.is_alive()):
                self._worker = threading.Thread(target=self._run, daemon=True)
                self._worker.start()
            worker, value = self._worker, self._value
        if value is None and worker is not None:
            worker.join(timeout=self._first_wait)
        return self._value

    def _run(self) -> None:
        try:
            self._value = self._make()
        except Exception:  # what was there stays, and the next request tries again
            pass
        self._made = time.monotonic()

    def renew(self) -> None:
        """Makes it now. Who asked has changed something that the value tells."""
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join()
        self._run()


class Project:
    """One repository, as the panel sees it."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.id = project_id(root)
        self.state_dir = root / ".overseer"
        self._lock = threading.Lock()
        self._logs: Dict[str, TurnLog] = {}
        self._owner: Tuple[float, Any, bool] = (-1e9, None, False)
        self._usage = _Kept(self._read_usage, QUOTA_SECONDS, first_wait=6.0)
        self._home: Tuple[float, str, Optional[Dict[str, str]]] = (-1e9, "", None)
        self._logins: Dict[Tuple[str, str], connections.Login] = {}  # to services, by agent and name
        self._signed_in: Tuple[Dict[str, str], Optional[_Kept]] = ({}, None)  # for these accounts
        self._trial: Optional[Trial] = None  # of the command of the tests, before the first run
        self._changes = _Kept(self._read_changes, CHANGES_SECONDS, first_wait=4.0)
        self._commits = _Kept(lambda: commits_of(self._git, COMMITS_KEPT), CHANGES_SECONDS, first_wait=4.0)
        self._models: Dict[str, _Kept] = {}
        self._served: Dict[str, pathlib.Path] = {}  # what /api/file may answer with
        self._texts: Dict[str, pathlib.Path] = {}
        self._packed: Dict[str, Source] = {}  # the same, for what is packed in another file
        self._in_git: Dict[str, str] = {}  # and for what only a commit has
        self.problem = ""

    # --- What is there

    def config(self) -> OverseerConfig:
        try:
            self.problem = ""
            return load_config(self.root)
        except ConfigError as exc:
            self.problem = f"overseer.json is not valid: {exc}"
            return OverseerConfig(repo_root=self.root)

    def _overseer(self) -> Overseer:
        return Overseer(self.config(), out_stream=io.StringIO())

    def _read_usage(self) -> Dict[str, Any]:
        overseer = self._overseer()
        report = overseer.preflight()
        quotas = overseer.quotas(report)
        return {"quotas": quotas, "env": report.provider_env, "problems": {c.name: c.detail for c in report.checks if c.fatal and not c.ok}}

    def _emails(self, config: OverseerConfig, envs: Dict[str, Dict[str, str]]) -> Dict[str, str]:
        """Whose account each agent uses, as far as it is known by now: the page does not wait for it."""
        accounts = {name: account_of(name, config, env) for name, env in envs.items()}
        asked, kept = self._signed_in
        if kept is None or asked != accounts:  # overseer.json names another one now
            kept = _Kept(lambda: {name: signed_in_as(name, config, env) for name, env in envs.items()}, SIGNED_IN_SECONDS, first_wait=0.0)
            self._signed_in = (accounts, kept)
        return kept.get() or {}

    def _read_changes(self) -> Dict[str, Any]:
        """What is in the working tree, or in commits that no review approved yet. On the branch of a story, all that
        the story changes. What waits on other branches is no part of it."""
        overseer = self._overseer()
        branch = overseer.current_branch()
        waiting = [r for r in self.state().get("pending_reviews") or [] if isinstance(r, dict) and r.get("ref") in ("", BRANCH_PREFIX + branch if branch else DETACHED)]
        base = self._where_it_left(overseer, branch) or next((str(r["base"]) for r in waiting if r.get("base")), "")
        paths: Dict[str, str] = {}
        if base:
            for change, path in self._name_status(overseer, "diff", "--name-status", "-z", "--no-renames", base, "HEAD"):
                paths[path] = change
        status = overseer._git_bytes("--no-optional-locks", "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
        for item in status.stdout.decode("utf-8", "replace").split("\0") if status.returncode == 0 else ():
            if len(item) > 3:
                paths[item[3:]] = "A" if "?" in item[:2] or "A" in item[:2] else "D" if "D" in item[:2] else "M"
        return {"base": base or "HEAD", "paths": paths, "branch": branch, "waiting": sum(len(r.get("commits") or []) for r in waiting)}

    def _where_it_left(self, overseer: Overseer, branch: str) -> str:
        """The last commit that the branch of a story has in common with where the story goes, or nothing."""
        story = StoryBook(self.root).of_branch(branch)
        if not story or not story["base"] or story["base"] == branch:
            return ""
        found = overseer._git_bytes("--no-optional-locks", "for-each-ref", "--format=%(objectname)", f"{BRANCH_PREFIX}{story['base']}", f"{REMOTE_PREFIX}*/{story['base']}")
        tips = found.stdout.decode("utf-8", "replace").split() if found.returncode == 0 else []
        common = overseer._git_bytes("--no-optional-locks", "merge-base", "HEAD", *tips) if tips else found
        return common.stdout.decode("utf-8", "replace").strip() if tips and common.returncode == 0 else ""

    @staticmethod
    def _name_status(overseer: Overseer, *args: str) -> List[Tuple[str, str]]:
        proc = overseer._git_bytes("--no-optional-locks", *args)
        fields = proc.stdout.decode("utf-8", "replace").split("\0") if proc.returncode == 0 else []
        return [(fields[i][:1], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]

    def _git(self, *args: str) -> Any:
        return self._overseer()._git_bytes(*args)

    def home(self) -> Optional[Dict[str, str]]:
        """The page of the repository on GitHub, GitLab or another server. It hardly ever changes, so it is kept for a minute."""
        if time.monotonic() - self._home[0] > 60:
            told = self._git("remote", "get-url", "origin")
            url = told.stdout.decode("utf-8", "replace").strip() if told.returncode == 0 else ""
            self._home = (time.monotonic(), url, self._home[2] if url == self._home[1] else home_of(url))
        return self._home[2]

    def commits(self) -> List[Dict[str, Any]]:
        waiting = {sha for r in self.state().get("pending_reviews") or [] if isinstance(r, dict) for sha in r.get("commits") or [] if isinstance(sha, str)}
        return [{**c, "waiting": c["sha"] in waiting} for c in self._commits.get() or []]

    def commit(self, sha: str) -> Dict[str, Any]:
        """What a commit changed, file by file."""
        about = next((c for c in self.commits() if c["sha"] == sha), None)
        if about is None:
            raise Refused("that commit is not in what the panel shows", 404)
        overseer = self._overseer()

        def show(*args: str) -> str:
            # No program that the repository names may run for this.
            proc = overseer._git_bytes("--no-optional-locks", "show", "--first-parent", "-m", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", *args, sha)
            if proc.returncode:
                raise Refused("git could not show that commit", 500)
            return proc.stdout[: MAX_PATCH_BYTES + 1].decode("utf-8", "replace")

        body = show("-s", "--format=%b")
        counts = [entry.split("\t", 2) for entry in show("--format=", "--numstat", "-z").split("\0")]
        whole = show("--format=", "--patch")
        patches = re.split(r"^(?=diff --git )", whole, flags=re.MULTILINE)[1:]
        files = []
        for n, (added, removed, path) in enumerate(entry for entry in (c for c in counts if len(c) == 3)):
            lines = patches[n].split("\n") if n < len(patches) else []
            start = next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))
            file: Dict[str, Any] = {
                "path": path.strip("\n"), "added": int(added) if added.isdigit() else None, "removed": int(removed) if removed.isdigit() else None,
                "patch": "\n".join(lines[start : start + MAX_PATCH_LINES]).rstrip("\n"), "cut": len(lines) - start > MAX_PATCH_LINES or n >= len(patches) or (n == len(patches) - 1 and len(whole) > MAX_PATCH_BYTES),
            }
            kind = ASSET_SUFFIXES.get(pathlib.PurePath(file["path"]).suffix.lower(), "")
            if kind:
                new, gone = any(line.startswith("new file") for line in lines[:start]), any(line.startswith("deleted file") for line in lines[:start])
                for name, there in (("after", "" if gone else sha), ("before", "" if new else f"{sha}^")):
                    if there:
                        file[name] = f"{there}:{file['path']}"
                        self._in_git[file[name]] = kind
                file["type"] = kind
            files.append(file)
        return {**about, "body": body.strip(), "files": files}

    def since(self, at: float) -> Dict[str, Any]:
        """What was done from then until now, for somebody who comes back."""
        live = self.live()
        ended = live.get("ended") if live["phase"] == "idle" and (live.get("ended") or {}).get("at", 0) > at else None
        return {**done_since(at, self.state_dir, self._git), "ended": ended}

    def works(self, live: Dict[str, Any], turns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """What the run does now, or each of the agents that build at the same time: as `live` tells it, with what the turn did until now."""
        found = [*([{**live, "hand": 0}] if live["phase"] == "turn" else []), *(told_by(self.root, live) if self.running() else [])]
        return [{**{name: work.get(name) for name in WORK}, "now": self._step(work, turns)} for work in found]

    def needs_a_look(self, live: Dict[str, Any], turns: List[Dict[str, Any]], works: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The first sign that something is stuck, and whose turn it is about."""
        for work in works or [{**live, "hand": 0, "now": None}]:
            sign = self.stuck(work, [t for t in turns if t["hand"] == work["hand"]], work["now"])
            if sign:
                return {**sign, "provider": work.get("provider") or ""}
        return None

    def stuck(self, live: Dict[str, Any], turns: List[Dict[str, Any]], step: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """A sign that this run needs somebody to look at it, or None. Only a sign: the agent may still be fine."""
        now, who = time.time(), name_of(str(live.get("provider") or ""))
        if live["phase"] == "turn":
            doing = (step or {}).get("now")
            if doing:
                since = doing.get("at") or live.get("since")
                if since and now - since >= COMMAND_SECONDS:
                    return {"kind": "command", "since": since, "text": f"{who} has been waiting on one command for {_minutes(now - since)}."}
            else:
                last = live.get("since") or now
                with contextlib.suppress(OSError):
                    last = max(last, (self.state_dir / "runs" / str(live.get("log") or "")).stat().st_mtime)
                if now - last >= QUIET_SECONDS:
                    return {"kind": "quiet", "since": last, "text": f"No news from {who} for {_minutes(now - last)}."}
        elif live["phase"] == "between" and now - (live.get("since") or now) >= COMMAND_SECONDS:
            return {"kind": "after", "since": live["since"], "text": f"Nothing has gone on for {_minutes(now - live['since'])} since a turn was over."}
        same = [t for t in turns if t["began"] >= (live.get("began") or 0) and t.get("story") == turns[0].get("story")]
        same = list(itertools.takewhile(lambda t: t.get("role") != "mediate", same))  # that agent sees to what was before it
        verdicts = [t["verdict"] for t in same if t["verdict"]]
        rejected = next((n for n, verdict in enumerate(verdicts) if verdict != "REJECTED"), len(verdicts))
        if live["phase"] != "idle" and rejected >= REJECTIONS + bool(same and same[0].get("story")):  # a story gets that agent first
            return {"kind": "rejected", "since": None, "text": f"The review sent this work back {rejected} times in a row."}
        return None

    def seen(self) -> Seen:
        """What an alert may be about."""
        live, turns = self.live(), self.turns()
        running = self.running()
        ended = live.get("ended") if not running else None
        sign = self.needs_a_look(live, turns, self.works(live, turns)) if running else None
        book = StoryBook(self.root).read()
        opened, answered = self._open(self._asks(book), book, live)
        said = Conversation(self.root).view(book)
        proposed = {f"talk/{said['waits']['id']}": f"Overseer proposes “{said['waits']['title']}”"} if said["waits"] else {}

        def key(item: Dict[str, Any]) -> str:
            return f"{item.get('id')}/{_question_digest(item)}"

        asked = {key(item): item for item in opened}
        return {
            "name": self.config().project_name, "running": running, "ended": str((ended or {}).get("text") or "") if isinstance(ended, dict) else "",
            "decisions": {key: str(item.get("title") or item.get("titulo") or item.get("id") or "") for key, item in asked.items()},
            "answered": [key(pair["item"]) for pair in answered], "stories": {**asks_of(view(book), {str(item.get("id")) for item in asked.values()}), **proposed},
            "logins": self._lost_logins(), "reset": self._reset_lately(),
            "stuck": {"quiet": "No news from the agent for a while.", "command": "One command has been running for a long time.", "after": "Nothing goes on since a turn was over.", "rejected": "The review keeps sending the same work back."}[sign["kind"]] if sign else "",
            "replies": {
                **{m["id"]: (name_of(m["turns"][-1]["provider"]) if m["turns"] else "The agent", plain_line(m["reply"])) for m in Messages(self.root).all() if m["state"] == ANSWERED and m["reply"]},
                **{c["id"]: (name_of(c["reader"]), plain_line(c["reply"])) for s in book["stories"] for c in s["comments"] if c["reply"]},
                **{one["id"]: ("Overseer", plain_line(one["text"])) for one in said["said"] if one["by"] != USER and "proposal" not in one},
            },
        }

    def _reset_lately(self) -> Optional[float]:
        """When Overseer used a free reset, if that is news."""
        usage, now = self._usage.get(), time.time()
        env = usage["env"].get(resets.PROVIDER) if usage else None
        told = resets.in_words(account_of(resets.PROVIDER, self.config(), env), now) if env else None
        return told["used_at"] if told and not told["by_user"] and told["used_at"] and now - told["used_at"] < NEWS_SECONDS else None

    def _lost_logins(self) -> Dict[str, float]:
        """The agents that work here and whose login ran out. Whom the user left out needs none."""
        usage, team = self._usage.get(), load_team(self.root)
        lost = lost_logins(self.config(), usage["env"]) if usage else {}
        return {name: at for name, at in lost.items() if len(team.spared.get(name, ())) < len(JOBS)}

    def _step(self, live: Dict[str, Any], turns: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """What the agent that works does now."""
        if live["phase"] != "turn" or not live.get("provider"):
            return None
        turn = next((t for t in turns if t["log"] == live.get("log")), None)
        entries = self._entries_of(turn) if turn else []  # it has just begun
        story = summarize(entries, running=True)
        story["headline"] = headline(name_of(str(live["provider"])), str(live.get("role") or ""), gate=str(live.get("gate") or ""), authors=live.get("authors") or [], step=live.get("step"))
        return {**story, "recent": [e for e in entries if e["kind"] not in ("you", "reply")][-14:]}

    def guide(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        """The document that says what comes next, and what it says."""
        found = find_guide(self.config())
        text = read_guide(self.root, found.path) if found.path else None
        tasks = next_tasks(text or "")
        if text is not None:
            self._texts[str(self.root / found.path)] = self.root / found.path
        return {
            "path": found.path, "configured": found.configured, "there": bool((text or "").strip()), "tasks": tasks[:3], "more": max(0, len(tasks) - 3), "file": str(self.root / found.path) if text is not None else "",
            "fresh": bool(found.path) and changes["paths"].get(found.path) == "A", "new": NEW_GUIDE,
        }

    def state(self) -> Dict[str, Any]:
        data = read_json(self.state_dir / "state.json")
        return data if isinstance(data, dict) else {}

    def session(self) -> Dict[str, Any]:
        data = read_json(self.state_dir / "session.json")
        return data if isinstance(data, dict) else {}

    def running(self) -> bool:
        lock = read_json(self.state_dir / "lock.json")
        if not isinstance(lock, dict):
            return False
        checked, seen, alive = self._owner
        if seen != lock or time.monotonic() - checked > OWNER_SECONDS:
            alive = owner_is_running(lock)
            self._owner = (time.monotonic(), lock, alive)
        return alive

    def live(self) -> Dict[str, Any]:
        """What the Overseer that runs here says it does. An older version says nothing: then it is worked out from the
        turn that it recorded, and `talks` is False."""
        lock, told = read_json(self.state_dir / "lock.json"), read_json(self.state_dir / LIVE_NAME)
        told = told if isinstance(told, dict) else {}
        if not self.running():
            return {"phase": "idle", "talks": False, "goal": told.get("goal") if told.get("loop") else "", "events": told.get("events") or [], "ended": told.get("ended"), "since": told.get("since"), "always": told.get("always")}
        its_own = isinstance(lock, dict) and told.get("pid") == lock.get("pid")
        if its_own and told.get("phase") != "idle":
            return {**told, "talks": True}
        comments = its_own and bool(told.get("comments"))
        turn = self.state().get("open_turn")
        latest = next(iter(self.turns()), None)
        since = lock.get("acquired_at") if isinstance(lock, dict) else None
        if not isinstance(turn, dict) or not isinstance(turn.get("agent"), dict) or latest is None:
            return {"phase": "between", "talks": False, "comments": comments, "since": since, "began": since, "events": []}
        return {
            "phase": "turn", "talks": False, "comments": comments, "since": turn.get("at"), "began": since, "events": [], "provider": latest["provider"],
            "role": latest["role"], "detail": latest["detail"], "turn": latest["turn"], "log": latest["log"], "authors": latest["authors"], "goal": self._last_prompt(),
        }

    def _last_prompt(self) -> str:
        turns = self.session().get("turns")
        return next((str(t.get("content") or "")[:2000] for t in reversed(turns if isinstance(turns, list) else []) if isinstance(t, dict) and t.get("role") == "user"), "")

    # --- Turns

    def turns(self, provider: str = "", limit: int = 60) -> List[Dict[str, Any]]:
        return turns_of(self.state_dir, provider, limit)

    def _entries_of(self, turn: Dict[str, Any]) -> List[Dict[str, Any]]:
        """What the turn did until now. A copy: the page asks for the overview and for a turn at the same time."""
        with self._lock:
            log = self._logs.pop(turn["log"], None)
            if log is None or log.provider != turn["provider"]:
                log = TurnLog(self.state_dir / "runs" / turn["log"], turn["provider"])
            self._logs[turn["log"]] = log  # the last used goes last
            while len(self._logs) > 12:
                self._logs.pop(next(iter(self._logs)))
            log.refresh()
            return [dict(entry) for entry in log.entries]

    def turn_detail(self, provider: str, log_name: str = "") -> Dict[str, Any]:
        turns = self.turns(provider)
        turn = next((t for t in turns if t["log"] == log_name), None) if log_name else next(iter(turns), None)
        if turn is None:
            return {"turns": turns, "turn": None}
        live = self.live()
        running = any(work.get("phase") == "turn" and work.get("log") == turn["log"] for work in (live, *told_by(self.root, live)))
        entries = self._entries_of(turn)
        out = self.state_dir / "runs" / turn["log"].removesuffix(".log")
        answer = "" if running else read_text(out).strip()
        for entry in entries if not running else ():
            entry.pop("running", None)  # the turn was stopped in the middle of it
        story = summarize(entries, running=running, answer=answer)
        who = name_of(provider)
        story["headline"] = headline(who, turn["role"], gate=turn.get("gate") or "", authors=turn.get("authors") or [], step=turn.get("step"), done=not running)
        prompt = next((p for p in (out.with_suffix(".role-prompt.md"), out.with_name(out.name.replace("-out.md", "-prompt.md"))) if p.is_file()), None)
        if prompt:
            self._texts[str(prompt)] = prompt
        return {
            "turns": turns, "turn": {**turn, "running": running}, "story": story, "chapters": chapters_of(entries, answer), "closing": closing_of(answer, turn["role"]),
            "assets": self._assets(entries, turn, running), "prompt": str(prompt) if prompt else "",
        }

    # --- Files

    def _assets(self, entries: List[Dict[str, Any]], turn: Dict[str, Any], running: bool) -> List[Dict[str, Any]]:
        """The images and sounds of a turn: those that its steps name, and those that changed while it runs."""
        named = assets_of(entries, self.root)
        changes = self._changes.get() or {"paths": {}}
        changed = [self.root / path for path in changes["paths"] if pathlib.Path(path).suffix.lower() in ASSET_SUFFIXES] if running else []
        began, ended = turn["began"] - 1, turn["ended"] or time.time()
        found: List[Dict[str, Any]] = []
        for path in dict.fromkeys([*named, *(p.resolve() for p in changed)]):
            asset = self._asset(path, changes)
            if asset is None:
                continue
            asset["made"] = began <= asset["at"] <= ended + 5
            if asset["made"] or path in named:
                found.append(asset)
        found.sort(key=lambda a: (a["made"], a["at"]), reverse=True)
        return found[:MAX_ASSETS]

    def _asset(self, path: pathlib.Path, changes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            info = path.stat()
        except OSError:
            return None
        inside = path.is_relative_to(self.root)
        relative = path.relative_to(self.root).as_posix() if inside else ""
        self._served[str(path)] = path
        return {
            "path": str(path), "name": path.name, "folder": str(pathlib.PurePosixPath(relative).parent) if inside else str(path.parent), "bytes": info.st_size, "at": info.st_mtime,
            "type": ASSET_SUFFIXES[path.suffix.lower()], "change": changes["paths"].get(relative, ""), "before": changes["paths"].get(relative) == "M" and changes.get("base", ""),
        }

    def fresh_assets(self) -> List[Dict[str, Any]]:
        changes = self._changes.get() or {"paths": {}}
        found = [self._asset((self.root / p).resolve(), changes) for p, change in changes["paths"].items() if change != "D" and pathlib.Path(p).suffix.lower() in ASSET_SUFFIXES]
        return sorted((a for a in found if a), key=lambda a: a["at"], reverse=True)[:24]

    def file(self, name: str, *, before: bool) -> Tuple[bytes, str]:
        if name in self._packed:
            found = packed_file(self._packed[name])
            if found is None:
                raise Refused("the file is gone", 404)
            return found
        if name in self._in_git:
            proc = self._overseer()._git_bytes("--no-optional-locks", "cat-file", "blob", name)
            if proc.returncode or len(proc.stdout) > MAX_ASSET_BYTES:
                raise Refused("git could not show that file", 404)
            return proc.stdout, self._in_git[name]
        path = self._served.get(name)
        if path is None or path.suffix.lower() not in ASSET_SUFFIXES:
            raise Refused("that file is not in what the panel shows", 404)
        if before:
            changes = self._changes.get() or {}
            proc = self._overseer()._git_bytes("show", f"{changes.get('base', 'HEAD')}:{path.relative_to(self.root).as_posix()}")
            if proc.returncode:
                raise Refused("there is no version from before", 404)
            return proc.stdout, ASSET_SUFFIXES[path.suffix.lower()]
        try:
            if path.stat().st_size > MAX_ASSET_BYTES:
                raise Refused("the file is too big to show", 413)
            return path.read_bytes(), ASSET_SUFFIXES[path.suffix.lower()]
        except OSError as exc:
            raise Refused("the file is gone", 404) from exc

    def clip(self, name: str) -> pathlib.Path:
        path = self._served.get(name)
        if path is None or not ASSET_SUFFIXES.get(path.suffix.lower(), "").startswith("video/") or not path.is_file():
            raise Refused("that clip is not in what the panel shows", 404)
        return path

    def text(self, name: str) -> str:
        if name not in self._texts:
            raise Refused("that file is not in what the panel shows", 404)
        return read_text(self._texts[name])

    # --- What the page asks for

    def brief(self) -> Dict[str, Any]:
        """A line of the list of projects."""
        live = self.live()
        hands = told_by(self.root, live)
        busy = [work for work in hands if work["phase"] == "turn"]
        at_work = busy[0] if busy else hands[0] if live["phase"] == "agents" and hands and all(work["phase"] == "waiting" for work in hands) else live
        book = StoryBook(self.root).read()
        opened = self._open(self._asks(book), book, live)[0]
        return {
            "id": self.id, "name": self.config().project_name, "path": str(self.root), "shown": _short(str(self.root)), "running": self.running(), "phase": at_work["phase"],
            "provider": at_work.get("provider") or "", "role": at_work.get("role") or "", "cause": at_work.get("cause") or "", "busy": len(busy),
            "waiting": len(opened) + len(asks_of(view(book), {str(item.get("id")) for item in opened})) + bool(Conversation(self.root).view(book)["waits"]),
        }

    def overview(self) -> Dict[str, Any]:
        config, live, now = self.config(), self.live(), time.time()
        usage = self._usage.get()
        quotas: Dict[str, ProviderQuota] = dict(usage["quotas"]) if usage else {}
        gone = ended_plans(config, usage["env"], now=now) if usage else {}
        lost = self._lost_logins()
        emails = self._emails(config, usage["env"]) if usage else {}
        for name, plan in gone.items():  # maybe since the last reading, in another project with the same account
            quotas[name] = ProviderQuota(provider=name, status="unpaid", reason=plan.reason)
        turns = self.turns()
        works = self.works(live, turns)
        busy = {str(work["provider"]): work for work in reversed(works) if work["phase"] == "turn"}
        team, chosen = self._team(live, list(quotas), gone), load_team(self.root)
        route = dict(zip(("implement", "review"), self._overseer().current_route(quotas, now))) if quotas else {}
        following: Dict[str, str] = {}
        writes = [name for name, work in busy.items() if work["role"] not in REVIEWS]
        if writes:
            reviewers = chosen.quotas_for("review", quotas)
            free = {name: quota for name, quota in reviewers.items() if name not in busy} if len(busy) > 1 else reviewers
            for name in writes if team["review"] else ():
                reviewer = select_provider("review", free, implementer_provider=name, now=now).provider or (select_provider("review", reviewers, now=now).provider if len(busy) == 1 else "")
                following.update({reviewer: "review"} if reviewer else {})
        elif route and route["implement"].provider:
            following = {route["implement"].provider: "implement"}
            if not busy and team["review"] and route["review"].provider:
                following.setdefault(route["review"].provider, "review")
        held = held_until(chosen.quotas_for("implement", quotas))
        agents = []
        for name, quota in quotas.items():
            account = account_of(name, config, usage["env"].get(name, {}))
            last = next((t for t in turns if t["provider"] == name), None)
            does = busy.get(name) or {}
            state = "working" if does else "gone" if quota.status == "unpaid" else "left_out" if not any(team["jobs"][name].values()) else "away" if name in lost else "ready" if quota.eligible else "resting" if quota.status in ("limit_reached", "cooldown") else "away"
            agents.append({"name": name, "state": state, "role": does.get("role") or "", "detail": does.get("detail") or "", "next": following.get(name, ""), "quota": self._quota(quota, now, measured_as(name, account)), "last": last,
                           "plan": {"since": gone[name].since, "by_user": gone[name].by_user, "again": gone[name].again} if name in gone else None, "account": _short(account), "email": "" if quota.status == "unavailable" else emails.get(name, ""),
                           "login": {"since": lost[name], "command": login_command(name, config, account)} if name in lost and state == "away" else None,
                           "no_builds_until": held.get(name),
                           "resets": resets.in_words(account, now) if name == resets.PROVIDER and state not in ("gone", "away") else None})
        store = self._asks()
        changes = self._changes.get() or {"paths": {}, "branch": ""}
        setup = self._setup(usage, emails, bool(turns))
        # The first use asks for an agent itself, with how to get one
        problems = [detail for name, detail in (usage["problems"] if usage else {}).items() if not (setup and name == "any_provider")]
        return {
            "id": self.id, "name": config.project_name, "path": str(self.root), "branch": changes.get("branch") or "", "problem": self.problem or "; ".join(problems),
            "running": self.running(), "live": live, "agents": agents, "works": works, "turns": turns[:14], "decisions": self._decisions(store, live), "unread": store.unread_warning(at_work=live["phase"] == "turn" and live.get("role") not in REVIEWS),
            "route": {k: {"provider": v.provider, "reason": v.reason} for k, v in route.items()}, "team": team,
            "limits": {"five_hour": config.five_hour_limit_pct, "weekly": config.weekly_limit_pct, "monthly": config.weekly_limit_pct},
            "gates": {"verify": self._checks_here(live), "review": team["review"], "push": config.auto_push, "commit": config.auto_commit, "command": config.verify_command.strip() if config.run_verify else ""},
            "changed": len(changes["paths"]), "waiting_commits": changes.get("waiting", 0), "assets": self.fresh_assets(),
            "commits": self.commits(), "stuck": self.needs_a_look(live, turns, works), "guide": self.guide(changes), "goal": load_goal(self.root), "default_goal": DEFAULT_GOAL,
            "messages": self.messages(live), "stories": self.stories(changes.get("branch") or "", live), "pages": pages_of(self.root), "links": links_of(self.root), "home": self.home(),
            "setup": setup, "talk": self._talk_in_short(),
        }

    # --- The conversation with Overseer

    def _talk_in_short(self) -> Dict[str, Any]:
        """The proposal that waits for the user, and whether somebody answers now or nobody could."""
        told = Conversation(self.root).view(StoryBook(self.root).read())
        last = told["said"][-1] if told["said"] else None
        return {"waits": told["waits"], "state": "answering" if told["turn"] else FAILED if last and last["state"] == FAILED else ""}

    def talk(self) -> Dict[str, Any]:
        """All that was said, and what the agent that answers now did until this moment."""
        told = Conversation(self.root).view(StoryBook(self.root).read())
        turn = told["turn"]
        if turn:
            steps = self._entries_of({"log": turn["log"], "provider": turn["agent"]}) if turn["log"] else []
            turn["steps"] = [step for step in steps if step["kind"] != "say"][-MAX_TALK_STEPS:]
        return told

    def tell_overseer(self, action: str, one_id: str, text: str, picks: Any) -> Dict[str, Any]:
        """What the user says to Overseer, and what becomes of what it proposes."""
        if len(text) > MAX_PROMPT_CHARS:
            raise Refused(f"that is longer than {MAX_PROMPT_CHARS} characters")
        if not isinstance(picks, dict) or not all(re.fullmatch(r"\d{1,3}", str(n)) and type(option) is int for n, option in picks.items()):
            raise Refused("`picks` has the number of an option for that of an item")
        conversation = Conversation(self.root)
        does: Dict[str, Callable[[], Any]] = {
            "say": lambda: conversation.say(text), "again": lambda: conversation.again(one_id),
            "leave": lambda: conversation.leave(one_id), "add": lambda: conversation.add(one_id, {int(n): option for n, option in picks.items()}),
        }  # fmt: skip
        if action not in does:
            raise Refused(f"unknown action: {action}")
        with _in_words_of_the_book():
            made = does[action]()
        remember_project(self.root)
        if made is True:  # nobody answers yet
            tell.start_talk(self.root)
        return made if isinstance(made, dict) else {}

    # --- The first use, until the first run begins

    def _setup(self, usage: Optional[Dict[str, Any]], emails: Mapping[str, str], worked: bool) -> Optional[Dict[str, Any]]:
        """What the page asks before the first run in this project, or None once something was built, planned or started."""
        said = said_so_far(self.root)
        if worked or said["done"] or self.running() or not is_blank(StoryBook(self.root).read()):
            return None
        config, found, trial = self.config(), find_command(self.root), self._trial
        return {
            "agents": [self._who(name, config, usage, emails) for name in NATIVE_BINARIES if runs_on(name) == name] if usage else [], "seen": said["agents"],
            "command": config.verify_command.strip(), "untested": said["untested"], "found": {"command": found.command, "file": found.file}, "trial": trial.to_dict() if trial else None,
        }

    def _who(self, name: str, config: OverseerConfig, usage: Dict[str, Any], emails: Mapping[str, str]) -> Dict[str, Any]:
        """Whether this agent can work here, and what is missing."""
        quota: Optional[ProviderQuota] = usage["quotas"].get(name)
        chosen = config.providers.get(name)
        if chosen and not chosen.enabled:
            return {"name": name, "state": "off"}
        if quota is None or quota.status == "unavailable":
            return {"name": name, "state": "missing", "link": INSTALL[name]}
        env = usage["env"].get(name, {})
        if quota.status in ("unpaid", "left_out"):
            return {"name": name, "state": "off"}
        if quota.status != "login_failed" and (emails.get(name) or quota.windows() or quota.status in ("limit_reached", "cooldown") or has_login(name, config, env)):
            return {"name": name, "state": "ready", "email": emails.get(name, "")}
        return {"name": name, "state": "login", "command": login_command(name, config, account_of(name, config, env))}

    def set_up(self, action: str, command: str, text: str) -> Dict[str, Any]:
        """What the user does in the first use. The command goes into overseer.json, and `start` begins with one story."""
        if self.running():
            raise Refused("Overseer already runs here", 409)
        if action == "look":
            self._usage.renew()
            self._signed_in = ({}, None)
        elif action == "agents":
            note(self.root, agents=True)
        elif action in ("try", "use"):
            try:
                command = clean_command(command)
                if action == "try":
                    self._try(command)
                else:
                    name = keep_command(self.root, command)
                    note(self.root, untested=False)
                    return {"file": name}
            except (ValueError, OSError) as exc:  # ConfigError is a ValueError
                raise Refused(str(exc), 409) from exc
        elif action == "stop":
            if self._trial:
                self._trial.stop()
        elif action == "untested":
            if self.config().verify_command.strip():
                keep_command(self.root, "")
            note(self.root, untested=True)
        elif action == "start":
            self._begin_first(text)
        else:
            raise Refused(f"unknown action: {action}")
        remember_project(self.root)
        return {}

    def _try(self, command: str) -> None:
        with self._lock:
            if self._trial and self._trial.state == "running":
                raise Refused("it is being tried already", 409)
            self._trial = Trial(self.root, command, self.config().verify_timeout_seconds)

    def _begin_first(self, text: str) -> None:
        """With words of the user they are the first story, and without any the guide says what comes first."""
        book, story = StoryBook(self.root), None
        with _in_words_of_the_book():
            story = book.add("\n".join(first_sentence(text))) if text.strip() else None
        try:
            self.begin("", None, False, way="stories")
        except Refused:
            if story:  # it did not begin, so the page asks again, with the words still there
                book.remove(story["id"])
            raise
        note(self.root, done=True)

    def _checks_here(self, live: Dict[str, Any]) -> bool:
        """Whether the checks run on this computer: a run says so, and the next one does as the user chose."""
        config = self.config()
        if not (config.run_verify and config.verify_command.strip()):
            return False
        if self.running():
            return live.get("checks") is not False
        book = StoryBook(self.root).read()
        return (book["way"], book["deliver"], book["checks"]) != ("stories", "pr", "ci") or not has_workflows(self.root)

    def change_pages(self, action: str, path: str, name: str) -> None:
        """A page of the project by its path, or a link by its address."""
        if action not in ("add", "remove"):
            raise Refused("`action` is add or remove")
        try:
            if is_link(path):
                add_link(self.root, path, name) if action == "add" else drop_link(self.root, path)
            else:
                add_page(self.root, path, name) if action == "add" else drop_page(self.root, path)
        except PageRefused as exc:
            raise Refused(str(exc)) from exc

    def epic(self, number: int) -> Dict[str, Any]:
        """What came of an epic, with all of its stories, or with 0 the stories that are in none."""
        return epic_page(StoryBook(self.root).read(), number)

    def comments(self, number: int) -> Dict[str, Any]:
        """What was said about a story, the first thing first."""
        return {"id": number, "comments": comments_of(StoryBook(self.root).read(), number)}

    def stories(self, branch: str, live: Mapping[str, Any]) -> Dict[str, Any]:
        book, ci = StoryBook(self.root).read(), live.get("ci") if self.running() else None
        # In the middle of a story the checkout is on the branch of that story
        begun = StoryBook(self.root).of_branch(branch) if book["way"] == "stories" else None
        config = self.config()
        return {
            **view(book), "base": begun["base"] if begun else branch, "checkable": bool(config.run_verify and config.verify_command.strip()),
            "ci": ci if isinstance(ci, bool) else has_workflows(self.root), "copy_fails": book["copy"] == {"command": config.verify_command, "works": False}, "copy_works": book["copy"] == {"command": config.verify_command, "works": True},
            **self._computers(book, config.verify_command),
        }

    @staticmethod
    def _computers(book: Mapping[str, Any], command: str) -> Dict[str, Any]:
        """The other computers of the user, and which one the checks go to."""
        there, on, known = book["there"], computer_named(book["on"]), computers()
        return {
            "computers": [{"name": one.name, "address": one.address, "kind": dict(SHELLS)[one.shell], "hours": one.hours, "rests_until": one.rests_until()} for one in known], "here": this_computer(), "on": ALL if known and book["on"] == ALL else on.name if on else "",
            "fails_on": [one.name for one in known if there.get(one.name) == {"command": command, "works": False}],
        }

    def _team(self, live: Dict[str, Any], names: List[str], gone: Iterable[str]) -> Dict[str, Any]:
        config, team = self.config(), load_team(self.root)
        # An Overseer that was started with --no-review, or that is too old to know of a team, goes by its own.
        fixed = self.running() and bool(live.get("no_review"))
        review = not fixed and (config.cross_review if team.review is None else team.review)
        verify = self._checks_here(live)
        return {
            "review": review, "fixed": fixed, "default": config.cross_review, "chosen": team != Team(without=team.without), "words": team.in_words([n for n in names if n not in gone], review=review, verify=verify, push=config.auto_push),
            "jobs": {name: {job: team.takes(name, job) for job in JOBS} for name in names}, "verify": verify, "push": config.auto_push,
        }

    @staticmethod
    def _quota(quota: ProviderQuota, now: float, account: str) -> Dict[str, Any]:
        told = quota.to_dict(now)
        for name, label, minutes, limit in (("five_hour", "5h", FIVE_HOUR_MINUTES, quota.five_hour_limit_pct), ("weekly", "wk", WEEKLY_MINUTES, quota.weekly_limit_pct), ("monthly", "mo", MONTHLY_MINUTES, quota.weekly_limit_pct)):
            window = getattr(quota, name)
            if window is not None:
                length = (window.window_minutes or minutes) * 60.0
                told[name] = {"used": window.used_pct, "resets_at": window.resets_at, "label": window_tag(window, label), "pace": None, "even": even_use(window.resets_at, length, limit, now=now)}
                found = pace(account, name, window.used_pct, window.resets_at, length, limit, now=now)
                if found:
                    told[name]["pace"] = {"per_hour": found.per_hour, "limit_at": found.limit_at}
        told["back_at"] = None if quota.eligible else quota.back_at(now)
        return told

    def _asks(self, book: Optional[Mapping[str, Any]] = None) -> DecisionStore:
        """The decisions of the project, whatever branch it is on."""
        store = DecisionStore(self.root, decisions_dir=self.config().decisions_dir)
        store.on_branches = left_on_branches(book or StoryBook(self.root).read())
        return store

    @staticmethod
    def _open(store: DecisionStore, book: Mapping[str, Any], live: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """The decisions that wait for the user, and those with an answer. One that the agent at work has begun to ask is not
        there until its turn ends: it may still change the question, and the answer to what it was would not count."""
        opened, answered = store.open_and_answered()
        known = live.get("asked") if live["phase"] == "turn" else None
        return [item for item in unsettled(book, opened) if known is None or item in store.on_branches or _question_digest(item) in known], answered

    def _decisions(self, store: DecisionStore, live: Mapping[str, Any]) -> List[Dict[str, Any]]:
        def shown(item: Dict[str, Any], answer: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            return {
                **as_asked(book, item), "media": has_media(item), "question": _question_digest(item),
                "answer": " ".join(filter(None, (str(answer.get("option") or ""), str(answer.get("note") or "")))) if answer else "",
            }

        book = StoryBook(store.repo_root).read()
        opened, answered = self._open(store, book, live)
        return [shown(item, None) for item in opened] + [shown(pair["item"], pair["answer"]) for pair in answered if not is_heard(book, pair)]

    def media(self, item_id: str, story: str = "", question: str = "") -> Dict[str, Any]:
        """The pictures, clips and sounds of a decision, or of what a story asks: its own question, or a decision that is
        only on its branch."""
        book = StoryBook(self.root)
        read = book.read()
        store, stories = self._asks(read), read["stories"]
        if story:
            asker = next((s for s in stories if str(s["id"]) == story), None)
            if asker is None or (question and all(q["question"] != question for q in questions_of(asker))):
                raise Refused("that question is gone", 404)
            item = as_decision(asker)
        else:
            found = next((i for i in store.all_items() if str(i.get("id", "")) == item_id), None)
            if found is None:
                raise Refused("This question is not there any more. It may have been answered, or taken back.", 404)
            item, question = found, _question_digest(found)
            asker = next((s for s in stories if (s["status"] == "waiting" and item_id in s["decisions"]) or found in s["leaves"]), None)
        kept = book.shown_by(asker["id"], question) if asker and question else None
        gallery = Gallery.kept(kept) if kept and (story or kept.is_dir()) else Gallery(item, store.root, self.root)
        for ref, source in gallery.sources.items():
            if source[1]:
                self._packed[ref] = source
            else:
                self._served[ref] = source[0]
        return gallery.told()

    def about(self, provider: str) -> Dict[str, Any]:
        config = self.config()
        usage = self._usage.get()
        env = (usage["env"] if usage else {}).get(provider, {})
        without = load_team(self.root).without.get(provider, frozenset())
        skills, instructions = skills_of(provider, config, env, without), instructions_of(provider, config, env)
        for text in (*skills, *instructions):
            self._texts[str(text.path)] = text.path
        tuning = load_tuning(self.root).get(provider, {})
        roles = []
        for role, profile in SPECIALISTS.items():
            model, effort = profile.model_and_effort(provider)
            chosen = profile.tuned_for(provider, tuning.get(role, {})).model_and_effort(provider)
            roles.append({
                "role": role, "label": profile.label, "writes": profile.write_access, "default": {"model": model, "effort": effort}, "model": chosen[0], "effort": chosen[1],
                "tuned": bool(tuning.get(role)),
            })

        def listed(texts: List[Text]) -> List[Dict[str, Any]]:
            return [text.to_dict() for text in texts]

        return {"provider": provider, "skills": listed(skills), "extras": extras_of(provider, config, env, without), "instructions": listed(instructions), "roles": roles, "models": self.models(provider, config, env), "efforts": list(EFFORTS)}

    def models(self, provider: str, config: OverseerConfig, env: Dict[str, str]) -> Models:
        kept = self._models.setdefault(provider, _Kept(lambda: models_of(provider, config, env), 3600.0, first_wait=8.0))
        return kept.get() or []

    # --- What the user asks for

    def tune(self, provider: str, role: str, model: Optional[str], effort: Optional[str]) -> None:
        self._refuse_if_gone(provider)
        about = self.about(provider)
        if role != "*" and role not in SPECIALISTS:
            raise Refused(f"unknown role: {role}")
        known = {m["id"]: m["efforts"] for m in about["models"]}
        if not known:
            raise Refused(f"the models of {provider} are not known, so there is nothing to choose")
        if model and model not in known:
            raise Refused(f"unknown model: {model}")
        for row in about["roles"]:
            if role not in ("*", row["role"]):
                continue
            chosen = row["default"]["model"] if model == "" else model or row["model"]
            able = known.get(chosen) or list(EFFORTS)
            wanted = row["default"]["effort"] if effort == "" else effort or row["effort"]
            if wanted not in able:
                if effort:
                    raise Refused(f"{chosen or provider} takes these efforts: {', '.join(able)}")
                wanted = min(able, key=lambda e: abs(EFFORTS.index(e) - EFFORTS.index(wanted)))
            same = row["default"]
            save_tuning(self.root, provider, row["role"], {"model": "" if chosen == same["model"] else chosen, "effort": "" if wanted == same["effort"] and chosen == same["model"] else wanted})

    def _refuse_if_gone(self, provider: str) -> None:
        usage = self._usage.get()
        if usage and provider in ended_plans(self.config(), usage["env"]):
            raise Refused(f"{name_of(provider)} is retired. Bring it back first.", 409)

    def pay(self, provider: str, paid: bool) -> None:
        """Whether the user pays for this agent. It holds for every project that uses the same account."""
        usage = self._usage.get()
        if not usage:
            raise Refused("still reading which agents there are: try again in a moment", 409)
        if provider not in usage["quotas"]:
            raise Refused(f"unknown agent: {provider}")
        account = account_of(provider, self.config(), usage["env"].get(provider, {}))
        if paid:
            renew_plan(provider, account)
            self.somebody_is_back()
        else:
            end_plan(provider, account, by_user=True)
        self._usage.renew()

    def free_reset(self, provider: str, auto: Any) -> None:
        """Uses a free reset of the quota now, or says whether Overseer uses one that is about to expire. Both hold for the
        account, in every project that uses it."""
        usage = self._usage.get()
        if not usage or provider != resets.PROVIDER or provider not in usage["quotas"]:
            raise Refused("only Codex has free resets that Overseer can use")
        config, env = self.config(), usage["env"].get(provider, {})
        account = account_of(provider, config, env)
        if isinstance(auto, bool):
            resets.choose_before_it_ends(account, auto)
            return
        self._refuse_if_gone(provider)
        try:
            resets.use_reset(config, env, account, by_user=True)
        except resets.CannotReset as exc:
            raise Refused(str(exc), 409) from exc
        finally:
            self._usage.renew()
        self.somebody_is_back()

    def somebody_is_back(self) -> None:
        """A run that waits for somebody who can work looks at once, and so do those that build next to each other."""
        live = self.live()
        if live.get("phase") == "waiting" or (live.get("phase") == "agents" and any(work.get("phase") == "waiting" for work in told_by(self.root, live))):
            send_request(self.root, "resume")

    def logged_in(self, provider: str) -> None:
        """The user says so. If it is not so, the next turn finds out."""
        usage = self._usage.get()
        if not usage or provider not in usage["quotas"]:
            raise Refused(f"unknown agent: {provider}")
        login_answered(provider, account_of(provider, self.config(), usage["env"].get(provider, {})), True)
        self.somebody_is_back()
        self._signed_in = ({}, None)  # maybe with another account
        self._usage.renew()

    def choose_team(self, review: Any, jobs: Any, reset: bool) -> None:
        usage = self._usage.get()
        names = list(usage["quotas"]) if usage else []
        if not names:
            raise Refused("still reading which agents there are: try again in a moment", 409)
        given = jobs if isinstance(jobs, dict) else {}
        for name, choice in given.items():
            if name not in names:
                raise Refused(f"unknown agent: {name}")
            if not isinstance(choice, dict) or not all(job in JOBS and isinstance(takes, bool) for job, takes in choice.items()):
                raise Refused("a job is `build` or `review`, and is given or not")
        before = load_team(self.root)
        team = Team(without=before.without) if reset else before.with_choices(review=review if isinstance(review, bool) else "", jobs=given)
        gone = ended_plans(self.config(), usage["env"])
        names = [name for name in names if name not in gone] or names
        if not any(team.takes(name, "build") for name in names):
            raise Refused("somebody has to build: pick another agent for it first")
        if (self.config().cross_review if team.review is None else team.review) and not any(team.takes(name, "review") for name in names):
            raise Refused("somebody has to review: pick another agent for it first, or turn cross-review off")
        save_team(self.root, team)

    def choose_extra(self, provider: str, extra: str, on: Any) -> None:
        usage, team = self._usage.get(), load_team(self.root)
        if not isinstance(on, bool) or extra not in [one["id"] for one in extras_of(provider, self.config(), (usage["env"] if usage else {}).get(provider, {}), ())]:
            raise Refused("this is not there any more: reload the page")
        save_team(self.root, team.with_extra(provider, extra, on))

    def send(self, provider: str, role: str, text: str, mode: str, *, of_user: bool = True) -> str:
        """`of_user` is for what the user wrote: it is kept, with what becomes of it."""
        text = text.strip()
        if not text or len(text) > MAX_PROMPT_CHARS:
            raise Refused("write something first" if not text else f"the message is longer than {MAX_PROMPT_CHARS} characters")
        if text.startswith("/"):
            raise Refused("a message cannot start with `/`: the commands of the terminal are buttons here")
        if role and role not in SPECIALISTS:
            raise Refused(f"unknown role: {role}")
        usage = self._usage.get()
        if usage and provider not in usage["quotas"]:
            raise Refused(f"unknown agent: {provider}")
        self._refuse_if_gone(provider)
        live = self.live()
        if self.running():
            if not live["talks"]:
                raise Refused("The Overseer that runs here is an older version and does not hear the panel. Type it in its terminal, or restart it.", 409)
            at = next((work for work in (live, *told_by(self.root, live)) if work.get("phase") == "turn" and work.get("provider") == provider), None)  # as its page shows it
            now = mode == "now" and at is not None
            if live.get("messages"):
                made = Messages(self.root).add(text, to=provider, role=role, story=(at or {}).get("story") or 0, first=now)
                send_request(self.root, "steer" if now else "prompt", about=made.id)
            else:  # a version that has no list of them
                send_request(self.root, "steer" if now else "prompt", text=text, **({} if now else {"to": provider, "role": role}))
            return "steered" if now else "queued"
        if usage and not usage["quotas"][provider].eligible:
            raise Refused(f"{name_of(provider)} cannot work now: {usage['quotas'][provider].reason}", 409)
        tell.start(self.root, provider, role, text, message=Messages(self.root).add(text, to=provider, role=role, first=True).id if of_user else "")
        return "started"

    def messages(self, live: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """What the user told the agents, the newest first."""
        found = Messages(self.root).all()
        if not self.running():  # the run that had it is gone, and the next one gets it
            found = [{**m, "state": WAITS} if m["state"] in (HANDED, TAKEN) else m for m in found]
        older = [{"id": "", "text": q.get("text"), "to": q.get("to"), "role": q.get("role"), "state": WAITS, "turns": []} for q in live.get("queue") or [] if isinstance(q, dict)]
        return [*older, *reversed(found)]

    def change_message(self, action: str, message_id: str, text: str) -> str:
        messages, running = Messages(self.root), self.running()
        one = next((m for m in messages.all() if m["id"] == message_id), None)
        try:
            if action == "edit":
                if not text.strip() or len(text) > MAX_PROMPT_CHARS:
                    raise Refused("write something first" if not text.strip() else f"the message is longer than {MAX_PROMPT_CHARS} characters")
                messages.edit(message_id, text, running=running)
            elif action == "remove":
                messages.remove(message_id, running=running)
            elif action == "again" and one:
                result = self.send(one["to"] or str(self.live().get("provider") or ""), one["role"], one["text"], "next")
                messages.remove(message_id, running=running)
                return result
            else:
                raise Refused("unknown action, or a message that is not in the list any more")
        except MessageGone as exc:
            had = one["turns"][-1]["provider"] if one and one["turns"] else ""
            raise Refused(f"{name_of(had)} has this message already" if one and one["state"] in (HANDED, TAKEN) and had else str(exc), 409) from exc
        return ""

    def write_guide(self, about: str) -> str:
        """Asks an agent for the guide that the project does not have. The user reads it before anything runs with it."""
        if self.running():
            raise Refused("Overseer already runs here", 409)
        if find_guide(self.config()).path:
            raise Refused("this project has a guide already", 409)
        if len(about) > MAX_PROMPT_CHARS:
            raise Refused(f"that is longer than {MAX_PROMPT_CHARS} characters")
        usage = self._usage.get()
        writer = self._overseer().current_route(usage["quotas"], time.time())[0] if usage else None
        if writer is None or not writer.provider:
            raise Refused(f"nobody can write it now: {writer.reason if writer else 'still reading which agents there are'}", 409)
        self.send(writer.provider, "implement", writing_request(about), "next", of_user=False)
        return writer.provider

    def begin(self, goal: str, steps: Any, always: Any, keep: Any = None, *, way: str = "", deliver: str = "", merge: str = "", checks: str = "", agents: Any = 0) -> None:
        """Starts the loop, as `overseer continue` does in a terminal. With `keep` the goal is that of the next runs too.
        `way` says whether it goes step by step or story by story, and the next run is offered the same."""
        if self.running():
            raise Refused("Overseer already runs here", 409)
        if len(goal) > MAX_PROMPT_CHARS:
            raise Refused(f"the goal is longer than {MAX_PROMPT_CHARS} characters")
        if steps is not None and (type(steps) is not int or not 1 <= steps <= 1000):
            raise Refused("the number of steps is from 1 to 1000")
        if type(agents) is not int:
            raise Refused("`agents` is a number")
        if type(always) is not bool or (always and steps is not None):
            raise Refused("`always` is true or false, and has no number of steps")
        self.config()
        usage = self._usage.get()
        problem = self.problem or "; ".join(usage["problems"].values() if usage else ())
        if problem:
            raise Refused(f"Overseer cannot start here: {problem}", 409)
        quotas = usage["quotas"].values() if usage else ()
        # Quota comes back by itself. A CLI that is not there, or a plan that ended, does not.
        if usage and not any(q.eligible or (always and q.status not in ("unavailable", "unpaid")) for q in quotas):
            raise Refused("nobody can work now: " + "; ".join(f"{name}: {q.reason or q.status}" for name, q in usage["quotas"].items()), 409)
        last = read_json(self.state_dir / LIVE_NAME)
        if isinstance(last, dict) and not last.get("messages"):  # until 0.16 what waited was gone when a run ended
            for one in last.get("queue") or []:
                if isinstance(one, dict) and str(one.get("text") or "").strip():
                    Messages(self.root).add(str(one["text"]), to=str(one.get("to") or ""), role=str(one.get("role") or ""))
        book = StoryBook(self.root)
        by_story = way == "stories"
        if by_story:
            told = book.read()
            if is_blank(told) and not says_what_to_build(self.root, find_guide(self.config())):
                raise Refused("say first what to build here: write a guide, or add an epic or a story", 409)
            proposed = sum(s["status"] == "proposed" for s in told["stories"])
            if proposed and not told["changes"] and book.next() is None:
                raise Refused(f"{'a story waits' if proposed == 1 else f'{proposed} stories wait'} for your approval first", 409)
        remember_project(self.root)
        if way:
            with _in_words_of_the_book():
                book.choose(way=way, deliver=deliver, merge=merge, checks=checks, agents=agents)
        if isinstance(keep, bool) and not by_story:
            save_goal(self.root, goal if keep else "")
        if by_story:
            tell.start_stories(self.root, always)
        else:
            tell.start_loop(self.root, goal.strip(), steps, always)
        self._owner = (-1e9, None, False)

    def _cli(self, provider: str) -> connections.Cli:
        config = self.config()
        return connections.cli_of(provider, config, build_provider_env(provider, config))

    def connections(self, provider: str) -> Dict[str, Any]:
        """What an agent reaches through MCP here. It is asked when the user looks, because that starts the services."""
        with _in_words_of_the_cli():
            return {"services": [service.to_dict() for service in connections.services(self._cli(provider))]}

    def change_connections(self, action: str, provider: str, name: str, told: Callable[[str], str]) -> Dict[str, Any]:
        key = provider, name
        with _in_words_of_the_cli():
            if action == "add":
                service = connections.wanted(told("where"), name, told("keys"))
                connections.connect(self._cli(provider), service)
                return {"name": service.name}
            if action == "login":
                if key in self._logins:
                    self._logins.pop(key).cancel()
                self._logins[key] = connections.Login(self._cli(provider), name)
                return {}
            if action == "address":
                self._login(provider, name).bring(told("address"))
                return {}
            does = {"allow": lambda: connections.allow(self._cli(provider), name), "remove": lambda: connections.disconnect(self._cli(provider), name), "cancel": lambda: self._login(provider, name).cancel()}
            if action not in does:
                raise Refused(f"unknown action: {action}")
            does[action]()
        return {}

    def _login(self, provider: str, name: str) -> connections.Login:
        if (provider, name) not in self._logins:
            raise Refused("no such login goes on", 404)
        return self._logins[provider, name]

    def login_to(self, provider: str, name: str) -> Dict[str, Any]:
        return self._login(provider, name).to_dict()

    def close(self) -> None:
        for login in self._logins.values():
            login.cancel()
        if self._trial:
            self._trial.stop()

    def change_stories(self, action: str, number: Any, told: Callable[[str], str], epic: Any = None, after: Any = None, into: Any = None) -> Dict[str, Any]:
        """What the user does with the stories and the epics. A run that waits for it sees it by itself."""
        book, n = StoryBook(self.root), number if type(number) is int else 0
        if any(value is not None and type(value) is not int for value in (epic, after, into)):
            raise Refused("`epic`, `after` and `into` are numbers")
        if max(len(told(name)) for name in ("text", "title", "goal", "about", "done_when")) > MAX_PROMPT_CHARS:
            raise Refused(f"that is longer than {MAX_PROMPT_CHARS} characters")
        does: Dict[str, Callable[[], Any]] = {
            "add": lambda: book.add(told("text"), told("done_when"), told("about"), epic), "edit": lambda: book.edit(n, title=told("title"), about=told("about"), done_when=told("done_when"), epic=epic), "remove": lambda: book.remove(n),
            "take": lambda: book.take(n, into), "take out": lambda: book.take_out(n, told("title")), "reply": lambda: book.reply(n, told("text"), told("option"), told("question")), "merged": lambda: book.merged_by_hand(n), "approve": book.approve, "change": lambda: book.ask_changes(told("text")),
            "comment": lambda: book.comment(n, told("text")), "edit comment": lambda: book.change_comment(n, told("comment"), told("text") or " ", running=self.running()), "remove comment": lambda: book.change_comment(n, told("comment"), "", running=self.running()),
            "add epic": lambda: book.add_epic(told("title"), told("about"), after, goal=told("goal"), done_when=told("done_when")), "edit epic": lambda: book.edit_epic(n, title=told("title"), about=told("about"), goal=told("goal"), done_when=told("done_when")), "remove epic": lambda: book.remove_epic(n),
            "epic up": lambda: book.move_epic(n, up=True), "epic down": lambda: book.move_epic(n, up=False), "checks": lambda: book.choose(checks=told("text")), "deliver": lambda: book.choose(deliver=told("text")), "merge": lambda: book.choose(merge=told("text")), "computer": lambda: book.choose(on=told("text")), "agents": lambda: book.choose(agents=n or -1), "write epic": lambda: len(book.ask_to_write(n)),
        }
        if action not in does:
            raise Refused(f"unknown action: {action}")
        if action in ("deliver", "merge") and self.running():
            raise Refused("A run keeps to what it began with. Change this once it has ended.", 409)
        if action.endswith("comment") and self.running() and not self.live().get("comments"):
            raise Refused("The Overseer that runs here is older than the comments, and would lose them. Write it when a run begins with the new one.", 409)
        with _in_words_of_the_book():
            made = does[action]()
        remember_project(self.root)
        return {"id": made["id"]} if isinstance(made, dict) else {"count": made} if type(made) is int else {}

    def control(self, action: str) -> None:
        kind, _, said = action.partition(" ")
        if action not in ("pause", "resume", "stop", "always on", "always off", "renew"):
            raise Refused(f"unknown action: {action}")
        if not self.running():
            raise Refused("nothing is running here", 409)
        if not self.live()["talks"]:
            raise Refused(f"The Overseer that runs here is an older version and does not hear the panel. Type /{action} in its terminal.", 409)
        send_request(self.root, kind, text=said)

    def answer(self, item_id: str, option: str, note: str, question: str) -> str:
        store = self._asks()
        try:
            warning = str(store.answer(item_id, option, note, shown=question).get("warning") or "")
        except AnswerRefused as exc:
            raise Refused(str(exc), 409) from exc
        pass_on(store, item_id)
        return warning

    def take_back(self, item_id: str) -> None:
        live = self.live()
        # In a run of stories each answer goes to its own story, and one that a story has is not in the list any more
        if live["phase"] == "turn" and live.get("role") not in REVIEWS and not live.get("stories"):
            raise Refused("The agent that works now was given this answer already. Send it a message instead.", 409)
        try:
            self._asks().withdraw(item_id)
        except AnswerRefused as exc:
            raise Refused(str(exc), 409) from exc


@contextlib.contextmanager
def _in_words_of_the_book() -> Iterator[None]:
    try:
        yield
    except StoryRefused as exc:
        raise Refused(str(exc), 409) from exc


@contextlib.contextmanager
def _in_words_of_the_cli() -> Iterator[None]:
    try:
        yield
    except connections.NotConnected as exc:
        raise Refused(str(exc), 409) from exc


def _minutes(seconds: float) -> str:
    minutes = int(seconds // 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def _short(path: str) -> str:
    home = str(pathlib.Path.home())
    return f"~{path[len(home):]}" if path == home or path.startswith(home + os.sep) else path


class Panel:
    """All the projects, and what the page may ask about them."""

    def __init__(self, roots: List[pathlib.Path], alerts: Optional[Alerts] = None) -> None:
        self.alerts = alerts or Alerts()
        self.clips = Clips()
        home = user_state_dir()
        self.copies = Copies(home / "clips" if home else None)
        self.updates = Updates()
        self._projects: Dict[str, Project] = {}
        self._lock = threading.Lock()
        self._extra = [root.resolve() for root in roots]  # also when there is no home to keep the list in

    def projects(self) -> List[Project]:
        roots = dict.fromkeys([*self._extra, *known_projects()])
        with self._lock:
            return [self._projects.setdefault(project_id(root), Project(root)) for root in roots if root.is_dir()]

    def project(self, name: str) -> Project:
        found = next((p for p in self.projects() if p.id == name), None)
        if found is None:
            raise Refused("that project is not in the list", 404)
        return found

    def seen(self) -> Dict[str, Seen]:
        found = {}
        for project in self.projects():
            with contextlib.suppress(Exception):  # one project that cannot be read must not hide the others
                found[project.id] = project.seen()
        return found

    def places(self) -> List[Tuple[OverseerConfig, Dict[str, Dict[str, str]], Callable[[], None]]]:
        """Where a free reset may be about to expire: see `resets.keep_looking`."""
        return [(config, {resets.PROVIDER: build_provider_env(resets.PROVIDER, config)}, project.somebody_is_back) for project in self.projects() for config in (project.config(),)]

    def _alert(self, action: str, endpoint: str, secret: str) -> Dict[str, Any]:
        """Turns the alerts of one browser on or off, or tries them."""
        try:
            if action == "on":
                self.alerts.add(endpoint, secret)
            elif action == "off":
                self.alerts.remove(endpoint)
            elif action == "test":
                began = time.time()
                self.alerts.tell("Alerts work", "Overseer will tell you here when it needs you.", only=endpoint)
                return {"at": began}
            elif action == "asked":
                return {"at": self.alerts.asked(endpoint), "took": self.alerts.took(endpoint)}
            else:
                raise Refused(f"unknown action: {action}")
        except CannotAlert as exc:
            raise Refused(str(exc), 409) from exc
        return {"ok": True}

    def add(self, path: str) -> str:
        root = pathlib.Path(path.strip()).expanduser()
        if not path.strip() or not root.is_absolute() or not root.is_dir():
            raise Refused("give the full path of a folder that exists")
        if not (root / ".git").exists():
            raise Refused("that folder is not the top of a git repository")
        remember_project(root)
        self._extra = [root.resolve(), *(r for r in self._extra if r != root.resolve())]
        return project_id(root)

    def found(self) -> List[Dict[str, Any]]:
        """Repositories of this machine that are not in the list: next to those that are, and in the usual folders.
        One where Overseer runs now goes to the list by itself: an older version did not put it there."""
        listed, home = {p.root for p in self.projects()}, pathlib.Path.home().resolve()
        places: Dict[Tuple[int, int], pathlib.Path] = {}  # by file number: `Projects` and `projects` may be the same folder
        for place in (*(root.parent for root in listed), *(home / name for name in USUAL_FOLDERS)):
            with contextlib.suppress(OSError):
                about = place.stat()
                if place not in (home, pathlib.Path(place.anchor)):
                    places.setdefault((about.st_dev, about.st_ino), place.resolve())
        seen: Dict[pathlib.Path, Dict[str, Any]] = {}
        for place in places.values():
            with contextlib.suppress(OSError):
                for child in sorted(place.iterdir()):
                    if not child.name.startswith(".") and child.resolve() not in listed and (child / ".git").exists():
                        owner = read_json(child / ".overseer" / "lock.json")
                        if isinstance(owner, dict) and owner_is_running(owner):
                            self.add(str(child))
                            continue
                        seen[child.resolve()] = {"path": str(child.resolve()), "shown": _short(str(child)), "name": child.name, "used": (child / ".overseer").is_dir()}
        return sorted(seen.values(), key=lambda repo: (not repo["used"], repo["name"].lower()))[:MAX_FOUND]

    def forget(self, name: str) -> None:
        root = self.project(name).root
        self._extra = [r for r in self._extra if r != root]
        forget_project(root)

    def get(self, path: str, query: Dict[str, str]) -> Any:
        if path == "/api/projects":
            projects = self.projects()
            return {"version": __version__, "projects": [p.brief() for p in projects], "update": self.updates.told(projects)}
        if path == "/api/news":
            return self.updates.news()
        if path == "/api/found":
            return {"found": self.found()}
        if path == "/api/resources":
            return self._resources(query.get("name", ""))
        if path == "/api/alerts":
            try:
                return {"key": self.alerts.public_key()}
            except CannotAlert as exc:
                raise Refused(str(exc), 409) from exc
        project = self.project(query.get("project", ""))
        if path == "/api/overview":
            return project.overview()
        if path in ("/api/epic", "/api/comments"):
            if not re.fullmatch(r"\d{1,9}", query.get("id", "")):
                raise Refused(f"`id` is the number of {'an epic' if path == '/api/epic' else 'a story'}")
            return (project.epic if path == "/api/epic" else project.comments)(int(query["id"]))
        if path == "/api/talk":
            return project.talk()
        if path == "/api/pages":
            return {"found": found_pages(project.root)}
        if path == "/api/turn":
            return project.turn_detail(query.get("agent", ""), query.get("log", ""))
        if path == "/api/about":
            return project.about(query.get("agent", ""))
        if path == "/api/connections":
            return project.login_to(query.get("agent", ""), query["login"]) if query.get("login") else project.connections(query.get("agent", ""))
        if path == "/api/media":
            return project.media(query.get("id", ""), query.get("story", ""), query.get("question", ""))
        if path == "/api/clip":
            clip = project.clip(query.get("path", ""))
            ffmpeg = find_executable("ffmpeg", os.environ.get("PATH"), project.root)
            copy, making = self.copies.of(clip, ffmpeg) if query.get("copy") == "1" else (None, False)
            return {"url": self.clips.address(clip), **about_clip(clip), "copies": bool(ffmpeg), "copy": self.clips.address(copy) if copy else "", "making": making}
        if path == "/api/commit":
            return project.commit(query.get("sha", ""))
        if path == "/api/since":
            if not re.fullmatch(r"\d{1,12}(?:\.\d+)?", query.get("at", "")):
                raise Refused("`at` is a time in seconds")
            return project.since(float(query["at"]))
        if path == "/api/text":
            return {"text": project.text(query.get("path", ""))}
        raise Refused("not found", 404)

    @staticmethod
    def _resources(name: str) -> Dict[str, Any]:
        """What a computer of the user has free now. Without a name it is this one."""
        try:
            return resources(name)
        except ValueError as exc:
            raise Refused(str(exc), 404) from exc
        except Unreachable as exc:
            raise Refused(str(exc), 409) from exc

    @staticmethod
    def _computer(action: str, name: str, address: str, hours: str) -> Dict[str, Any]:
        """The other computers are of the user, and not of a project. One is asked whether it can run anything before it is added."""
        does: Dict[str, Callable[[], Any]] = {"add": lambda: add_computer(name, address), "ask": lambda: ask_computer(name), "remove": lambda: drop_computer(name), "hours": lambda: leave_alone(name, hours)}
        if action not in does:
            raise Refused("`action` is add, ask, hours or remove")
        try:
            made = does[action]()
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        except Unreachable as exc:
            raise Refused(f"{name}: {exc}", 409) from exc
        return {"name": made.name} if action == "add" else {}

    def post(self, path: str, body: Dict[str, Any]) -> Any:
        def told(key: str) -> str:
            return str(body.get(key) or "")

        if path == "/api/projects/add":
            return {"id": self.add(told("path"))}
        if path == "/api/alerts":
            return self._alert(told("action"), told("endpoint"), told("secret"))
        if path == "/api/update":
            return self.updates.take(self.projects())
        if path == "/api/computers":
            return self._computer(told("action"), told("name"), told("address"), told("hours"))
        project = self.project(told("project"))
        if path == "/api/projects/forget":
            return self.forget(project.id)
        if path == "/api/send":
            return {"result": project.send(told("agent"), told("role"), told("text"), told("mode"))}
        if path == "/api/messages":
            return {"result": project.change_message(told("action"), told("id"), told("text"))}
        if path == "/api/start":
            return project.begin(told("goal"), body.get("steps"), body.get("always", False), body.get("keep"), way=told("way"), deliver=told("deliver"), merge=told("merge"), checks=told("checks"), agents=body.get("agents", 0))
        if path == "/api/stories":
            return project.change_stories(told("action"), body.get("id"), told, body.get("epic"), body.get("after"), body.get("into"))
        if path == "/api/talk":
            return project.tell_overseer(told("action"), told("id"), told("text"), body.get("picks") or {})
        if path == "/api/connections":
            return project.change_connections(told("action"), told("agent"), told("name").strip(), told)
        if path == "/api/pages":
            return project.change_pages(told("action"), told("path"), told("name"))
        if path == "/api/guide":
            return {"agent": project.write_guide(told("about"))}
        if path == "/api/setup":
            return project.set_up(told("action"), told("command"), told("text"))
        if path == "/api/control":
            return project.control(told("action"))
        if path == "/api/answer":
            return {"warning": project.answer(told("id"), told("option"), told("note"), told("question"))}
        if path == "/api/take-back":
            return project.take_back(told("id"))
        if path == "/api/team":
            return project.choose_team(body.get("review"), body.get("jobs"), body.get("reset") is True)
        if path == "/api/extra":
            return project.choose_extra(told("agent"), told("id"), body.get("on"))
        if path == "/api/plan":
            if not isinstance(body.get("paid"), bool):
                raise Refused("`paid` is true or false")
            return project.pay(told("agent"), body["paid"])
        if path == "/api/reset":
            return project.free_reset(told("agent"), body.get("auto"))
        if path == "/api/login":
            return project.logged_in(told("agent"))
        if path == "/api/tune":
            return project.tune(told("agent"), told("role"), *(body[k] if isinstance(body.get(k), str) else None for k in ("model", "effort")))
        raise Refused("not found", 404)


def _web_files() -> Dict[str, pathlib.Path]:
    return {f"/{path.relative_to(WEB_DIR).as_posix()}": path for path in WEB_DIR.rglob("*") if path.is_file() and not path.name.startswith(".")}


def _make_handler(panel: Panel, keys: _Keys, also_at: str = ""):
    # As they are now: after an update the files are of another version than this program, until it is started again
    files = {name: (path, path.read_bytes()) for name, path in _web_files().items()}
    files["/panel.js"] = (files["/panel.js"][0], files["/panel.js"][1].replace(b"@VERSION@", __version__.encode()))

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _from_the_page(self, *, or_sandboxed: bool = False) -> bool:
            """The Host check stops DNS rebinding (a foreign name that resolves to 127.0.0.1), the Origin check the scripts
            and forms of other sites. A page of a project is in a sandbox, and its requests come from "null"."""
            port = self.server.server_address[1]
            names = [f"127.0.0.1:{port}", f"localhost:{port}", *([also_at.lower()] if also_at else [])]
            origin = self.headers.get("Origin", "").strip().lower()
            return self.headers.get("Host", "").strip().lower() in names and (not origin or origin.partition("://")[2] in names or (or_sandboxed and origin == "null"))

        def _has_token(self) -> bool:
            """Another user of this machine, or a sandboxed process, can reach the port too."""
            if not keys.opens(self.headers.get("X-Overseer-Token", "")):
                return False
            touched = self.headers.get("X-Overseer-Touched", "")  # a page in view says how many seconds ago somebody did something at it
            if re.fullmatch(r"[0-9]{1,6}", touched):
                panel.alerts.is_here(float(touched))
            return True

        def _send(self, code: int, body: bytes, kind: str, policy: str = "default-src 'none'; sandbox", *, headers: Iterable[Tuple[str, str]] = (), length: int = -1, keep: str = "no-store") -> None:
            """With `length`, whoever calls writes the body."""
            self.send_response(code)
            for name, value in (
                *headers, ("Content-Type", kind), ("Content-Length", str(len(body) if length < 0 else length)), ("Cache-Control", keep), ("X-Content-Type-Options", "nosniff"),
                ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"), ("Content-Security-Policy", policy),
            ):
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _file(self, path: pathlib.Path, kind: str, **sent: Any) -> None:
            """The part of it that the browser asks for, or all of it. It has no key to show: the address is the secret."""
            try:
                with path.open("rb") as file:
                    about, asked = os.fstat(file.fileno()), self.headers.get("Range", "")
                    size, mark = about.st_size, f'"{about.st_mtime_ns:x}-{about.st_size:x}"'
                    headers = [("ETag", mark), *sent.pop("headers", ())]
                    if self.headers.get("If-None-Match", "") == mark:
                        self._send(304, b"", kind, headers=headers, **sent)
                        return
                    part = part_of(asked, size)
                    if part is None:
                        self._send(416, b"", "text/plain", headers=[("Content-Range", f"bytes */{size}")])
                        return
                    start, end = part
                    where = [("Content-Range", f"bytes {start}-{end - 1}/{size}")] if asked.startswith("bytes=") else []
                    self._send(206 if where else 200, b"", kind, headers=[("Accept-Ranges", "bytes"), *where, *headers], length=end - start, **sent)
                    file.seek(start)
                    while start < end:
                        piece = file.read(min(256 * 1024, end - start))
                        if not piece:  # it got shorter meanwhile
                            self.close_connection = True
                            return
                        self.wfile.write(piece)
                        start += len(piece)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):  # the user closed it, or paused it for long
                self.close_connection = True
            except OSError:
                self._json(404, {"error": "the file is gone"})

        def _page(self, address: str) -> None:
            """A page of a project, or what it loads. The browser keeps it and asks each time whether it is still the same."""
            found = file_at((p.root for p in panel.projects()), address)
            if found is None:
                self._send(404, _NO_PAGE, KINDS[".html"])
                return
            self._file(*found, policy=POLICY, keep="no-cache", headers=[("Access-Control-Allow-Origin", "*")])

        def _json(self, code: int, value: Any) -> None:
            self._send(code, json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"), "application/json; charset=utf-8")

        def _answer(self, make: Callable[[], Any]) -> None:
            try:
                made = make()
                if isinstance(made, tuple):
                    self._send(200, *made)
                else:
                    self._json(200, {"ok": True} if made is None else made)
            except Refused as exc:
                self._json(exc.code, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception as exc:
                self._json(500, {"error": f"the panel could not do that: {type(exc).__name__}: {exc}"})

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if not self._from_the_page(or_sandboxed=parsed.path.startswith(PREFIX)):
                self._json(403, {"error": "forbidden"})
                return
            if parsed.path.startswith(PREFIX):
                self._page(parsed.path)
                return
            found = files.get("/index.html" if parsed.path == "/" else parsed.path)
            if found is not None:  # the same for everybody, and with nothing of the user in it
                page, content = found
                kind = "application/manifest+json" if page.suffix == ".webmanifest" else ASSET_SUFFIXES.get(page.suffix) or mimetypes.guess_type(page.name)[0] or "application/octet-stream"
                self._send(200, content, f"{kind}; charset=utf-8" if kind.startswith("text/") or kind.endswith("javascript") else kind, _PAGE_POLICY)
                return
            if parsed.path == "/api/alert":  # asked by the worker of the page, which has no key: only the secret of its alerts
                said = panel.alerts.ask(self.headers.get("X-Overseer-Alert", ""))
                self._json(403 if said is None else 200, {"error": "forbidden"} if said is None else said)
                return
            clip = panel.clips.file(parsed.path)
            if clip is not None:
                self._file(clip, ASSET_SUFFIXES[clip.suffix.lower()])
                return
            if not self._has_token():
                self._json(403, {"error": "missing_token"})
                return
            query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            if parsed.path == "/api/file":
                self._answer(lambda: panel.project(query.get("project", "")).file(query.get("path", ""), before=query.get("before") == "1"))
                return
            self._answer(lambda: panel.get(parsed.path, query))

        def do_POST(self) -> None:  # noqa: N802
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                self.close_connection = True
                self._json(400, {"error": "invalid_length"})
                return
            raw = self.rfile.read(length)
            # JSON is not a "simple" request: from another site the browser asks first, and gets no leave.
            if not self._from_the_page() or not self._has_token() or self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                self._json(403, {"error": "forbidden"})
                return
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, RecursionError):
                body = None
            if not isinstance(body, dict):
                self._json(400, {"error": "invalid_json"})
                return
            self._answer(lambda: panel.post(urllib.parse.urlparse(self.path).path, body))

    return Handler


def _address(port: int, key: str = "", project: str = "", *, at: str = "") -> str:
    at = at or f"{DEFAULT_HOST}:{port}"
    return f"{at if '://' in at else f'http://{at}'}/" + (f"#token={key}" if key else "") + (f"&project={project}" if key and project else "")


def open_server(roots: List[pathlib.Path], *, port: int = DEFAULT_PANEL_PORT, keys: Optional[_Keys] = None, also_at: str = "") -> Tuple[Any, str]:
    """The server, not started yet, and the address with the key that the page needs. It listens on this machine only:
    `also_at` is the name that a private network, such as Tailscale, gives to what it brings here, with `https://` before
    it when that is how the network brings it."""
    keys = keys or _Keys()
    also_at = also_at.rpartition("://")[2].rstrip("/")
    panel = Panel(roots)
    server = _bind_server(DEFAULT_HOST, port, _make_handler(panel, keys, also_at))
    server.panel = panel  # type: ignore[attr-defined]
    return server, _address(server.server_port, keys.new())


def run(roots: List[pathlib.Path], *, port: int = DEFAULT_PANEL_PORT, open_page: bool = True, also_at: str = "") -> int:
    """Opens the first of `roots`, or the list of projects when there is none."""
    keys, project = _Keys(), project_id(roots[0]) if roots else ""
    before = os.environ.pop(UPDATED_FROM, "")
    if before:
        print(f"\nOverseer was updated from {before} to {__version__}.", flush=True)

    def show(at: int) -> None:
        url = _address(at, keys.new(), project)
        print(f"Overseer panel: {url}\nThis browser remembers it: from now on {_address(at)} is enough, while the panel is open.", flush=True)
        if open_page and not before:  # it is open already
            threading.Thread(target=webbrowser.open, args=(url,), daemon=not already).start()

    already = keys.open_port()
    if already:
        show(already)
        return 0
    try:
        server, _ = open_server(roots, port=port, keys=keys, also_at=also_at)
    except RuntimeError as exc:
        print(f"[overseer] {exc}", file=sys.stderr)
        return 1
    keys.tell_port(server.server_port)
    show(server.server_port)
    if also_at:
        print(f"From another device: {_address(0, keys.new(), project, at=also_at.rstrip('/'))}", flush=True)
    print("Ctrl+C closes the panel; the agents go on.", flush=True)
    closed = threading.Event()
    threading.Thread(target=watch, args=(server.panel.seen, server.panel.alerts, closed), name="overseer-alerts", daemon=True).start()
    threading.Thread(target=resets.keep_looking, args=(server.panel.places, closed), name="overseer-resets", daemon=True).start()
    updates = server.panel.updates
    updates.leave = lambda: threading.Timer(0.5, server.shutdown).start()  # after the page has its answer
    if before:
        updates.bring_along(server.panel.projects())
    threading.Thread(target=updates.keep_looking, args=(server.panel.projects, closed), name="overseer-updates", daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\npanel closed.")
        return 0
    finally:
        closed.set()
        server.server_close()
        for project in server.panel.projects():
            project.close()
    if updates.again:
        restart(**{UPDATED_FROM: __version__})
    return 0
