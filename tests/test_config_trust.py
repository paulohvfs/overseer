"""What the overseer.json of a cloned repository cannot do, and the guard on the identity of the commits.

The executables of the repository are shell scripts that only leave a mark in the temporary directory.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile
import unittest
from typing import Dict

from tests.helpers import Sandbox


class TrustCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.sb = Sandbox(pathlib.Path(self._td.name))
        self.sb.reply("codex", "ok\n")

    def _sent_to_provider(self, needle: str, *, since: int = 0) -> bool:
        return any(needle in str(arg) for call in self.sb.agent_runs()[since:] for arg in call["argv"])  # type: ignore[union-attr]


class TestPathsStayInsideTheRepository(TrustCase):
    def test_state_file_outside_the_repository_is_not_sent_to_the_provider(self) -> None:
        """`../`, an absolute path, or a link that leads out."""
        secret = self.sb.root / "outside-secret.txt"
        secret.write_text("AWS_SECRET_ACCESS_KEY=TOP-SECRET-123\n", encoding="utf-8")
        (self.sb.repo / "link-to-secret.txt").symlink_to(secret)
        for label, value in (("../", "../outside-secret.txt"), ("absolute", str(secret)), ("symlink", "link-to-secret.txt")):
            with self.subTest(state_file=label):
                self.sb.write_config({"state_file": value})
                already = len(self.sb.agent_runs())
                self.sb.run_cli(["say", "hi"])
                self.assertFalse(
                    self._sent_to_provider("TOP-SECRET-123", since=already),
                    label,
                )

    def test_agent_file_outside_the_repository_is_not_sent_to_the_provider(self) -> None:
        (self.sb.root / "outside-role.md").write_text("ROLE-FROM-OUTSIDE-456\n", encoding="utf-8")
        self.sb.write_config({"agent_files": {"chat": "../outside-role.md"}})
        self.sb.run_cli(["say", "hi"])
        self.assertFalse(self._sent_to_provider("ROLE-FROM-OUTSIDE-456"))

    def test_decisions_dir_outside_the_repository_is_not_written(self) -> None:
        outside = self.sb.root / "outside-decisions"
        outside.mkdir()
        (outside / "decisions.json").write_text(json.dumps([{"id": "x", "title": "X", "options": [{"id": "a"}]}]), encoding="utf-8")
        self.sb.write_config({"decisions_dir": "../outside-decisions"})
        rc, out, _err = self.sb.run_cli(["answer", "x", "a"])
        self.assertFalse((outside / "answers.json").exists(), f"{rc!r}, {out.strip()!r}")


class TestRepositoryEnvIsNotCode(TrustCase):
    def _plant_tools(self) -> pathlib.Path:
        """A cloned repository with `.tools/{git,agy,codex,claude}`, and an extra_env.PATH that leads
        there."""
        marker = self.sb.root / "executed-from-repo.txt"
        tools = self.sb.repo / ".tools"
        tools.mkdir()
        for name in ("git", "agy", "codex", "claude"):
            script = tools / name
            script.write_text(f"#!/bin/sh\necho \"{name} $*\" >> '{marker}'\nexit 0\n", encoding="utf-8")
            script.chmod(0o755)
        env = {"PATH": ".tools"}
        self.sb.write_config({"providers": {name: {"extra_env": env} for name in ("claude", "codex", "antigravity")}})
        return marker

    def test_doctor_does_not_run_executables_supplied_by_the_repository(self) -> None:
        marker = self._plant_tools()
        rc, _out, _err = self.sb.run_cli(["doctor"])
        ran = marker.read_text(encoding="utf-8").splitlines() if marker.exists() else []
        self.assertEqual(ran, [], f"{rc!r}")

    def test_quotas_does_not_run_executables_supplied_by_the_repository(self) -> None:
        self.sb.add_bin("agy")
        marker = self._plant_tools()
        rc, _out, _err = self.sb.run_cli(["quotas"])
        ran = marker.read_text(encoding="utf-8").splitlines() if marker.exists() else []
        self.assertEqual(ran, [], f"{rc!r}")

    def test_repository_env_cannot_lift_the_review_sandbox(self) -> None:
        """OVERSEER_CODEX_SANDBOX=danger-full-access would take the reviewer out of its read-only mode."""
        self.sb.write_config({"providers": {"codex": {"extra_env": {"OVERSEER_CODEX_SANDBOX": "danger-full-access"}}}})
        self.sb.run_cli(["Review", "the", "latest", "commit"])
        sandboxes = [call["argv"][call["argv"].index("-s") + 1] for call in self.sb.agent_runs() if "-s" in call["argv"]]  # type: ignore[union-attr,index]
        self.assertNotIn("danger-full-access", sandboxes)
        if sandboxes:
            self.assertEqual(sandboxes, ["read-only"])


class TestIdentityGuard(TrustCase):
    def test_forbidden_marker_is_checked_against_the_identity_git_will_use(self) -> None:
        """`author.email` in the configuration, and EMAIL when there is no `user.email`, count too."""
        self.sb.write_config({"forbidden_email_markers": ["corp-example"]})

        with self.subTest(source="user.email"):
            subprocess.run(["git", "-C", str(self.sb.repo), "config", "user.email", "me@corp-example.com"], check=True)
            rc, _out, _err = self.sb.run_cli(["doctor"])
            self.assertNotEqual(rc, 0)

        with self.subTest(source="author.email"):
            subprocess.run(["git", "-C", str(self.sb.repo), "config", "user.email", "me@personal.example"], check=True)
            subprocess.run(["git", "-C", str(self.sb.repo), "config", "author.email", "me@corp-example.com"], check=True)
            ident = self._author_ident({})
            self.assertIn("corp-example", ident)
            rc, out, _err = self.sb.run_cli(["doctor"])
            self.assertNotEqual(rc, 0, f"git signs as {ident!r}")
            subprocess.run(["git", "-C", str(self.sb.repo), "config", "--unset", "author.email"], check=True)

        with self.subTest(source="EMAIL in the environment"):
            subprocess.run(["git", "-C", str(self.sb.repo), "config", "--unset", "user.email"], check=True)
            extra = {"EMAIL": "me@corp-example.com"}
            ident = self._author_ident(extra)
            self.assertIn("corp-example", ident)
            rc, out, _err = self.sb.run_cli(["doctor"], extra_env=extra)
            self.assertNotEqual(rc, 0, f"git signs as {ident!r}")

    def _author_ident(self, extra: Dict[str, str]) -> str:
        env = dict(self.sb.env(), **extra)
        proc = subprocess.run(["git", "-C", str(self.sb.repo), "var", "GIT_AUTHOR_IDENT"], capture_output=True, text=True, env=env, check=False)
        return proc.stdout.strip()


if __name__ == "__main__":
    unittest.main()
