"""A repository that git refuses is still that repository: its configuration counts, and its identity guard stops."""

from __future__ import annotations

import sys
import unittest
from typing import Dict, Tuple

from tests.helpers import CliCase
from tests.test_preflight import _script

LICENCE = "You have not agreed to the Xcode license agreements."


@unittest.skipIf(sys.platform == "win32", "uses shell scripts as fake executables")
class TestGitRefusesTheRepository(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.sub = self.sb.repo / "src"
        self.sub.mkdir()
        (self.sb.bin / "codex").unlink()
        _script(self.sb.bin / "claude", 'echo "account=[$CLAUDE_CONFIG_DIR]"\n')
        self.account = self.sb.root / "work"

    def refusals(self) -> Tuple[Tuple[str, Dict[str, str], str], ...]:
        broken = self.sb.root / "broken-git"
        broken.mkdir()
        _script(broken / "git", f"echo '{LICENCE}' >&2\nexit 69\n")
        return (
            ("dubious ownership", {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}, "detected dubious ownership"),
            ("git that does not run", {"PATH": f"{broken}:{self.sb.bin}:/usr/bin:/bin"}, LICENCE),
        )

    def configure(self, **settings: object) -> None:
        self.sb.write_config({"providers": {"claude": {"config_dir": str(self.account)}}, **settings})

    def test_guard_that_cannot_be_checked_stops_the_turn(self) -> None:
        self.configure(forbidden_email_markers=["corp-example"])
        for name, env, message in self.refusals():
            for cwd in (self.sb.repo, self.sub):
                with self.subTest(refusal=name, cwd=cwd.name):
                    code, out, err = self.sb.run_cli(["hi"], extra_env=env, cwd=cwd)
                    self.assertEqual(code, 1)
                    self.assertIn(message, err)
                    self.assertNotIn("account=", out)
                    code, out, _err = self.sb.run_cli(["doctor"], extra_env=env, cwd=cwd)
                    self.assertEqual(code, 1)
                    self.assertIn("Overall: BLOCKED", out)

    def test_without_a_guard_the_configuration_of_the_root_counts_everywhere(self) -> None:
        self.configure()
        for name, env, message in self.refusals():
            for cwd in (self.sb.repo, self.sub):
                with self.subTest(refusal=name, cwd=cwd.name):
                    _code, out, _err = self.sb.run_cli(["hi"], extra_env=env, cwd=cwd)
                    self.assertIn(f"account=[{self.account}]", out)
                    self.assertFalse((self.sub / ".overseer").exists())
                    self.assertIn(message, self.sb.run_cli(["doctor"], extra_env=env, cwd=cwd)[1])

    def test_without_git_the_root_is_found_too(self) -> None:
        self.configure()
        _code, out, _err = self.sb.run_cli(["hi"], extra_env={"PATH": str(self.sb.bin)}, cwd=self.sub)
        self.assertIn(f"account=[{self.account}]", out)

    def test_folder_that_is_no_repository_is_its_own_root(self) -> None:
        folder = self.sb.root / "notes"
        folder.mkdir()
        (self.sb.root / ".git").mkdir()  # empty: git does not take it for a repository either
        code, _out, err = self.sb.run_cli(["hi"], cwd=folder)
        self.assertEqual(code, 0, err)
        self.assertTrue((folder / ".overseer").is_dir())


if __name__ == "__main__":
    unittest.main()
