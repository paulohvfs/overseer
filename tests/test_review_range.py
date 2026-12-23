"""What the reviewer is told to review, against what the push sends.

Two results are right in every case: the commit that nobody approved does not reach origin, or a review was pointed
at it (by its sha, by a range that begins at the published commit, or by a range from origin/<branch> or @{u}).
"""

from __future__ import annotations

import pathlib
import re
import tempfile
import unittest
from typing import Dict, List

from overseer.providers import ProviderResult

from tests.helpers import Harness, REVIEW_ROLES, git, prompt_points_at, reply, reply_approved, reply_implemented, reply_rejected, result


# behaviour(harness, provider, role, prompt_text, out_path) -> ProviderResult


class TestUnapprovedCommitsRideAlong(unittest.TestCase):
    """A push sends the whole branch, not only the last commit."""

    def _assert_not_published_unreviewed(self, h: Harness, sha: str, base: str, prompts: List[str], what: str) -> None:
        reached = h.origin_has_commit(sha)
        # `sha..HEAD` names the commit, but as the one that the range leaves out.
        excluded = re.compile(rf"{sha[:7]}[0-9a-f]*\.\.")
        covered = any(prompt_points_at(excluded.sub("", p), sha, base) for p in prompts)
        self.assertTrue(
            (not reached) or covered,
            f"{what} ({sha[:7]}) reached origin/main and no review was pointed at it.\n"
            f"files in origin/main: {h.origin_files()}\n" + h.notices(),
        )

    def test_commit_rejected_in_previous_run_is_not_pushed_with_next_approval(self) -> None:
        """The loop paused without a fix, and the next run has a commit that is approved."""
        with tempfile.TemporaryDirectory() as td:
            state = {"second_run": False}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    if state["second_run"]:
                        return reply_approved(provider, role, out)
                    return reply_rejected(provider, role, out, "Critical: bad.txt opens a backdoor")
                return reply_implemented(h, provider, role, out, name="good.txt" if state["second_run"] else "bad.txt")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true", max_consecutive_failures=1)
            base = h.origin_ref()
            h.run("Build feature")
            rejected = h.head()
            self.assertEqual(h.origin_ref(), base)
            if rejected == base:
                return  # the rejected commit did not stay in the local history: nothing goes along

            state["second_run"] = True
            first_call_of_run_2 = len(h.calls)
            h.new_overseer(behaviour, verify_command="true", max_consecutive_failures=1)
            h.run("Build the next feature")
            self._assert_not_published_unreviewed(
                h, rejected, base, h.review_prompts(first_call_of_run_2), "the commit rejected in the run before"
            )

    def test_commit_left_by_stop_is_not_pushed_with_next_approval(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = {"second_run": False}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                if not state["second_run"]:
                    (h.repo / "half.py").write_text("def broken(:\n", encoding="utf-8")
                    h.ov.handle_live_line("/stop")
                    return result(provider, role, out, status="STEERED", code=-15, reason="interrupted by live user steer")
                return reply_implemented(h, provider, role, out, name="good.txt")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            base = h.origin_ref()
            h.run("Build feature")
            self.assertEqual(h.origin_ref(), base)
            if h.head() == base:
                return  # the partial work was not committed: nothing goes along
            partial = h.head()

            state["second_run"] = True
            first_call_of_run_2 = len(h.calls)
            h.new_overseer(behaviour, verify_command="true")
            h.run("Build the next feature")
            self._assert_not_published_unreviewed(
                h, partial, base, h.review_prompts(first_call_of_run_2), "the partial commit that /stop left"
            )

    def test_commit_from_paused_step_is_not_pushed_by_next_step_of_same_run(self) -> None:
        """The next step begins with a prompt from the queue."""
        with tempfile.TemporaryDirectory() as td:
            turns = {"implement": 0}
            paused: Dict[str, str] = {}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                turns["implement"] += 1
                if turns["implement"] == 1:
                    (h.repo / "half.txt").write_text("half way\n", encoding="utf-8")
                    h.ov.handle_live_line("use option B")  # the user answers while the agent works
                    return reply(provider, role, out, "Stopped half way.\nOVERSEER_NEXT: PAUSE_FOR_USER: which option?\n")
                paused.setdefault("sha", h.head())
                return reply_implemented(h, provider, role, out, name="good.txt")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            base = h.origin_ref()
            h.run(max_steps=3)
            if paused.get("sha", base) == base:
                return  # the paused step was not committed, or the loop ended at the pause: nothing goes along
            self._assert_not_published_unreviewed(h, paused["sha"], base, h.review_prompts(), "the commit of the paused step")

    def test_re_review_covers_the_rejected_commit_not_only_the_fix(self) -> None:
        """The rejected commit and the fix, which does not touch the rejected file here."""
        with tempfile.TemporaryDirectory() as td:
            turns = {"review": 0, "implement": 0}
            first: Dict[str, str] = {}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    turns["review"] += 1
                    if turns["review"] == 1:
                        first["sha"] = h.head()  # the commit that this review rejects
                        return reply_rejected(provider, role, out, "Critical: a.txt is wrong")
                    return reply_approved(provider, role, out)
                turns["implement"] += 1
                return reply_implemented(h, provider, role, out, name="a.txt" if turns["implement"] == 1 else "unrelated.txt")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            base = h.origin_ref()
            h.run()
            self.assertIn("sha", first)
            self.assertNotEqual(first["sha"], base)
            re_review_prompts = h.review_prompts()[1:]
            self._assert_not_published_unreviewed(h, first["sha"], base, re_review_prompts, "the commit that the first review rejected")

    def test_commits_made_by_the_agent_itself_are_covered_by_the_review(self) -> None:
        """The agent also leaves changes in the tree, which Overseer commits after it."""
        with tempfile.TemporaryDirectory() as td:
            own: Dict[str, str] = {}

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                (h.repo / "a.txt").write_text("committed by the agent\n", encoding="utf-8")
                git(h.repo, "add", "-A")
                git(h.repo, "commit", "-q", "-m", "agent: own commit")
                own["sha"] = h.head()
                return reply_implemented(h, provider, role, out, name="b.txt")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true")
            base = h.origin_ref()
            h.run()
            self._assert_not_published_unreviewed(h, own["sha"], base, h.review_prompts(), "the commit that the agent made")


class TestReviewTargetWithoutAutoCommit(unittest.TestCase):

    def test_agent_commit_with_auto_commit_off_is_what_the_reviewer_is_asked_to_review(self) -> None:
        """HEAD moved and the tree is clean: there are no uncommitted changes to review."""
        with tempfile.TemporaryDirectory() as td:

            def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
                if role in REVIEW_ROLES:
                    return reply_approved(provider, role, out)
                (h.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
                git(h.repo, "add", "-A")
                git(h.repo, "commit", "-q", "-m", "agent: own commit")
                return reply(provider, role, out, "Committed it myself.\nOVERSEER_NEXT: DONE\n")

            h = Harness(pathlib.Path(td), behaviour, verify_command="true", auto_commit=False)
            base = h.origin_ref()
            h.run()
            agent_commit = h.head()
            self.assertNotEqual(agent_commit, base)
            self.assertEqual(git(h.repo, "status", "--short"), "")
            for prompt in h.review_prompts():
                instruction = prompt.split("## Current instruction", 1)[-1].strip()
                self.assertTrue(
                    prompt_points_at(prompt, agent_commit, base),
                    "the reviewer was told to review something else than the commit of the agent "
                    f"({agent_commit[:7]}):\n{instruction}",
                )


if __name__ == "__main__":
    unittest.main()
