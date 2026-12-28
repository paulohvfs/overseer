"""Whose account each agent uses, by its email address: two accounts of the same CLI look the same otherwise.

It is only shown. Nothing is decided by it, and it is not kept or sent anywhere. What cannot be told for sure is "".
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import pathlib
import re
import subprocess
from typing import Any, Mapping, Sequence

from .config import OverseerConfig
from .live import read_json
from .preflight import inspection_binary, inspection_env, inside_repo
from .quotas import ask_cli
from .words import runs_on

_ADDRESS_RE = re.compile(r"[^\s@<>()\"',;]+@[^\s@<>()\"',;]+[^\s@<>()\"',;.]")
# With one of these the CLI works for whoever owns the key, and the login that it also has says nothing.
_KEYS = {
    "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"),
    "codex": ("CODEX_API_KEY",),
    "antigravity": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "opencode": ("OPENCODE_API_KEY",),
    "devin": ("WINDSURF_API_KEY",),
}

# How it is asked, and how the line that tells begins
_ASKED = {"antigravity": (("login", "--status"), ""), "opencode": (("auth", "list", "--standalone"), "OpenCode "), "devin": (("auth", "status"), "Email")}


def signed_in_as(provider: str, config: OverseerConfig, env: Mapping[str, str]) -> str:
    """`env` is the one that the agent gets. Asking agy, opencode or devin takes a second or two, and the others only a file."""
    provider = runs_on(provider)
    if any(env.get(key, "").strip() for key in _KEYS.get(provider, ())):
        return ""
    if provider == "claude":
        return _of_claude(env)
    if provider == "codex":
        return _of_codex(config.codex_home_dir(env=dict(env)))
    return _told_by(provider, *_ASKED[provider], config, dict(env)) if provider in _ASKED else ""


def has_login(provider: str, config: OverseerConfig, env: Mapping[str, str]) -> bool:
    """Whether a key or a file says that this CLI can work. False only means that none was found."""
    if any(env.get(key, "").strip() for key in _KEYS.get(provider, ())):
        return True
    if provider == "claude":
        folder = env.get("CLAUDE_CONFIG_DIR", "").strip() or os.path.join(env.get("HOME", "").strip() or str(pathlib.Path.home()), ".claude")
        return bool(_of_claude(env)) or os.path.exists(os.path.join(folder, ".credentials.json"))
    return provider == "codex" and bool(read_json(config.codex_home_dir(env=dict(env)) / "auth.json"))


def _address(value: Any) -> str:
    found = _ADDRESS_RE.search(value) if isinstance(value, str) else None
    return found.group() if found and len(found.group()) <= 254 else ""


def _part(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, dict) else None


def _of_claude(env: Mapping[str, str]) -> str:
    folder = env.get("CLAUDE_CONFIG_DIR", "").strip() or env.get("HOME", "").strip() or str(pathlib.Path.home())
    return _address(_part(_part(read_json(pathlib.Path(folder) / ".claude.json"), "oauthAccount"), "emailAddress"))


def _of_codex(home: pathlib.Path) -> str:
    login = read_json(home / "auth.json")
    if _part(login, "auth_mode") not in (None, "chatgpt"):
        return ""
    token = _part(_part(login, "tokens"), "id_token")
    claims = token.split(".")[1] if isinstance(token, str) and token.count(".") == 2 else ""
    try:
        return _address(_part(json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4))), "email"))
    except (ValueError, binascii.Error, RecursionError):
        return ""


def _told_by(provider: str, words: Sequence[str], begins: str, config: OverseerConfig, env: Mapping[str, str]) -> str:
    asked = inspection_env(provider, config, dict(env))
    binary, home = inspection_binary(provider, config, asked), asked.get("HOME", "")
    if not binary or (home and inside_repo(os.path.join(home, "file"), config.repo_root)):
        return ""
    try:
        code, said = ask_cli(asked, binary, *words)
    except (OSError, subprocess.SubprocessError):
        return ""
    return _address(next((line for line in said.splitlines() if line.strip().startswith(begins) and _address(line)), "")) if code == 0 else ""
