"""Which account and which git identity are used: CLAUDE_CONFIG_DIR / CODEX_HOME and `forbidden_email_markers`.
The adapters that open a process find fake CLIs first on the PATH, which write down the environment they got.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest
from typing import Dict, List, Optional, Tuple
from unittest import mock

import overseer
from overseer.config import OverseerConfig, ProviderSettings, load_config
from overseer.orchestrator import Overseer
from overseer.providers import ProviderAdapter, ProviderResult

from tests.helpers import NOW, init_repo, write_codex_quota

REAL_GIT = shutil.which("git") or "/usr/bin/git"
MARKER = "corp-example"
FORBIDDEN = "dev@corp-example.com"
PERSONAL = "me@personal.example"


def _git(repo: pathlib.Path, *args: str, env: Optional[Dict[str, str]] = None) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
    return proc.stdout.strip()


def _fake_agents(root: pathlib.Path) -> pathlib.Path:
    """Fake `claude`, `codex` and `agy`: they write their environment to <root>/<name>.env and answer."""
    fake_bin = root / "bin"
    fake_bin.mkdir()
    for name in ("claude", "codex", "agy"):
        exe = fake_bin / name
        exe.write_text(
            f"#!/bin/sh\n/usr/bin/env > '{root}/{name}.env'\nprintf 'fake {name} answer\\n'\n",
            encoding="utf-8",
        )
        exe.chmod(0o755)
    return fake_bin


def _child_env(root: pathlib.Path, name: str) -> Optional[Dict[str, str]]:
    dump = root / f"{name}.env"
    if not dump.is_file():
        return None
    return dict(line.split("=", 1) for line in dump.read_text(encoding="utf-8").splitlines() if "=" in line)


class RealAdapterHarness:
    """Overseer with the real adapters, pointed at fake CLIs."""

    def __init__(self, testcase: unittest.TestCase, shell_env: Optional[Dict[str, str]] = None) -> None:
        tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.repo = init_repo(self.root)
        self.home = self.root / "home"
        self.home.mkdir()
        fake_bin = _fake_agents(self.root)
        safe_path = os.pathsep.join([str(fake_bin), str(pathlib.Path(REAL_GIT).parent), "/usr/bin", "/bin"])
        self.base_env: Dict[str, str] = {"PATH": safe_path, "HOME": str(self.home)}
        self.base_env.update(shell_env or {})
        # The test process too: no real CLI on its PATH, and no account variable of this machine.
        patcher = mock.patch.dict(os.environ, dict(self.base_env), clear=True)
        patcher.start()
        testcase.addCleanup(patcher.stop)

    def run_turn(self, config: OverseerConfig, provider: str) -> Optional[Dict[str, str]]:
        ov = Overseer(
            config,
            out_stream=io.StringIO(),
            home_dir=self.home,
            base_env=dict(self.base_env),
            agy_usage_runner=lambda _env: (1, ""),
            now_fn=lambda: NOW,
        )
        (self.root / f"{provider}.env").unlink(missing_ok=True)  # so that an earlier turn is not read again
        ov.ask("hello there", forced_provider=provider)
        return _child_env(self.root, provider)


class TestAccountDirectories(unittest.TestCase):
    def test_default_account_directory_is_not_exported_to_the_agent(self) -> None:
        """A CLAUDE_CONFIG_DIR with the default path changes how Claude Code behaves, and defeats a wrapper
        that chooses the account when the variable is empty."""
        for provider, variable in (("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME")):
            with self.subTest(provider=provider):
                h = RealAdapterHarness(self)
                child = h.run_turn(OverseerConfig(repo_root=h.repo), provider)
                self.assertIsNotNone(child)
                self.assertNotIn(
                    variable,
                    child,
                )

    def test_shipped_example_config_does_not_repoint_the_account(self) -> None:
        """Copying the example must not choose another account than the shell does."""
        example = pathlib.Path(overseer.__file__).resolve().parents[2] / "examples" / "overseer.json"
        if not example.is_file():
            self.skipTest(f"no example in {example}")
        for provider, variable, dirname in (
            ("claude", "CLAUDE_CONFIG_DIR", "claude-personal"),
            ("codex", "CODEX_HOME", "codex-personal"),
        ):
            with self.subTest(provider=provider):
                h = RealAdapterHarness(self)
                account_env = {
                    "CLAUDE_CONFIG_DIR": str(h.root / "claude-personal"),
                    "CODEX_HOME": str(h.root / "codex-personal"),
                }
                h.base_env.update(account_env)
                os.environ.update(account_env)  # undone by the patch.dict of the harness
                shutil.copy(example, h.repo / "overseer.json")
                child = h.run_turn(load_config(h.repo), provider)
                self.assertIsNotNone(child)
                self.assertEqual(
                    child.get(variable),
                    str(h.root / dirname),
                )

    def test_relative_config_dir_does_not_depend_on_the_working_directory(self) -> None:
        """A relative path means the same directory wherever Overseer is started from."""
        h = RealAdapterHarness(self)
        (h.repo / "overseer.json").write_text(
            json.dumps({"providers": {"claude": {"config_dir": "claude-personal"}}}), encoding="utf-8"
        )
        subdir = h.repo / "docs"
        subdir.mkdir()
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        seen: Dict[str, Optional[str]] = {}
        for label, cwd in (("the root", h.repo), ("a subdirectory", subdir)):
            os.chdir(cwd)
            try:
                config = load_config(h.repo)
            except ValueError:
                return  # refusing the relative path is an answer too
            child = h.run_turn(config, "claude")
            self.assertIsNotNone(child)
            seen[label] = child.get("CLAUDE_CONFIG_DIR")
        os.chdir(old_cwd)
        self.assertEqual(
            seen["the root"],
            seen["a subdirectory"],
        )


class WritingAdapter(ProviderAdapter):
    """Creates a file, so that there is something to commit, and answers."""

    def __init__(self, name: str, repo_root: pathlib.Path, calls: List[Tuple[str, str]]) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._calls = calls

    def run(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        self._calls.append((self.name, role))
        (self.repo_root / f"feature-{len(self._calls)}.txt").write_text("work\n", encoding="utf-8")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("done\nSuggested commit: feat: add feature\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
        return ProviderResult(self.name, role, "DONE", 0, out_path, pathlib.Path(f"{out_path}.log"))


class IdentityHarness:
    """Runs one step of the loop, without review or verify, and returns the emails of the commits it made.
    `shell_env` goes to the process and to Overseer, `repo_config` to .git/config, `global_gitconfig` to the
    user's ~/.gitconfig, and `claude_extra_env` to providers.claude.extra_env."""

    def __init__(
        self,
        testcase: unittest.TestCase,
        *,
        shell_env: Optional[Dict[str, str]] = None,
        repo_config: Tuple[Tuple[str, str], ...] = (),
        global_gitconfig: str = "",
        claude_extra_env: Optional[Dict[str, str]] = None,
    ) -> None:
        tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        home = root / "home"
        home.mkdir()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        for name in ("claude", "codex", "agy"):
            exe = fake_bin / name
            exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            exe.chmod(0o755)

        proc_env: Dict[str, str] = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        if global_gitconfig:
            (home / ".gitconfig").write_text(global_gitconfig, encoding="utf-8")
        else:
            proc_env["GIT_CONFIG_GLOBAL"] = os.devnull
        proc_env.update(shell_env or {})
        patcher = mock.patch.dict(os.environ, proc_env, clear=True)
        patcher.start()
        testcase.addCleanup(patcher.stop)

        # The first commit has a neutral identity, given only to that command: the repository has no
        # user.email unless `repo_config` sets it.
        seed_env = dict(proc_env)
        seed_env.update(
            GIT_AUTHOR_NAME="Seed",
            GIT_AUTHOR_EMAIL="seed@personal.example",
            GIT_COMMITTER_NAME="Seed",
            GIT_COMMITTER_EMAIL="seed@personal.example",
        )
        subprocess.run(["git", "-C", str(self.repo), "init", "-q", "-b", "main"], check=True)
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init"],
            check=True,
            env=seed_env,
        )
        self.seed_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "config", "commit.gpgsign", "false")
        for key, value in repo_config:
            _git(self.repo, "config", key, value)

        write_codex_quota(home, 10.0, 20.0)

        config = OverseerConfig(
            repo_root=self.repo,
            forbidden_email_markers=(MARKER,),
            cross_review=False,
            run_verify=False,
        )
        if claude_extra_env:
            config.providers["claude"] = ProviderSettings(binary="claude", extra_env=dict(claude_extra_env))
        base_env = dict(proc_env)
        base_env["PATH"] = str(fake_bin)
        self.calls: List[Tuple[str, str]] = []
        self.out = io.StringIO()
        adapters = {n: WritingAdapter(n, self.repo, self.calls) for n in ("claude", "codex", "antigravity")}
        self.ov = Overseer(
            config,
            out_stream=self.out,
            home_dir=home,
            base_env=base_env,
            adapters=adapters,
            agy_usage_runner=lambda _env: (1, ""),
            now_fn=lambda: NOW,
        )

    def commit_emails_after_one_step(self) -> List[str]:
        self.ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
        log = _git(self.repo, "log", "--format=%h author=%ae committer=%ce", f"{self.seed_sha}..HEAD")
        return log.splitlines()


