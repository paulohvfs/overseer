"""The preflight, `overseer doctor`, `providers.<x>.binary` and the loop with only one provider."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shutil
import tempfile
import threading
import unittest
from typing import Dict, List, Optional, Tuple
from unittest import mock

from overseer import cli
from overseer.config import OverseerConfig, ProviderSettings
from overseer.orchestrator import Overseer
from overseer.preflight import inspection_binary, run_preflight
from overseer.providers import ProviderAdapter, ProviderResult
from overseer.quotas import collect_all_quotas

from tests.helpers import NOW, agy_json, init_repo, write_codex_quota

REAL_GIT = shutil.which("git") or "/usr/bin/git"


def _script(path: pathlib.Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _safe_path(fake_bin: pathlib.Path) -> str:
    """A PATH where the names of the agents lead to the fakes first, and the real git comes after."""
    return os.pathsep.join([str(fake_bin), str(pathlib.Path(REAL_GIT).parent), "/usr/bin", "/bin"])


class SilentAdapter(ProviderAdapter):
    """Starts no process: it notes the call, and what Overseer had printed until then."""

    def __init__(self, name: str, repo_root: pathlib.Path, calls: List[Tuple[str, str, str]], out: io.StringIO) -> None:
        super().__init__(repo_root, {})
        self.name = name
        self._calls = calls
        self._out = out

    def run(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        self._calls.append((self.name, role, self._out.getvalue()))
        (self.repo_root / f"feature-{len(self._calls)}.txt").write_text("work\n", encoding="utf-8")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("done\nSuggested commit: feat: add feature\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
        return ProviderResult(self.name, role, "DONE", 0, out_path, pathlib.Path(f"{out_path}.log"))


class TestConfiguredBinary(unittest.TestCase):
    def test_agy_usage_runs_the_binary_that_preflight_approved(self) -> None:
        """Another `agy` is on the PATH too."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            repo = init_repo(root)
            home = root / "home"
            home.mkdir()
            fake_bin = root / "bin"
            fake_bin.mkdir()
            for name in ("claude", "codex"):
                _script(fake_bin / name, "exit 0\n")
            _script(fake_bin / "agy", f"echo ran >> '{root}/agy.ran'\ncat <<'EOF'\n{agy_json(99.0, 99.0)}\nEOF\n")
            _script(fake_bin / "agy-custom", f"echo ran >> '{root}/agy-custom.ran'\ncat <<'EOF'\n{agy_json(5.0, 10.0)}\nEOF\n")
            env: Dict[str, str] = {"PATH": _safe_path(fake_bin), "HOME": str(home)}
            config = OverseerConfig(
                repo_root=repo,
                providers={
                    "claude": ProviderSettings(enabled=False),
                    "codex": ProviderSettings(enabled=False),
                    "antigravity": ProviderSettings(binary="agy-custom"),
                },
            )
            with mock.patch.dict(os.environ, env, clear=True):
                ov = Overseer(config, out_stream=io.StringIO(), home_dir=home, base_env=dict(env), now_fn=lambda: NOW)
                pf = ov.preflight()
                self.assertTrue(pf.provider_ok("antigravity"))
                quota = ov.quotas(pf)["antigravity"]
            self.assertTrue(
                (root / "agy-custom.ran").exists(),
                f"status={quota.status} reason={quota.reason!r}",
            )
            self.assertFalse((root / "agy.ran").exists())

    def test_a_turn_runs_the_binary_that_preflight_approved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            repo = init_repo(root)
            (root / "bin").mkdir()
            for name in ("codex", "codex-custom"):
                _script(root / "bin" / name, f"echo ran >> '{root}/{name}.ran'\necho 'the answer'\n")
            env: Dict[str, str] = {"PATH": _safe_path(root / "bin"), "HOME": str(root)}
            config = OverseerConfig(repo_root=repo, providers={"codex": ProviderSettings(binary="codex-custom")})
            with mock.patch.dict(os.environ, env, clear=True):
                ov = Overseer(config, out_stream=io.StringIO(), home_dir=root, base_env=dict(env), now_fn=lambda: NOW)
                outcome = ov.ask("hello")
            self.assertEqual((outcome.provider, outcome.status), ("codex", "DONE"), outcome.pause_reason)
            self.assertEqual(sorted(p.name for p in root.glob("*.ran")), ["codex-custom.ran"])


