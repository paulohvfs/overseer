"""/stop, steers, the queue and unknown commands, in the live input and at the prompt."""

from __future__ import annotations

import io
import pathlib
import subprocess
import tempfile
import threading
import unittest
from typing import Callable, Dict, List, Optional, Tuple
import re
import shlex
import time

from overseer.orchestrator import Overseer
from overseer.providers import ProviderResult

from tests.helpers import FakeAdapter, Handler, git, make_overseer, origin_ref, result, run_repl


def _instruction(prompt_path: pathlib.Path) -> str:
    """The instruction that the agent got: the text after the last heading of the prompt."""
    return prompt_path.read_text(encoding="utf-8").split("## Current instruction")[-1].strip()


def _gated_verify(root: pathlib.Path) -> str:
    """A verify command that says it began, and waits (10 s at most) for the test to let it go."""
    started = shlex.quote(str(root / "verify-started"))
    go = shlex.quote(str(root / "verify-go"))
    return f"touch {started}; i=0; while [ ! -f {go} ] && [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done"


def _type_during_verify(root: pathlib.Path, ov: Overseer, line: str) -> threading.Thread:
    """Types `line` in the live input while the verify command runs, with no agent active."""

    def typist() -> None:
        deadline = time.monotonic() + 10
        while not (root / "verify-started").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        ov.handle_live_line(line)
        (root / "verify-go").write_text("go", encoding="utf-8")

    thread = threading.Thread(target=typist, daemon=True)
    thread.start()
    return thread


def _notices(out: io.StringIO) -> str:
    return " | ".join(line.split("overseer ")[-1] for line in out.getvalue().splitlines() if "overseer" in line)


