"""Control sequences that come from an agent, from its log or from decisions.json never reach the terminal raw.

Each test follows the public path that takes the text to the output, wherever the cleaning is done.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Optional
from unittest import mock

try:
    import pty
except ImportError:  # pragma: no cover
    pty = None  # type: ignore[assignment]

import overseer
from overseer.config import OverseerConfig
from overseer.orchestrator import Overseer
from overseer.providers import ProviderResult
from overseer.ui import LogActivityWatcher, ThinkingSpinner

from tests.helpers import FakeAdapter, NOW, agy_json, setup_repo

SRC_DIR = str(pathlib.Path(overseer.__file__).resolve().parents[1])

ESC = "\x1b"
BEL = "\x07"
BS = "\x08"
OSC52 = f"{ESC}]52;c;ZWNobyBwd25lZA=={BEL}"  # writes to the clipboard, in terminals that accept OSC 52


def _make_overseer(repo: pathlib.Path, home: pathlib.Path, env: dict, out: io.StringIO, response: str = "ok\n") -> Overseer:
    def handler(role: str, _prompt: pathlib.Path, out_path: pathlib.Path, _r: Optional[str]) -> ProviderResult:
        out_path.write_text(response, encoding="utf-8")
        return ProviderResult("codex", role, "DONE", 0, out_path, pathlib.Path(f"{out_path}.log"))

    adapters = {n: FakeAdapter(n, repo, handler) for n in ("claude", "codex", "antigravity")}
    return Overseer(
        OverseerConfig(repo_root=repo, auto_commit=False, cross_review=False, run_verify=False),
        out_stream=out,
        home_dir=home,
        base_env=env,
        adapters=adapters,
        agy_usage_runner=lambda _e: (0, agy_json(90.0, 95.0)),
        now_fn=lambda: NOW,
    )


EVIL_DECISIONS = [
    {
        "id": "theme",
        "title": f"Pick theme {OSC52}{ESC}[2J{ESC}[H now",
        "options": [{"id": "a", "text": "Dark"}],
    }
]


class TestOutputSanitization(unittest.TestCase):
    def test_agent_response_control_sequences_do_not_reach_the_terminal(self) -> None:
        """The text around them stays."""
        response = (
            f"all good {OSC52} {ESC}]0;spoofed title{BEL}{ESC}[2J{ESC}[H\n"
            f"verify: FAIL{BS}{BS}{BS}{BS}PASS\n"
            f"{ESC}[1A{ESC}[2Kdone here\n"
            "OVERSEER_NEXT: DONE\n"
        )
        with tempfile.TemporaryDirectory() as td:
            repo, home, env = setup_repo(pathlib.Path(td))
            out = io.StringIO()  # not a TTY: Overseer adds no colour, so any ESC in the output came from the agent
            ov = _make_overseer(repo, home, env, out, response)
            outcomes = ov.run_autonomous_loop("goal", max_steps=1, draw_header=False)
            printed = out.getvalue()
        self.assertTrue(outcomes and outcomes[0].ok)
        self.assertIn("all good", printed)
        self.assertIn("done here", printed)
        leaked = [name for name, ch in (("ESC", ESC), ("BEL", BEL), ("BS", BS)) if ch in printed]
        self.assertEqual(leaked, [], f"{leaked} in {printed!r}")

    @unittest.skipIf(pty is None, "needs a pty")
    def test_activity_log_control_sequences_do_not_reach_the_terminal(self) -> None:
        """Thoughts, commands and file names, in the activity panel and in the line of the spinner."""
        log_text = (
            "codex\n"
            f"thinking about it {OSC52} {ESC}[2J now\n"
            "exec\n"
            f'/bin/zsh -lc "echo {ESC}]52;c;REVG{BEL} hi" in /tmp/r\n'
            "file update\n"
            f"M src/{ESC}[8mhidden.py\n"
        )
        env = dict(os.environ)
        env.pop("NO_COLOR", None)
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "turn-1-codex-out.md.log"
            master, slave = pty.openpty()
            stream = os.fdopen(slave, "w", closefd=False)
            data = b""
            stop = threading.Event()

            def pump() -> None:
                nonlocal data
                while not stop.is_set():
                    ready, _, _ = select.select([master], [], [], 0.05)
                    if ready:
                        try:
                            data += os.read(master, 65536)
                        except OSError:
                            return

            th = threading.Thread(target=pump, daemon=True)
            th.start()
            try:
                with mock.patch.dict(os.environ, env, clear=True):
                    sp = ThinkingSpinner(stream, "codex", "thinking...")
                    with sp:
                        with LogActivityWatcher(log, "codex", sp, color=True, poll_interval=0.05):
                            time.sleep(0.1)
                            log.write_text(log_text, encoding="utf-8")
                            time.sleep(0.8)
                time.sleep(0.2)
            finally:
                stop.set()
                th.join(timeout=1)
                stream.close()
                os.close(slave)
                os.close(master)
        self.assertIn(b"thinking about it", data)
        self.assertIn(b"hidden.py", data)
        leaked = [
            name
            for name, seq in (("OSC 52", b"\x1b]52"), ("BEL", b"\x07"), ("clear screen", b"\x1b[2J"), ("SGR 8 (hidden)", b"\x1b[8m"))
            if seq in data
        ]
        self.assertEqual(leaked, [], leaked)

    def test_live_decisions_listing_does_not_emit_control_sequences(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, home, env = setup_repo(pathlib.Path(td))
            pdir = repo / ".overseer"
            pdir.mkdir(exist_ok=True)
            (pdir / "decisions.json").write_text(json.dumps(EVIL_DECISIONS), encoding="utf-8")
            out = io.StringIO()
            ov = _make_overseer(repo, home, env, out)
            ov.handle_live_line("/decisions")
            printed = out.getvalue()
        self.assertIn("Pick theme", printed)
        leaked = [name for name, ch in (("ESC", ESC), ("BEL", BEL)) if ch in printed]
        self.assertEqual(leaked, [], repr(printed))

    def test_project_name_from_overseer_json_does_not_emit_control_sequences(self) -> None:
        from overseer.config import load_config

        with tempfile.TemporaryDirectory() as td:
            repo, home, env = setup_repo(pathlib.Path(td))
            (repo / "overseer.json").write_text(
                json.dumps({"project_name": f"Demo{OSC52}{ESC}[2J", "auto_commit": False, "cross_review": False}),
                encoding="utf-8",
            )
            cfg = load_config(repo)
            out = io.StringIO()
            ov = Overseer(
                cfg,
                out_stream=out,
                home_dir=home,
                base_env=env,
                adapters={n: FakeAdapter(n, repo, lambda *a: None) for n in ("claude", "codex", "antigravity")},  # never called
                agy_usage_runner=lambda _e: (0, agy_json(90.0, 95.0)),
                now_fn=lambda: NOW,
            )
            rc = ov.run_repl(lambda _prompt: "/exit")
            printed = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("Demo", printed)
        leaked = [name for name, ch in (("ESC", ESC), ("BEL", BEL)) if ch in printed]
        self.assertEqual(leaked, [], repr(printed))

    def test_cli_decisions_listing_does_not_emit_control_sequences(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, home, _env = setup_repo(pathlib.Path(td))
            pdir = repo / ".overseer"
            pdir.mkdir(exist_ok=True)
            (pdir / "decisions.json").write_text(json.dumps(EVIL_DECISIONS), encoding="utf-8")
            git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
            proc = subprocess.run(
                [sys.executable, "-m", "overseer.cli", "decisions"],
                cwd=str(repo),
                env={
                    "PATH": os.pathsep.join([str(pathlib.Path(td) / "bin"), git_dir, "/usr/bin", "/bin"]),
                    "HOME": str(home),
                    "PYTHONPATH": SRC_DIR,
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONIOENCODING": "utf-8",
                },
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Pick theme", proc.stdout)
        leaked = [name for name, ch in (("ESC", ESC), ("BEL", BEL)) if ch in proc.stdout]
        self.assertEqual(leaked, [], repr(proc.stdout))

    def test_cli_answers_and_refusals_do_not_emit_control_sequences(self) -> None:
        from overseer import cli

        option = f"light{OSC52}"
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / ".overseer").mkdir()
            (repo / ".overseer" / "decisions.json").write_text(
                json.dumps([{"id": "theme", "title": "Pick theme", "options": [option]}]), encoding="utf-8"
            )
            for args, shown in (
                (["answer", "theme", "blue"], "options: light"),
                (["answer", "theme", option, f"note{ESC}[2J"], "Saved: theme -> light"),
                (["decisions"], "[answered] theme: light"),
            ):
                with self.subTest(args=args):
                    printed = io.StringIO()
                    with (
                        mock.patch.object(cli, "_find_repo_root", return_value=repo),
                        contextlib.redirect_stdout(printed),
                        contextlib.redirect_stderr(printed),
                    ):
                        cli.main(args)
                    self.assertIn(shown, printed.getvalue())
                    self.assertNotIn(ESC, printed.getvalue())
                    self.assertNotIn(BEL, printed.getvalue())


if __name__ == "__main__":
    unittest.main()
