"""overseer.json: helpful errors, paths confined to the repository, and what stays accepted."""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

from overseer import cli
from overseer.config import CONFIG_FILENAMES, ConfigError, OverseerConfig, ProviderSettings, as_told, load_config, told_of
from overseer.providers import ADAPTER_REGISTRY, ClaudeAdapter

from tests.helpers import git


class _ConfigCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()

    def load(self, data: object) -> OverseerConfig:
        text = data if isinstance(data, str) else json.dumps(data)
        (self.repo / "overseer.json").write_text(text, encoding="utf-8")
        return load_config(self.repo)

    def error(self, data: object) -> str:
        with self.assertRaises(ConfigError) as ctx:
            self.load(data)
        return str(ctx.exception)

    def enter(self, directory: pathlib.Path) -> None:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory)


class TestUnknownNames(_ConfigCase):
    def test_similar_key_is_suggested(self) -> None:
        self.assertIn("did you mean `verify_command`?", self.error({"verify_cmd": "make test"}))

    def test_every_unknown_key_is_named_at_once(self) -> None:
        message = self.error({"verify_cmd": "make test", "auto_psuh": False})
        self.assertIn("`verify_cmd`", message)
        self.assertIn("`auto_psuh`", message)

    def test_similar_key_inside_a_provider_is_suggested(self) -> None:
        message = self.error({"providers": {"claude": {"enabeld": False}}})
        self.assertIn("`providers.claude`", message)
        self.assertIn("did you mean `enabled`?", message)

    def test_provider_without_a_similar_name_lists_the_valid_ones(self) -> None:
        self.assertIn("antigravity, claude, codex", self.error({"providers": {"xyz": {"enabled": False}}}))

    def test_registered_custom_provider_is_accepted(self) -> None:
        with mock.patch.dict(ADAPTER_REGISTRY, {"my-agent": ClaudeAdapter}):
            self.assertFalse(self.load({"providers": {"my-agent": {"enabled": False}}}).providers["my-agent"].enabled)

    def test_misspelled_role_in_agent_files_is_rejected(self) -> None:
        self.assertIn("did you mean `review`?", self.error({"agent_files": {"reviw": "roles/review.md"}}))

    def test_repo_root_is_not_a_setting(self) -> None:
        self.assertIn("`repo_root`", self.error({"repo_root": "/tmp"}))


class TestEverySettingIsAccepted(_ConfigCase):
    def test_each_field_can_be_set_from_the_file(self) -> None:
        common = {"enabled": False, "binary": "agent-x", "extra_env": {"A": "1"}}
        providers = {"claude": {**common, "config_dir": "~/c"}, "codex": {**common, "home_dir": "~/h"}}
        data = {
            "project_name": "Acme",
            "state_file": "docs/state.md",
            "verify_command": "make test",
            "default_branch": "trunk",
            "auto_commit": False,
            "auto_push": True,
            "run_verify": False,
            "cross_review": False,
            "five_hour_limit_pct": 70.0,
            "weekly_limit_pct": 60.0,
            "provider_timeout_seconds": 11,
            "review_timeout_seconds": 10,
            "verify_timeout_seconds": 12,
            "rate_limit_cooldown_seconds": 13.0,
            "max_consecutive_failures": 4,
            "forbidden_email_markers": ["corp.example"],
            "secrets_allowed_in": ["tests/keys", "*.pem"],
            "decisions_dir": "docs/decisions",
            "decisions_port": 65535,
            "agent_files": {"review": "roles/review.md"},
            "providers": providers,
        }
        fields = {f.name for f in dataclasses.fields(OverseerConfig)} - {"repo_root"}
        self.assertEqual(set(data), fields, "a new setting must be added to this test")
        self.assertEqual({k for p in providers.values() for k in p}, {f.name for f in dataclasses.fields(ProviderSettings)})
        cfg = self.load(data)
        for key in fields - {"providers", "forbidden_email_markers", "secrets_allowed_in"}:
            with self.subTest(key=key):
                self.assertEqual(getattr(cfg, key), data[key])
        self.assertEqual((cfg.forbidden_email_markers, cfg.secrets_allowed_in), (("corp.example",), ("tests/keys", "*.pem")))
        self.assertEqual(as_told(cfg.repo_root, json.loads(json.dumps(told_of(cfg)))), cfg)
        self.assertEqual(dataclasses.asdict(cfg.providers["claude"]), {**providers["claude"], "home_dir": ""})
        self.assertEqual(dataclasses.asdict(cfg.providers["codex"]), {**providers["codex"], "config_dir": ""})

    def test_shipped_example_is_valid(self) -> None:
        example = pathlib.Path(__file__).resolve().parents[1] / "examples" / "overseer.json"
        self.assertEqual(self.load(example.read_text(encoding="utf-8")).verify_command, "pytest")


