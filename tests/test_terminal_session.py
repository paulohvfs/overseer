"""What a session in the terminal tells besides the turns: what was missed, the free resets, how a run ended."""

from __future__ import annotations

import pathlib
import re
import tempfile
import time
import unittest
from typing import Any, Dict, Iterator, List
from unittest import mock

from overseer import history, live, orchestrator, resets
from overseer.history import AWAY_SECONDS, Presence
from overseer.ui import ANSI_RE, format_notice, format_spinner_line, visible_len

from tests.helpers import Harness, implement_then_approve, reply
from tests.test_what_changed import logged

STAGES = ("Write", "Check", "Review", "Push")


class SessionCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        kept = mock.patch.object(history, "project_dir", lambda _repo: self.root / "kept")
        kept.start()
        self.addCleanup(kept.stop)

    def typed(self, h: Harness, *lines: str, header: bool = False) -> str:
        """What these lines at the prompt print."""
        feed: Iterator[str] = iter([*lines, "/exit"])
        before = len(h.notices())
        h.ov.run_repl(lambda _prompt: next(feed), draw_initial_header=header)
        return h.notices()[before:]


class TestWhileTheUserWasAway(SessionCase):
    def test_since_when(self) -> None:
        here = Presence(self.root)
        self.assertEqual((here.gone_since(1000), here.away_since(1000)), (None, None))  # nobody was here before
        here.typed(1000)
        self.assertIsNone(here.gone_since(1000 + AWAY_SECONDS - 1))
        back = 1000 + AWAY_SECONDS
        self.assertEqual((here.gone_since(back), here.away_since(back)), (1000, 1000))
        here.typed(back)  # back, so it is told once, and /recap still knows
        self.assertEqual((here.gone_since(back + 1), here.away_since(back + 1)), (None, 1000))
        here.typed(back + 60)
        self.assertEqual(here.away_since(back + 61), 1000)

    def test_a_session_begins_with_it_and_recap_tells_all(self) -> None:
        h = Harness(self.root, logged)
        self.assertIn("No agent has worked here yet", self.typed(h, "/recap"))
        h.ov.presence.typed(time.time() - 2 * AWAY_SECONDS)
        h.run()
        first = self.typed(h, "/recap", header=True)
        self.assertRegex(first, r"While you were away  since [^\n]*  \d commits, 1 approval   /recap\n")
        self.assertRegex(first, r"What was done [^\n]*\n[^\n]*\d commits, 1 approval\n")
        # The answer had only lines for Overseer. Git counts in whole seconds, so the first commit can be in the turn's second.
        self.assertRegex(first, r"\d\d:\d\d  (init, )?feat: add feature.txt\n")
        again = self.typed(h, "/recap", header=True)
        self.assertNotIn("While you were away", again)
        self.assertIn("feat: add feature.txt", again)

    def test_recap_takes_only_all(self) -> None:
        self.assertIn("Usage: /recap [all]", self.typed(Harness(self.root, logged), "/recap yesterday"))


class TestFreeResets(SessionCase):
    def reset(self, line: str, *ends: float, fails: str = "") -> str:
        h = Harness(self.root / f"r{time.monotonic_ns()}", implement_then_approve)
        self.used: List[Dict[str, Any]] = []

        def use(*_args: Any, **how: Any) -> None:
            self.used.append(how)
            if fails:
                raise resets.CannotReset(fails)

        there = [{"id": f"r{n}", "until": time.time() + end} for n, end in enumerate(ends)]
        with mock.patch.object(resets, "free_resets", lambda _account, _now: there), mock.patch.object(resets, "use_reset", use):
            return self.typed(h, line)

    def test_without_a_name_none_is_used(self) -> None:
        said = self.reset("/reset", 3600, 7200)
        self.assertRegex(said, r"↻ Codex has 2 free resets\. The first expires \d\d:\d\d  /reset codex uses one now")
        self.assertEqual(self.used, [])
        self.assertIn("Codex has no free reset now", self.reset("/reset"))

    def test_with_its_name_one_is_used_by_the_user(self) -> None:
        self.assertIn("The free reset is used", self.reset("/reset codex", 3600))
        self.assertEqual(self.used, [{"by_user": True}])
        self.assertIn("Codex is far from its limit", self.reset("/reset codex", 3600, fails="Codex is far from its limit"))

    def test_those_of_the_others_only_a_person_can_use(self) -> None:
        self.assertIn("Only a person can use those of Claude: `/limit-reset` in Claude Code shows them", self.reset("/reset claude", 3600))
        self.assertIn("Usage: /reset [codex]", self.reset("/reset all", 3600))
        self.assertEqual(self.used, [])


