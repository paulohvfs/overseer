"""What follows when a reviewer writes to the working tree.

The permission flags that each CLI gets are not tested here: only a real run shows that they work.
"""

from __future__ import annotations

import io
import pathlib
import tempfile
import unittest
from typing import List, Optional, Tuple

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderResult

from tests.helpers import Handler, FakeAdapter, NOW, REVIEW_ROLES, add_origin, agy_json, git, setup_repo


class ReviewerWritesHarness:
    """A repository with a bare origin. Any provider called for a review writes `reviewer_added.py` and
    answers with the next of `verdicts`. The first implementation creates feature.txt, and the later ones edit
    it only with `later_implement_edits`."""

    def __init__(self, root: pathlib.Path, *, verdicts: List[str], later_implement_edits: bool) -> None:
        self.repo, home, env = setup_repo(root, claude_5h=60.0)
        self.origin = add_origin(root, self.repo)
        self.calls: List[Tuple[str, str]] = []
        self.out = io.StringIO()
        pending = list(verdicts)

        def make(name: str) -> Handler:
            def handler(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                self.calls.append((name, role))
                if role in REVIEW_ROLES:
                    (self.repo / "reviewer_added.py").write_text("print('written by the reviewer')\n", encoding="utf-8")
                    verdict = pending.pop(0) if pending else "APPROVED"
                    out.write_text(f"Review notes.\nOVERSEER_REVIEW: {verdict}\n", encoding="utf-8")
                else:
                    nth = sum(1 for _n, r in self.calls if r not in REVIEW_ROLES)
                    if nth == 1:
                        (self.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
                        out.write_text("Suggested commit: feat: add feature\nOVERSEER_NEXT: CONTINUE\n", encoding="utf-8")
                    elif later_implement_edits:
                        (self.repo / "feature.txt").write_text(f"v{nth}\n", encoding="utf-8")
                        out.write_text("Suggested commit: fix: address review\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
                    else:
                        out.write_text("Nothing left to do.\nSuggested commit: docs: wrap up\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
                return ProviderResult(name, role, "DONE", 0, out, pathlib.Path(f"{out}.log"))

            return handler

        adapters = {name: FakeAdapter(name, self.repo, make(name)) for name in ("claude", "codex", "antigravity")}
        self.ov = Overseer(
            OverseerConfig(repo_root=self.repo, auto_push=True),
            out_stream=self.out,
            home_dir=home,
            base_env=env,
            adapters=adapters,
            agy_usage_runner=lambda _e: (0, agy_json(10.0, 75.0)),
            now_fn=lambda: NOW,
        )

    def files_ever_pushed(self) -> List[str]:
        names = git(self.origin, "log", "--name-only", "--format=", "main").split()
        return sorted(set(names))


class TestReviewerThatWrites(unittest.TestCase):
    def test_file_written_by_the_reviewer_is_not_pushed_by_the_next_step(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = ReviewerWritesHarness(pathlib.Path(td), verdicts=["APPROVED", "APPROVED"], later_implement_edits=False)
            h.ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            self.assertIn(("codex", "implement"), h.calls)
            self.assertTrue(any(role == "review" for _name, role in h.calls))
            self.assertNotIn("reviewer_added.py", h.files_ever_pushed())

    def test_file_written_by_a_rejecting_reviewer_is_not_pushed_with_the_fix(self) -> None:
        """The reviewer writes a file and rejects, and the second review approves the fix."""
        with tempfile.TemporaryDirectory() as td:
            h = ReviewerWritesHarness(pathlib.Path(td), verdicts=["REJECTED", "APPROVED"], later_implement_edits=True)
            h.ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertTrue(any(role == "review" for _name, role in h.calls))
            self.assertNotIn("reviewer_added.py", h.files_ever_pushed())


if __name__ == "__main__":
    unittest.main()
