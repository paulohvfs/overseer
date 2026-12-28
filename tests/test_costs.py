"""What a turn takes from a quota: how it is measured, who gets the work by it, and who only reviews for lack of room."""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import tempfile
import time
import unittest
from typing import Dict, List, Optional, Tuple
from unittest import mock

from overseer import costs, pace, quotas
from overseer.costs import Cost, Turn
from overseer.providers import ProviderResult
from overseer.quotas import ProviderQuota, WindowQuota
from overseer.router import select_provider, slower
from overseer.words import why

from .helpers import NOW, Harness, implement_then_approve, reply, write_claude_quota, write_codex_quota
from .test_panel import PanelCase

HOUR = 3600.0
DAY = 24 * HOUR


class CostsCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.measured = 0


class TestMeasuring(CostsCase):
    ENDS = {"five_hour": NOW + 2 * HOUR, "weekly": NOW + 3 * DAY}

    def took(self, job: str, five_hour: float, weekly: float) -> None:
        before = {name: (10.0, ends) for name, ends in self.ENDS.items()}
        after = {"five_hour": (10.0 + five_hour, self.ENDS["five_hour"]), "weekly": (10.0 + weekly, self.ENDS["weekly"])}
        began = NOW + self.measured * 120
        self.measured += 1
        costs.learn("me", Turn(job, before, began, began + 60), after)

    def test_it_is_the_average_of_each_job(self) -> None:
        for used in (4, 8):
            self.took("build", used, 1)
        self.took("review", 3, 0.5)
        found = costs.usual("me")
        self.assertEqual((found["build"].five_hour, found["review"].five_hour), (6.0, 3.0))
        self.assertEqual(costs.usual("somebody else"), {})

    def test_a_week_that_is_told_in_whole_percents_is_worked_out_from_the_5_hours(self) -> None:
        for weekly in (0, 0, 1, 0):  # 12% of the 5 hours and 1% of the week
            self.took("build", 3, weekly)
        for _ in range(4):
            self.took("review", 1.5, 0)
        found = costs.usual("me")
        self.assertAlmostEqual(found["build"].weekly or 0, 3 * 1 / 18)
        self.assertAlmostEqual(found["review"].weekly or 0, 1.5 * 1 / 18)

    def test_when_a_turn_began_is_kept(self) -> None:
        costs.learn("me", Turn("build", {"five_hour": (10.0, 1000)}, 10, 110), {"five_hour": (12.0, 1000)})
        costs.ended("me", "review", 210, began=150)
        self.assertEqual(costs._turns("me")[0]["began"], 10)
        self.assertEqual(costs._kept("me", "ended")[0]["began"], 150)

    def test_two_turns_at_the_same_time_share_what_they_took(self) -> None:
        for job, began, ended in (("build", 0, 100), ("review", 50, 150)):
            costs._keep("me", "turns", {"job": job, "at": ended, "began": began, "did": True, "five_hour": 6.0})
        found = costs.usual("me")
        self.assertEqual((found["build"].five_hour, found["review"].five_hour), (4.5, 4.5))

    def test_a_turn_that_only_ended_counts_for_the_sharing(self) -> None:
        costs._keep("me", "turns", {"job": "build", "at": 100, "began": 0, "did": True, "five_hour": 6.0})
        costs.ended("me", "review", 150, began=50)
        self.assertEqual(costs.usual("me")["build"].five_hour, 4.5)

    def test_the_same_turn_is_not_two_for_the_sharing(self) -> None:
        measured = {"job": "build", "at": 100, "began": 0, "did": True, "five_hour": 6.0}
        costs._keep("me", "turns", measured)
        costs._keep("me", "ended", {"job": "build", "at": 100, "began": 0})
        costs._keep("me", "turns", {"job": "review", "at": 150, "began": 50, "did": True, "five_hour": 6.0})
        self.assertEqual(costs.usual("me")["build"].five_hour, 4.5)

    def test_turns_of_an_older_version_do_not_count_for_the_sharing(self) -> None:
        costs._keep("me", "ended", {"job": "build", "at": 100})
        costs._keep("me", "turns", {"job": "review", "at": 150, "began": 50, "did": True, "five_hour": 6.0})
        self.assertEqual(costs.usual("me")["review"].five_hour, 6.0)

    def test_the_week_keeps_the_measured_ratio_to_the_5_hours(self) -> None:
        for job, began, ended, weekly in (("build", 0, 100, 1.0), ("review", 50, 150, 3.0)):
            costs._keep("me", "turns", {"job": job, "at": ended, "began": began, "did": True, "five_hour": 6.0, "weekly": weekly})
        costs._keep("me", "ended", {"job": "build", "at": 200, "began": 100})
        found = costs.usual("me")
        self.assertEqual((found["build"].five_hour, found["review"].five_hour), (4.5, 3.0))
        self.assertAlmostEqual(found["build"].weekly or 0, 1.5)
        self.assertAlmostEqual(found["review"].weekly or 0, 1.0)

    def test_what_an_older_version_measured_counts_until_there_is_enough(self) -> None:
        for n in range(costs.KEPT_TURNS):  # it also kept the turns that did nothing
            costs._keep("me", "turns", {"job": "build", "at": NOW + n, "five_hour": 1.0, "weekly": 0.0})
        for _ in range(costs.ENOUGH_TURNS - 1):
            self.took("build", 11, 1)
        self.assertEqual(costs.usual("me")["build"].five_hour, 3.0)  # 16 of 1, and 4 of 11
        self.took("build", 11, 1)
        self.assertEqual(costs.usual("me")["build"].five_hour, 11.0)

    def test_turns_that_took_nothing_that_shows_say_nothing(self) -> None:
        self.took("build", 0, 0)
        self.assertEqual(costs.usual("me"), {})

    def test_the_last_ones_count(self) -> None:
        for _ in range(costs.KEPT_TURNS):
            self.took("build", 50, 5)
        self.took("review", 2, 1)
        for _ in range(costs.KEPT_TURNS):
            self.took("build", 4, 1)
        found = costs.usual("me")
        self.assertEqual((found["build"].five_hour, found["review"].five_hour), (4.0, 2.0))

    def test_only_a_window_that_stayed_the_same_can_be_compared(self) -> None:
        def taken(before: Tuple[float, float], after: Tuple[float, float]) -> Optional[Cost]:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tempfile.mkdtemp(dir=self.root)}):
                costs.learn("me", Turn("build", {"five_hour": before}, NOW, NOW + 600), {"five_hour": after})
                return costs.usual("me").get("build")

        self.assertEqual(taken((20, NOW + HOUR), (25, NOW + HOUR + 30)), Cost(5.0, None))
        self.assertIsNone(taken((20, NOW + 300), (5, NOW + 5 * HOUR)))  # a new one began in the middle
        self.assertIsNone(taken((20, NOW + HOUR), (5, NOW + HOUR)))  # given back
        self.assertEqual(taken((20, NOW - 60), (5, NOW + 5 * HOUR)), Cost(5.0, None))  # over before the turn


