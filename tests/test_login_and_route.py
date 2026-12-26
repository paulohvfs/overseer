"""Which provider takes the next turn, as Overseer shows it: after a login that failed, and with a pin."""

from __future__ import annotations

import json
import pathlib
import re
import tempfile
import time
import unittest
from typing import List, Tuple

from overseer import orchestrator
from overseer.state import OverseerStore
from overseer.words import name_of
from tests.helpers import CliCase, NOW
from tests.test_classify import FakeCliEnv

NOT_LOGGED_IN = "Not logged in · Please run /login\n"


class RouteCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.env = FakeCliEnv(pathlib.Path(td.name))
        self.clock = NOW
        self.env.ov._now = lambda: self.clock

    def only(self, *names: str) -> None:
        for name in {"claude", "codex", "agy"} - set(names):
            (self.env.bin / name).unlink()

    def repl(self, *lines: str) -> List[str]:
        """Types these lines and returns the prompts that were shown."""
        feed, shown = iter(lines), []

        def input_fn(prompt: str) -> str:
            shown.append(prompt)
            try:
                return next(feed)
            except StopIteration:
                raise EOFError from None

        self.env.ov.run_repl(input_fn, draw_initial_header=False)
        return shown

    def screen(self) -> str:
        return self.env.out.getvalue()


class TestFailedLogin(RouteCase):
    def fail_the_login(self) -> None:
        self.only("claude")
        self.env.install("claude", stdout=NOT_LOGGED_IN, exit=1)
        outcome = self.env.ov.ask("hi")
        self.assertIn("Claude: login failed", outcome.pause_reason)
        self.env.install("claude", stdout="it works\n")

    def test_it_blocks_the_provider_for_a_short_time(self) -> None:
        self.fail_the_login()
        self.assertFalse(self.env.ov.ask("hi").ok)
        self.assertEqual(len(self.env.calls("claude")), 1)
        self.clock += orchestrator.LOGIN_COOLDOWN_SECONDS + 1
        self.assertEqual(self.env.ov.ask("hi").response_text, "it works")

    def test_switch_tries_it_again_at_once(self) -> None:
        self.fail_the_login()
        self.repl("hi", "/switch claude", "hi")
        self.assertIn("it works", self.screen())
        self.assertNotIn("cannot take this turn", self.screen())

    def test_it_is_shown_as_a_login_and_not_as_a_limit(self) -> None:
        self.fail_the_login()
        self.repl("/quotas", "/status")
        self.assertRegex(self.screen(), r"Claude +logged out")
        self.assertIn("Claude needs a new login", self.screen())
        self.assertNotRegex(self.screen(), r"Claude (rests|is at its limit)")

    def test_other_provider_goes_on_without_trying_it_at_every_step(self) -> None:
        self.env.install("codex", stderr=NOT_LOGGED_IN, exit=1)
        self.env.install("claude", stdout="Suggested commit: feat: x\nOVERSEER_NEXT: CONTINUE\n")
        self.env.ov.config.cross_review = False
        outcomes = self.env.ov.run_autonomous_loop("Do the task", max_steps=3)
        self.assertEqual([o.provider for o in outcomes], ["claude"] * 3)
        self.assertEqual(len(self.env.calls("codex")), 1)

    def test_review_that_has_nobody_else_names_the_login(self) -> None:
        self.only("claude", "codex")
        self.env.ov.store.set_cooldown("claude", NOW + 60, login=True)
        self.env.ov.store.set_cooldown("codex", NOW + 60)
        outcome = self.env.ov.ask("review", role="review", exclude_providers=["codex"])
        self.assertIn("Claude: login failed", outcome.pause_reason)

    def test_limit_keeps_its_time_and_name_after_a_switch(self) -> None:
        self.only("claude")
        self.env.install("claude", stderr="You've hit your limit · resets 3pm\n", exit=1)
        self.env.ov.ask("hi")
        self.repl("/switch claude", "hi")
        self.assertEqual(self.env.ov.store.get_cooldowns(NOW), {"claude": NOW + 1800})
        self.assertEqual((len(self.env.calls("claude")), self.env.ov.quotas()["claude"].reason), (1, "in rate-limit cooldown"))
        self.assertNotRegex(self.screen(), "login failed|logged out|new login")

    def test_limit_after_a_failed_login_is_a_limit(self) -> None:
        store = self.env.ov.store
        store.set_cooldown("claude", NOW + 60, login=True)
        self.assertEqual(store.failed_logins(NOW), {"claude"})
        store.set_cooldown("claude", NOW + 1800)
        self.assertEqual(store.failed_logins(NOW), set())
        self.assertFalse(store.clear_failed_login("claude"))

    def test_state_of_another_version(self) -> None:
        store = OverseerStore(self.env.repo)
        store.set_cooldown("codex", NOW + 60)
        for damaged in (None, [], "x", {"codex": "soon"}, {"codex": NOW}):
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            store.state_path.write_text(json.dumps({**state, "login_failures": damaged}), encoding="utf-8")
            with self.subTest(damaged):
                self.assertEqual((store.get_cooldowns(NOW)["codex"], store.failed_logins(NOW)), (NOW + 60, set()))
                store.set_cooldown("claude", NOW + 60, login=True)
                self.assertEqual(store.failed_logins(NOW), {"claude"})