class TestForbiddenEmailMarkers(unittest.TestCase):
    def _assert_no_forbidden_commit(self, harness: IdentityHarness, how: str) -> None:
        commits = harness.commit_emails_after_one_step()
        offending = [line for line in commits if MARKER in line.lower()]
        self.assertEqual(
            offending,
            [],
            f"a commit was made with the forbidden identity "
            f"({how}): {harness.out.getvalue()!r}",
        )

    def test_identity_from_EMAIL_variable_is_guarded(self) -> None:
        """Without user.email, git takes the identity from EMAIL."""
        h = IdentityHarness(self, shell_env={"EMAIL": FORBIDDEN})
        self._assert_no_forbidden_commit(h, "from the EMAIL variable")

    def test_identity_from_author_and_committer_config_is_guarded(self) -> None:
        """They win over user.email."""
        h = IdentityHarness(
            self,
            repo_config=(("user.email", PERSONAL), ("author.email", FORBIDDEN), ("committer.email", FORBIDDEN)),
        )
        self._assert_no_forbidden_commit(h, "from author.email and committer.email")

    def test_identity_is_checked_in_the_environment_that_commits(self) -> None:
        """The identity that counts is the one of the commit, which Overseer makes in its own environment, not
        in the one of an agent whose HOME was replaced."""
        with tempfile.TemporaryDirectory() as other_home:
            h = IdentityHarness(
                self,
                global_gitconfig=f"[user]\n\tname = Dev\n\temail = {FORBIDDEN}\n",
                claude_extra_env={"HOME": other_home},
            )
            self._assert_no_forbidden_commit(h, "from the user's ~/.gitconfig, with another HOME for claude")

    def test_identity_that_git_cannot_determine_is_not_approved(self) -> None:
        """With `user.useConfigOnly` and no e-mail configured git has no identity to check: the
        guard stops the turn instead of assuming that it is allowed."""
        h = IdentityHarness(self, repo_config=(("user.useConfigOnly", "true"),))
        self.assertEqual(h.commit_emails_after_one_step(), [])
        self.assertEqual(h.calls, [], "an agent ran although the identity could not be checked")
        self.assertIn("forbidden_email_markers", h.out.getvalue())

    def test_allowed_identity_still_commits(self) -> None:
        h = IdentityHarness(self, repo_config=(("user.email", PERSONAL),))
        commits = h.commit_emails_after_one_step()
        self.assertEqual(len(commits), 1, h.out.getvalue())
        self.assertIn(f"author={PERSONAL} committer={PERSONAL}", commits[0])


if __name__ == "__main__":
    unittest.main()
