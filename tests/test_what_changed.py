"""What the panel tells about work that nobody watched: commits and their files, what was done since, why an agent was
chosen, and the signs that a run needs somebody."""

from __future__ import annotations

import os
import pathlib
import threading
import time
import unittest
from typing import Any, Dict, List, Tuple
from unittest import mock

from overseer import history, live, panel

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


class TestWorkThatWasDone(unittest.TestCase):
    @staticmethod
    def turn(began: float, ended: Any, role: str = "implement", said: str = "Did it.", verdict: str = "", provider: str = "codex") -> Dict[str, Any]:
        return {"began": began, "ended": ended, "role": role, "first": said, "verdict": verdict, "provider": provider}

    @staticmethod
    def told(turns: List[Dict[str, Any]], *commits: Tuple[int, str]) -> List[Tuple[float, str, List[str], str]]:
        found = history.work_of(turns, [{"at": at, "subject": subject} for at, subject in commits])
        return [(w["at"], w["agent"], w["commits"], w["said"]) for w in found]

    def test_a_commit_goes_with_the_turn_that_made_it(self) -> None:
        turns = [self.turn(300.5, 400.2, said="Second."), self.turn(100.5, 200.7, said="First.")]
        self.assertEqual(self.told(turns, (200, "one"), (401, "two")), [(400.2, "codex", ["two"], "Second."), (200.7, "codex", ["one"], "First.")])

    def test_a_commit_of_the_user_is_not_put_in_the_mouth_of_an_agent(self) -> None:
        turns = [self.turn(100.0, 200.0), self.turn(900.0, 950.0, role="review", verdict="APPROVED", said="Fine."), self.turn(1000.0, 1100.0, said="Next.")]
        found = self.told(turns, (201, "by the agent"), (500, "by the user"), (960, "after a review"), (50, "before all"))
        self.assertEqual(found, [(1100.0, "codex", [], "Next."), (960, "", ["after a review"], ""), (500, "", ["by the user"], ""), (200.0, "codex", ["by the agent"], "Did it."), (50, "", ["before all"], "")])
        self.assertEqual(self.told([self.turn(100.0, 200.0)], (900, "much later")), [(900, "", ["much later"], ""), (200.0, "codex", [], "Did it.")])

    def test_an_agent_that_commits_by_itself_keeps_all_of_them(self) -> None:
        self.assertEqual(self.told([self.turn(100.0, 200.0)], (120, "a"), (150, "b"), (201, "c")), [(200.0, "codex", ["a", "b", "c"], "Did it.")])

    def test_agents_that_worked_at_the_same_time(self) -> None:
        turns = [{**self.turn(100.0, 300.0, said="One."), "own_second": 1}, {**self.turn(110.0, 200.0, said="Two.", provider="claude"), "own_second": 2}, {**self.turn(210.0, 280.0, said="Three.", provider="claude"), "own_second": 2}]
        self.assertEqual(
            self.told(turns, (202, "of two"), (282, "of three"), (301, "of one"), (150, "by itself")),
            [(300.0, "codex", ["by itself", "of one"], "One."), (280.0, "claude", ["of three"], "Three."), (200.0, "claude", ["of two"], "Two.")],
        )

    def test_the_fourth_of_them(self) -> None:
        turns = [{**self.turn(100.0, 200.0, said="One."), "own_second": 1}, {**self.turn(100.0, 200.0, said="Four.", provider="claude"), "own_second": 4}]
        self.assertEqual(self.told(turns, (201, "of one"), (204, "of four")), [(200.0, "codex", ["of one"], "One."), (200.0, "claude", ["of four"], "Four.")])

    def test_why_something_came_back_but_no_approval_and_no_turn_that_goes_on(self) -> None:
        turns = [self.turn(100.0, 200.0, role="review", verdict="REJECTED", said="It breaks the door."), self.turn(300.0, 400.0, role="re_review", verdict="APPROVED"), self.turn(500.0, None, said=""), self.turn(600.0, 700.0, said="")]
        self.assertEqual(self.told(turns), [(200.0, "codex", [], "It breaks the door.")])


class TestWhatAnAgentSaidOfIt(unittest.TestCase):
    def test_the_first_paragraph_of_the_report_whole(self) -> None:
        long = "The lamps are drawn and the bay shows them, " + "each with a light of its own, " * 30 + "as the plan asks."
        for answer, said in (
            (long, long),
            (f"**Status: DONE.** {long}\n\n- More.", long),
            ("I started the tests.\nWaiting for them.\n**Status: DONE.** The door opens. It has no key yet.\n\nMore.", "The door opens. It has no key yet."),
            ("Status: DONE_WITH_CONCERNS\n\nThe door opens, but slowly.", "The door opens, but slowly."),
            ("The door opens now.\n\nStatus: DONE", "The door opens now."),  # nothing comes after it
            ("The door opens when the lamp is lit and\nthe key was found, or\nbroken.\nMore of it.", "The door opens when the lamp is lit and the key was found, or broken."),
            ("What the door does now\n- opens\n- closes", "What the door does now"),
            ("What the door does now\n**Files**", "What the door does now"),
            ("I changed [door.gd](file:///home/me/door.gd#L3) and `key.gd`.", "I changed door.gd and key.gd."),
            ("**Spec ✅ · Approved**\n\nI read the commit, and it is right.", "I read the commit, and it is right."),
            ("", ""), ("Done.", ""),
        ):
            with self.subTest(answer=answer[:60]):
                self.assertEqual(history.opening_of(answer), said)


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
        for phase in ("verify", "waiting"):
            self.assertEqual(self.sign(phase), "", phase)

    def test_nothing_that_goes_on_after_a_turn(self) -> None:
        self.assertEqual((self.sign("between"), self.sign("between", since=time.time() - 1700)), ("after", ""))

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
            return [{"verdict": verdict, "began": now - ago, "story": "Light the pier"} for verdict in verdicts]

        def sign(*of: Dict[str, Any]) -> str:
            return self.sign("between", turns=of, since=now - 60)

        self.assertEqual(sign(*turns("REJECTED", "", "REJECTED", "REJECTED")), "")  # an agent looks at why first
        self.assertEqual(sign(*turns("REJECTED", "", "REJECTED", "REJECTED", "REJECTED")), "rejected")  # nobody could
        look = {"verdict": "", "role": "mediate", "began": now - 600, "story": "Light the pier"}
        self.assertEqual((sign(look, *turns(*["REJECTED"] * 4)), sign(*turns("REJECTED"), look, *turns(*["REJECTED"] * 3))), ("", ""))
        self.assertEqual(sign(*({**turn, "story": ""} for turn in turns("REJECTED", "REJECTED", "REJECTED"))), "rejected")  # without stories nobody does
        self.assertEqual(sign(*turns("REJECTED", "REJECTED", "APPROVED", "REJECTED")), "")
        self.assertEqual(sign(*turns(*["REJECTED"] * 4, ago=9000)), "")  # of another run
        other = {"verdict": "", "began": now - 60, "story": "Ring the bell"}
        self.assertEqual(sign(other, *turns(*["REJECTED"] * 4)), "")  # of the story before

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
