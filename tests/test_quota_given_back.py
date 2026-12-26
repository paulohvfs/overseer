"""An agent without quota gets no turn, and Claude and Codex tell their limits only in one. When the provider gives the
quota back before the time that it had told, Overseer hears of it because it asks the CLI."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional
from unittest import mock

from overseer import quotas
from overseer.config import OverseerConfig
from overseer.quotas import ProviderQuota, collect_all_quotas

HOUR, DAY = 3600.0, 86400.0

# As the real ones do, it leaves when its stdin ends, also with an answer on its way.
CLI = r"""#!{python}
import json, os, pathlib, sys, threading, time
here = pathlib.Path(__file__).resolve().parent
name = os.path.basename(sys.argv[0])
with (here / "asked").open("a") as fh:
    fh.write(json.dumps([name, os.environ.get("CODEX_HOME") or os.environ.get("CLAUDE_CONFIG_DIR"), os.getcwd(), sys.argv[1:]]) + "\n")
wanted = {{"codex": "account/rateLimits/read", "claude": "get_usage"}}[name]
def answer():
    time.sleep(0.2)
    sys.stdout.write("not JSON\n" + (here / (name + ".answer")).read_text() + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    if wanted in line:
        threading.Thread(target=answer, daemon=True).start()
os._exit(0)
"""


def codex_says(short: float, long: float, now: float) -> Dict[str, Any]:
    windows = {"primary": {"usedPercent": short, "windowDurationMins": 300, "resetsAt": now + 5 * HOUR}, "secondary": {"usedPercent": long, "windowDurationMins": 10080, "resetsAt": now + 7 * DAY}}
    return {"id": 2, "result": {"rateLimits": windows}}


def claude_says(**windows: Any) -> Dict[str, Any]:
    return {"type": "control_response", "response": {"subtype": "success", "request_id": "get_usage", "response": {"rate_limits": windows}}}


@unittest.skipIf(os.name == "nt", "the stand-in CLI is a script with a shebang")
class TestQuotaGivenBack(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.home, self.bin, self.repo = (self.root / name for name in ("home", "bin", "repo"))
        for path in (self.home / ".codex" / "sessions", self.home / ".claude", self.bin, self.repo):
            path.mkdir(parents=True)
        for name in ("codex", "claude"):
            (self.bin / name).write_text(CLI.format(python=sys.executable), encoding="utf-8")
            (self.bin / name).chmod(0o755)
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.now = time.time()
        self.codex_wrote(23.0, 90.0, at=self.now - 4 * HOUR)
        self.claude_wrote(10.0, 10.0)
        self.answers("codex", codex_says(0, 0, self.now))

    def codex_wrote(self, short: float, long: float, *, at: float) -> None:
        limits = {"primary": {"used_percent": short, "window_minutes": 300, "resets_at": self.now + HOUR}, "secondary": {"used_percent": long, "window_minutes": 10080, "resets_at": self.now + DAY}}
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))
        (self.home / ".codex" / "sessions" / "s.jsonl").write_text(json.dumps({"timestamp": stamp, "payload": {"rate_limits": limits}}) + "\n", encoding="utf-8")

    def claude_wrote(self, short: float, long: float) -> None:
        usage = {"updated_at": self.now - HOUR, "five_hour": {"used_percentage": short, "resets_at": self.now + HOUR}, "seven_day": {"used_percentage": long, "resets_at": self.now + DAY}}
        (self.home / ".claude" / "usage.json").write_text(json.dumps(usage), encoding="utf-8")

    def answers(self, name: str, said: Dict[str, Any]) -> None:
        (self.bin / f"{name}.answer").write_text(json.dumps(said), encoding="utf-8")

    def look(self, *, later: float = 0.0, wait: bool = True, env: Optional[Dict[str, str]] = None) -> Dict[str, ProviderQuota]:
        given = {"PATH": str(self.bin), "HOME": str(self.home), **(env or {})}
        return collect_all_quotas(
            OverseerConfig(repo_root=self.repo), home_dir=self.home, provider_envs={"codex": given, "claude": given}, now=self.now + later, agy_runner=lambda _env: (1, ""), wait=wait
        )

    def asked(self) -> List[List[Any]]:
        path = self.bin / "asked"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_codex_works_again_when_its_quota_comes_back_early(self) -> None:
        codex = self.look()["codex"]
        self.assertEqual((codex.status, codex.five_hour.used_pct, codex.weekly.used_pct), ("available", 0.0, 0.0))
        self.assertEqual(self.asked(), [["codex", None, "/", ["app-server"]]])

    def test_a_turn_does_not_wait_for_the_answer(self) -> None:
        self.assertEqual(self.look(wait=False)["codex"].status, "limit_reached")
        for refresh in list(quotas._refreshes.values()):
            refresh.join(30)
        self.assertEqual(self.look(wait=False)["codex"].status, "available")
        self.assertEqual(len(self.asked()), 1)

    def test_what_codex_writes_after_the_answer_counts(self) -> None:
        self.assertEqual(self.look()["codex"].status, "available")
        self.codex_wrote(12.0, 95.0, at=self.now + HOUR)
        self.answers("codex", codex_says(12, 95, self.now + HOUR))
        self.assertEqual(self.look(later=HOUR + 60)["codex"].weekly.used_pct, 95.0)

    def test_an_agent_with_quota_is_not_asked(self) -> None:
        self.codex_wrote(23.0, 40.0, at=self.now - 4 * HOUR)
        self.assertEqual(self.look()["codex"].status, "available")
        self.assertEqual(self.asked(), [])

    def test_a_quota_that_is_still_out_is_asked_from_time_to_time(self) -> None:
        self.answers("codex", codex_says(0, 100, self.now))
        for later in (0.0, 10.0, quotas.ASK_AGAIN_SECONDS - 1):
            self.assertEqual(self.look(later=later)["codex"].status, "limit_reached")
        self.assertEqual(len(self.asked()), 1)
        self.look(later=quotas.ASK_AGAIN_SECONDS + 1)
        self.assertEqual(len(self.asked()), 2)

    def test_without_an_answer_what_was_known_stays(self) -> None:
        for said in ({"id": 2, "error": {"message": "log in again"}}, {"id": 2, "result": {"rateLimits": {"primary": {"usedPercent": "?"}}}}, {"id": 2, "result": None}):
            with self.subTest(said=said):
                self.answers("codex", said)
                self.assertEqual(self.look(later=2 * quotas.ASK_AGAIN_SECONDS * (1 + len(self.asked())))["codex"].weekly.used_pct, 90.0)
        self.assertEqual(len(self.asked()), 3)

    def test_a_cli_that_says_nothing_is_ended(self) -> None:
        (self.bin / "codex").write_text("#!/bin/sh\necho $$ > \"$0.pid\"\nexec /bin/sleep 60\n", encoding="utf-8")
        with mock.patch.object(quotas, "ASK_TIMEOUT_SECONDS", 1):
            self.assertEqual(self.look()["codex"].status, "limit_reached")
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.bin / "codex.pid").read_text()), 0)

    def test_the_account_of_the_turn_is_the_one_asked(self) -> None:
        other = self.root / "work-codex"
        (self.home / ".codex").rename(other)
        self.assertEqual(self.look(env={"CODEX_HOME": str(other)})["codex"].status, "available")
        self.assertEqual(self.asked()[0][:2], ["codex", str(other)])

    def test_an_account_inside_the_repository_is_not_asked(self) -> None:
        inside = self.repo / "codex"
        (self.home / ".codex").rename(inside)
        self.assertEqual(self.look(env={"CODEX_HOME": str(inside)})["codex"].status, "limit_reached")
        self.assertEqual(self.asked(), [])

    def test_claude_works_again_when_its_quota_comes_back_early(self) -> None:
        """A window that nobody used since has no end."""
        self.claude_wrote(100.0, 70.0)
        self.answers("claude", claude_says(five_hour={"utilization": 0, "resets_at": None}, seven_day={"utilization": 3, "resets_at": "2099-01-01T00:00:00+00:00"}))
        claude = self.look()["claude"]
        self.assertEqual((claude.status, claude.five_hour.used_pct, claude.weekly.used_pct), ("available", 0.0, 3.0))
        name, account, _, words = next(call for call in self.asked() if call[0] == "claude")
        self.assertIsNone(account)  # naming the usual directory would make Claude look for another login
        self.assertIn('{"disableAllHooks": true}', words)
        self.assertIn("--strict-mcp-config", words)


if __name__ == "__main__":
    unittest.main()
