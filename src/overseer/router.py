"""Quota-balanced provider routing and mandatory cross-review."""

from __future__ import annotations

import collections
import dataclasses
import time
from typing import Dict, Iterable, Optional, Set, Tuple

from .costs import KEPT_TURNS
from .quotas import ProviderQuota
from .specialists import get_specialist
from .words import name_of

VISION_CAPABLE_PROVIDERS = ("claude", "antigravity", "opencode")


@dataclasses.dataclass
class RouteDecision:
    provider: Optional[str]
    reason: str
    cross_review: bool = False
    requires_user_pause: bool = False
    earliest_reset: Optional[float] = None


def _earliest_reset(quotas: Dict[str, ProviderQuota], now: float) -> Optional[float]:
    resets = [r for q in quotas.values() if (r := q.back_at(now)) is not None]
    return min(resets) if resets else None


def _pick_best(candidates: Dict[str, ProviderQuota], job: str, now: float) -> Tuple[str, ProviderQuota, bool]:
    """Each one gets a part of the last turns of this job, as large as the number of them that it has room for. Were it always
    the one with the most room, what the others have left would go unused. The last of the three says whether it is this one's
    turn although another has more room.

    One whose turns were not measured yet counts as the average of the others: it is no reason to prefer it, nor to leave it out."""
    known = {name: cost.weekly for name, q in candidates.items() if (cost := q.costs.get(job)) and cost.weekly}
    average = sum(known.values()) / len(known) if known else 1.0
    room = {name: q.balance_score(now) / known.get(name, average) for name, q in candidates.items() if not q.unmeasured}
    # One that is free has room without end, and one that does not tell what is left has it until it says otherwise. It gets as large a part as the one with the most, and not all of it.
    room.update({name: max([1.0, *room.values()]) for name, q in candidates.items() if q.unmeasured})
    did = collections.Counter(name for _, name in sorted((at, name) for name, q in candidates.items() for at in q.lately.get(job, ()))[-KEPT_TURNS:])

    def rank(name: str) -> Tuple[bool, float, float, str]:
        # A provider without telemetry comes after every provider known to have quota left.
        part = room[name] / (1 + did[name]) if room[name] > 0 else room[name]
        return candidates[name].status != "no_data", part, candidates[name].headroom_per_hour(now), name

    best = max(candidates, key=rank)
    return best, candidates[best], room[best] < max(room.values())


def slower(quotas: Dict[str, ProviderQuota], job: str) -> Set[str]:
    """Those that usually take more than twice as long for this job as the quickest one that can take it now."""
    usual = {name: q.seconds[job] for name, q in quotas.items() if q.eligible and job in q.seconds}
    return {name for name, took in usual.items() if took > 2 * min(usual.values())}


def _solvable(quotas: Dict[str, ProviderQuota]) -> str:
    """The providers that a login or a choice of the user keeps out: the user can solve that."""
    return "".join(f"; {name_of(name)}: {q.reason}" for name, q in quotas.items() if q.status in ("login_failed", "left_out", "unpaid"))


def held_until(builders: Dict[str, ProviderQuota]) -> Dict[str, float]:
    """Those that have room only for reviews now, and until when. Nobody, while no other one can build."""
    ends = {name: q.reviews_only_until() for name, q in builders.items()}
    others = any(q.status == "available" and ends[name] is None for name, q in builders.items())
    return {name: until for name, until in ends.items() if until is not None} if others else {}


def _with_room(eligible: Dict[str, ProviderQuota], job: str) -> Dict[str, ProviderQuota]:
    held = held_until(eligible) if job == "build" else {}
    return {name: q for name, q in eligible.items() if name not in held}


def _quota_brief(q: ProviderQuota, job: str, now: float) -> str:
    if q.status == "no_data":
        return f"no quota telemetry: {q.reason}"
    if q.unmeasured:
        return q.reason
    p5 = f"{q.five_hour.used_pct:.0f}%" if q.five_hour is not None else "?"
    pw = f"{q.weekly.used_pct:.0f}%" if q.weekly is not None else "?"
    headroom = f"{q.headroom_per_hour(now):.2f}%/h" if q.weekly is not None else "?"
    cost = q.costs.get(job)
    takes = f", {job}={cost.weekly:.2g}% of wk" if cost and cost.weekly else ""
    month = f", month={q.monthly.used_pct:.0f}%" if q.monthly is not None else ""
    return f"5h={p5}, wk={pw}{month}, headroom={headroom}{takes}"


def select_provider(
    role: str,
    quotas: Dict[str, ProviderQuota],
    *,
    exclude: Optional[Iterable[str]] = None,
    implementer_provider: str = "",
    is_visual: bool = False,
    now: Optional[float] = None,
) -> RouteDecision:
    """Selects an eligible provider by 5h + weekly quota balance, counted in turns of what it has to do: each one gets its part.

    A provider without quota telemetry is the last choice, not a refusal.

    Enforces two technical invariants:
    - Review roles require cross-review (a provider different from `implementer_provider`).
    - Visual tasks require a provider with native vision (`VISION_CAPABLE_PROVIDERS`).
    """
    ts = time.time() if now is None else now
    excluded: Set[str] = set(exclude or ())
    profile = get_specialist(role)
    job = "review" if profile.requires_cross_review else "build"

    eligible = {name: q for name, q in quotas.items() if q.eligible and name not in excluded}

    if is_visual or profile.requires_vision:
        vision_eligible = {k: v for k, v in eligible.items() if k in VISION_CAPABLE_PROVIDERS}
        if not vision_eligible:
            return RouteDecision(
                provider=None,
                reason="the turn needs to look at pictures, and no agent that can has quota left",
                requires_user_pause=True,
                earliest_reset=_earliest_reset(quotas, ts),
            )
        best_name, best_q, _ = _pick_best(_with_room(vision_eligible, job), job, ts)
        return RouteDecision(
            provider=best_name,
            reason=f"vision-capable balanced ({_quota_brief(best_q, job, ts)})",
        )

    if not eligible:
        return RouteDecision(
            provider=None,
            reason=f"no agent can take the turn now{solvable}" if (solvable := _solvable(quotas)) else "no agent has quota left",
            requires_user_pause=True,
            earliest_reset=_earliest_reset(quotas, ts),
        )

    if profile.requires_cross_review:
        cross_candidates = {
            k: v for k, v in eligible.items() if not implementer_provider or k != implementer_provider
        }
        if not cross_candidates:
            return RouteDecision(
                provider=None,
                reason=(
                    f"only {name_of(implementer_provider)} has quota left, "
                    f"and it cannot review its own work{_solvable(quotas)}"
                ),
                cross_review=False,
                requires_user_pause=True,
                earliest_reset=_earliest_reset(quotas, ts),
            )
        best_name, best_q, _ = _pick_best(cross_candidates, job, ts)
        return RouteDecision(
            provider=best_name,
            reason=(
                f"cross-review balanced "
                f"(implementer={implementer_provider or 'n/a'}, {_quota_brief(best_q, job, ts)})"
            ),
            cross_review=bool(implementer_provider and best_name != implementer_provider),
        )

    best_name, best_q, in_turn = _pick_best(_with_room(eligible, job), job, ts)
    brief = _quota_brief(best_q, job, ts)
    return RouteDecision(
        provider=best_name,
        reason=brief if best_q.status == "no_data" else f"5h+weekly {'shared' if in_turn else 'balanced'} ({brief})",
    )
