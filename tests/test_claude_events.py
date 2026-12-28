"""Claude Code prints what it does as events: they are shown while it works, and the answer is taken from them."""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from typing import Dict, List, Optional, Tuple
from unittest import mock

from overseer.providers import ClaudeAdapter, EventStream, ProviderResult
from overseer.ui import parse_live_activity
from tests.helpers import NOW, ScriptedClis, write_claude_quota

SESSION = "0a1b2c3d-1111-4222-8333-444455556666"


def said(text: str, *, kind: str = "text", parent: Optional[str] = None) -> Dict[str, object]:
    return {"type": "assistant", "parent_tool_use_id": parent, "message": {"content": [{"type": kind, kind: text}]}}


def used(name: str, parent: Optional[str] = None, **arguments: object) -> Dict[str, object]:
    block = {"type": "tool_use", "id": "toolu_1", "name": name, "input": arguments}
    return {"type": "assistant", "parent_tool_use_id": parent, "message": {"content": [block]}}


def result(text: Optional[str], **more: object) -> Dict[str, object]:
    found = {"type": "result", "subtype": "success", "is_error": False, "session_id": SESSION, **more}
    return found if text is None else {**found, "result": text}


INIT = {"type": "system", "subtype": "init", "session_id": SESSION, "tools": ["Bash"]}


def lines(*events: Dict[str, object]) -> str:
    return "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)


class EventsCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name)
        self.box = ScriptedClis(self.root)
        self.out = self.root / "runs" / "turn-1-claude-out.md"

    def run_cli(self, stdout: str, **behavior: object) -> ProviderResult:
        self.box.install("claude", stdout=stdout, **behavior)
        prompt = self.root / "prompt.md"
        prompt.write_text("the task", encoding="utf-8")
        return ClaudeAdapter(self.box.repo, self.box.env).run("implement", prompt, self.out, timeout=20)

    def log(self) -> str:
        return pathlib.Path(f"{self.out}.log").read_text(encoding="utf-8")

    def shown(self) -> List[tuple[str, str]]:
        return parse_live_activity("claude", self.log(), {})


