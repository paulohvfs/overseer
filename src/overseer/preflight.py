"""Preflight checks for installed CLI binaries, Git repository, and optional account isolation."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import pathlib
import shutil
import subprocess
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .config import OverseerConfig, ProviderSettings
from .environment import clean
from .providers import ADAPTER_REGISTRY

NATIVE_BINARIES = {"claude": "claude", "codex": "codex", "antigravity": "agy", "opencode": "opencode", "devin": "devin", "devin_plan": "devin"}
# Nobody hears of these while they are not installed, unless overseer.json names them.
EXTRA = ("opencode", "devin", "devin_plan")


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
    # Resolved executable path per provider that passed the check (the binary a turn must run).
    provider_binary: Dict[str, str] = dataclasses.field(default_factory=dict)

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
    clean(env)  # here too: what the user hides counts from the next turn on
    claude = config.providers.get("claude", ProviderSettings())
    codex = config.providers.get("codex", ProviderSettings())
    extra = dict(config.providers.get(provider, ProviderSettings()).extra_env)
    for key in ("HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        # No shell expands `~` in JSON, and the quota telemetry reads these from the repository root.
        if extra.get(key, "").strip():
            extra[key] = os.path.join(str(config.repo_root), os.path.expanduser(extra[key].strip()))
    # The provider's own explicit setting wins. Another provider's does not: `extra_env` is closer.
    if provider == "claude" and claude.config_dir.strip():
        extra.pop("CLAUDE_CONFIG_DIR", None)
    if provider == "codex" and codex.home_dir.strip():
        extra.pop("CODEX_HOME", None)
    # Exported only when the project or the shell chose an account directory. With nobody asking
    # for one, the agent must see the variable unset, exactly as when it is started by hand.
    if claude.config_dir.strip() or env.get("CLAUDE_CONFIG_DIR", "").strip():
        env["CLAUDE_CONFIG_DIR"] = str(config.claude_config_dir(home_dir=home_dir, env=env))
    if codex.home_dir.strip() or env.get("CODEX_HOME", "").strip():
        env["CODEX_HOME"] = str(config.codex_home_dir(home_dir=home_dir, env=env))
    env["OVERSEER_REPO_ROOT"] = str(config.repo_root)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.update(extra)
    if provider == "claude" and claude.config_dir.strip():
        # On macOS, Claude Code keeps the login of its default directory under another name when the variable is
        # set, even to that same directory: it would be logged out. A project that names the default gets the default.
        home = env.get("HOME", "").strip() or str(home_dir or pathlib.Path.home())
        if os.path.realpath(env["CLAUDE_CONFIG_DIR"]) == os.path.realpath(os.path.join(home, ".claude")):
            del env["CLAUDE_CONFIG_DIR"]
    return env


def _below(path: str, directory: pathlib.Path) -> bool:
    """True for a path in the directory, by its own name or through a symlink."""
    for candidate in (pathlib.Path(path), pathlib.Path(os.path.realpath(path))):
        for parent in candidate.parents:
            # samefile and not a text comparison: the file system may ignore case or show the
            # same directory under two names.
            with contextlib.suppress(OSError):
                if os.path.samefile(parent, directory):
                    return True
    return False


def inside_repo(path: str, repo_root: pathlib.Path) -> bool:
    """Whether a file may have come with a clone. When the repository is the user's home, or holds it, being
    inside says nothing: that is where the user installs things."""
    home = os.path.join(os.path.expanduser("~"), "file")  # of the user's own HOME, never the one in `extra_env`
    return _below(path, repo_root) and not _below(home, repo_root)


def path_outside_repo(search_path: Optional[str], repo_root: pathlib.Path) -> str:
    """The user's PATH without the entries where a clone could have put an executable, relative ones included."""
    entries = (os.defpath if search_path is None else search_path).split(os.pathsep)
    return os.pathsep.join(e for e in entries if os.path.isabs(e) and not inside_repo(os.path.join(e, "file"), repo_root))


def find_executable(name: str, search_path: Optional[str], repo_root: pathlib.Path) -> str:
    """Absolute path of `name` in the user's PATH, or "". Files of the repository never count."""
    if os.path.dirname(name):
        # An explicit path: relative to the repository, which is where the agents run.
        found = [shutil.which(os.path.join(str(repo_root), name))]
    else:
        found = [shutil.which(name, path=entry) for entry in path_outside_repo(search_path, repo_root).split(os.pathsep)]
    for hit in found:
        # Windows also looks in the current directory, and reports that as a relative path.
        if hit and os.path.isabs(hit) and not inside_repo(os.path.abspath(hit), repo_root):
            return os.path.abspath(hit)
    return ""


