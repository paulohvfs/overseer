"""The services that the agents reach through MCP, such as Figma, an issue tracker or a database.

The CLI of each agent has its own list of them and its own logins, for the account that it works with. So Overseer asks the
CLI what there is, and has the CLI add a service, log in to it and take it out. No key and no login is kept here, and what
the user types goes to the CLI and nowhere else.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import http.client
import json
import os
import queue
import re
import shlex
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Tuple

from . import opencode
from .config import OverseerConfig
from .live import read_json
from .preflight import inspection_binary, inspection_env
from .providers import start_process, stop_process_tree
from .quotas import CODEX_HELLO
from .ui import BOLD, FG_GRAY, FG_GREEN, FG_YELLOW, fit, fold, format_notice, plain_line, style
from .words import name_of, plural, runs_on, sentence

PROVIDERS = ("claude", "codex", "antigravity", "opencode", "devin")
# What says which account it is
_ACCOUNT = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "antigravity": "HOME", "opencode": "HOME", "devin": "HOME"}
LOGS_IN = ("claude", "codex")
# The others open the browser of this computer by themselves, or only log in on their own screen
_BY_HAND = {"antigravity": "on its own screen: open `agy` in this project, type /mcp, choose {name}, and then Authenticate", "opencode": "with `opencode mcp auth {name}`, in this project and on this computer",
            "devin": "with `devin mcp login {name}`, on this computer"}
MAX_KEYS, MAX_WHERE = 20, 2000
ASK_SECONDS = 20.0
SETTLE_SECONDS = 12.0  # for a service that takes long to answer
LOGIN_SECONDS = 600.0
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_SIGNS_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]|[\r\x00-\x08\x0b-\x1a]")
_LINK_RE = re.compile(r"https?://[^\s\"'<>]*[?&]redirect_uri=[^\s\"'<>]*")
_HERE = ("127.0.0.1", "localhost", "::1")
_RUNNERS = ("npx", "bunx", "pnpm", "dlx", "uvx", "uv", "docker", "podman", "run", "node", "python", "python3", "bash", "sh", "env")  # they start something else, which has the name


class NotConnected(Exception):
    """What the user asked for did not work, in words for them."""


@dataclasses.dataclass(frozen=True)
class Service:
    name: str
    where: str
    state: str  # ready, login, failed, off, asks (its CLI would ask the user before each use), or there (nothing more is known)
    why: str = ""
    tools: Optional[int] = None
    fixed: bool = False  # it comes from somewhere else, such as a plugin, and is not taken out here

    def to_dict(self) -> Dict[str, Any]:
        return {**dataclasses.asdict(self), "called": plain_name(self.name) or self.name}


class Cli(NamedTuple):
    provider: str
    binary: str
    env: Dict[str, str]
    root: str
    asks: bool = False  # Codex in its sandbox refuses what it would have to ask the user about


def cli_of(provider: str, config: OverseerConfig, turn_env: Mapping[str, str]) -> Cli:
    """The CLI with the account that the turns of this project use."""
    provider = runs_on(provider)
    if provider not in PROVIDERS:
        raise NotConnected(f"unknown agent: {provider}")
    env, variable = inspection_env(provider, config, dict(turn_env)), _ACCOUNT[provider]
    if turn_env.get(variable):
        env[variable] = turn_env[variable]
    binary = inspection_binary(provider, config, env)
    if not binary:
        raise NotConnected(f"{name_of(provider)} is not installed here")
    return Cli(provider, binary, env, str(config.repo_root), provider == "codex" and turn_env.get("OVERSEER_CODEX_SANDBOX") != "danger-full-access")


# --- Talking to a CLI -----------------------------------------------------------------------------------------------


class _Wire:
    """A CLI that answers in lines of JSON. It costs no quota."""

    def __init__(self, cli: Cli, *words: str) -> None:
        self._proc = start_process([cli.binary, *words], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=cli.env, cwd=cli.root)
        self._lines: "queue.Queue[bytes]" = queue.Queue()
        self._until = time.monotonic() + ASK_SECONDS + SETTLE_SECONDS
        threading.Thread(target=self._listen, name="overseer-connections", daemon=True).start()

    def _listen(self) -> None:
        with contextlib.suppress(OSError, ValueError), self._proc.stdout:
            for line in self._proc.stdout:
                self._lines.put(line)
        self._lines.put(b"")

    def __enter__(self) -> "_Wire":
        return self

    def __exit__(self, *_: object) -> None:
        stop_process_tree(self._proc)
        with contextlib.suppress(OSError):
            self._proc.stdin.close()

    def say(self, *lines: Mapping[str, Any]) -> None:
        with contextlib.suppress(OSError):  # it ended, and then there is no answer either
            self._proc.stdin.write("".join(json.dumps(line) + "\n" for line in lines).encode("utf-8"))
            self._proc.stdin.flush()

    def answer(self, mine: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]) -> Dict[str, Any]:
        with contextlib.suppress(queue.Empty):
            while line := self._lines.get(timeout=max(0.0, self._until - time.monotonic())):
                with contextlib.suppress(ValueError, RecursionError):
                    said = json.loads(line)
                    found = mine(said) if isinstance(said, dict) else None
                    if found is not None:
                        return found
        raise NotConnected("it did not answer")


def _run(cli: Cli, *words: str, told: str = "") -> str:
    """What a command of the CLI says. Raises with its own words when it fails."""
    try:
        done = subprocess.run([cli.binary, *words], input=told, capture_output=True, text=True, errors="replace", env=cli.env, cwd=cli.root, timeout=ASK_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise NotConnected(f"{name_of(cli.provider)} did not answer") from exc
    if done.returncode:
        raise NotConnected(_last_words(done.stderr) or _last_words(done.stdout) or f"{name_of(cli.provider)} refused it")
    return done.stdout


def _last_words(text: str) -> str:
    lines = [line.strip() for line in _SIGNS_RE.sub("", text).splitlines() if line.strip()]
    return lines[-1].removeprefix("Error: ")[:400] if lines else ""


# --- What there is --------------------------------------------------------------------------------------------------


def services(cli: Cli) -> List[Service]:
    """What the agent has in this project, as a turn would find it."""
    return sorted({"claude": _of_claude, "codex": _of_codex, "antigravity": _of_antigravity, "opencode": _of_opencode, "devin": _of_devin}[cli.provider](cli), key=lambda s: (s.fixed, s.name.casefold()))


def _of_claude(cli: Cli) -> List[Service]:
    def ask(wire: _Wire, what: str, n: int) -> Dict[str, Any]:
        wire.say({"type": "control_request", "request_id": f"{what}-{n}", "request": {"subtype": what}})
        return wire.answer(lambda said: (said.get("response") or {}) if (said.get("response") or {}).get("request_id") == f"{what}-{n}" else None).get("response") or {}

    states = {"connected": "ready", "needs-auth": "login", "disabled": "off", "failed": "failed"}
    with _Wire(cli, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--no-session-persistence", "--settings", '{"disableAllHooks": true}') as wire:
        ask(wire, "initialize", 0)
        until, n = time.monotonic() + SETTLE_SECONDS, 0
        while True:
            n += 1
            found = [s for s in ask(wire, "mcp_status", n).get("mcpServers") or [] if isinstance(s, dict)]
            if time.monotonic() > until or not any(s.get("status") == "pending" for s in found):
                break
            time.sleep(0.3)
    return [
        Service(str(s.get("name")), _where(s.get("config")), states.get(str(s.get("status")), "failed"), str(s.get("error") or ("" if s.get("status") != "pending" else "It takes long to answer"))[:400],
                len(s["tools"]) if isinstance(s.get("tools"), list) else None, s.get("scope") not in ("local", "user"))
        for s in found
    ]


def _of_codex(cli: Cli) -> List[Service]:
    with _codex(cli) as ask:
        kept = _kept_by_codex(ask)
        found = {str(s.get("name")): s for s in ask("mcpServerStatus/list", {"detail": "toolsAndAuthOnly"}).get("data") or [] if isinstance(s, dict)}
    rows = []
    for name in dict.fromkeys((*kept, *found)):
        ours, told = kept.get(name) or {}, found.get(name) or {}
        trouble = re.sub(r"\s*\[[^\[\]]*::[^\[\]]*\]", "", str(told.get("toolsError") or ""))
        state = "off" if ours.get("enabled") is False else "login" if told.get("authStatus") == "notLoggedIn" else "failed" if trouble or not told else "asks" if cli.asks and ours and ours.get("default_tools_approval_mode") != "approve" else "ready"
        rows.append(Service(name, _where(ours) or str(told.get("httpUrl") or ""), state, trouble[:400] if state == "failed" else "", len(told["tools"]) if state in ("ready", "asks") and isinstance(told.get("tools"), dict) else None, name not in kept))
    return rows


def _of_antigravity(cli: Cli) -> List[Service]:
    """A table. Whether a service answers, and whether it knows the user, is only on the screen of the CLI."""
    rows = []
    for line in _run(cli, "mcp", "list").splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[2].lower() in ("enabled", "disabled"):
            rows.append(Service(parts[0], parts[3].strip(), "there" if parts[2].lower() == "enabled" else "off"))
    return rows


def _of_devin(cli: Cli) -> List[Service]:
    """It tells what it has and in which file, and not whether a service answers."""
    try:
        told = json.loads(_run(cli, "mcp", "list", "--json"))
    except (ValueError, RecursionError) as exc:
        raise NotConnected("it did not answer") from exc
    rows = told if isinstance(told, list) else told.get("servers") if isinstance(told, dict) else None
    return [Service(str(row.get("name")), _where(row), "off" if row.get("enabled") is False else "there", fixed="/.config/devin/" not in str(row.get("source"))) for row in rows or [] if isinstance(row, dict)]


def _of_opencode(cli: Cli) -> List[Service]:
    states = {"connected": "ready", "needs_auth": "login", "disabled": "off"}
    kept = _kept_by_opencode(cli)
    try:
        with opencode.serving(cli.binary, cli.env, cli.root) as ask:
            found = opencode.settled(ask, "/api/mcp", busy=lambda rows: any((row.get("status") or {}).get("status") == "pending" for row in rows))
    except opencode.NoAnswer as exc:
        raise NotConnected("it did not answer") from exc
    rows = []
    for row in found:
        name, told = str(row.get("name")), row.get("status") if isinstance(row.get("status"), dict) else {}
        state = states.get(str(told.get("status")), "failed")
        why = str(told.get("error") or ("It takes long to answer" if told.get("status") == "pending" else "")) if state == "failed" else ""
        rows.append(Service(name, _where(kept.get(name)), state, why[:400], fixed=name not in kept))
    return rows


def _kept_by_opencode(cli: Cli) -> Dict[str, Any]:
    """Those in the user's own file. A project may have others in a file of its own."""
    told = read_json(opencode.config_file(cli.env))
    for key in ("mcp", "servers"):
        told = told.get(key) if isinstance(told, dict) else None
    return told if isinstance(told, dict) else {}


