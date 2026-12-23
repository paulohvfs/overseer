"""A status line that also says why: `STATUS: BLOCKED - missing key`."""

from __future__ import annotations

import pathlib
import time
import unittest

from overseer.providers import STATUS_TOKENS, ProviderResult, classify_output


def classify(line: str) -> ProviderResult:
    """The result of a reply with this line in the middle."""
    return classify_reply(f"I looked at the deploy script.\n{line}\nEverything else is in place.\nSee the notes above.\n")


def classify_reply(text: str) -> ProviderResult:
    path = pathlib.Path("/nonexistent/out.md")
    return classify_output(
        provider="codex",
        role="chat",
        exit_code=0,
        out_text=text,
        log_text="",
        out_path=path,
        log_path=path,
    )


class TestStatusWithReason(unittest.TestCase):
    def test_every_status_counts_with_a_reason_after_it(self) -> None:
        for token in STATUS_TOKENS:
            for line in (f"STATUS: {token} - missing key", f"STATUS: {token} (missing key)"):
                with self.subTest(line=line):
                    result = classify(line)
                    self.assertEqual((result.status, result.reason), (token, f"report indicated {token}: missing key"))

    def test_separators_and_decoration(self) -> None:
        for line in (
            "STATUS: BLOCKED: missing key",
            "STATUS: BLOCKED, missing key",
            "STATUS: BLOCKED; missing key",
            "STATUS: BLOCKED. missing key",
            "STATUS: BLOCKED | missing key",
            "STATUS: BLOCKED \u2013 missing key",
            "STATUS: BLOCKED\u2014missing key",
            "STATUS: BLOCKED -- missing key",
            "STATUS: BLOCKED -> missing key",
            "STATUS: BLOCKED [missing key]",
            "STATUS: BLOCKED (missing key).",
            "- **Status:** BLOCKED - missing key",
            "**Status**: `BLOCKED` (missing key)",
            "`STATUS`: `BLOCKED` - missing key",
            "**STATUS: BLOCKED** - missing key",
            "**STATUS: BLOCKED - missing key**",
            "**STATUS: BLOCKED (missing key)**",
            "**STATUS: BLOCKED:** missing key",
            "**STATUS: BLOCKED.** missing key",
            "`STATUS: BLOCKED - missing key`",
        ):
            with self.subTest(line=line):
                result = classify(line)
                self.assertEqual((result.status, result.reason), ("BLOCKED", "report indicated BLOCKED: missing key"))

    def test_reason_keeps_its_own_formatting(self) -> None:
        for line, reason in (
            ("STATUS: BLOCKED - set `API_KEY`", "set `API_KEY`"),
            ("STATUS: BLOCKED - `API_KEY` is **missing**", "`API_KEY` is **missing**"),
            ("STATUS: BLOCKED - need _api_token", "need _api_token"),
            ("STATUS: BLOCKED (missing key). Set it (or skip the step)", "(missing key). Set it (or skip the step)"),
        ):
            with self.subTest(line=line):
                self.assertEqual(classify(line).reason, f"report indicated BLOCKED: {reason}")

    def test_separator_without_a_reason_on_the_line(self) -> None:
        for line in ("STATUS: BLOCKED:", "STATUS: BLOCKED -", "STATUS: BLOCKED", "STATUS: BLOCKED."):
            for result in (classify(line), classify_reply(f"I left a stub.\n{line}\n")):
                with self.subTest(line=line):
                    self.assertEqual((result.status, result.reason), ("BLOCKED", "report indicated BLOCKED"))

    def test_reason_comes_from_the_line_that_has_one(self) -> None:
        result = classify("STATUS: DONE - parser\nSTATUS: BLOCKED\nSTATUS: BLOCKED - missing key")
        self.assertEqual((result.status, result.reason), ("BLOCKED", "report indicated BLOCKED: missing key"))

    def test_other_state_named_in_the_reason_is_not_the_status(self) -> None:
        self.assertEqual(classify("STATUS: DONE (was BLOCKED)").status, "DONE")
        self.assertEqual(classify("STATUS: BLOCKED (DONE except for the key)").status, "BLOCKED")


