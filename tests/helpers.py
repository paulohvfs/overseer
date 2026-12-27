"""What several test modules share: repositories with an `origin`, usage data, fake agents and a fake clock."""

from __future__ import annotations

import contextlib
import copy
import http.client
import io
import itertools
import json
import os
import pathlib
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple
from unittest import mock

from overseer import cli
from overseer.config import OverseerConfig
from overseer.decisions import stop_decisions_servers
from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter, ProviderResult

NOW = 1_800_000_000.0
REVIEW_ROLES = ("review", "re_review", "final_review")
AGENT_NAMES = ("claude", "codex", "agy")
EXTRA_NAMES = ("opencode",)  # not there unless a test puts it there

# (role, prompt path, answer path, id of the session to resume) -> result
Handler = Callable[[str, pathlib.Path, pathlib.Path, Optional[str]], ProviderResult]
PreHook = Callable[[pathlib.Path], None]
# (harness, provider, role, prompt text, answer path) -> result
Behaviour = Callable[["Harness", str, str, str, pathlib.Path], ProviderResult]


_author_dates = itertools.count(1_000_000_000)


def next_author_date() -> None:
    """Commits made from now on have another author date than those before: by it Overseer recognises a rewritten
    one, and here many are made in the same second. An amend, a rebase and a cherry-pick keep the date they find."""
    os.environ["GIT_AUTHOR_DATE"] = f"{next(_author_dates)} +0000"


def git(repo: pathlib.Path, *args: str, check: bool = True) -> str:
    next_author_date()
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check).stdout.strip()