class TestClaudeEvents(EventsCase):
    def test_it_is_asked_for_events(self) -> None:
        self.run_cli(lines(result("ok")))
        argv = self.box.argv_of("claude")[0]
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertIn("--verbose", argv)

    def test_what_it_does_is_shown_and_the_answer_is_not_shown_twice(self) -> None:
        outcome = self.run_cli(lines(
            INIT, said("", kind="thinking"), said("I look at\nthe code first."), used("Read", file_path="/repo/src/app.py"),
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * 5000}]}},
            used("Bash", command="python3 -m pytest -q", description="Run the tests"), used("Bash", command="git diff --stat"),
            said("Done: the código works.\n\nSTATUS: DONE"), result("Done: the código works.\n\nSTATUS: DONE"),
        ))
        self.assertEqual((outcome.status, outcome.session_id), ("DONE", SESSION))
        self.assertEqual(self.out.read_text(encoding="utf-8"), "Done: the código works.\n\nSTATUS: DONE")
        self.assertEqual(self.shown(), [
            ("thought", "I look at the code first."), ("tool", "Reading app.py"), ("tool", "Run the tests"), ("tool", "Reading the changes"),
        ])
        self.assertNotIn("xxxx", self.log())

    def test_what_each_tool_is_called(self) -> None:
        self.run_cli(lines(
            used("Edit", file_path="/r/a.py"), used("Write", file_path="/r/b.py", content="x"), used("Grep", pattern="def  main"),
            used("Glob", pattern="*.py"), used("WebSearch", query="git"), used("Agent", description="Look around", prompt="p"),
            used("Read", parent="toolu_9", file_path="/r/c.py"), said("of the agent of the agent", parent="toolu_9"),
            used("Skill", skill=3), used("mcp__server__do_it"), used("Read"), result("ok"),
        ))
        self.assertEqual([text for _, text in self.shown()], [
            "Editing a.py", "Writing b.py", "Searching def main", "Searching *.py", "Searching web: git", "Agent: Look around",
            "Reading c.py", "Running Skill", "Running server do_it", "Running Read",
        ])

    def test_every_result_is_part_of_the_answer(self) -> None:
        """As in the text format: something that it left running may end after the first."""
        self.run_cli(lines(said("first"), result("first"), used("Read", file_path="/r/a.py"), said("second"), result("second"), result("")))
        self.assertEqual(self.out.read_text(encoding="utf-8"), "first\n\nsecond")
        self.assertEqual(self.shown(), [("tool", "Reading a.py")])

    def test_its_turn_is_over_until_something_that_it_left_running_ends(self) -> None:
        reader = EventStream(io.StringIO(), self.out)
        over = []
        for event in (INIT, said("first"), result("first"), INIT, said("second"), result("second")):
            reader.notes_of(json.dumps(event))
            over.append(reader.is_over())
        self.assertEqual(over, [False, False, True, True, False, True])

    def test_a_cli_that_prints_no_events_still_answers(self) -> None:
        text = 'The answer.\n{"a": 1}\n[1]\n\nSTATUS: DONE\n'
        self.assertEqual(self.run_cli(text).status, "DONE")
        self.assertEqual(self.out.read_text(encoding="utf-8"), text)

    def test_errors_are_told_as_before(self) -> None:
        limit = "You've hit your session limit · resets 3:45pm"
        for name, stdout, code, status in (
            ("limit", lines(INIT, said(limit), result(limit, is_error=True)), 1, "RATE_LIMIT"),
            ("limit, exit 0", lines(INIT, said(limit), result(limit, is_error=True)), 0, "RATE_LIMIT"),
            ("login", lines(result("Not logged in · Please run /login", is_error=True)), 1, "AUTH_ERROR"),
            ("no answer", lines(INIT, said("I begin"), result(None, subtype="error_during_execution", errors=["it broke"])), 1, "CRASH"),
            ("errors of a limit", lines(result(None, subtype="error_during_execution", errors=["429 Too many requests"])), 1, "RATE_LIMIT"),
            ("cut short", lines(INIT, said("I begin")) + '{"type":"assis', 1, "CRASH"),
            ("what it did is no error", lines(used("Bash", command="x", description="Error: 429 too many requests")), 1, "CRASH"),
            ("what it said is no error", lines(said("rate limit exceeded")), 1, "CRASH"),
        ):
            with self.subTest(name):
                self.assertEqual(self.run_cli(stdout, exit=code).status, status)
        self.run_cli(lines(result(None, subtype="error_during_execution", errors=["it broke"])), exit=1)
        self.assertIn("error: it broke", self.log())

    def test_half_a_character_ends_no_turn(self) -> None:
        """What JavaScript writes for a text that was cut in the middle of an emoji."""
        events = (said("a remark \ud83d"), used("Bash", command="x", description="a command \ud83d"), result("The answer \ud83d\n\nSTATUS: DONE"))
        outcome = self.run_cli("".join(json.dumps(event) + "\n" for event in events))
        self.assertEqual((outcome.status, outcome.out_path.read_text(encoding="utf-8")), ("DONE", "The answer ?\n\nSTATUS: DONE"))
        self.assertEqual(self.shown()[:2], [("thought", "a remark ?"), ("tool", "a command ?")])

    def test_a_retry_is_shown(self) -> None:
        self.run_cli(lines({"type": "system", "subtype": "api_retry", "attempt": 2, "max_retries": 10}, result("ok")))
        self.assertEqual(self.shown(), [("tool", "The API did not answer: trying again (2 of 10)")])

    def test_lines_of_another_shape_do_no_harm(self) -> None:
        odd = [{"type": "assistant"}, {"type": "assistant", "message": {"content": "text"}}, {"type": "assistant", "message": {"content": [1, {}]}},
               {"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}, {"type": "system"}, {"type": "new"}, {"type": "result", "errors": "x"}]
        outcome = self.run_cli(lines(*odd, result("ok")) + "a message of the CLI\n", stderr="and one on stderr\n")
        self.assertEqual((outcome.status, self.out.read_text(encoding="utf-8")), ("DONE", "ok"))
        self.assertEqual(self.shown(), [("tool", "Running a tool")])
        for text in ("a message of the CLI", "and one on stderr"):
            self.assertIn(text, self.log())


class TestEventStream(unittest.TestCase):
    """The stream by itself, with what an agent seldom prints."""

    def _read(self, *printed: bytes, under: str = "") -> Tuple[str, str]:
        """The answer and the log. `under` is what the log would have to be inside of."""
        with tempfile.TemporaryDirectory() as td:
            pathlib.Path(td, "file").touch()
            log = pathlib.Path(td, under, "log")
            stream = EventStream(io.TextIOWrapper(io.BytesIO(b"\n".join(printed)), encoding="utf-8"), log)
            stream.read(last=True)
            return stream.answer(), log.read_text(encoding="utf-8") if log.is_file() else ""

    def _events(self, *events: Dict[str, object], under: str = "") -> Tuple[str, str]:
        return self._read(lines(*events).encode(), under=under)

    def test_what_is_no_text_or_no_event_is_no_error(self) -> None:
        self.assertEqual(self._read(b'{"type": "result", "result": "ok \xff"}')[0], "ok \ufffd")
        deep = "[" * 200_000
        self.assertEqual(self._read(deep.encode())[0], deep)

    def test_a_log_that_cannot_be_written_does_not_stop_the_agent(self) -> None:
        self.assertEqual(self._events(used("Read", file_path="a.py"), result("ok"), under="file"), ("ok", ""))

    def test_each_remark_and_thought_is_kept(self) -> None:
        self.assertEqual(self._events(said("I think", kind="thinking"), said("last words")), ("", "◦ I think\n◦ last words\n"))
        self.assertEqual(self._events(said("I also did X"), result("Done")), ("Done", "◦ I also did X\n"))

    def test_a_long_command_is_cut_and_the_session_told_once(self) -> None:
        log = self._events(INIT, INIT, used("Bash", command="x" * 3000), result("ok"))[1]
        shown = [line for line in log.splitlines() if not line.startswith("· ")]
        self.assertEqual(shown, [f"session id: {SESSION}", f"▸ $ {'x' * 2000}"])


class TestWhileItWorks(EventsCase):
    """The events come one by one, and in pieces."""

    def test_it_is_shown_before_the_turn_ends(self) -> None:
        first = lines(used("Read", file_path="/r/ação.py")).encode()
        middle = first.index("ç".encode()) + 1  # inside a character
        code = (
            "import sys, time, pathlib\n"
            f"for part in ({first[:middle]!r}, {first[middle:]!r}):\n"
            "    sys.stdout.buffer.write(part); sys.stdout.flush(); time.sleep(0.4)\n"
            f"while not pathlib.Path({str(self.root / 'go')!r}).exists(): time.sleep(0.05)\n"
            "sys.stderr.write('a warning of the CLI that is long enough\\n'); sys.stderr.flush()\n"
            f"sys.stdout.buffer.write({lines(result('ok')).encode()!r})\n"
        )

        class Adapter(ClaudeAdapter):
            def build_command(self, *_args: object, **_more: object) -> List[str]:
                return [sys.executable, "-c", code]

        prompt = self.root / "prompt.md"
        prompt.write_text("the task", encoding="utf-8")
        found: List[ProviderResult] = []
        turn = threading.Thread(target=lambda: found.append(Adapter(self.box.repo, self.box.env).run("implement", prompt, self.out, timeout=20)))
        turn.start()
        log, until = pathlib.Path(f"{self.out}.log"), time.monotonic() + 15
        try:
            while time.monotonic() < until and not (log.exists() and "Reading" in log.read_text(encoding="utf-8")):
                time.sleep(0.05)
            self.assertEqual((self.shown(), found), ([("tool", "Reading ação.py")], []))
        finally:
            (self.root / "go").touch()
            turn.join()
        self.assertEqual((found[0].status, self.out.read_text(encoding="utf-8")), ("DONE", "ok"))
        for line in ("▸ Reading ação.py\n", "a warning of the CLI that is long enough\n"):
            self.assertIn(line, self.log())

    def test_on_the_screen(self) -> None:
        self.box.install("claude", stdout=lines(INIT, used("Bash", command="x", description="Draw the map"), said("the answer"), result("the answer")))
        outcome = self.box.overseer().ask("hello", forced_provider="claude")
        self.assertEqual((outcome.provider, outcome.status, outcome.response_text.strip()), ("claude", "DONE", "the answer"))
        shown = self.box.out.getvalue()
        self.assertEqual((shown.count("Draw the map"), "tool_use" in shown), (1, False))


class TestUsage(EventsCase):
    """The usage.json of Claude is written by a status line, which a turn without a terminal does not have."""

    def setUp(self) -> None:
        super().setUp()
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)

    def after(self, windows: object) -> List[object]:
        """What Overseer reads after a turn in which the CLI said this."""
        self.box.install("claude", stdout=lines(INIT, {"type": "rate_limit_event", "rate_limit_info": windows}, result("ok")))
        overseer = self.box.overseer(run_verify=False)
        self.assertTrue(overseer.ask("the task", forced_provider="claude").ok)
        quota = overseer.quotas()["claude"]
        return [window and round(window.used_pct, 3) for window in (quota.five_hour, quota.weekly)] + [quota.stale]

    @staticmethod
    def window(used: object) -> Dict[str, object]:
        return {"utilization": used, "resetsAt": NOW + 3600, "status": "allowed"}

    def test_what_the_cli_said_goes_before_an_older_file(self) -> None:
        write_claude_quota(self.box.home, 30.0, 30.0)
        usage = self.box.home / ".claude" / "usage.json"
        old = json.loads(usage.read_text(encoding="utf-8"))
        usage.write_text(json.dumps({**old, "five_hour": None, "updated_at": NOW - 5000}), encoding="utf-8")
        self.assertEqual(self.after({"unifiedWindows": {"five_hour": self.window(0.22), "seven_day": self.window(0.07)}}), [22.0, 7.0, False])
        self.assertEqual(self.after({"unifiedWindows": {"five_hour": self.window(0.5)}}), [50.0, 7.0, False])
        for used, read in ((60.0, 60.0), (30.0, 50.0)):  # a newer file counts, but one window of time is not used less later
            newer = {**old, "five_hour": {"used_percentage": used, "resets_at": NOW + 3600}, "updated_at": NOW + 60}
            usage.write_text(json.dumps(newer), encoding="utf-8")
            self.assertEqual(self.after({}), [read, 30.0, False])

    def test_what_is_no_reading_changes_nothing(self) -> None:
        for windows in (None, 5, {}, {"unifiedWindows": 3}, {"unifiedWindows": {}}, {"unifiedWindows": {"five_hour": self.window("much"), "seven_day": 9}}):
            with self.subTest(windows=windows):
                self.assertEqual(self.after(windows), [30.0, 30.0, False])


if __name__ == "__main__":
    unittest.main()
