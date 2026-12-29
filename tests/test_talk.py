"""A message of the user that the agent reads in the middle of its turn: how it gets there, and what becomes of it."""

from __future__ import annotations

import json
import pathlib
import tempfile
import threading
import time
import unittest
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

from overseer.activity import TurnLog
from overseer.events import Hooks
from overseer.live import QueuedPrompt
from overseer.messages import Messages, meanwhile, replies_apart
from overseer.orchestrator import TurnOutcome
from overseer.providers import ClaudeAdapter, CodexAdapter, ProviderAdapter, ProviderResult
from overseer.session import build_review_request
from overseer.ui import parse_live_activity

from .helpers import ScriptedClis
from .live_agents import heard_by, install


class LiveCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.box = ScriptedClis(self.root)
        self.box.env.pop("OVERSEER_LIVE_MESSAGES")


class TestTheWayToTheAgent(LiveCase):
    def turn(self, kind: type, *plan: str, says: Tuple[str, ...] = (), role: str = "implement", **env: str) -> ProviderResult:
        self.said: List[Tuple[Any, ...]] = []
        waiting = [(f"m{n}", text) for n, text in enumerate(says, 1)]

        def ask() -> List[Tuple[str, str]]:
            return [waiting.pop(0)] if waiting else []

        install(self.box.bin, kind.name, *plan)  # type: ignore[attr-defined]
        adapter: ProviderAdapter = kind(self.box.repo, {**self.box.env, **env})
        adapter.binary = str(self.box.bin / adapter.name)
        adapter.hooks = Hooks(said=ask, heard=lambda one: self.said.append(("heard", one)), refused=lambda one: self.said.append(("refused", one)), replied=lambda *what: self.said.append(what))
        prompt = self.root / "prompt.md"
        prompt.write_text("the task", encoding="utf-8")
        self.out = self.root / "runs" / f"turn-1-{adapter.name}-out.md"
        return adapter.run(role, prompt, self.out, timeout=20)

    def shown(self, provider: str) -> List[Dict[str, Any]]:
        log = TurnLog(pathlib.Path(f"{self.out}.log"), provider)
        log.refresh()
        return log.entries

    def test_both_read_it_between_two_steps_and_go_on(self) -> None:
        for kind in (ClaudeAdapter, CodexAdapter):
            with self.subTest(agent=kind.name):
                done = self.turn(kind, "say I begin.", "run make bells", "hear", "say Two rings then.\\nOVERSEER_REPLY: 1 | Two rings, not three.", "run make test", "answer It rings.\\nOVERSEER_NEXT: DONE", says=("Two rings, please",))
                self.assertEqual((done.status, done.exit_code), ("DONE", 0), done.reason)
                self.assertEqual(self.said, [("heard", "m1"), ("reply", 1, "Two rings, not three.")])
                self.assertEqual(self.out.read_text(encoding="utf-8").strip(), "It rings.\nOVERSEER_NEXT: DONE")
                self.assertEqual(heard_by(self.box.bin, kind.name)[-1], "Two rings, please")
                entries = self.shown(kind.name)
                self.assertEqual([(e["kind"], e["label"]) for e in entries], [("say", "I begin."), (entries[1]["kind"], entries[1]["label"]), ("you", ""), ("say", "Two rings then."), ("reply", "Two rings, not three."), (entries[5]["kind"], entries[5]["label"])])
                self.assertEqual((entries[2]["id"], entries[1]["command"], entries[1]["ok"], entries[5]["command"]), ("m1", "make bells", True, "make test"))
                told = parse_live_activity(kind.name, pathlib.Path(f"{self.out}.log").read_text(encoding="utf-8"), {})
                self.assertEqual([kind_ for kind_, _ in told], ["thought", "tool", "thought", "tool"])

    def test_what_codex_is_asked(self) -> None:
        self.turn(CodexAdapter, "answer ok", role="review")
        thread, turn = heard_by(self.box.bin, "codex")
        self.assertEqual(thread, {"cwd": str(self.box.repo), "approvalPolicy": "never", "sandbox": "read-only", **({"model": thread["model"]} if "model" in thread else {})})  # type: ignore[index,operator]
        self.assertEqual((turn["input"], bool(turn["effort"])), ([{"type": "text", "text": "the task"}], True))  # type: ignore[index]
        self.turn(CodexAdapter, "answer ok", OVERSEER_CODEX_SANDBOX="danger-full-access", OVERSEER_CODEX_EFFORT="low")
        thread, turn = heard_by(self.box.bin, "codex")[-2:]
        self.assertEqual((thread["sandbox"], turn["effort"]), ("danger-full-access", "low"))  # type: ignore[index]

    def test_a_codex_whose_app_server_does_not_work_runs_as_before(self) -> None:
        (self.box.bin / "codex.old").write_text("", encoding="utf-8")
        done = self.turn(CodexAdapter, "answer never")
        self.assertEqual((done.status, self.out.read_text(encoding="utf-8")), ("DONE", "by exec\nOVERSEER_NEXT: DONE\n"))
        calls = [json.loads(line) for line in (self.box.bin / "codex.calls").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([call[0] for call in calls], ["app-server", "exec"])

    def test_it_can_be_turned_off(self) -> None:
        done = self.turn(CodexAdapter, "answer never", OVERSEER_LIVE_MESSAGES="off")
        self.assertEqual(self.out.read_text(encoding="utf-8"), "by exec\nOVERSEER_NEXT: DONE\n", done)

    def test_a_limit_is_known_as_one(self) -> None:
        for kind, says in ((ClaudeAdapter, "Claude AI usage limit reached|1893456000"), (CodexAdapter, "You've hit your usage limit. Try again in 2 hours 5 minutes.")):
            with self.subTest(agent=kind.name):
                self.assertEqual(self.turn(kind, "say I begin.", f"fail {says}").status, "RATE_LIMIT")

    def test_one_that_codex_does_not_take_is_told(self) -> None:
        self.turn(CodexAdapter, "deaf", "answer ok", says=("Two rings, please",))
        self.assertEqual(self.said, [("refused", "m1")])

    def test_the_files_that_codex_edits_are_shown(self) -> None:
        self.turn(CodexAdapter, "edit src/bell.js", "answer ok")
        (entry,) = self.shown("codex")
        self.assertEqual((entry["kind"], entry["label"], entry["path"], entry["ok"]), ("edit", "Editing bell.js", "src/bell.js", True))

    def test_what_codex_does_on_the_web_has_its_name_once_codex_tells_it(self) -> None:
        self.turn(CodexAdapter, "look how a bell rings", "open https://example.com/bells", "look", "answer ok")
        self.assertEqual(
            [(entry["kind"], entry["label"], entry.get("query"), entry["ok"]) for entry in self.shown("codex")],
            [
                ("web", "Searching web: how a bell rings", "how a bell rings", True),
                ("web", "Reading https://example.com/bells", "https://example.com/bells", True),
                ("web", "Searching the web", None, True),
            ],
        )
        log = pathlib.Path(f"{self.out}.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("▸ Searching the web\n"), 3)


class TestTheRun(LiveCase):
    def setUp(self) -> None:
        super().setUp()
        home = mock.patch.dict("os.environ", {"HOME": str(self.box.home)})
        home.start()
        self.addCleanup(home.stop)

    def ask(self, *plan: str, says: Tuple[Tuple[str, Dict[str, str]], ...] = (), then: Optional[Callable[[], None]] = None, provider: str = "claude", role: str = "implement", **more: Any) -> TurnOutcome:
        """One turn. The user says these as soon as the agent has begun."""
        install(self.box.bin, provider, *plan)
        self.overseer = self.box.overseer()
        self.messages = Messages(self.box.repo)
        asked = {"role": role, "forced_provider": provider, **more}
        prompt = asked.pop("prompt", "Build the bell")

        def speak() -> None:
            until = time.monotonic() + 15
            while time.monotonic() < until and not heard_by(self.box.bin, provider):
                time.sleep(0.02)
            for text, to in says:
                self.overseer.enqueue_prompt(text, **to)
            if then:
                then()

        speaker = threading.Thread(target=speak)
        speaker.start()
        try:
            return self.overseer.ask(prompt, **asked)
        finally:
            speaker.join()

    def kept(self) -> List[Tuple[str, str, str]]:
        return [(m["text"], m["state"], m["reply"] or m["why"]) for m in self.overseer.messages.all()]

    def test_the_message_is_part_of_the_task(self) -> None:
        done = self.ask("hear", "say OVERSEER_REPLY: 1 | Two then.", "answer It rings.\\nOVERSEER_NEXT: DONE", says=(("Two rings, please", {"to": "claude"}),), autonomous_step=1)
        self.assertEqual((done.status, done.steers), ("DONE", ["- Two rings, please"]))
        self.assertEqual(self.kept(), [("Two rings, please", "answered", "Two then.")])
        self.assertIn("Claude reads your message now", self.box.out.getvalue())
        self.assertEqual(self.box.out.getvalue().count("Claude answered you: Two then."), 1)
        self.assertIn("Two rings, please", [t.content for t in self.overseer.session.recent_turns()])
        asked = build_review_request(task="Three rings", target="it", task_done=True, said=done.steers)
        self.assertIn("> - Two rings, please", asked)

    def test_a_turn_that_only_reads_passes_a_change_on(self) -> None:
        done = self.ask("hear", "say OVERSEER_LATER: 1 | I only read now, so the next step builds it.", "answer Fine.\\nOVERSEER_REVIEW: APPROVED", role="review", gate_turn="review", says=(("For whoever builds", {}), ("Two rings, please", {"to": "claude"})))
        self.assertEqual((done.status, done.steers), ("DONE", []))
        self.assertEqual(self.kept(), [("For whoever builds", "waits", ""), ("Two rings, please", "waits", "I only read now, so the next step builds it.")])
        self.assertIn("OVERSEER_LATER", str(heard_by(self.box.bin, "claude")[-1]))

    def test_one_that_it_does_not_read_waits_for_the_next_step(self) -> None:
        self.ask("deaf", "answer Done.\\nOVERSEER_NEXT: DONE", says=(("Two rings, please", {"to": "claude"}),), autonomous_step=1)
        self.assertEqual(self.kept(), [("Two rings, please", "waits", "")])

    def test_the_user_can_interrupt_an_agent_that_has_it_and_does_not_come_to_read_it(self) -> None:
        def interrupt() -> None:
            until = time.monotonic() + 15
            while time.monotonic() < until and self.messages.all()[0]["state"] != "handed":
                time.sleep(0.02)
            install(self.box.bin, "claude", "answer It rings.\\nOVERSEER_REPLY: Two rings.\\nOVERSEER_NEXT: DONE")
            self.overseer._serve_panel({"kind": "steer", "text": "", "about": self.messages.all()[0]["id"]})

        done = self.ask("deaf", "hear", "answer never", says=(("Two rings, please", {"to": "claude"}),), then=interrupt, autonomous_step=1)
        self.assertEqual((done.status, self.kept()), ("DONE", [("Two rings, please", "answered", "Two rings.")]))
        self.assertIn("Two rings, please", str(heard_by(self.box.bin, "claude")[-1]))

    def test_those_for_another_agent_or_role_wait(self) -> None:
        self.ask("hear", "answer Done.\\nOVERSEER_REPLY: 1 | Yes.\\nOVERSEER_NEXT: DONE", autonomous_step=1, says=(("For Codex", {"to": "codex"}), ("Review it", {"to": "claude", "role": "review"}), ("Two rings, please", {})))
        self.assertEqual(self.kept(), [("For Codex", "waits", ""), ("Review it", "waits", ""), ("Two rings, please", "answered", "Yes.")])

    def test_the_number_tells_which_one_is_answered(self) -> None:
        first = Messages(self.box.repo).add("Is it loud?", to="claude")
        done = self.ask("hear", "answer It is there.\\nOVERSEER_REPLY: 2 | Two rings.\\nOVERSEER_REPLY: 1 | Not at night.\\nOVERSEER_NEXT: DONE", prompt=first, given=[first], autonomous_step=1, says=(("Two rings, please", {"to": "claude"}),))
        self.assertEqual(done.status, "DONE")
        self.assertEqual(self.kept(), [("Is it loud?", "answered", "Not at night."), ("Two rings, please", "answered", "Two rings.")])

    def test_the_agent_after_one_at_its_limit_knows_it_too(self) -> None:
        install(self.box.bin, "codex", "answer It rings.\\nOVERSEER_REPLY: 1 | Two rings now.\\nOVERSEER_NEXT: DONE")
        done = self.ask("hear", "say On it.", "fail Claude AI usage limit reached|1893456000", says=(("Two rings, please", {"to": "claude"}),), autonomous_step=1)
        self.assertEqual((done.provider, done.status), ("codex", "DONE"), done.pause_reason)
        self.assertIn("Two rings, please", heard_by(self.box.bin, "codex")[-1]["input"][0]["text"])  # type: ignore[index]
        self.assertEqual(self.kept(), [("Two rings, please", "answered", "Two rings now.")])


class TestWhatAnAgentAnswers(unittest.TestCase):
    def test_the_lines_for_the_user_are_apart(self) -> None:
        rest, found = replies_apart("On it.\n- `OVERSEER_REPLY: 2 | Yes | and no`\nMore.\n**OVERSEER_LATER:** 1 | Next step.\nOVERSEER_REPLY: <answer>")
        self.assertEqual(found, [("reply", 2, "Yes | and no"), ("later", 1, "Next step.")])
        self.assertEqual(rest.split(), ["On", "it.", "More."])

    def test_only_a_turn_that_reads_can_pass_it_on(self) -> None:
        prompt = QueuedPrompt.of("Two rings, please")
        self.assertNotIn("OVERSEER_LATER", meanwhile(prompt, 1, reads_only=False))
        self.assertIn("OVERSEER_LATER: 3 |", meanwhile(prompt, 3, reads_only=True))


if __name__ == "__main__":
    unittest.main()
