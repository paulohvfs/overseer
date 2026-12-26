"""After a fix that was approved, the loop goes on or ends as the implementer said before it."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import List, Optional

from overseer.providers import ProviderResult

from tests.helpers import FakeAdapter, make_overseer, result


def _documents_protocol(prompt_text: str) -> bool:
    """Whether the prompt explains the OVERSEER_NEXT protocol, and does not only quote it from the
    conversation. No answer of these agents has PAUSE_FOR_USER, so only a prompt that asks for the control
    line does."""
    return "PAUSE_FOR_USER" in prompt_text


class LoopWithFixTurn:
    """codex implements, one file per call, and antigravity reviews. The implementer is obedient: it ends with
    an `OVERSEER_NEXT:` line only when its prompt asks for one."""

    def __init__(self, root: pathlib.Path, *, intent: str, reject_first_review: bool, **config: object) -> None:
        self.calls: List[str] = []
        self.reviews = 0
        self.impl = 0

        def implement(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            self.impl += 1
            self.calls.append(f"codex:{role}")
            (root / "repo" / "feature.txt").write_text(f"v{self.impl}\n", encoding="utf-8")
            text = f"Did unit {self.impl}.\nSuggested commit: feat: unit {self.impl}\n"
            if _documents_protocol(prompt.read_text(encoding="utf-8")):
                text += f"OVERSEER_NEXT: {intent}\n"
            out.write_text(text, encoding="utf-8")
            return result("codex", role, out)

        def review(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            self.reviews += 1
            self.calls.append(f"antigravity:{role}")
            if reject_first_review and self.reviews == 1:
                out.write_text("Important: missing edge case.\nOVERSEER_REVIEW: REJECTED\n", encoding="utf-8")
            else:
                out.write_text("Looks right.\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        self.ov, self.repo, _origin, self.out = make_overseer(
            root,
            lambda repo: {
                "claude": FakeAdapter("claude", repo, review),
                "codex": FakeAdapter("codex", repo, implement),
                "antigravity": FakeAdapter("antigravity", repo, review),
            },
            **config,
        )


class TestLoopAfterFixTurn(unittest.TestCase):
    def test_loop_goes_on_after_review_fix_when_implementer_said_continue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopWithFixTurn(pathlib.Path(td), intent="CONTINUE", reject_first_review=True)
            outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            self.assertFalse(h.ov.loop_failed, h.out.getvalue())
            self.assertEqual(h.reviews >= 2, True)
            self.assertEqual(
                len(outcomes),
                3,
                f"turns: {h.calls}; notices: "
                + " | ".join(line for line in h.out.getvalue().splitlines() if "overseer" in line)[-300:],
            )

    def test_loop_goes_on_after_verify_fix_when_implementer_said_continue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            counter = root / "verify-count"
            # Fails the first time only.
            verify = f"c=$(cat {counter} 2>/dev/null || echo 0); echo $((c+1)) > {counter}; [ $c -ge 1 ]"
            h = LoopWithFixTurn(root, intent="CONTINUE", reject_first_review=False, verify_command=verify)
            outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            self.assertFalse(h.ov.loop_failed, h.out.getvalue())
            self.assertIn("codex:implement_strong", h.calls)
            self.assertEqual(len(outcomes), 3, f"turns: {h.calls}")

    def test_done_after_review_fix_is_reported_as_goal_completed(self) -> None:
        """It does not say that the reply had no `OVERSEER_NEXT:` line."""
        with tempfile.TemporaryDirectory() as td:
            h = LoopWithFixTurn(pathlib.Path(td), intent="DONE", reject_first_review=True)
            h.ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            printed = h.out.getvalue()
            self.assertFalse(h.ov.loop_failed, printed)
            self.assertNotIn("did not say what comes next", printed)
            self.assertIn("the goal is reached", printed)


class TestControlLineAsInThePrompt(unittest.TestCase):
    def test_control_line_copied_as_the_prompt_shows_it_keeps_the_loop_going(self) -> None:
        """Whatever the prompt shows after the signal, on the same line."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            copied: List[str] = []
            steps = {"n": 0}

            def implement(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                steps["n"] += 1
                if not copied:
                    shown = [ln for ln in prompt.read_text(encoding="utf-8").splitlines() if "OVERSEER_NEXT: CONTINUE" in ln]
                    line = shown[0] if shown else "OVERSEER_NEXT: CONTINUE"
                    # Only the list marker and the backticks go: the rest of the line is as the prompt has
                    # it.
                    copied.append(line.strip().lstrip("-").strip().replace("`", ""))
                (root / "repo" / "feature.txt").write_text(f"v{steps['n']}\n", encoding="utf-8")
                out.write_text(f"Did unit {steps['n']}.\nSuggested commit: feat: unit {steps['n']}\n{copied[0]}\n", encoding="utf-8")
                return result("codex", role, out)

            ov, _repo, _origin, out = make_overseer(
                root, lambda repo: {k: FakeAdapter(k, repo, implement) for k in ("claude", "codex", "antigravity")}, cross_review=False
            )
            outcomes = ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            self.assertEqual(
                len(outcomes),
                3,
                f"{copied[0]!r} was not taken for CONTINUE; notices: "
                + " | ".join(line for line in out.getvalue().splitlines() if "overseer" in line)[-200:],
            )


if __name__ == "__main__":
    unittest.main()
