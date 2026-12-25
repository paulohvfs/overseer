"""Rules that hold the quota reading and the routing together: what an unmeasured, a half-measured and
an outdated provider are worth. Synthetic data only; no agent process is started."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from overseer.config import OverseerConfig, ProviderSettings
from overseer.preflight import PreflightReport, run_preflight
from overseer.providers import ADAPTER_REGISTRY, ProviderAdapter
from overseer.quotas import ProviderQuota, WindowQuota, collect_all_quotas, format_quota_line
from overseer.router import select_provider
from overseer.ui import format_colored_quota_row, format_compact_quota_row

from tests.helpers import NOW

HOUR = 3600.0
DAY = 86400.0


def _measured(name: str, used_5h: float, used_wk: float, *, status: str = "available") -> ProviderQuota:
    return ProviderQuota(name, status, WindowQuota(used_5h, NOW + HOUR), WindowQuota(used_wk, NOW + 6 * DAY))


class TestUnmeasuredProviderInRouting(unittest.TestCase):
    def test_any_measured_provider_with_quota_comes_first(self) -> None:
        quotas = {"zeta": ProviderQuota("zeta", "no_data", reason="r"), "codex": _measured("codex", 79.0, 89.0)}
        self.assertEqual(select_provider("implement", quotas, now=NOW).provider, "codex")

    def test_an_agent_is_back_when_nothing_holds_it_any_more(self) -> None:
        full = _measured("antigravity", 100.0, 50.0, status="cooldown")
        full.cooldown_until = NOW + HOUR / 2
        self.assertEqual(full.back_at(NOW), NOW + HOUR)
        rested = _measured("claude", 10.0, 95.0, status="limit_reached")
        self.assertEqual(rested.back_at(NOW), NOW + 6 * DAY)
        self.assertEqual(select_provider("implement", {"antigravity": full, "claude": rested}, now=NOW).earliest_reset, NOW + HOUR)

    def test_measured_provider_with_only_a_short_window_still_comes_first(self) -> None:
        short_only = ProviderQuota("codex", "available", WindowQuota(10.0, NOW + HOUR), None)
        quotas = {"zeta": ProviderQuota("zeta", "no_data", reason="r"), "codex": short_only}
        self.assertEqual(select_provider("implement", quotas, now=NOW).provider, "codex")

    def test_it_is_chosen_when_the_others_are_over_their_limits_and_the_reason_says_why(self) -> None:
        quotas = {
            "claude": ProviderQuota("claude", "no_data", reason="no recent quota telemetry"),
            "codex": _measured("codex", 95.0, 20.0, status="limit_reached"),
        }
        decision = select_provider("implement", quotas, now=NOW)
        self.assertEqual(decision.provider, "claude")
        self.assertIn("telemetry", decision.reason)
        self.assertNotIn("balanced", decision.reason)

    def test_it_can_cross_review(self) -> None:
        quotas = {"claude": ProviderQuota("claude", "no_data"), "codex": _measured("codex", 10.0, 10.0)}
        decision = select_provider("review", quotas, implementer_provider="codex", now=NOW)
        self.assertEqual((decision.provider, decision.cross_review), ("claude", True))


class TestHeadroom(unittest.TestCase):
    def test_window_that_reset_after_the_reading_counts_as_a_whole_window_ahead(self) -> None:
        q = ProviderQuota("codex", "available", None, WindowQuota(0.0, NOW - DAY))
        self.assertAlmostEqual(q.headroom_per_hour(NOW), 100.0 / 168.0)


class TestReaders(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        (self.root / "repo").mkdir()

    def _collect(self, **kwargs: Any) -> Dict[str, ProviderQuota]:
        options: Dict[str, Any] = dict(provider_envs={}, agy_runner=lambda _env: (1, ""))
        options.update(kwargs)
        return collect_all_quotas(
            OverseerConfig(repo_root=self.root / "repo"), home_dir=self.root / "home", now=NOW, **options
        )

    def _codex(self, *rate_limits: Dict[str, Any]) -> ProviderQuota:
        sessions = self.root / "home" / ".codex" / "sessions"
        sessions.mkdir(parents=True)
        lines = [json.dumps({"payload": {"rate_limits": r}}) for r in rate_limits]
        (sessions / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self._collect()["codex"]

    def test_unreadable_agy_usage_does_not_lift_a_cooldown(self) -> None:
        def broken(_env: Dict[str, str]) -> Tuple[int, str]:
            raise OSError("no such file")

        for label, runner in (("exit code", lambda _env: (1, "")), ("exception", broken), ("garbage", lambda _env: (0, "?"))):
            with self.subTest(failure=label):
                q = self._collect(agy_runner=runner, cooldowns={"antigravity": NOW + 60})["antigravity"]
                self.assertEqual((q.status, q.eligible), ("cooldown", False))

    def test_codex_record_without_any_window_is_not_a_reading(self) -> None:
        reading = {
            "primary": {"used_percent": 30.0, "window_minutes": 300, "resets_at": NOW + HOUR},
            "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": NOW + DAY},
        }
        q = self._codex(reading, {"primary": None, "secondary": None})
        assert q.five_hour is not None and q.weekly is not None
        self.assertEqual((q.five_hour.used_pct, q.weekly.used_pct), (30.0, 40.0))

    def test_codex_window_without_reset_time_does_not_discard_the_other_one(self) -> None:
        q = self._codex(
            {
                "primary": {"used_percent": 0.0, "window_minutes": 300, "resets_at": None},
                "secondary": {"used_percent": 95.0, "window_minutes": 10080, "resets_at": NOW + DAY},
            }
        )
        self.assertEqual(q.status, "limit_reached")

    def test_limit_reason_names_the_real_length_of_the_window(self) -> None:
        q = self._codex(
            {"primary": {"used_percent": 97.0, "window_minutes": 43200, "resets_at": NOW + 20 * DAY}, "secondary": None}
        )
        self.assertIn("30-day window at 97%", q.reason)

    def test_usage_is_shown_under_the_real_length_of_each_window(self) -> None:
        for short, long, labels in ((300, 10080, ("5h", "wk")), (None, None, ("5h", "wk")), (180, 43200, ("3h", "30d"))):
            q = ProviderQuota("codex", "available", WindowQuota(10.0, NOW + HOUR, short), WindowQuota(20.0, NOW + DAY, long))
            for row in (format_quota_line(q, NOW), format_colored_quota_row(q, NOW, color=False), format_compact_quota_row(q, NOW, color=False)):
                with self.subTest(short=short, long=long, row=row):
                    self.assertRegex(row, rf" {labels[0]} \D*10%.* {labels[1]} \D*20%")


class _CustomAdapter(ProviderAdapter):
    name = "my-agent"

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        raise AssertionError("the preflight must not start the agent")


class TestCustomProviderInPreflight(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        patcher = mock.patch.dict(ADAPTER_REGISTRY, {"my-agent": _CustomAdapter})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _preflight(self, settings: Optional[ProviderSettings] = None) -> PreflightReport:
        providers = {"my-agent": settings} if settings else {}
        self.config = OverseerConfig(repo_root=self.repo, providers=providers)
        return run_preflight(self.config, base_env={"PATH": str(self.bin)}, home_dir=self.root / "home")

    def _quota(self, report: PreflightReport) -> ProviderQuota:
        status = {
            p: (report.provider_ok(p), next(c.detail for c in report.checks if c.name == f"provider_{p}"))
            for p in report.provider_env
        }
        return collect_all_quotas(
            self.config,
            home_dir=self.root / "home",
            preflight_status=status,
            provider_envs=report.provider_env,
            now=NOW,
            agy_runner=lambda _env: (1, ""),
        )["my-agent"]

    def test_a_registered_agent_alone_is_enough_to_run(self) -> None:
        report = self._preflight()
        self.assertTrue(report.ok, report.to_dict())
        self.assertTrue(self._quota(report).eligible)

    def test_a_disabled_agent_is_not_routable(self) -> None:
        q = self._quota(self._preflight(ProviderSettings(enabled=False)))
        self.assertEqual((q.status, q.eligible), ("unavailable", False))

    def test_a_configured_binary_is_checked_in_the_path(self) -> None:
        settings = ProviderSettings(binary="my-agent-cli")
        self.assertFalse(self._preflight(settings).provider_ok("my-agent"))
        exe = self.bin / "my-agent-cli"
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(exe, 0o755)
        self.assertTrue(self._preflight(settings).provider_ok("my-agent"))


if __name__ == "__main__":
    unittest.main()
