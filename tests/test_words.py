"""How the terminal says names, times and amounts."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from overseer.words import clock, doing, effort_of, listed, plural, sentence, span, when, why

HOUR = 3600.0
TEN_PM = 1_767_132_000.0  # Tue 30 Dec 2025 22:00 UTC


class TestTimes(unittest.TestCase):
    def setUp(self) -> None:
        patched = mock.patch("overseer.words.time.localtime", time.gmtime)
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_day_is_there_only_when_the_hour_alone_could_mean_another_one(self) -> None:
        for hours, said, brief in (
            (2.5, "00:30", "00:30"), (-3, "19:00", "19:00"), (-23, "Mon 29 Dec 23:00", "Mon 29 Dec 23:00"),
            (13, "Wed 31 Dec 11:00", "Wed 31 Dec 11:00"), (72, "Fri 2 Jan 22:00", "Fri 2 Jan"),
        ):
            with self.subTest(hours=hours):
                self.assertEqual(clock(TEN_PM + hours * HOUR, TEN_PM), said)
                self.assertEqual(clock(TEN_PM + hours * HOUR, TEN_PM, brief=True), brief)

    def test_inside_a_sentence(self) -> None:
        self.assertEqual(when(TEN_PM + HOUR, TEN_PM), "at 23:00")
        self.assertEqual(when(TEN_PM + HOUR, TEN_PM, about=True), "at ~23:00")
        self.assertEqual(when(TEN_PM + 72 * HOUR, TEN_PM, brief=True, about=True), "on Fri 2 Jan")

    def test_spans(self) -> None:
        for seconds, said in ((0.4, "0 s"), (59, "59 s"), (72, "1 min 12 s"), (600, "10 min"), (4320, "1 h 12 min"), (86400, "1 day"), (200000, "2 days")):
            with self.subTest(seconds=seconds):
                self.assertEqual(span(seconds), said)


class TestWords(unittest.TestCase):
    def test_amounts_and_lists(self) -> None:
        self.assertEqual([plural(1, "commit"), plural(2, "commit"), plural(2, "sent back", "sent back")], ["1 commit", "2 commits", "2 sent back"])
        self.assertEqual([listed([]), listed(["a"]), listed(["a", "b"]), listed(["a", "b", "c"]), listed(["a", "b", "c", "d", "e"])], ["", "a", "a and b", "a, b and c", "a, b, c and 2 more"])

    def test_effort_of_a_turn(self) -> None:
        self.assertEqual([effort_of("sonnet/medium"), effort_of("effort=xhigh"), effort_of("some-model")], ["sonnet, medium effort", "extra high effort", "some-model"])

    def test_why_an_agent_has_the_turn(self) -> None:
        self.assertEqual(why("pinned by user request"), "you pinned it")
        self.assertEqual(why("something new that the router says"), "")

    def test_a_sentence_does_not_change_the_name_of_a_file_or_command(self) -> None:
        self.assertEqual(sentence("nothing to do"), "Nothing to do")
        for text in ("docs/plan.md is empty", "`git push` failed", "overseer.json is not valid"):
            with self.subTest(text=text):
                self.assertEqual(sentence(text), text)

    def test_what_an_agent_does(self) -> None:
        self.assertEqual(doing("claude", "implement"), "is building")
        self.assertEqual(doing("codex", "review", gate="review", authors=["claude"]), "is reviewing Claude's work")
        self.assertEqual(doing("codex", "review", gate="review", authors=["claude", "codex"]), "is reviewing Claude's work and its own")
        self.assertEqual(doing("codex", "review", gate="review", authors=["codex"]), "is reviewing its own work")


if __name__ == "__main__":
    unittest.main()
