"""Pluggable CLI provider adapters (Claude Code, Codex, Antigravity, plus custom registry)."""

from __future__ import annotations

import dataclasses
import pathlib
import re
import subprocess
import threading
import time
from typing import Dict, List, Optional, Type

from .specialists import get_specialist

RATE_LIMIT_PATTERNS = (
    r"\b429\b",
    r"rate[\s_-]*limit",
    r"too many requests",
    r"usage limit",
    r"quota exceeded",
    r"hit your limit",
    r"resource_exhausted",
)

AUTH_ERROR_PATTERNS = (
    r"not logged in",
    r"authentication failed",
    r"invalid api key",
    r"unauthorized",
    r"re-?authenticate",
)

STATUS_TOKENS = ("DONE_WITH_CONCERNS", "NEEDS_CONTEXT", "BLOCKED", "DONE")


@dataclasses.dataclass
class ProviderResult:
    provider: str
    role: str
    status: str  # DONE | DONE_WITH_CONCERNS | NEEDS_CONTEXT | BLOCKED | RATE_LIMIT | AUTH_ERROR | TIMEOUT | CRASH
    exit_code: int
    out_path: pathlib.Path
    log_path: pathlib.Path
    session_id: str = ""
    suggested_commit: str = ""
    reason: str = ""
    retry_after_seconds: Optional[float] = None


def _extract_session_id(text: str) -> str:
    for pat in (
        r"session[_\s-]*id\s*[:=]\s*([a-zA-Z0-9._-]{6,})",
        r"conversation[_\s-]*id\s*[:=]\s*([a-zA-Z0-9._-]{6,})",
    ):
        m = re.search(pat, text, re.I)
        if m:
            return m.group(1).strip()
    return ""


def _extract_suggested_commit(text: str) -> str:
    m = re.search(
        r"(?im)^(?:\*{0,2})?(?:suggested\s+commit|commit(?:\s+message|\s+sugerido)?)(?:\*{0,2})?\s*:\s*`?([^\n`]+)`?",
        text,
    )
    return m.group(1).strip() if m else ""


def classify_output(
    *,
    provider: str,
    role: str,
    exit_code: int,
    out_text: str,
    log_text: str,
    out_path: pathlib.Path,
    log_path: pathlib.Path,
    timed_out: bool = False,
) -> ProviderResult:
    combined = f"{out_text}\n{log_text}"
    session_id = _extract_session_id(combined)
    suggested_commit = _extract_suggested_commit(out_text)

    if timed_out:
        return ProviderResult(
            provider=provider,
            role=role,
            status="TIMEOUT",
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason="execution timed out",
        )

    # Ignore transient startup noise in debug logs when the CLI succeeded and produced output.
    error_scan = combined if (exit_code != 0 or not out_text.strip()) else out_text

    if any(re.search(pat, error_scan, re.I) for pat in RATE_LIMIT_PATTERNS):
        return ProviderResult(
            provider=provider,
            role=role,
            status="RATE_LIMIT",
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason="rate limit / quota reached",
            retry_after_seconds=1800.0,
        )

    if any(re.search(pat, error_scan, re.I) for pat in AUTH_ERROR_PATTERNS):
        return ProviderResult(
            provider=provider,
            role=role,
            status="AUTH_ERROR",
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason="provider authentication error",
        )

    if exit_code != 0:
        return ProviderResult(
            provider=provider,
            role=role,
            status="CRASH",
            exit_code=exit_code,
            out_path=out_path,
            log_path=log_path,
            session_id=session_id,
            reason=f"provider exited with code {exit_code}",
        )

    for token in STATUS_TOKENS:
        if re.search(rf"\b{token}\b", out_text):
            return ProviderResult(
                provider=provider,
                role=role,
                status=token,
                exit_code=0,
                out_path=out_path,
                log_path=log_path,
                session_id=session_id,
                suggested_commit=suggested_commit,
                reason=f"report indicated {token}",
            )

    return ProviderResult(
        provider=provider,
        role=role,
        status="DONE",
        exit_code=0,
        out_path=out_path,
        log_path=log_path,
        session_id=session_id,
        suggested_commit=suggested_commit,
        reason="completed with exit 0",
    )


