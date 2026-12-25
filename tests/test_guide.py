"""The guide of a project: which document it is, what it says to do next, and what runs when no goal was given."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from overseer import guide
from overseer.config import OverseerConfig

from .helpers import Harness, implement_then_approve
from .test_panel import PanelCase


class TestWhichDocument(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve() / "repo"
        (self.root / "docs").mkdir(parents=True)

    def found(self, **config: str) -> str:
        return guide.find_guide(OverseerConfig(repo_root=self.root, **config)).path

    def test_the_one_in_the_configuration_goes_first(self) -> None:
        (self.root / "PLAN.md").write_text("x", encoding="utf-8")
        self.assertEqual(self.found(state_file="docs/mine.md"), "docs/mine.md")
        self.assertTrue(guide.find_guide(OverseerConfig(repo_root=self.root, state_file="docs/mine.md")).configured)

    def test_the_usual_names_in_the_order_of_their_likeliness(self) -> None:
        self.assertEqual(self.found(), "")
        for name in ("docs/Estado_do_Projeto.md", "docs/ROADMAP.md", "todo.md", "PLAN.md"):
            (self.root / name).write_text("x", encoding="utf-8")
            with self.subTest(name=name):
                self.assertEqual(self.found(), name)

    def test_neither_a_directory_nor_a_link_that_leads_out(self) -> None:
        (self.root.parent / "secret.md").write_text("key", encoding="utf-8")
        (self.root / "plan.md").mkdir()
        os.symlink(self.root.parent / "secret.md", self.root / "TODO.md")
        self.assertEqual(self.found(), "")


class TestNextTasks(unittest.TestCase):
    def test_what_it_says_to_do_first(self) -> None:
        for text, tasks in (
            ("# Shop\n- [x] Catalog\n- [ ] The **cart**\n  1. [ ] [Pay](https://x.example) with `card`\n", ["The cart", "Pay with card"]),
            ("## Done\n- Catalog\n\n## What comes next\n1. Cart\n2. Payment\n\n## Rules\n- No jQuery\n", ["Cart", "Payment"]),
            ("## Agora\n\n## Próximos passos\n- Sons\n", ["Sons"]),
            ("## Next\n```\n- not this\n# nor this\n```\n- [x] done\n- Cart\n", ["Cart"]),
            ("Only prose.\n", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(guide.next_tasks(text), tasks)

    def test_a_long_one_ends_at_a_sentence_or_at_a_word(self) -> None:
        sentence = "The cart keeps what the user put there for a week. " + "And more about it " * 12
        self.assertEqual(guide.next_tasks(f"- [ ] {sentence}"), ["The cart keeps what the user put there for a week"])
        cut = guide.next_tasks("- [ ] " + "palavra " * 40)[0]
        self.assertTrue(cut.endswith("palavra…") and len(cut) <= 140, cut)


class TestTheRun(PanelCase):
    """What a turn gets when the user says nothing."""

    def told(self, h: Harness, goal: str = "") -> str:
        h.ov.run_autonomous_loop(goal, max_steps=1)
        return h.prompts[0][2]

    def test_without_a_goal_it_follows_the_guide_and_says_which(self) -> None:
        h = Harness(self.root, implement_then_approve)
        (h.repo / "TODO.md").write_text("# Shop\n- [ ] The cart\n", encoding="utf-8")
        prompt = self.told(h)
        self.assertIn(guide.DEFAULT_GOAL, prompt)
        self.assertIn("The cart", prompt)
        self.assertIn("following `TODO.md`", h.out.getvalue())

    def test_the_goal_that_is_kept_holds_until_another_is_given(self) -> None:
        h = Harness(self.root, implement_then_approve)
        guide.save_goal(h.repo, "  Only the sounds ")
        self.assertIn("Only the sounds", self.told(h))
        self.assertIn("the goal kept for this project: Only the sounds", h.out.getvalue())
        other = Harness(self.root / "other", implement_then_approve)
        guide.save_goal(other.repo, "Only the sounds")
        self.assertNotIn("Only the sounds", self.told(other, "Fix the door"))

    def test_a_damaged_goal_is_no_goal(self) -> None:
        repo = Harness(self.root, implement_then_approve).repo
        guide.save_goal(repo, "x")
        kept = next((self.root / "state").rglob("goal.json"))
        for text in ("{", "[]", '{"goal": 3}', '{"goal": null}'):
            kept.write_text(text, encoding="utf-8")
            self.assertEqual(guide.load_goal(repo), "")
        guide.save_goal(repo, "")
        self.assertEqual(json.loads(kept.read_text(encoding="utf-8")), {"goal": ""})


class TestInThePanel(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve)
        self.open_panel(self.h.repo)

    def test_it_shows_the_guide_and_what_comes_next(self) -> None:
        self.assertEqual({k: self.get("overview")["guide"][k] for k in ("path", "there", "tasks")}, {"path": "", "there": False, "tasks": []})
        (self.h.repo / "PLAN.md").write_text("".join(f"- [ ] Task {n}\n" for n in range(5)), encoding="utf-8")
        shown = self.get("overview")["guide"]
        self.assertEqual((shown["path"], shown["tasks"], shown["more"]), ("PLAN.md", ["Task 0", "Task 1", "Task 2"], 2))
        self.assertIn("Task 4", self.get("text", path=shown["file"])["text"])

    def test_an_agent_writes_the_one_that_is_missing(self) -> None:
        usage = {"quotas": self.h.ov.quotas(), "env": {}, "problems": []}
        with mock.patch("overseer.panel.Project._read_usage", lambda _self: usage), mock.patch("overseer.panel.Project.send") as sent:
            code, reply = self.post("guide", about="A shop for board games")
            self.assertEqual((code, reply["agent"]), (200, sent.call_args[0][0]))
            self.assertEqual(sent.call_args[0][1], "implement")
            for part in ("`PLAN.md`", "A shop for board games", "## Now"):
                self.assertIn(part, sent.call_args[0][2])
            (self.h.repo / "PLAN.md").write_text("x", encoding="utf-8")
            self.assertEqual(self.post("guide", about="")[0], 409)
            self.assertEqual(sent.call_count, 1)

    def test_the_goal_is_kept_only_when_the_user_says_so(self) -> None:
        usage = {"quotas": self.h.ov.quotas(), "env": {}, "problems": []}
        with mock.patch("overseer.tell._run"), mock.patch("overseer.panel.Project._read_usage", lambda _self: usage):
            for keep, kept in ((None, ""), (True, "Draw"), (None, "Draw"), (False, "")):
                body = {} if keep is None else {"keep": keep}
                self.assertEqual(self.post("start", goal="Draw", steps=None, **body)[0], 200)
                self.assertEqual((guide.load_goal(self.h.repo), self.get("overview")["goal"]), (kept, kept))


if __name__ == "__main__":
    unittest.main()
