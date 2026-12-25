"""What the panel tells about work that nobody watched: commits and their files, what was done since, why an agent was
chosen, and the signs that a run needs somebody."""

from __future__ import annotations

import os
import pathlib
import threading
import time
import unittest
from typing import Any, Dict, List
from unittest import mock

from overseer import live, panel

from .helpers import Harness, git, implement_then_approve, reply_rejected
from .test_panel import PanelCase

def logged(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> Any:
    """The panel goes by the logs, which the real CLIs leave."""
    out.with_name(f"{out.name}.log").write_text("codex\nI will draw it.\n", encoding="utf-8")
    return implement_then_approve(h, provider, role, prompt, out)


PNG = b"\x89PNG\r\n\x1a\n\0"


class TestCommits(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = Harness(self.root, implement_then_approve).repo
        (self.repo / "note.txt").write_text("one\ntwo\n", encoding="utf-8")
        (self.repo / "bay.png").write_bytes(PNG + b"old")
        (self.repo / "gone.png").write_bytes(PNG + b"gone")
        self.commit("feat: the bay")
        (self.repo / "note.txt").write_text("one\n2\n", encoding="utf-8")
        (self.repo / "bay.png").write_bytes(PNG + b"new")
        (self.repo / "a new lamp.png").write_bytes(PNG + b"lamp")
        (self.repo / "gone.png").unlink()
        self.commit("fix: the note\n\ndiff --git a/x b/x\nThe second line was wrong.")

    def commit(self, message: str) -> None:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def test_each_file_with_its_lines_or_its_pictures(self) -> None:
        self.open_panel(self.repo)
        last, first, *_ = self.get("overview")["commits"]
        self.assertEqual((last["subject"], first["subject"], last["pushed"], last["waiting"]), ("fix: the note", "feat: the bay", False, False))
        told = self.get("commit", sha=last["sha"])
        self.assertIn("The second line was wrong.", told["body"])
        files = {f["path"]: f for f in told["files"]}
        self.assertEqual(set(files), {"note.txt", "bay.png", "a new lamp.png", "gone.png"})
        note = files["note.txt"]
        self.assertEqual((note["added"], note["removed"], note["patch"].split("\n")[1:], note["cut"]), (1, 1, [" one", "-two", "+2"], False))
        self.assertEqual({name: ("before" in f, "after" in f) for name, f in files.items() if name.endswith("png")}, {"bay.png": (True, True), "a new lamp.png": (False, True), "gone.png": (True, False)})
        self.assertEqual((files["bay.png"]["added"], files["bay.png"]["patch"]), (None, ""))
        for which, content in (("before", b"old"), ("after", b"new")):
            self.assertEqual(self.ask(f"/api/file?project={self.id}&path={files['bay.png'][which]}"), (200, PNG + content))

    def test_only_what_the_panel_shows(self) -> None:
        self.open_panel(self.repo)
        self.assertEqual(self.ask(f"/api/commit?project={self.id}&sha=HEAD")[0], 404)
        self.assertEqual(self.ask(f"/api/commit?project={self.id}&sha=--output=/tmp/x")[0], 404)
        self.assertEqual(self.ask(f"/api/file?project={self.id}&path=HEAD:note.txt")[0], 404)

    def test_no_program_of_the_repository_runs_for_it(self) -> None:
        mark = self.root / "ran"
        tool = self.root / "tool.sh"
        tool.write_text(f"#!/bin/sh\ntouch '{mark}'\ncat \"$1\"\n", encoding="utf-8")
        tool.chmod(0o755)
        (self.repo / ".gitattributes").write_text("*.txt diff=mine\n", encoding="utf-8")
        git(self.repo, "config", "diff.mine.textconv", str(tool))
        git(self.repo, "config", "diff.external", str(tool))
        self.open_panel(self.repo)
        self.assertEqual(self.get("commit", sha=self.get("overview")["commits"][0]["sha"])["files"][-1]["added"], 1)
        self.assertFalse(mark.exists())

    def test_a_big_change_is_cut_and_says_so(self) -> None:
        (self.repo / "long.txt").write_text("x\n" * 3000, encoding="utf-8")
        self.commit("feat: long")
        self.open_panel(self.repo)
        file = self.get("commit", sha=self.get("overview")["commits"][0]["sha"])["files"][0]
        self.assertEqual((file["added"], file["cut"], file["patch"].count("\n") + 1), (3000, True, panel.MAX_PATCH_LINES))


class TestSince(PanelCase):
    def test_what_was_done_while_nobody_looked(self) -> None:
        h = Harness(self.root, logged)
        self.open_panel(h.repo)
        before = time.time() - 5
        h.run()
        told = self.get("since", at=str(before))
        self.assertEqual((told["built"], told["approved"], told["rejected"]), (1, 1, 0))
        self.assertEqual(set(told["agents"]), {"codex", "antigravity"})
        self.assertEqual(told["commits"][0]["subject"], "feat: add feature.txt")
        self.assertTrue(told["ended"]["text"])
        later = self.get("since", at=str(time.time() + 60))
        self.assertEqual((later["built"], later["commits"], later["ended"]), (0, [], None))
        for wrong in ("", "x", "nan", "-1", "1e9"):
            self.assertEqual(self.ask(f"/api/since?project={self.id}&at={wrong}")[0], 400, wrong)


class TestWhy(PanelCase):
    def test_the_reason_for_an_agent_and_how_long_the_checks_take(self) -> None:
        self.in_this_process()
        reached, go_on = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> Any:
            if role == "implement":
                reached.set()
                go_on.wait(20)
            return implement_then_approve(h, provider, role, prompt, out)

        h = Harness(self.root, behaviour, verify_command="true")
        self.open_panel(h.repo)
        loop = threading.Thread(target=h.run, daemon=True)
        loop.start()
        self.addCleanup(loop.join, 20)
        self.addCleanup(go_on.set)
        self.assertTrue(reached.wait(20))
        self.assertTrue(self.get("overview")["live"]["why"])
        go_on.set()
        loop.join(30)
        kept = live.read_json(h.repo / ".overseer" / live.LIVE_NAME)["checks_took"]
        self.assertGreaterEqual(kept, 0)
        again = live.LiveStatus(h.repo / ".overseer", "x")
        again.start()
        now = live.read_json(h.repo / ".overseer" / live.LIVE_NAME)
        self.assertEqual((now["checks_took"], "why" in now), (kept, False))


class TestStuck(PanelCase):
    """What the panel makes of the times that it reads, with nothing that runs."""

    def setUp(self) -> None:
        super().setUp()
        self.project = panel.Project(Harness(self.root, implement_then_approve).repo)

    def sign(self, phase: str = "turn", step: Any = None, turns: Any = (), **told: Any) -> str:
        now = time.time()
        found = self.project.stuck({"phase": phase, "provider": "codex", "since": now - 3600, "began": now - 7200, "log": "none", **told}, list(turns), step)
        return found["kind"] if found else ""

    def test_silence_and_a_command_that_does_not_end(self) -> None:
        now = time.time()
        self.assertEqual(self.sign(), "quiet")
        self.assertEqual(self.sign(since=now - 60), "")
        self.assertEqual(self.sign(step={"now": {"at": now - 3500}}), "command")
        self.assertEqual(self.sign(step={"now": {"at": now - 900}}), "")
        for phase in ("verify", "waiting", "between"):
            self.assertEqual(self.sign(phase), "", phase)

    def test_a_log_that_grows_is_news(self) -> None:
        runs = self.project.root / ".overseer" / "runs"
        runs.mkdir(parents=True)
        log = runs / "turn-1-codex-out.md.log"
        log.write_text("x", encoding="utf-8")
        self.assertEqual(self.sign(log=log.name), "")
        os.utime(log, (time.time() - 1800,) * 2)
        self.assertEqual(self.sign(log=log.name), "quiet")

    def test_the_review_that_sends_the_work_back_again_and_again(self) -> None:
        now = time.time()

        def turns(*verdicts: str, ago: float = 600) -> List[Dict[str, Any]]:
            return [{"verdict": verdict, "began": now - ago} for verdict in verdicts]

        self.assertEqual(self.sign("between", turns=turns("REJECTED", "", "REJECTED", "REJECTED")), "rejected")
        self.assertEqual(self.sign("between", turns=turns("REJECTED", "REJECTED", "APPROVED", "REJECTED")), "")
        self.assertEqual(self.sign("between", turns=turns("REJECTED", "REJECTED", "REJECTED", ago=9000)), "")  # of another run

    def test_it_reaches_the_page(self) -> None:
        self.in_this_process()

        def reject(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> Any:
            done = logged(h, provider, role, prompt, out)
            return done if role in ("implement", "fix") else reply_rejected(provider, role, out)

        h = Harness(self.root / "other", reject)
        self.open_panel(h.repo)
        with mock.patch.object(panel, "REJECTIONS", 1):
            h.run()
            with h.ov.store.acquire_lock():
                h.ov.live.start()
                h.ov.live.tell(began=time.time() - 3600)
                self.assertEqual(self.get("overview")["stuck"]["kind"], "rejected")
                self.assertIn("same work back", panel.Project(h.repo).seen()["stuck"])
        self.assertIsNone(self.get("overview")["stuck"])


if __name__ == "__main__":
    unittest.main()
