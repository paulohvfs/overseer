"""How the text a provider CLI leaves behind (answer and log) becomes the result of the turn."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from typing import Dict, List, Optional

from overseer.providers import ProviderAdapter, ProviderResult, classify_output


def classify(answer: str, *, code: int = 0, log: str = "") -> ProviderResult:
    path = pathlib.Path("/nonexistent/out.md")
    return classify_output(
        provider="codex", role="chat", exit_code=code, out_text=answer, log_text=log, out_path=path, log_path=path
    )


class TestReportedStatus(unittest.TestCase):
    def test_labelled_status_counts_on_any_line(self) -> None:
        for line in ("STATUS: BLOCKED", "**Status:** BLOCKED", "**Status**: `BLOCKED`", "- Status: **BLOCKED**.", "## STATUS: BLOCKED"):
            with self.subTest(line=line):
                self.assertEqual(classify(f"Work stopped.\n{line}\nI need the API key.\nThen I can go on.\n").status, "BLOCKED")

    def test_bare_token_counts_as_the_opening_or_closing_line(self) -> None:
        self.assertEqual(classify("BLOCKED\n\nI need the API key.\nThen I can go on.\n").status, "BLOCKED")
        self.assertEqual(classify("I need the API key.\n\n**BLOCKED**\n").status, "BLOCKED")
        self.assertEqual(
            classify("I need the API key.\nNEEDS_CONTEXT\nSuggested commit: wip: draft\nOVERSEER_NEXT: CONTINUE\n").status,
            "NEEDS_CONTEXT",
        )

    def test_state_names_in_the_content_are_not_a_report(self) -> None:
        for answer in (
            "The states are:\n\n- DONE\n- BLOCKED\n",
            "The checker prints:\nREADY\nBLOCKED\nand exits.\n",
            "Example:\n\n~~~text\nSTATUS: BLOCKED\n~~~\n\nAll good.\n",
            "Example:\n\n````md\n```\nSTATUS: BLOCKED\n```\nSTATUS: BLOCKED\n````\n\nAll good.\n",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(classify(answer).status, "DONE")

    def test_code_block_left_open_does_not_hide_the_report(self) -> None:
        self.assertEqual(classify("Output:\n```\n$ make\nerror\n\nSTATUS: BLOCKED\n").status, "BLOCKED")


class TestProviderErrors(unittest.TestCase):
    def test_error_messages_at_the_end_of_the_log(self) -> None:
        for status, message in (
            ("RATE_LIMIT", 'API Error: 429 {"type":"error","error":{"type":"rate_limit_error","message":"try later"}}'),
            ("RATE_LIMIT", "API Error: Request rejected (429)"),
            ("RATE_LIMIT", "ERROR: exceeded retry limit, last status: 429 Too Many Requests"),
            ("RATE_LIMIT", "E1222 10:00:03.123 7 client.go:91] RESOURCE_EXHAUSTED (code 429): Individual quota reached."),
            ("RATE_LIMIT", "error: Individual quota reached. Resets in 1h43m34s"),
            ("RATE_LIMIT", "ERROR: You've hit your usage limit. Upgrade to Plus or try again later."),
            ("AUTH_ERROR", "ERROR: unexpected status 401 Unauthorized: Missing bearer token"),
            ("AUTH_ERROR", "Invalid API key · Please run /login"),
            ("PLAN_ENDED", "Claude Code can't use your Claude subscription, usually because your plan has ended or a payment is past due · Pay or renew at https://claude.ai/settings/billing"),
            ("PLAN_ENDED", "ERROR: To use Codex with your ChatGPT plan, upgrade to Plus: https://chatgpt.com/explore/plus."),
        ):
            with self.subTest(message=message):
                self.assertEqual(classify("", code=1, log=f"exec\nmake test\nok\n{message}\n").status, status)

    def test_error_printed_as_the_answer_of_a_failed_run(self) -> None:
        self.assertEqual(classify("API Error: 429 rate limited\n", code=1).status, "RATE_LIMIT")
        self.assertEqual(classify("Partial work.\nMore.\nAnd more.\n\nYou've hit your limit · resets 3pm\n", code=1).status, "RATE_LIMIT")

    def test_work_about_limits_in_the_transcript_is_not_a_provider_error(self) -> None:
        for line in (
            "except RateLimitError:",
            "Rate limit middleware added.",
            "Unauthorized users are redirected to /login.",
            "+ raise ApiError: rate limit exceeded",
            "ERROR: test_rate_limit_returns_429 (tests.test_middleware.TestLimits)",
        ):
            with self.subTest(line=line):
                self.assertEqual(classify("", code=1, log=f"exec\n{line}\nERROR: stream disconnected\n").status, "CRASH")

    def test_provider_error_far_from_the_end_is_not_the_cause(self) -> None:
        log = "ERROR: 429 Too Many Requests, retrying\n" + "work line\n" * 200 + "ERROR: stream disconnected\n"
        self.assertEqual(classify("", code=1, log=log).status, "CRASH")

    def test_short_answer_about_limits_is_an_answer(self) -> None:
        for answer in (
            "Rate limit exceeded: that is the message on line 12.",
            "Not logged in users are redirected to the login page.",
            "You've hit your limit of three nested callbacks here; I flattened them.",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(classify(answer).status, "DONE")

    def test_run_without_an_answer_says_so(self) -> None:
        result = classify(" \n", code=0)
        self.assertEqual((result.status, result.reason), ("CRASH", "provider exited with code 0 without an answer"))


class TestSessionId(unittest.TestCase):
    def test_id_printed_by_the_cli_is_kept(self) -> None:
        log = "OpenAI Codex\n--------\nsession id: 0199a213-81c0-7800-8aa1-bbab2a035a53\n--------\nsession_id: other-9999\n"
        self.assertEqual(classify("ok", log=log).session_id, "0199a213-81c0-7800-8aa1-bbab2a035a53")

    def test_code_in_the_transcript_is_not_an_id(self) -> None:
        self.assertEqual(classify("ok", log="session_id = request.cookies['sid']\nsession_id = request.cookies\n").session_id, "")


class _ScriptAdapter(ProviderAdapter):
    name = "script"
    script = ""

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        return [sys.executable, "-c", self.script, str(log_path), prompt_path.read_text(encoding="utf-8")]


class TestAdapterRun(unittest.TestCase):
    def _run(self, script: str, *, role: str = "chat", writes_log: bool = False, agent_files: Optional[Dict[str, str]] = None) -> ProviderResult:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = pathlib.Path(td.name).resolve()
        for name in ("review", "final"):
            (root / f"{name}.md").write_text(f"SPEC-{name}\n", encoding="utf-8")
        prompt = root / "prompt.md"
        prompt.write_text("the task", encoding="utf-8")
        adapter = _ScriptAdapter(root, {}, agent_files=agent_files)
        adapter.script = script
        adapter.cli_writes_log = writes_log
        return adapter.run(role, prompt, root / "runs" / "turn-1-out.md", timeout=30)

    def test_answer_echoed_into_the_log_is_not_read_as_a_provider_error(self) -> None:
        result = self._run("import sys; print('The API replies:\\nError: rate limit exceeded\\nand stops there.'); sys.exit(1)")
        self.assertEqual(result.status, "CRASH")
        self.assertIn("rate limit exceeded", result.log_path.read_text(encoding="utf-8"))

    def test_stderr_of_a_cli_that_writes_the_log_is_still_classified(self) -> None:
        script = "import sys; open(sys.argv[1], 'w').write('own log line\\n'); sys.exit(\"You've hit your session limit\")"
        result = self._run(script, writes_log=True)
        self.assertEqual(result.status, "RATE_LIMIT")
        self.assertEqual(result.log_path.read_text(encoding="utf-8").splitlines(), ["own log line", "You've hit your session limit"])
        self.assertEqual([p.name for p in result.out_path.parent.glob("*.tmp")], [])

    def test_own_entry_of_a_derived_role_wins_over_its_base_role(self) -> None:
        files = {"review": "review.md", "final_review": "final.md"}
        result = self._run("import sys; print(sys.argv[2])", role="revisao_final", agent_files=files)
        answer = result.out_path.read_text(encoding="utf-8")
        self.assertIn("SPEC-final", answer)
        self.assertNotIn("SPEC-review", answer)


if __name__ == "__main__":
    unittest.main()
