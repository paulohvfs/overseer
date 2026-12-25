"""Whose account each agent uses, and the default account named in overseer.json."""

from __future__ import annotations

import base64
import json
import os
import pathlib
import shlex
import tempfile
import unittest
from typing import Any, Dict, List
from unittest import mock

from overseer import panel, signed_in
from overseer.config import OverseerConfig, ProviderSettings
from overseer.preflight import build_provider_env

from .helpers import Harness, implement_then_approve, system_path, wait_for
from .test_panel import PanelCase


def write(path: pathlib.Path, data: Any) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def token(claims: Any) -> str:
    return f"e30.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')}.c2ln"


class SignedInCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.home, self.repo = self.root / "home", self.root / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        self.shell = {"HOME": str(self.home), "PATH": system_path()}
        patched = mock.patch.dict(os.environ, self.shell)
        patched.start()
        self.addCleanup(patched.stop)

    def who(self, provider: str, settings: Any = None, **shell: str) -> str:
        config = OverseerConfig(repo_root=self.repo, providers={provider: settings} if settings else {})
        return signed_in.signed_in_as(provider, config, build_provider_env(provider, config, base_env={**self.shell, **shell}))

    def agy(self, folder: pathlib.Path, says: str, code: int = 0) -> None:
        cli = write(folder / "agy", f'#!/bin/sh\necho "$*" >> {shlex.quote(str(self.root / "asked"))}\necho {shlex.quote(says)}\nexit {code}\n')
        cli.chmod(0o755)


class TestWhoseAccount(SignedInCase):
    def test_claude_by_the_directory_that_it_uses(self) -> None:
        write(self.home / ".claude.json", {"oauthAccount": {"emailAddress": "me@work.example"}})
        write(self.home / ".claude-own" / ".claude.json", {"oauthAccount": {"emailAddress": "me@home.example"}})
        self.assertEqual(self.who("claude"), "me@work.example")
        self.assertEqual(self.who("claude", ProviderSettings(config_dir="~/.claude")), "me@work.example")
        self.assertEqual(self.who("claude", ProviderSettings(config_dir="~/.claude-own")), "me@home.example")
        self.assertEqual(self.who("claude", ProviderSettings(extra_env={"CLAUDE_CONFIG_DIR": "~/.claude-own"})), "me@home.example")
        self.assertEqual(self.who("claude", CLAUDE_CONFIG_DIR=str(self.home / ".claude-own")), "me@home.example")

    def test_codex_by_what_its_login_says(self) -> None:
        write(self.home / ".codex" / "auth.json", {"auth_mode": "chatgpt", "tokens": {"id_token": token({"email": "me@work.example"})}})
        write(self.home / "own" / "auth.json", {"tokens": {"id_token": token({"email": "me@home.example"})}})
        self.assertEqual(self.who("codex"), "me@work.example")
        self.assertEqual(self.who("codex", ProviderSettings(home_dir="~/own")), "me@home.example")

    def test_antigravity_by_what_it_answers(self) -> None:
        bin_dir = self.root / "bin"
        self.agy(bin_dir, "Signed in as me@home.example (Google OAuth).")
        path = f"{bin_dir}{os.pathsep}{system_path()}"
        self.assertEqual(self.who("antigravity", PATH=path), "me@home.example")
        self.assertEqual((self.root / "asked").read_text(encoding="utf-8"), "login --status\n")
        self.agy(bin_dir, "Not signed in. Last was me@home.example", code=1)
        self.assertEqual(self.who("antigravity", PATH=path), "")

    def test_no_agy_that_came_with_the_repository_is_asked(self) -> None:
        self.agy(self.repo / "bin", "Signed in as me@home.example")
        for settings, shell in (
            (ProviderSettings(binary=str(self.repo / "bin" / "agy")), {}),
            (ProviderSettings(extra_env={"PATH": str(self.repo / "bin")}), {}),
            (None, {"PATH": f"{self.repo / 'bin'}{os.pathsep}{system_path()}"}),
        ):
            with self.subTest(settings=settings):
                self.assertEqual(self.who("antigravity", settings, **shell), "")
        self.agy(self.root / "bin", "Signed in as me@home.example")
        home_inside = ProviderSettings(extra_env={"HOME": str(self.repo)})
        self.assertEqual(self.who("antigravity", home_inside, PATH=f"{self.root / 'bin'}{os.pathsep}{system_path()}"), "")
        self.assertFalse((self.root / "asked").exists())

    def test_a_key_is_not_the_login(self) -> None:
        write(self.home / ".claude.json", {"oauthAccount": {"emailAddress": "me@work.example"}})
        write(self.home / ".codex" / "auth.json", {"auth_mode": "chatgpt", "tokens": {"id_token": token({"email": "me@work.example"})}})
        self.assertEqual(self.who("claude", ANTHROPIC_API_KEY="k"), "")
        self.assertEqual(self.who("claude", ProviderSettings(extra_env={"ANTHROPIC_AUTH_TOKEN": "k"})), "")
        self.assertEqual(self.who("claude", ANTHROPIC_API_KEY=""), "me@work.example")
        self.assertEqual(self.who("codex", CODEX_API_KEY="k"), "")
        write(self.home / ".codex" / "auth.json", {"auth_mode": "apikey", "OPENAI_API_KEY": "k", "tokens": {"id_token": token({"email": "me@work.example"})}})
        self.assertEqual(self.who("codex"), "")

    def test_what_cannot_be_read_is_nobody(self) -> None:
        self.assertEqual([self.who(name) for name in ("claude", "codex", "antigravity", "mine")], [""] * 4)
        for data in ("{", "[]", "null", {"oauthAccount": []}, {"oauthAccount": {"emailAddress": 7}}, {"oauthAccount": {"emailAddress": "no address"}}, {"oauthAccount": {"emailAddress": f"{'a' * 300}@b.example"}}):
            with self.subTest(claude=data):
                write(self.home / ".claude.json", data)
                self.assertEqual(self.who("claude"), "")
        for tokens in (None, [], {"id_token": 7}, {"id_token": "a.b"}, {"id_token": "a.é.c"}, {"id_token": "a.!!!!!.c"}, {"id_token": token([])}, {"id_token": token({"email": None})}):
            with self.subTest(codex=tokens):
                write(self.home / ".codex" / "auth.json", {"tokens": tokens})
                self.assertEqual(self.who("codex"), "")