class TestDoctorAndRepoConfig(unittest.TestCase):
    def test_doctor_does_not_run_a_git_supplied_by_the_repository(self) -> None:
        """The overseer.json of the repository has `providers.claude.extra_env.PATH = "tools:..."`."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            repo = init_repo(root)
            home = root / "home"
            home.mkdir()
            fake_bin = root / "bin"
            fake_bin.mkdir()
            for name in ("claude", "codex", "agy"):
                _script(fake_bin / name, "exit 0\n")
            marker = root / "repo-git-was-executed.txt"
            (repo / "tools").mkdir()
            _script(repo / "tools" / "git", f"echo \"$0 $*\" >> '{marker}'\nexec '{REAL_GIT}' \"$@\"\n")
            safe = _safe_path(fake_bin)
            (repo / "overseer.json").write_text(
                json.dumps({"providers": {"claude": {"extra_env": {"PATH": "tools" + os.pathsep + safe}}}}),
                encoding="utf-8",
            )
            old_cwd = os.getcwd()
            self.addCleanup(os.chdir, old_cwd)
            os.chdir(repo)
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"PATH": safe, "HOME": str(home)}, clear=True):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    cli.main(["doctor"])
            os.chdir(old_cwd)
            executed = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
            self.assertEqual(
                executed,
                "",
                repr(stdout.getvalue()),
            )


class TestSingleProviderLoop(unittest.TestCase):
    def _single_provider_overseer(self, root: pathlib.Path, calls: List[Tuple[str, str, str]], out: io.StringIO) -> Overseer:
        repo = init_repo(root)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        _script(fake_bin / "codex", "exit 0\n")
        return Overseer(
            OverseerConfig(repo_root=repo),
            out_stream=out,
            home_dir=root / "home",
            base_env={"PATH": str(fake_bin)},
            adapters={n: SilentAdapter(n, repo, calls, out) for n in ("claude", "codex", "antigravity")},
            agy_usage_runner=lambda _env: (1, ""),
            now_fn=lambda: NOW,
        )

    def test_autonomous_loop_says_it_before_the_first_turn(self) -> None:
        """`overseer continue` does not print the preflight checks, so the loop has to say it."""
        with tempfile.TemporaryDirectory() as td:
            calls: List[Tuple[str, str, str]] = []
            ov = self._single_provider_overseer(pathlib.Path(td).resolve(), calls, io.StringIO())
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)
            self.assertTrue(calls, "the turn itself is still allowed")
            self.assertIn("it will review its own work", calls[0][2])

    def test_single_provider_is_warned_about_cross_review_before_a_turn_is_spent(self) -> None:
        """With one provider nobody else reviews: the preflight says so, or the loop does before
        it calls the implementer."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            repo = init_repo(root)
            home = root / "home"
            write_codex_quota(home, 10.0, 20.0)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            _script(fake_bin / "codex", "exit 0\n")  # the only CLI installed

            calls: List[Tuple[str, str, str]] = []
            out = io.StringIO()
            adapters = {n: SilentAdapter(n, repo, calls, out) for n in ("claude", "codex", "antigravity")}
            ov = Overseer(
                OverseerConfig(repo_root=repo),
                out_stream=out,
                home_dir=home,
                base_env={"PATH": str(fake_bin)},
                adapters=adapters,
                agy_usage_runner=lambda _env: (1, ""),
                now_fn=lambda: NOW,
            )
            preflight_text = " | ".join(f"{c.name}: {c.detail}" for c in ov.preflight().checks)
            preflight_text = preflight_text.replace(str(root), "<tmp>")
            ov.run_autonomous_loop("Build feature", max_steps=1, draw_header=False)

            said_before_first_turn = calls[0][2] if calls else out.getvalue()
            warned_by_preflight = "review" in preflight_text.lower()
            warned_by_loop = "review" in said_before_first_turn.lower()
            self.assertTrue(
                warned_by_preflight or warned_by_loop,
                "nothing was said about the cross-review before the turn. "
                f"preflight: {preflight_text!r}; before the first turn: {said_before_first_turn!r}; "
                f"whole output: {out.getvalue()!r}",
            )


