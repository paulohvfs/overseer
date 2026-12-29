"""How old usage data counts when a provider is chosen."""

from __future__ import annotations

import io
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Dict, List, Tuple
from unittest import mock

from overseer import quotas
from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.quotas import ProviderQuota, collect_all_quotas, read_asked_quota, read_claude_quota

from tests.helpers import NOW, LoopHarness, RecordingAdapter, agy_json, init_repo, is_running, wait_for

HOUR = 3600.0
DAY = 86400.0


class TestStaleTelemetry(unittest.TestCase):
    def test_week_old_claude_telemetry_does_not_outrank_a_fresh_provider(self) -> None:
        """claude's usage.json is 8 days old, with 88% of a weekly window that ended since; codex has data of
        now, and 90% left."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo = init_repo(root)

            home = root / "home"
            (home / ".claude").mkdir(parents=True)
            written = NOW - 8 * DAY
            (home / ".claude" / "usage.json").write_text(
                json.dumps(
                    {
                        "updated_at": written,
                        "five_hour": {"used_percentage": 70.0, "resets_at": written + 5 * HOUR},
                        "seven_day": {"used_percentage": 88.0, "resets_at": NOW - 1 * DAY},
                    }
                ),
                encoding="utf-8",
            )
            sess = home / ".codex" / "sessions"
            sess.mkdir(parents=True)
            record = {
                "payload": {
                    "rate_limits": {
                        "primary": {"used_percent": 10.0, "window_minutes": 300, "resets_at": NOW + 4 * HOUR},
                        "secondary": {"used_percent": 10.0, "window_minutes": 10080, "resets_at": NOW + 2 * DAY},
                    }
                }
            }
            (sess / "s.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
            fake_bin = root / "bin"
            fake_bin.mkdir()
            for name in ("claude", "codex"):
                exe = fake_bin / name
                exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                exe.chmod(0o755)

            calls: List[Tuple[str, str]] = []
            adapters = {n: RecordingAdapter(n, repo, calls) for n in ("claude", "codex", "antigravity")}
            ov = Overseer(
                OverseerConfig(repo_root=repo),
                out_stream=io.StringIO(),
                home_dir=home,
                base_env={"PATH": str(fake_bin)},
                adapters=adapters,
                agy_usage_runner=lambda _env: (1, ""),
                now_fn=lambda: NOW,
            )
            ov.ask("Implement task 1 of the plan", role="implement")
            self.assertEqual(
                [name for name, _role in calls],
                ["codex"],
            )


class TestClaudeUsageFile(unittest.TestCase):
    """usage.json is written by a script of the user, which may not receive everything every time."""

    FULL = {"used_percentage": 100, "resets_at": NOW + DAY}
    LOW = {"used_percentage": 10, "resets_at": NOW + HOUR}

    def read(self, content: object) -> ProviderQuota:
        with tempfile.TemporaryDirectory() as td:
            text = content if isinstance(content, str) else json.dumps(content)
            (pathlib.Path(td) / "usage.json").write_text(text, encoding="utf-8")
            return read_claude_quota(pathlib.Path(td), now=NOW)

    def test_an_exhausted_window_counts_whatever_the_rest_is(self) -> None:
        for rest in (
            {},
            {"five_hour": None},
            {"five_hour": {**self.LOW, "resets_at": None}},
            {"five_hour": {**self.LOW, "used_percentage": float("nan")}},
            {"five_hour": self.LOW, "updated_at": "2027-01-15T08:00:00Z"},
            {"five_hour": self.LOW, "updated_at": None},
        ):
            with self.subTest(rest=rest):
                quota = self.read({"updated_at": NOW, "seven_day": self.FULL, **rest})
                self.assertEqual((quota.status, quota.eligible), ("limit_reached", False))
                self.assertEqual(quota.stale, "updated_at" in rest)

    def test_a_single_window_with_room_is_known_headroom(self) -> None:
        quota = self.read({"updated_at": NOW, "five_hour": self.LOW})
        self.assertEqual((quota.status, quota.reason), ("available", "5h window at 10%, the only window reported"))

    def test_what_is_no_reading_at_all_is_no_data(self) -> None:
        for content in ("{", "[]", {}, {"five_hour": 5, "seven_day": "x"}, {"seven_day": {**self.FULL, "used_percentage": float("nan")}}):
            with self.subTest(content=content):
                self.assertEqual(self.read(content).status, "no_data")


class TestAgyUsageCache(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.cache = pathlib.Path(td.name) / "cache" / "agy_usage_cache.json"
        self.queries = 0

    def read(self, now: float, answer: object, *, home: str = "/home/me", **options: object) -> ProviderQuota:
        def runner(_env: Dict[str, str]) -> Tuple[int, str]:
            self.queries += 1
            if isinstance(answer, Exception):
                raise answer
            return answer  # type: ignore[return-value]

        return read_asked_quota("antigravity", env={"HOME": home}, cache_path=self.cache, now=now, runner=runner, **options)  # type: ignore[arg-type]

    def test_a_failed_query_is_not_repeated_for_a_minute(self) -> None:
        for n, failure in enumerate((subprocess.TimeoutExpired("agy", 20), (1, ""))):
            with self.subTest(failure=failure):
                start, self.queries = NOW + n * HOUR, 0
                first, second = self.read(start, failure), self.read(start + 10, failure)
                self.assertEqual((first.status, second.reason, self.queries), ("no_data", first.reason, 1))
                self.assertEqual(self.read(start + 20, failure, cooldown_until=start + HOUR).status, "cooldown")
                self.assertEqual(self.read(start + 61, (0, agy_json(5.0, 10.0))).status, "available")
                self.assertEqual(self.queries, 2)

    def renewed(self) -> None:
        """Waits for the query in the background."""
        quotas._refreshes[self.cache].join(30)

    def used(self, quota: ProviderQuota) -> object:
        return quota.five_hour and round(quota.five_hour.used_pct)

    def test_a_turn_takes_the_last_reading_while_a_new_one_is_on_its_way(self) -> None:
        self.read(NOW, (0, agy_json(5.0, 10.0)))
        answer = threading.Event()
        self.addCleanup(answer.set)

        def slow(_env: Dict[str, str]) -> Tuple[int, str]:
            self.queries += 1
            answer.wait(30)
            return 0, agy_json(50.0, 10.0)

        def turn(now: float) -> ProviderQuota:
            return read_asked_quota("antigravity", env={"HOME": "/home/me"}, cache_path=self.cache, now=now, runner=slow, wait=False)

        self.assertEqual([(self.used(q), q.stale) for q in (turn(NOW + 300), turn(NOW + 301))], [(5, False)] * 2)
        answer.set()
        self.renewed()
        self.assertEqual((self.used(turn(NOW + 302)), self.queries), (50, 2))  # the first one, and one in the background
        self.assertEqual(self.used(self.read(NOW + 300 + 601, (0, agy_json(70.0, 10.0)), wait=False)), 70)  # too old: it waits

    def test_a_failed_query_leaves_the_last_reading_for_ten_minutes(self) -> None:
        self.read(NOW, (0, agy_json(5.0, 10.0)))
        for age, failure in ((100, (1, "")), (200, (0, "not json")), (599, OSError("gone"))):
            with self.subTest(age=age):
                quota = self.read(NOW + age, failure)
                self.assertEqual((quota.status, self.used(quota), quota.stale), ("available", 5, True))
        self.assertEqual(self.read(NOW + 601, OSError("gone")).status, "no_data")
        self.assertEqual(self.read(NOW + 700, (0, agy_json(6.0, 10.0))).stale, False)

    def test_an_agy_that_never_answers_holds_up_only_the_first_turn(self) -> None:
        self.read(NOW, subprocess.TimeoutExpired("agy", 20), wait=False)
        answer = threading.Event()

        def hangs(_env: Dict[str, str]) -> Tuple[int, str]:
            answer.wait(30)
            raise subprocess.TimeoutExpired("agy", 20)

        for age in (70, 140):
            quota = read_asked_quota("antigravity", env={"HOME": "/home/me"}, cache_path=self.cache, now=NOW + age, runner=hangs, wait=False)
            self.assertEqual((quota.status, answer.is_set()), ("no_data", False))
        answer.set()
        self.renewed()

    def test_a_turn_does_not_wait_and_who_asks_for_the_numbers_does(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = LoopHarness(pathlib.Path(td))
            clock = [NOW]
            h.ov._now = lambda: clock[0]  # type: ignore[method-assign]
            h.ov.quotas()
            answer = threading.Event()

            def slow(_env: Dict[str, str]) -> Tuple[int, str]:
                answer.wait(30)
                return 0, agy_json(42.0, 75.0)

            h.ov._agy_usage_runner = slow
            clock[0] += 300
            self.assertEqual(h.ov.ask("Do the task").status, "DONE")
            self.assertFalse(answer.is_set())
            answer.set()
            clock[0] += 61
            h.ov._show_quotas(color=False)
            self.assertIn("42%", h.out.getvalue())
            for refresh in quotas._refreshes.values():
                refresh.join(30)

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_a_query_in_the_background_ends_with_overseer(self) -> None:
        """And it is not in the group of the terminal, where the Ctrl+C for a turn would end it."""
        root = self.cache.parent.parent
        agy, told = root / "agy", root / "pid"
        agy.write_text(f"#!/bin/sh\necho $$ > '{told}.new'\nmv '{told}.new' '{told}'\nexec sleep 60\n", encoding="utf-8")
        agy.chmod(0o755)
        self.read(NOW, (0, agy_json(5.0, 10.0)))
        entry = self.cache.read_text(encoding="utf-8")
        script = f"""