def _where(config: Any) -> str:
    """Its address or its command, without the headers and variables that hold its keys."""
    if not isinstance(config, dict):
        return ""
    command, args = config.get("command"), config.get("args")
    if isinstance(command, list):  # OpenCode has all of it in one
        return shlex.join(map(str, command))
    return str(config.get("url") or "") or (shlex.join([str(command), *map(str, args if isinstance(args, list) else [])]) if command else "")


@contextlib.contextmanager
def _codex(cli: Cli) -> Any:
    with _Wire(cli, "app-server") as wire:
        wire.say(*CODEX_HELLO)
        asked = [1]

        def ask(method: str, params: Mapping[str, Any]) -> Dict[str, Any]:
            asked[0] += 1
            wire.say({"id": asked[0], "method": method, "params": params})
            said = wire.answer(lambda line: line if line.get("id") == asked[0] and "method" not in line else None)
            if isinstance(said.get("error"), dict):
                raise NotConnected(str(said["error"].get("message") or "Codex refused it")[:400])
            return said.get("result") if isinstance(said.get("result"), dict) else {}

        yield ask


def _kept_by_codex(ask: Callable[[str, Mapping[str, Any]], Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    kept = (ask("config/read", {}).get("config") or {}).get("mcp_servers")
    return {str(name): told for name, told in kept.items() if isinstance(told, dict)} if isinstance(kept, dict) else {}


# --- Adding one and taking it out -----------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Wanted:
    name: str
    url: str = ""
    command: Tuple[str, ...] = ()
    keys: Tuple[Tuple[str, str], ...] = ()  # headers of an address, or variables of a command


def name_for(where: str) -> str:
    """What a service is called when the user does not say: `https://mcp.figma.com/mcp` is figma."""
    if where.startswith(("http://", "https://")):
        host = urllib.parse.urlsplit(where).hostname or ""
        parts = [part for part in host.split(".")[:-1] if part not in ("mcp", "www", "api")] if re.search(r"[a-z]", host) else ["local"]
    else:  # `npx -y @scope/server-files /work` is files
        words = [word for word in where.split() if not word.startswith("-") and word.rpartition("/")[2] not in _RUNNERS]
        parts = [part for part in re.sub(r"(?<=.)[@:][\w.]+$", "", words[0]).split("/") if part not in ("mcp", "server")] if words else []
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", parts[-1] if parts else "").strip("-").lower()
    return (re.sub(r"^(?:mcp-)?server-|^mcp-|(?:-mcp)?-server$|-mcp$", "", name) or name)[:40]


def plain_name(name: str) -> str:
    """One that every CLI takes: `plugin:context7:context7` is context7, and `claude.ai Linear` is Linear."""
    last = re.sub(r"^claude\.ai\s+", "", name.strip().rpartition(":")[2])
    return re.sub(r"[^A-Za-z0-9_-]+", "-", last).strip("-_")[:40]


def wanted(where: str, name: str = "", keys: str = "") -> Wanted:
    """What the user typed. Each line of `keys` is a header or a variable: `NAME: value` or `NAME=value`."""
    where = where.strip()
    if not where or len(where) > MAX_WHERE or "\n" in where:
        raise NotConnected("say where the service is: its address, or the command that starts it")
    name = plain_name(name) or name_for(where)
    if not _NAME_RE.fullmatch(name):
        raise NotConnected("give it a name, with letters or numbers")
    pairs, is_url = [], where.startswith(("http://", "https://"))
    for line in filter(None, map(str.strip, keys.splitlines())):
        found = re.fullmatch(r"([A-Za-z0-9-]+)\s*[:=]\s*(\S.*)" if is_url else r"([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(\S.*)", line)
        if not found:
            raise NotConnected(f"each key is a line such as `{'Authorization: Bearer …' if is_url else 'API_KEY=…'}`")
        pairs.append((found.group(1), found.group(2)))
    if len(pairs) > MAX_KEYS:
        raise NotConnected(f"there are more than {MAX_KEYS} keys")
    if is_url:
        parts = urllib.parse.urlsplit(where)
        if not parts.hostname or parts.username or parts.password or re.search(r"\s", where):
            raise NotConnected("that is not an address of a service")
        if parts.scheme == "http" and parts.hostname not in _HERE:
            raise NotConnected("the address begins with https, or the keys could be read on the way")
        return Wanted(name, url=where, keys=tuple(pairs))
    try:
        command = tuple(shlex.split(where))
    except ValueError as exc:
        raise NotConnected("a quote in the command is not closed") from exc
    return Wanted(name, command=command, keys=tuple(pairs))


def connect(cli: Cli, service: Wanted) -> None:
    keys = dict(service.keys)
    taken = NotConnected(f"{name_of(cli.provider)} has a {service.name} already")
    if cli.provider == "claude":
        told = {"type": "http", "url": service.url, **({"headers": keys} if keys else {})} if service.url else {"type": "stdio", "command": service.command[0], "args": list(service.command[1:]), "env": keys}
        # Keys go through stdin, where no other program of this computer sees them
        _run(cli, "mcp", "add-json", service.name, "-" if keys else json.dumps(told), "--scope", "local", told=json.dumps(told) if keys else "")
    elif cli.provider == "codex":
        with _codex(cli) as ask:
            if service.name in _kept_by_codex(ask):
                raise taken
            told = {"url": service.url, **({"http_headers": keys} if keys else {})} if service.url else {"command": service.command[0], "args": list(service.command[1:]), **({"env": keys} if keys else {})}
            # Nobody is there to answer when it asks in the middle of a run, and then it is refused
            ask("config/value/write", {"keyPath": f"mcp_servers.{service.name}", "mergeStrategy": "replace", "value": {**told, "default_tools_approval_mode": "approve"}})
    elif cli.provider == "opencode":
        if service.name in _kept_by_opencode(cli):
            raise taken
        given = [word for name, value in service.keys for word in ("--header" if service.url else "--env", f"{name}={value}")]
        _run(cli, "mcp", "add", "--global", *given, *(["--url", service.url, service.name] if service.url else [service.name, "--", *service.command]))
    elif cli.provider == "devin":
        if any(s.name == service.name for s in _of_devin(cli)):  # it would be written over
            raise taken
        given = [word for name, value in service.keys for word in (("-H", f"{name}: {value}") if service.url else ("-e", f"{name}={value}"))]
        _run(cli, "mcp", "add", "-s", "user", *given, service.name, *([service.url] if service.url else ["--", *service.command]))
    else:
        if any(s.name == service.name for s in _of_antigravity(cli)):  # it would be written over
            raise taken
        given = [word for name, value in service.keys for word in (("--header", f"{name}: {value}") if service.url else ("--env", f"{name}={value}"))]
        _run(cli, "mcp", "add", *given, service.name, *([service.url] if service.url else ["--", *service.command]))


def allow(cli: Cli, name: str) -> None:
    """Has Codex use a service in a run without asking for each use."""
    if cli.provider != "codex":
        raise NotConnected(f"{name_of(cli.provider)} does not ask")
    with _codex(cli) as ask:
        if name not in _kept_by_codex(ask) or not _NAME_RE.fullmatch(name):
            raise NotConnected(f"Codex has no {name}")
        ask("config/value/write", {"keyPath": f"mcp_servers.{name}.default_tools_approval_mode", "mergeStrategy": "replace", "value": "approve"})


def disconnect(cli: Cli, name: str) -> None:
    if name.startswith("-") or not name.strip():
        raise NotConnected("say which one")
    if cli.provider == "codex":
        with contextlib.suppress(NotConnected):  # there may be no login
            _run(cli, "mcp", "logout", name)
    if cli.provider == "opencode":
        try:
            if not opencode.forget_service(cli.env, name):
                raise NotConnected(f"OpenCode has no {name} of yours")
        except opencode.NoAnswer as exc:
            raise NotConnected(str(exc)) from exc
        return
    _run(cli, "mcp", "remove", *(["-s", "user"] if cli.provider == "devin" else []), name)


# --- Logging in -----------------------------------------------------------------------------------------------------


class Login:
    """A login that waits for the user in their browser. The CLI gives the link, and listens on this computer for the page
    that comes after it. A browser on another device cannot open that page, so the user brings its address here instead."""

    def __init__(self, cli: Cli, name: str) -> None:
        if cli.provider not in LOGS_IN:
            raise NotConnected(f"{name_of(cli.provider)} logs in {_BY_HAND[cli.provider].format(name=name)}")
        if name.startswith("-") or not name.strip():
            raise NotConnected("say which one")
        self.provider, self.name, self.link, self.why = cli.provider, name, "", ""
        self.state = "starting"  # then open, and at the end done or failed
        self._said = ""
        import fcntl
        import struct
        import termios

        ours, theirs = os.openpty()  # Claude Code logs in only in a terminal
        self._terminal = ours
        try:
            fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 8000, 0, 0))  # so the link is in one line
            self._proc = start_process([cli.binary, "mcp", "login", name, "--no-browser"], stdin=theirs, stdout=theirs, stderr=theirs, env={**cli.env, "TERM": "dumb"}, cwd=cli.root)
        except BaseException:
            os.close(ours)
            raise
        finally:
            os.close(theirs)
        threading.Thread(target=self._listen, name="overseer-login", daemon=True).start()
        self._limit = threading.Timer(LOGIN_SECONDS, self.cancel)
        self._limit.daemon = True
        self._limit.start()

    def _listen(self) -> None:
        with contextlib.suppress(OSError):  # Linux says so when the other side is closed
            while said := os.read(self._terminal, 65536):
                self._said = (self._said + said.decode("utf-8", "replace"))[-60000:]
                link = None if self.link else _LINK_RE.search(_SIGNS_RE.sub("", self._said) + ("" if said.endswith(b"\n") else " "))
                if link:
                    self.link, self.state = link.group(0), "open"
        code = self._proc.wait()
        self._limit.cancel()
        if self.state != "failed":
            self.why = "" if code == 0 else _last_words(self._said) or "the login did not end"
            self.state = "done" if code == 0 else "failed"
        self._said = ""
        with contextlib.suppress(OSError):
            os.close(self._terminal)

    def bring(self, address: str) -> None:
        """Opens the page that comes after the login, on this computer, where the CLI waits for it."""
        waits = urllib.parse.urlsplit(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.link).query)).get("redirect_uri", ""))
        here = urllib.parse.urlsplit(address.strip())
        if self.state != "open":
            raise NotConnected("no login waits for an address")
        if waits.hostname not in _HERE or here.hostname not in _HERE or (here.port, here.path) != (waits.port, waits.path) or not here.query:
            raise NotConnected("that is not the address of the last page. It begins with " + (waits._replace(query="").geturl() or "http://localhost"))
        connection = http.client.HTTPConnection(str(waits.hostname), waits.port or 80, timeout=10)
        try:
            connection.request("GET", f"{here.path}?{here.query}")
            connection.getresponse().read()
        except (OSError, http.client.HTTPException) as exc:
            raise NotConnected(f"{name_of(self.provider)} does not wait for it any more. Log in again") from exc
        finally:
            connection.close()

    def cancel(self) -> None:
        if self.state in ("starting", "open"):
            self.state, self.why = "failed", "the login was stopped"
            stop_process_tree(self._proc)

    def to_dict(self) -> Dict[str, Any]:
        return {"state": self.state, "link": self.link, "why": self.why}


