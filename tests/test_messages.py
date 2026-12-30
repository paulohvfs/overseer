"""What the user tells the agents while they work: it waits, somebody gets it, and it has an answer. None is lost."""

from __future__ import annotations

import os
import pathlib
import unittest
from typing import Any, List
from unittest import mock

from overseer import messages
from overseer.messages import MessageGone, Messages, as_instruction, replies_in
from tests.helpers import REVIEW_ROLES, approve, result
from tests.test_live import StateCase
from tests.test_live_commands import LiveCase


class TestTheList(StateCase):
    def test_each_agent_gets_its_own_and_in_order(self) -> None:
        kept = Messages(self.repo)
        for text, to, role in (("a", "codex", ""), ("b", "codex", ""), ("c", "claude", ""), ("d", "codex", "review")):
            kept.add(text, to=to, role=role)
        kept.add("now", to="codex", first=True)
        self.assertEqual([(*map(str, kept.take(alike=True)),) for _ in range(4)], [("now", "a", "b"), ("c",), ("d",), ()])
        self.assertEqual([m["state"] for m in kept.all()], ["taken"] * 5)

    def test_one_for_a_story_that_goes_on_elsewhere_is_left_to_the_next_step_there(self) -> None:
        here, there, others = Messages(self.repo), Messages(self.repo), [2]
        here.elsewhere = lambda: others
        here.add("for the bell", to="codex", story=2)
        here.add("for anybody")
        self.assertEqual(([*map(str, here.waiting_here())], len(here.waiting())), (["for anybody"], 2))
        self.assertEqual([[*map(str, one.take(alike=True))] for one in (here, here, there)], [["for anybody"], [], ["for the bell"]])
        here.add("late", to="codex", story=2)
        others.clear()  # nobody is at that story any more
        self.assertEqual([*map(str, here.take(alike=True))], ["late"])

    def test_it_can_be_changed_until_somebody_has_it(self) -> None:
        kept, panel = Messages(self.repo), Messages(self.repo)  # two programs, one file
        first, second = kept.add("a"), kept.add("b")
        panel.edit(first.id, "A")
        panel.remove(second.id)
        self.assertEqual([*map(str, kept.take(alike=True))], ["A"])
        for change in (lambda: panel.edit(first.id, "x"), lambda: panel.remove(first.id), lambda: panel.edit(second.id, "x")):
            self.assertRaises(MessageGone, change)
        panel.edit(first.id, "x", running=False)  # the run that had it is gone

    def test_the_next_run_gets_what_the_last_one_had_when_it_died(self) -> None:
        kept = Messages(self.repo)
        mine, other = kept.add("mine"), kept.add("other")
        kept.take(alike=True)
        Messages(self.repo).run_begins([mine.id])
        self.assertEqual({m["id"]: m["state"] for m in kept.all()}, {mine.id: "taken", other.id: "waits"})

    def test_old_ones_go_and_those_that_wait_stay(self) -> None:
        kept = Messages(self.repo)
        waits = kept.add("waits")
        done = [kept.add(str(n)).id for n in range(messages.MAX_KEPT + 3)]
        for one in done:
            kept.answered(one, "ok")
        self.assertEqual([m["id"] for m in kept.all()], [waits.id, *done[3:]])

    def test_without_a_home_they_last_as_long_as_the_program(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "", "HOME": "/nonexistent"}):
            kept = Messages(self.repo)
            kept.add("a")
            self.assertEqual(([*map(str, kept.waiting())], Messages(self.repo).all()), (["a"], []))

    def test_a_broken_file_is_an_empty_list(self) -> None:
        kept = Messages(self.repo)
        kept.add("a")
        path = self.inbox.parent / messages.MESSAGES_NAME
        for text in ("{", "[]", '{"messages": [1, {"id": "x"}, {"id": 3, "text": "a"}]}'):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(Messages(self.repo).all(), [])

    def test_answers(self) -> None:
        for text, found in (
            ("Done.\nOVERSEER_REPLY: It is blue.\nOVERSEER_NEXT: DONE", {0: "It is blue."}),
            ("**OVERSEER_REPLY:** It is `blue`.", {0: "It is `blue`."}),
            ("- `OVERSEER_REPLY: 2 | No.`\nOVERSEER_REPLY: 1 | Yes.", {2: "No.", 1: "Yes."}),
            ("OVERSEER_REPLY: a\nOVERSEER_REPLY: b", {0: "a\n\nb"}),
            ("end with `OVERSEER_REPLY: x`", {}),
            ("OVERSEER_REPLY: <answer>", {}),
        ):
            self.assertEqual(replies_in(text), found, text)
        self.assertIn("1. a\n2. b", as_instruction(["a", "b"]))


