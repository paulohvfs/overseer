"""How old usage data counts when a provider is chosen."""

from __future__ import annotations

import io
import json
import pathlib
import subprocess
import tempfile
import unittest
from typing import Dict, List, Tuple

from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.quotas import ProviderQuota, collect_all_quotas, read_antigravity_quota, read_claude_quota

from tests.helpers import NOW, RecordingAdapter, agy_json, init_repo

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

        return read_antigravity_quota(env={"HOME": home}, cache_path=self.cache, now=now, runner=runner, **options)  # type: ignore[arg-type]

    def test_a_failed_query_is_not_repeated_for_a_minute(self) -> None:
        for n, failure in enumerate((subprocess.TimeoutExpired("agy", 20), (1, ""))):
            with self.subTest(failure=failure):
                start, self.queries = NOW + n * HOUR, 0
                first, second = self.read(start, failure), self.read(start + 10, failure)
                self.assertEqual((first.status, second.reason, self.queries), ("no_data", first.reason, 1))
                self.assertEqual(self.read(start + 20, failure, cooldown_until=start + HOUR).status, "cooldown")
                self.assertEqual(self.read(start + 61, (0, agy_json(5.0, 10.0))).status, "available")
                self.assertEqual(self.queries, 2)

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
                f"cache do futuro servido no lugar da leitura atual (95%): status={q.status} five_hour={q.five_hour}",
            )


if __name__ == "__main__":
    unittest.main()
