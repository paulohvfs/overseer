"""What the output of a CLI means (classify_output), and what Overseer.ask does about it."""

from __future__ import annotations

import pathlib
import tempfile
import time
import unittest
from typing import List

from overseer.providers import ProviderResult, classify_output

from tests.helpers import NOW, ScriptedClis

_NOWHERE = pathlib.Path("/nonexistent/out.md")


def _classify(text: str, *, code: int = 0, log: str = "", provider: str = "claude") -> ProviderResult:
    return classify_output(
        provider=provider, role="chat", exit_code=code, out_text=text, log_text=log, out_path=_NOWHERE, log_path=_NOWHERE
    )


class FakeCliEnv(ScriptedClis):
    def __init__(self, root: pathlib.Path, **config: object) -> None:
        super().__init__(root)
        self.ov = self.overseer(**config)

    def cooldowns(self) -> List[str]:
        return sorted(self.ov.store.get_cooldowns(NOW))


FENCED = (
    "I added the state machine. Example of what the checker prints:\n\n"
    "```\nREADY\nBLOCKED\n```\n\n"
    "All tests pass.\nSuggested commit: feat: add state machine\nOVERSEER_NEXT: CONTINUE\n"
)
STATE_LIST = (
    "I documented the task states in docs/states.md:\n\n"
    "- DONE\n- BLOCKED\n- NEEDS_CONTEXT\n\n"
    "Each state has its own section with an example.\n"
    "I also linked the page from the README.\n"
    "All tests pass.\nSuggested commit: docs: list task states\nOVERSEER_NEXT: CONTINUE\n"
)


class TestStatusTokens(unittest.TestCase):
    def test_token_inside_code_fence_is_not_a_status(self) -> None:
        self.assertEqual(_classify(FENCED).status, "DONE")

    def test_list_of_state_names_is_not_a_status(self) -> None:
        self.assertEqual(_classify(STATE_LIST).status, "DONE")

    def test_turn_quoting_a_state_name_keeps_the_loop_going(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td))
            env.install("codex", o_text=FENCED)
            outcome = env.ov.ask("Build the state machine", forced_provider="codex", autonomous_step=1)
            self.assertEqual(outcome.control_signal, "CONTINUE")
            self.assertEqual((outcome.status, outcome.pause_reason), ("DONE", ""))

    def test_review_quoting_a_state_name_still_counts(self) -> None:
        review = "The checker output is correct:\n\n```\nBLOCKED\n```\n\nNo issues found.\nOVERSEER_REVIEW: APPROVED\n"
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td))
            env.install("claude", stdout=review)
            outcome = env.ov.ask("Review commit abc", role="review", forced_provider="claude", record_user_turn=False)
            self.assertEqual((outcome.status, outcome.pause_reason), ("DONE", ""))


# Messages taken from the installed CLIs (claude 2.1.356, codex-cli 0.179.0).
LIMIT_BANNERS = (
    ("claude", "You've hit your session limit · resets 3pm"),
    ("claude", "You've hit your monthly spend limit. See Usage in Settings or switch models to continue"),
    ("claude", "You're out of extra usage"),
    ("claude", "Your organization is out of usage credits. Contact your admin to add more."),
    ("claude", "Your org is out of usage · contact your admin"),
    ("antigravity", "Third-party quota reached. Resets in 1h2m."),
)
AUTH_BANNERS = (
    ("claude", "Session expired. Please run /login to sign in again."),
    ("claude", "OAuth token revoked · Please run /login"),
    ("codex", "Your access token could not be refreshed. Please log out and sign in again."),
    ("codex", "ERROR: Your authentication session could not be refreshed automatically. Please log out and sign in again."),
    ("claude", "Login reached its time limit · Please run /login"),
    ("claude", "Failed to authenticate: OAuth session expired and could not be refreshed"),
    ("claude", "Failed to authenticate: OAuth token revoked. Log in again."),
    ("claude", "Failed to authenticate: your claude.ai login expired"),
    ("claude", "Failed to authenticate: this login reached its time limit"),
    ("claude", "Failed to authenticate. API Error: 401"),
)


class TestFailedRunFalseNegatives(unittest.TestCase):
    def test_limit_banners_of_a_failed_run_are_rate_limit(self) -> None:
        for provider, banner in LIMIT_BANNERS:
            with self.subTest(provider=provider, banner=banner):
                self.assertEqual(_classify("", code=1, log=banner + "\n", provider=provider).status, "RATE_LIMIT")

    def test_auth_banners_of_a_failed_run_are_auth_error(self) -> None:
        for provider, banner in AUTH_BANNERS:
            with self.subTest(provider=provider, banner=banner):
                self.assertEqual(_classify("", code=1, log=banner + "\n", provider=provider).status, "AUTH_ERROR")

    def test_session_limit_fails_over_to_the_next_provider(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td))
            env.install("claude", stderr="You've hit your session limit · resets 3pm\n", exit=1)
            outcome = env.ov.ask("Do the task", forced_provider="claude")
            self.assertEqual(env.cooldowns(), ["claude"])
            self.assertTrue(outcome.ok, outcome.pause_reason)
            self.assertNotEqual(outcome.provider, "claude")


    def test_expired_login_fails_over_to_the_next_provider_in_the_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td), cross_review=False)
            env.install("codex", stderr="Failed to authenticate: OAuth session expired and could not be refreshed\n", exit=1)
            env.install("claude", stdout="Suggested commit: feat: x\nOVERSEER_NEXT: DONE\n")
            outcomes = env.ov.run_autonomous_loop("Do the task")
            self.assertEqual([(o.provider, o.status) for o in outcomes], [("claude", "DONE")])
            self.assertEqual((len(env.calls("codex")), len(env.calls("claude"))), (1, 1))


