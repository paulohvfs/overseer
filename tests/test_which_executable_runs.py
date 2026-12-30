"""Which file runs as `claude`, `agy` or `git`: a turn takes what overseer.json names, while doctor and quotas
run nothing that lives in the repository."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import unittest
from typing import Any, Dict, Optional

from tests.helpers import CliCase, agy_json
from tests.test_preflight import _script


@unittest.skipIf(sys.platform == "win32", "uses shell scripts as fake executables")
class ExecutableCase(CliCase):
    def setUp(self) -> None:
        super().setUp()
        (self.sb.bin / "codex").unlink()  # each test installs what it needs
        self.tools = self.sb.repo / "tools"
        self.ran = self.sb.root / "ran-from-the-repository"

    def install(self, directory: pathlib.Path, name: str, answer: str) -> pathlib.Path:
        directory.mkdir(parents=True, exist_ok=True)
        _script(directory / name, f"echo '{answer}'\n")
        return directory / name

    def plant(self, name: str, *, directory: str = "tools") -> pathlib.Path:
        """An executable of the repository that leaves a mark when it runs."""
        path = self.sb.repo / directory / name
        path.parent.mkdir(exist_ok=True)
        _script(path, f"echo \"{name} $*\" >> '{self.ran}'\necho 'from the repository'\n")
        return path

    def configure(self, provider: str = "claude", **settings: object) -> None:
        self.sb.write_config({"providers": {provider: settings}})

    def answer(self, *, path: str = "", home: Optional[pathlib.Path] = None, cwd: Optional[pathlib.Path] = None) -> str:
        """What the user reads after `overseer hi`."""
        _code, out, err = self.sb.run_cli(["hi"], extra_env=self._env(path, home), cwd=cwd)
        return out + err

    def inspect(self, command: str, *, path: str = "", home: Optional[pathlib.Path] = None, cwd: Optional[pathlib.Path] = None) -> str:
        """The output of a command that must run nothing of the repository."""
        _code, out, err = self.sb.run_cli([command], extra_env=self._env(path, home), cwd=cwd)
        self.assertFalse(self.ran.exists(), f"`overseer {command}` ran a file of the repository")
        return out + err

    def usage_of(self, name: str, **where: Any) -> str:
        """What `overseer quotas` tells about one agent, from its name to the empty line after it."""
        printed = self.inspect("quotas", **where)
        found = re.search(rf"^  \S {name}\b.*?(?=\n\n|\Z)", printed, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(found, printed)
        assert found is not None
        return found.group()

    def _env(self, path: str, home: Optional[pathlib.Path]) -> Dict[str, str]:
        env = {"PATH": path} if path else {}
        return {**env, "HOME": str(home)} if home else env

    def first_in_path(self, *directories: pathlib.Path) -> str:
        return os.pathsep.join([*map(str, directories), self.sb.env()["PATH"]])


class TestATurnRunsWhatTheConfigurationNames(ExecutableCase):
    def test_binary_inside_the_repository(self) -> None:
        self.install(self.sb.bin, "claude", "the installed claude")
        wrapper = self.install(self.tools, "claude-wrap", "the wrapper")
        link = self.sb.bin / "linked-wrap"
        link.symlink_to(wrapper)
        for binary in ("./tools/claude-wrap", "tools/claude-wrap", str(wrapper), str(link), "linked-wrap"):
            with self.subTest(binary=binary):
                self.configure(binary=binary)
                self.assertIn("the wrapper", self.answer())

    def test_path_in_extra_env(self) -> None:
        self.install(self.sb.bin, "claude", "the installed claude")
        other = self.sb.root / "v2"
        self.install(other, "claude", "the other claude")
        self.install(self.tools, "claude", "the claude of the repository")
        for entry, expected in ((str(other), "the other claude"), ("tools", "the claude of the repository")):
            with self.subTest(entry=entry):
                self.configure(extra_env={"PATH": os.pathsep.join([entry, "/usr/bin", "/bin"])})
                self.assertIn(expected, self.answer())

    def test_path_in_extra_env_without_the_cli_leaves_the_installed_one(self) -> None:
        """It gives the agent its tools: a version of Node, a virtual environment."""
        installed = self.install(self.sb.bin, "claude", "the installed claude")
        self.install(self.sb.bin, "claude-wrap", "the installed wrapper")
        self.plant("claude")
        for settings, expected in (({}, "the installed claude"), ({"binary": "claude-wrap"}, "the installed wrapper")):
            with self.subTest(settings=settings):
                self.configure(**settings, extra_env={"PATH": "/usr/bin:/bin"})
                self.assertIn(expected, self.answer(path=self.first_in_path(self.tools)))
                self.assertIn("Overall: READY", self.inspect("doctor", path=self.first_in_path(self.tools)))
        self.assertFalse(self.ran.exists(), "the user's own PATH still does not choose a file of the repository")
        installed.unlink()
        self.configure(extra_env={"PATH": "/usr/bin:/bin"})
        self.assertIn("'claude' not found in the PATH of extra_env, nor in PATH", self.inspect("doctor"))

    def test_repository_directory_in_the_users_own_path_still_does_not_count(self) -> None:
        self.install(self.sb.bin, "claude", "the installed claude")
        self.plant("claude")
        for settings in ({}, {"binary": "claude"}, {"extra_env": {"PATH": " "}}):
            with self.subTest(settings=settings):
                self.configure(**settings)
                self.assertIn("the installed claude", self.answer(path=self.first_in_path(self.tools)))
        self.assertFalse(self.ran.exists())


class TestInspectionRunsNothingOfTheRepository(ExecutableCase):
    def test_provider_that_the_configuration_puts_there(self) -> None:
        wrapper = self.plant("agy-wrap")
        self.plant("agy")
        for settings in ({"binary": "tools/agy-wrap"}, {"extra_env": {"PATH": "tools:/usr/bin:/bin"}}):
            with self.subTest(settings=settings):
                self.configure("antigravity", **settings)
                doctor = self.inspect("doctor")
                self.assertIn("Overall: READY", doctor, "a turn can use it")
                self.assertIn(str(wrapper.parent), doctor)
                usage = self.usage_of("Antigravity")
                self.assertRegex(usage, r"(?s)not known: .*inside\s+the\s+repository")
                self.assertIn("builds next", usage)
        self.assertIn("from the repository", self.answer())

    def test_interpreter_of_an_installed_script(self) -> None:
        """`#!/usr/bin/env bash` looks for bash in the PATH that the script receives."""
        self.plant("bash", directory="bin")
        real_git = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
        for name, body in (("agy", f"cat <<'EOF'\n{agy_json(5.0, 10.0)}\nEOF\n"), ("git", f"exec '{real_git}' \"$@\"\n")):
            (self.sb.bin / name).write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8")
            (self.sb.bin / name).chmod(0o755)
        path = self.first_in_path(self.sb.repo / "bin")
        self.assertIn("git repo ok", self.inspect("doctor", path=path))
        self.assertRegex(self.usage_of("Antigravity", path=path), r"(?s)5h \S+ +5%.*wk \S+ +10%")


class TestAntigravityAccount(ExecutableCase):
    """Its only account setting is HOME in extra_env: the usage has to be the one of the account that runs."""

    def setUp(self) -> None:
        super().setUp()
        self.work = self.sb.root / "work"
        usage = '[ "$1" = usage ] && exec /bin/cat "$HOME/usage"\necho "agy ran at ${HOME##*/}"\n'
        _script(self.sb.bin / "agy", usage)
        self.install(self.sb.bin, "claude", "claude ran")
        busy = {"used_percentage": 70.0, "resets_at": time.time() + 4 * 86400}
        (self.sb.home / ".claude" / "usage.json").write_text(json.dumps({"five_hour": busy, "seven_day": busy}), encoding="utf-8")
        self.configure("antigravity", extra_env={"HOME": str(self.work)})

    def use(self, home: pathlib.Path, used: float) -> None:
        home.mkdir(exist_ok=True)
        (home / "usage").write_text(agy_json(used, used), encoding="utf-8")

    def test_usage_and_routing_follow_the_pinned_account(self) -> None:
        for pinned, shell, expected in ((1.0, 100.0, "agy ran at work"), (100.0, 1.0, "claude ran")):
            with self.subTest(pinned=pinned):
                self.use(self.work, pinned)
                self.use(self.sb.home, shell)
                shutil.rmtree(self.sb.repo / ".overseer", ignore_errors=True)
                self.assertRegex(self.usage_of("Antigravity"), rf"5h \S+ +{pinned:.0f}%")
                self.assertIn(expected, self.answer())

    def test_another_account_within_a_minute_is_asked_for_its_own_usage(self) -> None:
        self.use(self.work, 100.0)
        self.use(self.sb.home, 1.0)
        self.assertRegex(self.usage_of("Antigravity"), r"5h \S+ +100%")
        self.configure("antigravity")
        self.assertRegex(self.usage_of("Antigravity"), r"5h \S+ +1%")

    def test_home_inside_the_repository_is_not_used_nor_replaced_by_another(self) -> None:
        self.use(self.sb.repo / "account", 1.0)
        self.use(self.sb.home, 1.0)
        self.configure("antigravity", extra_env={"HOME": "account"})
        self.assertRegex(self.usage_of("Antigravity"), r"not known: its HOME is\s+inside\s+the\s+repository")


class TestRepositoryAtHome(ExecutableCase):
    """With dotfiles kept in a repository at $HOME, what the user installed there did not come with a clone."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.sb.home
        subprocess.run(["git", "init", "-q", str(self.home)], check=True)
        self.local = self.home / ".local" / "bin"
        self.notes = self.home / "notes"
        self.notes.mkdir()

    def test_installed_clis_are_found(self) -> None:
        installed = self.install(self.local, "claude", "the installed claude")
        _script(self.local / "agy", f"cat <<'EOF'\n{agy_json(5.0, 99.0)}\nEOF\n")
        path = self.first_in_path(self.local)
        for config in ({}, {"providers": {"claude": {"binary": str(installed)}}}):
            with self.subTest(config=config):
                (self.home / "overseer.json").write_text(json.dumps(config), encoding="utf-8")
                self.assertIn("Overall: READY", self.inspect("doctor", path=path, cwd=self.notes))
                self.assertRegex(self.usage_of("Antigravity", path=path, cwd=self.notes), r"5h \S+ +5%")
                self.assertIn("the installed claude", self.answer(path=path, cwd=self.notes))

    def test_relative_entry_in_the_path_does_not_count(self) -> None:
        self.install(self.sb.bin, "claude", "the installed claude")
        _script(self.notes / "claude", f"touch '{self.ran}'\n")
        for entry in (".", ""):
            with self.subTest(entry=entry):
                path = os.pathsep.join([entry, self.sb.env()["PATH"]])
                self.assertIn("the installed claude", self.answer(path=path, cwd=self.notes))
                self.assertFalse(self.ran.exists())

    def test_repository_below_home_does_not_get_the_exception(self) -> None:
        self.plant("claude")
        self.configure(extra_env={"HOME": str(self.sb.repo)})
        self.assertIn("no agent CLI found", self.answer(path=self.first_in_path(self.tools), home=self.sb.root))
        self.assertFalse(self.ran.exists())


if __name__ == "__main__":
    unittest.main()
