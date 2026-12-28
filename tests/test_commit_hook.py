"""A hook of the repository that does not let a commit through: an agent gets what it said, and a night goes on without that story."""

from __future__ import annotations

import os
import pathlib
import tempfile
import unittest
from typing import List

from overseer import hands
from overseer.providers import ProviderResult

from .helpers import REVIEW_ROLES, Harness, git, install_hook, reply, reply_approved, wait_for
from .test_hands import BELL, LAMP, PIER, HandCase
from .test_story_run import StoryCase, a_plan, title_in

LINT = 'if git diff --cached | grep -q "^+.*TABS"; then echo "lint: no TABS in line 1"; exit 1; fi'
TOLD = "did not let `git commit` through"


@unittest.skipUnless(os.name == "posix", "shell hooks")
class TestATurn(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()

    def harness(self, *writes: str, fix: str = "", hook: str = LINT, name: str = "pre-commit") -> Harness:
        """The n-th turn that writes leaves the n-th of these, and the last one again after that."""
        texts = list(writes)

        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return reply_approved(provider, role, out)
            (h.repo / "feature.txt").write_text(texts.pop(0) if len(texts) > 1 else texts[0], encoding="utf-8")
            return reply(provider, role, out, f"{fix if TOLD in prompt else 'Suggested commit: feat: the lamp'}\nOVERSEER_NEXT: DONE\n")

        h = Harness(self.root, turn)
        install_hook(h.repo, name, hook)
        return h

    def test_an_agent_fixes_what_it_found(self) -> None:
        h = self.harness("TABS\n", "spaces\n")
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "implement"), ("antigravity", "review")])
        self.assertIn("lint: no TABS in line 1", h.prompts[1][2])
        self.assertEqual(git(h.repo, "log", "-1", "--format=%s"), "feat: the lamp")  # the fix gave no other message
        self.assertEqual(git(h.origin, "show", "main:feature.txt"), "spaces")
        self.assertIn("It goes back to an agent", h.notices())
        self.assertNotIn("The run stops here", h.notices())

    def test_a_message_that_it_does_not_accept(self) -> None:
        h = self.harness("spaces\n", fix="Suggested commit: feat(bay): the lamp", hook='grep -q "(bay)" "$1" || { echo "say where"; exit 1; }', name="commit-msg")
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        self.assertEqual(git(h.repo, "log", "-1", "--format=%s"), "feat(bay): the lamp")

    def test_after_two_tries_somebody_has_to_look(self) -> None:
        h = self.harness("TABS\n")
        h.run()
        self.assertEqual(h.calls, [("codex", "implement")] * 3)
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("git commit failed: lint: no TABS in line 1", h.notices())
        self.assertEqual((h.repo / "feature.txt").read_text(encoding="utf-8"), "TABS\n")

    def test_what_git_itself_refuses_is_nothing_for_an_agent(self) -> None:
        h = self.harness("spaces\n")
        (h.repo / ".git" / "index.lock").touch()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement")])
        self.assertTrue(h.ov.loop_failed)


@unittest.skipUnless(os.name == "posix", "shell hooks")
class TestStories(StoryCase):
    def test_the_others_go_on_and_the_hooks_see_all_of_it_later(self) -> None:
        self.book.choose(deliver="pr", merge="overseer")
        self.plans = [a_plan(PIER, BELL)]
        install_hook(self.h.repo, "pre-commit", LINT)
        texts, turn = ["TABS\n"] * 6 + ["spaces\n"], self.turn
        told: List[str] = []

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            done = turn(h, provider, role, prompt, out)
            if not role.startswith("implement") or (title_in(prompt) if "nothing beyond it" in prompt else "") != PIER:
                return done
            told.append(prompt)
            (h.repo / "pier.txt").write_text(texts.pop(0), encoding="utf-8")
            return reply(provider, role, out, "Suggested commit: feat: the pier\nOVERSEER_NEXT: DONE\n")

        self.h.new_overseer(writes)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"} and self.phase() == "waiting", 90.0), self.h.notices())
        story = self.book.read()["stories"][0]
        self.assertIn("no TABS in line 1", story["why"])
        self.assertTrue(story["aside"])
        self.assertEqual(git(self.h.repo, "show", f"{story['branch']}:pier.txt"), "TABS")
        self.assertEqual((git(self.h.repo, "branch", "--show-current"), git(self.h.repo, "status", "--porcelain")), ("main", ""))
        self.book.reply(story["id"], "Use spaces")
        self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 90.0), self.h.notices())
        self.assertEqual((git(self.h.origin, "show", "main:pier.txt"), self.book.read()["stories"][0]["aside"]), ("spaces", ""))
        self.assertNotIn(PIER, git(self.h.origin, "log", "--format=%s", self.github.merged_heads[-1]).splitlines())  # what was saved past the hooks


@unittest.skipUnless(os.name == "posix", "shell hooks")
class TestTwoAtATime(HandCase):
    def test_one_that_is_refused_does_not_take_the_others_with_it(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        install_hook(self.h.repo, "pre-commit", LINT)
        turn = self.builds

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            done = turn(h, provider, role, prompt, out)
            if role.startswith("implement") and "nothing beyond it" in prompt and title_in(prompt) == PIER:
                (h.repo / "pier.txt").write_text("TABS\n", encoding="utf-8")
            return done

        self.builds = writes
        self.checks()
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done", LAMP: "done"}, 90.0), self.h.notices())
        for root in hands.hand_roots(self.h.repo).values():
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_a_worktree_with_work_in_it_is_not_given_out(self) -> None:
        self.plans = [a_plan(PIER)]
        self.go(always=True)
        [first, *_] = hands.hand_roots(self.h.repo).items()
        ours = hands.Hands(self.h.repo, self.h.ov._git_bytes)
        self.assertEqual(ours.free(), first[0])
        (first[1] / "left.txt").write_text("x", encoding="utf-8")
        self.assertNotEqual(ours.free(), first[0])