class TestFailedRunFalsePositives(unittest.TestCase):
    def test_work_about_logins_and_limits_is_not_a_provider_error(self) -> None:
        for text in (
            "Failed to authenticate users: fixed the handler",
            "Login reached its time limit in the test: the clock is mocked now",
            "Your authentication session is stored in Redis now",
            "Your org is out of date in the fixture, updated it",
        ):
            with self.subTest(text=text):
                self.assertEqual(_classify(text + "\n").status, "DONE")
                self.assertEqual(_classify("", code=1, log=text + "\n").status, "CRASH")

    def test_diff_hunk_in_a_crashed_transcript_is_not_a_rate_limit(self) -> None:
        """`@@ -429,7 +429,7 @@` in the transcript is not a usage limit."""
        log = "exec\ngit diff\n@@ -429,7 +429,7 @@ def parse():\n-    old\n+    new\nERROR: stream disconnected before completion\n"
        self.assertEqual(_classify("", code=1, log=log, provider="codex").status, "CRASH")

    def test_answer_text_of_a_failed_run_is_not_scanned_for_error_words(self) -> None:
        result = _classify(
            "I implemented the rate limit middleware; it returns HTTP 429 when exceeded.\n",
            code=1,
            log="Error: post-run hook exited with status 1\n",
        )
        self.assertEqual(result.status, "CRASH")

    def test_agy_startup_noise_is_not_an_auth_error(self) -> None:
        """agy writes "You are not logged into Antigravity." to its log in every run, even in those that
        answer."""
        log = (
            "I1222 10:00:00 server.go:10] Starting language server\n"
            "I1222 10:00:01 auth.go:55] You are not logged into Antigravity.\n"
            "I1222 10:00:02 client.go:80] Sending user message\n"
            "E1222 10:00:03 client.go:91] dial tcp 203.0.113.7:443: connect: network is unreachable\n"
        )
        self.assertEqual(_classify("", code=1, log=log, provider="antigravity").status, "CRASH")

    def test_crash_while_working_on_rate_limiting_does_not_cool_the_provider_down(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td))
            env.install("codex", stderr="exec\ngit diff\n@@ -429,7 +429,7 @@\n-old\n+new\nERROR: stream disconnected\n", exit=1)
            env.ov.ask("Refactor the parser", forced_provider="codex")
            self.assertEqual(env.cooldowns(), [])


class TestExitZeroBanner(unittest.TestCase):
    def test_limit_banner_as_the_whole_answer_is_not_a_normal_reply(self) -> None:
        for banner in (
            "You've hit your limit · resets 3pm\n",
            "You've hit your usage limit. Upgrade to Plus to continue using Codex\n",
        ):
            with self.subTest(banner=banner):
                self.assertEqual(_classify(banner).status, "RATE_LIMIT")

    def test_limit_banner_with_exit_zero_is_not_recorded_as_the_answer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td))
            env.install("claude", stdout="You've hit your limit · resets 3pm\n")
            outcome = env.ov.ask("Do the task", forced_provider="claude")
            self.assertNotIn("hit your limit", outcome.response_text)
            self.assertEqual(env.cooldowns(), ["claude"])


class TestEmptyAnswer(unittest.TestCase):
    def test_exit_zero_without_any_output_is_not_done(self) -> None:
        self.assertNotEqual(_classify("", code=0, log="").status, "DONE")

    def test_turn_without_answer_is_not_a_silent_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = FakeCliEnv(pathlib.Path(td))
            env.install("claude", stdout="")
            outcome = env.ov.ask("Do the task", forced_provider="claude")
            silent_success = outcome.ok and outcome.status == "DONE" and not outcome.response_text and not outcome.pause_reason
            self.assertFalse(silent_success)


class TestClassifierCost(unittest.TestCase):
    def test_answer_with_many_rule_lines_is_classified_quickly(self) -> None:
        """The cost is linear: 1200 lines of dashes (the ruler of a table) take milliseconds."""
        text = "Table:\n" + ("-" * 40 + "\n") * 1200 + "end of answer\n"
        started = time.perf_counter()
        result = _classify(text)
        elapsed = time.perf_counter() - started
        self.assertEqual(result.status, "DONE")
        self.assertLess(elapsed, 0.5, f"{elapsed:.2f}s for {len(text)} bytes")


if __name__ == "__main__":
    unittest.main()
