"""Ctrl+C during `overseer continue` in a terminal: what was typed for the loop must not run later."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
from typing import List, Tuple
from unittest import mock

from overseer import cli
from overseer.orchestrator import Overseer, TurnOutcome


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class TestInterruptedContinue(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(pathlib.Path(td.name).resolve())

    def _continue(self, queued: List[str], *, interrupt: bool) -> Tuple[List[str], str]:
        """Runs `overseer continue` with prompts typed during the loop: (what the REPL finds queued, stdout)."""
        found: List[str] = []

        def loop(ov: Overseer, _goal: str, *, max_steps: int = 10, always: bool = False, stories: bool = False) -> List[TurnOutcome]:
            for prompt in queued:
                ov.enqueue_prompt(prompt)
            if interrupt:
                raise KeyboardInterrupt
            return [TurnOutcome(ok=True, provider="codex", response_text="", status="DONE", control_signal="DONE")]

        def repl(ov: Overseer, **_kwargs: object) -> int:
            found.extend(ov.drain_queued_prompts())
            return 0

        out = _Tty()
        with mock.patch.object(Overseer, "run_autonomous_loop", loop), mock.patch.object(Overseer, "run_repl", repl), \
                mock.patch.object(sys, "stdin", _Tty()), contextlib.redirect_stdout(out):
            cli.main(["continue", "goal"])
        return found, out.getvalue()

    def test_queued_prompts_are_discarded_and_counted(self) -> None:
        found, out = self._continue(["use tabs", "rename the module"], interrupt=True)
        self.assertEqual(found, [])
        self.assertIn("back at the prompt", out)
        self.assertIn("without the 2 prompts that waited", out)

    def test_nothing_is_said_about_an_empty_queue(self) -> None:
        _found, out = self._continue([], interrupt=True)
        self.assertIn("back at the prompt", out)
        self.assertNotIn("that waited", out)

    def test_loop_that_ends_by_itself_keeps_what_was_typed(self) -> None:
        found, _out = self._continue(["use tabs"], interrupt=False)
        self.assertEqual(found, ["use tabs"])


if __name__ == "__main__":
    unittest.main()
