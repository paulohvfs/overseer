"""Project and environment configuration loader for Overseer."""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
from typing import Any, Dict, List, Optional, Tuple


CONFIG_FILENAMES = ("overseer.json", ".overseer.json")


@dataclasses.dataclass
class ProviderSettings:
    enabled: bool = True
    config_dir: str = ""
    home_dir: str = ""
    binary: str = ""
    extra_env: Dict[str, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class OverseerConfig:
    repo_root: pathlib.Path
    project_name: str = ""
    state_file: str = ""
    verify_command: str = ""
    default_branch: str = "main"
    auto_commit: bool = True
    auto_push: bool = False
    run_verify: bool = True
    cross_review: bool = True
    five_hour_limit_pct: float = 80.0
    weekly_limit_pct: float = 90.0
    provider_timeout_seconds: int = 1800
    rate_limit_cooldown_seconds: float = 1800.0
    max_consecutive_failures: int = 2
    forbidden_email_markers: Tuple[str, ...] = ()
    decisions_dir: str = ""
    decisions_port: int = 4789
    agent_files: Dict[str, str] = dataclasses.field(default_factory=dict)
    providers: Dict[str, ProviderSettings] = dataclasses.field(default_factory=dict)

    def __post_init__(self) -> None:
        self.repo_root = self.repo_root.resolve()
        if not self.project_name:
            self.project_name = self.repo_root.name or "workspace"
        self.providers.setdefault("claude", ProviderSettings(enabled=True, binary="claude"))
        self.providers.setdefault("codex", ProviderSettings(enabled=True, binary="codex"))
        self.providers.setdefault("antigravity", ProviderSettings(enabled=True, binary="agy"))

    def claude_config_dir(self, home_dir: Optional[pathlib.Path] = None, env: Optional[Dict[str, str]] = None) -> pathlib.Path:
        source_env = os.environ if env is None else env
        home = (home_dir or pathlib.Path.home()).resolve()
        raw = (
            source_env.get("CLAUDE_CONFIG_DIR", "").strip()
            or self.providers.get("claude", ProviderSettings()).config_dir.strip()
        )
        if raw:
            return pathlib.Path(os.path.expanduser(raw)).resolve()
        return (home / ".claude").resolve()

    def codex_home_dir(self, home_dir: Optional[pathlib.Path] = None, env: Optional[Dict[str, str]] = None) -> pathlib.Path:
        source_env = os.environ if env is None else env
        home = (home_dir or pathlib.Path.home()).resolve()
        raw = (
            source_env.get("CODEX_HOME", "").strip()
            or self.providers.get("codex", ProviderSettings()).home_dir.strip()
        )
        if raw:
            return pathlib.Path(os.path.expanduser(raw)).resolve()
        return (home / ".codex").resolve()

    def state_dir(self) -> pathlib.Path:
        return self.repo_root / ".overseer"


def _parse_providers(raw: Any) -> Dict[str, ProviderSettings]:
    out: Dict[str, ProviderSettings] = {}
    if not isinstance(raw, dict):
        return out
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        out[str(name)] = ProviderSettings(
            enabled=bool(cfg.get("enabled", True)),
            config_dir=str(cfg.get("config_dir", "")),
            home_dir=str(cfg.get("home_dir", "")),
            binary=str(cfg.get("binary", "")),
            extra_env={str(k): str(v) for k, v in (cfg.get("extra_env") or {}).items()},
        )
    return out


def load_config(repo_root: pathlib.Path) -> OverseerConfig:
    """Loads overseer.json / .overseer.json from repo_root if present, else returns sensible defaults."""
    root = repo_root.resolve()
    data: Dict[str, Any] = {}
    for filename in CONFIG_FILENAMES:
        candidate = root / filename
        if candidate.is_file():
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
            break

    markers: List[str] = [str(m).strip() for m in (data.get("forbidden_email_markers") or []) if str(m).strip()]
    return OverseerConfig(
        repo_root=root,
        project_name=str(data.get("project_name", "")).strip(),
        state_file=str(data.get("state_file", "")).strip(),
        verify_command=str(data.get("verify_command", "")).strip(),
        default_branch=str(data.get("default_branch", "main")).strip() or "main",
        auto_commit=bool(data.get("auto_commit", True)),
        auto_push=bool(data.get("auto_push", False)),
        run_verify=bool(data.get("run_verify", True)),
        cross_review=bool(data.get("cross_review", True)),
        five_hour_limit_pct=float(data.get("five_hour_limit_pct", 80.0)),
        weekly_limit_pct=float(data.get("weekly_limit_pct", 90.0)),
        provider_timeout_seconds=int(data.get("provider_timeout_seconds", 1800)),
        rate_limit_cooldown_seconds=float(data.get("rate_limit_cooldown_seconds", 1800.0)),
        max_consecutive_failures=int(data.get("max_consecutive_failures", 2)),
        forbidden_email_markers=tuple(markers),
        decisions_dir=str(data.get("decisions_dir", "")).strip(),
        decisions_port=int(data.get("decisions_port", 4789)),
        agent_files={str(k): str(v) for k, v in (data.get("agent_files") or {}).items()},
        providers=_parse_providers(data.get("providers")),
    )
