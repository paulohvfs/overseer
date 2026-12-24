"""An answer, or a log, that an earlier turn left on disk is never taken for the one of this turn."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from typing import Callable, Dict, List, Optional

from overseer.providers import ProviderAdapter, ProviderResult

from tests.helpers import FakeAdapter, git, make_overseer, origin_ref, result, run_repl


class ScriptedCLI(ProviderAdapter):
    """The real run() of ProviderAdapter, with a short Python script for a CLI."""

    def __init__(self, name: str, repo_root: pathlib.Path, script: pathlib.Path) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._script = script

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):  # type: ignore[no-untyped-def]
        return [sys.executable, str(self._script), self.name]


# The script of the fake CLI: it takes the next answer from <dir>/<provider>.json.
QUEUE_CLI = r"""
import json, pathlib, sys, time
here = pathlib.Path(__file__).parent
qf = here / (sys.argv[1] + ".json")
queue = json.loads(qf.read_text())
item = queue.pop(0)
qf.write_text(json.dumps(queue))
for path, content in item.get("files", {}).items():
    pathlib.Path(path).write_text(content)
sys.stderr.write(item.get("err", ""))
sys.stderr.flush()
time.sleep(item.get("sleep", 0))
sys.stdout.write(item.get("out", ""))
sys.exit(item.get("code", 0))
"""


def _scripted(root: pathlib.Path, queues: Dict[str, List[dict]]) -> Callable[[pathlib.Path], Dict[str, ProviderAdapter]]:
    script_dir = root / "cli"
    script_dir.mkdir()
    script = script_dir / "cli.py"
    script.write_text(QUEUE_CLI, encoding="utf-8")
    for name in ("claude", "codex", "antigravity"):
        (script_dir / f"{name}.json").write_text(json.dumps(queues.get(name, [])), encoding="utf-8")
    return lambda repo: {name: ScriptedCLI(name, repo, script) for name in ("claude", "codex", "antigravity")}


class TestAdapterWithItsOwnRun(unittest.TestCase):
    def test_adapter_overriding_run_never_gets_previous_session_answer(self) -> None:
        """An adapter with a run() of its own, which writes nothing this time."""
        with tempfile.TemporaryDirectory() as td:
            calls = {"n": 0}

            def handler(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                calls["n"] += 1
                if calls["n"] == 1:
                    out.write_text("ANSWER-ONE from the old session\n", encoding="utf-8")
                # The second run: the agent ends without writing anything to out_path.
                return result("codex", role, out)

            ov, _repo, _origin, out = make_overseer(
                pathlib.Path(td), lambda repo: {k: FakeAdapter(k, repo, handler) for k in ("claude", "codex", "antigravity")}
            )
            run_repl(ov, ["first question", "/new", "a totally different question", "/exit"])
            self.assertEqual(calls["n"], 2)
            self.assertEqual(
                out.getvalue().count("ANSWER-ONE"),
                1,
            )

    def test_stale_approval_file_is_not_read_as_this_runs_verdict(self) -> None:
        """The session before was approved. In this one the reviewer, an adapter with a run() of its own,
        writes nothing."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            state = {"impl": 0, "rev": 0}

            def impl(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                state["impl"] += 1
                (root / "repo" / "feature.txt").write_text(f"v{state['impl']}\n", encoding="utf-8")
                out.write_text(f"Suggested commit: feat: v{state['impl']}\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
                return result("codex", role, out)

            def review(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                state["rev"] += 1
                if state["rev"] == 1:
                    out.write_text("Spec ok\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
                # The second session: the reviewer gives no verdict.
                return result("antigravity", role, out)

            ov, repo, origin, _out = make_overseer(
                root,
                lambda r: {
                    "claude": FakeAdapter("claude", r, review),
                    "codex": FakeAdapter("codex", r, impl),
                    "antigravity": FakeAdapter("antigravity", r, review),
                },
                with_origin=True,
                auto_push=True,
                max_consecutive_failures=1,
            )
            assert origin is not None
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            first = git(repo, "rev-parse", "HEAD")
            self.assertEqual(origin_ref(origin), first)

            ov.session.reset()  # what /new does
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertEqual(state["rev"], 2)
            self.assertNotEqual(git(repo, "rev-parse", "HEAD"), first)
            self.assertEqual(
                origin_ref(origin),
                first,
            )
            self.assertTrue(ov.loop_failed)


class TestLogOfAnEarlierTurn(unittest.TestCase):
    def test_live_activity_is_shown_when_log_path_is_reused_after_new(self) -> None:
        """The number of the turn comes again after /new, and so does the name of its log."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            adapters = _scripted(
                root,
                {
                    "claude": [
                        # The old session: a long log.
                        {"err": "noise line from the first session\n" * 200, "out": "first answer"},
                        # The new session, with the same turn-N-claude-out.md.log: a short log, and a
                        # process that lives for over 1 s.
                        {"err": "▸ Reading NEW-SESSION-FILE.py\n", "sleep": 1.3, "out": "second answer"},
                    ]
                },
            )
            ov, _repo, _origin, out = make_overseer(root, adapters)
            first = ov.ask("q1", forced_provider="claude")
            self.assertEqual(first.response_text, "first answer")
            ov.session.reset()  # what /new does
            second = ov.ask("q2", forced_provider="claude")
            self.assertEqual(second.response_text, "second answer")
            self.assertIn(
                "NEW-SESSION-FILE.py",
                out.getvalue(),
            )

    def test_guard_live_activity_is_shown_on_a_fresh_log_path(self) -> None:
        """The control case: a log that did not exist."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            adapters = _scripted(root, {"claude": [{"err": "▸ Reading NEW-SESSION-FILE.py\n", "sleep": 1.3, "out": "second answer"}]})
            ov, _repo, _origin, out = make_overseer(root, adapters)
            ov.ask("q2", forced_provider="claude")
            self.assertIn("NEW-SESSION-FILE.py", out.getvalue())


class TestRealRun(unittest.TestCase):
    """The same with the real run()."""

    def test_guard_new_session_gets_fresh_answers_from_stdout_cli(self) -> None:
        """q1, q2, /new, q3, q4: the four answers appear, in that order."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            adapters = _scripted(root, {"codex": [{"out": f"ANSWER-{i}"} for i in range(1, 5)]})
            ov, _repo, _origin, _out = make_overseer(root, adapters)
            shown: List[str] = []
            real_ask = ov.ask

            def spy(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
                outcome = real_ask(*args, **kwargs)  # type: ignore[arg-type]
                shown.append(outcome.response_text)
                return outcome

            ov.ask = spy  # type: ignore[method-assign]
            run_repl(ov, ["q1", "q2", "/new", "q3", "q4", "/exit"])
            self.assertEqual(shown, ["ANSWER-1", "ANSWER-2", "ANSWER-3", "ANSWER-4"])

    def test_guard_retry_after_crash_uses_the_retry_answer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            adapters = _scripted(
                root,
                {
                    "codex": [
                        {"out": "step one\nOVERSEER_NEXT: CONTINUE\n"},
                        {"out": "API Error: 500 internal error (partial output)", "code": 1},
                        {"out": "Did part B\nSuggested commit: feat: b\nOVERSEER_NEXT: DONE\n"},
                    ]
                },
            )
            ov, _repo, _origin, _out = make_overseer(root, adapters, cross_review=False)
            outcomes = ov.run_autonomous_loop("goal", max_steps=4, draw_header=False)
            self.assertEqual([o.status for o in outcomes], ["DONE", "ERROR", "DONE"])
            self.assertEqual(outcomes[2].control_signal, "DONE")
            self.assertIn("Did part B", outcomes[2].response_text)

    def test_guard_timeout_and_silent_crash_do_not_resurrect_old_answer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            adapters = _scripted(
                root,
                {"codex": [{"out": "OLD ANSWER"}, {"out": "never printed", "sleep": 20}, {"out": "", "code": 3, "err": "boom"}]},
            )
            ov, _repo, _origin, _out = make_overseer(root, adapters, provider_timeout_seconds=1)
            self.assertEqual(ov.ask("q1").response_text, "OLD ANSWER")
            ov.session.reset()
            timed_out = ov.ask("q2")
            self.assertEqual((timed_out.status, timed_out.response_text), ("ERROR", ""))
            ov.session.reset()
            crashed = ov.ask("q3")
            self.assertEqual((crashed.status, crashed.response_text), ("ERROR", ""))


if __name__ == "__main__":
    unittest.main()
