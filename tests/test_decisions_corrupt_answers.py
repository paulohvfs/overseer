"""Recording an answer never destroys what answers.json held, even when it cannot be understood, and
whoever reads it is told that the answers in it are missing."""

from __future__ import annotations

import http.client
import http.server
import io
import json
import pathlib
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, Dict, List, Tuple
from unittest import mock

from overseer import cli
from overseer.config import OverseerConfig
from overseer.decisions import AnswerRefused, DecisionStore, _make_handler
from overseer.orchestrator import Overseer

from tests.helpers import Harness, LoopCase, reply

TOKEN = "token-shown-in-the-terminal"
TRUNCATED = '{"db": {"option": "postgres", "note": "agreed with'


class CorruptAnswersCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.repo = pathlib.Path(td.name).resolve()
        self.root = self.repo / ".overseer"
        self.root.mkdir()
        items = [{"id": "theme", "options": ["dark", "light"]}, {"id": "db", "options": ["postgres", "sqlite"]}]
        (self.root / "decisions.json").write_text(json.dumps(items), encoding="utf-8")
        self.store = DecisionStore(self.repo)
        self.answers = self.root / "answers.json"

    def _set_aside(self) -> List[pathlib.Path]:
        return list(self.root.glob("answers.json.corrupt-*"))

    def _saved(self) -> Dict[str, Any]:
        return json.loads(self.answers.read_text(encoding="utf-8"))

    def _request(self, method: str, path: str, body: str = "") -> Tuple[int, Dict[str, Any]]:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.store, TOKEN))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json", "X-Overseer-Token": TOKEN}
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def _post(self, item_id: str, option: str) -> Tuple[int, Dict[str, Any]]:
        return self._request("POST", f"/api/answers/{item_id}", json.dumps({"option": option}))

    def _get_answers(self) -> Dict[str, Any]:
        return self._request("GET", "/api/answers")[1]

    def test_unreadable_file_is_set_aside_before_the_answer_is_written(self) -> None:
        for content in (TRUNCATED.encode(), b'[{"id": "db", "option": "postgres"}]', b"\xff\xfe\x00"):
            with self.subTest(content=content):
                self.answers.write_bytes(content)
                self.assertEqual(self.store.answer("theme", "dark")["option"], "dark")
                (copy,) = self._set_aside()
                self.assertEqual(copy.read_bytes(), content)
                self.assertEqual(list(self._saved()), ["theme"])
                copy.unlink()

    def test_whoever_answers_is_told_where_the_old_file_went(self) -> None:
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        entry = self.store.answer("theme", "dark")
        (copy,) = self._set_aside()
        self.assertIn(copy.name, entry["warning"])
        # It is about this call, not part of the answer.
        self.assertNotIn("warning", self._saved()["theme"])
        self.assertNotIn("warning", self.store.answer("theme", "light"))

    def test_page_is_told_where_the_old_file_went(self) -> None:
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        status, reply = self._post("theme", "dark")
        self.assertEqual(status, 200)
        self.assertIn(self._set_aside()[0].name, reply["warning"])
        self.assertNotIn("warning", self._post("db", "sqlite")[1])

    def test_nothing_is_written_when_the_file_cannot_be_set_aside(self) -> None:
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        with mock.patch.object(pathlib.Path, "replace", side_effect=PermissionError("in use")):
            with self.assertRaises(AnswerRefused) as caught:
                self.store.answer("theme", "dark")
        self.assertIn("answers.json", str(caught.exception))
        self.assertEqual(self.answers.read_text(encoding="utf-8"), TRUNCATED)

    def test_reading_does_not_move_the_file(self) -> None:
        """An agent may be in the middle of writing it."""
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        self.assertEqual(self.store.load_answers(), {})
        self.store.summary_for_prompt()
        self.assertEqual(self.answers.read_text(encoding="utf-8"), TRUNCATED)
        self.assertEqual(self._set_aside(), [])

    def test_malformed_entries_survive_the_next_answer(self) -> None:
        self.answers.write_text(json.dumps({"db": "postgres", "old": None}), encoding="utf-8")
        entry = self.store.answer("theme", "dark")
        self.assertNotIn("warning", entry)
        self.assertEqual(self._saved(), {"db": "postgres", "old": None, "theme": entry})
        self.assertEqual(self._set_aside(), [])

    def test_cli_shows_the_warning(self) -> None:
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "_find_repo_root", return_value=self.repo), redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["answer", "theme", "dark"])
        self.assertEqual(rc, 0)
        self.assertIn("Saved: theme -> dark", out.getvalue())
        self.assertIn(self._set_aside()[0].name, err.getvalue())

    def test_terminal_shows_the_warning(self) -> None:
        def at_the_prompt(overseer: Overseer) -> None:
            # The real preflight and quotas would run the providers' programs.
            ready = mock.patch.object(overseer, "preflight", return_value=mock.Mock(ok=True))
            with ready, mock.patch.object(overseer, "quotas", return_value={}):
                overseer.run_repl(mock.Mock(side_effect=["/answer theme dark", EOFError]), draw_initial_header=False)

        def during_a_turn(overseer: Overseer) -> None:
            overseer.handle_live_line("/answer theme dark")

        for answer in (at_the_prompt, during_a_turn):
            with self.subTest(answer=answer.__name__):
                self.answers.write_text(TRUNCATED, encoding="utf-8")
                out = io.StringIO()
                answer(Overseer(OverseerConfig(repo_root=self.repo), out_stream=out))
                (copy,) = self._set_aside()
                self.assertIn(copy.name, out.getvalue())
                copy.unlink()

    def _listed_by(self, *args: str) -> Tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "_find_repo_root", return_value=self.repo), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.main(["decisions", *args]), 0)
        return out.getvalue(), err.getvalue()

    def test_cli_listing_says_that_the_answers_were_not_read(self) -> None:
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        out, err = self._listed_by()
        self.assertIn("  ! db\n", out)
        self.assertIn("answers.json is not valid", err)
        out, err = self._listed_by("--json")
        self.assertEqual(len(json.loads(out)["open"]), 2)
        self.assertIn("answers.json is not valid", err)
        self.assertEqual(self.answers.read_text(encoding="utf-8"), TRUNCATED)

    def test_terminal_listing_says_that_the_answers_were_not_read(self) -> None:
        for content in (TRUNCATED.encode(), b"[]", b"\xff\xfe\x00"):
            with self.subTest(content=content):
                out = io.StringIO()
                self.answers.write_bytes(content)
                Overseer(OverseerConfig(repo_root=self.repo), out_stream=out).handle_live_line("/decisions")
                self.assertIn("answers.json is not valid", out.getvalue())
                self.assertEqual(self.answers.read_bytes(), content)

    def test_nothing_is_said_about_a_file_that_is_valid_or_missing(self) -> None:
        self.assertEqual(self._listed_by()[1], "")
        self.store.answer("db", "postgres")
        listed, err = self._listed_by()
        self.assertRegex(listed, r"(?s)\A  ! theme\n.*\n  ✓ db: postgres  answered\n\Z")
        self.assertEqual(err, "")
        self.assertNotIn("answers.json", self.store.summary_for_prompt().partition("### Open")[2])

    def test_page_is_told_that_the_answers_were_not_read(self) -> None:
        self.answers.write_text(TRUNCATED, encoding="utf-8")
        self.assertIn("answers.json is not valid", self._get_answers()["warning"])
        self.store.answer("db", "postgres")
        self.assertNotIn("warning", self._get_answers())


class TestTurnWithCorruptAnswers(LoopCase):
    def test_the_agent_and_the_user_are_told(self) -> None:
        (self.tmp / "h").mkdir()
        h = Harness(self.tmp / "h", lambda _h, provider, role, _prompt, out: reply(provider, role, out, "ok\n"))
        root = h.repo / ".overseer"
        root.mkdir(exist_ok=True)
        (root / "decisions.json").write_text('[{"id": "db", "options": ["postgres"]}]', encoding="utf-8")
        (root / "answers.json").write_text(TRUNCATED, encoding="utf-8")
        h.ov.ask("go on", role="chat")
        prompt = h.prompts[0][2]
        self.assertIn("`db`", prompt)
        self.assertIn("`answers.json` is not valid", prompt)
        self.assertIn("answers.json is not valid", h.out.getvalue())
        self.assertEqual((root / "answers.json").read_text(encoding="utf-8"), TRUNCATED)


if __name__ == "__main__":
    unittest.main()
