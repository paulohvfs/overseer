"""Specialist role profiles and model/effort mapping across providers."""

from __future__ import annotations

import dataclasses
import re
from typing import Dict


@dataclasses.dataclass(frozen=True)
class SpecialistProfile:
    role: str
    label: str
    claude_model: str
    claude_effort: str
    codex_effort: str
    codex_sandbox: str
    agy_model: str
    requires_vision: bool = False
    requires_cross_review: bool = False
    write_access: bool = True

    def describe_for(self, provider: str) -> str:
        if provider == "claude":
            return f"{self.claude_model}/{self.claude_effort}"
        if provider == "codex":
            return f"effort={self.codex_effort}"
        if provider == "antigravity":
            return self.agy_model
        return self.role


SPECIALISTS: Dict[str, SpecialistProfile] = {
    "chat": SpecialistProfile(
        role="chat",
        label="Assistant (interactive chat)",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-medium",
        write_access=True,
    ),
    "implement": SpecialistProfile(
        role="implement",
        label="Implementer (standard)",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-carbon-medium",
        write_access=True,
    ),
    "implement_strong": SpecialistProfile(
        role="implement_strong",
        label="Implementer (high-risk / retry)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-high",
        write_access=True,
    ),
    "review": SpecialistProfile(
        role="review",
        label="Reviewer (first pass)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        requires_cross_review=True,
        write_access=False,
    ),
    "re_review": SpecialistProfile(
        role="re_review",
        label="Reviewer (re-review)",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-medium",
        requires_cross_review=True,
        write_access=False,
    ),
    "final_review": SpecialistProfile(
        role="final_review",
        label="Final Block Reviewer",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        requires_cross_review=True,
        write_access=False,
    ),
    "visual": SpecialistProfile(
        role="visual",
        label="Visual / Screenshot Specialist",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-medium",
        requires_vision=True,
        write_access=True,
    ),
    "explore": SpecialistProfile(
        role="explore",
        label="Explorer (read-only)",
        claude_model="sonnet",
        claude_effort="low",
        codex_effort="low",
        codex_sandbox="read-only",
        agy_model="gemini-4-hydrogen-medium",
        write_access=False,
    ),
    "investigate": SpecialistProfile(
        role="investigate",
        label="Investigator (deep debug / architecture)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-high",
        write_access=True,
    ),
}

ROLE_ALIASES = {
    "conversar": "chat",
    "implementar": "implement",
    "implementar_forte": "implement_strong",
    "revisar": "review",
    "re_revisar": "re_review",
    "revisao_final": "final_review",
    "capturar": "visual",
    "explorar": "explore",
    "investigar": "investigate",
}


def get_specialist(role: str) -> SpecialistProfile:
    normalized = ROLE_ALIASES.get(role, role)
    return SPECIALISTS.get(normalized, SPECIALISTS["implement"])


def infer_role_from_instruction(text: str, *, autonomous: bool = False) -> str:
    """Infers the best specialist role from natural language.

    In interactive chat (autonomous=False), defaults to 'chat' for natural responses.
    In autonomous loop mode (autonomous=True), defaults to 'implement'.
    """
    lower = text.lower()
    if re.search(r"\b(final\s+review|revis[aã]o\s+final)\b", lower):
        return "final_review"
    if re.search(r"\bre-?review|re-?revis", lower):
        return "re_review"
    if re.search(r"\b(review|audit|revisar|revise)\b", lower):
        return "review"
    if re.search(r"\b(screenshot|visual|layout|ui\s+check|captura)\b", lower):
        return "visual"
    if re.search(r"\b(root\s+cause|deep\s+debug|architecture|investigate|investiga)\b", lower):
        return "investigate"
    if re.search(r"\b(where\s+is|explain|search|find\s+files|onde\s+fica|explica)\b", lower):
        return "explore"
    if autonomous or re.search(r"\b(implement|task\s+\d+|tarefa\s+\d+|implementar)\b", lower):
        return "implement"
    return "chat"
