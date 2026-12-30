"""Another computer of the user, where the checks of a project can run. It is reached with the user's own `ssh`, which has the
address and the key: neither is asked for or kept here.

There the project has a folder of its own, `.overseer-checks/<project>/` in the home directory. A commit is sent into it with
`git push`, and the folder stays, so what the checks install or build there is used again. Everything that runs there does so
because a connection is open: when it ends, for whatever reason, so do the checks.
"""

from __future__ import annotations

import contextlib
import pathlib
import platform
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .live import keep_json, project_id, read_json, user_state_dir
from .providers import start_process, stop_process_tree
from .ui import strip_control

if TYPE_CHECKING:
    from .stories import StoryBook

COMPUTERS_NAME = "computers.json"
FOLDER = ".overseer-checks"
OPTIONS = ("-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", "-o", "ClearAllForwardings=yes")
ASK_SECONDS = 40.0
SEND_SECONDS = 1200.0  # the first time it is all of the history
LOOK_SECONDS = 1.0
POLL_SECONDS = 0.2
MAX_NAME = 24
# How to come from the shell that answers to one where the checks can run: it is one, or Windows has Linux in it, or only Git.
HERE = "here"
ALL = "all"  # this computer and all the others, each with a check of its own
LATE = "late"
SHELLS = (("sh", ""), ("wsl --cd ~ -- sh", "Linux in Windows"), ("git -c alias.overseer=!sh overseer", "Git for Windows"))
ADDRESS = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*")
HOURS = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")
WORKDAYS = range(5)  # Monday to Friday

# These are written there. The checks get a process group of their own, which ends with them or with the connection. They are started
# by the shell of the user as when somebody logs in, because what is installed there is often only in the PATH of that. Only an exit code
# that CHECKS wrote down counts: whatever else ends well, such as a shell that knows none of this, has checked nothing.
RECEIVE = """cd "$(dirname "$0")"/work/NAME && unset GIT_DIR GIT_PREFIX && exec git receive-pack .
"""
START = """export OVERSEER_HERE="$1" OVERSEER_WORK="$PWD"
case "$SHELL" in *[/\\\\]*.exe|*[/\\\\]*.EXE|"") SHELL=$(command -v bash || echo sh);; esac
exec "$SHELL" -l -c 'exec sh "$OVERSEER_HERE/checks.sh"'
"""
CHECKS = """here=$OVERSEER_HERE
cd "$OVERSEER_WORK" && unset OVERSEER_HERE OVERSEER_WORK && sh "$here/command"
echo $? > "$here/code"
"""
RUN = """exec 3<&0 </dev/null
here=$(cd "$(dirname "$0")" && pwd) && cd "$here"/work/NAME || exit 1
unset GIT_DIR GIT_PREFIX
git worktree prune
git checkout -q -f --detach "$1" && git clean -ffdq || { echo "overseer-$2 git"; exit 1; }
exec 2>/dev/null
rm -f "$here/code"
if command -v setsid >/dev/null 2>&1; then setsid sh "$here/start.sh" "$here" >"$here/said" 2>&1 3<&- & job=$!; else set -m; sh "$here/start.sh" "$here" >"$here/said" 2>&1 3<&- & job=$!; set +m; fi
(cat <&3; kill -TERM -$job; sleep 3; kill -KILL -$job) >/dev/null 2>&1 &
watch=$!
exec 3<&-
wait $job
code=$(cat "$here/code") || code=none
kill -KILL $watch -$job 2>/dev/null
tail -c 1000000 "$here/said"
echo
echo "overseer-$2 $code"
"""


class Unreachable(Exception):
    """It does not answer, or cannot do what it is asked for. That says nothing about the checks."""


