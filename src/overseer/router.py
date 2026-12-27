"""Quota-balanced provider routing and mandatory cross-review."""

from __future__ import annotations

import dataclasses
import time
from typing import Dict, Iterable, Optional, Set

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


def _pick_best(candidates: Dict[str, ProviderQuota], job: str, now: float) -> tuple[str, ProviderQuota]:
    """The one with room for the most turns of this job. One whose turns were not measured yet counts as the average of the
    others: it is no reason to prefer it, nor to leave it out."""
    known = {name: cost.weekly for name, q in candidates.items() if (cost := q.costs.get(job)) and cost.weekly}
    average = sum(known.values()) / len(known) if known else 1.0
    return max(
        candidates.items(),
        # A provider without telemetry comes after every provider known to have quota left.
        key=lambda item: (
            item[1].status != "no_data",
            item[1].balance_score(now) / known.get(item[0], average),
            item[1].headroom_per_hour(now),
            item[0],
        ),
    )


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
    """Selects the best eligible provider by 5h + weekly quota balance, counted in turns of what it has to do.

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
        best_name, best_q = _pick_best(_with_room(vision_eligible, job), job, ts)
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
        best_name, best_q = _pick_best(cross_candidates, job, ts)
        return RouteDecision(
            provider=best_name,
            reason=(
                f"cross-review balanced "
                f"(implementer={implementer_provider or 'n/a'}, {_quota_brief(best_q, job, ts)})"
            ),
            cross_review=bool(implementer_provider and best_name != implementer_provider),
        )

    best_name, best_q = _pick_best(_with_room(eligible, job), job, ts)
    brief = _quota_brief(best_q, job, ts)
    return RouteDecision(
        provider=best_name,
        reason=brief if best_q.status == "no_data" else f"5h+weekly balanced ({brief})",
    )
