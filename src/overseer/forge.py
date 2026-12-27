"""The pull requests of the stories, through the GitHub CLI (`gh`) of the user.

Overseer calls it and not the agents: they have no network in their sandbox, and who merges is the choice of the user.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import pathlib
import re
import subprocess
import tempfile
import urllib.parse
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Tuple

from .preflight import find_executable
from .ui import plain_line, strip_control

GH_SECONDS = 60.0
LOG_LINES = 150
LOG_CHARS = 12_000
_REMOTE_RE = re.compile(r"^(?:[a-z+]+://(?:[^@/]*@)?|(?:[^@/:]+@)?)(?P<host>[^/:]+)(?::\d+)?[/:](?P<path>[^?#]+?)(?:\.git)?/?$")
_ACCOUNT_RE = re.compile(r"Logged in to \S+ (?:account|as) (\S+)")
_RUN_RE = re.compile(r"/actions/runs/(\d+)")
_JOB_RE = re.compile(r"/actions/runs/\d+/job/(\d+)")
_FAILED = ("FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE")
_STOPPED = ("CANCELLED", "ACTION_REQUIRED", "STALE")  # by somebody, or until somebody lets it go on
_LINK_RE = re.compile(r"https?://\S+")

Runner = Callable[[List[str], Mapping[str, str]], Tuple[int, str, str]]


class ForgeError(Exception):
    """What does not work, in words for the user."""


class Place(NamedTuple):
    host: str
    path: str  # owner/name


@dataclasses.dataclass(frozen=True)
class Check:
    name: str
    state: str  # passed, failed, stopped or running
    url: str = ""


@dataclasses.dataclass(frozen=True)
class Pull:
    number: int
    url: str
    state: str = "OPEN"  # MERGED or CLOSED
    head: str = ""
    merged_as: str = ""
    checks: Tuple[Check, ...] = ()
    conflicts: bool = False  # with the branch that it goes into: GitHub runs no CI then
    behind: bool = False  # that branch has something new, and GitHub merges only what has it too
    unsure: bool = False  # GitHub is still looking whether it can be merged


def _named_in_ssh(host: str) -> str:
    """What the configuration of ssh calls `host`: somebody with two accounts has a name for each."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        said = subprocess.run(["ssh", "-G", host], capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=10, check=False).stdout
        return next((line.split()[1] for line in said.splitlines() if line.startswith("hostname ")), host)
    return host


def place_of(url: str, *, named: Callable[[str], str] = _named_in_ssh) -> Optional[Place]:
    """The host and the repository in the address of a remote, or None for a path of this computer."""
    found = _REMOTE_RE.match(url.strip())
    if not found or found["path"].count("/") != 1 or found["path"].startswith(".") or found["host"].startswith("-"):
        return None
    host = found["host"].lower()
    if "." not in host and not re.match(r"https?:", url.strip()):
        host = named(found["host"]).lower()
    return Place(host, found["path"]) if "." in host else None


_NAMES = {"github": "GitHub", "gitlab": "GitLab", "bitbucket": "Bitbucket", "codeberg": "Codeberg"}


def home_of(url: str, *, named: Callable[[str], str] = _named_in_ssh) -> Optional[Dict[str, str]]:
    """The page of the repository for a browser, and what the place is called, from the address of a remote."""
    url = url.strip()
    found = _REMOTE_RE.match(url)
    if not found or found["host"].startswith("-") or found["path"].startswith((".", "/")) or not re.match(r"(?:https?|ssh|git|git\+ssh)://|(?![a-z+]+://)[^/]+:", url):
        return None
    host, scheme = found["host"].lower(), "https"
    if web := re.match(r"https?:", url):
        parts = urllib.parse.urlsplit(url)
        scheme, port = web[0][:-1], re.search(r":\d+$", parts.netloc)
        where = host + (port[0] if port else "")
    else:
        where = host = re.sub(r"^(?:alt)?ssh\.(?=(?:github|gitlab|bitbucket)\.)", "", named(found["host"]).lower() if "." not in host else host)
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) or host.startswith("ssh."):  # a folder, or a server without such pages
        return None
    return {"name": next((name for word, name in _NAMES.items() if word in host.split(".")), host), "url": f"{scheme}://{where}/{urllib.parse.quote(found['path'], safe='/~@:+%')}"}


