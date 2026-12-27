"""The first use of Overseer in a project: which command runs its tests, whether it works now, and what was said so far."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import CONFIG_FILENAMES, load_config
from .live import keep_json, project_dir, read_json
from .providers import start_process, stop_process_tree
from .ui import strip_control

MAX_COMMAND_CHARS = 2000
_MAX_FILE_BYTES = 1_000_000
_SHOWN_LINES = 12
_POLL_SECONDS = 0.1
# Where each agent says how it is installed.
INSTALL = {
    "claude": "https://code.claude.com/docs/en/setup", "codex": "https://developers.openai.com/codex/cli",
    "antigravity": "https://antigravity.google/docs/cli", "opencode": "https://opencode.ai/docs",
    "devin": "https://docs.devin.ai/cli",
}


# --- The command of the tests


@dataclasses.dataclass(frozen=True)
class Found:
    command: str = ""
    file: str = ""  # the one that says so


class _Project:
    """The files at the top of a project. One that a link takes out of it is not read."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root.resolve()
        try:
            self.names = sorted(os.listdir(self.root))
        except OSError:
            self.names = []

    def text(self, name: str) -> str:
        path = self.root / name
        try:
            if name not in self.names or self.root not in path.resolve().parents or path.stat().st_size > _MAX_FILE_BYTES:
                return ""
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def first(self, *names: str) -> str:
        return next((name for name in names if name in self.names), "")

    def ending(self, *ends: str) -> str:
        return next((name for name in self.names if name.endswith(ends)), "")

    def has(self, *path: str) -> bool:
        return self.root.joinpath(*path).exists()

    def json(self, name: str) -> Dict[str, Any]:
        try:
            data = json.loads(self.text(name) or "{}")
        except (ValueError, RecursionError):
            return {}
        return data if isinstance(data, dict) else {}


def _script(data: Dict[str, Any], group: str) -> str:
    scripts = data.get(group)
    script = scripts.get("test") if isinstance(scripts, dict) else ""
    # What `npm init` writes there says that there are none, and fails
    return script if isinstance(script, str) and "no test specified" not in script else ""


def _node(p: _Project) -> Found:
    data = p.json("package.json")
    if not _script(data, "scripts"):
        return Found()
    named = str(data.get("packageManager") or "").partition("@")[0]
    by_lock = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lock": "bun", "bun.lockb": "bun"}
    manager = named if named in ("npm", "pnpm", "yarn", "bun") else by_lock.get(p.first(*by_lock), "npm")
    return Found("bun run test" if manager == "bun" else f"{manager} test", "package.json")


def _target(names: Tuple[str, ...], runner: str) -> Callable[[_Project], Found]:
    def find(p: _Project) -> Found:
        name = p.first(*names)
        return Found(f"{runner} test", name) if re.search(r"^@?test\b[^:=\n]*:(?!=)", p.text(name), re.M) else Found()

    return find


def _python(p: _Project) -> Found:
    runs = "uv run " if "uv.lock" in p.names else "poetry run " if "poetry.lock" in p.names else ""
    python = f"{runs}python" if runs or os.name == "nt" else "python3"
    said = next((name for name, sign in (("pyproject.toml", "[tool.pytest"), ("pytest.ini", ""), ("tox.ini", "[pytest]"), ("setup.cfg", "[tool:pytest]"), ("conftest.py", "")) if name in p.names and sign in p.text(name)), "")
    if not said and p.has("tests", "conftest.py"):
        said = "tests/conftest.py"
    if said:
        return Found(f"{runs}pytest" if runs else f"{python} -m pytest", said)
    if "django" in p.text("manage.py"):
        return Found(f"{python} manage.py test", "manage.py")
    for folder in ("tests", "test"):
        with contextlib.suppress(OSError):
            first = next((name for name in sorted(os.listdir(p.root / folder)) if re.fullmatch(r"test\w*\.py", name)), "")
            if first:
                return Found(f"{python} -m unittest discover -s {folder} -t ." if p.has(folder, "__init__.py") else f"{python} -m unittest discover -s {folder}", f"{folder}/{first}")
    return Found()


def _ruby(p: _Project) -> Found:
    if "Gemfile" not in p.names:
        return Found()
    if ".rspec" in p.names or p.has("spec", "spec_helper.rb"):
        return Found("bundle exec rspec", ".rspec" if ".rspec" in p.names else "spec/spec_helper.rb")
    if p.has("bin", "rails") and p.has("test"):
        return Found("bin/rails test", "bin/rails")
    return Found("bundle exec rake test", "Rakefile") if re.search(r"TestTask|task\s+:?test\b", p.text("Rakefile")) else Found()


def _jvm(p: _Project) -> Found:
    windows = os.name == "nt"
    gradle, maven = p.first("build.gradle", "build.gradle.kts"), p.first("pom.xml")
    if gradle:
        return Found(("gradlew.bat test" if windows else "./gradlew test") if "gradlew" in p.names else "gradle test", gradle)
    return Found(("mvnw.cmd test" if windows else "./mvnw test") if "mvnw" in p.names else "mvn test", maven) if maven else Found()