class TestInARun(LiveCase):
    def say(self, *replies: str, then: Any = None) -> Any:
        """A loop whose n-th turn answers the n-th of these, after `then(ov, n)`."""
        def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Any) -> Any:
            n = len(h.calls)
            status = then(h.ov, n) if then else None
            if status:
                return result("codex", role, out, status, 1)
            out.write_text(replies[min(n, len(replies)) - 1], encoding="utf-8")
            return result("codex", role, out)

        h = self.harness(impl=impl, review=lambda role, *turn: (approve if role in REVIEW_ROLES else impl)(role, *turn))
        return h

    def told(self, h: Any) -> List[Any]:
        return [(m["text"], m["state"], m["reply"]) for m in h.ov.messages.all()]

    def test_it_is_answered_and_the_next_turns_do_not_answer_it_again(self) -> None:
        h = self.say("OVERSEER_REPLY: 1 | It is blue.\nOVERSEER_REPLY: 2 | At midnight.\nOVERSEER_NEXT: CONTINUE", "OVERSEER_NEXT: DONE")
        h.ov.enqueue_prompt("Paint it")
        h.ov.enqueue_prompt("When does it ring?")
        h.ov.run_autonomous_loop("Build", max_steps=2, draw_header=False)
        self.assertEqual(self.told(h), [("Paint it", "answered", "It is blue."), ("When does it ring?", "answered", "At midnight.")])
        self.assertEqual([t["provider"] for t in h.ov.messages.all()[0]["turns"]], ["codex"])
        self.assertIn("Codex answered you: It is blue. At midnight.", h.out.getvalue())
        self.assertIn("OVERSEER_REPLY", h.prompts[0][2])
        self.assertIn("Paint it", h.prompts[-1][2])
        self.assertNotIn("OVERSEER_REPLY: <", h.prompts[-1][2])

    def test_a_step_that_fails_does_not_lose_it(self) -> None:
        h = self.say("OVERSEER_REPLY: Done.\nOVERSEER_NEXT: DONE", then=lambda _ov, n: "CRASH" if n == 1 else None)
        h.ov.enqueue_prompt("Paint it")
        h.ov.run_autonomous_loop("Build", max_steps=2, draw_header=False)
        self.assertEqual(self.told(h), [("Paint it", "answered", "Done.")])
        self.assertIn("Paint it", h.prompts[1][2])

    def test_what_stop_ends_is_kept_as_not_done(self) -> None:
        def stop(ov: Any, _n: int) -> str:
            ov.enqueue_prompt("And the ferry")
            ov.handle_live_line("/stop")
            return "STEERED"

        h = self.say("", then=stop)
        h.ov.enqueue_prompt("Paint it")
        h.ov.run_autonomous_loop("Build", max_steps=2, draw_header=False)
        self.assertEqual([(m["text"], m["state"], m["why"]) for m in h.ov.messages.all()], [("Paint it", "dropped", "it was stopped before an answer"), ("And the ferry", "dropped", "the run was stopped")])

    def test_the_queue_in_the_terminal(self) -> None:
        h = self.chat(lambda ov, n: None)
        for text in ("one", "two", "three"):
            h.ov.enqueue_prompt(text)
        for line in ("/queue edit 2 the second", "/queue remove 1", "/queue remove 9", "/queue edit 1", "/queue"):
            h.ov.handle_live_line(line)
        self.assertEqual([*map(str, h.ov.messages.waiting())], ["the second", "three"])
        said = h.out.getvalue()
        for text in ("Taken out of the queue: one", "There is no number 9 in the queue", "Usage: /queue", "  1  the second"):
            self.assertIn(text, said)
        h.ov.handle_live_line("/queue clear")
        self.assertEqual(h.ov.messages.all(), [])


if __name__ == "__main__":
    unittest.main()
