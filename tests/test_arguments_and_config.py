"""What the arguments of the command line mean, and configuration that is refused instead of ignored."""

from __future__ import annotations

import json
import pathlib
import tempfile
import time
import unittest

from overseer.cli import _normalize_argv
from overseer.config import load_config
from overseer.preflight import build_provider_env

from tests.helpers import Sandbox


class TestNormalizeArgv(unittest.TestCase):
    def test_subcommands_flags_and_prompts(self) -> None:
        cases = [
            ([], (["chat"], None)),
            (["quotas"], (["quotas"], None)),
            (["status"], (["status"], None)),
            (["continue", "ship", "it"], (["continue", "ship", "it"], None)),
            (["answer", "theme", "a"], (["answer", "theme", "a"], None)),
            (["hello", "world"], (["chat"], "hello world")),
            (["--json"], (["--json", "chat"], None)),
            (["--json", "status"], (["--json", "status"], None)),
            (["--auto-push", "fix", "it"], (["--auto-push", "chat"], "fix it")),
            (["--no-push", "--no-review", "fix", "it"], (["--no-push", "--no-review", "chat"], "fix it")),
            (["fix", "--no-push", "bug"], (["chat"], "fix --no-push bug")),
            (["--version"], (["--version"], None)),
            (["-V"], (["-V"], None)),
            (["-h"], (["-h"], None)),
            (["--max-steps", "3", "continue"], (["--max-steps", "3", "continue"], None)),
            (["--no-pusH", "continue", "ship it"], (["--no-pusH", "continue", "ship it"], None)),
            (["--auto-push", "--bogus", "x"], (["--auto-push", "--bogus", "x"], None)),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(_normalize_argv(list(argv)), expected)


class TestUnknownFlagsNeverReachAnAgent(unittest.TestCase):
    def test_flags_are_handled_by_argparse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sb = Sandbox(pathlib.Path(td))
            rc, out, _err = sb.run_cli(["--version"])
            self.assertEqual(rc, 0)
            self.assertIn("overseer", out)
            for argv in (["-V"], ["--max-steps", "3", "continue"], ["--no-pusH", "continue", "ship it"], ["--bogus"], ["--auto-push", "--bogus", "do", "x"]):
                with self.subTest(argv=argv):
                    rc, _out, err = sb.run_cli(argv)
                    self.assertEqual(rc, 2, err[-200:])
            self.assertEqual(sb.agent_runs(), [])


class TestConfigFailsClosed(unittest.TestCase):
    def test_invalid_file_and_wrong_scalar_types_exit_2(self) -> None:
        cases = [
            '{"verify_command": "make test",}',
            '{"auto_push": "false"}',
            '{"auto_commit": "no"}',
            '{"cross_review": 0}',
            '{"run_verify": null}',
            '{"providers": {"antigravity": {"enabled": "false"}}}',
            '{"five_hour_limit_pct": "80"}',
            '{"weekly_limit_pct": -1}',
            '{"provider_timeout_seconds": "soon"}',
            '{"provider_timeout_seconds": 0}',
            '{"provider_timeout_seconds": true}',
            '{"max_consecutive_failures": 0}',
            '{"decisions_port": "4789"}',
            "[]",
            "null",
            "",
            "\ufeff{}",
        ]
        with tempfile.TemporaryDirectory() as td:
            sb = Sandbox(pathlib.Path(td))
            for text in cases:
                with self.subTest(text=text):
                    sb.write_config(text)
                    for argv in (["status"], ["doctor"], ["continue"], ["do", "something"]):
                        rc, _out, err = sb.run_cli(argv)
                        self.assertEqual(rc, 2, f"{argv}: {rc!r}")
                        self.assertIn("invalid configuration", err)
            self.assertEqual(sb.agent_runs(), [])

    def test_repo_account_dirs_win_over_the_environment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / "overseer.json").write_text(
                json.dumps({"providers": {"claude": {"config_dir": "/tmp/g5-personal"}, "codex": {"home_dir": "/tmp/g5-codex-personal"}}}), encoding="utf-8"
            )
            shell = {"CLAUDE_CONFIG_DIR": "/tmp/g5-work", "CODEX_HOME": "/tmp/g5-codex-work", "PATH": "/nonexistent"}
            for provider in ("claude", "codex", "antigravity"):
                env = build_provider_env(provider, load_config(repo), base_env=shell)
                self.assertEqual(pathlib.Path(env["CLAUDE_CONFIG_DIR"]).name, "g5-personal")
                self.assertEqual(pathlib.Path(env["CODEX_HOME"]).name, "g5-codex-personal")
            (repo / "overseer.json").write_text("{}", encoding="utf-8")
            env = build_provider_env("claude", load_config(repo), base_env=shell)
            self.assertEqual(pathlib.Path(env["CLAUDE_CONFIG_DIR"]).name, "g5-work")

    def test_configured_cooldown_is_the_one_applied(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sb = Sandbox(pathlib.Path(td), bins=("claude",))
            limited = sb.bin / "codex"
            limited.write_text("#!/bin/sh\necho 'Error: 429 rate limit exceeded' >&2\nexit 1\n", encoding="utf-8")
            limited.chmod(0o755)
            sb.write_config({"rate_limit_cooldown_seconds": 60})
            started = time.time()
            rc, _out, err = sb.run_cli(["say", "hi"])
            self.assertEqual(rc, 0, err[-300:])
            rc, out, _err = sb.run_cli(["--json", "status"])
            cooldowns = json.loads(out)["cooldowns"]
            self.assertIn("codex", cooldowns)
            self.assertLess(cooldowns["codex"] - started, 120)
            self.assertGreater(cooldowns["codex"] - started, 30)


class TestContinueExitCode(unittest.TestCase):
    def test_failed_verify_gate_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sb = Sandbox(pathlib.Path(td))
            sb.write_config({"verify_command": "exit 1"})
            sb.reply("codex", "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n", touch=True)
            rc, out, _err = sb.run_cli(["--no-review", "continue", "--max-steps", "2"])
            self.assertIn("The checks failed: exit 1", out)
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
