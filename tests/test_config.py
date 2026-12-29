"""A wrong overseer.json is refused, or the user is told: it is never ignored in silence, and gives no traceback."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer.config import ConfigError, load_config

from tests.helpers import Sandbox


def _load(text: str) -> object:
    """What load_config makes of an overseer.json with this text: the configuration, or the exception it
    raised."""
    with tempfile.TemporaryDirectory() as td:
        repo = pathlib.Path(td)
        (repo / "overseer.json").write_text(text, encoding="utf-8")
        try:
            return load_config(repo)
        except Exception as exc:  # noqa: BLE001
            return exc


class TestConfigStillFailsOpen(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.sb = Sandbox(pathlib.Path(self._td.name))

    def test_unknown_keys_are_reported(self) -> None:
        cases = {
            "verify_cmd": {"verify_cmd": "make test"},
            "auto_psuh": {"auto_psuh": False},
            "forbidden_email_marker": {"forbidden_email_marker": ["corp.example"]},
            "enabeld": {"providers": {"claude": {"enabeld": False}}},
            "cluade": {"providers": {"cluade": {"enabled": False}}},
        }
        for key, data in cases.items():
            with self.subTest(key=key):
                self.sb.write_config(data)
                rc, out, err = self.sb.run_cli(["status"])
                self.assertIn(key, err + out, f"`overseer status` ({rc!r}) says nothing about the unknown key `{key}`")

    def test_wrongly_shaped_providers_section_is_rejected(self) -> None:
        for text in ('{"providers": ["claude"]}', '{"providers": "claude"}', '{"providers": {"claude": "off"}}'):
            with self.subTest(text=text):
                self.assertIsInstance(_load(text), ConfigError, text)
        with self.subTest(text='{"providers": {"claude": false}}'):
            got = _load('{"providers": {"claude": false}}')
            disabled = not isinstance(got, Exception) and got.providers["claude"].enabled is False  # type: ignore[union-attr]
            self.assertTrue(isinstance(got, ConfigError) or disabled)

    def test_wrong_types_exit_2_instead_of_a_traceback(self) -> None:
        cases = [
            '{"providers": {"claude": {"extra_env": ["A=1"]}}}',
            '{"providers": {"claude": {"extra_env": "A=1"}}}',
            '{"agent_files": ["roles/chat.md"]}',
            '{"agent_files": "roles/chat.md"}',
            '{"forbidden_email_markers": true}',
            '{"forbidden_email_markers": 5}',
            '{"secrets_allowed_in": "tests"}',
            '{"provider_timeout_seconds": NaN}',
            '{"provider_timeout_seconds": Infinity}',
            '{"max_consecutive_failures": NaN}',
        ]
        for text in cases:
            with self.subTest(text=text):
                self.sb.write_config(text)
                rc, _out, err = self.sb.run_cli(["status"])
                self.assertEqual(rc, 2, f"{text}: {rc!r}")
                self.assertTrue(err.strip(), text)

    def test_null_and_lists_do_not_turn_into_text(self) -> None:
        """Never the text "None" or "['make', 'test']", which would be run as a command or used as a file
        name."""
        for key in ("verify_command", "state_file", "decisions_dir", "default_branch"):
            for raw in ("null", '["make", "test"]', "false"):
                with self.subTest(key=key, value=raw):
                    got = _load('{"%s": %s}' % (key, raw))
                    if isinstance(got, ConfigError):
                        continue
                    self.assertNotIsInstance(got, Exception, f"traceback: {got!r}")
                    value = getattr(got, key)
                    self.assertNotIn(value, ("None", "False", "['make', 'test']"), f"`{key}`: {raw} virou o texto {value!r}")

    def test_forbidden_email_markers_must_be_a_list_of_text(self) -> None:
        """Not one marker per letter ('c', 'o', 'r', ...), nor "None"."""
        got = _load('{"forbidden_email_markers": "corp.example"}')
        if not isinstance(got, ConfigError):
            self.assertNotIsInstance(got, Exception, f"traceback: {got!r}")
            self.assertEqual(tuple(got.forbidden_email_markers), ("corp.example",))  # type: ignore[union-attr]
        got = _load('{"forbidden_email_markers": [null]}')
        if not isinstance(got, ConfigError):
            self.assertNotIsInstance(got, Exception, f"traceback: {got!r}")
            self.assertNotIn("None", tuple(got.forbidden_email_markers))  # type: ignore[union-attr]

    def test_non_finite_limits_are_rejected(self) -> None:
        """Python's json accepts them, and every comparison with NaN is false: the limit would be off."""
        for text in (
            '{"five_hour_limit_pct": NaN}',
            '{"weekly_limit_pct": NaN}',
            '{"weekly_limit_pct": Infinity}',
            '{"rate_limit_cooldown_seconds": NaN}',
        ):
            with self.subTest(text=text):
                self.assertIsInstance(_load(text), ConfigError, text)

    def test_decisions_port_out_of_range_is_rejected(self) -> None:
        self.assertIsInstance(_load('{"decisions_port": 70000}'), ConfigError)

    def test_configured_binary_is_the_one_executed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sb = Sandbox(pathlib.Path(td), bins=("claude", "claude-nightly"))
            sb.write_config({"providers": {"claude": {"binary": "claude-nightly"}}})
            rc, _out, err = sb.run_cli(["say", "hi"])
            executed = [c["bin"] for c in sb.agent_runs()]
            self.assertEqual(executed, ["claude-nightly"], f"rc={rc!r}, stderr={err.strip()[-200:]!r}")


if __name__ == "__main__":
    unittest.main()
