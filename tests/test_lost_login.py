"""A login that ran out: the user is told, with the command, until they log in again."""

from __future__ import annotations

import json
import pathlib
import tempfile
import threading
import unittest
from typing import Any, Dict
from unittest import mock

from overseer import accounts, alerts, orchestrator
from overseer.config import OverseerConfig, ProviderSettings
from overseer.team import Team, save_team

from .helpers import Harness, ProviderResult, implement_then_approve, wait_for
from .test_panel import PanelCase


def locked_or_working(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
    if provider in h.locked:  # type: ignore[attr-defined]
        return ProviderResult(provider=provider, role=role, status="AUTH_ERROR", exit_code=1, out_path=out, log_path=pathlib.Path(f"{out}.log"), reason="provider authentication error")
    return implement_then_approve(h, provider, role, prompt, out)


class TestCommand(unittest.TestCase):
    def test_it_logs_in_to_the_account_that_is_used(self) -> None:
        home = pathlib.Path(tempfile.mkdtemp())
        config = OverseerConfig(repo_root=home)
        for provider, account, command in (
            ("claude", home / ".claude", "claude auth login"),
            ("claude", home / ".claude-work", "CLAUDE_CONFIG_DIR=~/.claude-work claude auth login"),
            ("claude", home / "two words", f"CLAUDE_CONFIG_DIR='{pathlib.Path(home)}/two words' claude auth login"),
            ("codex", home / ".codex", "codex login"),
            ("codex", "/elsewhere/codex", "CODEX_HOME=/elsewhere/codex codex login"),
            ("antigravity", home, "agy login"),
            ("mine", home, ""),
        ):
            with self.subTest(provider=provider, account=str(account)):
                self.assertEqual(accounts.login_command(provider, config, str(account), home_dir=home), command)
        config.providers["codex"] = ProviderSettings(enabled=True, binary="/opt/my codex")
        self.assertEqual(accounts.login_command("codex", config, str(home / ".codex"), home_dir=home), "'/opt/my codex' login")


class TestLostLogin(PanelCase):
    def begin(self, *locked: str) -> Harness:
        h = Harness(self.root, locked_or_working, claude_5h=10.0)
        h.locked = set(locked)  # type: ignore[attr-defined]
        self.open_panel(h.repo)
        return h

    def agents(self) -> Dict[str, Any]:
        return {a["name"]: a for a in self.get("overview")["agents"]}

    def test_the_others_go_on_and_the_page_says_who_needs_it(self) -> None:
        h = self.begin("codex")
        h.run(max_steps=2)
        self.assertIn("claude", {who for who, _ in h.calls})
        h.ov.store.clear_failed_login("codex")  # as after a minute: it gets one more try, but the login is still the matter
        codex = self.agents()["codex"]
        self.assertEqual((codex["state"], codex["login"]["command"].endswith("codex login")), ("away", True))
        self.assertIsNone(self.agents()["claude"]["login"])
        self.assertEqual(self.post("login", agent="codex")[0], 200)
        self.assertIsNone(self.agents()["codex"]["login"])
        self.assertEqual(self.post("login", agent="nobody")[0], 400)

    def test_a_turn_that_works_settles_it(self) -> None:
        h = self.begin("codex")
        h.ov.ask("hello", forced_provider="codex")
        self.assertIsNotNone(self.agents()["codex"]["login"])
        h.locked.clear()  # type: ignore[attr-defined]
        h.ov.store.clear_failed_login("codex")
        self.assertTrue(h.ov.ask("hello", forced_provider="codex").ok)
        self.assertEqual({a["login"] for a in self.agents().values()}, {None})

    def test_it_is_kept_next_to_a_plan_that_ended(self) -> None:
        self.begin()
        accounts.end_plan("codex", "/one", by_user=True, now=5.0)
        accounts.login_answered("claude", "/two", False, now=6.0)
        accounts.login_answered("claude", "/two", False, now=9.0)  # since the first time
        accounts.end_plan("codex", "/three", by_user=True, now=7.0)
        kept = json.loads((self.root / "state" / "overseer" / accounts.ACCOUNTS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((len(kept["ended"]), kept["logged_out"]), (2, {"claude /two": 6.0}))
        for damaged in ("[]", '{"logged_out": 3}', '{"logged_out": {"claude /two": "x"}}', "{"):
            (self.root / "state" / "overseer" / accounts.ACCOUNTS_NAME).write_text(damaged, encoding="utf-8")
            self.assertEqual(accounts._lost(), {})

    def test_who_was_left_out_needs_no_login(self) -> None:
        h = self.begin("codex")
        h.ov.ask("hello", forced_provider="codex")
        save_team(h.repo, Team(None, {"codex": frozenset(("build", "review"))}))
        self.assertEqual((self.agents()["codex"]["state"], self.agents()["codex"]["login"]), ("left_out", None))

    def test_a_loop_that_waits_for_it_says_so_and_goes_on_at_once(self) -> None:
        h = self.begin("claude", "codex", "antigravity")
        thread = threading.Thread(target=lambda: h.ov.run_autonomous_loop("Build", draw_header=False, always=True), daemon=True)
        with mock.patch.object(orchestrator, "WAIT_TICK_SECONDS", 0.02):
            thread.start()
            try:
                self.assertTrue(wait_for(lambda: "need a new login, and nobody else can work now. Overseer looks again every" in h.notices()), h.notices())
                self.assertNotRegex(h.notices(), "out of quota|Paused")
                before = len(h.calls)
                h.locked.clear()  # type: ignore[attr-defined]
                h.ov.handle_live_line("/resume")  # what the button does. The minute after a failed login is not over yet
                self.assertTrue(wait_for(lambda: len(h.calls) > before and "Committed" in h.notices()), h.notices())
            finally:
                h.ov.handle_live_line("/stop")
                thread.join(15)
        self.assertFalse(thread.is_alive())

    def test_an_alert_once(self) -> None:
        seen = {"name": "Shop", "running": True, "ended": "", "decisions": {}, "stuck": "", "logins": {}}
        lost = {**seen, "logins": {"claude": 5.0}}
        self.assertEqual([title for title, _ in alerts.events(seen, lost)], ["Shop: Claude needs you to log in"])
        self.assertEqual([title for title, _ in alerts.events(seen, {**seen, "logins": {"claude": 5.0, "codex": 6.0}})], ["Shop: Claude and Codex need you to log in"])
        self.assertEqual((alerts.events(lost, lost), alerts.events(lost, seen), alerts.events(seen, {**lost, "running": False, "ended": "Paused, as you asked"})), ([], [], []))


if __name__ == "__main__":
    unittest.main()
