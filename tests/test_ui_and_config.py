"""Unit tests for responsive UI, activity summarization, role inference, and config loading."""

from __future__ import annotations

import json
import pathlib
import tempfile
import time
import unittest

from overseer.cli import _normalize_argv
from overseer.config import load_config
from overseer.quotas import ProviderQuota, WindowQuota
from overseer.specialists import infer_role_from_instruction
from overseer.ui import (
    ANSI_RE,
    format_activity_line,
    format_spinner_line,
    parse_live_activity,
    render_banner,
    render_markdown_ansi,
    summarize_exec_command,
    visible_len,
)


class TestUiAndConfig(unittest.TestCase):
    def test_responsive_banner_mobile_vs_desktop(self) -> None:
        now = time.time()
        quotas = {
            "claude": ProviderQuota("claude", "limit_reached", WindowQuota(0.0, now + 3600), WindowQuota(100.0, now + 86400)),
            "codex": ProviderQuota("codex", "available", WindowQuota(40.0, now + 3600), WindowQuota(35.0, now + 86400)),
            "antigravity": ProviderQuota("antigravity", "available", WindowQuota(10.0, now + 3600), WindowQuota(30.0, now + 86400)),
        }
        mobile = render_banner(quotas, project_name="Demo", impl_provider="antigravity", rev_provider="codex", now=now, max_cols=48)
        for line in mobile.splitlines():
            self.assertLessEqual(visible_len(line), 48)
        desktop = render_banner(quotas, project_name="Demo", impl_provider="antigravity", rev_provider="codex", now=now, max_cols=110)
        self.assertIn("Multi-agent orchestrator · Demo", desktop)

    def test_spinner_line_never_wraps_on_narrow_screen(self) -> None:
        for cols in (48, 36, 24):
            line = format_spinner_line("⠋", "codex", "Running test suite and checking diffs...", 120, max_cols=cols, queued=2)
            self.assertLessEqual(visible_len(line), cols)
            self.assertIn("120s", line)

    def test_activity_summarizer_and_thought_wrapping(self) -> None:
        self.assertEqual(summarize_exec_command('/bin/zsh -lc "pytest -q" in /tmp/repo'), "Running test suite")
        self.assertEqual(summarize_exec_command('/bin/zsh -lc "cat > app.py <<\'PY\'"'), "Writing app.py")
        state = {}
        events = parse_live_activity(
            "codex",
            "codex\nChecking authentication middleware before modifying routes.\nexec\n/bin/zsh -lc \"git diff\" in /tmp/repo\n",
            state,
        )
        self.assertEqual(events[0][0], "thought")
        self.assertEqual(events[1], ("tool", "Checking git diff"))
        wrapped = format_activity_line("thought", events[0][1], max_cols=40, color=False)
        self.assertGreater(len(wrapped.splitlines()), 1)
        for line in wrapped.splitlines():
            self.assertLessEqual(visible_len(line), 40)

    def test_antigravity_transcript_activity_replaces_model_step_spam(self) -> None:
        from overseer.ui import parse_antigravity_transcript_chunk

        state = {}
        log_chunk = (
            "I1222 16:16:23 CLI app data directory: /tmp/agy-data\n"
            "I1222 16:16:25 Created conversation 12345678-aaaa-bbbb-cccc-1234567890ab\n"
            "I1222 16:16:29 URL: https://example.com/v1internal:streamGenerateContent?alt=sse\n"
        )
        ev = parse_live_activity("antigravity", log_chunk, state)
        self.assertEqual(state.get("agy_app_data_dir"), "/tmp/agy-data")
        self.assertEqual(state.get("agy_conv_id"), "12345678-aaaa-bbbb-cccc-1234567890ab")
        # streamGenerateContent only updates spinner status, never spams tool lines
        self.assertEqual(ev, [("status", "reasoning (step 1)...")])

        tx_line = json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "thinking": "Reviewing the commit diff and verification log carefully.",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": '"/repo/docs/plan.md"'}},
                    {"name": "run_command", "args": {"CommandLine": '"git status"', "toolSummary": '"Check git status"'}},
                ],
            }
        ) + "\n"
        tx_ev = parse_antigravity_transcript_chunk(tx_line, state)
        self.assertEqual(tx_ev[0][0], "thought")
        self.assertIn("Reviewing the commit diff", tx_ev[0][1])
        self.assertEqual(tx_ev[1], ("tool", "Reading plan.md"))
        self.assertEqual(tx_ev[2], ("tool", "Check git status"))

    def test_role_inference_uses_chat_by_default(self) -> None:
        self.assertEqual(infer_role_from_instruction("Can we continue without blocking?"), "chat")
        self.assertEqual(infer_role_from_instruction("Continue the plan", autonomous=True), "implement")
        self.assertEqual(infer_role_from_instruction("Review the latest commit"), "review")

    def test_config_loader_and_cli_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / "overseer.json").write_text(
                json.dumps({"project_name": "Acme", "verify_command": "pytest", "auto_push": False}),
                encoding="utf-8",
            )
            cfg = load_config(repo)
            self.assertEqual(cfg.project_name, "Acme")
            self.assertEqual(cfg.verify_command, "pytest")
            self.assertFalse(cfg.auto_push)

        self.assertEqual(_normalize_argv([]), (["chat"], None))
        self.assertEqual(_normalize_argv(["quotas"]), (["quotas"], None))
        self.assertEqual(_normalize_argv(["hello", "world"]), (["chat"], "hello world"))

        plain = render_markdown_ansi("**OK**\nOVERSEER_NEXT: DONE\n", color=False)
        self.assertEqual(plain, "OK")

    def test_markdown_links_render_osc8_and_response_block_wraps(self) -> None:
        from overseer.ui import format_response_block

        md = "- See [app.py:42](file:///tmp/very/long/path/to/app.py#L42) for a long explanation that should wrap neatly on narrow mobile terminals."
        rendered = render_markdown_ansi(md, color=True)
        self.assertIn("\033]8;;file:///tmp/very/long/path/to/app.py#L42\033\\", rendered)
        self.assertNotIn("(file://", ANSI_RE.sub("", rendered))
        self.assertIn("app.py:42", ANSI_RE.sub("", rendered))

        block = format_response_block("antigravity", md, color=True, max_cols=46)
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        self.assertGreater(len(lines), 2)
        for ln in lines:
            self.assertTrue(ANSI_RE.sub("", ln).startswith("┃"))
            self.assertLessEqual(visible_len(ln), 48)

    def test_decisions_store_and_html_renderer(self) -> None:
        from overseer.decisions import DecisionStore, render_decisions_html

        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            pdir = repo / ".overseer"
            pdir.mkdir()
            (pdir / "decisions.json").write_text(
                json.dumps([{"id": "theme", "title": "Pick theme", "options": [{"id": "a", "text": "Dark"}]}]),
                encoding="utf-8",
            )
            store = DecisionStore(repo)
            html = render_decisions_html(store)
            self.assertIn("Pick theme", html)
            store.answer("theme", "a", "looks good")
            open_items, answered = store.open_and_answered()
            self.assertEqual(len(open_items), 0)
            self.assertEqual(len(answered), 1)
            self.assertIn("user chose `a`", store.summary_for_prompt())


if __name__ == "__main__":
    unittest.main()