class TestTheFileItself(_ConfigCase):
    def test_file_that_is_there_and_cannot_be_read_is_not_taken_for_absent(self) -> None:
        for name in CONFIG_FILENAMES:
            path = self.repo / name
            with self.subTest(name=name, what="dangling link"):
                path.symlink_to(self.root / "not-mounted.json")
                with self.assertRaisesRegex(ConfigError, re.escape(str(path))):
                    load_config(self.repo)
                path.unlink()
            with self.subTest(name=name, what="directory"):
                path.mkdir()
                with self.assertRaisesRegex(ConfigError, re.escape(str(path))):
                    load_config(self.repo)
                path.rmdir()

    def test_link_to_a_valid_file_is_followed(self) -> None:
        (self.root / "shared.json").write_text('{"verify_command": "make"}', encoding="utf-8")
        (self.repo / "overseer.json").symlink_to(self.root / "shared.json")
        self.assertEqual(load_config(self.repo).verify_command, "make")

    def test_two_configuration_files_are_not_resolved_in_silence(self) -> None:
        (self.repo / ".overseer.json").write_text('{"verify_command": "make"}', encoding="utf-8")
        self.assertEqual(load_config(self.repo).verify_command, "make")
        message = self.error({})
        for name in CONFIG_FILENAMES:
            self.assertIn(str(self.repo / name), message)

    def test_repeated_key_is_named(self) -> None:
        for text, key in (
            ('{"providers": {"claude": {"config_dir": "/work"}}, "providers": {"codex": {"enabled": false}}}', "providers"),
            ('{"providers": {"claude": {"config_dir": "/work", "enabled": true, "config_dir": ""}}}', "config_dir"),
        ):
            with self.subTest(key=key):
                message = self.error(text)
                self.assertIn(f"`{key}`", message)
                self.assertIn(str(self.repo / "overseer.json"), message)

    def test_same_key_in_different_objects_is_no_repetition(self) -> None:
        providers = self.load({"providers": {"claude": {"enabled": False}, "codex": {"enabled": False}}}).providers
        self.assertEqual((providers["claude"].enabled, providers["codex"].enabled), (False, False))


class TestValues(_ConfigCase):
    def test_number_too_large_for_a_float_is_rejected(self) -> None:
        self.assertIn("`weekly_limit_pct`", self.error('{"weekly_limit_pct": 1%s}' % ("0" * 400)))

    def test_text_with_a_null_character_is_rejected(self) -> None:
        for data in ({"verify_command": "a\0b"}, {"state_file": "a\0b"}, {"providers": {"claude": {"config_dir": "a\0b"}}}):
            with self.subTest(data=data):
                self.error(data)

    def test_extra_env_cannot_set_overseer_variables(self) -> None:
        for name in ("OVERSEER_CODEX_SANDBOX", "overseer_claude_model"):
            with self.subTest(name=name):
                self.assertIn(name, self.error({"providers": {"codex": {"extra_env": {name: "x"}}}}))

    def test_extra_env_that_no_process_could_receive_is_rejected(self) -> None:
        for env in ({"": "x"}, {"A=B": "x"}, {"A": "x\0"}, {"A": None}, {"A": 1}):
            with self.subTest(env=env):
                self.error({"providers": {"codex": {"extra_env": env}}})


class TestPaths(_ConfigCase):
    def test_absolute_path_inside_the_repository_is_accepted(self) -> None:
        inside = str(self.repo / "docs" / "state.md")
        self.assertEqual(self.load({"state_file": inside}).state_file, inside)

    def test_parent_reference_that_stays_inside_is_accepted(self) -> None:
        self.assertEqual(self.load({"decisions_dir": "docs/../decisions"}).decisions_dir, "docs/../decisions")

    def test_sibling_directory_with_the_same_prefix_is_outside(self) -> None:
        (self.root / "repo-other").mkdir()
        self.assertIn("`state_file`", self.error({"state_file": "../repo-other/state.md"}))

    @unittest.skipIf(sys.platform == "win32", "symlinks need privileges on Windows")
    def test_symlink_to_the_outside_is_rejected(self) -> None:
        (self.root / "outside").mkdir()
        (self.repo / "link").symlink_to(self.root / "outside")
        for data in ({"decisions_dir": "link"}, {"state_file": "link/state.md"}, {"agent_files": {"chat": "link/chat.md"}}):
            with self.subTest(data=data):
                self.assertIn("inside the repository", self.error(data))

    def test_relative_account_dirs_belong_to_the_repository_not_the_working_directory(self) -> None:
        cfg = self.load({"providers": {"claude": {"config_dir": ".accounts/claude"}, "codex": {"home_dir": "../codex-home"}}})
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.enter(elsewhere)
        self.assertEqual(cfg.claude_config_dir(env={}), self.repo / ".accounts" / "claude")
        self.assertEqual(cfg.codex_home_dir(env={}), self.root / "codex-home")

    def test_account_dir_expands_the_home_directory(self) -> None:
        cfg = self.load({"providers": {"claude": {"config_dir": "~/personal"}}})
        with mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)}):
            self.assertEqual(cfg.claude_config_dir(env={}), self.root / "personal")


@unittest.skipIf(sys.platform == "win32", "uses shell scripts as fake executables")
class TestRepoRootLookup(_ConfigCase):
    def _git(self, directory: pathlib.Path, body: str) -> None:
        directory.mkdir(parents=True)
        (directory / "git").write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (directory / "git").chmod(0o755)

    def test_git_shipped_by_the_repository_is_not_executed(self) -> None:
        git(self.repo, "init", "-q")
        marker = self.root / "executed"
        self._git(self.repo / "tools", f"touch '{marker}'")
        self._git(self.root / "bin", f"echo '{self.repo}'")
        sub = self.repo / "src"
        sub.mkdir()
        self.enter(sub)
        for entry in ("../tools", str(self.repo / "tools")):
            with self.subTest(entry=entry), mock.patch.dict(os.environ, {"PATH": os.pathsep.join((entry, str(self.root / "bin")))}):
                self.assertEqual(cli._find_repo_root(), self.repo)
                self.assertFalse(marker.exists(), "the repository's own git was executed")

    def test_without_git_the_working_directory_is_the_root(self) -> None:
        self.enter(self.repo)
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "missing")}):
            self.assertEqual(cli._find_repo_root(), self.repo)


if __name__ == "__main__":
    unittest.main()
