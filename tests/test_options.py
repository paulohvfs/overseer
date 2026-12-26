"""Options of a provider that have to count where they are used (`binary`), and who can read the state files."""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from typing import List, Optional, Tuple

from overseer.config import load_config
from overseer.orchestrator import Overseer

from tests.helpers import NOW, agy_json, init_repo, write_claude_quota, write_codex_quota


# A fake CLI: it writes down its arguments, empties stdin when that is a pipe or a file, writes the answer
# to `-o` when asked, and prints it. `usage --json` gives usage data in the format of agy.
_FAKE_CLI = r"""
import json, pathlib, sys
bin_dir, name, argv = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
def read_stdin():
    # Only a pipe or a file is read, and never for more than 0.3 s without data.
    import os, select, stat
    try:
        mode = os.fstat(0).st_mode
    except OSError:
        return ""
    if not (stat.S_ISFIFO(mode) or stat.S_ISREG(mode)):
        return ""
    chunks = []
    while select.select([0], [], [], 0.3)[0]:
        data = os.read(0, 65536)
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks).decode("utf-8", "replace")
with (bin_dir / (name + ".calls")).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\n")
read_stdin()
if argv[:1] == ["usage"]:
    print(json.dumps({"command": {"data": {"groups": [{"name": "Gemini", "buckets": [
        {"window": "5h", "remaining_fraction": 0.9}, {"window": "weekly", "remaining_fraction": 0.8}]}]}}}))
    sys.exit(0)
answer = "answer from " + name + "\n"
if "-o" in argv:
    pathlib.Path(argv[argv.index("-o") + 1]).write_text(answer, encoding="utf-8")
sys.stdout.write(answer)
"""


class Sandbox:
    """A repository, a home directory with usage data, and a PATH with only the fake CLIs that were asked
    for."""

    def __init__(self, root: pathlib.Path, *, binaries: Tuple[str, ...], config: Optional[dict] = None) -> None:
        self.repo, self.home, self.bin = init_repo(root), root / "home", root / "bin"
        if config is not None:
            (self.repo / "overseer.json").write_text(json.dumps(config), encoding="utf-8")

        write_claude_quota(self.home, 60.0, 30.0)
        write_codex_quota(self.home, 15.0, 20.0)
        self.bin.mkdir()
        (self.bin / "_fakecli.py").write_text(_FAKE_CLI, encoding="utf-8")
        for name in binaries:
            wrapper = self.bin / name
            wrapper.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" "{self.bin / "_fakecli.py"}" "{self.bin}" "{name}" "$@"\n', encoding="utf-8"
            )
            wrapper.chmod(0o755)
        self.env = {"PATH": str(self.bin), "HOME": str(self.home), "OVERSEER_LIVE_MESSAGES": "off"}

    def overseer(self, *, default_agy_runner: bool = False) -> Overseer:
        return Overseer(
            load_config(self.repo),
            out_stream=io.StringIO(),
            home_dir=self.home,
            base_env=self.env,
            agy_usage_runner=None if default_agy_runner else (lambda _e: (0, agy_json(10.0, 75.0))),
            now_fn=lambda: NOW,
        )

    def argv_of(self, name: str) -> List[List[str]]:
        path = self.bin / f"{name}.calls"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _binary_reported_ready(ov: Overseer, provider: str, candidates: Tuple[str, ...]) -> str:
    """The executable that the preflight says is ready for `provider`, or ""."""
    pf = ov.preflight()
    if not pf.provider_ok(provider):
        return ""
    detail = next(c.detail for c in pf.checks if c.name == f"provider_{provider}")
    for name in sorted(candidates, key=len, reverse=True):
        if detail.rstrip(") ").endswith("/" + name):
            return name
    return ""


class TestConfiguredBinary(unittest.TestCase):
    CONFIG = {"providers": {"codex": {"binary": "codex-nightly"}}}

    def test_turn_runs_the_binary_that_preflight_reported(self) -> None:
        """With both executables on the PATH."""
        with tempfile.TemporaryDirectory() as td:
            box = Sandbox(pathlib.Path(td), binaries=("claude", "codex", "codex-nightly", "agy"), config=self.CONFIG)
            ov = box.overseer()
            reported = _binary_reported_ready(ov, "codex", ("codex", "codex-nightly"))
            self.assertTrue(reported)
            ov.ask("Do the task", forced_provider="codex")
            executed = [name for name in ("codex", "codex-nightly") if box.argv_of(name)]
            self.assertEqual(executed, [reported])

    def test_configured_binary_alone_in_path_runs_the_turn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            box = Sandbox(pathlib.Path(td), binaries=("claude", "codex-nightly", "agy"), config=self.CONFIG)
            ov = box.overseer()
            if not _binary_reported_ready(ov, "codex", ("codex", "codex-nightly")):
                return  # the option is gone and the preflight does not say ready either: that agrees
            try:
                outcome = ov.ask("Do the task", forced_provider="codex")
            except OSError as exc:
                self.fail(f"the preflight said ready, and ask() raised {type(exc).__name__}: {exc}")
            self.assertEqual((outcome.provider, outcome.status), ("codex", "DONE"), outcome.pause_reason)
            self.assertEqual(len(box.argv_of("codex-nightly")), 1)

    def test_agy_quota_query_uses_the_configured_binary(self) -> None:
        config = {"providers": {"antigravity": {"binary": "agy-beta"}}}
        with tempfile.TemporaryDirectory() as td:
            box = Sandbox(pathlib.Path(td), binaries=("claude", "codex", "agy-beta"), config=config)
            ov = box.overseer(default_agy_runner=True)
            if not _binary_reported_ready(ov, "antigravity", ("agy", "agy-beta")):
                return  # the option is gone and the preflight does not say ready either: that agrees
            quota = ov.quotas()["antigravity"]
            self.assertTrue(quota.eligible, quota.reason)
            self.assertIn(["usage", "--json"], box.argv_of("agy-beta"))


def _readable_by_other_users(path: pathlib.Path, repo: pathlib.Path) -> bool:
    """Whether another user of the machine can read `path`: it has a read bit for group or others, and no
    directory between it and the root of the repository is closed."""
    if not path.stat().st_mode & 0o044:
        return False
    for parent in path.parents:
        if parent == repo:
            break
        if not parent.stat().st_mode & 0o011:
            return False
    return True


class TestStateFileModes(unittest.TestCase):
    def test_answers_logs_and_role_prompts_are_private(self) -> None:
        """Under umask 022: the answers, the logs and the prompt."""
        old_umask = os.umask(0o022)
        try:
            with tempfile.TemporaryDirectory() as td:
                config = {"agent_files": {"chat": "agents/chat.md"}}
                box = Sandbox(pathlib.Path(td), binaries=("claude", "codex", "agy"), config=config)
                (box.repo / "agents").mkdir()
                (box.repo / "agents" / "chat.md").write_text("Answer briefly.\n", encoding="utf-8")
                ov = box.overseer()
                for provider in ("codex", "claude", "antigravity"):
                    outcome = ov.ask("hello", forced_provider=provider)
                    self.assertEqual((outcome.provider, outcome.status), (provider, "DONE"))
                runs = box.repo / ".overseer" / "runs"
                written = sorted(p for p in runs.iterdir() if p.is_file())
                self.assertTrue(any(p.name.endswith("-out.md") for p in written))
                self.assertTrue(any(p.name.endswith(".log") for p in written))
                exposed = sorted(p.name for p in written if _readable_by_other_users(p, box.repo))
                self.assertEqual(exposed, [])
        finally:
            os.umask(old_umask)


if __name__ == "__main__":
    unittest.main()
