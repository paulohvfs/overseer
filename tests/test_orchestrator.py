"""Unit tests for Overseer failover, cross-review loop, live steering, and Ctrl+C handling."""

from __future__ import annotations

import io
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Callable, Optional

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter, ProviderResult, classify_output, register_provider


class FakeAdapter(ProviderAdapter):
    def __init__(
        self,
        name: str,
        repo_root: pathlib.Path,
        handler: Callable[[str, pathlib.Path, pathlib.Path, Optional[str]], ProviderResult],
    ) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._handler = handler

    def run(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        return self._handler(role, prompt_path, out_path, resume_id)


def _setup_repo(root: pathlib.Path, *, claude_5h: float = 95.0, codex_5h: float = 15.0) -> tuple[pathlib.Path, pathlib.Path, dict]:
    repo = root / "repo"
    home = root / "home"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    now = 1_800_000_000.0
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "usage.json").write_text(
        json.dumps(
            {
                "updated_at": now,
                "five_hour": {"used_percentage": claude_5h, "resets_at": now + 3600},
                "seven_day": {"used_percentage": 30.0, "resets_at": now + 86400 * 4},
            }
        ),
        encoding="utf-8",
    )
    sess = home / ".codex" / "sessions"
    sess.mkdir(parents=True)
    (sess / "s.jsonl").write_text(
        json.dumps(
            {
                "payload": {
                    "rate_limits": {
                        "primary": {"used_percent": codex_5h, "resets_at": now + 3600},
                        "secondary": {"used_percent": 20.0, "resets_at": now + 86400 * 4},
                    }
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    fake_bin = root / "bin"
    fake_bin.mkdir()
    for name in ("claude", "codex", "agy"):
        p = fake_bin / name
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    return repo, home, {"PATH": str(fake_bin)}


def _agy_json(u5: float, uwk: float) -> str:
    return json.dumps(
        {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini",
                            "buckets": [
                                {"window": "5h", "remaining_fraction": (100.0 - u5) / 100.0},
                                {"window": "weekly", "remaining_fraction": (100.0 - uwk) / 100.0},
                            ],
                        }
                    ]
                }
            }
        }
    )


