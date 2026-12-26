"""The free resets of a quota: which there are, one that the user uses, and one that is about to be lost."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, List, Optional
from unittest import mock

from overseer import resets
from overseer.accounts import told_usage
from overseer.alerts import news
from overseer.config import OverseerConfig

HOUR, DAY = 3600.0, 86400.0

# It keeps its account in a file: how much is used, and which resets there are. As the real one, it takes a reset only at
# a limit or near it, and a second time with the same key changes nothing.
CODEX = r"""#!{python}
import json, os, pathlib, sys, threading, time
here = pathlib.Path(__file__).resolve().parent
def answer(asked):
    time.sleep(0.05)
    path = here / "account.json"
    account = json.loads(path.read_text())
    if asked["method"] == "account/rateLimits/read":
        end = time.time() + 7 * 86400
        windows = {{"primary": {{"usedPercent": account["used"], "windowDurationMins": 300, "resetsAt": end}}, "secondary": {{"usedPercent": account["used"], "windowDurationMins": 10080, "resetsAt": end}}}}
        result = {{"rateLimits": windows, "rateLimitResetCredits": {{"availableCount": len(account["resets"]), "credits": account["resets"]}}}}
    else:
        with (here / "used").open("a") as fh:
            fh.write(json.dumps(asked["params"]) + "\n")
        key, there = asked["params"]["idempotencyKey"], [r for r in account["resets"] if r["id"] == asked["params"].get("creditId")]
        if account.get("broken"):
            os._exit(1)
        outcome = "alreadyRedeemed" if key in account["keys"] else "noCredit" if not there else "nothingToReset" if account["used"] < 80 else "reset"
        if outcome == "reset":
            account.update(used=0, resets=[r for r in account["resets"] if r not in there], keys=[*account["keys"], key])
            path.write_text(json.dumps(account))
        result = {{"outcome": outcome}}
    sys.stdout.write(json.dumps({{"id": asked["id"], "result": result}}) + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    asked = json.loads(line)
    if asked.get("id") == 2:
        threading.Thread(target=answer, args=(asked,), daemon=True).start()
os._exit(0)
"""


@unittest.skipIf(os.name == "nt", "the stand-in CLI is a script with a shebang")
class TestFreeResets(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name).resolve()
        self.home, self.bin = root / "codex", root / "bin"
        for path in (self.home, self.bin, root / "repo"):
            path.mkdir()
        (self.bin / "codex").write_text(CODEX.format(python=sys.executable), encoding="utf-8")
        (self.bin / "codex").chmod(0o755)
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.config, self.env = OverseerConfig(repo_root=root / "repo"), {"PATH": str(self.bin), "HOME": str(root), "CODEX_HOME": str(self.home)}
        self.now = time.time()

    def codex_has(self, used: float, *ends: Optional[float], **more: Any) -> None:
        free = [{"id": f"r{i}", "status": "available", "grantedAt": self.now - DAY, "expiresAt": None if end is None else self.now + end} for i, end in enumerate(ends)]
        (self.bin / "account.json").write_text(json.dumps({"used": used, "resets": free, "keys": [], **more}), encoding="utf-8")

    def tick(self, later: float = 0.0) -> bool:
        return resets.look_after(self.config, self.env, now=self.now + later)

    def shown(self, later: float = 0.0) -> Optional[Dict[str, Any]]:
        return resets.in_words(str(self.home), self.now + later)

    def tries(self) -> List[Dict[str, Any]]:
        path = self.bin / "used"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_the_user_reads_which_there_are_and_when_the_first_is_lost(self) -> None:
        self.codex_has(20, None, 3 * DAY, 2 * DAY)
        self.assertFalse(self.tick())
        self.assertEqual(self.shown(), {"count": 3, "ends": [self.now + 2 * DAY, self.now + 3 * DAY], "auto": True, "used_at": None, "by_user": True})
        self.assertEqual(self.shown(2.5 * DAY)["count"], 2)  # type: ignore[index]

    def test_with_none_there_is_nothing_to_read(self) -> None:
        self.codex_has(95)
        self.assertFalse(self.tick())
        self.assertIsNone(self.shown())

    def test_the_user_uses_one(self) -> None:
        self.codex_has(95, 2 * DAY)
        self.tick()
        resets.use_reset(self.config, self.env, str(self.home), by_user=True, now=self.now + 60)
        self.assertEqual(told_usage(str(self.home))["limits"]["secondary"]["used_percent"], 0)
        self.assertEqual(self.shown(60), {"count": 0, "ends": [], "auto": True, "used_at": self.now + 60, "by_user": True})
        self.assertIsNone(self.shown(2 * DAY))

    def test_far_from_a_limit_it_stays(self) -> None:
        self.codex_has(40, 2 * DAY)
        self.tick()
        with self.assertRaisesRegex(resets.CannotReset, "nothing was used"):
            resets.use_reset(self.config, self.env, str(self.home), by_user=True, now=self.now)
        self.assertEqual(self.shown()["count"], 1)  # type: ignore[index]
        self.assertIsNone(self.shown()["used_at"])  # type: ignore[index]

    def test_one_that_is_forgotten_is_used_before_it_is_lost(self) -> None:
        self.codex_has(90, 5 * HOUR)
        self.assertEqual([self.tick(later) for later in (0, HOUR, 4 * HOUR)], [False, False, False])
        self.assertEqual(self.tries(), [])
        self.assertTrue(self.tick(4.6 * HOUR))
        self.assertEqual([t["creditId"] for t in self.tries()], ["r0"])
        self.assertEqual(self.shown(4.6 * HOUR), {"count": 0, "ends": [], "auto": True, "used_at": self.now + 4.6 * HOUR, "by_user": False})

    def test_it_is_tried_until_the_end_with_the_same_key(self) -> None:
        self.codex_has(40, 1700)
        self.assertEqual([self.tick(later) for later in (0, 60, 310)], [False, False, False])
        self.assertEqual(len(self.tries()), 2)
        self.assertEqual(len({t["idempotencyKey"] for t in self.tries()}), 1)
        self.codex_has(85, 1700)
        self.assertTrue(self.tick(620))
        self.assertFalse(self.tick(1701))

    def test_the_user_may_say_no(self) -> None:
        self.codex_has(95, 600)
        resets.choose_before_it_ends(str(self.home), False)
        self.assertFalse(self.tick())
        self.assertEqual((self.tries(), self.shown()["auto"]), ([], False))  # type: ignore[index]
        resets.choose_before_it_ends(str(self.home), True)
        self.assertTrue(self.tick(1))

    def test_one_without_an_end_is_left_to_the_user(self) -> None:
        self.codex_has(95, None)
        self.assertFalse(self.tick())
        self.assertEqual(self.tries(), [])

    def test_an_answer_that_is_lost_is_not_taken_for_a_yes(self) -> None:
        self.codex_has(95, 600, broken=True)
        self.assertFalse(self.tick())
        self.assertIsNone(self.shown()["used_at"])  # type: ignore[index]
        with self.assertRaisesRegex(resets.CannotReset, "did not say"):
            resets.use_reset(self.config, self.env, str(self.home), by_user=True, now=self.now)

    def test_who_waits_for_a_quota_goes_on(self) -> None:
        self.codex_has(95, 600)
        stop, went_on = threading.Event(), threading.Event()
        with mock.patch.object(resets, "TICK_SECONDS", 0.01):
            looking = threading.Thread(target=resets.keep_looking, args=(lambda: [(self.config, {"codex": self.env}, went_on.set)], stop), daemon=True)
            looking.start()
            self.assertTrue(went_on.wait(20))
            stop.set()
            looking.join(20)
        self.assertEqual(len(self.tries()), 1)

    def test_it_is_told_once(self) -> None:
        quiet = {"name": "Bay", "running": True, "ended": "", "decisions": {}, "logins": {}, "stuck": "", "reset": None}
        used = {**quiet, "reset": self.now}
        self.assertEqual([title for title, _ in news(quiet, used)], ["Overseer used a free reset of Codex"])
        self.assertEqual([news(None, used), news(used, used), news(used, quiet)], [[], [], []])


if __name__ == "__main__":
    unittest.main()