def link_in(said: str) -> str:
    """Where a server says that a pull request can be opened: GitHub, GitLab and others answer a push with it."""
    links = [link.rstrip(".,)") for link in _LINK_RE.findall(said)]
    return next((link for link in links if re.search(r"/(?:pull|pull-requests|merge_requests|compare)\b", link)), "")


def has_workflows(repo_root: pathlib.Path) -> bool:
    """Whether the checkout has something that GitHub Actions runs for a pull request."""
    with contextlib.suppress(OSError):
        for path in (repo_root / ".github" / "workflows").iterdir():
            if path.suffix in (".yml", ".yaml") and re.search(r"\bpull_request(?:_target)?\b", path.read_text(encoding="utf-8", errors="replace")):
                return True
    return False


def _run(command: List[str], env: Mapping[str, str]) -> Tuple[int, str, str]:
    try:
        # Outside the repository: `gh` would read its configuration, which the agents can change.
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=GH_SECONDS, env=dict(env), cwd=tempfile.gettempdir(), check=False)
    except subprocess.TimeoutExpired:
        return 124, "", f"it did not answer in {GH_SECONDS:g} s"
    except OSError as exc:
        return 127, "", str(exc)
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def _reason(said: str) -> str:
    lines = [line.strip() for line in strip_control(said).splitlines() if line.strip()]
    return plain_line(lines[0].removeprefix("gh: ") if lines else "it did not say why")[:300]


