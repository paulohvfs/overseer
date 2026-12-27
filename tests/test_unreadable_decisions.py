"""A decisions file that cannot be read does not pass for an empty one, and an answer typed in words is
kept whole."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import io
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from overseer import cli
from overseer.config import ConfigError, OverseerConfig, load_config
from overseer.decisions import DecisionStore, _make_handler
from overseer.orchestrator import Overseer


class DecisionsCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.repo = pathlib.Path(td.name).resolve()
        (self.repo / ".overseer").mkdir()
        self.items = self.repo / ".overseer" / "decisions.json"
        self.store = DecisionStore(self.repo)
        self.out = io.StringIO()
        self.ov = Overseer(OverseerConfig(repo_root=self.repo))
        self.ov.out = self.out

    def _cli(self, *argv: str) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "_find_repo_root", return_value=self.repo), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class TestUnreadableFile(DecisionsCase):
    def test_everyone_who_reads_it_is_told(self) -> None:
        for content in ('[{"id": "db"', '{"id": "db"}'):
            with self.subTest(content=content):
                self.items.write_text(content, encoding="utf-8")
                self.assertIn("decisions.json is not valid", self._cli("decisions")[2])
                self.assertIn("decisions.json is not valid", self._cli("decisions", "--json")[2])
                self.ov._decisions_command(color=False)
                self.assertIn("decisions.json is not valid", self.out.getvalue())
                self.assertNotIn("No decision waits for you", self.out.getvalue())
                self.assertIn("Repair the file", self.store.summary_for_prompt())
                self.assertEqual(self.items.read_text(encoding="utf-8"), content)

    def test_the_panel_waits_with_that_while_an_agent_may_be_at_the_list(self) -> None:
        self.items.write_text("<<<<<<< HEAD\n[]\n", encoding="utf-8")
        self.store.answers_path.write_text("{", encoding="utf-8")
        self.assertIn("decisions.json is not valid", self.store.unread_warning())
        self.assertNotIn("decisions.json", self.store.unread_warning(at_work=True))
        self.assertIn("answers.json is not valid", self.store.unread_warning(at_work=True))  # no agent writes that one

    def test_nothing_is_said_about_a_valid_or_missing_file(self) -> None:
        self.assertEqual((self.store.unread_warning(), self.store.summary_for_prompt()), ("", ""))
        self.items.write_text("[]", encoding="utf-8")
        self.assertEqual((self.store.unread_warning(), self.store.summary_for_prompt()), ("", ""))

    def test_page_opens_with_half_an_emoji_in_a_title(self) -> None:
        self.items.write_text('[{"id": "db", "title": "which \\ud83d"}]', encoding="utf-8")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.store, "t"))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/decisions")
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn("which \ufffd", response.read().decode("utf-8"))


class TestAnswerInWords(DecisionsCase):
    def _saved(self) -> tuple:
        entry = self.store.load_answers()["city"]
        return entry["option"], entry["note"]

    def test_all_the_words_are_the_answer_when_there_are_no_options(self) -> None:
        self.items.write_text('[{"id": "city"}]', encoding="utf-8")
        self.assertEqual(self._cli("answer", "city", "New", "York")[1], "Saved: city -> New York\n")
        self.assertEqual(self._saved(), ("", "New York"))
        self.ov._answer_command("city Rio de Janeiro", color=False)
        self.assertEqual(self._saved(), ("", "Rio de Janeiro"))
        self.assertIn("Answered city: Rio de Janeiro", self.out.getvalue())

    def test_the_first_word_is_the_option_when_there_are_some(self) -> None:
        self.items.write_text('[{"id": "city", "options": ["rio", "sp"]}]', encoding="utf-8")
        self.ov._answer_command("city rio near the beach", color=False)
        self.assertEqual(self._saved(), ("rio", "near the beach"))


class TestTextThatCannotBeUsed(unittest.TestCase):
    def test_half_a_surrogate_pair_in_the_configuration_is_refused(self) -> None:
        for body in ('{"verify_command": "echo \\ud800"}', '{"providers": {"codex": {"extra_env": {"A": "\\ud800"}}}}',
                     '{"providers": {"codex": {"extra_env": {"A": "\\u0000"}}}}'):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as td:
                pathlib.Path(td, "overseer.json").write_text(body, encoding="utf-8")
                with self.assertRaises(ConfigError):
                    load_config(pathlib.Path(td))


class TestContinueHelp(unittest.TestCase):
    def test_the_prompt_shows_the_usage_and_runs_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = io.StringIO()
            ov = Overseer(OverseerConfig(repo_root=pathlib.Path(td)))
            ov.out = out
            report = mock.Mock(ok=True, checks=[])
            with mock.patch.object(ov, "run_autonomous_loop") as loop, mock.patch.object(ov, "preflight", return_value=report), \
                    mock.patch.object(ov, "_draw_header"), mock.patch("overseer.orchestrator.ensure_decisions_server", return_value=""):
                ov.run_repl(input_fn=mock.Mock(side_effect=["/continue help", "/exit"]))
        loop.assert_not_called()
        self.assertIn("Usage: /continue [goal]", out.getvalue())


if __name__ == "__main__":
    unittest.main()