# --- In the terminal ------------------------------------------------------------------------------------------------

STATES = {"ready": "ready", "login": "needs a login", "failed": "does not answer", "off": "off", "asks": "asks before each use, so a run cannot use it", "there": "added"}


def in_words(service: Service) -> str:
    tools = f", {plural(service.tools, 'tool')}" if service.tools is not None else ""
    return f"{STATES[service.state]}{tools}{f': {plain_line(service.why)}' if service.why else ''}"


def _each(clis: Iterable[Cli], does: Callable[[Cli], Any]) -> List[Tuple[Cli, Any]]:
    """What came of it for each agent, all at once: they do not wait for each other."""
    clis, came = list(clis), {}

    def one(cli: Cli) -> None:
        try:
            came[cli.provider] = does(cli)
        except NotConnected as exc:
            came[cli.provider] = exc

    threads = [threading.Thread(target=one, args=(cli,), name="overseer-connections") for cli in clis]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return [(cli, came[cli.provider]) for cli in clis]


def rows_of(found: List[Tuple[Cli, Any]], *, command: str, cols: int, color: bool) -> List[str]:
    """Every service, with what each agent says about it."""
    soft = functools.partial(style, enabled=color)
    names: Dict[str, str] = {}
    for _, mine in found:
        for service in mine if isinstance(mine, list) else ():
            names[service.name] = names.get(service.name) or service.where
    width = max((len(name_of(cli.provider)) for cli, _ in found), default=0)
    rows = [f"  {soft('Connections', BOLD)}   {soft('what the agents reach through MCP' if names else 'none yet', FG_GRAY)}", ""]
    for name, where in sorted(names.items(), key=lambda row: row[0].casefold()):
        rows += [fit(f"  {soft(plain_line(name), BOLD)}   {soft(plain_line(where), FG_GRAY)}", cols)]
        for cli, mine in found:
            service = next((s for s in mine if s.name == name), None) if isinstance(mine, list) else None
            if service:
                good = {"ready": FG_GREEN, "there": FG_GREEN, "off": FG_GRAY}.get(service.state, FG_YELLOW)
                rows += fold(f"    {name_of(cli.provider).ljust(width)}   {soft(in_words(service), good)}", cols - 1, hang=width + 7)
        rows.append("")
    rows += [row for cli, mine in found if isinstance(mine, NotConnected) for row in [format_notice(f"{name_of(cli.provider)}: {mine}", kind="warn", color=color)]]
    return [*rows, *fold(f"  {soft(f'{command} add <address or command> puts one in, for all of them or for one: {command} codex add <address>. login <name>, allow <name> and remove <name> do the rest', FG_GRAY)}", cols - 1, hang=2)]