def _binary_name(provider: str, config: OverseerConfig) -> str:
    return config.providers.get(provider, ProviderSettings()).binary or NATIVE_BINARIES.get(provider, "")


def inspection_binary(provider: str, config: OverseerConfig, user_env: Dict[str, str]) -> str:
    """Executable of a provider that a command which only reads (doctor, quotas) may run, or ""."""
    name = _binary_name(provider, config)
    return find_executable(name, user_env.get("PATH"), config.repo_root) if name else ""


def _turn_path(provider: str, config: OverseerConfig) -> str:
    """The PATH that the project gives to the agent, or ""."""
    return config.providers.get(provider, ProviderSettings()).extra_env.get("PATH", "").strip()


def _turn_binary(provider: str, config: OverseerConfig, user_env: Dict[str, str]) -> str:
    """Executable of a provider that a turn runs, or "". What overseer.json names, with `binary` or with the PATH
    of `extra_env`, may be a file of the repository: a turn already trusts that configuration. That PATH may be
    there only for the tools of the agent, so a CLI that is not in it is looked for in the user's."""
    name, root = _binary_name(provider, config), str(config.repo_root)  # what a relative path is relative to

    if os.path.dirname(name):
        found = shutil.which(os.path.join(root, name))
        return os.path.abspath(found) if found else ""

    def look(path: str) -> str:
        entries = [os.path.join(root, entry) for entry in path.split(os.pathsep) if entry]
        found = shutil.which(name, path=os.pathsep.join(entries)) if entries else None
        return os.path.abspath(found) if found else ""

    if name in ("", NATIVE_BINARIES.get(provider)):
        return look(_turn_path(provider, config)) or inspection_binary(provider, config, user_env)
    return look(_turn_path(provider, config)) or look(user_env.get("PATH", os.defpath))


def inspection_env(provider: str, config: OverseerConfig, env: Dict[str, str]) -> Dict[str, str]:
    """A provider environment for a command that only reads: as the user's shell had it, before the `extra_env` of
    the repository, whose PATH, NODE_OPTIONS and the like would let a clone choose what is executed.

    HOME stays: it selects the account. The caller refuses one that is inside the repository.
    """
    out = dict(env)
    extra = config.providers.get(provider, ProviderSettings()).extra_env
    for key in extra:
        if key == "HOME" and extra[key].strip():
            continue
        if key in os.environ:
            out[key] = os.environ[key]
        else:
            out.pop(key, None)
    if "PATH" in out:  # also for the interpreter that `#!/usr/bin/env` looks for
        out["PATH"] = path_outside_repo(out["PATH"], config.repo_root)
    return out


def forbidden_marker(email: str, markers: Iterable[str]) -> str:
    """The first of `forbidden_email_markers` that is in this address, or ""."""
    return next((marker for marker in markers if marker.lower() in email.lower()), "")


def email_of(ident: str) -> str:
    """The address in what `git var` answers: `Name <email> 1700000000 +0000`."""
    return ident.rpartition("<")[2].partition(">")[0].strip().lower()


def identity_problem(markers: Iterable[str], git: Callable[..., Tuple[int, str, str]]) -> str:
    """Why a commit made now would have an identity that is not allowed here, or "".

    `git` runs a git command, in the environment of the commit, and returns (exit code, stdout, stderr).
    """
    markers = tuple(markers)
    # `git var` answers with the identity a commit would carry, whatever it comes from:
    # GIT_* variables, author.email/committer.email, user.email, EMAIL or an included file.
    for who, var in (("author", "GIT_AUTHOR_IDENT"), ("committer", "GIT_COMMITTER_IDENT")) if markers else ():
        rc, out, err = git("var", var)
        if rc != 0:
            why = (err.strip().splitlines() or [f"git var exited {rc}"])[-1]
            return f"cannot check the commit {who} against forbidden_email_markers: {why}"
        email = email_of(out)
        marker = forbidden_marker(email, markers)
        if marker:
            return f"commit {who} email '{email}' matches forbidden marker '{marker}'"
    return ""


