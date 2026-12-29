"""Project and environment configuration loader for Overseer."""

from __future__ import annotations

import dataclasses
import difflib
import json
import math
import os
import pathlib
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .specialists import SPECIALISTS


CONFIG_FILENAMES = ("overseer.json", ".overseer.json")


class ConfigError(ValueError):
    """Raised when overseer.json exists but cannot be trusted (invalid JSON, unknown keys or invalid values)."""


def _reject_unknown(names: Iterable[str], known: Iterable[str], what: str) -> None:
    """A misspelled name would silently drop the setting (often a safety one) the user asked for."""
    valid = sorted(known)
    problems = []
    for name in names:
        if name in valid:
            continue
        close = difflib.get_close_matches(name, valid, n=1)
        hint = f"did you mean `{close[0]}`?" if close else f"valid: {', '.join(valid)}"
        problems.append(f"unknown {what} `{name}` ({hint})")
    if problems:
        raise ConfigError("; ".join(problems))


def _is_usable_text(value: Any) -> bool:
    """A NUL, or half of a surrogate pair, cannot go in a command, a path or an environment variable."""
    return isinstance(value, str) and "\0" not in value and not any("\ud800" <= char <= "\udfff" for char in value)


def _as_text(data: Dict[str, Any], key: str, default: str = "") -> str:
    value = data.get(key, default)
    if _is_usable_text(value):
        return value.strip()
    raise ConfigError(f"`{key}` must be a string, got {value!r}")


def _as_text_map(data: Dict[str, Any], key: str) -> Dict[str, str]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"`{key}` must be an object of strings, got {value!r}")
    for name, item in value.items():
        if not _is_usable_text(item) or not _is_usable_text(name):
            raise ConfigError(f"`{key}.{name}` must be a string, got {item!r}")
    return dict(value)


def _as_bool(data: Dict[str, Any], key: str, default: bool) -> bool:
    value = data.get(key, default)
    if isinstance(value, bool):
        return value
    raise ConfigError(f"`{key}` must be true or false, got {value!r}")


def _as_number(
    data: Dict[str, Any], key: str, default: float, *, minimum: float, maximum: Optional[float] = None
) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"`{key}` must be a number, got {value!r}")
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    # json accepts NaN and Infinity, and every comparison with NaN is false: such a limit never triggers.
    if not math.isfinite(number):
        raise ConfigError(f"`{key}` must be a finite number")
    if number < minimum:
        raise ConfigError(f"`{key}` must be >= {minimum:g}, got {value!r}")
    if maximum is not None and number > maximum:
        raise ConfigError(f"`{key}` must be <= {maximum:g}, got {value!r}")
    return number


def _inside_repo(root: pathlib.Path, key: str, value: str) -> str:
    """Checks a path that is read into prompts or written to; symlinks count by where they lead."""
    try:
        resolved = (root / value).resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise ConfigError(f"`{key}` is not a usable path: {exc}") from exc
    if resolved != root and root not in resolved.parents:
        raise ConfigError(f"`{key}` must stay inside the repository, but {value!r} leads to {resolved}")
    return value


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
    default_branch: str = "main"  # has no effect any more; older versions wrote it in every new file
    auto_commit: bool = True
    auto_push: bool = False
    run_verify: bool = True
    cross_review: bool = True
    five_hour_limit_pct: float = 80.0
    weekly_limit_pct: float = 90.0
    provider_timeout_seconds: int = 3600
    review_timeout_seconds: int = 1200
    verify_timeout_seconds: int = 1800
    rate_limit_cooldown_seconds: float = 1800.0
    max_consecutive_failures: int = 2
    forbidden_email_markers: Tuple[str, ...] = ()
    secrets_allowed_in: Tuple[str, ...] = ()  # files, folders and patterns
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
        if "devin" in self.providers:  # both are the same CLI
            self.providers.setdefault("devin_plan", self.providers["devin"])

    def claude_config_dir(self, home_dir: Optional[pathlib.Path] = None, env: Optional[Dict[str, str]] = None) -> pathlib.Path:
        configured = self.providers.get("claude", ProviderSettings()).config_dir
        return self._account_dir("claude", configured, "CLAUDE_CONFIG_DIR", ".claude", home_dir, env)

    def codex_home_dir(self, home_dir: Optional[pathlib.Path] = None, env: Optional[Dict[str, str]] = None) -> pathlib.Path:
        configured = self.providers.get("codex", ProviderSettings()).home_dir
        return self._account_dir("codex", configured, "CODEX_HOME", ".codex", home_dir, env)

    def _account_dir(
        self,
        provider: str,
        configured: str,
        variable: str,
        default_name: str,
        home_dir: Optional[pathlib.Path],
        env: Optional[Dict[str, str]],
    ) -> pathlib.Path:
        # What the repository says (the explicit setting, then the provider's `extra_env`, which
        # its agent also receives) wins over the ambient environment: that is what keeps a repo
        # pinned to its account no matter which shell Overseer is started from.
        extra = self.providers.get(provider, ProviderSettings()).extra_env
        pinned = configured.strip() or extra.get(variable, "").strip()
        if pinned:
            return self._from_repo_root(pinned)
        extra_home = extra.get("HOME", "").strip()
        if extra_home:
            return (self._from_repo_root(extra_home) / default_name).resolve()
        # A blank variable in `extra_env` unsets the one from the shell.
        source_env = os.environ if env is None else env
        raw = "" if variable in extra else source_env.get(variable, "").strip()
        if raw:
            return pathlib.Path(os.path.expanduser(raw)).resolve()
        return ((home_dir or pathlib.Path.home()) / default_name).resolve()

    def _from_repo_root(self, value: str) -> pathlib.Path:
        # A relative path in overseer.json means the same account from every working directory.
        return (self.repo_root / os.path.expanduser(value)).resolve()

    def state_dir(self) -> pathlib.Path:
        return self.repo_root / ".overseer"