class ProviderAdapter:
    """Base adapter for plugging any subscription CLI agent into Overseer."""

    name: str = ""

    def __init__(
        self,
        repo_root: pathlib.Path,
        env: Dict[str, str],
        *,
        agent_files: Optional[Dict[str, str]] = None,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.env = dict(env)
        self.agent_files = dict(agent_files or {})

    def _prepare_role_prompt(self, role: str, prompt_path: pathlib.Path, out_path: pathlib.Path) -> pathlib.Path:
        rel = self.agent_files.get(role, "")
        if not rel:
            return prompt_path
        spec_path = self.repo_root / rel
        if not spec_path.is_file():
            return prompt_path
        spec_text = spec_path.read_text(encoding="utf-8", errors="ignore").strip()
        if spec_text.startswith("---"):
            parts = spec_text.split("---", 2)
            if len(parts) == 3:
                spec_text = parts[2].strip()
        if not spec_text:
            return prompt_path
        orig = prompt_path.read_text(encoding="utf-8")
        profile = get_specialist(role)
        combined = f"Overseer · {profile.label} ({profile.describe_for(self.name)})\n\n{spec_text}\n\n---\n\n{orig}"
        enriched = out_path.with_name(f"{out_path.stem}.role-prompt.md")
        enriched.write_text(combined, encoding="utf-8")
        return enriched

    def build_env_for_role(self, role: str) -> Dict[str, str]:
        return dict(self.env)

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        raise NotImplementedError

    def run(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        resume_id: Optional[str] = None,
        timeout: int = 1800,
        cancel_event: Optional[threading.Event] = None,
    ) -> ProviderResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        log_path = pathlib.Path(f"{out_path}.log")
        effective_prompt = self._prepare_role_prompt(role, prompt_path, out_path)
        cmd = self.build_command(role, effective_prompt, out_path, log_path, resume_id=resume_id)
        run_env = self.build_env_for_role(role)

        timed_out = False
        steered = False
        exit_code = 0
        stdout_chunks: List[str] = []
        stdout_path = out_path.with_name(f"{out_path.stem}.stdout.tmp")
        deadline = time.monotonic() + timeout

        with log_path.open("w", encoding="utf-8") as log_fh, stdout_path.open("w", encoding="utf-8") as out_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.repo_root),
                env=run_env,
                stdout=out_fh,
                stderr=log_fh,
                text=True,
            )
            try:
                while proc.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        steered = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                        break
                    time.sleep(0.15)
                exit_code = proc.returncode if proc.returncode is not None else 0
            except KeyboardInterrupt:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise

        if stdout_path.is_file():
            stdout_text = stdout_path.read_text(encoding="utf-8", errors="ignore")
            stdout_path.unlink(missing_ok=True)
            stdout_chunks.append(stdout_text)
        stdout_full = "".join(stdout_chunks)

        if steered:
            return ProviderResult(
                provider=self.name,
                role=role,
                status="STEERED",
                exit_code=exit_code,
                out_path=out_path,
                log_path=log_path,
                reason="interrupted by live user steer",
            )

        if timed_out:
            with log_path.open("a", encoding="utf-8") as log_fh:
                log_fh.write(f"\n[OVERSEER TIMEOUT after {timeout}s]\n")
        else:
            if not out_path.exists() or out_path.stat().st_size == 0:
                out_path.write_text(stdout_full, encoding="utf-8")
            if stdout_full:
                with log_path.open("a", encoding="utf-8") as log_fh:
                    log_fh.write("\n" + stdout_full)

        out_text = out_path.read_text(encoding="utf-8", errors="ignore") if out_path.exists() else ""
        log_text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.exists() else ""
        return classify_output(
            provider=self.name,
            role=role,
            exit_code=exit_code,
            out_text=out_text,
            log_text=log_text,
            out_path=out_path,
            log_path=log_path,
            timed_out=timed_out,
        )


class ClaudeAdapter(ProviderAdapter):
    name = "claude"

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = get_specialist(role)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        model = self.env.get("OVERSEER_CLAUDE_MODEL", profile.claude_model)
        effort = self.env.get("OVERSEER_CLAUDE_EFFORT", profile.claude_effort)
        cmd = [
            "claude",
            "-p",
            prompt_text,
            "--model",
            model,
            "--effort",
            effort,
            "--permission-mode",
            "bypassPermissions" if profile.write_access else "plan",
        ]
        if resume_id:
            cmd.extend(["--resume", resume_id])
        return cmd


class CodexAdapter(ProviderAdapter):
    name = "codex"

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = get_specialist(role)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        effort = self.env.get("OVERSEER_CODEX_EFFORT", profile.codex_effort)
        sandbox = self.env.get("OVERSEER_CODEX_SANDBOX", profile.codex_sandbox)
        cmd = [
            "codex",
            "exec",
            "-C",
            str(self.repo_root),
            "-s",
            sandbox,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-o",
            str(out_path),
            prompt_text,
        ]
        if resume_id:
            cmd = ["codex", "exec", "resume", resume_id, "-o", str(out_path), prompt_text]
        return cmd


class AntigravityAdapter(ProviderAdapter):
    name = "antigravity"

    def build_command(
        self,
        role: str,
        prompt_path: pathlib.Path,
        out_path: pathlib.Path,
        log_path: pathlib.Path,
        resume_id: Optional[str] = None,
    ) -> List[str]:
        profile = get_specialist(role)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        model = self.env.get("OVERSEER_AGY_MODEL", profile.agy_model)
        cmd = [
            "agy",
            "-p",
            prompt_text,
            "--dangerously-skip-permissions",
            "--model",
            model,
            "--log-file",
            str(log_path),
        ]
        if resume_id:
            cmd.extend(["--conversation", resume_id])
        return cmd


ADAPTER_REGISTRY: Dict[str, Type[ProviderAdapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "antigravity": AntigravityAdapter,
}


def register_provider(name: str, adapter_cls: Type[ProviderAdapter]) -> None:
    """Registers a custom CLI adapter so Overseer can route to additional agents."""
    ADAPTER_REGISTRY[name.strip().lower()] = adapter_cls


def make_adapters(
    repo_root: pathlib.Path,
    provider_envs: Dict[str, Dict[str, str]],
    *,
    agent_files: Optional[Dict[str, str]] = None,
) -> Dict[str, ProviderAdapter]:
    return {
        name: cls(repo_root, provider_envs.get(name, {}), agent_files=agent_files)
        for name, cls in ADAPTER_REGISTRY.items()
    }
