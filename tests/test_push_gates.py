"""What stops a push: a verify command that could not run, a /stop, and a directory without git."""

from __future__ import annotations

import io
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from typing import List, Optional, Tuple

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderResult

from tests.helpers import (
    FakeAdapter,
    Harness,
    NOW,
    REVIEW_ROLES,
    agy_json,
    implement_then_approve,
    reply,
    reply_approved,
    reply_implemented,
    reply_rejected,
    setup_repo,
)


# behaviour(harness, provider, role, prompt_text, out_path) -> ProviderResult


class TestVerifyPlaceholderGate(unittest.TestCase):

    def test_unresolved_placeholder_with_review_off_does_not_push(self) -> None:
        """With --no-review, and a {plan} that was not found in the repository."""
        for command in ("false {plan}", "exit 1 # {task}"):
            with self.subTest(verify_command=command), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), implement_then_approve, verify_command=command, cross_review=False)
                main_before = h.origin_ref()
                h.run()
                self.assertEqual(
                    h.origin_ref(),
                    main_before,
                    h.notices(),
                )

    def test_unresolved_placeholder_with_review_on_does_not_push(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = Harness(pathlib.Path(td), implement_then_approve, verify_command="false {plan}")
            main_before = h.origin_ref()
            h.run()
            self.assertEqual(
                h.origin_ref(),
                main_before,
                h.notices(),
            )


class TestStopAfterCommit(unittest.TestCase):

    def _run_with_stop_during_verify(self, td: str, **config: object) -> Tuple[Harness, str]:
        root = pathlib.Path(td)
        started, release = root / "verify_started", root / "verify_release"
        # The verify says that it began, waits to be let go (5 s at most) and passes.
        command = (
            f'touch "{started}"; i=0; '
            f'while [ ! -f "{release}" ] && [ $i -lt 100 ]; do sleep 0.05; i=$((i+1)); done; exit 0'
        )
        h = Harness(root, implement_then_approve, verify_command=command, **config)
        main_before = h.origin_ref()

        def user_types_stop() -> None:
            deadline = time.monotonic() + 30.0  # a busy computer takes a while to begin it
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            h.ov.handle_live_line("/stop")
            release.write_text("go", encoding="utf-8")

        typist = threading.Thread(target=user_types_stop)
        typist.start()
        try:
            h.run(max_steps=2)
        finally:
            release.write_text("go", encoding="utf-8")
            typist.join(timeout=10)
        self.assertTrue(started.exists())
        self.assertIn("/stop", h.notices())
        return h, main_before

    def test_stop_during_verify_starts_no_review_and_pushes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h, main_before = self._run_with_stop_during_verify(td)
            self.assertEqual(h.review_calls(), [], h.notices())
            self.assertEqual(h.origin_ref(), main_before, h.notices())

    def test_stop_during_verify_with_review_off_pushes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h, main_before = self._run_with_stop_during_verify(td, cross_review=False)
            self.assertEqual(h.origin_ref(), main_before, h.notices())

    def test_stop_during_fix_turn_that_still_completes_ends_the_step(self) -> None:
        """The agent ends by itself at the same moment."""
        with tempfile.TemporaryDirectory() as td:
            turns = {"review": 0, "implement": 0}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    turns["review"] += 1
                    return reply_rejected(provider, role, out) if turns["review"] == 1 else reply_approved(provider, role, out)
                turns["implement"] += 1
                if turns["implement"] == 2:  # the fix turn
                    h.ov.handle_live_line("/stop")
                return reply_implemented(h, provider, role, out)

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            main_before = h.origin_ref()
            h.run(max_steps=2)
            self.assertEqual(turns["implement"], 2)
            self.assertEqual(len(h.review_calls()), 1, h.notices())
            self.assertEqual(h.origin_ref(), main_before, h.notices())


class TestOutsideGitRepository(unittest.TestCase):

    def test_loop_outside_git_does_not_run_agents_silently_without_verify(self) -> None:
        """The loop refuses the step, or it runs the verify command."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = setup_repo(root, claude_5h=95.0, codex_5h=15.0)
            shutil.rmtree(repo / ".git")
            inside = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, check=False
            )
            if inside.returncode == 0:
                self.skipTest("the temporary directory is inside another git repository")
            marker = root / "verify_ran"
            calls: List[Tuple[str, str]] = []

            def make(name: str) -> FakeAdapter:
                def handler(role: str, _prompt: pathlib.Path, out: pathlib.Path, _resume: Optional[str]) -> ProviderResult:
                    calls.append((name, role))
                    if role in REVIEW_ROLES:
                        return reply_approved(name, role, out)
                    (repo / "feature.txt").write_text("v1\n", encoding="utf-8")
                    return reply(name, role, out, "Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n")

                return FakeAdapter(name, repo, handler)

            out = io.StringIO()
            ov = Overseer(
                OverseerConfig(repo_root=repo, verify_command=f'touch "{marker}"; exit 1'),
                out_stream=out,
                home_dir=home,
                base_env=env,
                adapters={n: make(n) for n in ("claude", "codex", "antigravity")},
                agy_usage_runner=lambda _e: (0, agy_json(10.0, 75.0)),
                now_fn=lambda: NOW,
            )
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertTrue(
                (not calls) or marker.exists(),
                "the agent ran outside a git repository, and the verify command did not.\n"
                f"turns: {calls}\n" + out.getvalue(),
            )


if __name__ == "__main__":
    unittest.main()
