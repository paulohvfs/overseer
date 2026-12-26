"""What the terminal shows of the agents, of what was done, and of how a run ended."""

from __future__ import annotations

import subprocess
import time
import unittest
from typing import Any, Dict, List
from unittest import mock

from overseer.board import Standing, agent_rows, away_row, decision_rows, ended_rows, recap_rows, render_header, waiting_row
from overseer.costs import Cost
from overseer.quotas import ProviderQuota, WindowQuota
from overseer.ui import ANSI_RE, visible_len

from tests.helpers import NOW

HOUR = 3600.0
DAY = 86400.0
WIDTHS = (24, 30, 46, 60, 94, 100, 120)


def _healthy() -> Dict[str, ProviderQuota]:
    return {
        "claude": ProviderQuota("claude", "available", WindowQuota(10.0, NOW + HOUR), WindowQuota(30.0, NOW + DAY)),
        "codex": ProviderQuota("codex", "available", WindowQuota(40.0, NOW + HOUR), WindowQuota(35.0, NOW + DAY)),
        "antigravity": ProviderQuota("antigravity", "available", WindowQuota(10.0, NOW + HOUR), WindowQuota(30.0, NOW + DAY)),
    }


def _rows(q: ProviderQuota, at: Standing = Standing(), *, cols: int = 100, **how: Any) -> str:
    return "\n".join(agent_rows({q.provider: q}, at, now=NOW, cols=cols, color=False, **how))


class TestWidth(unittest.TestCase):
    """No line is wider than the terminal: it would wrap it, and the rest of the page would lose its shape."""

    def _fits(self, rows: List[str], cols: int) -> None:
        for line in "\n".join(rows).splitlines():
            self.assertLessEqual(visible_len(line), cols, line)

    def test_header_with_everything_that_can_be_long(self) -> None:
        quotas = _healthy()
        # The reason that quotas.py gives when `agy usage` times out.
        quotas["antigravity"] = ProviderQuota("antigravity", "no_data", reason=f"failed to query agy usage: {subprocess.TimeoutExpired(['agy', 'usage', '--json'], 20)}")
        quotas["an-agent-with-a-long-name"] = ProviderQuota("an-agent-with-a-long-name", "login_failed", reason="run `an-agent-with-a-long-name login` to log in again")
        at = Standing(builds="codex", reviews="claude", held={"codex": NOW + 2 * DAY}, resets={"codex": {"count": 3, "ends": [NOW + DAY], "auto": True, "used_at": NOW, "by_user": False}})
        name = "acme-platform-monorepo-backend-services-and-internal-tooling-2026-migration"
        for cols in WIDTHS:
            for color in (True, False):
                with self.subTest(cols=cols, color=color):
                    self._fits([render_header(quotas, at, project_name=name, branch="feat/a-branch-with-a-long-name", now=NOW, cols=cols, color=color)], cols)
                    self._fits(agent_rows(quotas, at, now=NOW, cols=cols, detail=True, shell=True, color=color), cols)

    def test_what_was_done_and_what_waits(self) -> None:
        work = [{"at": NOW - n * HOUR, "agent": "claude", "said": "The pier has its lamp, 日本語 and all. " * 4, "commits": [f"feat(art): light number {n} at the end of the pier"], "rejected": False} for n in range(3)]
        done = {"at": NOW - 5 * HOUR, "seconds": 9000, "agents": {"claude": 3}, "work": work, "commits": ["a"], "approved": 2, "rejected": 1}
        asked = [{"id": "which-light", "title": "Which light for the pier, of the three that were drawn?", "context": "It is seen from the whole bay. " * 3, "why": "", "options": [{"id": "warm", "text": "A warm one, " * 9}], "recommended": "warm"}]
        for cols in WIDTHS:
            with self.subTest(cols=cols):
                self._fits([*away_row(done, now=NOW, cols=cols), *recap_rows(done, now=NOW, cols=cols), *waiting_row(asked, cols=cols), *decision_rows(asked, cols=cols)], cols)
                self._fits(ended_rows({"claude": {"built": 4, "reviewed": 1}, "codex": {"built": 2}}, steps=6, commits=9, waiting=0, gated=True, pushed=True, cols=cols), cols)


