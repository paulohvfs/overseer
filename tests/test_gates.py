"""Tests for the paths that must fail closed: review gate, push target, output classification,
stale answers, config parsing and the decisions server."""

from __future__ import annotations

import http.client
import http.server
import json
import pathlib
import tempfile
import threading
import unittest
from typing import Dict, Optional
from unittest import mock

from overseer.config import ConfigError, OverseerConfig, load_config
from overseer.decisions import DecisionStore, _make_handler
from overseer.orchestrator import Overseer, parse_control_signal, parse_review_verdict
from overseer.providers import ProviderAdapter, ProviderResult, classify_output
from overseer.quotas import ProviderQuota
from overseer.team import Team

from tests.helpers import LoopHarness, git, idle, result


class TestReviewGate(unittest.TestCase):
    def test_approved_review_pushes_to_the_checked_out_branch_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td))
            main_before = h.remote_ref("main")
            git(h.repo, "checkout", "-q", "-b", "feat/x")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertFalse(h.ov.loop_failed)
            self.assertEqual(h.remote_ref("feat/x"), git(h.repo, "rev-parse", "HEAD"))
            self.assertEqual(h.remote_ref("main"), main_before)

    def test_commit_never_contains_overseer_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td))
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            files = git(h.repo, "show", "--name-only", "--format=", "HEAD").splitlines()
            self.assertEqual(files, ["feature.txt"])
            self.assertTrue((h.repo / ".overseer" / "session.json").is_file())

    def test_step_without_changes_creates_no_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td), impl=idle)
            head = git(h.repo, "rev-parse", "HEAD")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertEqual(git(h.repo, "rev-parse", "HEAD"), head)
            self.assertEqual(h.calls, [("codex", "implement")])

    def _assert_not_pushed(self, h: LoopHarness, main_before: str) -> None:
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.remote_ref("main"), main_before)
        self.assertIn("Not pushed", h.out.getvalue())

    def test_reviewer_crash_is_not_an_approval(self) -> None:
        with tempfile.TemporaryDirectory() as td:

            def crash(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                return ProviderResult("antigravity", role, "CRASH", 1, out, pathlib.Path(f"{out}.log"), reason="boom")

            h = LoopHarness(pathlib.Path(td), review=crash)
            main_before = h.remote_ref("main")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self._assert_not_pushed(h, main_before)

    def test_review_without_verdict_line_is_not_an_approval(self) -> None:
        for text in ("Looks fine to me.", "Spec: ❌\nNot approved — changes requested.", ""):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as td:

                def vague(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str], text: str = text) -> ProviderResult:
                    out.write_text(text, encoding="utf-8")
                    return result("antigravity", role, out)

                h = LoopHarness(pathlib.Path(td), review=vague)
                main_before = h.remote_ref("main")
                h.ov.run_autonomous_loop("Build feature", max_steps=1)
                self._assert_not_pushed(h, main_before)

    def test_stop_during_review_is_not_an_approval(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            holder: Dict[str, LoopHarness] = {}

            def stopped(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                holder["h"].ov.handle_live_line("/stop")
                return ProviderResult("antigravity", role, "STEERED", -15, out, pathlib.Path(f"{out}.log"))

            h = holder["h"] = LoopHarness(pathlib.Path(td), review=stopped)
            main_before = h.remote_ref("main")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self._assert_not_pushed(h, main_before)

    def test_nothing_is_pushed_when_the_last_reviewer_left_hits_a_limit_too(self) -> None:
        with tempfile.TemporaryDirectory() as td:

            def limited(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                return ProviderResult("antigravity", role, "RATE_LIMIT", 1, out, pathlib.Path(f"{out}.log"), reason="limit")

            h = LoopHarness(pathlib.Path(td), review=limited)
            codex = h.adapters["codex"].run

            def codex_limited(role: str, *args: object, **kwargs: object) -> ProviderResult:
                done = codex(role, *args, **kwargs)
                return ProviderResult("codex", role, "RATE_LIMIT", 1, done.out_path, done.log_path, reason="limit") if role == "review" else done

            h.adapters["codex"].run = codex_limited
            main_before = h.remote_ref("main")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertEqual(h.calls[1:], [("antigravity", "review"), ("codex", "review")])
            self._assert_not_pushed(h, main_before)

    def test_a_plan_that_does_not_tell_when_it_begins_again_rests_for_two_hours(self) -> None:
        with tempfile.TemporaryDirectory() as td:

            def limited(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                return ProviderResult("antigravity", role, "RATE_LIMIT", 1, out, pathlib.Path(f"{out}.log"), reason="limit")

            h = LoopHarness(pathlib.Path(td), review=limited)
            quotas = h.ov.quotas
            untold = lambda *args, **more: {**quotas(*args, **more), "antigravity": ProviderQuota("antigravity", "available", untold=True)}  # noqa: E731
            with mock.patch.object(h.ov, "quotas", untold), mock.patch("overseer.orchestrator.load_team", return_value=Team(spared={"antigravity": frozenset({"build"})})):
                h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertEqual(h.calls[1:3], [("antigravity", "review"), ("codex", "review")])
            self.assertAlmostEqual(h.ov.store.get_cooldowns(h.ov._now())["antigravity"] - h.ov._now(), 7200, delta=60)

    def test_a_review_that_takes_too_long_goes_to_another_agent(self) -> None:
        with tempfile.TemporaryDirectory() as td:

            def slow(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                return ProviderResult("antigravity", role, "TIMEOUT", 124, out, pathlib.Path(f"{out}.log"), reason="it took too long")

            h = LoopHarness(pathlib.Path(td), review=slow, provider_timeout_seconds=5000, review_timeout_seconds=700)
            took: Dict[str, object] = {}
            for name, adapter in h.adapters.items():
                run = adapter.run
                adapter.run = lambda role, *args, _run=run, _name=name, **more: (took.setdefault(role, more["timeout"]), _run(role, *args, **more))[1]  # type: ignore[assignment, misc]
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            # Codex wrote it. One that did not come to an end is not asked again while an author can look at it anew
            self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review"), ("codex", "review")], h.out.getvalue())
            self.assertEqual((took["implement"], took["review"]), (5000, 700))

    def test_no_review_still_runs_verify_and_blocks_the_push(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td), cross_review=False, verify_command="exit 1")
            main_before = h.remote_ref("main")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertIn("The checks failed", h.out.getvalue())
            self._assert_not_pushed(h, main_before)

    def test_no_review_with_passing_verify_pushes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td), cross_review=False, verify_command="true")
            h.ov.run_autonomous_loop("Build feature", max_steps=1)
            self.assertFalse(h.ov.loop_failed)
            self.assertEqual(h.remote_ref("main"), git(h.repo, "rev-parse", "HEAD"))
            self.assertEqual(h.calls, [("codex", "implement")])


class TestSignals(unittest.TestCase):
    def test_review_verdict_fails_closed(self) -> None:
        cases = {
            "": "",
            "Approved, looks great": "",
            "Spec ✅ Approved. Nothing was rejected.": "",
            "OVERSEER_REVIEW: APPROVED": "APPROVED",
            "notes\n**OVERSEER_REVIEW: APPROVED**\n": "APPROVED",
            "`OVERSEER_REVIEW: REJECTED`": "REJECTED",
            "OVERSEER_REVIEW: APPROVED\nOVERSEER_REVIEW: REJECTED": "REJECTED",
            "reply with OVERSEER_REVIEW: APPROVED or OVERSEER_REVIEW: REJECTED": "",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_review_verdict(text), expected)

    def test_control_signal_tolerates_markdown_decoration(self) -> None:
        for text in (
            "OVERSEER_NEXT: CONTINUE",
            "`OVERSEER_NEXT: CONTINUE`",
            "**OVERSEER_NEXT: CONTINUE**",
            "  OVERSEER_NEXT: CONTINUE  \nbye",
            "OVERSEER_NEXT: CONTINUE.",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_control_signal(text)[0], "CONTINUE")
        self.assertEqual(parse_control_signal("OVERSEER_NEXT: PAUSE_FOR_USER: need the API key"), ("PAUSE_FOR_USER", "need the API key"))
        self.assertEqual(parse_control_signal("I will emit OVERSEER_NEXT: DONE when finished, not yet"), ("", ""))


class TestClassifyOutput(unittest.TestCase):
    def _classify(self, text: str, *, code: int = 0, log: str = "") -> ProviderResult:
        out = pathlib.Path("/nonexistent/out.md")
        return classify_output(provider="claude", role="chat", exit_code=code, out_text=text, log_text=log, out_path=out, log_path=out)

    def test_successful_answers_are_not_scanned_for_error_words(self) -> None:
        for text in (
            "The login endpoint returns 401 Unauthorized when the token is missing.",
            "I added retry logic for HTTP 429 and rate limit errors.",
            "See line 429 of parser.py.",
            "The deploy was BLOCKED yesterday but is fine now.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self._classify(text).status, "DONE")

    def test_failed_runs_are_still_classified(self) -> None:
        limited = self._classify("", code=1, log="Error: usage limit reached")
        self.assertEqual(limited.status, "RATE_LIMIT")
        self.assertIsNone(limited.retry_after_seconds)  # the configured cooldown applies
        self.assertEqual(self._classify("", code=1, log="not logged in").status, "AUTH_ERROR")
        self.assertEqual(self._classify("partial", code=2).status, "CRASH")

    def test_status_token_needs_its_own_line(self) -> None:
        self.assertEqual(self._classify("Work stopped.\nSTATUS: BLOCKED\n").status, "BLOCKED")
        self.assertEqual(self._classify("**NEEDS_CONTEXT**").status, "NEEDS_CONTEXT")


class _EchoAdapter(ProviderAdapter):
    name = "echo"

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
        return ["sh", "-c", "echo fresh answer"]


class TestStaleAnswer(unittest.TestCase):
    def test_previous_answer_file_is_never_reused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prompt = root / "prompt.md"
            prompt.write_text("hi", encoding="utf-8")
            out = root / "turn-1-echo-out.md"
            out.write_text("STALE ANSWER FROM AN EARLIER TURN", encoding="utf-8")
            result = _EchoAdapter(root, {}).run("chat", prompt, out)
            self.assertEqual(result.status, "DONE")
            self.assertEqual(out.read_text(encoding="utf-8").strip(), "fresh answer")


class TestConfigFailsClosed(unittest.TestCase):
    def _load(self, text: str) -> OverseerConfig:
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / "overseer.json").write_text(text, encoding="utf-8")
            return load_config(repo)

    def test_invalid_json_is_an_error_not_the_defaults(self) -> None:
        with self.assertRaises(ConfigError):
            self._load('{"verify_command": "make test",}')

    def test_wrong_types_are_rejected(self) -> None:
        for text in ('{"auto_push": "false"}', '{"max_consecutive_failures": 0}', '{"provider_timeout_seconds": "soon"}', "[]"):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                self._load(text)

    def test_repo_config_dir_wins_over_environment(self) -> None:
        cfg = self._load('{"providers": {"claude": {"config_dir": "/tmp/personal"}, "codex": {"home_dir": "/tmp/codex-personal"}}}')
        env = {"CLAUDE_CONFIG_DIR": "/tmp/work", "CODEX_HOME": "/tmp/codex-work"}
        self.assertEqual(cfg.claude_config_dir(env=env).name, "personal")
        self.assertEqual(cfg.codex_home_dir(env=env).name, "codex-personal")


class TestDecisionsServer(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        repo = pathlib.Path(self._td.name)
        (repo / ".overseer").mkdir()
        (repo / ".overseer" / "decisions.json").write_text(
            json.dumps([{"id": "theme", "title": "Pick theme", "options": [{"id": "a", "text": "Dark"}, {"id": "b", "text": "Light"}]}]),
            encoding="utf-8",
        )
        self.store = DecisionStore(repo)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.store, "test-token"))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._td.cleanup()

    def _post(self, item: str, body: Dict[str, str], **headers: str) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        sent = {"Content-Type": "application/json", "X-Overseer-Token": "test-token", **{k.replace("_", "-"): v for k, v in headers.items()}}
        conn.request("POST", f"/api/answers/{item}", body=json.dumps(body), headers=sent)
        status = conn.getresponse().status
        conn.close()
        return status

    def test_page_script_can_answer(self) -> None:
        self.assertEqual(self._post("theme", {"option": "a"}, Origin=f"http://127.0.0.1:{self.port}"), 200)
        self.assertEqual(self.store.load_answers()["theme"]["option"], "a")

    def test_other_origins_hosts_and_content_types_are_refused(self) -> None:
        self.assertEqual(self._post("theme", {"option": "a"}, Origin="https://evil.example"), 403)
        self.assertEqual(self._post("theme", {"option": "a"}, Host="evil.example"), 403)
        self.assertEqual(self._post("theme", {"option": "a"}, Content_Type="text/plain"), 415)
        self.assertEqual(self.store.load_answers(), {})

    def test_unknown_decision_or_option_is_refused(self) -> None:
        self.assertEqual(self._post("missing", {"option": "a"}), 404)
        self.assertEqual(self._post("theme", {"option": "zzz"}), 400)
        self.assertEqual(self.store.load_answers(), {})

    def test_builtin_page_does_not_build_html_from_item_text(self) -> None:
        from overseer.decisions import BUILTIN_HTML_TEMPLATE

        self.assertNotIn("innerHTML", BUILTIN_HTML_TEMPLATE)
        self.assertNotIn("onclick", BUILTIN_HTML_TEMPLATE)


class TestRobustness(unittest.TestCase):
    def test_recovery_patch_restores_tracked_untracked_and_non_utf8_changes(self) -> None:
        """Whatever the user's git settings make of a diff on the screen."""
        for setting in ("", "diff.external=echo", "diff.noprefix=true", "diff.mnemonicPrefix=true", "color.ui=always", "color.diff=always", "diff.context=0"):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as td:
                h = LoopHarness(pathlib.Path(td))
                (h.repo / "README.md").write_bytes(b"1\n2\n3\n4\n5\n")
                git(h.repo, "commit", "-q", "-a", "-m", "longer")
                if setting:
                    git(h.repo, "config", *setting.split("="))
                (h.repo / "README.md").write_bytes(b"1\n2\n3\ncaf\xe9 latin-1\n4\n5\n")
                (h.repo / "staged.txt").write_text("staged\n", encoding="utf-8")
                git(h.repo, "add", "staged.txt")
                (h.repo / "new.txt").write_text("brand new\n", encoding="utf-8")
                patch = h.ov._save_recovery_patch(1, "test")
                assert patch is not None
                git(h.repo, "reset", "-q", "--hard")
                git(h.repo, "clean", "-qfd", "-e", ".overseer")
                git(h.repo, "apply", str(patch))
                self.assertEqual((h.repo / "README.md").read_bytes(), b"1\n2\n3\ncaf\xe9 latin-1\n4\n5\n")
                self.assertEqual((h.repo / "staged.txt").read_text(encoding="utf-8"), "staged\n")
                self.assertEqual((h.repo / "new.txt").read_text(encoding="utf-8"), "brand new\n")

    def test_corrupt_state_files_are_set_aside_not_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td))
            state = h.repo / ".overseer"
            state.mkdir(exist_ok=True)
            (state / "state.json").write_text("{broken", encoding="utf-8")
            (state / "session.json").write_text("", encoding="utf-8")
            self.assertEqual(h.ov.store.load_state()["cooldowns"], {})
            self.assertEqual(h.ov.session.load()["turn_count"], 0)
            self.assertEqual(len(list(state.glob("*.corrupt-*"))), 2)


if __name__ == "__main__":
    unittest.main()