class TestShownRoute(RouteCase):
    """Automatic balancing chooses codex here."""

    def _next(self) -> List[Tuple[str, str]]:
        """Who builds and who reviews next, each time that the agents were shown."""
        said = re.findall(r"(\w+) +(builds|reviews) next", self.screen())
        return [(dict((job, who) for who, job in pair)["builds"], dict((job, who) for who, job in pair)["reviews"]) for pair in zip(said[::2], said[1::2])]

    def test_pinned_provider_is_the_route(self) -> None:
        self.repl("/quotas", "/switch claude", "/quotas", "hi", "/switch auto", "/quotas")
        self.assertEqual(self._next(), [("Codex", "Claude"), ("Claude", "Codex"), ("Codex", "Claude")])
        self.assertIn("plain answer from claude", self.screen())

    def test_a_new_session_shows_the_pin(self) -> None:
        self.env.ov.session.set_pinned_provider("claude")
        self.env.ov.run_repl(lambda _prompt: "/exit")
        self.assertEqual(self._next(), [("Claude", "Codex")])

    def test_pinned_provider_that_cannot_run_is_not_the_route(self) -> None:
        self.env.ov.session.set_pinned_provider("claude")
        self.env.ov.store.set_cooldown("claude", NOW + 60)
        self.repl("/quotas")
        self.assertRegex(self.screen(), "Codex +builds next")
        self.assertNotIn("cannot take this turn", self.screen())  # that is for the turn that does it


class TestQuotasCommand(CliCase):
    def test_pinned_provider_is_the_route(self) -> None:
        self.sb.add_bin("claude")
        used = {"used_percentage": 50.0, "resets_at": time.time() + 86400 * 4}
        usage = {"updated_at": time.time(), "five_hour": used, "seven_day": used}
        (self.sb.home / ".claude" / "usage.json").write_text(json.dumps(usage), encoding="utf-8")
        for pin, implement, review in (("", "codex", "claude"), ("claude", "claude", "codex")):
            (self.sb.repo / ".overseer").mkdir(exist_ok=True)
            (self.sb.repo / ".overseer" / "session.json").write_text(json.dumps({"pinned_provider": pin}), encoding="utf-8")
            with self.subTest(pin=pin):
                _code, out, _err = self.sb.run_cli(["quotas", "--json"])
                routing = json.loads(out)["routing"]
                self.assertEqual(sorted(routing), ["implement", "implement_reason", "review", "review_reason"])
                self.assertEqual((routing["implement"], routing["review"]), (implement, review))
                _code, out, _err = self.sb.run_cli(["quotas"])
                self.assertRegex(out, rf"(?s){name_of(implement)} .*?\n +builds next")
                self.assertRegex(out, rf"(?s){name_of(review)} .*?\n +reviews next")


if __name__ == "__main__":
    unittest.main()
