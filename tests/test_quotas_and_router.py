"""Unit tests for quota collection, 5h+weekly balancing, cross-review, and preflight."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer.config import OverseerConfig
from overseer.preflight import run_preflight
from overseer.quotas import ProviderQuota, WindowQuota, collect_all_quotas, parse_agy_usage_json
from overseer.router import select_provider

from tests.helpers import NOW, agy_json, git, setup_repo, write_claude_quota, write_codex_quota


class TestQuotasAndRouter(unittest.TestCase):
    def test_balances_five_hour_and_weekly_quotas(self) -> None:
        now = NOW
        quotas = {
            "claude": ProviderQuota("claude", "limit_reached", WindowQuota(0.0, now + 3600), WindowQuota(100.0, now + 86400)),
            "codex": ProviderQuota("codex", "available", WindowQuota(78.0, now + 3600), WindowQuota(35.0, now + 86400 * 4)),
            "antigravity": ProviderQuota("antigravity", "available", WindowQuota(6.0, now + 3600), WindowQuota(35.0, now + 86400 * 5)),
        }
        dec = select_provider("implement", quotas, now=now)
        self.assertEqual(dec.provider, "antigravity")

        quotas_wk = {
            "claude": ProviderQuota("claude", "limit_reached"),
            "codex": ProviderQuota("codex", "available", WindowQuota(15.0, now + 3600), WindowQuota(20.0, now + 86400 * 5)),
            "antigravity": ProviderQuota("antigravity", "available", WindowQuota(15.0, now + 3600), WindowQuota(80.0, now + 86400 * 5)),
        }
        self.assertEqual(select_provider("implement", quotas_wk, now=now).provider, "codex")

    def test_mandatory_cross_review_never_picks_implementer(self) -> None:
        now = NOW
        quotas = {
            "claude": ProviderQuota("claude", "limit_reached"),
            "codex": ProviderQuota("codex", "available", WindowQuota(10.0, now + 3600), WindowQuota(20.0, now + 86400 * 4)),
            "antigravity": ProviderQuota("antigravity", "available", WindowQuota(10.0, now + 3600), WindowQuota(30.0, now + 86400 * 4)),
        }
        rev = select_provider("review", quotas, implementer_provider="codex", now=now)
        self.assertEqual(rev.provider, "antigravity")
        self.assertTrue(rev.cross_review)

        # If only the implementer has quota, pause instead of self-reviewing
        quotas["antigravity"] = ProviderQuota("antigravity", "limit_reached")
        paused = select_provider("review", quotas, implementer_provider="codex", now=now)
        self.assertIsNone(paused.provider)
        self.assertTrue(paused.requires_user_pause)

    def test_visual_task_requires_vision_provider(self) -> None:
        now = NOW
        quotas = {
            "claude": ProviderQuota("claude", "limit_reached"),
            "antigravity": ProviderQuota("antigravity", "limit_reached"),
            "codex": ProviderQuota("codex", "available", WindowQuota(10.0, now + 3600), WindowQuota(10.0, now + 86400 * 4)),
        }
        dec = select_provider("visual", quotas, is_visual=True, now=now)
        self.assertIsNone(dec.provider)
        self.assertTrue(dec.requires_user_pause)

    def test_collect_all_quotas_reads_claude_codex_and_agy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            home = root / "home"
            repo = root / "repo"
            repo.mkdir()
            now = NOW

            write_claude_quota(home, 20.0, 30.0)
            write_codex_quota(home, 15.0, 25.0)

            cfg = OverseerConfig(repo_root=repo)
            quotas = collect_all_quotas(
                cfg,
                home_dir=home,
                cache_dir=root / "cache",
                now=now,
                agy_runner=lambda _e: (0, agy_json(5.0, 10.0)),
            )
            self.assertEqual(quotas["claude"].status, "available")
            self.assertEqual(quotas["codex"].status, "available")
            self.assertEqual(quotas["antigravity"].status, "available")
            f5, wk = parse_agy_usage_json(agy_json(5.0, 10.0), now)
            self.assertAlmostEqual(f5.used_pct, 5.0)
            self.assertAlmostEqual(wk.used_pct, 10.0)

    def test_preflight_blocks_forbidden_git_email_marker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, home, env = setup_repo(pathlib.Path(td))
            git(repo, "config", "user.email", "dev@corp-example.com")

            cfg = OverseerConfig(repo_root=repo, forbidden_email_markers=("corp-example",))
            pf = run_preflight(cfg, base_env=env, home_dir=home)
            self.assertFalse(pf.ok)


if __name__ == "__main__":
    unittest.main()
