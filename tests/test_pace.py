"""When a limit is reached if an agent goes on as lately, and what counts as lately."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import unittest
from typing import Optional
from unittest import mock

from overseer import accounts, pace
from overseer.quotas import read_claude_quota

from .helpers import Harness, implement_then_approve
from .test_panel import PanelCase

HOUR = 3600.0
NOW = 1_800_000_000.0


class PaceCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)

    def kept(self) -> pathlib.Path:
        return next((self.root / "state" / "overseer" / "usage").glob("*.pace.json"))


class TestPace(PaceCase):
    """A window of 5 hours that began 3 hours ago, with a limit of 80%."""

    ENDS = NOW + 2 * HOUR

    def used(self, *readings: tuple) -> None:
        for hours_ago, used in readings:
            pace.note("me", {"five_hour": (used, self.ENDS)}, now=NOW - hours_ago * HOUR)

    def look(self, used: float, ends: float = ENDS, length: float = 5 * HOUR) -> Optional[pace.Pace]:
        return pace.pace("me", "five_hour", used, ends, length, 80.0, now=NOW)

    def expect(self, found: Optional[pace.Pace], per_hour: float, hours: Optional[float]) -> None:
        assert found is not None
        self.assertAlmostEqual(found.per_hour, per_hour, places=3)
        self.assertEqual(found.limit_at and round((found.limit_at - NOW) / HOUR, 3), hours)

    def test_without_readings_it_is_the_average_of_the_window(self) -> None:
        self.expect(self.look(60.0), 20.0, 1.0)
        self.expect(self.look(30.0), 10.0, None)  # 80% would come after the window begins again

    def test_what_was_used_lately_counts_and_not_the_morning(self) -> None:
        self.used((2, 50.0), (1, 50.0), (0.5, 55.0))
        self.expect(self.look(60.0), 10.0, 2.0 if self.ENDS > NOW + 2 * HOUR else None)
        self.expect(self.look(70.0), 20.0, 0.5)

    def test_a_reading_from_just_before_the_last_hour_is_measured_from_when_it_was_made(self) -> None:
        self.used((1.5, 40.0))
        self.expect(self.look(70.0), 20.0, 0.5)

    def test_nothing_to_tell(self) -> None:
        self.used((1.2, 60.0), (0.1, 60.0))
        self.assertIsNone(self.look(60.0))  # it rested for the last hour
        self.assertIsNone(self.look(80.0))  # the limit is reached
        self.assertIsNone(self.look(5.0, NOW + 5 * HOUR - 60))  # the window has just begun
        self.assertIsNone(self.look(5.0, NOW - 60))  # it ended, and nothing was read since

    def test_a_week_goes_by_the_last_day(self) -> None:
        ends = NOW + 72 * HOUR
        for hours_ago, used in ((48, 30.0), (24, 40.0), (3, 60.0)):
            pace.note("me", {"weekly": (used, ends)}, now=NOW - hours_ago * HOUR)
        found = pace.pace("me", "weekly", 64.0, ends, 168 * HOUR, 90.0, now=NOW)
        self.expect(found, 1.0, 26.0)

    def test_readings_of_another_window_or_account_do_not_count(self) -> None:
        pace.note("me", {"five_hour": (70.0, self.ENDS - 5 * HOUR)}, now=NOW - 4 * HOUR)
        pace.note("other", {"five_hour": (59.0, self.ENDS)}, now=NOW - 2 * HOUR)
        self.expect(self.look(60.0), 20.0, 1.0)

    def test_what_the_provider_gives_back_begins_again_and_a_rounding_does_not(self) -> None:
        self.used((2, 50.0), (1.1, 49.4))
        self.assertEqual([used for _, used in json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"]], [50.0])
        self.used((1, 10.0))
        self.assertEqual([used for _, used in json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"]], [10.0])
        self.expect(self.look(20.0), 10.0, None)

    def test_a_reading_keeps_the_time_at_which_it_was_read(self) -> None:
        pace.note("me", {"five_hour": (20.0, self.ENDS)}, now=NOW, read_at=NOW - HOUR)
        self.assertEqual(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"], [[NOW - HOUR, 20.0]])

    def test_an_old_reading_changes_nothing_and_the_other_windows_go_on(self) -> None:
        weekly_ends = NOW + 72 * HOUR
        pace.note("me", {"five_hour": (50.0, self.ENDS), "weekly": (40.0, weekly_ends)}, now=NOW - 2 * HOUR)
        pace.note("me", {"weekly": (45.0, weekly_ends)}, now=NOW - HOUR)
        pace.note("me", {"five_hour": (55.0, self.ENDS), "weekly": (20.0, weekly_ends)}, now=NOW, read_at=NOW - 90 * 60)
        kept = json.loads(self.kept().read_text(encoding="utf-8"))
        self.assertEqual(kept["five_hour"]["seen"], [[NOW - 2 * HOUR, 50.0], [NOW - 90 * 60, 55.0]])
        self.assertEqual(kept["weekly"]["seen"], [[NOW - 2 * HOUR, 40.0], [NOW - HOUR, 45.0]])

    def test_quota_given_back_begins_again_with_the_time_at_which_it_was_read(self) -> None:
        pace.note("me", {"five_hour": (50.0, self.ENDS)}, now=NOW - 2 * HOUR)
        pace.note("me", {"five_hour": (10.0, self.ENDS)}, now=NOW, read_at=NOW - HOUR)
        self.assertEqual(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"], [[NOW - HOUR, 10.0]])

    def test_an_old_reading_does_not_replace_a_window_that_began_since(self) -> None:
        pace.note("me", {"five_hour": (5.0, self.ENDS + 5 * HOUR)}, now=NOW - 60)  # after a free reset
        pace.note("me", {"five_hour": (90.0, self.ENDS)}, now=NOW, read_at=NOW - HOUR)
        self.assertEqual(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"], {"resets_at": self.ENDS + 5 * HOUR, "seen": [[NOW - 60, 5.0]]})

    def test_what_was_kept_while_the_clock_was_ahead_is_not_waited_for(self) -> None:
        pace.note("me", {"five_hour": (30.0, self.ENDS)}, now=NOW + 1800)
        pace.note("me", {"five_hour": (31.0, self.ENDS)}, now=NOW, read_at=NOW)
        self.assertEqual(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"], [[NOW, 31.0]])

    def test_the_list_stays_short(self) -> None:
        self.used(*((2 - n / 1000, 40.0) for n in range(1000)))
        self.assertLess(len(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"]), 10)
        with mock.patch.object(pace, "MAX_READINGS", 5):
            self.used(*((0.9 - n / 100, 41.0 + n) for n in range(20)))
        self.assertEqual(len(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"]), 5)

    def test_a_damaged_file_is_no_history(self) -> None:
        self.used((1, 50.0))
        for text in ("{", "[]", '{"five_hour": 3}', '{"five_hour": {"resets_at": "x", "seen": []}}', json.dumps({"five_hour": {"resets_at": self.ENDS, "seen": [3, [1], ["a", "b"], None]}})):
            with self.subTest(text=text):
                self.kept().write_text(text, encoding="utf-8")
                self.expect(self.look(60.0), 20.0, 1.0)
        self.used((0.5, 55.0))
        self.assertEqual(len(json.loads(self.kept().read_text(encoding="utf-8"))["five_hour"]["seen"]), 1)


class TestReadings(PaceCase):
    def test_the_orchestrator_keeps_when_the_quota_was_read(self) -> None:
        h = Harness(self.root, implement_then_approve, claude_5h=12.0)
        h.clock = NOW + 60  # what Claude keeps is of a minute ago
        with mock.patch.object(pace, "note") as note:
            h.ov.quotas()
        calls = [call for call in note.call_args_list if call.args[1].get("five_hour") == (12.0, NOW + HOUR)]
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0].kwargs["now"], calls[0].kwargs["read_at"]), (NOW + 60, NOW))

    def test_what_claude_says_in_a_turn_is_a_reading(self) -> None:
        accounts.keep_usage("me", {"five_hour": {"utilization": 0.07, "resetsAt": NOW + HOUR}, "seven_day": {"utilization": 0.5, "resetsAt": NOW + 9 * HOUR}}, now=NOW)
        kept = json.loads(self.kept().read_text(encoding="utf-8"))
        self.assertEqual({name: window["seen"] for name, window in kept.items()}, {"five_hour": [[NOW, 7.0]], "weekly": [[NOW, 50.0]]})

    def test_a_status_line_that_repeats_an_old_number_does_not_lower_it(self) -> None:
        home = self.root / "claude"
        home.mkdir()
        accounts.keep_usage(str(home), {"seven_day": {"utilization": 0.08, "resetsAt": NOW + 9 * HOUR}}, now=NOW - 60)
        for used, ends, read in ((3, NOW + 9 * HOUR, 8.0), (9, NOW + 9 * HOUR, 9.0), (3, NOW + 99 * HOUR, 3.0)):
            (home / "usage.json").write_text(json.dumps({"five_hour": None, "seven_day": {"used_percentage": used, "resets_at": ends}, "updated_at": NOW}), encoding="utf-8")
            weekly = read_claude_quota(home, now=NOW).weekly
            self.assertEqual(weekly and round(weekly.used_pct, 3), read)


class TestInThePanel(PanelCase):
    def test_the_page_gets_it_and_the_readings_are_kept(self) -> None:
        h = Harness(self.root, implement_then_approve, claude_5h=10.0)
        self.open_panel(h.repo)
        now = time.time()
        usage = {"five_hour": {"used_percentage": 60.0, "resets_at": now + 2 * HOUR}, "seven_day": {"used_percentage": 12.0, "resets_at": now + 84 * HOUR}, "updated_at": now}
        home = self.root / "home" / ".claude"
        home.mkdir(parents=True, exist_ok=True)
        (home / "usage.json").write_text(json.dumps(usage), encoding="utf-8")
        claude = next(a for a in self.get("overview")["agents"] if a["name"] == "claude")["quota"]
        self.assertAlmostEqual(claude["five_hour"]["pace"]["limit_at"], now + HOUR, delta=60)
        self.assertEqual((round(claude["weekly"]["pace"]["per_hour"], 2), claude["weekly"]["pace"]["limit_at"]), (0.14, None))
        self.assertTrue(list((self.root / "state" / "overseer" / "usage").glob("*.pace.json")))
        # Between two turns the last reading gets old. What it told still holds, and the page says that it is old.
        (home / "usage.json").write_text(json.dumps({**usage, "updated_at": now - 1200}), encoding="utf-8")
        self.open_panel(h.repo)
        claude = next(a for a in self.get("overview")["agents"] if a["name"] == "claude")["quota"]
        self.assertTrue(claude["stale"])
        self.assertAlmostEqual(claude["five_hour"]["pace"]["limit_at"], now + HOUR, delta=60)


if __name__ == "__main__":
    unittest.main()