class TestOrchestrator(unittest.TestCase):
    def test_failover_saves_recovery_patch_and_continues_on_next_provider(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = _setup_repo(root)

            def codex_fail(role: str, _prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                (repo / "wip.txt").write_text("partial work\n", encoding="utf-8")
                out.write_text("429 Too Many Requests: usage limit reached\n", encoding="utf-8")
                return classify_output(
                    provider="codex",
                    role=role,
                    exit_code=1,
                    out_text=out.read_text(encoding="utf-8"),
                    log_text="",
                    out_path=out,
                    log_path=pathlib.Path(f"{out}.log"),
                )

            def agy_ok(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                self.assertIn("Automatic provider handover", prompt.read_text(encoding="utf-8"))
                out.write_text("Finished seamlessly.\n", encoding="utf-8")
                return ProviderResult("antigravity", role, "DONE", 0, out, pathlib.Path(f"{out}.log"))

            adapters = {
                "claude": FakeAdapter("claude", repo, agy_ok),
                "codex": FakeAdapter("codex", repo, codex_fail),
                "antigravity": FakeAdapter("antigravity", repo, agy_ok),
            }
            ov = Overseer(
                OverseerConfig(repo_root=repo),
                out_stream=io.StringIO(),
                home_dir=home,
                base_env=env,
                adapters=adapters,
                agy_usage_runner=lambda _e: (0, _agy_json(10.0, 75.0)),
                now_fn=lambda: 1_800_000_000.0,
            )
            outcome = ov.ask("Finish wip.txt")
            self.assertTrue(outcome.ok)
            self.assertEqual(outcome.provider, "antigravity")
            self.assertEqual(outcome.switched_from, "codex")
            self.assertIsNotNone(outcome.recovery_patch)
            self.assertTrue(outcome.recovery_patch.is_file())

    def test_autonomous_loop_runs_cross_review_and_auto_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = _setup_repo(root)
            counts = {"impl": 0, "rev": 0}

            def impl_cb(role: str, _prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                counts["impl"] += 1
                (repo / "feature.txt").write_text(f"v{counts['impl']}\n", encoding="utf-8")
                out.write_text("DONE\nSuggested commit: feat: add feature\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
                return ProviderResult("codex", role, "DONE", 0, out, pathlib.Path(f"{out}.log"))

            def rev_cb(role: str, _prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                counts["rev"] += 1
                if counts["rev"] == 1:
                    out.write_text("Spec ❌ | Rejected\n- Important: add edge case\n", encoding="utf-8")
                else:
                    out.write_text("Spec ✅ | Approved\n", encoding="utf-8")
                return ProviderResult("antigravity", role, "DONE", 0, out, pathlib.Path(f"{out}.log"))

            adapters = {
                "claude": FakeAdapter("claude", repo, rev_cb),
                "codex": FakeAdapter("codex", repo, impl_cb),
                "antigravity": FakeAdapter("antigravity", repo, rev_cb),
            }
            ov = Overseer(
                OverseerConfig(repo_root=repo, verify_command="true"),
                out_stream=io.StringIO(),
                home_dir=home,
                base_env=env,
                adapters=adapters,
                agy_usage_runner=lambda _e: (0, _agy_json(10.0, 75.0)),
                now_fn=lambda: 1_800_000_000.0,
            )
            ov.run_autonomous_loop("Build feature", max_steps=3)
            self.assertEqual(counts["impl"], 2)
            self.assertEqual(counts["rev"], 2)

    def test_live_steering_queue_and_ctrl_c_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = _setup_repo(root)
            seen = []
            holder = {}

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                seen.append(prompt.read_text(encoding="utf-8"))
                if len(seen) == 1:
                    raise KeyboardInterrupt()
                if len(seen) == 2:
                    holder["ov"].handle_live_line("queued follow-up prompt")
                out.write_text(f"Reply {len(seen)}\n", encoding="utf-8")
                return ProviderResult("codex", role, "DONE", 0, out, pathlib.Path(f"{out}.log"))

            adapters = {k: FakeAdapter(k, repo, handler) for k in ("claude", "codex", "antigravity")}
            buf = io.StringIO()
            ov = Overseer(
                OverseerConfig(repo_root=repo),
                out_stream=buf,
                home_dir=home,
                base_env=env,
                adapters=adapters,
                agy_usage_runner=lambda _e: (0, _agy_json(10.0, 75.0)),
                now_fn=lambda: 1_800_000_000.0,
            )
            holder["ov"] = ov
            inputs = iter(["first turn", "second turn", "/exit"])
            rc = ov.run_repl(input_fn=lambda _p: next(inputs), draw_initial_header=False)
            self.assertEqual(rc, 0)
            self.assertEqual(len(seen), 3)
            self.assertIn("interrupted — back at prompt", buf.getvalue())
            self.assertIn("queued follow-up prompt", seen[2])

    def test_live_mid_turn_steer_cancels_and_pivots_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = _setup_repo(root)
            seen_prompts: list[str] = []
            holder: dict[str, Overseer] = {}

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                seen_prompts.append(prompt.read_text(encoding="utf-8"))
                if len(seen_prompts) == 1:
                    (repo / "partial.txt").write_text("wip\n", encoding="utf-8")
                    holder["ov"].handle_live_line("!switch to sqlite instead of json")
                    return ProviderResult("codex", role, "STEERED", -15, out, pathlib.Path(f"{out}.log"), reason="interrupted by live user steer")
                out.write_text("Switched to SQLite immediately.\n", encoding="utf-8")
                return ProviderResult("codex", role, "DONE", 0, out, pathlib.Path(f"{out}.log"))

            adapters = {k: FakeAdapter(k, repo, handler) for k in ("claude", "codex", "antigravity")}
            buf = io.StringIO()
            ov = Overseer(
                OverseerConfig(repo_root=repo),
                out_stream=buf,
                home_dir=home,
                base_env=env,
                adapters=adapters,
                agy_usage_runner=lambda _e: (0, _agy_json(10.0, 75.0)),
                now_fn=lambda: 1_800_000_000.0,
            )
            holder["ov"] = ov
            outcome = ov.ask("Build storage layer")
            self.assertTrue(outcome.ok)
            self.assertEqual(len(seen_prompts), 2)
            self.assertIn("Live mid-turn steer", seen_prompts[1])
            self.assertIn("switch to sqlite instead of json", seen_prompts[1])
            self.assertIn("restarting turn with live steer instruction", buf.getvalue())

    def test_live_stop_cancels_active_turn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = _setup_repo(root)
            holder: dict[str, Overseer] = {}

            def handler(role: str, _prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                holder["ov"].handle_live_line("/stop")
                return ProviderResult("codex", role, "STEERED", -15, out, pathlib.Path(f"{out}.log"), reason="interrupted by live user steer")

            adapters = {k: FakeAdapter(k, repo, handler) for k in ("claude", "codex", "antigravity")}
            ov = Overseer(
                OverseerConfig(repo_root=repo),
                out_stream=io.StringIO(),
                home_dir=home,
                base_env=env,
                adapters=adapters,
                agy_usage_runner=lambda _e: (0, _agy_json(10.0, 75.0)),
                now_fn=lambda: 1_800_000_000.0,
            )
            holder["ov"] = ov
            outcome = ov.ask("Long task")
            self.assertTrue(outcome.ok)
            self.assertEqual(outcome.status, "PAUSED")
            self.assertIn("stopped", outcome.pause_reason)

    def test_provider_adapter_run_cancels_subprocess_on_steer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = root / "prompt.md"
            out = root / "out.md"
            prompt.write_text("hi\n", encoding="utf-8")

            class SleepAdapter(ProviderAdapter):
                name = "sleeper"

                def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
                    return [sys.executable, "-c", "import time; time.sleep(10)"]

            cancel_ev = threading.Event()

            def trigger() -> None:
                time.sleep(0.25)
                cancel_ev.set()

            t = threading.Thread(target=trigger, daemon=True)
            t.start()
            t0 = time.monotonic()
            res = SleepAdapter(root, {}).run("chat", prompt, out, timeout=15, cancel_event=cancel_ev)
            elapsed = time.monotonic() - t0
            self.assertEqual(res.status, "STEERED")
            self.assertLess(elapsed, 3.0)

    def test_custom_provider_registration(self) -> None:
        class DummyAdapter(ProviderAdapter):
            name = "dummy"

            def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
                return ["echo", "ok"]

        register_provider("dummy", DummyAdapter)
        from overseer.providers import ADAPTER_REGISTRY

        self.assertIs(ADAPTER_REGISTRY["dummy"], DummyAdapter)
        del ADAPTER_REGISTRY["dummy"]


if __name__ == "__main__":
    unittest.main()