def install_hook(repo: pathlib.Path, name: str, body: str) -> None:
    path = repo / ".git" / "hooks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def init_repo(root: pathlib.Path) -> pathlib.Path:
    """A repository with one commit."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def add_origin(root: pathlib.Path, repo: pathlib.Path) -> pathlib.Path:
    """A bare `origin` on disk that has what the repository has."""
    origin = root / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    return origin


def write_codex_quota(home: pathlib.Path, five_hour: float, weekly: float) -> None:
    sess = home / ".codex" / "sessions"
    sess.mkdir(parents=True, exist_ok=True)
    limits = {
        "primary": {"used_percent": five_hour, "resets_at": NOW + 3600},
        "secondary": {"used_percent": weekly, "resets_at": NOW + 86400 * 4},
    }
    (sess / "s.jsonl").write_text(json.dumps({"payload": {"rate_limits": limits}}) + "\n", encoding="utf-8")


def write_claude_quota(home: pathlib.Path, five_hour: float, weekly: float) -> None:
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    usage = {
        "updated_at": NOW,
        "five_hour": {"used_percentage": five_hour, "resets_at": NOW + 3600},
        "seven_day": {"used_percentage": weekly, "resets_at": NOW + 86400 * 4},
    }
    (home / ".claude" / "usage.json").write_text(json.dumps(usage), encoding="utf-8")


def agy_json(u5: float, uwk: float) -> str:
    """What `agy usage` prints."""
    buckets = [
        {"window": "5h", "remaining_fraction": (100.0 - u5) / 100.0},
        {"window": "weekly", "remaining_fraction": (100.0 - uwk) / 100.0},
    ]
    return json.dumps({"command": {"data": {"groups": [{"name": "Gemini", "buckets": buckets}]}}})


def setup_repo(root: pathlib.Path, *, claude_5h: float = 95.0, codex_5h: float = 15.0) -> Tuple[pathlib.Path, pathlib.Path, Dict[str, str]]:
    """A repository, a home directory with usage data, and an environment where every agent CLI does nothing."""
    repo, home, fake_bin = init_repo(root), root / "home", root / "bin"
    write_claude_quota(home, claude_5h, 30.0)
    write_codex_quota(home, codex_5h, 20.0)
    fake_bin.mkdir()
    for name in AGENT_NAMES:
        path = fake_bin / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
    return repo, home, {"PATH": str(fake_bin)}


def wait_for(condition: Callable[[], bool], timeout: float = 60.0) -> bool:
    # It takes this long only where it fails, and a computer with much to do may be slow
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def is_running(pid: int) -> bool:
    """Whether the process still runs; one that ended and nobody reaped (a zombie) does not count."""
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()
    return bool(state) and not state.startswith("Z")


def result(provider: str, role: str, out: pathlib.Path, status: str = "DONE", code: int = 0, reason: str = "") -> ProviderResult:
    return ProviderResult(provider, role, status, code, out, pathlib.Path(f"{out}.log"), reason=reason)


class FakeAdapter(ProviderAdapter):
    """An agent that is a function of the test. As a custom provider may do, it runs no process."""

    def __init__(self, name: str, repo_root: pathlib.Path, handler: Handler) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._handler = handler

    def run(  # type: ignore[override]
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        next_author_date()
        return self._handler(role, prompt_path, out_path, resume_id)


class RecordingAdapter(FakeAdapter):
    """Notes (provider, role) and gives the same answer every time."""

    def __init__(self, name: str, repo_root: pathlib.Path, calls: List[Tuple[str, str]]) -> None:
        def answer(role: str, _prompt: pathlib.Path, out: pathlib.Path, _resume: Optional[str]) -> ProviderResult:
            calls.append((name, role))
            out.write_text("fake answer\n", encoding="utf-8")
            return result(name, role, out)

        super().__init__(name, repo_root, answer)


def origin_ref(origin: pathlib.Path, branch: str = "main") -> str:
    return git(origin, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False)


def make_overseer(
    root: pathlib.Path,
    adapters_for: Callable[[pathlib.Path], Dict[str, ProviderAdapter]],
    *,
    with_origin: bool = False,
    **config: object,
) -> Tuple[Overseer, pathlib.Path, Optional[pathlib.Path], io.StringIO]:
    repo, home, env = setup_repo(root)
    origin = add_origin(root, repo) if with_origin else None
    out = io.StringIO()
    ov = Overseer(
        OverseerConfig(repo_root=repo, **config),  # type: ignore[arg-type]
        out_stream=out,
        home_dir=home,
        base_env=env,
        adapters=adapters_for(repo),
        agy_usage_runner=lambda _e: (0, agy_json(10.0, 75.0)),
        now_fn=lambda: NOW,
    )
    return ov, repo, origin, out


def run_repl(ov: Overseer, lines: List[str]) -> int:
    """A session where these lines are typed, and then Ctrl+D."""
    it = iter(lines)

    def input_fn(_prompt: str) -> str:
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    return ov.run_repl(input_fn=input_fn, draw_initial_header=False)


def approve(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
    out.write_text("Spec ok\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
    return result("antigravity", role, out)


def idle(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
    out.write_text("Nothing left to do.\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
    return result("codex", role, out)


class LoopHarness:
    """A repository with a bare `origin`, codex as implementer and antigravity as reviewer.

    `pre(repo)` runs after the first push and before Overseer exists: there a test prepares what the user
    has (a branch, uncommitted files, hooks, git configuration of the repository).
    """

    def __init__(
        self,
        root: pathlib.Path,
        *,
        review: Handler = approve,
        impl: Optional[Handler] = None,
        pre: Optional[PreHook] = None,
        **config: object,
    ) -> None:
        self.repo, self.home, self.env = setup_repo(root)
        self.origin = add_origin(root, self.repo)
        if pre is not None:
            pre(self.repo)
        self.calls: List[Tuple[str, str]] = []
        self.prompts: List[Tuple[str, str, str]] = []
        self.out = io.StringIO()

        def default_impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (self.repo / "feature.txt").write_text(f"v{len(self.calls)}\n", encoding="utf-8")
            out.write_text("Suggested commit: feat: add feature\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
            return result("codex", role, out)

        def track(name: str, handler: Handler) -> Handler:
            def wrapped(role: str, prompt: pathlib.Path, out: pathlib.Path, resume: Optional[str]) -> ProviderResult:
                self.calls.append((name, role))
                self.prompts.append((name, role, prompt.read_text(encoding="utf-8")))
                return handler(role, prompt, out, resume)

            return wrapped

        def codex(role: str, prompt: pathlib.Path, out: pathlib.Path, resume: Optional[str]) -> ProviderResult:
            # An implementer that is asked to review approves: a test that sees the push has caught it.
            if role in ("review", "re_review"):
                out.write_text("OVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
                return result("codex", role, out)
            return (impl or default_impl)(role, prompt, out, resume)

        self.adapters = {
            "claude": FakeAdapter("claude", self.repo, track("claude", review)),
            "codex": FakeAdapter("codex", self.repo, track("codex", codex)),
            "antigravity": FakeAdapter("antigravity", self.repo, track("antigravity", review)),
        }
        config.setdefault("auto_push", True)
        self.ov = self.make_overseer(OverseerConfig(repo_root=self.repo, **config))  # type: ignore[arg-type]

    def make_overseer(self, config: OverseerConfig) -> Overseer:
        return Overseer(
            config,
            out_stream=self.out,
            home_dir=self.home,
            base_env=self.env,
            adapters=self.adapters,
            agy_usage_runner=lambda _e: (0, agy_json(10.0, 75.0)),
            now_fn=lambda: NOW,
        )

    def impl_turns(self) -> int:
        return sum(1 for name, role in self.calls if name == "codex" and role not in ("review", "re_review"))

    def review_turns(self) -> int:
        return sum(1 for _name, role in self.calls if role in ("review", "re_review"))

    def remote_ref(self, branch: str, remote: Optional[pathlib.Path] = None) -> str:
        return origin_ref(remote or self.origin, branch)

    def remote_branches(self, remote: Optional[pathlib.Path] = None) -> List[str]:
        out = git(remote or self.origin, "for-each-ref", "--format=%(refname)", "refs/heads")
        return sorted(line[len("refs/heads/") :] for line in out.splitlines() if line)

    def remote_files(self, branch: str = "main") -> List[str]:
        """Every path in any commit that can be reached from origin/<branch>."""
        if not self.remote_ref(branch):
            return []
        out = git(self.origin, "log", "--format=", "--name-only", f"refs/heads/{branch}")
        return sorted({line for line in out.splitlines() if line})

    def remote_grep(self, needle: str, branch: str = "main") -> List[str]:
        """The files at the tip of origin/<branch> that contain `needle`."""
        out = git(self.origin, "grep", "-l", "-F", needle, f"refs/heads/{branch}", check=False)
        return [line.split(":", 1)[-1] for line in out.splitlines() if line]

    def exit_code(self, outcomes: list) -> int:
        """What `overseer continue` returns for these outcomes (cli.py)."""
        return 0 if outcomes and outcomes[-1].ok and not self.ov.loop_failed else 1


class LoopCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = pathlib.Path(td.name).resolve()

    def harness(self, **kwargs: object) -> LoopHarness:
        return LoopHarness(self.tmp / "w", **kwargs)  # type: ignore[arg-type]


class Harness:
    """A repository with a bare `origin` and three fake agents, driven by one function.

    By default only codex and antigravity have quota left (claude is at 95% of its 5h window): the router
    gives the implementation to codex and the review to antigravity. `calls` has the (provider, role) of
    every turn, and `prompts` its prompt too.
    """

    def __init__(
        self,
        root: pathlib.Path,
        behaviour: Behaviour,
        *,
        claude_5h: float = 95.0,
        codex_5h: float = 15.0,
        agy: Tuple[float, float] = (10.0, 75.0),
        **config: object,
    ) -> None:
        self.root = root
        self.repo, self.home, self.env = setup_repo(root, claude_5h=claude_5h, codex_5h=codex_5h)
        self.origin = add_origin(root, self.repo)
        self.agy = agy
        self.clock = NOW
        self.calls: List[Tuple[str, str]] = []
        self.prompts: List[Tuple[str, str, str]] = []
        self.out = io.StringIO()
        self.behaviour, self.config = behaviour, config
        self.ov = self.new_overseer(behaviour, **config)

    def in_worktree(self, path: pathlib.Path) -> "Harness":
        """The same agents and settings with the Overseer of another worktree of the repository."""
        other = copy.copy(self)
        other.repo, other.calls, other.prompts, other.out = path, [], [], io.StringIO()
        other.new_overseer(self.behaviour, **self.config)
        return other

    def new_overseer(self, behaviour: Behaviour, **config: object) -> Overseer:
        """Another Overseer over the same repository, as a second `overseer continue` would be."""

        def make(name: str) -> FakeAdapter:
            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _resume: Optional[str]) -> ProviderResult:
                text = prompt.read_text(encoding="utf-8")
                self.calls.append((name, role))
                self.prompts.append((name, role, text))
                return behaviour(self, name, role, text, out)

            return FakeAdapter(name, self.repo, handler)

        config.setdefault("auto_push", True)
        self.ov = Overseer(
            OverseerConfig(repo_root=self.repo, **config),  # type: ignore[arg-type]
            out_stream=self.out,
            home_dir=self.home,
            base_env=self.env,
            adapters={n: make(n) for n in ("claude", "codex", "antigravity")},
            agy_usage_runner=lambda _e: (0, agy_json(*self.agy)),
            now_fn=lambda: self.clock,
        )
        return self.ov

    def run(self, goal: str = "Build feature", *, max_steps: int = 1) -> None:
        self.ov.run_autonomous_loop(goal, max_steps=max_steps, draw_header=False)

    def head(self) -> str:
        return git(self.repo, "rev-parse", "HEAD")

    def origin_ref(self, branch: str = "main") -> str:
        return origin_ref(self.origin, branch)

    def origin_files(self, branch: str = "main") -> List[str]:
        return git(self.origin, "ls-tree", "-r", "--name-only", f"refs/heads/{branch}", check=False).splitlines()

    def origin_has_commit(self, sha: str, branch: str = "main") -> bool:
        """Whether `sha` is in the published history of origin/<branch>."""
        args = ["git", "-C", str(self.origin), "merge-base", "--is-ancestor", sha, f"refs/heads/{branch}"]
        return subprocess.run(args, capture_output=True, check=False).returncode == 0

    def review_calls(self, start: int = 0) -> List[Tuple[str, str]]:
        return [c for c in self.calls[start:] if c[1] in REVIEW_ROLES]

    def review_prompts(self, start: int = 0) -> List[str]:
        return [text for _prov, role, text in self.prompts[start:] if role in REVIEW_ROLES]

    def notices(self) -> str:
        return self.out.getvalue()


def reply(provider: str, role: str, out: pathlib.Path, text: str) -> ProviderResult:
    out.write_text(text, encoding="utf-8")
    return result(provider, role, out)


def reply_approved(provider: str, role: str, out: pathlib.Path) -> ProviderResult:
    return reply(provider, role, out, "Spec ok.\nOVERSEER_REVIEW: APPROVED\n")


def reply_rejected(provider: str, role: str, out: pathlib.Path, why: str = "Critical: wrong behaviour") -> ProviderResult:
    return reply(provider, role, out, f"{why}\nOVERSEER_REVIEW: REJECTED\n")


def reply_implemented(h: Harness, provider: str, role: str, out: pathlib.Path, *, name: str = "feature.txt", signal: str = "DONE") -> ProviderResult:
    (h.repo / name).write_text(f"written in turn {len(h.calls)}\n", encoding="utf-8")
    return reply(provider, role, out, f"Suggested commit: feat: add {name}\nOVERSEER_NEXT: {signal}\n")


def implement_then_approve(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
    if role in REVIEW_ROLES:
        return reply_approved(provider, role, out)
    return reply_implemented(h, provider, role, out)


def prompt_points_at(prompt: str, *shas: str) -> bool:
    """Whether a review prompt leads the reviewer to one of these commits.

    It may name one of them (7 digits or more), as the commit itself or as the published base of a range
    `base..HEAD`, or describe the range from the upstream (`origin/<branch>..`, `@{u}..`). The line
    `- Current HEAD:` does not count: every prompt has it, and it does not say what to review.
    """
    body = "\n".join(line for line in prompt.splitlines() if not line.startswith("- Current HEAD:"))
    if any(sha and sha[:7] in body for sha in shas):
        return True
    return bool(re.search(r"origin/|@\{u(?:pstream)?\}", body))


# Notes how it was called, writes a file when the test asks for one, and answers with the text the test left.
FAKE_AGENT = r'''#!{python}
import json, os, pathlib, sys
name = os.path.basename(sys.argv[0])
base = pathlib.Path(os.environ["FAKE_AGENT_DIR"])
args = sys.argv[1:]
with (base / "calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"bin": name, "argv": args}}) + "\n")
if name == "agy" and args[:1] == ["usage"]:
    print(json.dumps({{"command": {{"data": {{"groups": [{{"name": "Gemini", "buckets": [
        {{"window": "5h", "remaining_fraction": 0.9}}, {{"window": "weekly", "remaining_fraction": 0.9}}]}}]}}}}}}))
    sys.exit(0)
if (base / ("touch-" + name)).exists():
    n = len(list(pathlib.Path.cwd().glob("feature-*.txt")))
    (pathlib.Path.cwd() / ("feature-%d.txt" % n)).write_text("x\n", encoding="utf-8")
reply_file = base / ("reply-" + name + ".txt")
reply = reply_file.read_text(encoding="utf-8") if reply_file.exists() else "ok\n"
if "-o" in args:
    pathlib.Path(args[args.index("-o") + 1]).write_text(reply, encoding="utf-8")
else:
    sys.stdout.write(reply)
'''


def system_path() -> str:
    """The system directories (git, sh) without any agent CLI in them."""
    dirs = [d for d in ("/usr/bin", "/bin") if os.path.isdir(d) and not any(os.path.exists(os.path.join(d, n)) for n in (*AGENT_NAMES, *EXTRA_NAMES))]
    return os.pathsep.join(dirs)


class Sandbox:
    """A repository, a home directory, and a PATH whose agent CLIs are fakes."""

    def __init__(self, root: pathlib.Path, *, bins: Tuple[str, ...] = ("codex",)) -> None:
        self.root = root.resolve()
        self.repo, self.home, self.bin, self.agent_dir = (self.root / n for n in ("repo", "home", "bin", "agent"))
        for d in (self.repo, self.home, self.bin, self.agent_dir):
            d.mkdir()
        for args in (["init", "-q", "-b", "main"], ["config", "user.name", "Test"], ["config", "user.email", "test@example.com"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "init"], check=True)
        if not shutil.which("git", path=system_path()):
            wrapper = self.bin / "git"
            wrapper.write_text(f'#!/bin/sh\nexec "{shutil.which("git")}" "$@"\n', encoding="utf-8")
            wrapper.chmod(0o755)
        for name in bins:
            self.add_bin(name)
        now = time.time()
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "usage.json").write_text(
            json.dumps(
                {
                    "updated_at": now,
                    "five_hour": {"used_percentage": 10.0, "resets_at": now + 3600},
                    "seven_day": {"used_percentage": 10.0, "resets_at": now + 86400 * 4},
                }
            ),
            encoding="utf-8",
        )
        sessions = self.home / ".codex" / "sessions"
        sessions.mkdir(parents=True)
        rate = {"primary": {"used_percent": 10.0, "resets_at": now + 3600}, "secondary": {"used_percent": 10.0, "resets_at": now + 86400 * 4}}
        (sessions / "s.jsonl").write_text(json.dumps({"payload": {"rate_limits": rate}}) + "\n", encoding="utf-8")

    def add_bin(self, name: str) -> None:
        path = self.bin / name
        path.write_text(FAKE_AGENT.format(python=sys.executable), encoding="utf-8")
        path.chmod(0o755)

    def write_config(self, data: object) -> None:
        text = data if isinstance(data, str) else json.dumps(data)
        (self.repo / "overseer.json").write_text(text, encoding="utf-8")

    def reply(self, name: str, text: str, *, touch: bool = False) -> None:
        (self.agent_dir / f"reply-{name}.txt").write_text(text, encoding="utf-8")
        if touch:
            (self.agent_dir / f"touch-{name}").write_text("1", encoding="utf-8")

    def agent_runs(self) -> List[Dict[str, object]]:
        """The turns that ran: the calls of the fake CLIs, except `agy usage`."""
        log = self.agent_dir / "calls.jsonl"
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()] if log.exists() else []
        return [c for c in calls if not (c["bin"] == "agy" and c["argv"][:1] == ["usage"])]

    def env(self) -> Dict[str, str]:
        return {
            "PATH": str(self.bin) + os.pathsep + system_path(),
            "HOME": str(self.home),
            "FAKE_AGENT_DIR": str(self.agent_dir),
            "NO_COLOR": "1",
            "OVERSEER_LIVE_MESSAGES": "off",  # these fakes take their prompt as an argument
            "GIT_CONFIG_NOSYSTEM": "1",
        }

    def run_cli(
        self, argv: List[str], *, extra_env: Optional[Dict[str, str]] = None, cwd: Optional[pathlib.Path] = None
    ) -> Tuple[object, str, str]:
        """Runs `overseer <argv>` in this process, inside the repository, and returns (code, stdout, stderr).
        The code is "EXC <type>: <message>" when an exception escapes."""
        out, err = io.StringIO(), io.StringIO()
        env = dict(self.env(), **(extra_env or {}))
        old_cwd = os.getcwd()
        os.chdir(cwd or self.repo)
        try:
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stdin", io.StringIO("")), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc: object = cli.main(list(argv))
                except SystemExit as exc:
                    rc = exc.code
                except BaseException as exc:  # noqa: BLE001
                    rc = f"EXC {type(exc).__name__}: {exc}"
        finally:
            os.chdir(old_cwd)
        return rc, out.getvalue(), err.getvalue()


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.sb = Sandbox(pathlib.Path(self._td.name))


# A fake CLI: it does what `<name>.json`, next to it, says. It writes down its arguments and its stdin, and
# writes to `--log-file`, appending as a logger does, before it writes to stderr.
SCRIPTED_CLI = r"""
import json, pathlib, sys, time
bin_dir, name, argv = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
cfg_path = bin_dir / (name + ".json")
cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
def read_stdin():
    # Only a pipe or a file is read, and never for more than 0.3 s without data.
    import os, select, stat
    try:
        mode = os.fstat(0).st_mode
    except OSError:
        return ""
    if not (stat.S_ISFIFO(mode) or stat.S_ISREG(mode)):
        return ""
    chunks = []
    while select.select([0], [], [], 0.3)[0]:
        data = os.read(0, 65536)
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks).decode("utf-8", "replace")
with (bin_dir / (name + ".calls")).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "stdin": read_stdin()}) + "\n")
def opt(flag):
    return argv[argv.index(flag) + 1] if flag in argv else ""