import os, pathlib, time
from overseer.quotas import read_asked_quota
q = read_asked_quota("antigravity", env={{"HOME": "/home/me", "PATH": os.environ["PATH"]}}, cache_path=pathlib.Path({str(self.cache)!r}), now={NOW + 300}, binary={str(agy)!r}, wait=False)
told = pathlib.Path({str(told)!r})
while not told.exists():
    time.sleep(0.01)
pid = int(told.read_text())
print(q.status, os.getpgid(pid) == pid)
"""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
        done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual((done.stdout, done.stderr), ("available True\n", ""))
        self.assertTrue(wait_for(lambda: not is_running(int(told.read_text(encoding="utf-8")))))
        self.assertEqual(self.cache.read_text(encoding="utf-8"), entry)  # cut short, it is no reading

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_a_signal_while_overseer_closes_does_not_spare_the_query(self) -> None:
        root = self.cache.parent.parent
        agy, told, asked = root / "agy", root / "pid", root / "asked"
        agy.write_text(f"#!/bin/sh\ntrap 'echo > {asked}' TERM\necho $$ > '{told}.new'\nmv '{told}.new' '{told}'\nn=0\nwhile [ $n -lt 600 ]; do n=$((n+1)); sleep 0.1; done\n", encoding="utf-8")
        agy.chmod(0o755)
        self.read(NOW, (0, agy_json(5.0, 10.0)))
        script = f"""