class GitHub:
    """One repository, with an account of `gh` that may push to it."""

    def __init__(self, place: Place, repo_root: pathlib.Path, *, env: Optional[Mapping[str, str]] = None, run: Runner = _run) -> None:
        self.place = place
        self.account = ""
        self._env: Dict[str, str] = {**(os.environ if env is None else env), "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1", "CLICOLOR": "0"}
        self._env.pop("GH_REPO", None)
        self._root = repo_root
        self._gh = ""
        self._call = run
        self._method = "--merge"

    @property
    def _repo(self) -> str:
        return self.place.path if self.place.host == "github.com" else f"{self.place.host}/{self.place.path}"

    def _ask(self, *args: str, what: str) -> str:
        code, out, err = self._call([self._gh, *args], self._env)
        if code != 0:
            raise ForgeError(f"{what}: {_reason(err or out)}")
        return out

    def _json(self, *args: str, what: str) -> Any:
        out = self._ask(*args, what=what)
        try:
            return json.loads(out)
        except ValueError as exc:
            raise ForgeError(f"{what}: `gh` answered something that is not JSON") from exc

    def connect(self) -> "GitHub":
        """Finds `gh`, and the account that may push there: the one in use, or else another one that is logged in."""
        self._gh = find_executable("gh", self._env.get("PATH"), self._root)
        if not self._gh:
            raise ForgeError("the GitHub CLI is not installed. Get `gh` at https://cli.github.com and run `gh auth login`")
        host = self.place.host
        code, out, err = self._call([self._gh, "auth", "status", "--hostname", host], self._env)
        said = f"{out}\n{err}"
        accounts = _ACCOUNT_RE.findall(said)
        if not accounts:
            raise ForgeError(f"the GitHub CLI has no login for {host}. Run `gh auth login`")
        active = re.search(r"account (\S+)[^\n]*\n[^\n]*Active account: true", said)
        first = active[1] if active else accounts[0]
        tried: List[str] = []
        for account in dict.fromkeys([first, *accounts]):
            env = dict(self._env)
            if account != first:
                code, token, _ = self._call([self._gh, "auth", "token", "--hostname", host, "--user", account], self._env)
                if code != 0 or not token.strip():
                    continue
                env["GH_TOKEN" if host == "github.com" else "GH_ENTERPRISE_TOKEN"] = token.strip()
            code, out, err = self._call([self._gh, "api", "--hostname", host, f"repos/{self.place.path}"], env)
            data: Any = None
            with contextlib.suppress(ValueError):
                data = json.loads(out) if code == 0 else None
            if isinstance(data, dict) and isinstance(data.get("permissions"), dict) and data["permissions"].get("push"):
                self._env, self.account = env, account
                # One commit for each story is the easiest to read, and to take back.
                self._method = next((flag for name, flag in (("allow_squash_merge", "--squash"), ("allow_merge_commit", "--merge"), ("allow_rebase_merge", "--rebase")) if data.get(name)), "--merge")
                return self
            tried.append(f"{account} ({'it may only read' if isinstance(data, dict) else _reason(err or out)})")
        raise ForgeError(f"no login of the GitHub CLI may push to {self.place.path}: {', '.join(tried)}")

    def open(self, *, branch: str, base: str, title: str, body: str) -> Pull:
        """The pull request of the branch: the one that is open, or a new one."""
        found = self._json("pr", "list", "-R", self._repo, "--head", branch, "--base", base, "--state", "open", "--json", "number,url", what="GitHub does not list the pull requests")
        if isinstance(found, list) and found:
            return Pull(int(found[0]["number"]), str(found[0]["url"]))
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as text:
            text.write(body)
        try:
            out = self._ask("pr", "create", "-R", self._repo, "--head", branch, "--base", base, "--title", title, "--body-file", text.name, what="The pull request was not opened")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(text.name)
        made = re.search(r"https?://\S+/pull/(\d+)", out)
        if not made:
            raise ForgeError("GitHub did not say which pull request it opened")
        return Pull(int(made[1]), made[0])

    def look(self, number: int) -> Pull:
        data = self._json("pr", "view", str(number), "-R", self._repo, "--json", "number,url,state,headRefOid,mergeCommit,mergeable,mergeStateStatus,statusCheckRollup", what=f"GitHub does not tell how pull request {number} is")
        if not isinstance(data, dict):
            raise ForgeError(f"GitHub does not tell how pull request {number} is")
        merged = data.get("mergeCommit")
        checks = [_check(raw) for raw in data.get("statusCheckRollup") or [] if isinstance(raw, dict)]
        return Pull(number, str(data.get("url") or ""), str(data.get("state") or "OPEN"), str(data.get("headRefOid") or ""), str(merged.get("oid") or "") if isinstance(merged, dict) else "", _latest(checks), data.get("mergeable") == "CONFLICTING", data.get("mergeStateStatus") == "BEHIND", data.get("mergeable") == "UNKNOWN")

    def log_of(self, check: Check) -> str:
        """The end of what a check that failed said, or "" when it does not run in GitHub Actions."""
        run = _RUN_RE.search(check.url)
        if not run:
            return ""
        code, out, _ = self._call([self._gh, "run", "view", run[1], "-R", self._repo, "--log-failed"], self._env)
        if code != 0:
            return ""
        # Each line begins with the job, the step and the time.
        lines = [re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", line.split("\t", 2)[-1]) for line in strip_control(out).splitlines()]
        return "\n".join(lines[-LOG_LINES:])[-LOG_CHARS:]

    def not_started(self, check: Check) -> str:
        """Why GitHub failed a check without running anything of it, or "" when it did run. An account without minutes
        gets this, and nothing in the repository can fix it."""
        job = _JOB_RE.search(check.url)
        if not job:
            return ""
        there = ("api", "--hostname", self.place.host)
        with contextlib.suppress(ForgeError):
            data = self._json(*there, f"repos/{self.place.path}/actions/jobs/{job[1]}", what="No job")
            if isinstance(data, dict) and data.get("steps") == []:
                notes: Any = None
                with contextlib.suppress(ForgeError):
                    notes = self._json(*there, f"repos/{self.place.path}/check-runs/{job[1]}/annotations", what="No annotations")
                said = [note["message"] for note in notes if isinstance(note, dict) and isinstance(note.get("message"), str)] if isinstance(notes, list) else []
                return _reason("\n".join(said))
        return ""

    def merge(self, number: int, sha: str, said: Optional[Tuple[str, str]] = None) -> None:
        """Merges exactly that commit: nothing that was pushed since goes along. `said` is the message, where GitHub would
        take one that also speaks of the pull request under this one."""
        message = ["--subject", said[0], "--body", said[1]] if said and self._method == "--squash" else []
        self._ask("pr", "merge", str(number), "-R", self._repo, self._method, "--match-head-commit", sha, *message, what=f"Pull request {number} was not merged")

    @property
    def stacks(self) -> bool:
        """Whether a pull request can be merged after another one that it was built on top of. A rebase makes that one anew."""
        return self._method != "--rebase"

    def rest_on(self, number: int, branch: str, sha: str, *, under: str, merged: str) -> str:
        """The pull request was built on `under`, which is `merged` now, as one new commit. To git, both of them changed the
        same places then. So `sha` gets that commit as a parent, when it has the same files as `under`. No file is
        different after that: what CI said holds, and it does not run again. Returns the new commit, or "" when that is
        not so, or when GitHub asks for checks on the last commit."""
        if self._method != "--squash" or self._needs_checks(number):
            return ""
        there = ("api", "--hostname", self.place.host)
        kept, new, tree = (str(self._json(*there, f"repos/{self.place.path}/git/commits/{commit}", what=f"GitHub does not show {commit[:7]}")["tree"]["sha"]) for commit in (under, merged, sha))
        if kept != new:
            return ""
        told = ["-f", f"message=Bring {branch} together with what was merged [skip ci]", "-f", f"tree={tree}", "-f", f"parents[]={sha}", "-f", f"parents[]={merged}"]
        made = str(self._json(*there, f"repos/{self.place.path}/git/commits", *told, what="GitHub did not make the commit")["sha"])
        self._ask(*there, "-X", "PATCH", f"repos/{self.place.path}/git/refs/heads/{branch}", "-f", f"sha={made}", what=f"{branch} did not get what was merged")
        return made

    def _needs_checks(self, number: int) -> bool:
        """Whether the rules of the repository ask for checks. Without a clear answer they do."""
        code, _, err = self._call([self._gh, "pr", "checks", str(number), "-R", self._repo, "--required", "--json", "name"], self._env)
        return code == 0 or "no required checks" not in err

    def withdraw(self, number: int, branch: str, why: str) -> None:
        """Closes a pull request that is not merged, and takes its branch away, so that the story can have a new one."""
        if self.look(number).state == "OPEN":
            self._ask("pr", "close", str(number), "-R", self._repo, "--comment", why, what=f"Pull request {number} was not closed")
        if self._call([self._gh, "api", "--hostname", self.place.host, f"repos/{self.place.path}/git/ref/heads/{branch}"], self._env)[0] == 0:
            self._ask("api", "--hostname", self.place.host, "-X", "DELETE", f"repos/{self.place.path}/git/refs/heads/{branch}", what=f"{branch} stays on GitHub")

    def drop_branch(self, branch: str) -> None:
        with contextlib.suppress(ForgeError):  # GitHub may do it by itself
            self._ask("api", "--hostname", self.place.host, "-X", "DELETE", f"repos/{self.place.path}/git/refs/heads/{branch}", what="The branch stays")


def _check(raw: Dict[str, Any]) -> Check:
    """One of GitHub Actions and other apps, or a status that a service sets on the commit."""
    if "context" in raw:
        name, said, url = raw.get("context"), str(raw.get("state") or ""), raw.get("targetUrl")
        state = "failed" if said in _FAILED else "passed" if said == "SUCCESS" else "running"
    else:
        name, url = raw.get("name"), raw.get("detailsUrl")
        said = str(raw.get("conclusion") or "") if raw.get("status") == "COMPLETED" else ""
        state = "running" if not said else "failed" if said in _FAILED else "stopped" if said in _STOPPED else "passed"
        name = f"{raw['workflowName']}: {name}" if raw.get("workflowName") and raw.get("workflowName") != name else name
    return Check(plain_line(name or "a check")[:120], state, str(url or ""))


def _latest(checks: List[Check]) -> Tuple[Check, ...]:
    """One that ran again is there twice, the last time at the end."""
    return tuple({check.name: check for check in checks}.values())
