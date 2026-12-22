"""Preflight checks for installed CLI binaries, Git repository, and optional account isolation."""

from __future__ import annotations

import dataclasses
import os
import pathlib
import shutil
import subprocess
from typing import Dict, List, Optional

from .config import OverseerConfig


@dataclasses.dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    fatal: bool = True


@dataclasses.dataclass
class PreflightReport:
    repo_root: pathlib.Path
    checks: List[CheckResult]
    provider_env: Dict[str, Dict[str, str]]

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks if c.fatal)

    def provider_ok(self, provider: str) -> bool:
        by_name = {c.name: c for c in self.checks}
        prov_check = by_name.get(f"provider_{provider}")
        return bool(prov_check is not None and prov_check.ok)

    def to_dict(self) -> Dict[str, object]:
        return {
            "ok": self.ok,
            "repo_root": str(self.repo_root),
            "checks": [dataclasses.asdict(c) for c in self.checks],
        }


def build_provider_env(
    provider: str,
    config: OverseerConfig,
    *,
    base_env: Optional[Dict[str, str]] = None,
    home_dir: Optional[pathlib.Path] = None,
) -> Dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    env["CLAUDE_CONFIG_DIR"] = str(config.claude_config_dir(home_dir=home_dir, env=env))
    env["CODEX_HOME"] = str(config.codex_home_dir(home_dir=home_dir, env=env))
    env["OVERSEER_REPO_ROOT"] = str(config.repo_root)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    pset = config.providers.get(provider)
    if pset and pset.extra_env:
        env.update(pset.extra_env)
    return env


def _check_git_repo(config: OverseerConfig, env: Dict[str, str]) -> CheckResult:
    git_bin = shutil.which("git", path=env.get("PATH")) or shutil.which("git") or "git"
    proc = subprocess.run(
        [git_bin, "-C", str(config.repo_root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        return CheckResult("git_repo", False, f"not a git repository: {config.repo_root}", fatal=False)

    if config.forbidden_email_markers:
        em = subprocess.run(
            [git_bin, "-C", str(config.repo_root), "config", "--get", "user.email"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        email = em.stdout.strip().lower()
        for marker in config.forbidden_email_markers:
            if marker.lower() in email:
                return CheckResult(
                    "git_repo",
                    False,
                    f"git user.email '{email}' matches forbidden marker '{marker}'",
                    fatal=True,
                )
    return CheckResult("git_repo", True, f"git repo ok ({config.repo_root})")


def _check_binary(provider: str, binary_name: str, config: OverseerConfig, env: Dict[str, str]) -> CheckResult:
    pset = config.providers.get(provider)
    if pset and not pset.enabled:
        return CheckResult(f"provider_{provider}", False, "disabled in config", fatal=False)
    exe = (pset.binary if pset and pset.binary else binary_name)
    found = shutil.which(exe, path=env.get("PATH"))
    if not found:
        return CheckResult(f"provider_{provider}", False, f"binary '{exe}' not found in PATH", fatal=False)
    return CheckResult(f"provider_{provider}", True, f"ready ({found})", fatal=False)


def run_preflight(
    config: OverseerConfig,
    *,
    base_env: Optional[Dict[str, str]] = None,
    home_dir: Optional[pathlib.Path] = None,
) -> PreflightReport:
    envs = {
        prov: build_provider_env(prov, config, base_env=base_env, home_dir=home_dir)
        for prov in ("claude", "codex", "antigravity")
    }
    checks: List[CheckResult] = [
        _check_git_repo(config, envs["claude"]),
        _check_binary("claude", "claude", config, envs["claude"]),
        _check_binary("codex", "codex", config, envs["codex"]),
        _check_binary("antigravity", "agy", config, envs["antigravity"]),
    ]
    any_provider = any(c.ok for c in checks if c.name.startswith("provider_"))
    checks.append(
        CheckResult(
            "any_provider",
            any_provider,
            "at least one agent CLI available" if any_provider else "no agent CLI found in PATH (install claude, codex, or agy)",
            fatal=True,
        )
    )
    return PreflightReport(repo_root=config.repo_root, checks=checks, provider_env=envs)
