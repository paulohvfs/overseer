"""Persistent cross-provider conversation memory and unified prompt builder."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import time
from typing import Any, Dict, List, Optional

from .state import atomic_write_json

SESSION_SCHEMA_VERSION = 1
MAX_RECENT_TURNS = 12
MAX_TURN_CHARS = 1800
MAX_STATE_EXCERPT_CHARS = 3500


@dataclasses.dataclass
class SessionTurn:
    role: str  # user | assistant | system
    content: str
    provider: str = ""
    ts: float = dataclasses.field(default_factory=time.time)
    head_sha: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SessionTurn":
        fields = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in fields})


class SessionStore:
    """Stores unified conversation history in <repo>/.overseer/session.json."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        self.repo_root = repo_root.resolve()
        self.root = self.repo_root / ".overseer"
        self.session_path = self.root / "session.json"
        self.turns_dir = self.root / "runs"

    def load(self) -> Dict[str, Any]:
        if not self.session_path.is_file():
            return {
                "schema_version": SESSION_SCHEMA_VERSION,
                "active_provider": "",
                "pinned_provider": "",
                "pinned_role": "",
                "provider_session_ids": {},
                "turns": [],
                "turn_count": 0,
                "updated_at": time.time(),
            }
        data = json.loads(self.session_path.read_text(encoding="utf-8"))
        data.setdefault("schema_version", SESSION_SCHEMA_VERSION)
        data.setdefault("active_provider", "")
        data.setdefault("pinned_provider", "")
        data.setdefault("pinned_role", "")
        data.setdefault("provider_session_ids", {})
        data.setdefault("turns", [])
        data.setdefault("turn_count", len(data["turns"]))
        return data

    def save(self, data: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data["schema_version"] = SESSION_SCHEMA_VERSION
        data["updated_at"] = time.time()
        atomic_write_json(self.session_path, data)

    def reset(self) -> None:
        self.save(
            {
                "schema_version": SESSION_SCHEMA_VERSION,
                "active_provider": "",
                "pinned_provider": "",
                "pinned_role": "",
                "provider_session_ids": {},
                "turns": [],
                "turn_count": 0,
            }
        )

    def set_pinned_provider(self, provider: str) -> None:
        data = self.load()
        data["pinned_provider"] = provider
        self.save(data)

    def append_turn(
        self,
        *,
        role: str,
        content: str,
        provider: str = "",
        head_sha: str = "",
        provider_session_id: str = "",
    ) -> int:
        data = self.load()
        turn = SessionTurn(role=role, content=content.strip(), provider=provider, head_sha=head_sha)
        turns = list(data.get("turns", []))
        turns.append(turn.to_dict())
        if len(turns) > 60:
            turns = turns[-60:]
        data["turns"] = turns
        data["turn_count"] = int(data.get("turn_count", 0)) + 1
        if provider:
            data["active_provider"] = provider
            if provider_session_id:
                data.setdefault("provider_session_ids", {})[provider] = provider_session_id
        self.save(data)
        return int(data["turn_count"])

    def recent_turns(self, limit: int = MAX_RECENT_TURNS) -> List[SessionTurn]:
        raw = self.load().get("turns", [])[-limit:]
        return [SessionTurn.from_dict(item) for item in raw]


def read_state_excerpt(repo_root: pathlib.Path, state_file: str) -> str:
    if not state_file:
        return ""
    path = repo_root / state_file
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()[:MAX_STATE_EXCERPT_CHARS]
    except OSError:
        return ""


def build_prompt(
    *,
    project_name: str,
    user_message: str,
    provider: str,
    recent_turns: List[SessionTurn],
    head_sha: str,
    git_status_short: str,
    state_excerpt: str = "",
    decisions_excerpt: str = "",
    switched_from: str = "",
    switch_reason: str = "",
    recovery_patch_path: Optional[pathlib.Path] = None,
    autonomous_step: Optional[int] = None,
) -> str:
    """Builds a unified prompt preserving continuity across Claude, Codex, and Antigravity."""
    parts = [
        f"# Overseer Session — {project_name}",
        "",
        f"- Active provider: `{provider}`",
        f"- Current HEAD: `{head_sha or 'unknown'}`",
        "- Rules: keep changes minimal, tested, and clean; never force-push, never use `git stash`, and never touch global git configs.",
        "- Git ownership: do NOT run `git add`, `git commit`, or `git push` yourself (sandboxes/worktrees may block writes to `.git`). Leave all edits cleanly in the working tree and end with `Suggested commit: <message>`; the Overseer automatically commits, runs verification, dispatches cross-review, and pushes outside your sandbox.",
    ]

    if switched_from:
        parts.extend(
            [
                "",
                "## Automatic provider handover",
                f"- Previous provider (`{switched_from}`) stopped due to: {switch_reason}.",
                "- Continue from where it left off without redoing completed work.",
            ]
        )
        if recovery_patch_path is not None:
            parts.append(f"- Backup patch of partial uncommitted changes: `{recovery_patch_path}`")

    if git_status_short.strip():
        parts.extend(["", "## Working tree (`git status --short`)", "```", git_status_short.strip()[:1200], "```"])

    if state_excerpt.strip():
        parts.extend(["", "## Project state excerpt", state_excerpt.strip()])

    if decisions_excerpt.strip():
        parts.extend(["", "## Pending human decisions", decisions_excerpt.strip()])

    if recent_turns:
        parts.extend(["", "## Recent conversation memory"])
        for t in recent_turns:
            tag = f"{t.role}" + (f"/{t.provider}" if t.provider else "")
            parts.append(f"### [{tag}]\n{t.content[:MAX_TURN_CHARS]}")

    if autonomous_step is not None:
        parts.extend(
            [
                "",
                f"## Autonomous loop mode (step {autonomous_step})",
                "- Complete one concrete unit of work, run the relevant tests, and suggest a clear commit message (`Suggested commit: <message>`).",
                "- End your response with exactly one control line:",
                "  - `OVERSEER_NEXT: CONTINUE` (more steps remain)",
                "  - `OVERSEER_NEXT: DONE` (goal completed)",
                "  - `OVERSEER_NEXT: PAUSE_FOR_USER: <reason>` (blocked on a human decision)",
            ]
        )
    else:
        parts.extend(
            [
                "",
                "## Direct interactive chat",
                "- Respond naturally and concisely as the assistant would in a normal chat.",
                "- Do not force a rigid task report unless the user explicitly asked for one.",
            ]
        )

    parts.extend(["", "## Current instruction", user_message.strip(), ""])
    return "\n".join(parts)
