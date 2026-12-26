"""Subcommands of the CLI: exit codes, text that comes from files, and the lock shown by `status`."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Tuple
from unittest import mock

from overseer import cli
from overseer.state import OverseerStore

from tests.helpers import CliCase

EVERY_COMMAND: Tuple[List[str], ...] = (
    ["chat"],
    ["continue", "goal"],
    ["doctor"],
    ["quotas"],
    ["status"],
    ["decisions"],
    ["answer", "db", "a"],
    ["init"],
    ["fix", "the", "bug"],
)
# Clears the screen, fakes a line of ours, hides the rest.
HOSTILE = "x\x1b[2J\x1b]0;title\x07\r\nOverall: READY\x9b8m"


class TestExitCodesOfEveryCommand(CliCase):
    def _codes(self, expected: Dict[str, object]) -> None:
        for argv in EVERY_COMMAND:
            with self.subTest(command=argv[0]):
                code, _out, err = self.sb.run_cli(argv)
                self.assertEqual(code, expected.get(argv[0], expected["*"]), err)

    def test_nothing_wrong(self) -> None:
        self._write("decisions.json", [{"id": "db", "options": ["a", "b"]}])
        self.sb.reply("codex", "OVERSEER_NEXT: DONE\n")
        self._codes({"*": 0})

    def test_no_agent_can_run(self) -> None:
        (self.sb.bin / "codex").unlink()
        self._codes({"*": 1, "quotas": 0, "status": 0, "decisions": 0, "answer": 2, "init": 0})

    def test_another_overseer_holds_the_repository(self) -> None:
        self._write("lock.json", {"pid": os.getppid(), "hostname": "other", "acquired_at": time.time()})
        self._codes({"*": 0, "continue": 1, "fix": 1, "answer": 2})
        self.assertEqual(self.sb.agent_runs(), [])

    def test_invalid_configuration(self) -> None:
        self.sb.write_config("{")
        self._codes({"*": 2})

    def test_unknown_flag(self) -> None:
        for argv in EVERY_COMMAND[:-1]:  # in a prompt it is just a word
            with self.subTest(command=argv[0]):
                self.assertEqual(self.sb.run_cli([*argv, "--nope"])[0], 2)

    def test_ctrl_c(self) -> None:
        with mock.patch.object(cli, "Overseer", side_effect=KeyboardInterrupt):
            self._codes({"*": 130})

    def test_configuration_file_that_already_exists(self) -> None:
        self.sb.write_config({"project_name": "mine"})
        self.assertEqual(self.sb.run_cli(["init"])[0], 1)
        self.assertEqual(json.loads((self.sb.repo / "overseer.json").read_text(encoding="utf-8")), {"project_name": "mine"})

    def _write(self, name: str, data: object) -> None:
        root = self.sb.repo / ".overseer"
        root.mkdir(exist_ok=True)
        (root / name).write_text(json.dumps(data), encoding="utf-8")


class TestInit(CliCase):
    def files(self) -> List[str]:
        return sorted(path.name for path in self.sb.repo.iterdir() if path.name not in (".git", "README.md"))

    def test_the_other_name_of_the_configuration_counts_as_existing(self) -> None:
        """A second file would replace the identity guard, the verify command and the account in silence."""
        config = {"forbidden_email_markers": ["example.com"]}
        (self.sb.repo / ".overseer.json").write_text(json.dumps(config), encoding="utf-8")
        code, out, err = self.sb.run_cli(["init"])
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"Already exists: {self.sb.repo / '.overseer.json'}", err)
        self.assertEqual(self.files(), [".overseer.json"])
        code, _out, err = self.sb.run_cli(["hi"])
        self.assertEqual((code, self.sb.agent_runs()), (1, []))
        self.assertIn("matches forbidden marker", err)

    def test_it_does_not_write_through_a_dangling_link(self) -> None:
        target = self.sb.root / "not-mounted.json"
        (self.sb.repo / "overseer.json").symlink_to(target)
        for command in (["init"], ["doctor"], ["hi"]):
            with self.subTest(command=command):
                self.assertEqual(self.sb.run_cli(command)[0], 2)
        self.assertFalse(target.exists())
        self.assertEqual(self.sb.agent_runs(), [])

    def test_the_file_it_creates_is_read_back_without_a_word(self) -> None:
        self.assertEqual(self.sb.run_cli(["init"])[0], 0)
        self.assertNotIn("default_branch", (self.sb.repo / "overseer.json").read_text(encoding="utf-8"))
        code, _out, err = self.sb.run_cli(["doctor"])
        self.assertEqual((code, err), (0, ""))


class TestDefaultBranch(CliCase):
    """It decided where auto-push went. Files made by older versions still have it."""

    def test_value_that_somebody_chose_gets_a_notice_outside_the_output(self) -> None:
        self.sb.write_config({"default_branch": "trunk"})
        code, out, err = self.sb.run_cli(["status", "--json"])
        self.assertEqual(code, 0)
        json.loads(out)
        self.assertIn("`default_branch` has no effect", err)

    def test_value_that_init_used_to_write_gets_none(self) -> None:
        self.sb.write_config({"default_branch": "main"})
        self.assertEqual(self.sb.run_cli(["status"])[2], "")


class TestAgentFileThatIsNotThere(CliCase):
    NOTICE = "agent_files.review (docs/reviwer.md)"

    def setUp(self) -> None:
        super().setUp()
        (self.sb.repo / "docs").mkdir()
        (self.sb.repo / "docs" / "reviewer.md").write_text("SPEC", encoding="utf-8")

    def test_doctor_and_the_turn_name_it(self) -> None:
        self.sb.write_config({"agent_files": {"review": "docs/reviwer.md", "chat": "docs"}})
        code, out, _err = self.sb.run_cli(["doctor"])
        self.assertEqual(code, 0, "a turn can run without it")
        self.assertRegex(out, r"\[FAIL\] agent_files: ")
        self.assertIn(self.NOTICE, out)
        self.assertIn("agent_files.chat (docs)", out)
        _code, out, _err = self.sb.run_cli(["review a.py"])
        self.assertIn(self.NOTICE, out)
        self.assertEqual(len(self.sb.agent_runs()), 1)

    def test_a_loop_says_it_once_and_before_the_first_step(self) -> None:
        self.sb.write_config({"agent_files": {"review": "docs/reviwer.md"}, "cross_review": False})
        self.sb.reply("codex", "the work\nOVERSEER_NEXT: CONTINUE\n", touch=True)
        _code, out, _err = self.sb.run_cli(["continue", "goal", "--max-steps", "2"])
        self.assertEqual(out.count("the work"), 2)
        self.assertEqual(out.count(self.NOTICE), 1)
        self.assertLess(out.index(self.NOTICE), out.index("the work"))

    def test_one_that_is_there_gets_no_notice(self) -> None:
        self.sb.write_config({"agent_files": {"review": "docs/reviewer.md", "chat": ""}})
        for command in (["doctor"], ["review a.py"]):
            with self.subTest(command=command):
                self.assertNotIn("agent_files", self.sb.run_cli(command)[1])


class TestStateDirectoryStaysOutOfGit(CliCase):
    def test_whatever_command_creates_it(self) -> None:
        self.sb.add_bin("agy")
        decisions = self.sb.repo / ".overseer" / "decisions.json"
        for command in (["quotas"], ["answer", "db", "a"], ["hi"]):
            with self.subTest(command=command[0]):
                decisions.parent.mkdir(exist_ok=True)
                if command[0] == "answer":
                    decisions.write_text(json.dumps([{"id": "db", "options": ["a"]}]), encoding="utf-8")
                else:
                    decisions.parent.rmdir()
                self.assertEqual(self.sb.run_cli(command)[0], 0)
                self.assertTrue(any(path.name != ".gitignore" for path in decisions.parent.iterdir()))
                status = subprocess.run(["git", "-C", str(self.sb.repo), "status", "--porcelain"], capture_output=True, text=True, check=True, env=self.sb.env())
                self.assertEqual(status.stdout, "")
                shutil.rmtree(decisions.parent)

    def test_an_ignore_file_of_the_user_is_kept(self) -> None:
        self.sb.add_bin("agy")
        ignore = self.sb.repo / ".overseer" / ".gitignore"
        ignore.parent.mkdir()
        ignore.write_text("runs\n", encoding="utf-8")
        self.sb.run_cli(["quotas"])
        self.assertEqual(ignore.read_text(encoding="utf-8"), "runs\n")


class TestTextFromFiles(CliCase):
    def _assert_harmless(self, printed: str) -> None:
        self.assertIn("x", printed.lower())
        self.assertNotRegex(printed, r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
        self.assertNotIn("\nOverall: READY", printed)

    def test_status(self) -> None:
        root = self.sb.repo / ".overseer"
        root.mkdir()
        lock = {"pid": os.getppid(), "hostname": HOSTILE}
        (root / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
        session = {"active_provider": HOSTILE, "pinned_provider": HOSTILE, "turn_count": 3}
        (root / "session.json").write_text(json.dumps(session), encoding="utf-8")
        (root / "state.json").write_text(json.dumps({"cooldowns": {HOSTILE: time.time() + 600}}), encoding="utf-8")
        _code, out, _err = self.sb.run_cli(["status"])
        self._assert_harmless(out)
        self.assertEqual(len(out.splitlines()), 4, out)

    def test_provider_reasons_in_quotas(self) -> None:
        real = cli.Overseer.quotas

        def quotas(ov: cli.Overseer, *args: object, **options: object) -> object:
            found = real(ov, *args, **options)  # type: ignore[arg-type]
            found["codex"].status, found["codex"].reason = "unavailable", HOSTILE
            return found

        with mock.patch.object(cli.Overseer, "quotas", quotas):
            _code, out, _err = self.sb.run_cli(["quotas"])
        self._assert_harmless(out)

    def test_refusals(self) -> None:
        self.sb.write_config({HOSTILE: 1})
        code, _out, err = self.sb.run_cli(["status"])
        self.assertEqual(code, 2)
        self._assert_harmless(err)
        (self.sb.repo / "overseer.json").unlink()
        (self.sb.repo / ".overseer").mkdir()
        lock = {"pid": os.getppid(), "hostname": HOSTILE}
        (self.sb.repo / ".overseer" / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
        code, _out, err = self.sb.run_cli(["fix", "the", "bug"])
        self.assertEqual(code, 1)
        self._assert_harmless(err)


class TestStatusLock(CliCase):
    def _status(self) -> Tuple[str, Dict[str, object]]:
        line = self.sb.run_cli(["status"])[1].splitlines()[0]
        return line, json.loads(self.sb.run_cli(["status", "--json"])[1])

    def test_nobody_holds_it(self) -> None:
        line, data = self._status()
        self.assertEqual(line.strip(), "Nothing runs here")
        self.assertEqual((data["lock"], data["lock_stale"]), (None, False))

    def test_running_owner(self) -> None:
        src = str(pathlib.Path(cli.__file__).resolve().parents[1])
        hold = (
            "import pathlib, sys\nfrom overseer.state import OverseerStore\n"
            "with OverseerStore(pathlib.Path(sys.argv[1])).acquire_lock():\n    print('held', flush=True)\n    sys.stdin.read()\n"
        )
        owner = subprocess.Popen(
            [sys.executable, "-c", hold, str(self.sb.repo)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": src},
        )
        with owner:
            self.assertEqual(owner.stdout.readline(), "held\n")  # type: ignore[union-attr]
            line, data = self._status()
            self.assertIn(str(owner.pid), line)
            self.assertIn("Overseer works here now", line)
            self.assertFalse(data["lock_stale"])

    def test_owner_that_died(self) -> None:
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        with OverseerStore(self.sb.repo).acquire_lock():
            path = self.sb.repo / ".overseer" / "lock.json"
            lock = {**json.loads(path.read_text(encoding="utf-8")), "pid": dead.pid}
        path.write_text(json.dumps(lock), encoding="utf-8")
        line, data = self._status()
        self.assertRegex(line, rf"^ *Nothing runs here\. PID {dead.pid} left its lock behind")
        self.assertEqual((data["lock"], data["lock_stale"]), (lock, True))
        self.assertTrue(path.exists(), "asking must not change anything")