class Computer(NamedTuple):
    name: str
    address: str  # what `ssh` takes: a name from its configuration, or user@host
    shell: str = "sh"  # one of SHELLS
    hours: str = ""  # such as 08:00-20:00: on workdays the user needs it for something else then, and no checks go there

    def rests_until(self, now: Optional[float] = None) -> float:
        """When the hours that it is left alone end, by the clock of this computer. 0 outside of them."""
        found, now = HOURS.fullmatch(self.hours), time.time() if now is None else now
        if not found:
            return 0.0
        hour, minute, last_hour, last_minute = map(int, found.groups())
        today, past_midnight = time.localtime(now), (last_hour, last_minute) <= (hour, minute)
        for day in (today.tm_mday, today.tm_mday - 1):  # those that go past midnight are of the day they begin on
            begins = time.mktime((today.tm_year, today.tm_mon, day, hour, minute, 0, 0, 0, -1))
            ends = time.mktime((today.tm_year, today.tm_mon, day + past_midnight, last_hour, last_minute, 0, 0, 0, -1))
            if begins <= now < ends and time.localtime(begins).tm_wday in WORKDAYS:
                return ends
        return 0.0


def this_computer() -> str:
    """What to call the one that Overseer runs on, next to the names of the others."""
    return "Mac" if sys.platform == "darwin" else platform.node().partition(".")[0][:MAX_NAME] or "This computer"


# --- The list, which is of the user and not of a project


def computers() -> List[Computer]:
    base = user_state_dir()
    data = read_json(base / COMPUTERS_NAME if base else None)
    found = []
    for one in data if isinstance(data, list) else []:
        if isinstance(one, dict) and all(isinstance(one.get(key), str) for key in ("name", "address", "shell")) and ADDRESS.fullmatch(one["address"]) and one["shell"] in dict(SHELLS):
            hours = one.get("hours")
            found.append(Computer(one["name"], one["address"], one["shell"], hours if isinstance(hours, str) and HOURS.fullmatch(hours) else ""))
    return found


def _keep(found: List[Computer]) -> None:
    base = user_state_dir()
    keep_json(base / COMPUTERS_NAME if base else None, [one._asdict() for one in found])


def computer_named(name: str) -> Optional[Computer]:
    return next((one for one in computers() if one.name.lower() == name.lower()), None) if name else None


def add_computer(name: str, address: str) -> Computer:
    """Asks it first whether it can run anything. Raises ValueError for what the user typed, and Unreachable for the computer."""
    name, address = " ".join(strip_control(name).split()), address.strip()
    if not name or len(name) > MAX_NAME:
        raise ValueError(f"give it a name of up to {MAX_NAME} letters")
    if name.lower() == ALL:
        raise ValueError(f"“{name}” is what all of them are called together. Give it another name")
    if name.lower() in (HERE, this_computer().lower()):
        raise ValueError(f"{name} is this computer. Give the other one another name")
    if not ADDRESS.fullmatch(address):
        raise ValueError("the address is what you type after `ssh`: a name, or user@computer. Other options go into the configuration of ssh")
    if any(one.name.lower() == name.lower() and one.address != address for one in computers()):
        raise ValueError(f"there is one with the name {name} already")
    made = Computer(name, address, _shell_of(address))
    made = made._replace(hours=next((one.hours for one in computers() if one.name.lower() == name.lower()), ""))
    _keep([*(one for one in computers() if one.name.lower() != name.lower()), made])
    return made


def leave_alone(name: str, hours: str) -> Computer:
    """On workdays no checks go there in these hours, and what runs there when they begin goes on somewhere else. Without hours they go
    there at any time. Raises ValueError."""
    one, hours = computer_named(name), hours.strip()
    if not one:
        raise ValueError(f"there is no computer with the name {name}")
    found = HOURS.fullmatch(hours)
    if hours and (not found or found.group(1, 2) == found.group(3, 4)):
        raise ValueError("the hours are two different times, such as 08:00-20:00")
    made = one._replace(hours=hours)
    _keep([made if other.name == one.name else other for other in computers()])
    return made


def ask_computer(name: str) -> None:
    """Whether it can run the checks now. Raises Unreachable."""
    one = computer_named(name)
    if one:
        add_computer(one.name, one.address)  # Linux may have come to it since


def drop_computer(name: str) -> bool:
    left = [one for one in computers() if one.name.lower() != name.lower()]
    if len(left) == len(computers()):
        return False
    _keep(left)
    return True


# --- What is asked of it


