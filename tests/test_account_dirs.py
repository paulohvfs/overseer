"""Which account directory each provider uses: the agent and the quota telemetry must agree on it."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import unittest
from typing import Dict, NamedTuple, Optional
from unittest import mock

from overseer.config import ConfigError, OverseerConfig, load_config
from overseer.preflight import build_provider_env
from overseer.providers import ADAPTER_REGISTRY, ClaudeAdapter
from overseer.quotas import collect_all_quotas


class _Provider(NamedTuple):
    name: str
    key: str  # setting in overseer.json
    variable: str  # what the agent CLI reads
    default: str  # directory under HOME

    def resolve(self, cfg: OverseerConfig, home: pathlib.Path, env: Dict[str, str]) -> pathlib.Path:
        accessor = cfg.claude_config_dir if self.name == "claude" else cfg.codex_home_dir
        return accessor(home_dir=home, env=env)


PROVIDERS = (
    _Provider("claude", "config_dir", "CLAUDE_CONFIG_DIR", ".claude"),
    _Provider("codex", "home_dir", "CODEX_HOME", ".codex"),
)


class _AccountCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.repo, self.home, self.personal = (self.root / n for n in ("repo", "home", "personal"))
        for directory in (self.repo, self.home, self.personal):
            directory.mkdir()
        # The shell Overseer starts from is logged in to another account.
        self.shell = {"CLAUDE_CONFIG_DIR": str(self.root / "work-claude"), "CODEX_HOME": str(self.root / "work-codex")}

    def load(self, providers: Dict[str, object]) -> OverseerConfig:
        (self.repo / "overseer.json").write_text(json.dumps({"providers": providers}), encoding="utf-8")
        return load_config(self.repo)


class TestMisplacedAccountKey(_AccountCase):
    def error(self, provider: str, key: str) -> str:
        with self.assertRaises(ConfigError) as ctx:
            self.load({provider: {key: "~/personal"}})
        return str(ctx.exception)

    def test_swapped_key_names_the_one_that_works(self) -> None:
        for provider, wrong, right in (("codex", "config_dir", "home_dir"), ("claude", "home_dir", "config_dir")):
            with self.subTest(provider=provider):
                message = self.error(provider, wrong)
                self.assertIn(f"`providers.{provider}`: `{wrong}`", message)
                self.assertIn(f"use `{right}`", message)

    def test_provider_without_an_account_key_lists_what_it_accepts(self) -> None:
        with mock.patch.dict(ADAPTER_REGISTRY, {"my-agent": ClaudeAdapter}):
            for provider in ("antigravity", "my-agent"):
                for key in ("config_dir", "home_dir"):
                    with self.subTest(provider=provider, key=key):
                        message = self.error(provider, key)
                        self.assertIn(f"`providers.{provider}`: `{key}`", message)
                        self.assertIn("valid: binary, enabled, extra_env", message)


class TestAccountDirPrecedence(_AccountCase):
    def test_extra_env_variable_wins_over_the_shell(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                cfg = self.load({p.name: {"extra_env": {p.variable: str(self.personal), "HOME": str(self.root / "other")}}})
                self.assertEqual(p.resolve(cfg, self.home, self.shell), self.personal)

    def test_extra_env_home_wins_over_the_shell(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                cfg = self.load({p.name: {"extra_env": {"HOME": str(self.personal)}}})
                self.assertEqual(p.resolve(cfg, self.home, self.shell), self.personal / p.default)

    def test_explicit_setting_wins_over_extra_env(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                extra = {p.variable: str(self.root / "other"), "HOME": str(self.root / "other")}
                cfg = self.load({p.name: {p.key: str(self.personal), "extra_env": extra}})
                self.assertEqual(p.resolve(cfg, self.home, self.shell), self.personal)

    def test_blank_extra_env_variable_unsets_the_one_from_the_shell(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                cfg = self.load({p.name: {"extra_env": {p.variable: ""}}})
                self.assertEqual(p.resolve(cfg, self.home, self.shell), self.home / p.default)

    def test_extra_env_of_one_provider_does_not_move_the_other(self) -> None:
        for p, other in (PROVIDERS, PROVIDERS[::-1]):
            with self.subTest(provider=p.name):
                extra = {p.variable: str(self.personal), other.variable: str(self.personal), "HOME": str(self.personal)}
                cfg = self.load({p.name: {"extra_env": extra}})
                self.assertEqual(p.resolve(cfg, self.home, {}), self.personal)
                self.assertEqual(other.resolve(cfg, self.home, {}), self.home / other.default)


class TestTelemetryFollowsTheAgent(_AccountCase):
    def agent_dir(self, p: _Provider, cfg: OverseerConfig) -> pathlib.Path:
        """Where the agent process looks: it gets the variable as is and runs in the repository root."""
        value = build_provider_env(p.name, cfg, base_env=self.shell, home_dir=self.home)[p.variable]
        return pathlib.Path(os.path.realpath(self.repo / value))

    def telemetry_dir(self, p: _Provider, cfg: OverseerConfig) -> pathlib.Path:
        return p.resolve(cfg, self.home, build_provider_env(p.name, cfg, base_env=self.shell, home_dir=self.home))

    def check(self, p: _Provider, settings: Dict[str, object], expected: Optional[pathlib.Path] = None) -> None:
        cfg = self.load({p.name: settings})
        self.assertEqual(self.agent_dir(p, cfg), expected or self.personal)
        self.assertEqual(self.telemetry_dir(p, cfg), expected or self.personal)

    def test_absolute_variable_in_extra_env(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                self.check(p, {"extra_env": {p.variable: str(self.personal)}})

    def test_relative_variable_in_extra_env_does_not_depend_on_the_working_directory(self) -> None:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.home)
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                self.check(p, {"extra_env": {p.variable: ".accounts/personal"}}, self.repo / ".accounts" / "personal")

    def test_home_in_extra_env(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                self.check(p, {"extra_env": {"HOME": str(self.personal)}}, self.personal / p.default)

    def test_quota_is_read_from_the_account_of_the_extra_env_home(self) -> None:
        now = time.time()
        for directory, used in ((self.root / "work-claude", 95.0), (self.personal / ".claude", 12.0)):
            directory.mkdir()
            window = {"used_percentage": used, "resets_at": now + 3600}
            usage = {"updated_at": now, "five_hour": window, "seven_day": window}
            (directory / "usage.json").write_text(json.dumps(usage), encoding="utf-8")
        cfg = self.load({"claude": {"extra_env": {"HOME": str(self.personal)}}})
        envs = {"claude": build_provider_env("claude", cfg, base_env=self.shell, home_dir=self.home)}
        quotas = collect_all_quotas(cfg, home_dir=self.home, provider_envs=envs, now=now, agy_runner=lambda _env: (1, ""))
        five_hour = quotas["claude"].five_hour
        self.assertIsNotNone(five_hour)
        self.assertEqual(five_hour.used_pct, 12.0)  # type: ignore[union-attr]

    def test_explicit_setting_wins_over_extra_env_for_the_agent_too(self) -> None:
        for p in PROVIDERS:
            with self.subTest(provider=p.name):
                self.check(p, {p.key: str(self.personal), "extra_env": {p.variable: str(self.root / "other")}})

    def test_tilde_in_extra_env_is_expanded_for_the_agent_too(self) -> None:
        with mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)}):
            for p in PROVIDERS:
                with self.subTest(provider=p.name):
                    self.check(p, {"extra_env": {p.variable: "~/personal"}})

    def test_home_in_extra_env_reaches_the_agent_as_a_directory(self) -> None:
        with mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)}):
            for value, expected in (("~/personal", self.personal), (".accounts", self.repo / ".accounts")):
                with self.subTest(value=value):
                    cfg = self.load({"claude": {"extra_env": {"HOME": value}}})
                    self.assertEqual(build_provider_env("claude", cfg, base_env={}, home_dir=self.home), {
                        "HOME": str(expected),
                        "OVERSEER_REPO_ROOT": str(self.repo),
                        "GIT_TERMINAL_PROMPT": "0",
                    })

    def test_setting_of_one_provider_does_not_replace_the_extra_env_of_another(self) -> None:
        for p, other in (PROVIDERS, PROVIDERS[::-1]):
            with self.subTest(provider=p.name):
                cfg = self.load({
                    p.name: {p.key: str(self.root / "main")},
                    other.name: {"extra_env": {p.variable: str(self.personal)}},
                })
                envs = {n: build_provider_env(n, cfg, base_env=self.shell, home_dir=self.home) for n in (p.name, other.name)}
                self.assertEqual(envs[p.name][p.variable], str(self.root / "main"))
                self.assertEqual(envs[other.name][p.variable], str(self.personal))


if __name__ == "__main__":
    unittest.main()
