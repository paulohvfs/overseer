"""Optional local Pending Decisions store (.overseer/decisions.json + answers.json)."""

from __future__ import annotations

import json
import pathlib
import time
from typing import Any, Dict, List, Tuple

from .state import atomic_write_json


class DecisionStore:
    """Tracks human-only design/product decisions so autonomous loops only pause when truly blocked."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        self.root = repo_root.resolve() / ".overseer"
        self.items_path = self.root / "decisions.json"
        self.answers_path = self.root / "answers.json"

    def load_items(self) -> List[Dict[str, Any]]:
        if not self.items_path.is_file():
            return []
        try:
            data = json.loads(self.items_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def load_answers(self) -> Dict[str, Dict[str, Any]]:
        if not self.answers_path.is_file():
            return {}
        try:
            data = json.loads(self.answers_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def open_and_answered(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        answers = self.load_answers()
        open_items: List[Dict[str, Any]] = []
        answered: List[Dict[str, Any]] = []
        for item in self.load_items():
            item_id = str(item.get("id", ""))
            if item_id in answers:
                answered.append({"item": item, "answer": answers[item_id]})
            else:
                open_items.append(item)
        return open_items, answered

    def answer(self, item_id: str, option_id: str, note: str = "") -> Dict[str, Any]:
        items = self.load_items()
        if not any(str(i.get("id", "")) == item_id for i in items):
            raise KeyError(f"Decision not found: {item_id}")
        answers = self.load_answers()
        entry = {
            "item_id": item_id,
            "option": option_id,
            "note": note.strip(),
            "answered_at": time.time(),
        }
        answers[item_id] = entry
        atomic_write_json(self.answers_path, answers)
        return entry

    def summary_for_prompt(self) -> str:
        open_items, answered = self.open_and_answered()
        if not open_items and not answered:
            return ""
        lines: List[str] = []
        if answered:
            lines.append("### Newly answered decisions (apply now and remove from `.overseer/decisions.json` + `answers.json`):")
            for pair in answered:
                item = pair["item"]
                ans = pair["answer"]
                opt = ans.get("option") or "(free text)"
                note = f" (note: {ans['note']})" if ans.get("note") else ""
                lines.append(f"- `{item.get('id')}` — {item.get('title')}: user chose `{opt}`{note}")
        if open_items:
            lines.append("### Open decisions waiting for the user (do not decide for them):")
            for item in open_items:
                lines.append(f"- `{item.get('id')}` — {item.get('title')}")
        return "\n".join(lines)
