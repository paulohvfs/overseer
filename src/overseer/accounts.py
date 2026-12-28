"""What is known of an account: that its plan ended (the user stopped paying, or the agent's own CLI says so), that its login
ran out, and how much of it was used, when the CLI tells that while it works.

A plan belongs to an account and not to a repository, so what is kept here holds in every repository that uses the
account. Such an agent gets no turn, no review and no message until its plan is back.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import os
import pathlib
import shlex
import time
from typing import Any, Dict, List, Mapping, Optional

from .config import OverseerConfig
from .live import keep_json, read_json, user_state_dir
from .pace import note
from .state import finite_number
from .words import runs_on

ACCOUNTS_NAME = "accounts.json"
# What a CLI says may be a payment that is late by a day: then it is asked again. What the user says holds.
RETRY_SECONDS = 6 * 3600.0
# How each CLI logs in, and what says where it keeps the login.
_LOGINS = {"claude": ("claude", "auth login", "CLAUDE_CONFIG_DIR", ".claude"), "codex": ("codex", "login", "CODEX_HOME", ".codex"), "antigravity": ("agy", "login", "HOME", ""), "opencode": ("opencode", "auth login opencode", "HOME", ""), "devin": ("devin", "auth login", "HOME", "")}


@dataclasses.dataclass(frozen=True)
class EndedPlan:
    provider: str
    account: str
    since: float
    by_user: bool

    def holds(self, now: float) -> bool:
        return self.by_user or 0 <= now - self.since < RETRY_SECONDS

    @property
    def again(self) -> Optional[float]:
        """When the CLI is asked again, if nobody says anything before."""
        return None if self.by_user else self.since + RETRY_SECONDS

    @property
    def reason(self) -> str:
        if self.again is None:
            return "you retired it in the panel"
        return f"its own CLI says that the plan ended (tried again at {time.strftime('%H:%M', time.localtime(self.again))}, or at once with /switch {self.provider})"


def account_of(provider: str, config: OverseerConfig, env: Mapping[str, str], home_dir: Optional[pathlib.Path] = None) -> str:
    """Where the CLI keeps the login: two repositories with the same one use the same plan."""
    if provider == "claude":
        return str(config.claude_config_dir(home_dir=home_dir, env=dict(env)))
    if provider == "codex":
        return str(config.codex_home_dir(home_dir=home_dir, env=dict(env)))
    return os.path.realpath(env.get("HOME") or str(home_dir or pathlib.Path.home()))


def measured_as(provider: str, account: str) -> str:
    """Under what name the numbers of this plan are kept. Claude Code and Codex have a folder of their own, and all others
    share the home of the user: Antigravity, which was the first of them there, goes by it alone."""
    return account if not account or provider in ("claude", "codex", "antigravity") else f"{provider} in {account}"


def _load() -> List[EndedPlan]:
    base = user_state_dir()
    data = read_json(base / ACCOUNTS_NAME if base else None)
    found = data.get("ended") if isinstance(data, dict) else None
    plans = []
    for item in found if isinstance(found, list) else ():
        if isinstance(item, dict) and isinstance(item.get("provider"), str) and isinstance(item.get("account"), str):
            since = item.get("since")
            plans.append(EndedPlan(item["provider"], item["account"], float(since) if isinstance(since, (int, float)) else 0.0, item.get("by") != "cli"))
    return plans


def _keep(**changed: Any) -> None:
    base = user_state_dir()
    kept = read_json(base / ACCOUNTS_NAME if base else None)
    keep_json(base / ACCOUNTS_NAME if base else None, {**(kept if isinstance(kept, dict) else {}), **changed})


def _save(plans: List[EndedPlan]) -> None:
    _keep(ended=[{"provider": p.provider, "account": p.account, "since": p.since, "by": "user" if p.by_user else "cli"} for p in plans])


def ended_plans(config: OverseerConfig, envs: Mapping[str, Mapping[str, str]], *, home_dir: Optional[pathlib.Path] = None, now: Optional[float] = None) -> Dict[str, EndedPlan]:
    """The agents of this repository that nobody pays for, by name."""
    ts = time.time() if now is None else now
    ended = {(p.provider, p.account): p for p in _load() if p.holds(ts)}
    if not ended:
        return {}
    keys = {name: (name, account_of(name, config, env, home_dir)) for name, env in envs.items()}
    return {name: ended[key] for name, key in keys.items() if key in ended}


def end_plan(provider: str, account: str, *, by_user: bool, now: Optional[float] = None) -> None:
    before = _load()
    if not by_user and any(p.by_user and (p.provider, p.account) == (provider, account) for p in before):
        return
    _save([*(p for p in before if (p.provider, p.account) != (provider, account)), EndedPlan(provider, account, time.time() if now is None else now, by_user)])


def renew_plan(provider: str, account: str) -> None:
    before = _load()
    after = [p for p in before if (p.provider, p.account) != (provider, account)]
    if after != before:
        _save(after)


def _lost() -> Dict[str, float]:
    base = user_state_dir()
    data = read_json(base / ACCOUNTS_NAME if base else None)
    found = data.get("logged_out") if isinstance(data, dict) else None
    since = {key: finite_number(at) for key, at in found.items()} if isinstance(found, dict) else {}
    return {key: at for key, at in since.items() if at is not None}


def login_answered(provider: str, account: str, ok: bool, *, now: Optional[float] = None) -> None:
    """Keeps whether the CLI took its login in the last turn, in any repository. Only the user can log in again."""
    lost, key = _lost(), f"{runs_on(provider)} {account}"
    if ok == (key not in lost):
        return
    after = {k: at for k, at in lost.items() if k != key} if ok else {**lost, key: time.time() if now is None else now}
    with contextlib.suppress(OSError):  # no reason to stop the others
        _keep(logged_out=after)


def lost_logins(config: OverseerConfig, envs: Mapping[str, Mapping[str, str]], *, home_dir: Optional[pathlib.Path] = None) -> Dict[str, float]:
    """The agents of this repository whose login ran out, by name, and since when."""
    lost = _lost()
    keys = {name: f"{runs_on(name)} {account_of(name, config, env, home_dir)}" for name, env in envs.items()} if lost else {}
    return {name: lost[key] for name, key in keys.items() if key in lost}


def login_command(provider: str, config: OverseerConfig, account: str, *, home_dir: Optional[pathlib.Path] = None) -> str:
    """What the user types to log in again to this account, or "" for a CLI that Overseer does not know."""
    if runs_on(provider) not in _LOGINS:
        return ""
    binary, words, variable, folder = _LOGINS[runs_on(provider)]
    home = os.path.realpath(home_dir or pathlib.Path.home())
    named = config.providers[provider].binary if provider in config.providers else ""
    command = f"{shlex.quote(named or binary)} {words}"
    place = os.path.realpath(account)
    if place == os.path.realpath(os.path.join(home, folder)):
        return command
    inside = os.path.relpath(place, home)
    short = f"~/{inside}" if not inside.startswith("..") and shlex.quote(inside) == inside else shlex.quote(account)
    return f"{variable}={short} {command}"


def kept_usage_path(account: str, suffix: str = ".json") -> Optional[pathlib.Path]:
    base = user_state_dir()
    return base / "usage" / f"{hashlib.sha256(account.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}{suffix}" if base else None


def told_usage(account: str) -> Dict[str, Any]:
    """What was kept last for this account: that of Claude in the form of its usage.json, by `keep_usage`."""
    data = read_json(kept_usage_path(account))
    return data if isinstance(data, dict) else {}


def keep_told(account: str, **told: Any) -> None:
    """Adds this to what is kept for the account."""
    with contextlib.suppress(OSError):  # no reason to stop the agent
        keep_json(kept_usage_path(account), {**told_usage(account), **told})


def keep_usage(account: str, windows: Mapping[str, Any], *, now: Optional[float] = None) -> None:
    """Keeps what the CLI said about its quota. `windows` is by name, with a use from 0 to 1."""
    told: Dict[str, Any] = {}
    for name in ("five_hour", "seven_day"):
        window = windows.get(name)
        used, resets_at = (finite_number(window.get(key)) for key in ("utilization", "resetsAt")) if isinstance(window, dict) else (None, None)
        if used is not None and resets_at is not None:
            told[name] = {"used_percentage": used * 100, "resets_at": resets_at}
    if told:
        keep_told(account, **told, updated_at=time.time() if now is None else now)
        note(account, {name: (told[key]["used_percentage"], told[key]["resets_at"]) for name, key in (("five_hour", "five_hour"), ("weekly", "seven_day")) if key in told}, now=now)