if cfg.get("logfile_text") and opt("--log-file"):
    with open(opt("--log-file"), "a", encoding="utf-8") as fh:
        fh.write(cfg["logfile_text"])
sys.stderr.write(cfg.get("stderr", ""))
sys.stderr.flush()
time.sleep(cfg.get("sleep", 0))
if opt("-o") and cfg.get("o_text") is not None:
    pathlib.Path(opt("-o")).write_text(cfg["o_text"], encoding="utf-8")
sys.stdout.write(cfg.get("stdout", ""))
sys.stdout.flush()
sys.exit(cfg.get("exit", 0))
"""


class ScriptedClis:
    """A repository, a home directory with usage data, and fake claude/codex/agy on their own PATH."""

    def __init__(self, root: pathlib.Path) -> None:
        self.repo, self.home, self.bin = init_repo(root), root / "home", root / "bin"
        write_claude_quota(self.home, 30.0, 30.0)
        write_codex_quota(self.home, 15.0, 20.0)
        self.bin.mkdir()
        (self.bin / "_fakecli.py").write_text(SCRIPTED_CLI, encoding="utf-8")
        for name in AGENT_NAMES:
            self.install(name, stdout=f"plain answer from {name}\n")
        self.env = {"PATH": str(self.bin), "HOME": str(self.home), "OVERSEER_LIVE_MESSAGES": "off"}  # these fakes take their prompt as an argument
        self.out = io.StringIO()

    def install(self, name: str, **behavior: object) -> None:
        wrapper = self.bin / name
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{self.bin / "_fakecli.py"}" "{self.bin}" "{name}" "$@"\n', encoding="utf-8"
        )
        wrapper.chmod(0o755)
        (self.bin / f"{name}.json").write_text(json.dumps(behavior), encoding="utf-8")

    def calls(self, name: str) -> List[Dict[str, object]]:
        path = self.bin / f"{name}.calls"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def argv_of(self, name: str) -> List[List[str]]:
        return [list(call["argv"]) for call in self.calls(name)]  # type: ignore[call-overload]

    def overseer(self, **config: object) -> Overseer:
        return Overseer(
            OverseerConfig(repo_root=self.repo, **config),  # type: ignore[arg-type]
            out_stream=self.out,
            home_dir=self.home,
            base_env=self.env,
            agy_usage_runner=lambda _e: (0, agy_json(10.0, 75.0)),
            now_fn=lambda: NOW,
        )


def free_ports(span: int) -> int:
    """The first of `span` free ports in a row on 127.0.0.1, taken at random so that suites that run together do not meet."""
    for _ in range(300):
        base = random.randint(20000, 60000)
        with contextlib.ExitStack() as bound:
            try:
                for port in range(base, base + span):
                    bound.enter_context(socket.socket()).bind(("127.0.0.1", port))
            except OSError:
                continue
            return base
    raise RuntimeError("no range of free ports")


class DecisionServersCase(unittest.TestCase):
    """Starts decisions servers for the repositories of a temporary directory."""

    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.base = free_ports(24)
        self.addCleanup(stop_decisions_servers)

    def make_repo(self, name: str, *, sub: str = ".overseer", marker: Optional[str] = None) -> pathlib.Path:
        """A directory with one decision, whose title is `marker`."""
        repo = self.root / name
        (repo / sub).mkdir(parents=True, exist_ok=True)
        item = {"id": f"id-{name}", "title": marker or f"MARKER-{name}", "options": [{"id": "a", "text": "A"}]}
        (repo / sub / "decisions.json").write_text(json.dumps([item]), encoding="utf-8")
        return repo

    def fetch(self, url: str) -> str:
        """The page at the URL, or "" when nothing there speaks HTTP."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=2) as resp:
                return resp.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            return ""