class TestStateOfAnAgent(unittest.TestCase):
    def test_who_is_next_who_works_and_who_rests(self) -> None:
        free = _healthy()["codex"]
        for at, said in (
            (Standing(), "ready"), (Standing(builds="codex"), "builds next"), (Standing(reviews="codex"), "reviews next"),
            (Standing(builds="codex", working={"codex": "building"}), "building"), (Standing(reviews="codex", held={"codex": NOW + HOUR}), "only reviews"),
        ):
            with self.subTest(said=said):
                self.assertIn(said, _rows(free, at))
        for status, said in (("limit_reached", "resting"), ("cooldown", "resting"), ("login_failed", "logged out"), ("unpaid", "retired"), ("left_out", "left out")):
            with self.subTest(status=status):
                self.assertIn(said, _rows(ProviderQuota("codex", status), Standing(builds="codex")))

    def test_the_mark_of_even_use_and_the_words_for_it(self) -> None:
        def week(used: float) -> str:
            return _rows(ProviderQuota("codex", "available", None, WindowQuota(used, NOW + 3.5 * DAY), weekly_limit_pct=80.0))

        self.assertRegex(week(20.0), r"━+─+┃.* 20%  20% in reserve")
        self.assertRegex(week(70.0), r"━+┃━+.* 70%  30% in deficit")
        self.assertIn("on pace", week(41.0))

    def test_when_a_window_ends(self) -> None:
        with mock.patch("overseer.words.time.localtime", time.gmtime):
            day, later = time.strftime("%a", time.gmtime(NOW + 3 * DAY)), WindowQuota(20.0, NOW + 3 * DAY)
            self.assertRegex(_rows(ProviderQuota("codex", "available", None, later)), rf"resets {day} \d+ \w+\n")
            hour = time.strftime("%H:%M", time.gmtime(NOW + HOUR))
            self.assertRegex(_rows(ProviderQuota("codex", "limit_reached", WindowQuota(95.0, NOW + HOUR), None)), rf"95% +back at {hour}\n")
            self.assertRegex(_rows(ProviderQuota("codex", "limit_reached", None, WindowQuota(95.0, NOW + 3 * DAY))), rf"95% +back on {day} \d+ \w+\n")

    def test_usage_is_shown_under_the_real_length_of_each_window(self) -> None:
        for short, long, labels in ((300, 10080, ("5h", "wk")), (None, None, ("5h", "wk")), (180, 43200, ("3h", "30d"))):
            q = ProviderQuota("codex", "available", WindowQuota(10.0, NOW + HOUR, short), WindowQuota(20.0, NOW + DAY, long))
            for cols in (40, 100):
                with self.subTest(short=short, long=long, cols=cols):
                    self.assertRegex(_rows(q, cols=cols), rf"(?s) {labels[0]} +\D*10%.* {labels[1]} +\D*20%")

    def test_what_a_turn_takes_and_why_there_is_no_usage_only_when_asked(self) -> None:
        measured = ProviderQuota("codex", "available", WindowQuota(10.0, NOW + HOUR), None, costs={"build": Cost(7.0), "review": Cost(0.4)})
        self.assertIn("A build usually takes 7% of the 5 hours, and a review less than 1%.", _rows(measured, detail=True))
        self.assertNotIn("usually", _rows(measured))
        silent = ProviderQuota("codex", "no_data", reason="it did not answer")
        self.assertIn("Its usage is not known: it did not answer", _rows(silent, detail=True))
        self.assertTrue(_rows(silent).endswith("Its usage is not known"))

    def test_a_free_reset_and_how_to_use_it(self) -> None:
        def shown(count: int, *, used_at: Any = None, auto: bool = True, **how: Any) -> str:
            free = {"count": count, "ends": [NOW + HOUR] * count, "auto": auto, "used_at": used_at, "by_user": False}
            return _rows(_healthy()["codex"], Standing(resets={"codex": free}), **how)

        self.assertRegex(shown(1), r"↻ 1 free reset, expires \d\d:\d\d   /reset codex$")
        self.assertRegex(shown(2), r"↻ 2 free resets, the first expires \d\d:\d\d ")
        self.assertIn("overseer reset codex uses it now", shown(1, detail=True, shell=True))
        self.assertIn("If you forget it, Overseer uses it", shown(1, detail=True))
        self.assertIn("If you forget it, it expires.", shown(1, detail=True, auto=False))
        self.assertIn("Overseer used a free reset", shown(0, used_at=NOW - HOUR, detail=True))
        self.assertNotIn("reset codex", shown(0, used_at=NOW - HOUR, detail=True))


