"""Text that UTF-8 cannot hold (a stray byte in argv or stdin, half of a surrogate pair in JSON) is
replaced by U+FFFD instead of ending the run with a UnicodeError."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import overseer
from overseer.decisions import DecisionStore

from tests.helpers import CliCase

SRC_DIR = str(pathlib.Path(overseer.__file__).resolve().parents[1])
TYPED = "caf\udce9 menu"  # what Python makes of the Latin-1 bytes of "café menu"
SAVED = "caf\ufffd menu"


class TestUndecodableText(CliCase):
    def _turns(self) -> "list[str]":
        session = json.loads((self.sb.repo / ".overseer" / "session.json").read_text(encoding="utf-8"))
        return [turn["content"] for turn in session["turns"] if turn["role"] == "user"]

    def _assert_reached_the_agent(self) -> None:
        runs = self.sb.agent_runs()
        self.assertEqual(len(runs), 1)
        self.assertIn(SAVED, " ".join(runs[0]["argv"]))  # type: ignore[arg-type]

    def test_prompt_and_goal_from_the_command_line(self) -> None:
        for argv in ([TYPED], ["--no-review", "continue", TYPED, "--max-steps", "1"]):
            with self.subTest(argv=argv):
                (self.sb.agent_dir / "calls.jsonl").unlink(missing_ok=True)
                self.sb.reply("codex", "OVERSEER_NEXT: DONE\n")
                code, _out, err = self.sb.run_cli(argv)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(self._turns()[-1], SAVED)
                self._assert_reached_the_agent()

    def test_line_typed_at_the_prompt(self) -> None:
        # How Python decodes stdin depends on the locale: with an error, or with lone surrogates.
        for errors in ("strict", "surrogateescape"):
            with self.subTest(errors=errors):
                (self.sb.agent_dir / "calls.jsonl").unlink(missing_ok=True)
                proc = subprocess.run(
                    [sys.executable, "-m", "overseer.cli"],
                    cwd=self.sb.repo,
                    env={**self.sb.env(), "PYTHONPATH": SRC_DIR, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": f"utf-8:{errors}"},
                    input=b"caf\xe9 menu\n/exit\n",
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                    check=False,
                )
                self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                self.assertEqual(self._turns()[-1], SAVED)
                self._assert_reached_the_agent()

    def test_answer_to_a_decision(self) -> None:
        (self.sb.repo / ".overseer").mkdir()
        store = DecisionStore(self.sb.repo)
        store.items_path.parent.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text(json.dumps([{"id": "db", "title": "DB", "options": [SAVED]}]), encoding="utf-8")
        code, _out, err = self.sb.run_cli(["answer", "db", TYPED, TYPED])
        self.assertEqual((code, err), (0, ""))
        saved = store.load_answers()["db"]
        self.assertEqual((saved["option"], saved["note"]), (SAVED, SAVED))
        # The web page sends the returned entry back, also as UTF-8.
        self.assertEqual(store.answer("db", TYPED, TYPED)["note"], SAVED)

    def test_text_of_a_repository_file_that_goes_into_the_prompt(self) -> None:
        (self.sb.repo / ".overseer").mkdir()
        store = DecisionStore(self.sb.repo)
        store.items_path.parent.mkdir(parents=True, exist_ok=True)
        store.items_path.write_text('[{"id": "db", "title": "half \\ud83d emoji"}]', encoding="utf-8")
        code, _out, err = self.sb.run_cli(["build it"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("half \ufffd emoji", " ".join(self.sb.agent_runs()[0]["argv"]))  # type: ignore[arg-type]