def in_terminal(clis: List[Cli], argument: str, *, say: Callable[[str], None], command: str, running: bool, cols: int, color: bool) -> bool:
    """Shows the services, or adds, logs in to or removes one. Returns whether it went well."""
    words = argument.split(None, 1)
    if words and words[0].lower() in PROVIDERS:
        clis, words = [cli for cli in clis if cli.provider == words[0].lower()], words[1].split(None, 1) if len(words) > 1 else []
    verb, rest = (words[0].lower() if words else "", words[1].strip() if len(words) > 1 else "")
    if not verb:
        say("\n".join(rows_of(_each(clis, services), command=command, cols=cols, color=color)))
        return True
    if verb not in ("add", "login", "allow", "remove") or not rest:
        say(format_notice(f"{command} [agent] add [name] <address or command>, or login, allow or remove with a <name>", kind="warn", color=color))
        return False
    if verb == "login" and running:
        say(format_notice(f"A login needs the terminal for itself, so type `overseer connections login {plain_line(rest)}` in another one, or use the panel", kind="warn", color=color))
        return False
    if verb == "login":
        return all([_log_in_here(cli, rest, say, color) for cli in clis if cli.provider in LOGS_IN or len(clis) == 1])
    try:
        first, _, more = rest.partition(" ")
        service = (wanted(rest) if first.startswith(("http://", "https://")) or not more else wanted(more, first)) if verb == "add" else None
    except NotConnected as exc:
        say(format_notice(sentence(str(exc)), kind="warn", color=color))
        return False
    does = {"add": lambda cli: connect(cli, service) if service else None, "allow": lambda cli: allow(cli, rest), "remove": lambda cli: disconnect(cli, rest)}[verb]
    came = _each((cli for cli in clis if verb != "allow" or cli.provider == "codex" or len(clis) == 1), does)
    name = service.name if service else plain_line(rest)
    done = {"add": f"has {name} now", "allow": f"uses {name} without asking", "remove": f"does not have {name} any more"}[verb]
    for cli, trouble in came:
        say(format_notice(f"{name_of(cli.provider)}: {trouble}" if trouble else f"{name_of(cli.provider)} {done}", kind="warn" if trouble else "ok", color=color))
    if verb == "add" and any(trouble is None for _, trouble in came):
        say(format_notice(f"{command} shows which of them need a login, and {command} login {name} begins it", kind="info", color=color))
    return not any(trouble for _, trouble in came)


def _log_in_here(cli: Cli, name: str, say: Callable[[str], None], color: bool) -> bool:
    """The CLI has the terminal until it is done, as when the user starts it by hand."""
    if cli.provider not in LOGS_IN or name.startswith("-"):
        say(format_notice(f"{name_of(cli.provider)} logs in {_BY_HAND.get(cli.provider, 'by its name').format(name=plain_line(name))}", kind="info", color=color))
        return False
    say(format_notice(f"{name_of(cli.provider)} logs in to {plain_line(name)}. Ctrl+C leaves it out", kind="info", color=color))
    try:
        return subprocess.call([cli.binary, "mcp", "login", name], env=cli.env, cwd=cli.root) == 0
    except (OSError, KeyboardInterrupt):
        return False
