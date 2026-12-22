"""Quota-balanced provider routing, mandatory cross-review, and handover prompt generation."""

from __future__ import annotations

import dataclasses
import pathlib
import time
from typing import Dict, Iterable, Optional, Set

from .quotas import ProviderQuota
from .specialists import get_specialist

VISION_CAPABLE_PROVIDERS = ("claude", "antigravity")


@dataclasses.dataclass
class RouteDecision:
    provider: Optional[str]
    reason: str
    cross_review: bool = False
    requires_user_pause: bool = False
    earliest_reset: Optional[float] = None


def _earliest_reset(quotas: Dict[str, ProviderQuota], now: float) -> Optional[float]:
    resets = [r for q in quotas.values() if (r := q.earliest_reset(now)) is not None]
    return min(resets) if resets else None


def _pick_best(candidates: Dict[str, ProviderQuota], now: float) -> tuple[str, ProviderQuota]:
    return max(
        candidates.items(),
        key=lambda item: (item[1].balance_score(now), item[1].headroom_per_hour(now), item[0]),
    )


def _quota_brief(q: ProviderQuota, now: float) -> str:
    p5 = f"{q.five_hour.used_pct:.0f}%" if q.five_hour is not None else "?"
    pw = f"{q.weekly.used_pct:.0f}%" if q.weekly is not None else "?"
    return f"5h={p5}, wk={pw}, headroom={q.headroom_per_hour(now):.2f}%/h"


def select_provider(
    role: str,
    quotas: Dict[str, ProviderQuota],
    *,
    exclude: Optional[Iterable[str]] = None,
    implementer_provider: str = "",
    is_visual: bool = False,
    now: Optional[float] = None,
) -> RouteDecision:
    """Selects the best eligible provider by 5h + weekly quota balance.

    Enforces two technical invariants:
    - Review roles require cross-review (a provider different from `implementer_provider`).
    - Visual tasks require a provider with native vision (`VISION_CAPABLE_PROVIDERS`).
    """
    ts = time.time() if now is None else now
    excluded: Set[str] = set(exclude or ())
    profile = get_specialist(role)

    eligible = {name: q for name, q in quotas.items() if q.eligible and name not in excluded}

    if is_visual or profile.requires_vision:
        vision_eligible = {k: v for k, v in eligible.items() if k in VISION_CAPABLE_PROVIDERS}
        if not vision_eligible:
            return RouteDecision(
                provider=None,
                reason="visual task requires a vision-capable provider (claude or antigravity)",
                requires_user_pause=True,
                earliest_reset=_earliest_reset(quotas, ts),
            )
        best_name, best_q = _pick_best(vision_eligible, ts)
        return RouteDecision(
            provider=best_name,
            reason=f"vision-capable balanced ({_quota_brief(best_q, ts)})",
        )

    if not eligible:
        return RouteDecision(
            provider=None,
            reason="no eligible provider within quota limits",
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
                    f"mandatory cross-review: only '{implementer_provider}' has quota, "
                    "and the implementer cannot review its own work"
                ),
                cross_review=False,
                requires_user_pause=True,
                earliest_reset=_earliest_reset(quotas, ts),
            )
        best_name, best_q = _pick_best(cross_candidates, ts)
        return RouteDecision(
            provider=best_name,
            reason=(
                f"cross-review balanced "
                f"(implementer={implementer_provider or 'n/a'}, {_quota_brief(best_q, ts)})"
            ),
            cross_review=bool(implementer_provider and best_name != implementer_provider),
        )

    best_name, best_q = _pick_best(eligible, ts)
    return RouteDecision(
        provider=best_name,
        reason=f"5h+weekly balanced ({_quota_brief(best_q, ts)})",
    )


def build_handover_prompt(
    *,
    original_prompt: str,
    previous_provider: str,
    next_provider: str,
    reason: str,
    head_sha: str,
    git_status_short: str,
    recovery_patch_path: Optional[pathlib.Path] = None,
    previous_report_excerpt: str = "",
) -> str:
    """Builds a compact continuity prompt for seamless provider failover."""
    parts = [
        "# Overseer Automatic Handover",
        "",
        f"- Previous provider: `{previous_provider}` (stopped due to: {reason})",
        f"- Active provider: `{next_provider}`",
        f"- Current HEAD: `{head_sha or 'unknown'}`",
        "- Continue cleanly from where the previous provider left off without redoing finished work.",
    ]
    if git_status_short.strip():
        parts.extend(["", "## Working tree (`git status --short`)", "```", git_status_short.strip(), "```"])
    if recovery_patch_path is not None:
        parts.append(f"- Backup patch of partial uncommitted changes: `{recovery_patch_path}`")
    if previous_report_excerpt.strip():
        parts.extend(["", "## Previous output excerpt", "```", previous_report_excerpt.strip()[:1500], "```"])
    parts.extend(["", "## Original instruction", "", original_prompt.strip(), ""])
    return "\n".join(parts)