def quota(name: str, used_5h: float, used_wk: float, build: Optional[float] = None, build_wk: Optional[float] = None, **more: object) -> ProviderQuota:
    found: Dict[str, Cost] = {"build": Cost(build, build_wk)} if build or build_wk else {}
    status = "available" if used_5h < 80 and used_wk < 90 else "limit_reached"
    return ProviderQuota(name, status, WindowQuota(used_5h, NOW + 2 * HOUR), WindowQuota(used_wk, NOW + 3 * DAY), costs=found, **more)  # type: ignore[arg-type]


def builder(*quotas: ProviderQuota) -> Optional[str]:
    return select_provider("implement", {q.provider: q for q in quotas}, now=NOW).provider


class TestWhoGetsTheWork(unittest.TestCase):
    def test_the_one_with_room_for_the_most_builds_and_not_with_the_most_left(self) -> None:
        self.assertEqual(builder(quota("claude", 30, 40), quota("codex", 30, 20)), "codex")
        self.assertEqual(builder(quota("claude", 30, 40, 3, 0.2), quota("codex", 30, 20, 6, 0.9)), "claude")

    def test_the_reason_tells_what_a_build_takes(self) -> None:
        told = select_provider("implement", {"codex": quota("codex", 30, 20, 6, 0.9)}, now=NOW).reason
        self.assertRegex(told, r"^5h\+weekly balanced \(.*build=0\.9% of wk\)")

    def test_one_that_was_not_measured_yet_counts_as_the_others(self) -> None:
        self.assertEqual(builder(quota("claude", 30, 40, 3, 0.2), quota("codex", 30, 20)), "codex")
        self.assertEqual(builder(quota("claude", 30, 10, 3, 0.2), quota("codex", 30, 20)), "claude")

    def test_reviews_go_by_what_a_review_takes(self) -> None:
        quotas = {"claude": quota("claude", 30, 40), "codex": quota("codex", 30, 20), "antigravity": quota("antigravity", 30, 20)}
        quotas["claude"].costs, quotas["codex"].costs = {"review": Cost(2.0, 0.1), "build": Cost(9.0, 9.0)}, {"review": Cost(4.0, 0.6)}
        self.assertEqual(select_provider("review", quotas, implementer_provider="antigravity", now=NOW).provider, "claude")