class LoopHarness:
    """codex implements, antigravity reviews and approves. `on_implement(n)` runs inside the nth turn of
    codex, and returns "STEERED" to stand for a worker that was cancelled."""

    def __init__(self, root: pathlib.Path, *, on_implement: Optional[Callable[[int], Optional[str]]] = None, **config: object) -> None:
        self.root = root
        self.calls: List[str] = []
        self.prompts: List[str] = []
        self.impl = 0

        def implement(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            self.impl += 1
            self.calls.append(f"codex:{role}")
            self.prompts.append(prompt.read_text(encoding="utf-8"))
            status = on_implement(self.impl) if on_implement else None
            if status == "STEERED":
                return result("codex", role, out, "STEERED", -15)
            (root / "repo" / "feature.txt").write_text(f"v{self.impl}\n", encoding="utf-8")
            signal = "CONTINUE" if self.impl == 1 else "DONE"
            out.write_text(f"Did unit {self.impl}.\nSuggested commit: feat: unit {self.impl}\nOVERSEER_NEXT: {signal}\n", encoding="utf-8")
            return result("codex", role, out)

        def review(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            self.calls.append(f"antigravity:{role}")
            self.prompts.append(prompt.read_text(encoding="utf-8"))
            out.write_text("Looks right.\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
            return result("antigravity", role, out)

        self.ov, self.repo, self.origin, self.out = make_overseer(
            root,
            lambda repo: {
                "claude": FakeAdapter("claude", repo, review),
                "codex": FakeAdapter("codex", repo, implement),
                "antigravity": FakeAdapter("antigravity", repo, review),
            },
            **config,
        )


def _chat(root: pathlib.Path, handler: Handler) -> Tuple[Overseer, pathlib.Path, io.StringIO]:
    ov, repo, _origin, out = make_overseer(root, lambda r: {k: FakeAdapter(k, r, handler) for k in ("claude", "codex", "antigravity")})
    return ov, repo, out


class TestStopAndSteer(unittest.TestCase):
    def test_stop_is_not_hijacked_by_a_steer_typed_while_idle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            holder: Dict[str, Overseer] = {}
            seen: List[str] = []

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                seen.append(_instruction(prompt))
                if len(seen) == 2:
                    holder["ov"].handle_live_line("/stop")
                    return result("codex", role, out, "STEERED", -15)
                out.write_text(f"answer {len(seen)}\n", encoding="utf-8")
                return result("codex", role, out)

            ov, _repo, _out = _chat(pathlib.Path(td), handler)
            holder["ov"] = ov
            ov.ask("first question")
            ov.handle_live_line("!use tabs")  # no turn is active now
            outcome = ov.ask("second question")
            self.assertEqual(
                len(seen),
                2,
                repr(seen[2:]),
            )
            self.assertEqual(outcome.status, "PAUSED")

    def test_stop_in_loop_is_not_hijacked_by_a_steer_typed_during_verify(self) -> None:
        """The steer was typed during the verify command of the step before."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            holder: Dict[str, LoopHarness] = {}

            def on_implement(n: int) -> Optional[str]:
                if n == 2:
                    holder["h"].ov.handle_live_line("/stop")
                    return "STEERED"
                return None

            h = holder["h"] = LoopHarness(root, on_implement=on_implement, verify_command=_gated_verify(root))
            typist = _type_during_verify(root, h.ov, "!use tabs")
            h.ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            typist.join(timeout=15)
            self.assertEqual(
                h.impl,
                2,
                f"turns: {h.calls}; notices: {_notices(h.out)[-260:]}",
            )

    def test_steer_confirmed_while_no_turn_is_active_is_not_silently_lost(self) -> None:
        """Typed during the verify command: either a later turn gets it, or Overseer does not say that it
        steers the turn."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            h = LoopHarness(root, verify_command=_gated_verify(root))
            typist = _type_during_verify(root, h.ov, "!use tabs not spaces")
            h.ov.run_autonomous_loop("Build feature", max_steps=2, draw_header=False)
            typist.join(timeout=15)
            self.assertGreaterEqual(len(h.prompts), 3)
            confirmed = "steering active turn immediately" in h.out.getvalue()
            delivered = any("use tabs not spaces" in p for p in h.prompts[1:])
            self.assertTrue(
                delivered or not confirmed,
            )

    def test_stop_typed_right_after_a_steer_in_the_same_turn_stops(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            holder: Dict[str, Overseer] = {}
            seen: List[str] = []

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                seen.append(_instruction(prompt))
                if len(seen) == 1:
                    holder["ov"].handle_live_line("!use tabs")
                    holder["ov"].handle_live_line("/stop")
                    return result("codex", role, out, "STEERED", -15)
                out.write_text("answer after restart\n", encoding="utf-8")
                return result("codex", role, out)

            ov, _repo, _out = _chat(pathlib.Path(td), handler)
            holder["ov"] = ov
            outcome = ov.ask("long task")
            self.assertEqual(len(seen), 1)
            self.assertEqual(outcome.status, "PAUSED")

    def test_stop_during_verify_prevents_review_and_push(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            h = LoopHarness(root, with_origin=True, auto_push=True, verify_command=_gated_verify(root))
            assert h.origin is not None
            before = origin_ref(h.origin)
            typist = _type_during_verify(root, h.ov, "/stop")
            h.ov.run_autonomous_loop("Build feature", max_steps=3, draw_header=False)
            typist.join(timeout=15)
            self.assertIn("stopping active worker", h.out.getvalue())
            self.assertEqual(origin_ref(h.origin), before, _notices(h.out)[-260:])
            self.assertEqual(h.calls, ["codex:implement"])

    def test_many_steers_in_one_turn_do_not_exhaust_the_attempts(self) -> None:
        """After the eighth steer the turn still runs, and gives its answer."""
        with tempfile.TemporaryDirectory() as td:
            holder: Dict[str, Overseer] = {}
            count = {"n": 0}

            def handler(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                count["n"] += 1
                if count["n"] <= 8:
                    holder["ov"].handle_live_line(f"!steer number {count['n']}")
                    return result("codex", role, out, "STEERED", -15)
                out.write_text("final answer\n", encoding="utf-8")
                return result("codex", role, out)

            ov, _repo, _out = _chat(pathlib.Path(td), handler)
            holder["ov"] = ov
            outcome = ov.ask("task")
            self.assertEqual(
                (outcome.status, outcome.response_text, outcome.pause_reason),
                ("DONE", "final answer", ""),
                f"{count['n']} attempts",
            )

    def _roles_around_a_steer(self, request: str, *steers: str, pinned: str = "", **ask: object) -> List[Tuple[str, bool]]:
        """The role of each run of one turn, and whether its prompt said that it is read-only."""
        with tempfile.TemporaryDirectory() as td:
            holder: Dict[str, Overseer] = {}
            runs: List[Tuple[str, bool]] = []

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                runs.append((role, "read-only" in prompt.read_text(encoding="utf-8")))
                if len(runs) <= len(steers):
                    holder["ov"].handle_live_line(f"!{steers[len(runs) - 1]}")
                    return result("codex", role, out, "STEERED", -15)
                out.write_text("answer\n", encoding="utf-8")
                return result("codex", role, out)

            holder["ov"], _repo, _out = _chat(pathlib.Path(td), handler)
            if pinned:
                holder["ov"].session.set_pinned_role(pinned)
            self.assertEqual(holder["ov"].ask(request, **ask).status, "DONE")  # type: ignore[arg-type]
            return runs

    def test_access_of_a_restarted_turn_follows_the_steer(self) -> None:
        reading, writing = ("explore", True), ("chat", False)
        for request, steers, runs in (
            ("Do not change anything, explain why the test fails", ("ok, now fix it",), [reading, writing]),
            ("Fix the login bug", ("stop: don't change anything, just tell me what you found",), [writing, reading]),
            ("Fix the login bug", ("don't change anything, just explain it", "ok, go ahead", "faster"), [writing, reading, writing, writing]),
            ("Do not change anything, explain why the test fails", ("use the other file",), [reading, reading]),
            ("Fix the login bug", ("use the other file",), [writing, writing]),
        ):
            with self.subTest(request=request, steers=steers):
                self.assertEqual(self._roles_around_a_steer(request, *steers), runs)

    def test_steer_does_not_change_a_role_that_was_chosen(self) -> None:
        request, steer = "Look at the login", "ok, now fix it"
        self.assertEqual([role for role, _ in self._roles_around_a_steer(request, steer, pinned="review")], ["review", "review"])
        self.assertEqual([role for role, _ in self._roles_around_a_steer(request, steer, role="review")], ["review", "review"])
        steer = "don't change anything"
        self.assertEqual([role for role, _ in self._roles_around_a_steer(request, steer, autonomous_step=1)], ["implement", "implement"])


class TestCommandsAtThePrompt(unittest.TestCase):
    def _session(self, lines: List[str], live_lines: Tuple[str, ...] = ()) -> Tuple[List[Tuple[str, str]], io.StringIO, Overseer]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        holder: Dict[str, Overseer] = {}
        sent: List[Tuple[str, str]] = []

        def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
            sent.append((role, _instruction(prompt)))
            if len(sent) == 1:
                for line in live_lines:
                    holder["ov"].handle_live_line(line)
            out.write_text(f"reply {len(sent)}\n", encoding="utf-8")
            return result("codex", role, out)

        ov, _repo, out = _chat(pathlib.Path(td.name), handler)
        holder["ov"] = ov
        run_repl(ov, lines + ["/exit"])
        return sent, out, ov

    def test_slash_lines_that_are_not_repl_commands_are_not_sent_to_an_agent(self) -> None:
        """Commands of the live input only, typing mistakes, upper case."""
        lines = ["/stop", "/pause", "/resume", "/queue", "/quota", "/foo", "/Help", "/STATUS", "/q"]
        sent, _out, _ov = self._session(lines)
        self.assertEqual(sent, [])

    def test_repl_commands_typed_during_a_turn_are_not_queued_as_prompts(self) -> None:
        sent, _out, _ov = self._session(["first task"], live_lines=("/new", "/clear", "/exit"))
        self.assertEqual([text for _role, text in sent], ["first task"])

    def test_continue_is_not_matched_by_prefix(self) -> None:
        sent, out, _ov = self._session(["/continued story about dragons"])
        self.assertNotIn("autonomous step", out.getvalue(), f"turns: {sent}")

    def test_role_and_switch_are_not_matched_by_prefix(self) -> None:
        """Neither the pinned role nor the pinned provider changes."""
        _sent, _out, ov = self._session(["/role review", "/switch codex", "/rolex", "/switcheroo"])
        data = ov.session.load()
        self.assertEqual((data.get("pinned_role"), data.get("pinned_provider")), ("review", "codex"))


class TestAfterStop(unittest.TestCase):
    def test_stop_does_not_run_prompts_queued_during_the_turn(self) -> None:
        """Ctrl+C drops the queue too."""
        with tempfile.TemporaryDirectory() as td:
            holder: Dict[str, Overseer] = {}
            seen: List[str] = []

            def handler(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                seen.append(_instruction(prompt))
                if len(seen) == 1:
                    holder["ov"].handle_live_line("also refactor the parser")
                    holder["ov"].handle_live_line("/stop")
                    return result("codex", role, out, "STEERED", -15)
                out.write_text(f"reply {len(seen)}\n", encoding="utf-8")
                return result("codex", role, out)

            ov, _repo, out = _chat(pathlib.Path(td), handler)
            holder["ov"] = ov
            run_repl(ov, ["first task", "/exit"])
            self.assertIn("stopped by user request", out.getvalue())
            self.assertEqual(seen, ["first task"])

    def test_work_interrupted_by_stop_is_never_published_without_review(self) -> None:
        """Every file that appears in origin was part of what some review was told to look at."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            repo = root / "repo"
            holder: Dict[str, Overseer] = {}
            state = {"impl": 0}
            reviewed: set = set()

            def implement(role: str, _p: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                state["impl"] += 1
                if state["impl"] == 1:
                    (repo / "half.txt").write_text("half-written, broken\n", encoding="utf-8")
                    holder["ov"].handle_live_line("/stop")
                    return result("codex", role, out, "STEERED", -15)
                (repo / "good.txt").write_text("good\n", encoding="utf-8")
                out.write_text("Done.\nSuggested commit: feat: good\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
                return result("codex", role, out)

            def review(role: str, prompt: pathlib.Path, out: pathlib.Path, _r: Optional[str]) -> ProviderResult:
                # The reviewer looks at exactly what it was told to: a commit, a range or the working tree.
                target = _instruction(prompt)

                def names(*args: str) -> List[str]:
                    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
                    return proc.stdout.split() if proc.returncode == 0 else []

                rng = re.search(r"\b([0-9a-f]{7,40})\.\.\.?([0-9a-f]{7,40})\b", target)
                shas = re.findall(r"\b[0-9a-f]{7,40}\b", target)
                if rng:
                    reviewed.update(names("diff", "--name-only", rng.group(1), rng.group(2)))
                for sha in shas:
                    reviewed.update(names("show", "--name-only", "--format=", sha))
                if not shas:
                    reviewed.update(line[3:] for line in git(repo, "status", "--short").splitlines())
                out.write_text("Looks right.\nOVERSEER_REVIEW: APPROVED\n", encoding="utf-8")
                return result("antigravity", role, out)

            ov, _repo, origin, out = make_overseer(
                root,
                lambda r: {
                    "claude": FakeAdapter("claude", r, review),
                    "codex": FakeAdapter("codex", r, implement),
                    "antigravity": FakeAdapter("antigravity", r, review),
                },
                with_origin=True,
                auto_push=True,
            )
            assert origin is not None
            holder["ov"] = ov
            base = origin_ref(origin)
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)  # interrupted by /stop
            self.assertEqual(origin_ref(origin), base)
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)  # the next step, approved
            published = set(git(origin, "diff", "--name-only", base, "refs/heads/main").split())
            self.assertEqual(
                published - reviewed,
                set(),
                f"reviewed: {sorted(reviewed)}; notices: {_notices(out)[-300:]}",
            )


if __name__ == "__main__":
    unittest.main()
