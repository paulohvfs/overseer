"""A provider added with `register_provider`, as in the section "Plugging in Custom CLI Agents" of the README.

The custom agent is a script. The PATH begins with fake `claude`, `codex` and `agy`, which only note that they ran.
"""

from __future__ import annotations

import io
import os
import pathlib
import shutil
import tempfile
import unittest
from typing import Dict, List, Optional
from unittest import mock

from overseer.config import OverseerConfig, ProviderSettings
from overseer.orchestrator import Overseer
from overseer.providers import ADAPTER_REGISTRY, ProviderAdapter, register_provider

from tests.helpers import NOW, agy_json, init_repo, write_claude_quota, write_codex_quota

REAL_GIT = shutil.which("git") or "/usr/bin/git"
CUSTOM = "my-agent"


class CustomProviderHarness:
    """A repository, three fake built-in providers and one custom agent. `codex_used_5h` sets the usage of
    codex; claude and antigravity are always at their limit."""

    def __init__(self, testcase: unittest.TestCase, *, codex_used_5h: float) -> None:
        tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.repo = init_repo(self.root)

        self.home = self.root / "home"
        write_claude_quota(self.home, 99.0, 30.0)
        write_codex_quota(self.home, codex_used_5h, 20.0)

        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        for name in ("claude", "codex", "agy"):
            exe = fake_bin / name
            exe.write_text(
                f"#!/bin/sh\necho ran >> '{self.root}/{name}.ran'\nprintf 'fake {name} answer\\n'\n",
                encoding="utf-8",
            )
            exe.chmod(0o755)

        # The CLI of the custom agent: it writes down the environment it got, and answers.
        script = self.root / "my-agent-cli"
        script.write_text(
            f"#!/bin/sh\n/usr/bin/env > '{self.root}/custom.env'\nprintf 'custom agent answer\\n'\n",
            encoding="utf-8",
        )
        script.chmod(0o755)

        class MyAgentAdapter(ProviderAdapter):  # the format of the example in the README
            name = CUSTOM

            def build_command(
                self,
                role: str,
                prompt_path: pathlib.Path,
                out_path: pathlib.Path,
                log_path: pathlib.Path,
                resume_id: Optional[str] = None,
            ) -> List[str]:
                return [str(script), "--prompt-file", str(prompt_path), "--output", str(out_path)]

        register_provider(CUSTOM, MyAgentAdapter)
        testcase.addCleanup(ADAPTER_REGISTRY.pop, CUSTOM, None)

        safe_path = os.pathsep.join([str(fake_bin), str(pathlib.Path(REAL_GIT).parent), "/usr/bin", "/bin"])
        self.base_env: Dict[str, str] = {"PATH": safe_path, "HOME": str(self.home)}
        patcher = mock.patch.dict(os.environ, dict(self.base_env), clear=True)
        patcher.start()
        testcase.addCleanup(patcher.stop)

        self.out = io.StringIO()
        self.ov = Overseer(
            OverseerConfig(repo_root=self.repo),
            out_stream=self.out,
            home_dir=self.home,
            base_env=dict(self.base_env),
            agy_usage_runner=lambda _env: (0, agy_json(99.0, 99.0)),
            now_fn=lambda: NOW,
        )

    def custom_env(self) -> Optional[Dict[str, str]]:
        dump = self.root / "custom.env"
        if not dump.is_file():
            return None
        return dict(line.split("=", 1) for line in dump.read_text(encoding="utf-8").splitlines() if "=" in line)

    def native_ran(self, name: str) -> bool:
        return (self.root / f"{name}.ran").exists()


class TestCustomProvider(unittest.TestCase):
    def test_registered_provider_gets_the_turn_when_natives_are_exhausted(self) -> None:
        h = CustomProviderHarness(self, codex_used_5h=99.0)
        outcome = h.ov.ask("hello there")
        self.assertIsNotNone(
            h.custom_env(),
            f"status={outcome.status} "
            f"pause_reason={outcome.pause_reason!r}",
        )
        self.assertEqual(outcome.provider, CUSTOM)

    def test_switch_accepts_a_registered_provider(self) -> None:
        """Typed at the prompt and during a turn, with codex available."""
        for where in ("repl", "live"):
            with self.subTest(switch_typed_in=where):
                h = CustomProviderHarness(self, codex_used_5h=10.0)
                if where == "repl":
                    feed = iter([f"/switch {CUSTOM}", "hello there", "/exit"])
                    h.ov.run_repl(input_fn=lambda _prompt: next(feed), draw_initial_header=False)
                else:
                    h.ov.handle_live_line(f"/switch {CUSTOM}")
                    h.ov.ask("hello there")
                output = h.out.getvalue()
                self.assertNotIn("usage: /switch", output)
                self.assertIsNotNone(h.custom_env())
                self.assertFalse(h.native_ran("codex"))

    def test_disabled_registered_provider_is_never_called(self) -> None:
        """It counts for a custom provider as for a built-in one: the turn pauses."""
        h = CustomProviderHarness(self, codex_used_5h=99.0)
        h.ov.config.providers[CUSTOM] = ProviderSettings(enabled=False)
        outcome = h.ov.ask("hello there")
        self.assertIsNone(h.custom_env())
        self.assertEqual(outcome.status, "PAUSED")

    def test_custom_agent_process_inherits_the_base_environment(self) -> None:
        h = CustomProviderHarness(self, codex_used_5h=10.0)
        h.ov.ask("hello there", forced_provider=CUSTOM)
        child = h.custom_env()
        self.assertIsNotNone(child)
        self.assertEqual(child.get("HOME"), h.base_env["HOME"], sorted(child))
        self.assertEqual(child.get("PATH"), h.base_env["PATH"], sorted(child))


if __name__ == "__main__":
    unittest.main()