def _php(p: _Project) -> Found:
    scripts = p.json("composer.json").get("scripts")
    if isinstance(scripts, dict) and scripts.get("test"):  # one command, or a list of them
        return Found("composer test", "composer.json")
    name = p.first("phpunit.xml", "phpunit.xml.dist")
    return Found("vendor/bin/phpunit", name) if name else Found()


def _deno(p: _Project) -> Found:
    name = p.first("deno.json", "deno.jsonc")
    return Found("deno task test" if _script(p.json(name), "tasks") else "deno test", name) if name else Found()


def _by_file(command: str, *names: str) -> Callable[[_Project], Found]:
    return lambda p: Found(command, p.first(*names)) if p.first(*names) else Found()


# What a project says itself goes first, and what is usual for its language after that.
_WAYS: Tuple[Callable[[_Project], Found], ...] = (
    _node, _target(("Makefile", "makefile", "GNUmakefile"), "make"), _target(("justfile", "Justfile", ".justfile"), "just"), _php, _deno, _python,
    _by_file("cargo test", "Cargo.toml"), _by_file("go test ./...", "go.mod"), _ruby, _by_file("mix test", "mix.exs"), _jvm,
    _by_file("flutter test", "pubspec.yaml"), _by_file("swift test", "Package.swift"), lambda p: Found("dotnet test", p.ending(".sln", ".slnx", ".csproj")) if p.ending(".sln", ".slnx", ".csproj") else Found(),
)


def find_command(root: pathlib.Path) -> Found:
    """How the tests of this project are run, by what is in its files, or nothing. It runs nothing."""
    project = _Project(root)
    return next((found for way in _WAYS if (found := way(project)).command), Found())


def clean_command(text: str) -> str:
    """One line, as it goes into overseer.json. ValueError says what is wrong with it."""
    command = text.strip()
    if not command:
        raise ValueError("write the command first")
    if len(command) > MAX_COMMAND_CHARS or any(ord(sign) < 32 for sign in command):
        raise ValueError(f"the command is one line of up to {MAX_COMMAND_CHARS} characters")
    return command


def keep_command(root: pathlib.Path, command: str) -> str:
    """Puts it into the overseer.json of the project, which keeps its other settings, and returns the name of the file."""
    load_config(root)  # a file that is not valid is not written over
    name = next((name for name in CONFIG_FILENAMES if os.path.lexists(root / name)), CONFIG_FILENAMES[0])
    path = root / name
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    data = json.loads(text) if text.strip() else {}
    if data.get("verify_command", "") == command:
        return name
    data["verify_command"] = command
    indent = re.search(r"^([ \t]+)\"", text, re.M)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=indent.group(1) if indent else 2) + "\n", encoding="utf-8")
    return name


# --- Whether it works now


class Trial:
    """The command, run once in the project as Overseer will run it, before anything relies on it."""

    def __init__(self, root: pathlib.Path, command: str, limit: float) -> None:
        self.command, self.state, self.since, self.seconds = command, "running", time.time(), 0.0
        self.said: List[str] = []
        self._root, self._limit = root, limit
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        began = time.monotonic()
        # A file and not a pipe: what it leaves in the background must not hold this
        with tempfile.TemporaryFile() as out:
            try:
                proc = start_process(self.command, shell=True, cwd=str(self._root), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            except OSError as exc:
                self.said, self.state = [str(exc)], "failed"
                return
            try:
                while proc.poll() is None and not self._stop.is_set() and time.monotonic() - began < self._limit:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=_POLL_SECONDS)
            finally:
                ended = proc.returncode is not None
                if not ended:
                    stop_process_tree(proc)
            self.seconds = time.monotonic() - began
            out.seek(max(0, out.seek(0, os.SEEK_END) - 20_000))
            lines = strip_control(out.read().decode("utf-8", "replace")).splitlines()
        self.said = [line.rstrip() for line in lines if line.strip()][-_SHOWN_LINES:]
        self.state = "passed" if ended and proc.returncode == 0 else "failed" if ended else "stopped" if self._stop.is_set() else "slow"

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=20)

    def to_dict(self) -> Dict[str, Any]:
        return {"command": self.command, "state": self.state, "since": self.since, "seconds": self.seconds, "said": self.said if self.state in ("failed", "slow") else []}


# --- What was said so far


def first_sentence(text: str) -> Tuple[str, str]:
    """The title of a story and what else was said about it, for words that were written as they came."""
    found = re.match(r"([^\n]{8,100}?)[.!?]?(?:(?<=[.!?])[ \t]+|\s*\n\s*)(?=\S)(.*)", text.strip(), re.S)
    return (found.group(1), found.group(2)) if found else (re.sub(r"(?<=\w)\.$", "", text.strip()), "")


def _place(root: pathlib.Path) -> Optional[pathlib.Path]:
    directory = project_dir(root)
    return directory / "setup.json" if directory else None


def said_so_far(root: pathlib.Path) -> Dict[str, bool]:
    """`agents`: the user saw who works here. `untested`: there are no tests yet. `done`: the first run was started."""
    kept = read_json(_place(root))
    return {key: isinstance(kept, dict) and kept.get(key) is True for key in ("agents", "untested", "done")}


def note(root: pathlib.Path, **what: bool) -> None:
    keep_json(_place(root), {**said_so_far(root), **what})
