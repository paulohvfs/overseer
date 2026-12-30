"""The activity panel (LogActivityWatcher) loses no line."""

from __future__ import annotations

import io
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from typing import Callable
from unittest import mock

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter
from overseer.ui import LogActivityWatcher, ThinkingSpinner

from tests.helpers import NOW, agy_json, setup_repo, wait_for


class ScriptAdapter(ProviderAdapter):
    """Runs a short Python script through the real run(), which is what starts the log again."""

    def __init__(self, name: str, repo_root: pathlib.Path, code_fn: Callable[[int, pathlib.Path], str]) -> None:
        super().__init__(repo_root, dict(os.environ))
        self.name = name
        self._code_fn = code_fn
        self.calls = 0

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[override]
        self.calls += 1
        return [sys.executable, "-c", self._code_fn(self.calls, pathlib.Path(out_path))]


class TestActivityWatcher(unittest.TestCase):
    def test_activity_is_shown_after_a_steered_restart_of_the_same_turn(self) -> None:
        """After a `/steer` the turn starts again under the same number, so with the same log file, which
        run() empties."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo, home, env = setup_repo(root)
            out = io.StringIO()

            def code(n: int, outp: pathlib.Path) -> str:
                if n == 1:  # the first attempt: a long log, in the format of codex, and then it hangs until the steer
                    return (
                        "import sys, time\n"
                        "for i in range(40):\n"
                        "    sys.stderr.write('codex\\nFIRST attempt thought number %d padding padding padding\\n' % i)\n"
                        "sys.stderr.write('exec\\nls\\n')\n"  # or the last thought is held back: it could be the answer
                        "sys.stderr.flush()\n"
                        "time.sleep(30)\n"
                    )
                return (  # the attempt after the steer: a short thought, and 1.5 s of work
                    "import sys, time, pathlib\n"
                    "sys.stderr.write('codex\\nSECOND attempt thought after steer\\n')\n"
                    "sys.stderr.flush()\n"
                    "time.sleep(1.5)\n"
                    f"pathlib.Path({str(outp)!r}).write_text('done\\n')\n"
                )

            adapters = {n: ScriptAdapter(n, repo, code) for n in ("claude", "codex", "antigravity")}
            ov = Overseer(
                OverseerConfig(repo_root=repo, auto_commit=False, cross_review=False, run_verify=False),
                out_stream=out,
                home_dir=home,
                base_env=env,
                adapters=adapters,
                agy_usage_runner=lambda _e: (0, agy_json(90.0, 95.0)),
                now_fn=lambda: NOW,
            )
            steered = {"first_seen": False}

            def steerer() -> None:
                steered["first_seen"] = wait_for(lambda: "FIRST attempt thought number 39" in out.getvalue(), 8.0)
                ov.handle_live_line("/steer change approach")

            th = threading.Thread(target=steerer, daemon=True)
            th.start()
            outcome = ov.ask("do the task")
            th.join(timeout=5)
            printed = out.getvalue()
            calls = sum(a.calls for a in adapters.values())

        self.assertTrue(steered["first_seen"])
        self.assertEqual(calls, 2)
        self.assertEqual(outcome.status, "DONE")
        self.assertIn(
            "SECOND attempt thought after steer",
            printed,
        )

    def test_activity_written_just_before_the_provider_exits_is_shown(self) -> None:
        """Written less than one reading interval (0.4 s) before the end."""
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "turn-1-codex-out.md.log"
            out = io.StringIO()
            sp = ThinkingSpinner(out, "codex", "thinking...")
            with sp:
                with LogActivityWatcher(log, "codex", sp, color=False):
                    time.sleep(0.1)  # the first reading, of an empty log, is over
                    log.write_text("codex\nlast thought before exit\n", encoding="utf-8")
                    time.sleep(0.05)  # the provider ends before the next one
            printed = out.getvalue()
        self.assertIn("last thought before exit", printed)

    def test_the_answer_is_not_told_as_something_said_on_the_way(self) -> None:
        """Codex writes its answer to the log like what it says in between."""
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "turn-1-codex-out.md.log"
            out = io.StringIO()
            sp = ThinkingSpinner(out, "codex", "thinking...")
            with sp, LogActivityWatcher(log, "codex", sp, color=False, poll_interval=0.02):
                log.write_text("codex\nI read the plan first.\nexec\n/bin/zsh -lc 'make test' in /x\n succeeded in 9ms:\ncodex\nThe lamp is lit.\nIt goes out at sunrise.\n", encoding="utf-8")
                self.assertTrue(wait_for(lambda: "Running test suite" in out.getvalue()), out.getvalue())
                log.with_suffix("").write_text("The lamp is lit.\nIt goes out at sunrise.\n", encoding="utf-8")
            self.assertEqual(out.getvalue(), "    I read the plan first.\n    · Running test suite\n")

    def test_what_is_said_before_a_long_silence_is_shown(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.object(LogActivityWatcher, "_HOLD_SECONDS", 0.1):
            log = pathlib.Path(td) / "turn-1-codex-out.md.log"
            out = io.StringIO()
            sp = ThinkingSpinner(out, "codex", "thinking...")
            with sp, LogActivityWatcher(log, "codex", sp, color=False, poll_interval=0.02):
                log.write_text("codex\nNow the hard part.\n", encoding="utf-8")
                self.assertTrue(wait_for(lambda: "Now the hard part." in out.getvalue()), out.getvalue())


if __name__ == "__main__":
    unittest.main()