class TestStatusThatStopsTheStep(unittest.TestCase):
    """BLOCKED and NEEDS_CONTEXT: missing one of them would publish work that waits for the user."""

    def test_reason_needs_no_separator_in_the_first_or_the_last_line(self) -> None:
        for line, status, reason in (
            ("STATUS: BLOCKED needs the key", "BLOCKED", "needs the key"),
            ("STATUS: BLOCKED because the key is missing", "BLOCKED", "because the key is missing"),
            ("**STATUS: BLOCKED** needs the key", "BLOCKED", "needs the key"),
            ("**Status:** BLOCKED `API_KEY` is missing", "BLOCKED", "`API_KEY` is missing"),
            ("STATUS: NEEDS_CONTEXT which database?", "NEEDS_CONTEXT", "which database?"),
        ):
            for reply in (f"I left a stub.\n{line}\nSuggested commit: feat: stub\nOVERSEER_NEXT: DONE\n", f"{line}\n\nI left a stub.\n"):
                with self.subTest(reply=reply):
                    result = classify_reply(reply)
                    self.assertEqual((result.status, result.reason), (status, f"report indicated {status}: {reason}"))

    def test_other_statuses_and_lists_of_them_are_still_prose_there(self) -> None:
        for line in (
            "STATUS: DONE with the parser",
            "STATUS: BLOCKED | NEEDS_CONTEXT | DONE",
            "STATUS: BLOCKED/DONE",
            "STATUS: BLOCKED or DONE",
            "STATUS: `BLOCKED`, or `DONE`",
            "`STATUS: BLOCKED` pauses the loop",
            "STATUS: BLOCKEDNESS is not a word",
        ):
            with self.subTest(line=line):
                self.assertEqual(classify_reply(f"I left a stub.\n{line}\n").reason, "completed with exit 0")

    def test_it_wins_over_the_other_statuses_of_the_reply(self) -> None:
        for other in ("DONE_WITH_CONCERNS", "DONE"):
            for lines in ((f"STATUS: {other}: parser", "STATUS: BLOCKED: key"), ("STATUS: BLOCKED: key", f"STATUS: {other}: parser")):
                with self.subTest(lines=lines):
                    self.assertEqual(classify("\n".join(lines)).status, "BLOCKED")

    def test_long_run_of_blanks_after_the_token_is_read_quickly(self) -> None:
        start = time.perf_counter()
        for tail in ("x", "| DONE"):
            classify_reply("I left a stub.\nSTATUS: BLOCKED" + " " * 60_000 + tail)
        self.assertLess(time.perf_counter() - start, 2.0)


class TestTextThatOnlyNamesAStatus(unittest.TestCase):
    def test_it_is_not_a_report(self) -> None:
        for line in (
            "The worker printed STATUS: BLOCKED - missing key",
            "STATUS: BLOCKED is what pauses the loop - see providers.py",
            "STATUS: BLOCKED pauses the loop (the user decides)",
            "The step is BLOCKED - missing key",
            "BLOCKED - missing key",
            "- BLOCKED (missing key)",
            "- `STATUS: BLOCKED` - pauses the loop",
            "- `STATUS: BLOCKED`: pauses the loop",
            "- **`STATUS: BLOCKED`** (pauses the loop)",
            "| STATUS: BLOCKED | pauses the loop |",
            "```\nSTATUS: BLOCKED - missing key\n```",
        ):
            with self.subTest(line=line):
                result = classify(line)
                self.assertEqual((result.status, result.reason), ("DONE", "completed with exit 0"))

    def test_list_of_the_possible_states_is_not_a_report(self) -> None:
        for line in (
            "STATUS: BLOCKED | NEEDS_CONTEXT | DONE",
            "STATUS: BLOCKED|DONE",
            "STATUS: BLOCKED, NEEDS_CONTEXT or DONE",
            "STATUS: `BLOCKED`, or `DONE`",
            "STATUS: BLOCKED/DONE",
        ):
            with self.subTest(line=line):
                result = classify(line)
                self.assertEqual((result.status, result.reason), ("DONE", "completed with exit 0"))

    def test_long_run_of_blanks_after_the_token_is_read_quickly(self) -> None:
        start = time.perf_counter()
        self.assertEqual(classify("STATUS: BLOCKED" + " " * 60_000 + "x").status, "DONE")
        self.assertLess(time.perf_counter() - start, 2.0)


if __name__ == "__main__":
    unittest.main()