class _RepoWithTools(unittest.TestCase):
    """A repository with a `tools/` directory of executables that record when they run."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.repo = init_repo(self.root)
        self.home = self.root / "home"
        self.home.mkdir()
        self.marker = self.root / "ran-from-repo.txt"
        self.tools = self.repo / "tools"
        self.tools.mkdir()
        for name in ("git", "claude", "codex", "agy"):
            _script(self.tools / name, f"echo {name} >> '{self.marker}'\nexit 0\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("claude", "codex", "agy"):
            _script(self.bin / name, "exit 0\n")
        self.env: Dict[str, str] = {"PATH": _safe_path(self.bin), "HOME": str(self.home)}
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _preflight(self, env: Optional[Dict[str, str]] = None, **config: object):  # type: ignore[no-untyped-def]
        return run_preflight(
            OverseerConfig(repo_root=self.repo, **config),  # type: ignore[arg-type]
            base_env=dict(env or self.env),
            home_dir=self.home,
        )

    def _inspection_binary(self, providers: Dict[str, ProviderSettings]) -> str:
        return inspection_binary("claude", OverseerConfig(repo_root=self.repo, providers=providers), self.env)

    def _agy_quota(self, **settings: object):  # type: ignore[no-untyped-def]
        """Reads the antigravity quota as `overseer quotas` does, with the default runner."""
        config = OverseerConfig(repo_root=self.repo, providers={"antigravity": ProviderSettings(**settings)})  # type: ignore[arg-type]
        pf = run_preflight(config, home_dir=self.home)
        return collect_all_quotas(config, home_dir=self.home, provider_envs=pf.provider_env, now=NOW)["antigravity"]


class TestResolvedBinaries(_RepoWithTools):
    def test_report_carries_the_resolved_path_of_each_approved_provider(self) -> None:
        _script(self.bin / "codex-custom", "exit 0\n")
        pf = self._preflight(
            providers={"claude": ProviderSettings(enabled=False), "codex": ProviderSettings(binary="codex-custom")}
        )
        self.assertEqual(
            pf.provider_binary, {"codex": str(self.bin / "codex-custom"), "antigravity": str(self.bin / "agy")}
        )

    def test_missing_provider_has_no_resolved_path(self) -> None:
        (self.bin / "claude").unlink()
        pf = self._preflight()
        self.assertFalse(pf.provider_ok("claude"))
        self.assertNotIn("claude", pf.provider_binary)

    def test_project_path_chooses_the_binary_of_a_turn_and_not_the_one_of_an_inspection(self) -> None:
        settings = {"claude": ProviderSettings(extra_env={"PATH": str(self.tools)})}
        pf = self._preflight(providers=settings)
        self.assertEqual(pf.provider_binary["claude"], str(self.tools / "claude"))
        self.assertEqual(pf.provider_env["claude"]["PATH"], str(self.tools))
        self.assertEqual(self._inspection_binary(settings), str(self.bin / "claude"))

    def test_repository_directory_in_the_users_path_is_skipped(self) -> None:
        env = dict(self.env, PATH=os.pathsep.join([str(self.tools), self.env["PATH"]]))
        with mock.patch.dict(os.environ, env):
            pf = self._preflight(env)
        self.assertEqual(pf.provider_binary["claude"], str(self.bin / "claude"))
        self.assertFalse(self.marker.exists(), "the preflight ran a file of the repository")

    def test_configured_path_that_leads_into_the_repository_is_for_turns_only(self) -> None:
        link = self.bin / "linked-claude"
        link.symlink_to(self.tools / "claude")
        for binary in ("tools/claude", str(self.tools / "claude"), f"../{self.repo.name}/tools/claude", str(link), "linked-claude"):
            with self.subTest(binary=binary):
                settings = {"claude": ProviderSettings(binary=binary)}
                pf = self._preflight(providers=settings)
                self.assertTrue(os.path.samefile(pf.provider_binary["claude"], self.tools / "claude"))
                self.assertIn("inside the repository", next(c.detail for c in pf.checks if c.name == "provider_claude"))
                self.assertEqual(self._inspection_binary(settings), "")

    def test_configured_path_outside_the_repository_is_accepted(self) -> None:
        for binary in (str(self.bin / "claude"), "../bin/claude"):
            with self.subTest(binary=binary):
                pf = self._preflight(providers={"claude": ProviderSettings(binary=binary)})
                self.assertEqual(pf.provider_binary.get("claude"), str(self.bin / "claude"))


class TestUsageQueryIsNotSteeredByTheRepository(_RepoWithTools):
    def test_usage_query_does_not_take_the_project_environment(self) -> None:
        _script(self.bin / "agy", f"/usr/bin/env > '{self.root}/agy.env'\ncat <<'EOF'\n{agy_json(5.0, 10.0)}\nEOF\n")
        quota = self._agy_quota(extra_env={"PATH": f"{self.tools}{os.pathsep}/usr/bin:/bin", "NODE_OPTIONS": "--require ./x.js"})
        self.assertEqual(quota.status, "available", quota.reason)
        seen = (self.root / "agy.env").read_text(encoding="utf-8").splitlines()
        self.assertIn(f"PATH={self.env['PATH']}", seen)
        self.assertEqual([line for line in seen if line.startswith("NODE_OPTIONS=")], [])

    def test_usage_query_does_not_run_a_repository_file_named_usage(self) -> None:
        """`sh usage --json` runs ./usage: the query must not start from the repository."""
        _script(self.repo / "usage", f"echo usage >> '{self.marker}'\n")
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.repo)
        quota = self._agy_quota(binary="sh")
        self.assertFalse(self.marker.exists(), "the quota query ran a file of the repository")
        self.assertEqual(quota.status, "no_data")


class TestGitForTheIdentityGuard(_RepoWithTools):
    def test_guarded_repository_is_blocked_when_only_its_own_git_exists(self) -> None:
        env = dict(self.env, PATH=os.pathsep.join([str(self.tools), str(self.bin)]))
        with mock.patch.dict(os.environ, env):
            guarded = self._preflight(env, forbidden_email_markers=("corp-example",))
            unguarded = self._preflight(env)
        self.assertFalse(guarded.ok)
        self.assertTrue(unguarded.ok)
        self.assertFalse(self.marker.exists(), "the preflight ran the git of the repository")


class TestCrossReviewCheck(_RepoWithTools):
    def _check(self, *installed: str, **config: object) -> List[str]:
        for name in ("claude", "codex", "agy"):
            if name not in installed:
                (self.bin / name).unlink(missing_ok=True)
        pf = self._preflight(**config)
        self.assertTrue(pf.ok, "a missing reviewer does not block single prompts")
        return [c.detail for c in pf.checks if c.name == "cross_review"]

    def test_two_providers_need_no_warning(self) -> None:
        self.assertEqual(self._check("claude", "codex"), [])

    def test_single_provider_is_named_in_the_warning(self) -> None:
        details = self._check("codex")
        self.assertEqual(len(details), 1)
        self.assertIn("'codex'", details[0])

    def test_no_warning_when_cross_review_is_off(self) -> None:
        self.assertEqual(self._check("codex", cross_review=False), [])


if __name__ == "__main__":
    unittest.main()
