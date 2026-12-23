"""A provider that is installed and has no usage data (status `no_data`)."""

from __future__ import annotations

import io
import json
import pathlib
import tempfile
import unittest
from typing import Dict, List, Sequence, Tuple

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer

from tests.helpers import NOW, RecordingAdapter, init_repo, write_codex_quota


def _fake_bin(root: pathlib.Path, names: Sequence[str]) -> pathlib.Path:
    fake_bin = root / "bin"
    fake_bin.mkdir()
    for name in names:
        exe = fake_bin / name
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
    return fake_bin


def _codex_telemetry(home: pathlib.Path, used_5h: float = 10.0, used_wk: float = 20.0) -> None:
    write_codex_quota(home, used_5h, used_wk)


class Harness:
    """A repository and an Overseer with fake adapters. `installed` are the CLIs on the PATH."""

    def __init__(self, root: pathlib.Path, installed: Sequence[str], *, codex_telemetry: bool = False) -> None:
        self.repo = init_repo(root)
        self.home = root / "home"
        self.home.mkdir()
        if codex_telemetry:
            _codex_telemetry(self.home)
        env: Dict[str, str] = {"PATH": str(_fake_bin(root, installed))}
        self.calls: List[Tuple[str, str]] = []
        self.out = io.StringIO()
        adapters = {n: RecordingAdapter(n, self.repo, self.calls) for n in ("claude", "codex", "antigravity")}
        self.ov = Overseer(
            OverseerConfig(repo_root=self.repo),
            out_stream=self.out,
            home_dir=self.home,
            base_env=env,
            adapters=adapters,
            agy_usage_runner=lambda _env: (1, ""),  # a fake `agy usage`, without data
            now_fn=lambda: NOW,
        )

    def providers_called(self) -> List[str]:
        return [name for name, _role in self.calls]


class TestProviderWithoutTelemetry(unittest.TestCase):
    def test_only_installed_provider_without_telemetry_gets_the_turn(self) -> None:
        """claude without usage.json, or codex that never ran."""
        for binary, provider in (("claude", "claude"), ("codex", "codex")):
            with self.subTest(installed=binary), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), installed=(binary,))
                self.assertTrue(h.ov.preflight().ok)
                outcome = h.ov.ask("hello there")
                self.assertEqual(
                    h.providers_called(),
                    [provider],
                    f"status={outcome.status} "
                    f"pause_reason={outcome.pause_reason!r}",
                )

    def test_pinned_provider_without_telemetry_gets_the_turn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), installed=("claude",))
            h.ov.handle_live_line("/switch claude")
            outcome = h.ov.ask("hello there")
            self.assertEqual(
                h.providers_called(),
                ["claude"],
                f"status={outcome.status} "
                f"pause_reason={outcome.pause_reason!r}",
            )

    def test_pin_is_never_replaced_in_silence(self) -> None:
        """The turn goes to claude, or the output says that the pinned provider was passed over."""
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), installed=("claude", "codex"), codex_telemetry=True)
            h.ov.handle_live_line("/switch claude")
            mark = len(h.out.getvalue())
            h.ov.ask("hello there")
            emitted = h.out.getvalue()[mark:]
            called = h.providers_called()
            self.assertTrue(
                called == ["claude"] or "claude" in emitted.lower(),
                f"called={called}, output={emitted!r}",
            )

    def test_pin_over_its_limit_is_not_replaced_in_silence(self) -> None:
        """claude is over its 5h limit."""
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), installed=("claude", "codex"), codex_telemetry=True)
            (h.home / ".claude").mkdir()
            usage = {
                "updated_at": NOW,
                "five_hour": {"used_percentage": 99.0, "resets_at": NOW + 3600},
                "seven_day": {"used_percentage": 30.0, "resets_at": NOW + 86400},
            }
            (h.home / ".claude" / "usage.json").write_text(json.dumps(usage), encoding="utf-8")
            h.ov.handle_live_line("/switch claude")
            mark = len(h.out.getvalue())
            h.ov.ask("hello there")
            self.assertEqual(h.providers_called(), ["codex"])
            self.assertIn("claude", h.out.getvalue()[mark:].lower())

    def test_refusal_for_missing_telemetry_names_the_cause(self) -> None:
        """Not the message about quota limits. The provider may be used as well."""
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), installed=("claude",))
            outcome = h.ov.ask("hello there")
            if h.providers_called():
                return  # the provider was used: there is nothing to explain
            reason = outcome.pause_reason.lower()
            self.assertNotIn("within quota limits", reason)
            self.assertRegex(
                reason,
                r"telemetry|usage\.json|data|unknown",
            )


if __name__ == "__main__":
    unittest.main()