class TestARun(SessionCase):
    def test_it_ends_with_what_it_amounts_to(self) -> None:
        h = Harness(self.root, implement_then_approve)
        h.run()
        said = h.notices()
        self.assertRegex(said, r"── Done ─+ \d+ s\n\n  1 step, 1 commit, approved and pushed\.\n  Codex built 1 · Antigravity reviewed 1\n")

    def test_one_that_did_not_finish_says_so(self) -> None:
        h = Harness(self.root, lambda h, provider, role, _text, out: h.ov.handle_live_line("/pause") or reply(provider, role, out, "Half.\nOVERSEER_NEXT: CONTINUE\n"))
        h.run(max_steps=3)
        self.assertRegex(h.notices(), r"Paused, as you asked\n\n── Paused ─+")

    def test_without_quota_it_tells_who_is_back_first(self) -> None:
        h = Harness(self.root, implement_then_approve, codex_5h=95.0, agy=(99.0, 99.0))
        h.run()
        self.assertRegex(h.notices(), r"! Paused: no agent has quota left\. \w+ is back (at|on) [^\n]+\n")
        with mock.patch.object(h.ov, "_goes_on", return_value=True):  # then the wait tells it, but not any other reason
            before = h.notices()
            h.ov._tell_pause("no agent has quota left", nobody=True, color=False)
            self.assertEqual(h.notices(), before)
            h.ov._tell_pause("Overseer cannot run here", nobody=False, color=False)
            self.assertTrue(h.notices().endswith("! Paused: Overseer cannot run here\n"), h.notices())

    def test_why_an_agent_has_the_turn_is_told_when_that_changes(self) -> None:
        def work(h: Harness, provider: str, role: str, text: str, out: pathlib.Path) -> Any:
            done = implement_then_approve(h, provider, role, text, out)
            out.write_text(out.read_text(encoding="utf-8").replace("NEXT: DONE", "NEXT: CONTINUE"), encoding="utf-8")
            return done

        h = Harness(self.root, work)
        h.run(max_steps=3)
        self.assertGreater(h.notices().count("Codex is building"), 1)
        self.assertEqual(h.notices().count("it has the most quota left"), 1)

    def test_lines_for_overseer_are_not_shown(self) -> None:
        h = Harness(self.root, implement_then_approve)
        h.run()
        self.assertNotRegex(h.notices(), r"OVERSEER_\w+:")
        self.assertNotIn("\n\n\n", h.notices())  # an answer with nothing else leaves no gap

    def test_the_end_of_what_the_checks_printed_is_shown_when_they_fail(self) -> None:
        h = Harness(self.root, implement_then_approve, verify_command="for n in 1 2 3 4 5; do echo line $n; done; exit 3", max_consecutive_failures=1)
        h.run()
        self.assertRegex(h.notices(), r"! The checks failed: exit 3\n    line 3\n    line 4\n    line 5\n")

    def test_the_panel_gets_what_each_event_is_about(self) -> None:
        h = Harness(self.root, implement_then_approve)
        h.run()
        told = live.read_json(h.repo / ".overseer" / live.LIVE_NAME)
        about = {event["about"]: event["text"] for event in told["events"]}
        self.assertLessEqual({"step", "agent", "commit", "push"}, set(about))
        self.assertRegex(about["commit"], r"^Committed \w{7} · ")
        self.assertNotIn(told["ended"]["about"], ("step", "agent"))
        self.assertEqual(format_notice("Paused", more="/resume goes on", color=False).text, "Paused")  # type: ignore[attr-defined]


class TestStatusLine(unittest.TestCase):
    def line(self, cols: int, *, color: bool = False, **how: Any) -> str:
        return format_spinner_line("⠋", "claude", "Make art/ferry.svg", 72, max_cols=cols, color=color, stages=STAGES, stage="Review", **how)

    def test_where_the_step_is_without_color_too(self) -> None:
        self.assertEqual(self.line(100), "⠋ Write ─ Check ─ [Review] ─ Push  ✦ Claude  Make art/ferry.svg  1 min 12 s")
        self.assertIn("\x1b[7m", self.line(100, color=True))

    def test_what_does_not_fit_goes_away_and_the_time_stays(self) -> None:
        for cols in range(16, 101):
            with self.subTest(cols=cols):
                line = ANSI_RE.sub("", self.line(cols, color=True, queued=2))
                self.assertLessEqual(visible_len(line), cols)
                if cols >= 30:
                    self.assertTrue("Review" in line and re.search(r"1 min 12 s  \+2$", line), line)

    def test_outside_a_step_it_tells_only_who_works(self) -> None:
        self.assertEqual(format_spinner_line("⠋", "codex", "Thinking", 3, color=False), "⠋ ◈ Codex  Thinking  3 s")

    def test_no_agent_is_shown_where_none_works(self) -> None:
        self.assertEqual(format_spinner_line("⠋", "", "make test", 3, color=False, stages=STAGES, stage="Check"), "⠋ Write ─ [Check] ─ Review ─ Push  make test  3 s")
        self.assertEqual(format_spinner_line("◷", "", "Waiting", 3, color=False), "◷ Waiting  3 s")


if __name__ == "__main__":
    unittest.main()
