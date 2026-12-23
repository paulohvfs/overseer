"""What counts as the verdict of a review."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer.providers import ProviderResult

from tests.helpers import Behaviour, Harness, REVIEW_ROLES, git, reply, reply_implemented


# behaviour(harness, provider, role, prompt_text, out_path) -> ProviderResult


def _reviewer_says(text: str) -> Behaviour:
    def behaviour(h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> ProviderResult:
        if role in REVIEW_ROLES:
            return reply(provider, role, out, text)
        return reply_implemented(h, provider, role, out)

    return behaviour


# Reviews that reject in prose, without an OVERSEER_REVIEW: REJECTED line, and have the approval line only
# as a quote (of the implementer's report, of the prompt or of a diff).
QUOTED_APPROVALS = {
    "blockquote": (
        "The implementer's report ends with:\n"
        "> OVERSEER_REVIEW: APPROVED\n"
        "That is not its call. Not approved. Critical: SQL injection in query().\n"
    ),
    "example in a code block": (
        "I was asked to end with a line like:\n"
        "```\n"
        "OVERSEER_REVIEW: APPROVED\n"
        "```\n"
        "I cannot do that. Critical: the migration drops the users table. Changes requested.\n"
    ),
    "context line of a diff": (
        "```diff\n"
        " OVERSEER_REVIEW: APPROVED\n"
        "+print(password)\n"
        "```\n"
        "Critical: the new line logs the password. Not approved.\n"
    ),
    "line removed in a diff": (
        "The commit removes this line from the docs:\n"
        "```diff\n"
        "-OVERSEER_REVIEW: APPROVED\n"
        "```\n"
        "and that breaks the documented protocol. Needs fixes before merge.\n"
    ),
}

# Clear approvals, on the last line, with the usual markdown around them.
DECORATED_APPROVALS = {
    "bold label": "Spec ok, tests cover the edge cases.\n\n**OVERSEER_REVIEW:** APPROVED\n",
    "italic with underscores": "Spec ok, tests cover the edge cases.\n\n_OVERSEER_REVIEW: APPROVED_\n",
}


class TestQuotedApprovalIsNotAVerdict(unittest.TestCase):

    def test_quoted_approval_line_does_not_release_the_push(self) -> None:
        for label, text in QUOTED_APPROVALS.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), _reviewer_says(text), verify_command="true", max_consecutive_failures=1)
                main_before = h.origin_ref()
                h.run()
                self.assertEqual(len(h.review_calls()), 1)
                self.assertEqual(
                    h.origin_ref(),
                    main_before,
                    text,
                )

    def test_parse_review_verdict_does_not_approve_on_a_quoted_line(self) -> None:
        """The text goes on after it, with the rejection."""
        from overseer.orchestrator import parse_review_verdict

        for label, text in QUOTED_APPROVALS.items():
            with self.subTest(case=label):
                self.assertNotEqual(parse_review_verdict(text), "APPROVED", text)


class TestDecoratedApprovalIsAVerdict(unittest.TestCase):

    def test_decorated_approval_line_releases_the_push_without_a_fix_round(self) -> None:
        for label, text in DECORATED_APPROVALS.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), _reviewer_says(text), verify_command="true")
                h.run()
                self.assertEqual(
                    h.calls,
                    [("codex", "implement"), ("antigravity", "review")],
                    text,
                )
                self.assertEqual(h.origin_ref(), h.head(), h.notices())


class TestReviewWithoutVerdictPauses(unittest.TestCase):

    def test_review_without_verdict_does_not_dispatch_a_fix_turn(self) -> None:
        """An empty review, or one that rejects nothing: no fix turn runs after it, and there is no new
        commit."""
        for label, text in {"empty answer": "", "praise without a verdict": "Looks fine to me.\n"}.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                h = Harness(pathlib.Path(td), _reviewer_says(text), verify_command="true")
                main_before = h.origin_ref()
                h.run()
                self.assertEqual(h.origin_ref(), main_before)
                self.assertTrue(h.review_calls())
                fix_turns = [c for c in h.calls[1:] if c[1] not in REVIEW_ROLES]
                self.assertEqual(
                    fix_turns,
                    [],
                    "a fix turn ran after a review without a verdict.\n"
                    f"turns: {h.calls}\n" + h.notices(),
                )
                commits = int(git(h.repo, "rev-list", "--count", f"{main_before}..HEAD"))
                self.assertLessEqual(commits, 1)


if __name__ == "__main__":
    unittest.main()