def _command(address: str, words: str) -> List[str]:
    ssh = shutil.which("ssh")
    if not ssh:
        raise Unreachable("there is no `ssh` on this computer")
    return [ssh, *OPTIONS, "--", address, words]


def _ask(address: str, words: str, script: str) -> Tuple[int, str]:
    """A short script on its stdin. Returns the exit code and what it said."""
    try:
        done = subprocess.run(_command(address, words), input=script.encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=ASK_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise Unreachable("it does not answer") from exc
    except OSError as exc:
        raise Unreachable(str(exc)) from exc
    return done.returncode, strip_control(done.stdout.decode("utf-8", errors="replace")).strip()


def _why(said: str) -> str:
    """What `ssh` said, in words that help."""
    line = next((line.strip() for line in reversed(said.splitlines()) if line.strip()), "")
    if "Permission denied" in said:
        return "it does not let this computer in. Log in to it with a key first, from a terminal"
    if "Host key verification failed" in said:
        return "this computer does not know it yet. Log in to it once from a terminal"
    if any(words in said for words in ("timed out", "No route to host", "Connection refused", "Could not resolve", "is down", "Connection closed", "Connection reset")):
        return "it does not answer"
    return line[:200] or "it does not answer"


def tell_shell(computer: Computer, script: str) -> str:
    """What a short script says that runs there. Raises Unreachable."""
    code, said = _ask(computer.address, f"{computer.shell} -s", script)
    if code == 255:
        raise Unreachable(_why(said))
    return said


def _shell_of(address: str) -> str:
    code, said, git = 0, "", False
    for words, _ in SHELLS:
        mark = secrets.token_hex(6)
        code, said = _ask(address, f"{words} -s", f"echo {mark}\ncommand -v git && echo {mark}-git\n")
        if mark in said.split():
            if f"{mark}-git" in said.split():
                return words
            git = True
        elif code == 255:  # `ssh` itself: another shell would not help
            raise Unreachable(_why(said))
    raise Unreachable("Git is not installed there" if git else "it has no shell that the checks could run in. On Windows, install Linux with `wsl --install`, or Git for Windows")


class Place:
    """The folder of one project on that computer."""

    def __init__(self, computer: Computer, repo_root: pathlib.Path) -> None:
        self.computer, self._repo = computer, repo_root
        self._folder = f"{FOLDER}/{project_id(repo_root)}"
        self._written = ""

    def _words(self, script: str, *args: str) -> str:
        return " ".join([self.computer.shell, f"{self._folder}/{script}", *args])

    def send(self, sha: str, command: str, unwanted: Callable[[], bool]) -> bool:
        """The commit, and what to run. False when nobody wants it any more."""
        if self._written != command:
            end = f"end-{secrets.token_hex(8)}"
            name = shlex.quote(self._repo.name)  # some checks look at the name of the folder
            files = {"receive.sh": RECEIVE.replace("NAME", name), "run.sh": RUN.replace("NAME", name), "start.sh": START, "checks.sh": CHECKS, "command": f"{command}\n"}
            script = "\n".join([
                "set -e", "umask 077", "unset GIT_DIR GIT_PREFIX", f'mkdir -p "$HOME/{self._folder}" && cd "$HOME/{self._folder}"',
                f"[ -d work/{name}/.git ] || git init -q work/{name}", f"git -C work/{name} config core.autocrlf false", *(f"cat > {file} <<'{end}'\n{text}{end}" for file, text in files.items()), f"echo {end}", "",
            ])  # fmt: skip
            code, said = _ask(self.computer.address, f"{self.computer.shell} -s", script)
            if end not in said.split():
                raise Unreachable(_why(said) if code == 255 else said.splitlines()[-1][:200] if said else "it could not make a folder for the project")
            self._written = command
        ssh = " ".join(["ssh", *OPTIONS])
        push = ["git", "-C", str(self._repo), "-c", f"core.sshCommand={ssh}", "-c", "core.hooksPath=/dev/null", "push", "--quiet", "--force", "--no-verify", "--no-signed", f"--receive-pack={self._words('receive.sh')}", f"{self.computer.address}:work", f"{sha}:refs/overseer/check"]  # fmt: skip
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:
            ended = _until(start_process(push, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT), SEND_SECONDS, unwanted)
            out.seek(0)
            if ended is None:
                return False
            if ended:
                self._written = ""  # the folder may be gone
                raise Unreachable("the project took too long to get there" if ended == TOO_LATE else _why(strip_control(out.read())))
        return True

    def run(self, sha: str, limit: float, unwanted: Callable[[], bool]) -> Optional[Tuple[str, str]]:
        """What came of the checks: "exit N", LATE or "", and what they printed. None when they were stopped."""
        mark = secrets.token_hex(8)
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:
            proc = start_process(_command(self.computer.address, self._words("run.sh", sha, mark)), stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT)
            ended = _until(proc, limit, unwanted)
            if ended is None:
                return None
            out.seek(0)
            said, _, last = strip_control(out.read()).rstrip().rpartition("\n")
        if ended == TOO_LATE:
            return LATE, f"{said}\n{last}".strip()
        if not last.startswith(f"overseer-{mark} "):
            raise Unreachable(_why(last) if ended == 255 else "the connection ended before the checks did")
        code = last.split()[1]
        if not code.isdigit():
            self._written = ""
            raise Unreachable("git could not make the folder what the commit has" if code == "git" else "the checks did not run to their end there")
        return "" if code == "0" else f"exit {code}", said.strip()


class Chosen:
    """The computers that the user chose for the checks of a project. They may choose others at any time."""

    def __init__(self, repo_root: pathlib.Path, book: "StoryBook", told: Callable[[str, str, str], None]) -> None:
        """`told` gets one of "silent", "answered" and "fails", the name of the computer, and why."""
        self._repo, self._book, self._told = repo_root, book, told
        self._places: Dict[Computer, Place] = {}
        self._stamp: Tuple[int, int] = (-1, 0)
        self._data: Dict[str, Any] = {}
        self._reading = threading.Lock()

    def places(self, command: str) -> List[Optional[Place]]:
        """Where they run now. None is this computer, and they run only here until they passed in a copy once, so that a check that
        fails there is not about the copy. One that the user needs now is left alone."""
        with self._reading:
            stamp = self._book.stamp()
            if stamp != self._stamp:
                self._stamp, self._data = stamp, self._book.read()
            data = self._data
            if data["copy"] != {"command": command, "works": True}:
                return [None]
            if data["on"] == ALL:
                found = [one for one in computers() if data["there"].get(one.name) != {"command": command, "works": False}]
            else:
                found = [one for one in [computer_named(data["on"])] if one]
            there: List[Optional[Place]] = [self._places.setdefault(one, Place(one, self._repo)) for one in found if not one.rests_until()]
            return [None, *there] if data["on"] == ALL or not there else there

    def knows(self, place: Place, command: str) -> bool:
        """Whether they passed there before."""
        return self._book.read()["there"].get(place.computer.name) == {"command": command, "works": True}

    def answered(self, place: Place, command: str) -> None:
        if not self.knows(place, command):
            self._book.tried_there(place.computer.name, command, True)
        self._told("answered", place.computer.name, "")

    def fails(self, place: Place, command: str) -> None:
        self._book.tried_there(place.computer.name, command, False)
        self._told("fails", place.computer.name, "")

    def silent(self, place: Place, why: str) -> None:
        self._told("silent", place.computer.name, why)


TOO_LATE = -1000


def _until(proc: "subprocess.Popen[bytes]", limit: float, unwanted: Callable[[], bool]) -> Optional[int]:
    """Its exit code, TOO_LATE, or None when nobody wants it any more. Closing its stdin is what ends the other side."""
    deadline, look, late, dropped = time.monotonic() + limit, 0.0, False, False
    try:
        while proc.poll() is None and not late and not dropped:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=POLL_SECONDS)
            if time.monotonic() - look >= LOOK_SECONDS:
                look, dropped = time.monotonic(), unwanted()
            late = proc.returncode is None and time.monotonic() >= deadline
    finally:
        running = proc.returncode is None
        if proc.stdin:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        if running:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)
            stop_process_tree(proc)
    return None if running and not late else TOO_LATE if running else proc.returncode