class TestEachGetsAPart(CostsCase):
    def turns(self, job: str, *quotas: ProviderQuota, count: int = 40) -> List[str]:
        """Who gets the next turns of this job, one after the other."""
        got: List[str] = []
        for at in range(count):
            name = select_provider("implement" if job == "build" else "review", {q.provider: q for q in quotas}, now=NOW).provider or ""
            next(q for q in quotas if q.provider == name).lately.setdefault(job, []).append(NOW + at)
            got.append(name)
        return got

    def test_as_large_as_the_turns_that_it_has_room_for(self) -> None:
        for job in ("build", "review"):
            got = self.turns(job, quota("codex", 0, 25), quota("opencode", 0, 75))
            self.assertEqual(got[0], "codex")
            self.assertIn(got[20:].count("opencode"), (4, 5), got)  # one in four

    def test_what_a_turn_takes_counts(self) -> None:
        self.assertEqual(self.turns("build", quota("claude", 0, 50, 3, 0.1), quota("codex", 0, 50, 9, 0.4))[20:].count("codex"), 4)

    def test_one_that_never_worked_gets_a_turn_soon(self) -> None:
        busy, new = quota("codex", 0, 25), quota("opencode", 0, 75)
        busy.lately = {"review": [NOW - 60 * n for n in range(20)], "build": [NOW]}
        self.assertEqual(self.turns("review", busy, new, count=1), ["opencode"])

    def test_one_whose_builds_take_nearly_all_that_it_has_gets_none(self) -> None:
        self.assertNotIn("antigravity", self.turns("build", quota("claude", 0, 50, 3, 0.2), quota("antigravity", 0, 10, 75, 19)))

    def test_one_whose_quota_is_not_known_comes_after_all_others(self) -> None:
        self.assertEqual(set(self.turns("build", quota("claude", 0, 10), ProviderQuota("zeta", "no_data"))), {"claude"})

    def test_the_reason_says_that_it_is_its_turn(self) -> None:
        busy, new = quota("codex", 0, 25), quota("opencode", 0, 75)
        self.assertRegex(select_provider("implement", {"codex": busy, "opencode": new}, now=NOW).reason, r"^5h\+weekly balanced")
        busy.lately = {"build": [NOW - 60 * n for n in range(9)]}
        told = select_provider("implement", {"codex": busy, "opencode": new}, now=NOW).reason
        self.assertRegex(told, r"^5h\+weekly shared \(.*wk=75%")
        self.assertEqual(why(told), "each gets a part of the work, and it is its turn")

    def test_the_last_turns_are_kept_also_when_nobody_tells_what_they_took(self) -> None:
        for at in range(costs.KEPT_TURNS + 5):
            costs.ended("me", "review", NOW + at)
        costs.ended("me", "build", NOW, began=NOW - 60)
        costs.learn("me", Turn("build", {"five_hour": (10.0, NOW + HOUR)}, NOW - 60, NOW), {"five_hour": (12.0, NOW + HOUR)})  # the same one
        found = costs.lately("me")
        self.assertEqual((found["build"], len(found["review"]), found["review"][-1]), ([NOW], costs.KEPT_TURNS, NOW + costs.KEPT_TURNS + 4))
        self.assertEqual(costs.usual("me")["build"].five_hour, 2.0)
        self.assertEqual(costs.lately("somebody else"), {})


