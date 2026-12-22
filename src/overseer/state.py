"""Atomic persistence, cooldowns, and PID-checked lockfile under <repo>/.overseer/."""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import socket
import tempfile
import time
from typing import Any, Dict, Iterator, Optional

SCHEMA_VERSION = 1


class LockHeldError(RuntimeError):
    """Raised when another Overseer process already holds the repository lock."""


def atomic_write_text(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: pathlib.Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class OverseerStore:
    """Manages persistent local state, cooldowns, and atomic lockfile in <repo>/.overseer/."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        self.repo_root = repo_root.resolve()
        self.root = self.repo_root / ".overseer"
        self.state_path = self.root / "state.json"
        self.lock_path = self.root / "lock.json"

    def ensure_dirs(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def load_state(self) -> Dict[str, Any]:
        if not self.state_path.is_file():
            return {
                "schema_version": SCHEMA_VERSION,
                "cooldowns": {},
                "updated_at": time.time(),
            }
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        data.setdefault("schema_version", SCHEMA_VERSION)
        data.setdefault("cooldowns", {})
        return data

    def save_state(self, state: Dict[str, Any]) -> None:
        self.ensure_dirs()
        state["schema_version"] = SCHEMA_VERSION
        state["updated_at"] = time.time()
        atomic_write_json(self.state_path, state)

    def get_cooldowns(self, now: Optional[float] = None) -> Dict[str, float]:
        ts = time.time() if now is None else now
        raw = self.load_state().get("cooldowns", {})
        return {k: float(v) for k, v in raw.items() if float(v) > ts}

    def set_cooldown(self, provider: str, until_ts: float) -> None:
        state = self.load_state()
        state.setdefault("cooldowns", {})[provider] = float(until_ts)
        self.save_state(state)

    def clear_expired_cooldowns(self, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else now
        state = self.load_state()
        raw = state.get("cooldowns", {})
        cleaned = {k: float(v) for k, v in raw.items() if float(v) > ts}
        if cleaned != raw:
            state["cooldowns"] = cleaned
            self.save_state(state)

    def read_lock(self) -> Optional[Dict[str, Any]]:
        if not self.lock_path.is_file():
            return None
        try:
            return json.loads(self.lock_path.read_text(encoding="utf-8"))
        except Exception:
            return None

    @contextlib.contextmanager
    def acquire_lock(self) -> Iterator[Dict[str, Any]]:
        self.ensure_dirs()
        existing = self.read_lock()
        if existing is not None:
            pid = int(existing.get("pid", 0))
            if pid != os.getpid() and _pid_alive(pid):
                raise LockHeldError(
                    f"Overseer is already running in this repo (PID {pid}, host {existing.get('hostname')})"
                )
            with contextlib.suppress(OSError):
                self.lock_path.unlink()

        payload = {
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "acquired_at": time.time(),
        }
        atomic_write_json(self.lock_path, payload)
        try:
            yield payload
        finally:
            current = self.read_lock()
            if current and int(current.get("pid", 0)) == os.getpid():
                with contextlib.suppress(OSError):
                    self.lock_path.unlink()