# Derived from the dataclasses so that a new setting is never reported as unknown.
_CONFIG_KEYS = frozenset(f.name for f in dataclasses.fields(OverseerConfig)) - {"repo_root"}
_PROVIDER_KEYS = frozenset(f.name for f in dataclasses.fields(ProviderSettings))
# The only provider that reads each account directory setting.
_ACCOUNT_KEY_OWNER = {"config_dir": "claude", "home_dir": "codex"}


def _parse_extra_env(cfg: Dict[str, Any]) -> Dict[str, str]:
    extra = _as_text_map(cfg, "extra_env")
    for name, value in extra.items():
        if not name or "=" in name or "\0" in name + value:
            raise ConfigError(f"`extra_env` has an invalid environment variable: {name!r}")
        # OVERSEER_* are the user's own switches; from the repository they could lift the review sandbox.
        if name.upper().startswith("OVERSEER_"):
            raise ConfigError(f"`extra_env` cannot set `{name}`: OVERSEER_* variables come only from your environment")
    return extra


def _reject_misplaced_account_key(provider: str, cfg: Dict[str, Any]) -> None:
    """Accepted where nothing reads it, the key would leave the agent on the user's default account."""
    valid = sorted(k for k in _PROVIDER_KEYS if _ACCOUNT_KEY_OWNER.get(k, provider) == provider)
    for key in _ACCOUNT_KEY_OWNER:
        if key in cfg and key not in valid:
            own = next((k for k in valid if k in _ACCOUNT_KEY_OWNER), "")
            hint = f"use `{own}`" if own else f"valid: {', '.join(valid)}"
            raise ConfigError(f"`{key}` has no effect on this provider ({hint})")


def _parse_providers(raw: Any) -> Dict[str, ProviderSettings]:
    # Imported here so that the adapters stay free to import this module.
    from .providers import ADAPTER_REGISTRY

    if not isinstance(raw, dict):
        raise ConfigError(f"`providers` must be an object, got {raw!r}")
    _reject_unknown(raw, ADAPTER_REGISTRY, "provider")
    out: Dict[str, ProviderSettings] = {}
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            raise ConfigError(f'`providers.{name}` must be an object such as {{"enabled": false}}, got {cfg!r}')
        try:
            _reject_unknown(cfg, _PROVIDER_KEYS, "key")
            _reject_misplaced_account_key(name, cfg)
            out[name] = ProviderSettings(
                enabled=_as_bool(cfg, "enabled", True),
                config_dir=_as_text(cfg, "config_dir"),
                home_dir=_as_text(cfg, "home_dir"),
                binary=_as_text(cfg, "binary"),
                extra_env=_parse_extra_env(cfg),
            )
        except ConfigError as exc:
            raise ConfigError(f"`providers.{name}`: {exc}") from exc
    return out


