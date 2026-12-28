"""What the panel and a running Overseer tell each other: the inbox, the choice of model and effort, the projects."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from overseer import live


class StateCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.repo = self.root / "repo"
        (self.repo / ".overseer").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.inbox = self.root / "state" / "overseer" / "projects" / live.project_id(self.repo) / "inbox"


class TestInbox(StateCase):
    def test_each_request_is_taken_once_and_in_order(self) -> None:
        live.send_request(self.repo, "prompt", text="first", to="codex", role="review")
        live.send_request(self.repo, "pause")
        taken = live.take_requests(self.repo)
        self.assertEqual([(r["kind"], r["text"], r["to"], r["role"]) for r in taken], [("prompt", "first", "codex", "review"), ("pause", "", "", "")])
        self.assertEqual(live.take_requests(self.repo), [])

    def test_it_is_outside_the_repository_and_only_of_the_user(self) -> None:
        live.send_request(self.repo, "stop")
        self.assertEqual([p.name for p in (self.repo / ".overseer").iterdir()], [])
        self.assertEqual(self.inbox.stat().st_mode & 0o777, 0o700)

    def test_an_old_request_does_not_reach_a_later_run(self) -> None:
        live.send_request(self.repo, "stop")
        with mock.patch.object(live.time, "time", return_value=time.time() + live.REQUEST_SECONDS + 5):
            self.assertEqual(live.take_requests(self.repo), [])
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_what_is_no_request_is_dropped(self) -> None:
        live.send_request(self.repo, "pause")
        for name, text in (("1", "{"), ("2", "[]"), ("3", json.dumps({"kind": "shell", "at": time.time()})), ("4", json.dumps({"kind": "stop"}))):
            (self.inbox / f"{name}.json").write_text(text, encoding="utf-8")
        self.assertEqual([r["kind"] for r in live.take_requests(self.repo)], ["pause"])
        with self.assertRaises(ValueError):
            live.send_request(self.repo, "shell")

    def test_without_a_home_nothing_waits(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "", "HOME": "/nonexistent"}):
            self.assertEqual(live.take_requests(self.repo), [])
            self.assertEqual(live.load_tuning(self.repo), {})
            live.remember_project(self.repo)


class TestTuning(StateCase):
    def test_one_role_every_role_and_back(self) -> None:
        live.save_tuning(self.repo, "claude", "review", {"model": "opus", "effort": "max"})
        self.assertEqual(live.save_tuning(self.repo, "claude", "review", {"effort": "low"}), {"claude": {"review": {"model": "opus", "effort": "low"}}})
        self.assertEqual({c["effort"] for c in live.save_tuning(self.repo, "claude", "*", {"effort": "high"})["claude"].values()}, {"high"})
        self.assertEqual(live.save_tuning(self.repo, "claude", "*", {"model": "", "effort": ""}), {})

    def test_what_is_not_known_is_left_out(self) -> None:
        live.save_tuning(self.repo, "claude", "review", {"effort": "low"})
        path = self.inbox.parent / "tuning.json"
        path.write_text(json.dumps({"claude": {"review": {"effort": "absurd"}, "boss": {"effort": "low"}, "chat": 3}, "codex": []}), encoding="utf-8")
        self.assertEqual(live.load_tuning(self.repo), {})


class TestProjects(StateCase):
    def test_the_last_one_is_first_and_one_that_is_gone_is_left_out(self) -> None:
        other = self.root / "other"
        other.mkdir()
        for repo in (self.repo, other, self.repo):
            live.remember_project(repo)
        self.assertEqual(live.known_projects(), [self.repo, other])
        other.rmdir()
        self.assertEqual(live.known_projects(), [self.repo])
        live.forget_project(self.repo)
        self.assertEqual(live.known_projects(), [])


class TestLiveStatus(StateCase):
    def test_it_tells_only_while_overseer_works(self) -> None:
        path = self.repo / ".overseer" / live.LIVE_NAME
        status = live.LiveStatus(path.parent, "9")
        status.note("before", "info")
        self.assertFalse(path.exists())
        status.start()
        status.tell(phase="turn", provider="codex")
        status.note("hello", "ok")
        told = live.read_json(path)
        self.assertEqual((told["phase"], told["provider"], told["pid"], told["events"][-1]["text"]), ("turn", "codex", os.getpid(), "hello"))
        status.end()
        self.assertEqual((live.read_json(path)["phase"], live.read_json(path)["ended"]["text"]), ("idle", "hello"))

    def test_why_it_ends_is_not_what_is_told_after_that(self) -> None:
        path = self.repo / ".overseer" / live.LIVE_NAME
        status = live.LiveStatus(path.parent, "9")
        for why, told in (("", "The disk is full"), ("Paused, as you asked", "Paused, as you asked")):
            status.start()
            status.note("The disk is full", "error")
            status.note("Codex works", "info", "agent")
            status.ends(why)
            status.note("Two agents end their turns first", "info")
            status.end()
            self.assertEqual(live.read_json(path)["ended"]["text"], told)
        status.start()
        status.note("Done", "ok")
        status.end()
        self.assertEqual(live.read_json(path)["ended"]["text"], "Done")

    def test_no_error_when_an_agent_deleted_the_directory(self) -> None:
        status = live.LiveStatus(self.repo / ".overseer", "9")
        status.start()
        (self.repo / ".overseer" / live.LIVE_NAME).unlink()
        (self.repo / ".overseer").rmdir()
        status.tell(phase="turn")
        self.assertFalse((self.repo / ".overseer").exists())
        (self.root / "elsewhere").mkdir()
        (self.repo / ".overseer").symlink_to(self.root / "elsewhere")
        status.tell(phase="turn")
        self.assertEqual(list((self.root / "elsewhere").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