class TestWhatWasDone(unittest.TestCase):
    def _done(self, *work: Dict[str, Any], **more: Any) -> Dict[str, Any]:
        return {"at": NOW - 5 * HOUR, "seconds": 0, "agents": {}, "work": list(work), "commits": [c for w in work for c in w["commits"]], "approved": 0, "rejected": 0, **more}

    @staticmethod
    def _work(said: str, *commits: str, hours: float = 1.0, rejected: bool = False) -> Dict[str, Any]:
        return {"at": NOW - hours * HOUR, "agent": "claude", "said": said, "commits": list(commits), "rejected": rejected}

    def _recap(self, done: Dict[str, Any], *, every: bool = False) -> str:
        return "\n".join(recap_rows(done, now=NOW, cols=100, every=every, color=False))

    def test_one_line_for_who_comes_back_and_none_without_work(self) -> None:
        self.assertEqual(away_row(self._done(), now=NOW, cols=100, color=False), [])
        [line] = away_row(self._done(self._work("Done.", "a", "b"), approved=1, rejected=2), now=NOW, cols=100, color=False)
        self.assertRegex(line, r"While you were away  since .*\d\d:\d\d  2 commits, 1 approval, 2 sent back   /recap$")

    def test_the_last_work_is_next_to_the_prompt(self) -> None:
        shown = self._recap(self._done(self._work("The newest.", "c", hours=1), self._work("The oldest.", "a", hours=3)))
        self.assertLess(shown.index("The oldest."), shown.index("The newest."))

    def test_what_led_to_no_commit_is_counted_and_shown_when_asked(self) -> None:
        done = self._done(self._work("The lamp is lit.", "feat: light it"), self._work("It flickers.", rejected=True))
        self.assertIn("1 other turn on the way there: /recap all", self._recap(done))
        self.assertNotIn("It flickers.", self._recap(done))
        self.assertIn("Claude sent the work back", self._recap(done, every=True))
        self.assertIn("It flickers.", self._recap(self._done(self._work("It flickers.", rejected=True))))

    def test_text_of_an_agent_cannot_move_the_cursor(self) -> None:
        self.assertNotIn("\x1b", self._recap(self._done(self._work("Lit.\x1b[2J\rgone", "feat: \x1b]0;x\x07light"))))


class TestDecisions(unittest.TestCase):
    ITEM = {"id": "light", "title": "Which light?", "context": "", "why": "", "options": [{"id": "warm", "text": "Warm"}, {"id": "cold", "text": "Cold"}], "recommended": "cold"}

    def test_the_line_that_answers_with_what_is_recommended(self) -> None:
        shown = "\n".join(decision_rows([self.ITEM], cols=100, color=False))
        self.assertRegex(shown, r"cold  Cold  recommended")
        self.assertIn("/answer light cold", shown)
        self.assertIn("overseer answer light warm", "\n".join(decision_rows([{**self.ITEM, "recommended": ""}], cols=100, shell=True, color=False)))

    def test_how_many_wait_with_the_first(self) -> None:
        self.assertEqual(waiting_row([], cols=100), [])
        self.assertEqual(waiting_row([self.ITEM], cols=100, color=False), ["  ! 1 decision waits for you   Which light?   /decisions"])
        self.assertIn("2 decisions wait for you", waiting_row([self.ITEM, self.ITEM], cols=100, color=False)[0])


class TestEndOfARun(unittest.TestCase):
    def _said(self, **how: Any) -> str:
        return ANSI_RE.sub("", ended_rows({"claude": {"built": 1, "reviewed": 0}}, **{"steps": 1, "commits": 1, "waiting": 0, "gated": True, "pushed": True, "cols": 100, **how})[0]).strip()

    def test_it_claims_only_what_is_so(self) -> None:
        self.assertEqual(self._said(), "1 step, 1 commit, approved and pushed.")
        self.assertEqual(self._said(steps=6, commits=9), "6 steps, 9 commits, all approved and pushed.")
        self.assertEqual(self._said(commits=2, pushed=False), "1 step, 2 commits, all approved.")
        self.assertEqual(self._said(commits=2, gated=False), "1 step, 2 commits, all pushed.")
        self.assertEqual(self._said(commits=2, waiting=1), "1 step, 2 commits, 1 not approved yet.")
        self.assertEqual(self._said(commits=0), "1 step, no commit.")

    def test_who_did_what(self) -> None:
        rows = ended_rows({"claude": {"built": 4, "reviewed": 1}, "codex": {"built": 0, "reviewed": 5}}, steps=1, commits=1, waiting=0, gated=True, pushed=True, cols=100, color=False)
        self.assertEqual(rows[1].strip(), "Claude built 4 and reviewed 1 · Codex reviewed 5")
        rows = ended_rows({"claude": {"built": 4, "reviewed": 1, "planned": 2}, "codex": {"built": 0, "reviewed": 0, "planned": 1}}, steps=0, commits=0, waiting=0, gated=True, pushed=True, cols=100, color=False)
        self.assertEqual([row.strip() for row in rows], ["Nothing was built.", "Claude built 4, reviewed 1 and planned · Codex planned"])


if __name__ == "__main__":
    unittest.main()