class TestHowLongTurnsTake(CostsCase):
    def test_it_is_the_middle_one_of_enough_turns(self) -> None:
        for n, took in enumerate((60, 90, 3600)):
            self.assertEqual(costs.seconds("me"), {})
            began = NOW + 5000 * n
            costs.ended("me", "build", began + took, began=began)
            costs.learn("me", Turn("build", {"five_hour": (10.0, NOW + 9 * HOUR)}, began, began + took), {"five_hour": (12.0, NOW + 9 * HOUR)})  # the same one
        costs.ended("me", "review", NOW)  # an older version did not say when it began
        self.assertEqual(costs.seconds("me"), {"build": 90.0})

    def test_slow_is_more_than_twice_as_long_as_the_quickest_that_can_work_now(self) -> None:
        def those(**took: float) -> Dict[str, ProviderQuota]:
            return {name: quota(name, 0, 10, seconds={"build": seconds}) for name, seconds in took.items()}

        self.assertEqual(slower(those(claude=100, codex=90, devin=800, opencode=180), "build"), {"devin"})
        self.assertEqual(slower(those(devin=800), "build"), set())
        self.assertEqual(slower({**those(claude=300, devin=800), "codex": quota("codex", 95, 10, seconds={"build": 90}), "opencode": quota("opencode", 0, 10)}, "build"), {"devin"})
        self.assertEqual(slower(those(claude=100, devin=800), "review"), set())


class TestRoomForReviewsOnly(unittest.TestCase):
    def test_from_where_a_build_would_go_past_a_limit(self) -> None:
        for used, week, until in ((73, 20, None), (75, 20, NOW + 2 * HOUR), (30, 89.5, NOW + 3 * DAY), (75, 89.5, NOW + 3 * DAY)):
            self.assertEqual(quota("codex", used, week, 6, 0.9).reviews_only_until(), until, (used, week))
        self.assertIsNone(quota("codex", 85, 20, 6, 0.9).reviews_only_until())  # no reviews either
        self.assertIsNone(quota("codex", 79, 20).reviews_only_until())  # nobody knows what a build takes

    def test_one_whose_builds_take_a_whole_window_builds_in_a_new_one(self) -> None:
        self.assertIsNone(quota("antigravity", 5, 8, 96, 24).reviews_only_until())
        self.assertEqual(quota("antigravity", 15, 8, 96, 24).reviews_only_until(), NOW + 2 * HOUR)

    def test_somebody_else_builds_and_it_still_reviews(self) -> None:
        dear, other = quota("antigravity", 30, 5, 60, 0.1), quota("claude", 60, 60, 3, 0.2)
        self.assertEqual(builder(dear, other), "claude")
        self.assertEqual(select_provider("review", {"antigravity": dear, "claude": other}, implementer_provider="claude", now=NOW).provider, "antigravity")

    def test_with_nobody_else_it_builds(self) -> None:
        dear = quota("antigravity", 30, 5, 60, 0.1)
        self.assertEqual(builder(dear), "antigravity")
        self.assertEqual(builder(dear, quota("claude", 85, 60, 3, 0.2)), "antigravity")
        self.assertEqual(builder(dear, ProviderQuota("zeta", "no_data")), "antigravity")


