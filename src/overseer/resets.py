"""The free resets that a provider gives now and then: one of them fills the quota again, when the user wants, and most
expire on a date.

Codex tells of them and uses them through its CLI. OpenAI takes one at a limit or near it, and otherwise answers that there
is nothing to reset, and keeps it. So in its last half hour one can be tried without a loss: used, or gone all the same.
Claude and Antigravity have them too, but only on the screen of their own CLI, for a person: no program can read there
whether the account has one.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from .accounts import account_of, ended_plans, keep_told, told_usage
from .config import OverseerConfig
from .quotas import CODEX_HELLO, Question, ask_limits, converse, who_answers
from .state import finite_number

PROVIDER = "codex"
LOOK_SECONDS = 6 * 3600.0  # between two questions about what there is
LAST_MOMENT_SECONDS = 1800.0
TRY_AGAIN_SECONDS = 300.0
TICK_SECONDS = 60.0
TOLD_SECONDS = 86400.0  # how long the user reads that one was used


class CannotReset(Exception):
    """Why the reset was not used, for the user."""


def free_resets(account: str, now: float) -> List[Dict[str, Any]]:
    """Those that can still be used, the one that ends first before the others. `until` is None for one without an end."""
    kept = told_usage(account).get("resets")
    found = [{"id": str(r.get("id") or ""), "until": finite_number(r.get("until"))} for r in (kept if isinstance(kept, list) else ()) if isinstance(r, dict)]
    return sorted((r for r in found if r["until"] is None or r["until"] > now), key=lambda r: (r["until"] is None, r["until"] or 0.0))


def before_it_ends(account: str) -> bool:
    """Whether Overseer uses one that would expire. It does unless the user said no."""
    return told_usage(account).get("lose_resets") is not True


def choose_before_it_ends(account: str, use: bool) -> None:
    keep_told(account, lose_resets=not use)


def in_words(account: str, now: float) -> Optional[Dict[str, Any]]:
    """What the panel shows, or None when there is nothing to say."""
    there, told = free_resets(account, now), told_usage(account)
    used_at = finite_number(told.get("reset_used_at"))
    used = used_at is not None and 0 <= now - used_at < TOLD_SECONDS
    if not there and not used:
        return None
    return {"count": len(there), "ends": [r["until"] for r in there if r["until"] is not None], "auto": before_it_ends(account), "used_at": used_at if used else None, "by_user": told.get("reset_used_by") != "overseer"}


def use_reset(config: OverseerConfig, turn_env: Dict[str, str], account: str, *, by_user: bool, now: Optional[float] = None) -> None:
    """Uses the one that ends first, and reads the quota again."""
    ts = time.time() if now is None else now
    there = free_resets(account, ts)
    if not there:
        raise CannotReset("Codex has no free reset left")
    cli = who_answers(PROVIDER, config, turn_env, account)
    if cli is None:
        raise CannotReset("the free reset is used only through a Codex in your PATH, with its account outside the repository")
    reset = there[0]["id"]
    # The same key for the same reset: when the loop and the panel both try, or an answer was lost, it is used once.
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"overseer:codex-reset:{reset}") if reset else uuid.uuid4())
    wanted = {"idempotencyKey": key, **({"creditId": reset} if reset else {})}
    question = Question(
        ("app-server",),
        (*CODEX_HELLO, {"id": 2, "method": "account/rateLimitResetCredit/consume", "params": wanted}),
        lambda said: said if said.get("id") == 2 else None,
    )
    said = converse(*cli, question)
    result, error = said.get("result"), said.get("error")
    outcome = result.get("outcome") if isinstance(result, dict) else None
    if outcome in ("reset", "alreadyRedeemed"):
        keep_told(account, reset_used_at=ts, reset_used_by="user" if by_user else "overseer")
    ask_limits(PROVIDER, config, turn_env, account, now=ts, wait=True, every=0.0)
    if outcome == "nothingToReset":
        raise CannotReset("Codex takes a free reset only at a limit or near it, so nothing was used")
    if outcome == "noCredit":
        raise CannotReset("Codex has no free reset left")
    if outcome not in ("reset", "alreadyRedeemed"):
        why = error.get("message") if isinstance(error, dict) else None
        raise CannotReset(f"Codex did not use the free reset: {str(why)[:200]}" if why else "Codex did not say whether it used the free reset: its quota tells")


def look_after(config: OverseerConfig, turn_env: Dict[str, str], *, now: Optional[float] = None) -> bool:
    """Learns from time to time which resets there are, and uses one that is about to expire. Returns whether it did."""
    ts = time.time() if now is None else now
    account = account_of(PROVIDER, config, turn_env)
    if PROVIDER in ended_plans(config, {PROVIDER: turn_env}, now=ts):
        return False
    ask_limits(PROVIDER, config, turn_env, account, now=ts, wait=True, every=LOOK_SECONDS)
    ending = [r for r in free_resets(account, ts) if r["until"] is not None and r["until"] - ts <= LAST_MOMENT_SECONDS]
    tried = finite_number(told_usage(account).get("reset_tried_at"))
    if not ending or not before_it_ends(account) or (tried is not None and 0 <= ts - tried < TRY_AGAIN_SECONDS):
        return False
    keep_told(account, reset_tried_at=ts)
    try:
        use_reset(config, turn_env, account, by_user=False, now=ts)
    except CannotReset:  # tried again until it ends: the agent may come near its limit
        return False
    return True


def keep_looking(places: Callable[[], Iterable[Tuple[OverseerConfig, Mapping[str, Mapping[str, str]], Callable[[], None]]]], stop: threading.Event) -> None:
    """While the panel or a run is open, for each repository: its configuration, the environments of its agents, and what to
    do after a reset was used. It has a thread of its own."""
    while not stop.wait(TICK_SECONDS):
        try:
            for config, envs, then in places():
                if envs.get(PROVIDER) and look_after(config, dict(envs[PROVIDER])):
                    then()
        except Exception:  # one repository that cannot be read must not end this
            continue