class TestTheDefaultDirectoryByName(SignedInCase):
    """Claude Code on macOS is logged out when CLAUDE_CONFIG_DIR names the directory that it uses anyway."""

    def variable(self, settings: ProviderSettings, **shell: str) -> Any:
        config = OverseerConfig(repo_root=self.repo, providers={"claude": settings})
        return build_provider_env("claude", config, base_env={**self.shell, **shell}).get("CLAUDE_CONFIG_DIR")

    def test_it_is_as_if_nothing_were_named(self) -> None:
        for named in ("~/.claude", "~/.claude/", str(self.home / ".claude"), "../home/.claude"):
            with self.subTest(named):
                self.assertIsNone(self.variable(ProviderSettings(config_dir=named)))
        (self.home / "link").symlink_to(self.home / ".claude")
        self.assertIsNone(self.variable(ProviderSettings(config_dir="~/link")))

    def test_it_still_wins_over_the_shell(self) -> None:
        self.assertIsNone(self.variable(ProviderSettings(config_dir="~/.claude"), CLAUDE_CONFIG_DIR=str(self.home / ".claude-own")))

    def test_another_directory_is_named(self) -> None:
        self.assertEqual(self.variable(ProviderSettings(config_dir="~/.claude-own")), str(self.home / ".claude-own"))
        # The default of an agent with another HOME is not this one.
        other = ProviderSettings(config_dir="~/.claude", extra_env={"HOME": str(self.root / "other")})
        self.assertEqual(self.variable(other), str(self.home / ".claude"))

    def test_what_the_shell_or_extra_env_says_is_left_as_it_is(self) -> None:
        default = str(self.home / ".claude")
        self.assertEqual(self.variable(ProviderSettings(), CLAUDE_CONFIG_DIR=default), default)
        self.assertEqual(self.variable(ProviderSettings(extra_env={"CLAUDE_CONFIG_DIR": default})), default)


class TestThePage(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.said = {"claude": "me@work.example", "codex": "me@home.example", "antigravity": ""}
        self.asked: List[str] = []
        read = panel.Project._read_usage

        def usage(project: panel.Project) -> Dict[str, Any]:  # no agent is in the PATH of the tests
            found = read(project)
            for name, quota in found["quotas"].items():
                quota.status = "ready" if project.config().providers[name].enabled else "unavailable"
            return found

        def answer(provider: str, config: OverseerConfig, env: Dict[str, str]) -> str:
            self.asked.append(provider)
            return self.said[provider]

        for name, value in (("signed_in_as", answer), ("QUOTA_SECONDS", 0.05)):
            patched = mock.patch.object(panel, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        patched = mock.patch.object(panel.Project, "_read_usage", usage)
        patched.start()
        self.addCleanup(patched.stop)
        self.open_panel(Harness(self.root, implement_then_approve, claude_5h=10.0).repo)

    def shows(self, **emails: str) -> bool:
        def right() -> bool:
            told = {a["name"]: a["email"] for a in self.get("overview")["agents"]}
            return all(told[name] == email for name, email in emails.items())

        return wait_for(right)

    def test_it_says_whose_account_each_agent_uses(self) -> None:
        self.assertTrue(self.shows(claude="me@work.example", codex="me@home.example", antigravity=""))
        for _ in range(3):
            self.get("overview")
        self.assertEqual(sorted(self.asked), ["antigravity", "claude", "codex"])  # once, however often the page looks

    def test_it_asks_again_when_the_account_may_be_another(self) -> None:
        self.assertTrue(self.shows(claude="me@work.example"))
        self.said["claude"] = "new@work.example"
        self.assertEqual(self.post("login", agent="claude")[0], 200)
        self.assertTrue(self.shows(claude="new@work.example"))
        self.said["claude"] = "third@work.example"
        write(self.repo / "overseer.json", {"providers": {"claude": {"config_dir": "~/.claude-third"}}})
        self.assertTrue(self.shows(claude="third@work.example"))

    def test_an_agent_that_does_not_work_here_uses_nobody(self) -> None:
        self.assertTrue(self.shows(claude="me@work.example"))
        write(self.repo / "overseer.json", {"providers": {"claude": {"enabled": False}}})
        self.assertTrue(self.shows(claude="", codex="me@home.example"))


if __name__ == "__main__":
    unittest.main()
