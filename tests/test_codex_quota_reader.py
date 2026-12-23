"""The usage of Codex as read from ~/.codex/sessions/**/*.jsonl.

The files are made up, in the format of real sessions: one JSON event per line, with
`payload.rate_limits.{primary,secondary}` and, in each window, `used_percent`, `window_minutes` and `resets_at`
(seconds since the epoch).
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Sequence, Tuple

from overseer.config import OverseerConfig
from overseer.quotas import ProviderQuota, collect_all_quotas, read_codex_quota

from tests.helpers import NOW

HOUR = 3600.0
DAY = 86400.0


def _window(used: float, minutes: int, resets_in: float) -> Dict[str, Any]:
    return {"used_percent": used, "window_minutes": minutes, "resets_at": NOW + resets_in}


def _record(primary: Optional[Dict[str, Any]], secondary: Optional[Dict[str, Any]]) -> str:
    return json.dumps(
        {
            "timestamp": "2027-01-15T08:00:00.000Z",
            "type": "event_msg",
            "payload": {"type": "token_count", "rate_limits": {"primary": primary, "secondary": secondary}},
        }
    )


def _codex_quota(root: pathlib.Path, sessions: Sequence[Tuple[str, List[str], float]]) -> ProviderQuota:
    """Writes the sessions (name, lines, age in seconds) and returns the usage of codex as Overseer collects
    it."""
    home = root / "home"
    sess = home / ".codex" / "sessions" / "2027" / "01"
    sess.mkdir(parents=True)
    for name, lines, age in sessions:
        path = sess / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.utime(path, (NOW - age, NOW - age))
    repo = root / "repo"
    repo.mkdir()
    quotas = collect_all_quotas(
        OverseerConfig(repo_root=repo),
        home_dir=home,
        cache_dir=root / "cache",
        provider_envs={},
        now=NOW,
        agy_runner=lambda _env: (1, ""),
    )
    return quotas["codex"]


def _describe(q: ProviderQuota) -> str:
    return f"status={q.status} reason={q.reason!r} five_hour={q.five_hour} weekly={q.weekly}"


class TestCodexQuotaReader(unittest.TestCase):
    def test_account_with_a_single_window_is_eligible(self) -> None:
        """Some plans have one window only (`secondary: null`)."""
        for minutes in (10080, 43200):
            with self.subTest(window_minutes=minutes), tempfile.TemporaryDirectory() as td:
                q = _codex_quota(
                    pathlib.Path(td),
                    [("rollout-new.jsonl", [_record(_window(20.0, minutes, 5 * DAY), None)], 60)],
                )
                self.assertTrue(q.eligible, _describe(q))

    def test_account_directory_with_the_characters_of_a_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sessions = pathlib.Path(td) / "codex [work]*" / "sessions" / "2027"
            sessions.mkdir(parents=True)
            (sessions / "a.jsonl").write_text(_record(None, _window(100.0, 10080, DAY)), encoding="utf-8")
            self.assertEqual(read_codex_quota(sessions.parent.parent, now=NOW).status, "limit_reached")

    def test_older_session_does_not_hide_the_current_usage(self) -> None:
        """The latest session is at 97% (one window), and one of 3 days ago, on another plan, at 3%/5%."""
        with tempfile.TemporaryDirectory() as td:
            q = _codex_quota(
                pathlib.Path(td),
                [
                    ("rollout-new.jsonl", [_record(_window(97.0, 43200, 20 * DAY), None)], 60),
                    (
                        "rollout-old.jsonl",
                        [_record(_window(3.0, 300, -3 * DAY + HOUR), _window(5.0, 10080, 1 * DAY))],
                        3 * DAY,
                    ),
                ],
            )
            self.assertNotEqual(
                q.status,
                "available",
                _describe(q),
            )

    def test_latest_record_of_a_session_is_the_one_reported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            q = _codex_quota(
                pathlib.Path(td),
                [
                    (
                        "rollout.jsonl",
                        [
                            _record(_window(3.0, 300, 1 * HOUR), _window(5.0, 10080, 1 * DAY)),
                            _record(_window(97.0, 43200, 20 * DAY), None),
                        ],
                        60,
                    )
                ],
            )
            reported = [w.used_pct for w in (q.five_hour, q.weekly) if w is not None]
            self.assertNotEqual(reported, [3.0, 5.0], _describe(q))
            self.assertNotEqual(q.status, "available", f"uso atual de 97% ignorado: {_describe(q)}")

    def test_record_in_another_schema_does_not_fall_back_to_older_numbers(self) -> None:
        """The latest record has both windows but no `resets_at`, and an older one is at 3%/5%."""
        newest = json.dumps(
            {
                "payload": {
                    "rate_limits": {
                        "primary": {"used_percent": 96.0, "window_minutes": 300, "resets_in_seconds": 900},
                        "secondary": {"used_percent": 50.0, "window_minutes": 10080, "resets_in_seconds": 90000},
                    }
                }
            }
        )
        with tempfile.TemporaryDirectory() as td:
            q = _codex_quota(
                pathlib.Path(td),
                [
                    ("rollout-new.jsonl", [newest], 60),
                    ("rollout-old.jsonl", [_record(_window(3.0, 300, 1 * HOUR), _window(5.0, 10080, 1 * DAY))], 1 * DAY),
                ],
            )
            reported = [w.used_pct for w in (q.five_hour, q.weekly) if w is not None]
            self.assertNotEqual(reported, [3.0, 5.0], f"registro antigo devolvido no lugar do atual: {_describe(q)}")

    def test_windows_are_told_apart_by_their_length(self) -> None:
        """Primary is the weekly window (10080) at 85%, and secondary the 5h one (300) at 50%: none is over
        its limit (90% and 80%)."""
        with tempfile.TemporaryDirectory() as td:
            q = _codex_quota(
                pathlib.Path(td),
                [("rollout.jsonl", [_record(_window(85.0, 10080, 2 * DAY), _window(50.0, 300, 1 * HOUR))], 60)],
            )
            self.assertEqual(q.status, "available", _describe(q))

    def test_five_hour_window_over_the_limit_is_detected_in_secondary(self) -> None:
        """Primary is the weekly window at 50%, and secondary the 5h one at 85%, over its limit of 80%."""
        with tempfile.TemporaryDirectory() as td:
            q = _codex_quota(
                pathlib.Path(td),
                [("rollout.jsonl", [_record(_window(50.0, 10080, 2 * DAY), _window(85.0, 300, 1 * HOUR))], 60)],
            )
            self.assertFalse(q.eligible, _describe(q))

    def test_unreadable_session_entry_does_not_abort_the_collection(self) -> None:
        """A file that goes away between the listing and the reading (here, a broken link) does not hide the
        others."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sess = root / "home" / ".codex" / "sessions" / "2027" / "01"
            sess.mkdir(parents=True)
            os.symlink(str(sess / "rotated-away.jsonl"), str(sess / "rollout-dangling.jsonl"))
            (sess / "rollout-ok.jsonl").write_text(
                _record(_window(10.0, 300, 1 * HOUR), _window(20.0, 10080, 4 * DAY)) + "\n", encoding="utf-8"
            )
            repo = root / "repo"
            repo.mkdir()
            try:
                quotas = collect_all_quotas(
                    OverseerConfig(repo_root=repo),
                    home_dir=root / "home",
                    cache_dir=root / "cache",
                    provider_envs={},
                    now=NOW,
                    agy_runner=lambda _env: (1, ""),
                )
            except OSError as exc:
                self.fail(f"a coleta de cotas levantou {type(exc).__name__}: {exc}")
            self.assertEqual(quotas["codex"].status, "available", _describe(quotas["codex"]))


if __name__ == "__main__":
    unittest.main()