class TestInARun(CostsCase):
    def test_the_turns_of_a_run_are_measured(self) -> None:
        used = {"codex": 15.0, "antigravity": 10.0}

        def works(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            used[provider] += 7 if role == "implement" else 4
            write_codex_quota(h.home, used["codex"], 21.0)
            written = h.home / ".codex" / "sessions" / "s.jsonl"
            when = datetime.datetime.fromtimestamp(h.clock + 100, datetime.timezone.utc).isoformat()
            written.write_text(json.dumps({"timestamp": when, **json.loads(written.read_text(encoding="utf-8"))}) + "\n", encoding="utf-8")
            h.agy = (used["antigravity"], 76.0)
            h.clock += 120
            return implement_then_approve(h, provider, role, prompt, out)

        h = Harness(self.root, works)
        h.run(max_steps=2)
        self.assertEqual(h.calls[:2], [("codex", "implement"), ("antigravity", "review")])
        found = {name: q.costs for name, q in h.ov.quotas(wait=True).items()}
        self.assertEqual(found["codex"]["build"].five_hour, 7.0)
        self.assertNotIn("review", found["codex"])
        self.assertEqual(found["antigravity"]["review"].five_hour, 4.0)
        self.assertEqual(found["claude"], {})
        did = {name: {job: len(times) for job, times in q.lately.items()} for name, q in h.ov.quotas(wait=True).items()}
        self.assertEqual((did["codex"]["build"], did["antigravity"]["review"], did["claude"]), (1, 1, {}))


    def test_a_turn_that_only_waits_for_the_user_is_not_what_a_build_takes(self) -> None:
        used, asks = [15.0], [False]

        def works(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            used[0] += 1
            write_codex_quota(h.home, used[0], 21.0)
            h.clock += 120
            if asks[0]:
                h.ov.decisions.items_path.write_text('[{"id": "beam", "title": "Which beam?"}]', encoding="utf-8")
            return reply(provider, role, out, "OVERSEER_NEXT: PAUSE_FOR_USER: which beam?\n")

        h = Harness(self.root, works)
        for asks[0], turns in ((False, 0), (True, 1), (True, 1)):  # one that asks something did its work, and the next one finds it there
            with self.subTest(asks=asks[0], turns=turns):
                h.run(max_steps=1)
                self.assertEqual(h.calls[-1], ("codex", "implement"))
                self.assertEqual(len(h.ov.quotas(wait=True)["codex"].lately.get("build", [])), turns)


class TestInThePanel(PanelCase):
    def seen(self, h: Harness, name: str) -> Dict[str, object]:
        self.open_panel(h.repo)
        return next(a for a in self.get("overview")["agents"] if a["name"] == name)

    def test_the_page_tells_until_when_one_only_reviews(self) -> None:
        h = Harness(self.root, implement_then_approve, claude_5h=10.0)
        now, home = time.time(), (self.root / "home").resolve()
        write_claude_quota(home, 70.0, 30.0)
        before = {"five_hour": (10.0, now + HOUR)}
        costs.learn(str(home / ".claude"), Turn("build", before, now - 60, now), {"five_hour": (40.0, now + HOUR)})
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([h.env["PATH"], os.environ["PATH"]])}):
            self.assertEqual(self.seen(h, "claude")["no_builds_until"], NOW + HOUR)
            self.assertIsNone(self.seen(h, "codex")["no_builds_until"])
            write_codex_quota(home, 95.0, 20.0)  # now nobody else can build, so it does
            self.assertIsNone(self.seen(h, "claude")["no_builds_until"])


class TestEvenUse(unittest.TestCase):
    def test_it_reaches_the_limit_at_the_reset(self) -> None:
        def even(left: float) -> Optional[float]:
            return pace.even_use(NOW + left * HOUR, 5 * HOUR, 80.0, now=NOW)

        self.assertEqual([even(left) for left in (4, 2.5, 1.25)], [16.0, 40.0, 60.0])
        self.assertIsNone(even(-1))  # nothing is known of the new window
        self.assertIsNone(even(6))

    def test_nothing_is_said_of_a_window_that_has_just_begun(self) -> None:
        self.assertIsNone(pace.even_use(NOW + 5 * HOUR - 540, 5 * HOUR, 80.0, now=NOW))
        self.assertIsNotNone(pace.even_use(NOW + 5 * HOUR - 660, 5 * HOUR, 80.0, now=NOW))
        self.assertIsNone(pace.even_use(NOW + 165 * HOUR, 168 * HOUR, 90.0, now=NOW))

    def test_a_reset_that_agy_did_not_tell_is_no_deficit(self) -> None:
        told = {"command": {"data": {"groups": [{"name": "Gemini", "buckets": [{"window": "5h", "remaining_fraction": 0.7}]}]}}}
        five_hour, _ = quotas.parse_agy_usage_json(json.dumps(told), NOW)
        assert five_hour is not None
        self.assertIsNone(pace.even_use(five_hour.resets_at, 5 * HOUR, 80.0, now=NOW + 60))


if __name__ == "__main__":
    unittest.main()
