"""Risky behaviour that no other module asserts: each test fails when the line it is about is changed.

Temporary repositories with a local bare `origin`, fake adapters, no network, no fixed port and no real agent CLI.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Dict, Iterator, List, Optional, Tuple
from unittest import mock
from urllib.parse import urlsplit

from overseer import cli
from overseer.config import OverseerConfig, ProviderSettings, load_config
from overseer.orchestrator import Overseer
from overseer.preflight import run_preflight
from overseer.providers import (
    AntigravityAdapter,
    ClaudeAdapter,
    CodexAdapter,
    ProviderAdapter,
    ProviderResult,
    make_adapters,
)
from overseer.quotas import collect_all_quotas
from overseer.state import LockHeldError, OverseerStore

from tests import helpers
from tests.helpers import NOW, agy_json, free_ports, git, reply_rejected, result, setup_repo, wait_for


class LoopHarness(helpers.LoopHarness):
    def origin_refs(self) -> str:
        return git(self.origin, "for-each-ref", "--format=%(refname) %(objectname)")

    def head(self) -> str:
        return git(self.repo, "rev-parse", "HEAD")


@contextlib.contextmanager
def _chdir(path: pathlib.Path) -> Iterator[None]:
    old = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(old)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._td.name).resolve()
        # The loop and the REPL attach a live keyboard reader to sys.stdin: never let a test touch
        # the developer's real terminal.
        patcher = mock.patch("sys.stdin", io.StringIO(""))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._td.cleanup)


class TestPushGate(_Base):
    def test_stop_during_implementation_never_pushes_the_partial_commit(self) -> None:
        holder: Dict[str, LoopHarness] = {}

        def stopped(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (holder["h"].repo / "partial.txt").write_text("half done\n", encoding="utf-8")
            holder["h"].ov.handle_live_line("/stop")
            return result("codex", role, out, status="STEERED", code=-15)

        h = holder["h"] = LoopHarness(self.root, impl=stopped)
        before = h.origin_refs()
        h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(h.origin_refs(), before)
        self.assertEqual(h.calls, [("codex", "implement")])

    def test_pause_for_user_never_pushes_the_unreviewed_commit(self) -> None:
        def needs_user(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (self.root / "repo" / "draft.txt").write_text("draft\n", encoding="utf-8")
            out.write_text("Suggested commit: wip: draft\nOVERSEER_NEXT: PAUSE_FOR_USER: need the API key\n", encoding="utf-8")
            return result("codex", role, out)

        h = LoopHarness(self.root, impl=needs_user)
        before = h.origin_refs()
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=2)
        self.assertEqual(h.origin_refs(), before)
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertEqual(outcomes[-1].status, "PAUSED")
        self.assertEqual(outcomes[-1].pause_reason, "need the API key")

    def test_nothing_is_pushed_unless_auto_push_was_enabled(self) -> None:
        h = LoopHarness(self.root, auto_push=OverseerConfig(self.root).auto_push)
        before = h.origin_refs()
        head_before = h.head()
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertNotEqual(h.head(), head_before)
        self.assertFalse(h.ov.loop_failed)
        self.assertEqual(h.origin_refs(), before)

    def test_auto_push_is_off_when_the_key_is_absent(self) -> None:
        """Without the key, and without any file."""
        repo = self.root / "cfg"
        repo.mkdir()
        self.assertFalse(load_config(repo).auto_push)
        (repo / "overseer.json").write_text(json.dumps({"verify_command": "true"}), encoding="utf-8")
        self.assertFalse(load_config(repo).auto_push)
        self.assertFalse(OverseerConfig(repo_root=repo).auto_push)

    def test_push_never_overwrites_remote_history(self) -> None:
        h = LoopHarness(self.root)
        (h.repo / "other.txt").write_text("someone else's work\n", encoding="utf-8")
        git(h.repo, "add", "-A")
        git(h.repo, "commit", "-q", "-m", "remote work")
        git(h.repo, "push", "-q", "origin", "main")
        remote_sha = h.head()
        git(h.repo, "reset", "-q", "--hard", "HEAD~1")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.origin_refs(), f"refs/heads/main {remote_sha}")
        self.assertIn("Not pushed", h.out.getvalue())

    def test_detached_head_pushes_nothing(self) -> None:
        h = LoopHarness(self.root)
        git(h.repo, "checkout", "-q", "--detach")
        before = h.origin_refs()
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.origin_refs(), before)
        self.assertIn("detached", h.out.getvalue())

    def test_reviewer_crash_does_not_send_the_commit_back_for_fixes(self) -> None:
        def crash(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            return result("antigravity", role, out, status="CRASH", code=1, reason="boom")

        h = LoopHarness(self.root, review=crash)
        before = h.origin_refs()
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review")])
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.origin_refs(), before)

    def test_reviewer_announced_is_never_the_implementer(self) -> None:
        """Even when codex has the most quota left."""
        h = LoopHarness(self.root)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("Antigravity is reviewing Codex's work", h.out.getvalue())
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "review")])

    def test_implementer_crash_is_not_committed_reviewed_or_pushed(self) -> None:
        def crash(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            (self.root / "repo" / "partial.txt").write_text("half\n", encoding="utf-8")
            return result("codex", role, out, status="CRASH", code=1, reason="provider exited with code 1")

        h = LoopHarness(self.root, impl=crash, review=crash)
        head, before = h.head(), h.origin_refs()
        outcomes = h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.head(), head)
        self.assertEqual(h.origin_refs(), before)
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "implement")])
        self.assertFalse(outcomes[-1].ok)
        self.assertEqual(outcomes[-1].status, "ERROR")


class TestLoopControl(_Base):
    def test_reply_without_next_signal_stops_the_loop(self) -> None:
        count = {"n": 0}

        def silent(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            count["n"] += 1
            (self.root / "repo" / f"f{count['n']}.txt").write_text("x\n", encoding="utf-8")
            out.write_text("Did something.\n", encoding="utf-8")
            return result("codex", role, out)

        h = LoopHarness(self.root, impl=silent, cross_review=False)
        h.ov.run_autonomous_loop("Build feature", max_steps=4)
        self.assertEqual(count["n"], 1)

    def test_loop_stops_after_max_consecutive_failures(self) -> None:
        def crash(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            return result("codex", role, out, status="CRASH", code=1, reason="boom")

        h = LoopHarness(self.root, impl=crash, review=crash, max_consecutive_failures=2)
        h.ov.run_autonomous_loop("Build feature", max_steps=6)
        self.assertEqual(h.calls, [("codex", "implement"), ("antigravity", "implement"), ("codex", "implement")])  # both, and then one of them once more
        self.assertIn("2 steps failed in a row", h.out.getvalue())

    def test_dirty_tree_is_announced_before_the_first_commit(self) -> None:
        h = LoopHarness(self.root)
        (h.repo / "mine.txt").write_text("my own uncommitted work\n", encoding="utf-8")
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertIn("1 changed file of yours stays as it is", h.out.getvalue())

    def test_pause_signal_and_blocked_status_pause_the_turn(self) -> None:
        def asks(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("OVERSEER_NEXT: PAUSE_FOR_USER: pick a database\n", encoding="utf-8")
            return result("codex", role, out)

        h = LoopHarness(self.root, impl=asks)
        outcome = h.ov.ask("Build storage")
        self.assertEqual((outcome.status, outcome.pause_reason), ("PAUSED", "pick a database"))

        def blocked(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("Cannot continue.\n", encoding="utf-8")
            return result("codex", role, out, status="BLOCKED")

        with tempfile.TemporaryDirectory() as td:
            h2 = LoopHarness(pathlib.Path(td).resolve(), impl=blocked)
            self.assertEqual(h2.ov.ask("Build storage").status, "PAUSED")


class TestFailover(_Base):
    def _limited(self, status: str) -> LoopHarness:
        def limited(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            return result("codex", role, out, status=status, code=1, reason="limit")

        def answer(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("Answered by the fallback.\n", encoding="utf-8")
            return result("antigravity", role, out)

        return LoopHarness(self.root, impl=limited, review=answer, rate_limit_cooldown_seconds=600.0)

    def test_rate_limit_cooldown_is_persisted_and_respected(self) -> None:
        h = self._limited("RATE_LIMIT")
        first = h.ov.ask("hello")
        self.assertEqual(first.provider, "antigravity")
        self.assertEqual(h.ov.store.get_cooldowns(NOW), {"codex": NOW + 600.0})
        h.calls.clear()
        h.make_overseer(h.ov.config).ask("hello again")
        self.assertEqual(h.calls, [("antigravity", "chat")])

    def test_auth_error_fails_over_to_the_next_provider(self) -> None:
        h = self._limited("AUTH_ERROR")
        outcome = h.ov.ask("hello")
        self.assertTrue(outcome.ok)
        self.assertEqual((outcome.provider, outcome.switched_from), ("antigravity", "codex"))
        self.assertIn("codex", h.ov.store.get_cooldowns(NOW))

    def test_weekly_and_five_hour_limits_from_config_are_enforced(self) -> None:
        repo, home, _env = setup_repo(self.root)  # codex: 5h 15%, weekly 20%
        base = dict(home_dir=home, cache_dir=self.root / "cache", now=NOW, agy_runner=lambda _e: (0, agy_json(10.0, 75.0)))
        ok = collect_all_quotas(OverseerConfig(repo_root=repo), **base)  # type: ignore[arg-type]
        self.assertEqual(ok["codex"].status, "available")
        weekly = collect_all_quotas(OverseerConfig(repo_root=repo, weekly_limit_pct=20.0), **base)  # type: ignore[arg-type]
        self.assertEqual(weekly["codex"].status, "limit_reached")
        five = collect_all_quotas(OverseerConfig(repo_root=repo, five_hour_limit_pct=15.0), **base)  # type: ignore[arg-type]
        self.assertEqual(five["codex"].status, "limit_reached")


class TestIdentityAndIsolation(_Base):
    def test_forbidden_identity_stops_the_turn_before_any_agent_runs(self) -> None:
        h = LoopHarness(self.root, forbidden_email_markers=("example.com",))
        head = h.head()
        outcome = h.ov.ask("hello")
        self.assertFalse(outcome.ok)
        self.assertIn("Overseer cannot run here", outcome.pause_reason)
        h.ov.run_autonomous_loop("Build feature", max_steps=1)
        self.assertEqual(h.calls, [])
        self.assertEqual(h.head(), head)

    def test_identity_from_git_environment_variables_is_checked(self) -> None:
        repo, home, env = setup_repo(self.root)
        cfg = OverseerConfig(repo_root=repo, forbidden_email_markers=("corp-example",))
        self.assertTrue(run_preflight(cfg, base_env=env, home_dir=home).ok)
        for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            with self.subTest(var=var):
                report = run_preflight(cfg, base_env={**env, var: "me@corp-example.com"}, home_dir=home)
                self.assertFalse(report.ok)

    def test_disabled_provider_is_never_called(self) -> None:
        """Even when it has the most quota left."""
        h = LoopHarness(self.root, providers={"codex": ProviderSettings(enabled=False)})
        outcome = h.ov.ask("hello")
        self.assertNotIn("codex", [name for name, _role in h.calls])
        self.assertEqual(outcome.provider, "antigravity")

    def test_agents_receive_the_account_directories_of_the_repository(self) -> None:
        repo, home, env = setup_repo(self.root)
        personal = self.root / "personal-claude"
        codex_personal = self.root / "personal-codex"
        cfg = OverseerConfig(
            repo_root=repo,
            providers={"claude": ProviderSettings(config_dir=str(personal)), "codex": ProviderSettings(home_dir=str(codex_personal))},
        )
        shell = {**env, "CLAUDE_CONFIG_DIR": str(self.root / "work-claude"), "CODEX_HOME": str(self.root / "work-codex")}
        report = run_preflight(cfg, base_env=shell, home_dir=home)
        adapters = make_adapters(repo, report.provider_env)
        for name in ("claude", "codex", "antigravity"):
            with self.subTest(provider=name):
                agent_env = adapters[name].build_env_for_role("implement")
                self.assertEqual(agent_env["CLAUDE_CONFIG_DIR"], str(personal.resolve()))
                self.assertEqual(agent_env["CODEX_HOME"], str(codex_personal.resolve()))


class TestAgentCommandLines(_Base):
    """Only builds the argv of each CLI; nothing is executed."""

    def _argv(self, adapter_cls: type, role: str, env: Optional[Dict[str, str]] = None) -> List[str]:
        prompt = self.root / "prompt.md"
        prompt.write_text("do it", encoding="utf-8")
        out = self.root / "out.md"
        adapter = adapter_cls(self.root, env or {"OVERSEER_LIVE_MESSAGES": "off"})
        return adapter.build_command(role, prompt, out, pathlib.Path(f"{out}.log"))

    def test_codex_reviews_run_in_the_read_only_sandbox(self) -> None:
        for role, sandbox in (("review", "read-only"), ("re_review", "read-only"), ("explore", "read-only"), ("implement", "workspace-write")):
            with self.subTest(role=role):
                argv = self._argv(CodexAdapter, role)
                self.assertEqual(argv[argv.index("-s") + 1], sandbox)

    def test_claude_reviews_do_not_bypass_permissions(self) -> None:
        for role, mode in (("review", "plan"), ("re_review", "plan"), ("explore", "plan"), ("implement", "bypassPermissions")):
            with self.subTest(role=role):
                argv = self._argv(ClaudeAdapter, role)
                self.assertEqual(argv[argv.index("--permission-mode") + 1], mode)

    def test_command_lines_start_with_the_expected_binary(self) -> None:
        for adapter_cls, binary in ((ClaudeAdapter, "claude"), (CodexAdapter, "codex"), (AntigravityAdapter, "agy")):
            with self.subTest(binary=binary):
                argv = self._argv(adapter_cls, "implement")
                self.assertEqual(argv[0], binary)
                self.assertIn("do it", argv)


class _ScriptAdapter(ProviderAdapter):
    """A real ProviderAdapter.run() around a harmless Python child process."""

    def __init__(self, name: str, repo_root: pathlib.Path, scripts: List[str]) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._scripts = list(scripts)
        self.prompts: List[str] = []

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
        self.prompts.append(prompt_path.read_text(encoding="utf-8"))
        script = self._scripts.pop(0) if len(self._scripts) > 1 else self._scripts[0]
        return [sys.executable, "-c", script]


class TestRealProcessControl(_Base):
    SLEEP = "import time; time.sleep(6)"

    def _overseer(self, scripts: List[str]) -> Tuple[Overseer, _ScriptAdapter]:
        repo, home, env = setup_repo(self.root)
        adapter = _ScriptAdapter("codex", repo, scripts)
        ov = Overseer(
            OverseerConfig(repo_root=repo),
            out_stream=io.StringIO(),
            home_dir=home,
            base_env=env,
            adapters={"codex": adapter},
            agy_usage_runner=lambda _e: (0, agy_json(10.0, 75.0)),
            now_fn=lambda: NOW,
        )
        return ov, adapter

    def test_provider_timeout_kills_the_child_and_reports_timeout(self) -> None:
        prompt = self.root / "prompt.md"
        prompt.write_text("hi", encoding="utf-8")
        adapter = _ScriptAdapter("sleeper", self.root, [self.SLEEP])
        started = time.monotonic()
        result = adapter.run("chat", prompt, self.root / "out.md", timeout=1)
        self.assertEqual(result.status, "TIMEOUT")
        self.assertLess(time.monotonic() - started, 5.0)

    def test_configured_timeout_reaches_the_adapter(self) -> None:
        h = LoopHarness(self.root, provider_timeout_seconds=7)
        codex = h.adapters["codex"]
        with mock.patch.object(codex, "run", wraps=codex.run) as run:
            h.ov.ask("hello")
        self.assertEqual(run.call_args.kwargs["timeout"], 7)

    def test_live_stop_terminates_the_running_provider(self) -> None:
        ov, _adapter = self._overseer([self.SLEEP])
        timer = threading.Timer(0.4, ov.handle_live_line, args=("/stop",))
        timer.start()
        started = time.monotonic()
        try:
            outcome = ov.ask("Long task")
        finally:
            timer.cancel()
            timer.join()
        self.assertLess(time.monotonic() - started, 4.5)
        self.assertEqual(outcome.status, "PAUSED")
        self.assertIn("stopped", outcome.pause_reason)

    def test_live_steer_terminates_the_running_provider_and_restarts(self) -> None:
        began, took = self.root / "began", []  # type: Tuple[pathlib.Path, List[float]]
        ov, adapter = self._overseer([f"open({str(began)!r}, 'w').close(); {self.SLEEP}", "print('pivoted to sqlite')"])

        def steer() -> None:
            wait_for(began.exists)
            took.append(time.monotonic())
            ov.handle_live_line("/steer use sqlite")

        user = threading.Thread(target=steer)
        user.start()
        try:
            outcome = ov.ask("Build storage")
        finally:
            user.join()
        self.assertLess(time.monotonic() - took[0], 4.5)
        self.assertEqual(outcome.response_text, "pivoted to sqlite")
        self.assertEqual(len(adapter.prompts), 2)
        self.assertIn("use sqlite", adapter.prompts[1])


class TestLock(_Base):
    HOLDER = (
        "import pathlib, sys\n"
        "from overseer.state import OverseerStore\n"
        "with OverseerStore(pathlib.Path(sys.argv[1])).acquire_lock():\n"
        "    print('locked', flush=True)\n"
        "    sys.stdin.read()\n"
    )

    def test_second_process_is_refused_while_the_first_holds_the_lock(self) -> None:
        h = LoopHarness(self.root)
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "PYTHONDONTWRITEBYTECODE": "1"}
        child = subprocess.Popen(
            [sys.executable, "-c", self.HOLDER, str(h.repo)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env
        )
        try:
            assert child.stdout is not None and child.stdin is not None
            self.assertEqual(child.stdout.readline().strip(), "locked")
            with self.assertRaises(LockHeldError):
                h.ov.ask("hello")
            self.assertEqual(h.calls, [])
            with self.assertRaises(LockHeldError):
                with OverseerStore(h.repo).acquire_lock():
                    pass
            child.stdin.close()
            child.wait(timeout=5)
            self.assertTrue(h.ov.ask("hello").ok)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()

    def test_lock_is_held_during_the_turn_and_released_after_it(self) -> None:
        holder: Dict[str, LoopHarness] = {}
        seen: List[object] = []

        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            seen.append((holder["h"].ov.store.read_lock() or {}).get("pid"))
            out.write_text("ok\n", encoding="utf-8")
            return result("codex", role, out)

        h = holder["h"] = LoopHarness(self.root, impl=impl)
        h.ov.ask("hello")
        self.assertEqual(seen, [os.getpid()])
        self.assertIsNone(h.ov.store.read_lock())


class TestCliMain(_Base):
    def _run(self, h: Optional[LoopHarness], argv: List[str], cwd: pathlib.Path, stdin: str = "") -> Tuple[object, str, str]:
        """Runs cli.main(argv) inside `cwd` with the Overseer it builds wired to fake adapters."""
        out, err = io.StringIO(), io.StringIO()
        factory = mock.Mock(side_effect=(lambda cfg: h.make_overseer(cfg)) if h else AssertionError("Overseer must not be built"))
        with _chdir(cwd), mock.patch.object(cli, "Overseer", factory), mock.patch("sys.stdin", io.StringIO(stdin)):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code: object = cli.main(argv)
                except SystemExit as exc:
                    code = ("exit", exc.code)
        self.factory = factory
        return code, out.getvalue(), err.getvalue()

    def test_version_flag(self) -> None:
        import overseer

        code, out, _err = self._run(None, ["--version"], self.root)
        self.assertEqual(code, ("exit", 0))
        self.assertEqual(out.strip(), f"overseer {overseer.__version__}")

    def test_invalid_configuration_stops_every_command_with_exit_2(self) -> None:
        repo, _home, _env = setup_repo(self.root)
        (repo / "overseer.json").write_text('{"auto_push": "false"}', encoding="utf-8")
        for argv in (["status"], ["continue", "goal"], ["hello"], []):
            with self.subTest(argv=argv):
                code, _out, err = self._run(None, argv, repo)
                self.assertEqual(code, 2)
                self.assertIn("invalid configuration", err)
                self.factory.assert_not_called()

    def test_unknown_flag_is_rejected_not_sent_to_an_agent(self) -> None:
        h = LoopHarness(self.root)
        code, _out, err = self._run(h, ["--bogus-flag"], h.repo)
        self.assertEqual(code, ("exit", 2))
        self.assertIn("--bogus-flag", err)
        self.assertEqual(h.calls, [])

    def test_init_writes_a_starter_that_does_not_push(self) -> None:
        h = LoopHarness(self.root)
        code, _out, _err = self._run(h, ["init"], h.repo)
        self.assertEqual(code, 0)
        self.assertFalse(load_config(h.repo).auto_push)
        self.assertFalse(json.loads((h.repo / "overseer.json").read_text(encoding="utf-8"))["auto_push"])
        code, _out, _err = self._run(h, ["init"], h.repo)
        self.assertEqual(code, 1)

    def test_direct_prompt_reaches_an_agent_and_prints_the_answer(self) -> None:
        def answer(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            out.write_text("The answer is 42.\n", encoding="utf-8")
            return result("codex", role, out)

        h = LoopHarness(self.root, impl=answer)
        code, out, _err = self._run(h, ["what", "is", "the", "answer"], h.repo)
        self.assertEqual(code, 0)
        self.assertIn("The answer is 42.", out)
        self.assertEqual(len(h.calls), 1)
        self.assertIn("what is the answer", h.prompts[0][2])

    def test_repl_entry_starts_and_exits_cleanly(self) -> None:
        h = LoopHarness(self.root)
        code, _out, _err = self._run(h, [], h.repo, stdin="/exit\n")
        self.assertEqual(code, 0)
        self.assertEqual(h.calls, [])

    def test_continue_pushes_and_exits_0_only_when_the_gate_passed(self) -> None:
        h = LoopHarness(self.root)
        code, _out, _err = self._run(h, ["--auto-push", "continue", "Build feature", "--max-steps", "1"], h.repo)
        self.assertEqual(code, 0)
        self.assertEqual(h.origin_refs(), f"refs/heads/main {h.head()}")

        with tempfile.TemporaryDirectory() as td:
            h2 = LoopHarness(pathlib.Path(td).resolve(), review=lambda role, _p, out, _r: reply_rejected("antigravity", role, out))
            before = h2.origin_refs()
            code, _out, _err = self._run(h2, ["--auto-push", "continue", "Build feature", "--max-steps", "1"], h2.repo)
            self.assertEqual(code, 1)
            self.assertEqual(h2.origin_refs(), before)

    def test_no_push_flag_overrides_the_configuration(self) -> None:
        h = LoopHarness(self.root)
        (h.repo / "overseer.json").write_text(json.dumps({"auto_push": True}), encoding="utf-8")
        git(h.repo, "add", "-A")
        git(h.repo, "commit", "-q", "-m", "add config")
        git(h.repo, "push", "-q", "origin", "main")
        before = h.origin_refs()
        code, _out, _err = self._run(h, ["--no-push", "continue", "Build feature", "--max-steps", "1"], h.repo)
        self.assertEqual(code, 0)
        self.assertNotEqual(h.head(), before.split()[-1])
        self.assertEqual(h.origin_refs(), before)


class TestDecisionsServerProcess(_Base):
    def _serve(self, repo: pathlib.Path, port: int = 0) -> Tuple[http.server.ThreadingHTTPServer, int]:
        from overseer.decisions import DecisionStore, _make_handler

        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _make_handler(DecisionStore(repo)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, server.server_address[1]

    def _ensure(self, repo: pathlib.Path, port: int) -> Tuple[int, str]:
        """Calls ensure_decisions_server (stopped on cleanup) and returns the port and the page it serves."""
        from overseer import decisions

        self.addCleanup(decisions.stop_decisions_servers)
        url = urlsplit(decisions.ensure_decisions_server(repo, port=port))
        self.assertEqual((url.scheme, url.hostname, url.path), ("http", "127.0.0.1", "/decisions"))
        conn = http.client.HTTPConnection("127.0.0.1", url.port, timeout=3)
        self.addCleanup(conn.close)
        conn.request("GET", f"{url.path}?{url.query}")
        return int(url.port or 0), conn.getresponse().read().decode("utf-8")

    def test_get_endpoints_refuse_foreign_host_and_origin(self) -> None:
        repo = self.root / "r"
        (repo / ".overseer").mkdir(parents=True)
        _server, port = self._serve(repo)
        for path in ("/decisions", "/api/answers"):
            for headers in ({"Host": "evil.example"}, {"Origin": "https://evil.example"}):
                with self.subTest(path=path, headers=headers):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    conn.request("GET", path, headers=headers)
                    status = conn.getresponse().status
                    conn.close()
                    self.assertEqual(status, 403)

    def test_server_is_never_started_from_inside_the_target_repository(self) -> None:
        repo = self.root / "target"
        planted = repo / "overseer"
        planted.mkdir(parents=True)
        marker = self.root / "hijacked.txt"
        (planted / "__init__.py").write_text("", encoding="utf-8")
        (planted / "decisions.py").write_text(
            f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran planted code')\n", encoding="utf-8"
        )
        (repo / ".overseer").mkdir()
        (repo / ".overseer" / "decisions.json").write_text('[{"id": "x", "title": "MARKER"}]', encoding="utf-8")
        port = free_ports(1)
        old_cwd = os.getcwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, old_cwd)
        served, page = self._ensure(repo, port)
        self.assertEqual(served, port)
        self.assertIn("MARKER", page)
        self.assertFalse(marker.exists())

    def test_server_of_another_repository_is_not_reused(self) -> None:
        other = self.root / "other"
        mine = self.root / "mine"
        for repo in (other, mine):
            (repo / ".overseer").mkdir(parents=True)
            (repo / ".overseer" / "decisions.json").write_text(json.dumps([{"id": "x", "title": f"MARKER-{repo.name}"}]), encoding="utf-8")
        _server, port = self._serve(other, free_ports(3))
        served, page = self._ensure(mine, port)
        self.assertNotEqual(served, port)
        self.assertIn("MARKER-mine", page)


class TestTerminalUi(_Base):
    def test_live_input_reads_lines_and_restores_the_terminal(self) -> None:
        """The typed line reaches the callback, the echo stays off after a spinner drew, and the terminal ends
        as it was."""
        try:
            import pty
            import termios
        except ImportError:  # pragma: no cover - not a POSIX terminal
            self.skipTest("needs a POSIX pty")
        from overseer.ui import LiveTerminalInput, ThinkingSpinner

        class Tty(io.StringIO):
            def isatty(self) -> bool:
                return True

        master, slave = pty.openpty()
        stream = os.fdopen(slave, "r", closefd=False)
        try:
            before = termios.tcgetattr(slave)
            self.assertTrue(before[3] & termios.ECHO)
            lines: List[str] = []
            with LiveTerminalInput(lines.append, in_stream=stream) as live:
                self.assertTrue(live.active)
                self.assertTrue(termios.tcgetattr(slave)[3] & termios.ECHO)  # nothing else shows the typing yet
                with ThinkingSpinner(Tty(), "codex", "thinking", input_preview_fn=live.current_buffer):
                    deadline = time.monotonic() + 3
                    while termios.tcgetattr(slave)[3] & termios.ECHO and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertFalse(termios.tcgetattr(slave)[3] & termios.ECHO)
                    os.write(master, b"/status\r")
                    deadline = time.monotonic() + 3
                    while not lines and time.monotonic() < deadline:
                        time.sleep(0.02)
            self.assertEqual(lines, ["/status"])
            after = termios.tcgetattr(slave)
            # PENDIN is kernel bookkeeping ("retype pending input"), not a setting: ignore it.
            pendin = getattr(termios, "PENDIN", 0)
            self.assertEqual(after[3] & ~pendin, before[3] & ~pendin)
            self.assertEqual(after[:3] + after[4:], before[:3] + before[4:])
        finally:
            stream.close()
            os.close(slave)
            os.close(master)

    def test_spinner_draws_on_a_terminal(self) -> None:
        from overseer.ui import ThinkingSpinner

        class Tty(io.StringIO):
            def isatty(self) -> bool:
                return True

        stream = Tty()
        with ThinkingSpinner(stream, "codex", "thinking hard"):
            deadline = time.monotonic() + 3
            while "thinking hard" not in stream.getvalue() and time.monotonic() < deadline:
                time.sleep(0.02)
        text = stream.getvalue()
        self.assertIn("Codex", text)
        self.assertIn("thinking hard", text)
        self.assertTrue(text.endswith("\r\033[2K"))

    def test_log_watcher_reports_activity_written_to_the_log(self) -> None:
        from overseer.ui import LogActivityWatcher

        class Recorder:
            def __init__(self) -> None:
                self.above: List[str] = []
                self.messages: List[str] = []

            def write_above(self, text: str) -> None:
                self.above.append(text)

            def set_message(self, text: str) -> None:
                self.messages.append(text)

        log = self.root / "turn.log"
        log.write_text("", encoding="utf-8")
        recorder = Recorder()
        with LogActivityWatcher(log, "codex", recorder, color=False, poll_interval=0.05):  # type: ignore[arg-type]
            with log.open("a", encoding="utf-8") as fh:
                fh.write('exec\n/bin/zsh -lc "git diff" in /tmp/repo\n')
            deadline = time.monotonic() + 3
            while not recorder.above and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertTrue(any("Reading the changes" in line for line in recorder.above), recorder.above)


if __name__ == "__main__":
    unittest.main()