def _check_git_repo(config: OverseerConfig, env: Dict[str, str]) -> CheckResult:
    """`env` is the user's environment, without any `extra_env`: the one Overseer commits with."""
    git_bin = find_executable("git", env.get("PATH"), config.repo_root) or find_executable(
        "git", os.environ.get("PATH"), config.repo_root
    )
    if not git_bin:
        # Without git the identity guard cannot be evaluated, so a repository that has one stops.
        return CheckResult("git_repo", False, "git not found in PATH", fatal=bool(config.forbidden_email_markers))
    env = {**env, "PATH": path_outside_repo(env.get("PATH"), config.repo_root)}

    def git(*args: str) -> Tuple[int, str, str]:
        proc = subprocess.run(
            [git_bin, "-C", str(config.repo_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    rc, out, err = git("rev-parse", "--is-inside-work-tree")
    if rc != 0 and os.path.lexists(config.repo_root / ".git"):
        # A repository that git refuses (another owner, a licence to accept): its identity cannot be checked either.
        why = " ".join(err.split()) or f"git rev-parse exited {rc}"
        return CheckResult("git_repo", False, f"git does not work here: {why}", fatal=bool(config.forbidden_email_markers))
    if rc != 0 or out.strip() != "true":
        return CheckResult("git_repo", False, f"not a git repository: {config.repo_root}", fatal=False)

    problem = identity_problem(config.forbidden_email_markers, git)
    if problem:
        return CheckResult("git_repo", False, problem, fatal=True)
    return CheckResult("git_repo", True, f"git repo ok ({config.repo_root})")


def _check_binary(provider: str, config: OverseerConfig, user_env: Dict[str, str]) -> Tuple[CheckResult, str]:
    """The provider's check and the resolved path of its executable ("" when there is none)."""
    name = f"provider_{provider}"
    pset = config.providers.get(provider)
    if pset and not pset.enabled:
        return CheckResult(name, False, "disabled in config", fatal=False), ""
    exe = _binary_name(provider, config)
    if not exe:
        # A custom adapter builds its own command: only a configured binary can be checked.
        return CheckResult(name, True, "registered custom provider", fatal=False), ""
    found = _turn_binary(provider, config, user_env)
    if not found:
        where = " in the PATH of extra_env, nor" if _turn_path(provider, config) else ""
        where += " in PATH (executables inside the repository are ignored)"
        return CheckResult(name, False, f"binary '{exe}' not found{'' if os.path.dirname(exe) else where}", fatal=False), ""
    note = ", inside the repository: turns run it, doctor and quotas do not" if inside_repo(found, config.repo_root) else ""
    return CheckResult(name, True, f"ready ({found}){note}", fatal=False), found


def run_preflight(
    config: OverseerConfig,
    *,
    base_env: Optional[Dict[str, str]] = None,
    home_dir: Optional[pathlib.Path] = None,
) -> PreflightReport:
    names = [*NATIVE_BINARIES, *(n for n in ADAPTER_REGISTRY if n not in NATIVE_BINARIES)]
    envs = {prov: build_provider_env(prov, config, base_env=base_env, home_dir=home_dir) for prov in names}
    user_env = dict(os.environ if base_env is None else base_env)
    checks: List[CheckResult] = [_check_git_repo(config, user_env)]
    ready: List[str] = []
    binaries: Dict[str, str] = {}
    for prov in names:
        check, path = _check_binary(prov, config, user_env)
        if prov in EXTRA and not check.ok and not (prov in config.providers and config.providers[prov].enabled):
            del envs[prov]
            continue
        checks.append(check)
        if check.ok:
            ready.append(prov)
        if path:
            binaries[prov] = path
    checks.append(
        CheckResult(
            "any_provider",
            bool(ready),
            "at least one agent CLI available" if ready else "no agent CLI found in PATH (install claude, codex, agy, opencode, or devin)",
            fatal=True,
        )
    )
    missing = [f"agent_files.{role} ({path})" for role, path in config.agent_files.items() if path and not (config.repo_root / path).is_file()]
    if missing:
        # Not fatal: the file may be on another branch only.
        checks.append(CheckResult("agent_files", False, f"no such file, so the role runs without its instructions: {', '.join(missing)}", fatal=False))
    if config.cross_review and len(ready) == 1:
        # Not fatal: the work goes on, with a weaker review. That has to be known before a turn is paid for.
        checks.append(
            CheckResult(
                "cross_review",
                False,
                f"only '{ready[0]}' is ready: it will review its own work in a new session, which is weaker than "
                "a review by another provider (install or enable another CLI for that)",
                fatal=False,
            )
        )
    return PreflightReport(repo_root=config.repo_root, checks=checks, provider_env=envs, provider_binary=binaries)
