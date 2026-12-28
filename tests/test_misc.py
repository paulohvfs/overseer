"""The log of agy, session ids, `agent_files` per role, and the activity panel over an old log."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from typing import Dict

from overseer.providers import AntigravityAdapter, ClaudeAdapter

from tests.helpers import ScriptedClis


class TestAntigravityLogFile(unittest.TestCase):
    def test_stderr_does_not_overwrite_what_agy_logged(self) -> None:
        """The classification and the panel read both."""
        log_lines = [f"I1222 10:00:0{i} server.go:{10 + i}] log line {i} from agy --log-file" for i in range(4)]
        stderr_line = "error: something went wrong in the agy process"
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            box = ScriptedClis(root)
            box.install("agy", logfile_text="\n".join(log_lines) + "\n", stderr=stderr_line + "\n", stdout="the answer\n")
            prompt = root / "prompt.md"
            prompt.write_text("hi", encoding="utf-8")
            out = root / "runs" / "turn-1-antigravity-out.md"
            result = AntigravityAdapter(box.repo, box.env).run("chat", prompt, out, timeout=10)
            self.assertEqual(result.status, "DONE")

            argv = box.argv_of("agy")[0]
            texts: Dict[str, str] = {}
            candidates = [result.log_path]
            if "--log-file" in argv:
                candidates.append(pathlib.Path(argv[argv.index("--log-file") + 1]))
            for path in candidates:
                if path.is_file():
                    texts[str(path)] = path.read_text(encoding="utf-8", errors="ignore")
            everything = "\n".join(texts.values()).splitlines()
            self.assertIn(stderr_line, everything)
            missing = [line for line in log_lines if line not in everything]
            self.assertEqual(missing, [])


class TestProviderSessionId(unittest.TestCase):
    def test_code_in_the_answer_is_not_stored_as_the_provider_session_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            box = ScriptedClis(pathlib.Path(td))
            box.install("codex", o_text="I changed the handler: session_id = request.cookies['sid'] is now validated.\n")
            ov = box.overseer()
            outcome = ov.ask("Fix the handler", forced_provider="codex")
            self.assertEqual((outcome.provider, outcome.status), ("codex", "DONE"))
            session = json.loads((box.repo / ".overseer" / "session.json").read_text(encoding="utf-8"))
            stored = session.get("provider_session_ids", {})
            self.assertNotIn("request.cookies", json.dumps(stored))


class TestAgentFilesByRole(unittest.TestCase):
    AGENT_FILES = {"review": "agents/review.md", "implement": "agents/implement.md"}

    def _prompt_sent(self, role: str) -> str:
        """All that the fake CLI got for `role`: the arguments, stdin and the prompt files of the turn."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = pathlib.Path(td.name)
        box = ScriptedClis(root)
        (box.repo / "agents").mkdir()
        (box.repo / "agents" / "review.md").write_text("REVIEW-SPEC-MARKER: always end with a verdict line.\n", encoding="utf-8")
        (box.repo / "agents" / "implement.md").write_text("IMPLEMENT-SPEC-MARKER: run make test.\n", encoding="utf-8")
        prompt = root / "prompt.md"
        prompt.write_text("the task", encoding="utf-8")
        out = root / "runs" / "turn-1-claude-out.md"
        ClaudeAdapter(box.repo, box.env, agent_files=self.AGENT_FILES).run(role, prompt, out, timeout=10)
        call = box.calls("claude")[0]
        sent = [str(arg) for arg in call["argv"]] + [str(call["stdin"])]  # type: ignore[union-attr]
        for path in sorted(out.parent.iterdir()):
            if path.is_file() and path.suffix == ".md" and not path.name.endswith("-out.md"):
                sent.append(path.read_text(encoding="utf-8", errors="ignore"))
        return "\n".join(sent)

    def test_base_roles_get_their_spec(self) -> None:
        self.assertIn("REVIEW-SPEC-MARKER", self._prompt_sent("review"))
        self.assertIn("IMPLEMENT-SPEC-MARKER", self._prompt_sent("implement"))

    def test_the_prompt_says_which_of_the_two_counts(self) -> None:
        sent = self._prompt_sent("review")
        spec, told, task = (sent.index(text) for text in ("REVIEW-SPEC-MARKER", "What is above is all of `agents/review.md`", "\n\nthe task"))
        self.assertTrue(spec < told < task, sent)

    def test_roles_the_loop_derives_get_the_spec_of_their_base_role(self) -> None:
        """`re_review`, `final_review` and `implement_strong` are the roles that the loop uses by itself."""
        missing = []
        for role, marker in (
            ("re_review", "REVIEW-SPEC-MARKER"),
            ("final_review", "REVIEW-SPEC-MARKER"),
            ("implement_strong", "IMPLEMENT-SPEC-MARKER"),
        ):
            if marker not in self._prompt_sent(role):
                missing.append(role)
        self.assertEqual(missing, [])

    def test_role_aliases_get_the_spec_of_the_role_they_name(self) -> None:
        """`/role` takes `revisar` and `implementar`, and gives them the profile of the role they name."""
        missing = []
        for role, marker in (("revisar", "REVIEW-SPEC-MARKER"), ("implementar", "IMPLEMENT-SPEC-MARKER")):
            if marker not in self._prompt_sent(role):
                missing.append(role)
        self.assertEqual(missing, [])


class TestActivityPanelWithStaleLog(unittest.TestCase):
    def _ask_with_activity(self, *, stale_log: bool) -> str:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        box = ScriptedClis(pathlib.Path(td.name))
        box.install("codex", stderr="exec\ncat src/fresh-file.py\n", sleep=1.5, stdout="the answer\n")
        ov = box.overseer()
        if stale_log:
            # An earlier turn with the same number (after /new, or one that recorded no answer) left its log
            # there.
            runs = box.repo / ".overseer" / "runs"
            runs.mkdir(parents=True)
            (runs / "turn-1-codex-out.md.log").write_text("exec\ncat src/old-file.py\n" + "x" * 4000 + "\n", encoding="utf-8")
        outcome = ov.ask("hello", forced_provider="codex")
        self.assertEqual((outcome.provider, outcome.status), ("codex", "DONE"))
        return box.out.getvalue()

    def test_activity_is_shown_on_a_first_run(self) -> None:
        self.assertIn("fresh-file.py", self._ask_with_activity(stale_log=False))

    def test_activity_is_shown_when_a_log_of_an_earlier_turn_is_in_the_way(self) -> None:
        """Not only once the new log is longer than the old one."""
        self.assertIn("fresh-file.py", self._ask_with_activity(stale_log=True))


if __name__ == "__main__":
    unittest.main()
