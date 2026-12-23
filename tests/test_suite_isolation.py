"""The suite gives the same result on the machine of any developer, and does not use their key, hooks or accounts."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import overseer

from tests.helpers import NOW, git

ROOT = pathlib.Path(__file__).resolve().parents[1]
# One module with a repository per test, one that compares identities, and one that reads the usage of codex.
MODULES = ("test_status_config", "test_commit_message", "test_quota_routing_rules")


class TestDevelopersOwnSettings(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = pathlib.Path(td.name).resolve()
        self.used = self.home / "used.txt"
        tool = self.home / "tool"
        tool.write_text(f'#!/bin/sh\necho "$0 $*" >> "{self.used}"\nexit 1\n', encoding="utf-8")
        tool.chmod(0o755)
        hooks = self.home / "hooks"
        hooks.mkdir()
        (hooks / "pre-commit").symlink_to(tool)
        (self.home / ".gitconfig").write_text(
            f"[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = {tool}\n[core]\n\thooksPath = {hooks}\n[user]\n\tname = Dev\n\temail = dev@corp.example\n",
            encoding="utf-8",
        )
        sessions = self.home / "codex" / "sessions"
        sessions.mkdir(parents=True)
        full = {"payload": {"rate_limits": {"primary": {"used_percent": 100, "window_minutes": 300, "resets_at": NOW + 9000}}}}
        (sessions / "s.jsonl").write_text(json.dumps(full) + "\n", encoding="utf-8")
        self.other = self.home / "project"
        self.other.mkdir()
        git(self.other, "init", "-q", "-b", "main")

    def _run_suite(self, *args: str) -> "subprocess.CompletedProcess[str]":
        env = dict(
            os.environ,
            PYTHONPATH=str(pathlib.Path(overseer.__file__).resolve().parents[1]),
            PYTHONDONTWRITEBYTECODE="1",
            HOME=str(self.home),
            GIT_DIR=str(self.other / ".git"),
            GIT_WORK_TREE=str(self.other),
            GIT_INDEX_FILE=str(self.other / "index"),
            GIT_AUTHOR_EMAIL="dev@corp.example",
            GIT_COMMITTER_EMAIL="dev@corp.example",
            EMAIL="dev@corp.example",
            CODEX_HOME=str(self.home / "codex"),
            CLAUDE_CONFIG_DIR=str(self.home / "claude"),
            OVERSEER_CODEX_SANDBOX="danger-full-access",
            NO_COLOR="1",
        )
        for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "USERPROFILE"):
            env.pop(name, None)
        return subprocess.run(
            [sys.executable, "-m", "unittest", *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False
        )

    def test_settings_and_environment_of_the_developer_are_not_used(self) -> None:
        for how, runs in {
            "by name": [[f"tests.{name}" for name in MODULES]],
            "by discovery": [["discover", "-s", "tests", "-p", f"{name}.py"] for name in MODULES],
        }.items():
            for args in runs:
                with self.subTest(how=how, args=args):
                    done = self._run_suite(*args)
                    self.assertEqual(done.returncode, 0, done.stderr[-1500:])
                    self.assertFalse(self.used.exists(), "a key or a hook of the developer was used")
                    self.assertEqual(git(self.other, "for-each-ref"), "", "a commit went to another repository")


if __name__ == "__main__":
    unittest.main()
