"""No line of the banner is wider than the terminal."""

from __future__ import annotations

import re
import subprocess
import time
import unittest
from typing import Dict

from overseer.quotas import ProviderQuota, WindowQuota
from overseer.ui import render_banner

_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")


def _widest(banner: str) -> int:
    return max(len(_SGR_RE.sub("", line)) for line in banner.splitlines())


def _healthy(now: float) -> Dict[str, ProviderQuota]:
    return {
        "claude": ProviderQuota("claude", "available", WindowQuota(10.0, now + 3600), WindowQuota(30.0, now + 86400)),
        "codex": ProviderQuota("codex", "available", WindowQuota(40.0, now + 3600), WindowQuota(35.0, now + 86400)),
        "antigravity": ProviderQuota("antigravity", "available", WindowQuota(10.0, now + 3600), WindowQuota(30.0, now + 86400)),
    }


class TestBannerWidth(unittest.TestCase):
    def test_wide_banner_fits_terminal_when_agy_usage_times_out(self) -> None:
        """The reason is the one quotas.py gives when `agy usage` times out."""
        now = time.time()
        timeout_exc = subprocess.TimeoutExpired(["agy", "usage", "--json"], 20)
        quotas = _healthy(now)
        quotas["antigravity"] = ProviderQuota("antigravity", "no_data", reason=f"failed to query agy usage: {timeout_exc}")
        for cols in (94, 100, 110, 120):
            with self.subTest(cols=cols):
                banner = render_banner(quotas, project_name="Demo", impl_provider="codex", rev_provider="claude", now=now, max_cols=cols, color=True)
                self.assertLessEqual(_widest(banner), cols)

    def test_wide_banner_fits_terminal_with_long_project_name(self) -> None:
        """The name comes from overseer.json, or from the directory."""
        now = time.time()
        name = "acme-platform-monorepo-backend-services-and-internal-tooling-2026-migration"
        for cols in (94, 100, 110):
            with self.subTest(cols=cols):
                banner = render_banner(_healthy(now), project_name=name, impl_provider="codex", rev_provider="claude", now=now, max_cols=cols, color=True)
                self.assertLessEqual(_widest(banner), cols)

    def test_compact_banner_fits_terminals_narrower_than_32_columns(self) -> None:
        now = time.time()
        for cols in (24, 30):
            with self.subTest(cols=cols):
                banner = render_banner(_healthy(now), project_name="Demo", impl_provider="codex", rev_provider="claude", now=now, max_cols=cols, color=True)
                self.assertLessEqual(_widest(banner), cols)


if __name__ == "__main__":
    unittest.main()