import os, pathlib, signal, time
from overseer.quotas import read_asked_quota
signal.signal(signal.SIGINT, signal.default_int_handler)  # ignored in what a shell runs in the background
read_asked_quota("antigravity", env={{"HOME": "/home/me", "PATH": os.environ["PATH"]}}, cache_path=pathlib.Path({str(self.cache)!r}), now={NOW + 300}, binary={str(agy)!r}, wait=False)
while not pathlib.Path({str(told)!r}).exists():
    time.sleep(0.01)
"""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
        with subprocess.Popen([sys.executable, "-c", script], env=env, stderr=subprocess.PIPE, text=True) as overseer:
            self.assertTrue(wait_for(asked.exists))
            overseer.send_signal(signal.SIGINT)
            _, err = overseer.communicate(timeout=60)
        pid = int(told.read_text(encoding="utf-8"))
        self.addCleanup(lambda: is_running(pid) and os.kill(pid, signal.SIGKILL))
        self.assertEqual((err, overseer.returncode), ("", 0))
        self.assertTrue(wait_for(lambda: not is_running(pid)))

    def test_a_late_answer_does_not_replace_a_newer_reading(self) -> None:
        now = time.time()
        self.read(now - 300, (0, agy_json(5.0, 10.0)))
        answer = threading.Event()
        self.addCleanup(answer.set)

        def hangs(_env: Dict[str, str]) -> Tuple[int, str]:
            answer.wait(30)
            raise subprocess.TimeoutExpired("agy", 20)

        read_asked_quota("antigravity", env={"HOME": "/home/me"}, cache_path=self.cache, now=now, runner=hangs, wait=False)
        self.assertEqual(self.used(self.read(now + 5, (0, agy_json(95.0, 10.0)))), 95)
        answer.set()
        self.renewed()
        self.assertEqual(self.used(self.read(now + 25, AssertionError("asked again"))), 95)

    def test_a_cache_that_is_no_reading_is_asked_again(self) -> None:
        self.cache.parent.mkdir()
        entry = json.dumps({"home": "/home/me", "raw": agy_json(95.0, 95.0), "fetched_at": 1})
        for name, text in (("an integer that is no float", entry[:-1] + "0" * 400 + "}"), ("a list", "[1]"), ("a nested one", "[" * 100000), ("empty", "")):
            with self.subTest(name):
                self.cache.write_text(text, encoding="utf-8")
                self.assertEqual(self.used(self.read(NOW, (0, agy_json(5.0, 10.0)))), 5)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes")
    def test_a_named_pipe_in_the_place_of_the_cache_does_not_hang(self) -> None:
        self.cache.parent.mkdir()
        os.mkfifo(self.cache)
        reading = threading.Thread(target=self.read, args=(NOW, (0, agy_json(5.0, 10.0))), daemon=True)
        reading.start()
        reading.join(15)
        self.assertFalse(reading.is_alive())
        self.assertTrue(self.cache.is_file())

    def test_a_turn_goes_on_when_no_thread_can_start(self) -> None:
        self.read(NOW, (0, agy_json(5.0, 10.0)))
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertEqual(self.used(self.read(NOW + 300, (0, agy_json(50.0, 10.0)), wait=False)), 5)
        self.read(NOW + 301, (0, agy_json(50.0, 10.0)), wait=False)
        self.renewed()
        self.assertEqual(self.used(self.read(NOW + 302, AssertionError("asked again"))), 50)

    def test_a_reading_is_of_one_account(self) -> None:
        self.read(NOW, (0, agy_json(95.0, 95.0)), home="/home/work")
        self.assertEqual(self.read(NOW + 1, (0, agy_json(5.0, 10.0))).status, "available")

    def test_an_entry_of_an_older_version_is_asked_again(self) -> None:
        self.cache.parent.mkdir()
        self.cache.write_text(json.dumps({"fetched_at": NOW, "raw": agy_json(95.0, 95.0)}), encoding="utf-8")
        self.assertEqual(self.read(NOW + 1, (0, agy_json(5.0, 10.0))).status, "available")

    def test_cache_stamped_in_the_future_is_not_served(self) -> None:
        """The cache is good for 60 s. The clock was one hour ahead when the entry was written, and was put
        right."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo = root / "repo"
            repo.mkdir()
            config = OverseerConfig(repo_root=repo)
            common = dict(home_dir=root / "home", cache_dir=root / "cache", provider_envs={})
            first = collect_all_quotas(config, now=NOW + HOUR, agy_runner=lambda _env: (0, agy_json(5.0, 10.0)), **common)
            self.assertEqual(first["antigravity"].status, "available")
            second = collect_all_quotas(config, now=NOW, agy_runner=lambda _env: (0, agy_json(95.0, 95.0)), **common)
            q = second["antigravity"]
            self.assertFalse(
                q.eligible,
                f"the entry of the future was served instead of the reading of now (95%): status={q.status} five_hour={q.five_hour}",
            )


if __name__ == "__main__":
    unittest.main()