def _parse_agent_files(root: pathlib.Path, data: Dict[str, Any]) -> Dict[str, str]:
    files = _as_text_map(data, "agent_files")
    _reject_unknown(files, SPECIALISTS, "role in `agent_files`")
    return {role: _inside_repo(root, f"agent_files.{role}", path.strip()) for role, path in files.items()}


def _as_texts(data: Dict[str, Any], key: str) -> Tuple[str, ...]:
    raw = data.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(m, str) for m in raw):
        raise ConfigError(f"`{key}` must be a list of strings, got {raw!r}")
    return tuple(m.strip() for m in raw if m.strip())


def _object_without_repeats(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """json keeps the last value of a repeated key and says nothing of the others."""
    data: Dict[str, Any] = {}
    for key, value in pairs:
        if key in data:
            raise ConfigError(f"`{key}` appears twice in the same object, and only one of them would count")
        data[key] = value
    return data


def told_of(config: OverseerConfig) -> Dict[str, Any]:
    """The settings of a run, for another program that works for it. See `as_told`."""
    return {name: value for name, value in dataclasses.asdict(config).items() if name != "repo_root"}


def as_told(repo_root: pathlib.Path, told: Mapping[str, Any]) -> OverseerConfig:
    providers = {name: ProviderSettings(**settings) for name, settings in told["providers"].items()}
    lists = {name: tuple(told[name]) for name in ("forbidden_email_markers", "secrets_allowed_in") if name in told}  # an older version does not tell all
    return OverseerConfig(repo_root=repo_root, **{**told, "providers": providers, **lists})


def load_config(repo_root: pathlib.Path) -> OverseerConfig:
    """Loads overseer.json / .overseer.json from repo_root if present, else returns sensible defaults."""
    root = repo_root.resolve()
    data: Dict[str, Any] = {}
    # Also a dangling link or a directory: whoever put it there expects it to count.
    found = [root / name for name in CONFIG_FILENAMES if os.path.lexists(root / name)]
    if len(found) > 1:
        raise ConfigError(f"{' and '.join(map(str, found))} both exist: keep one of them")
    for path in found:
        # Fail closed: a config that does not parse must not silently become the defaults,
        # because the defaults drop the repo's verify command and identity guard.
        try:
            data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object_without_repeats)
        except (OSError, ValueError) as exc:
            raise ConfigError(f"{path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: top level must be a JSON object")

    _reject_unknown(data, _CONFIG_KEYS, "key")
    return OverseerConfig(
        repo_root=root,
        project_name=_as_text(data, "project_name"),
        state_file=_inside_repo(root, "state_file", _as_text(data, "state_file")),
        verify_command=_as_text(data, "verify_command"),
        default_branch=_as_text(data, "default_branch", "main") or "main",
        auto_commit=_as_bool(data, "auto_commit", True),
        auto_push=_as_bool(data, "auto_push", False),
        run_verify=_as_bool(data, "run_verify", True),
        cross_review=_as_bool(data, "cross_review", True),
        five_hour_limit_pct=_as_number(data, "five_hour_limit_pct", 80.0, minimum=0),
        weekly_limit_pct=_as_number(data, "weekly_limit_pct", 90.0, minimum=0),
        provider_timeout_seconds=int(_as_number(data, "provider_timeout_seconds", 3600, minimum=1)),
        review_timeout_seconds=int(_as_number(data, "review_timeout_seconds", 1200, minimum=1)),
        verify_timeout_seconds=int(_as_number(data, "verify_timeout_seconds", 1800, minimum=1)),
        rate_limit_cooldown_seconds=_as_number(data, "rate_limit_cooldown_seconds", 1800.0, minimum=0),
        max_consecutive_failures=int(_as_number(data, "max_consecutive_failures", 2, minimum=1)),
        forbidden_email_markers=_as_texts(data, "forbidden_email_markers"),
        secrets_allowed_in=_as_texts(data, "secrets_allowed_in"),
        decisions_dir=_inside_repo(root, "decisions_dir", _as_text(data, "decisions_dir")),
        decisions_port=int(_as_number(data, "decisions_port", 4789, minimum=1, maximum=65535)),
        agent_files=_parse_agent_files(root, data),
        providers=_parse_providers(data.get("providers", {})),
    )
