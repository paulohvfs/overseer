"""Interactive multi-agent orchestrator and continuous autonomous loop."""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import pathlib
import re
import subprocess
import sys
import threading
import time
from typing import Callable, Deque, Dict, Iterator, List, Optional, Set, TextIO, Tuple

from .config import OverseerConfig
from .decisions import DecisionStore, ensure_decisions_server
from .preflight import PreflightReport, run_preflight
from .providers import ProviderAdapter, ProviderResult, make_adapters
from .quotas import ProviderQuota, collect_all_quotas
from .router import select_provider
from .session import SessionStore, build_prompt, read_state_excerpt
from .specialists import SPECIALISTS, get_specialist, infer_role_from_instruction
from .state import LockHeldError, OverseerStore, atomic_write_text
from .ui import (
    LiveTerminalInput,
    LogActivityWatcher,
    ThinkingSpinner,
    clear_screen,
    format_colored_quota_row,
    format_notice,
    format_prompt,
    format_response_block,
    render_banner,
    set_terminal_title,
    supports_color,
)

CONTROL_RE = re.compile(r"(?im)^OVERSEER_NEXT:\s*(CONTINUE|DONE|PAUSE_FOR_USER)(?::\s*(.*))?$")


@dataclasses.dataclass
class TurnOutcome:
    ok: bool
    provider: str
    response_text: str
    status: str  # DONE | PAUSED | ERROR
    switched_from: str = ""
    pause_reason: str = ""
    control_signal: str = ""  # CONTINUE | DONE | PAUSE_FOR_USER
    control_detail: str = ""
    recovery_patch: Optional[pathlib.Path] = None


def parse_control_signal(text: str) -> Tuple[str, str]:
    matches = CONTROL_RE.findall(text)
    if not matches:
        return "", ""
    signal, detail = matches[-1]
    return signal.upper().strip(), detail.strip()


class Overseer:
    """Core multi-agent orchestrator: quota routing, failover, mandatory cross-review, and live chat."""

    def __init__(
        self,
        config: OverseerConfig,
        *,
        out_stream: Optional[TextIO] = None,
        home_dir: Optional[pathlib.Path] = None,
        base_env: Optional[Dict[str, str]] = None,
        adapters: Optional[Dict[str, ProviderAdapter]] = None,
        agy_usage_runner: Optional[Callable[[Dict[str, str]], Tuple[int, str]]] = None,
        now_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.config = config
        self.repo_root = config.repo_root
        self.store = OverseerStore(self.repo_root)
        self.session = SessionStore(self.repo_root)
        self.decisions = DecisionStore(self.repo_root, decisions_dir=config.decisions_dir)
        self.out = out_stream or sys.stdout
        self.home_dir = home_dir
        self.base_env = base_env
        self._custom_adapters = adapters
        self._agy_usage_runner = agy_usage_runner
        self._now = now_fn or time.time

        self._live_lock = threading.Lock()
        self._steer_queue: Deque[str] = collections.deque()
        self._immediate_steer: Deque[str] = collections.deque()
        self._cancel_event = threading.Event()
        self._pause_requested = False
        self._stop_requested = False
        self._active_spinner: Optional[ThinkingSpinner] = None
        self._live_input: Optional[LiveTerminalInput] = None
        self._live_status = "idle"

    def _git(self, *args: str) -> Tuple[int, str, str]:
        proc = subprocess.run(
            ["git", "-C", str(self.repo_root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()

    def head_sha(self) -> str:
        rc, out, _ = self._git("rev-parse", "HEAD")
        return out if rc == 0 else ""

    def git_status_short(self) -> str:
        rc, out, _ = self._git("status", "--short")
        return out if rc == 0 else ""

    def is_working_tree_clean(self) -> bool:
        return self.git_status_short() == ""

    def preflight(self) -> PreflightReport:
        return run_preflight(self.config, base_env=self.base_env, home_dir=self.home_dir)

    def quotas(self, pf: Optional[PreflightReport] = None) -> Dict[str, ProviderQuota]:
        report = pf or self.preflight()
        now = self._now()
        self.store.clear_expired_cooldowns(now)
        pf_status = {
            p: (
                report.provider_ok(p),
                next((c.detail for c in report.checks if c.name == f"provider_{p}"), ""),
            )
            for p in ("claude", "codex", "antigravity")
        }
        return collect_all_quotas(
            self.config,
            home_dir=self.home_dir,
            cache_dir=self.store.root,
            cooldowns=self.store.get_cooldowns(now),
            preflight_status=pf_status,
            provider_envs=report.provider_env,
            now=now,
            agy_runner=self._agy_usage_runner,
        )

    def _emit(self, msg: str) -> None:
        sp = self._active_spinner
        if sp is not None:
            sp.write_above(msg)
        else:
            print(msg, file=self.out, flush=True)

    def _redraw_spinner(self) -> None:
        sp = self._active_spinner
        if sp is not None:
            sp.trigger_redraw()

    def _current_input_preview(self) -> str:
        live = self._live_input
        return live.current_buffer() if live is not None else ""

    def queued_prompt_count(self) -> int:
        with self._live_lock:
            return len(self._steer_queue)

    def enqueue_prompt(self, text: str) -> int:
        cleaned = text.strip()
        if not cleaned:
            return self.queued_prompt_count()
        with self._live_lock:
            self._steer_queue.append(cleaned)
            return len(self._steer_queue)

    def drain_queued_prompts(self) -> List[str]:
        with self._live_lock:
            items = list(self._steer_queue)
            self._steer_queue.clear()
            return items

    @contextlib.contextmanager
    def _spinner(self, provider: str, message: str) -> Iterator[ThinkingSpinner]:
        self._live_status = f"{provider}: {message}"
        sp = ThinkingSpinner(
            self.out,
            provider,
            message,
            input_preview_fn=self._current_input_preview,
            queued_count_fn=self.queued_prompt_count,
        )
        self._active_spinner = sp
        try:
            with sp:
                yield sp
        finally:
            self._active_spinner = None

    def handle_live_line(self, raw: str) -> None:
        """Handles a user prompt or command typed while a provider turn is running."""
        text = raw.strip()
        if not text:
            return
        color = supports_color(self.out)
        self._emit(f"› {text}")
        lower = text.lower()

        if lower == "/pause":
            with self._live_lock:
                self._pause_requested = True
            self._emit(format_notice("will pause after the current step finishes.", kind="warn", color=color))
            return
        if lower == "/resume":
            with self._live_lock:
                self._pause_requested = False
            self._emit(format_notice("pause cancelled; continuing.", kind="ok", color=color))
            return
        if lower == "/stop":
            with self._live_lock:
                self._stop_requested = True
                self._pause_requested = True
            self._cancel_event.set()
            self._emit(format_notice("stopping active worker immediately...", kind="warn", color=color))
            return
        if lower.startswith("/steer ") or (text.startswith("!") and len(text) > 1):
            steer_msg = text[7:].strip() if lower.startswith("/steer ") else text[1:].strip()
            if not steer_msg:
                self._emit(format_notice("usage: /steer <instruction>  (or !<instruction>)", kind="warn", color=color))
                return
            with self._live_lock:
                self._immediate_steer.append(steer_msg)
            self._cancel_event.set()
            self._emit(format_notice(f'steering active turn immediately: "{steer_msg}"', kind="warn", color=color))
            return
        if lower == "/help":
            self._emit(
                format_notice(
                    "live commands: /steer <msg> (or !<msg>)  /pause  /resume  /stop  /status  /quotas  /decisions  /answer <id> <opt>  /switch <prov|auto>  /queue [clear] — or type any prompt to queue for next step.",
                    kind="info",
                    color=color,
                )
            )
            return
        if lower == "/status":
            with self._live_lock:
                qlen = len(self._steer_queue)
                paused = self._pause_requested
            self._emit(format_notice(f"running=({self._live_status}) │ queued={qlen} │ pause_after_step={paused}", kind="info", color=color))
            return
        if lower == "/quotas":
            q = self.quotas()
            ts = self._now()
            for row in q.values():
                self._emit(format_colored_quota_row(row, ts, color=color))
            return
        if lower == "/decisions":
            open_items, answered = self.decisions.open_and_answered()
            if not open_items and not answered:
                self._emit(format_notice("no pending decisions.", kind="ok", color=color))
                return
            for item in open_items:
                self._emit(f"  [open] {item.get('id')} — {item.get('title')}")
            for pair in answered:
                self._emit(f"  [answered] {pair['item'].get('id')} -> {pair['answer'].get('option')}")
            return
        if lower.startswith("/answer "):
            parts = text.split(maxsplit=3)
            if len(parts) < 3:
                self._emit(format_notice("usage: /answer <id> <option> [note]", kind="warn", color=color))
                return
            try:
                entry = self.decisions.answer(parts[1], parts[2], parts[3] if len(parts) > 3 else "")
                self._emit(format_notice(f"answer saved: {entry['item_id']} -> {entry['option']}", kind="ok", color=color))
            except KeyError as exc:
                self._emit(format_notice(str(exc), kind="error", color=color))
            return
        if lower.startswith("/switch "):
            target = text.split(maxsplit=1)[1].strip().lower()
            if target == "auto":
                self.session.set_pinned_provider("")
                self._emit(format_notice("automatic quota routing re-enabled.", kind="ok", color=color))
            elif target in ("claude", "codex", "antigravity"):
                self.session.set_pinned_provider(target)
                self._emit(format_notice(f"preferred provider pinned to '{target}'.", kind="ok", color=color))
            else:
                self._emit(format_notice("usage: /switch claude | codex | antigravity | auto", kind="warn", color=color))
            return
        if lower == "/queue":
            with self._live_lock:
                items = list(self._steer_queue)
            if not items:
                self._emit(format_notice("steering queue is empty.", kind="info", color=color))
            else:
                for idx, item in enumerate(items, 1):
                    self._emit(f"  [{idx}] {item}")
            return
        if lower == "/queue clear":
            with self._live_lock:
                self._steer_queue.clear()
            self._emit(format_notice("steering queue cleared.", kind="ok", color=color))
            return

        pos = self.enqueue_prompt(text)
        self._emit(format_notice(f'queued (#{pos}): "{text}" — will steer the next step.', kind="ok", color=color))
        self._redraw_spinner()

    def _save_recovery_patch(self, turn_num: int, reason: str) -> Optional[pathlib.Path]:
        status = self.git_status_short()
        if not status.strip():
            return None
        _, unstaged, _ = self._git("diff")
        _, staged, _ = self._git("diff", "--cached")
        self.session.turns_dir.mkdir(parents=True, exist_ok=True)
        ts_label = time.strftime("%Y%m%d-%H%M%S", time.localtime(self._now()))
        patch_path = self.session.turns_dir / f"turn-{turn_num}-recovery-{ts_label}.patch"
        atomic_write_text(
            patch_path,
            "\n".join(
                [
                    f"# Recovery snapshot ({reason})",
                    f"# HEAD: {self.head_sha()}",
                    *[f"#   {line}" for line in status.splitlines()],
                    "",
                    unstaged,
                    "",
                    staged,
                    "",
                ]
            ),
        )
        return patch_path

    def _pick_provider(
        self,
        *,
        role: str,
        quotas: Dict[str, ProviderQuota],
        excluded: Set[str],
        pinned: str,
        now: float,
    ) -> Tuple[Optional[str], str]:
        profile = get_specialist(role)
        if pinned and pinned not in excluded:
            q = quotas.get(pinned)
            vision_ok = (not profile.requires_vision) or (pinned in ("claude", "antigravity"))
            if q is not None and q.eligible and vision_ok:
                return pinned, f"pinned by user ({pinned})"
        decision = select_provider(role, quotas, exclude=excluded, now=now)
        return decision.provider, decision.reason

    def ask(
        self,
        user_message: str,
        *,
        role: str = "",
        forced_provider: str = "",
        forced_reason: str = "",
        autonomous_step: Optional[int] = None,
        record_user_turn: bool = True,
    ) -> TurnOutcome:
        pf = self.preflight()
        if not pf.ok:
            reasons = "; ".join(c.detail for c in pf.checks if c.fatal and not c.ok)
            return TurnOutcome(ok=False, provider="", response_text="", status="PAUSED", pause_reason=f"preflight failed: {reasons}")

        adapters = self._custom_adapters or make_adapters(
            self.repo_root, pf.provider_env, agent_files=self.config.agent_files
        )
        color = supports_color(self.out)

        with self.store.acquire_lock():
            sess_data = self.session.load()
            prev_active = str(sess_data.get("active_provider", ""))
            pinned = str(sess_data.get("pinned_provider", ""))
            pinned_role = str(sess_data.get("pinned_role", ""))
            effective_role = role or pinned_role or infer_role_from_instruction(
                user_message, autonomous=(autonomous_step is not None)
            )
            profile = get_specialist(effective_role)
            recent_before = self.session.recent_turns()

            if record_user_turn:
                turn_num = self.session.append_turn(role="user", content=user_message, head_sha=self.head_sha())
            else:
                turn_num = int(sess_data.get("turn_count", 0)) + 1

            tried: Set[str] = set()
            switched_from = ""
            switch_reason = ""
            last_patch: Optional[pathlib.Path] = None
            active_message = user_message
            max_attempts = len(adapters) + 4

            for _ in range(max_attempts):
                self._cancel_event.clear()
                quotas = self.quotas(pf)
                if forced_provider and forced_provider not in tried:
                    prov, reason = forced_provider, forced_reason or f"forced provider ({forced_provider})"
                else:
                    prov, reason = self._pick_provider(
                        role=effective_role,
                        quotas=quotas,
                        excluded=tried,
                        pinned=pinned,
                        now=self._now(),
                    )
                if not prov or prov not in adapters:
                    return TurnOutcome(
                        ok=False,
                        provider="",
                        response_text="",
                        status="PAUSED",
                        switched_from=switched_from,
                        pause_reason=reason or "no eligible provider available",
                        recovery_patch=last_patch,
                    )

                if prev_active and prev_active != prov and not switched_from:
                    switched_from = prev_active
                    switch_reason = reason
                    self._emit(format_notice(f"switching {prev_active} → {prov} ({reason})", kind="info", color=color))
                elif switched_from and switched_from != prov:
                    self._emit(format_notice(f"handover {switched_from} → {prov} ({switch_reason})", kind="warn", color=color))

                prompt_text = build_prompt(
                    project_name=self.config.project_name,
                    user_message=active_message,
                    provider=prov,
                    recent_turns=recent_before,
                    head_sha=self.head_sha(),
                    git_status_short=self.git_status_short(),
                    state_excerpt=read_state_excerpt(self.repo_root, self.config.state_file),
                    decisions_excerpt=self.decisions.summary_for_prompt(),
                    switched_from=switched_from,
                    switch_reason=switch_reason,
                    recovery_patch_path=last_patch,
                    autonomous_step=autonomous_step,
                )
                self.session.turns_dir.mkdir(parents=True, exist_ok=True)
                prompt_path = self.session.turns_dir / f"turn-{turn_num}-{prov}-prompt.md"
                out_path = self.session.turns_dir / f"turn-{turn_num}-{prov}-out.md"
                atomic_write_text(prompt_path, prompt_text)

                spec_tag = f"[{profile.role} · {profile.describe_for(prov)}]"
                if autonomous_step is not None:
                    spin_msg = f"{spec_tag} step {autonomous_step} — thinking..."
                elif profile.role == "chat":
                    spin_msg = "thinking..."
                else:
                    spin_msg = f"{spec_tag} thinking..."

                with self._spinner(prov, spin_msg) as sp:
                    with LogActivityWatcher(pathlib.Path(f"{out_path}.log"), prov, sp, color=color):
                        result: ProviderResult = adapters[prov].run(
                            role=effective_role,
                            prompt_path=prompt_path,
                            out_path=out_path,
                            timeout=self.config.provider_timeout_seconds,
                            cancel_event=self._cancel_event,
                        )
                set_terminal_title(f"Overseer · {prov}", self.out)

                if result.status == "STEERED":
                    with self._live_lock:
                        steers = list(self._immediate_steer)
                        self._immediate_steer.clear()
                        stop_req = self._stop_requested
                    if stop_req and not steers:
                        return TurnOutcome(
                            ok=True,
                            provider=prov,
                            response_text="",
                            status="PAUSED",
                            pause_reason="stopped by user request",
                        )
                    if steers:
                        steer_text = "\n".join(f"- {s}" for s in steers)
                        last_patch = self._save_recovery_patch(turn_num, "live user steer")
                        self.session.append_turn(role="user", content=steer_text, head_sha=self.head_sha())
                        recent_before = self.session.recent_turns()
                        active_message = (
                            "Live mid-turn steer from the user (highest priority — pivot immediately, keeping any useful work already on disk):\n"
                            f"{steer_text}\n\n"
                            f"Previous task context: {user_message}"
                        )
                        self._emit(format_notice("restarting turn with live steer instruction...", kind="ok", color=color))
                        continue

                if result.status in ("RATE_LIMIT", "AUTH_ERROR"):
                    cooldown = result.retry_after_seconds or self.config.rate_limit_cooldown_seconds
                    self.store.set_cooldown(prov, self._now() + cooldown)
                    last_patch = self._save_recovery_patch(turn_num, f"failover {prov} ({result.status})")
                    tried.add(prov)
                    switched_from = prov
                    switch_reason = result.reason
                    self._emit(format_notice(f"{prov} hit {result.status}; failing over to next provider...", kind="warn", color=color))
                    continue

                response_text = out_path.read_text(encoding="utf-8", errors="ignore").strip() if out_path.is_file() else ""
                if result.status in ("CRASH", "TIMEOUT"):
                    last_patch = self._save_recovery_patch(turn_num, f"error {prov} ({result.status})")
                    return TurnOutcome(
                        ok=False,
                        provider=prov,
                        response_text=response_text,
                        status="ERROR",
                        switched_from=switched_from,
                        pause_reason=f"{prov}: {result.reason}",
                        recovery_patch=last_patch,
                    )

                signal, detail = parse_control_signal(response_text)
                if response_text:
                    self.session.append_turn(
                        role="assistant",
                        content=response_text,
                        provider=prov,
                        head_sha=self.head_sha(),
                        provider_session_id=result.session_id,
                    )
                if signal == "PAUSE_FOR_USER" or result.status in ("BLOCKED", "NEEDS_CONTEXT"):
                    return TurnOutcome(
                        ok=True,
                        provider=prov,
                        response_text=response_text,
                        status="PAUSED",
                        switched_from=switched_from,
                        pause_reason=detail or f"{prov} returned {result.status}",
                        control_signal=signal or "PAUSE_FOR_USER",
                        control_detail=detail,
                        recovery_patch=last_patch,
                    )
                return TurnOutcome(
                    ok=True,
                    provider=prov,
                    response_text=response_text,
                    status="DONE",
                    switched_from=switched_from,
                    control_signal=signal,
                    control_detail=detail,
                    recovery_patch=last_patch,
                )

            return TurnOutcome(
                ok=False,
                provider="",
                response_text="",
                status="PAUSED",
                switched_from=switched_from,
                pause_reason="all providers hit limits or errors",
                recovery_patch=last_patch,
            )

    def _commit_tree(self, response_text: str, step: int, *, color: bool) -> str:
        if not self.config.auto_commit or self.is_working_tree_clean():
            return self.head_sha()
        m_commit = re.search(
            r"(?im)^(?:\*{0,2})?(?:suggested\s+commit|commit(?:\s+message|\s+sugerido)?)(?:\*{0,2})?\s*:\s*`?([^\n`]+)`?",
            response_text,
        )
        msg = m_commit.group(1).strip() if m_commit else f"chore(overseer): autonomous step {step}"
        rc_a, _, err_a = self._git("add", "-A")
        if rc_a != 0:
            self._emit(format_notice(f"git add failed: {err_a}", kind="warn", color=color))
            return ""
        rc_c, _, err_c = self._git("commit", "-m", msg)
        if rc_c != 0:
            self._emit(format_notice(f"git commit failed: {err_c}", kind="warn", color=color))
            return ""
        sha = self.head_sha()
        self._emit(format_notice(f"local commit created: {sha[:7]} ({msg})", kind="ok", color=color))
        return sha

    def _detect_plan_and_task(self, *texts: str) -> Tuple[str, str]:
        """Detects the most recent active plan file and task number for parameterized verify commands."""
        plan_re = re.compile(r"(docs/(?:plans|planos)/[^\s`\"'()]+?\.md)")
        task_re = re.compile(r"(?i)\b(?:task|tarefa)\s+([0-9]+[a-z]?)\b")

        def _existing(blob: str) -> List[str]:
            found: List[str] = []
            for m in plan_re.findall(blob):
                if (self.repo_root / m).is_file() and m not in found:
                    found.append(m)
            return found

        def _pick(cands: List[str]) -> str:
            if not cands:
                return ""
            plans = [p for p in cands if p.endswith(("-plan.md", "-plano.md"))]
            pool = plans or cands

            def _key(path: str) -> Tuple[str, int]:
                m_dt = re.search(r"(\d{4}-\d{2}-\d{2})", path)
                return (m_dt.group(1) if m_dt else "", 1 if path.endswith(("-plan.md", "-plano.md")) else 0)

            return max(pool, key=_key)

        ordered = list(reversed(texts))
        plan_file = ""
        for blob in ordered:
            cands = _existing(blob)
            if cands:
                plan_file = _pick(cands)
                break
        state_excerpt = read_state_excerpt(self.repo_root, self.config.state_file)
        if not plan_file:
            plan_file = _pick(_existing(state_excerpt))

        task_id = ""
        for blob in [*ordered, state_excerpt]:
            m_t = task_re.search(blob)
            if m_t:
                task_id = m_t.group(1)
                break
        return plan_file, task_id

    def _run_verify(self, *, plan_file: str = "", task_id: str = "", color: bool) -> Tuple[bool, str]:
        raw_cmd = self.config.verify_command.strip()
        if not self.config.run_verify or not raw_cmd:
            return True, ""
        if ("{plan}" in raw_cmd and not plan_file) or ("{task}" in raw_cmd and not task_id):
            return True, ""
        cmd = raw_cmd.replace("{plan}", plan_file).replace("{task}", task_id)
        self._emit(format_notice(f"running verify command: {cmd}", kind="info", color=color))
        with self._spinner("overseer", "running verify command..."):
            proc = subprocess.run(cmd, shell=True, cwd=str(self.repo_root), capture_output=True, text=True, check=False)
        ok = proc.returncode == 0
        self._emit(format_notice(f"verify: {'PASS' if ok else f'FAIL (exit {proc.returncode})'}", kind="ok" if ok else "error", color=color))
        return ok, (proc.stdout + "\n" + proc.stderr).strip()[-2000:]

    def run_autonomous_loop(
        self,
        goal: str = "Continue the project following the current plan.",
        *,
        max_steps: int = 10,
        draw_header: bool = True,
        auto_cross_review: Optional[bool] = None,
    ) -> List[TurnOutcome]:
        outcomes: List[TurnOutcome] = []
        consecutive_errors = 0
        color = supports_color(self.out)
        cross_review = self.config.cross_review if auto_cross_review is None else auto_cross_review

        if draw_header and color:
            pf = self.preflight()
            if pf.ok:
                self._draw_header(pf)

        with self._live_lock:
            self._pause_requested = False
            self._stop_requested = False

        live = LiveTerminalInput(self.handle_live_line, on_buffer_change=self._redraw_spinner)
        with live:
            self._live_input = live
            if live.active:
                self._emit(format_notice("live orchestrator active — type any prompt or /pause /status /queue while working.", kind="info", color=color))
            try:
                for step in range(1, max_steps + 1):
                    with self._live_lock:
                        if self._stop_requested or self._pause_requested:
                            self._emit(format_notice("paused by user request.", kind="warn", color=color))
                            break

                    queued = self.drain_queued_prompts()
                    if queued:
                        joined = "\n".join(f"- {q}" for q in queued)
                        self._emit(format_notice(f"applying {len(queued)} queued prompt(s) before step {step}.", kind="ok", color=color))
                        step_goal = f"Live user instruction (highest priority):\n{joined}\n\nContinuous goal: {goal}"
                        record_turn = True
                    else:
                        step_goal = goal
                        record_turn = step == 1

                    before_sha = self.head_sha()
                    before_status = self.git_status_short()
                    self._emit("")
                    self._emit(format_notice(f"autonomous step {step}/{max_steps}", kind="info", color=color))
                    try:
                        outcome = self.ask(step_goal, autonomous_step=step, record_user_turn=record_turn)
                    except LockHeldError as exc:
                        self._emit(format_notice(str(exc), kind="warn", color=color))
                        break
                    outcomes.append(outcome)

                    if outcome.response_text:
                        self._emit(format_response_block(outcome.provider, outcome.response_text, color=color))

                    if not outcome.ok:
                        if outcome.status == "PAUSED":
                            self._emit(format_notice(f"paused: {outcome.pause_reason}", kind="warn", color=color))
                            break
                        consecutive_errors += 1
                        self._emit(format_notice(f"error on step {step}: {outcome.pause_reason}", kind="error", color=color))
                        if consecutive_errors >= self.config.max_consecutive_failures:
                            self._emit(format_notice("stopped after consecutive failures.", kind="error", color=color))
                            break
                        continue

                    consecutive_errors = 0
                    changed = (
                        self.head_sha() != before_sha
                        or self.git_status_short() != before_status
                        or not self.is_working_tree_clean()
                    )
                    committed_sha = self._commit_tree(outcome.response_text, step, color=color) if changed else ""
                    review_rejected = False
                    impl_provider = outcome.provider

                    with self._live_lock:
                        stop_now = self._stop_requested

                    if not stop_now and cross_review and changed and impl_provider and outcome.control_signal != "PAUSE_FOR_USER":
                        plan_file, task_id = self._detect_plan_and_task(step_goal, outcome.response_text)
                        for review_round in range(1, self.config.max_consecutive_failures + 1):
                            ver_ok, ver_tail = self._run_verify(plan_file=plan_file, task_id=task_id, color=color)
                            if not ver_ok:
                                if review_round >= self.config.max_consecutive_failures:
                                    review_rejected = True
                                    self._emit(format_notice("verification failed twice; pausing for user.", kind="error", color=color))
                                    break
                                fix_out = self.ask(
                                    f"Verification command `{self.config.verify_command}` failed:\n```\n{ver_tail}\n```\nFix the root cause, leave edits in the working tree (do NOT run git commit/push), and return with `Suggested commit: <message>`.",
                                    role="implement_strong",
                                    record_user_turn=False,
                                )
                                if fix_out.response_text:
                                    self._emit(format_response_block(fix_out.provider, fix_out.response_text, color=color))
                                if not fix_out.ok or fix_out.status == "PAUSED":
                                    review_rejected = True
                                    break
                                outcome = fix_out
                                impl_provider = fix_out.provider or impl_provider
                                committed_sha = self._commit_tree(fix_out.response_text, step, color=color) or committed_sha
                                continue

                            rev_role = "review" if review_round == 1 else "re_review"
                            rev_dec = select_provider(rev_role, self.quotas(), implementer_provider=impl_provider, now=self._now())
                            if not rev_dec.provider:
                                self._emit(format_notice(f"paused: {rev_dec.reason}", kind="warn", color=color))
                                review_rejected = True
                                break
                            self._emit(format_notice(f"starting {rev_role} (cross-review) with {rev_dec.provider} (implementer: {impl_provider})", kind="info", color=color))
                            rev_out = self.ask(
                                f"Review commit `{committed_sha or self.head_sha()}` implemented by `{impl_provider}`.\n"
                                "Check spec compliance, edge cases, and test quality. Reply with `Spec ✅/❌`, `Approved` or `Rejected`, and any Critical/Important issues.",
                                role=rev_role,
                                forced_provider=rev_dec.provider,
                                forced_reason=f"mandatory cross-review (implementer: {impl_provider})",
                                record_user_turn=False,
                            )
                            if rev_out.response_text:
                                self._emit(format_response_block(rev_out.provider, rev_out.response_text, color=color))
                            rejected = bool(re.search(r"\bREJECTED\b|Não aprovado|Spec\s*❌|Needs fixes", rev_out.response_text, re.I))
                            if not rejected:
                                review_rejected = False
                                break

                            review_rejected = True
                            if review_round >= self.config.max_consecutive_failures:
                                self._emit(format_notice(f"review rejected {review_round}x; pausing for user.", kind="warn", color=color))
                                break

                            fix_role = "implement_strong" if review_round >= 2 else "implement"
                            self._emit(format_notice(f"review ({rev_out.provider}) requested fixes — dispatching {fix_role}...", kind="warn", color=color))
                            fix_out = self.ask(
                                f"The cross-review rejected your commit with these findings:\n\n{rev_out.response_text.strip()}\n\n"
                                "Fix all Critical and Important items, re-run tests, leave edits in the working tree (do NOT run git commit/push), and reply with `Suggested commit: <message>`.",
                                role=fix_role,
                                record_user_turn=False,
                            )
                            if fix_out.response_text:
                                self._emit(format_response_block(fix_out.provider, fix_out.response_text, color=color))
                            if not fix_out.ok or fix_out.status == "PAUSED":
                                break
                            outcome = fix_out
                            impl_provider = fix_out.provider or impl_provider
                            committed_sha = self._commit_tree(fix_out.response_text, step, color=color) or committed_sha

                    if review_rejected:
                        break

                    if committed_sha and self.config.auto_push:
                        branch = self.config.default_branch
                        rc_p, _, err_p = self._git("push", "origin", f"{committed_sha}:{branch}")
                        if rc_p == 0:
                            self._emit(format_notice(f"pushed: origin {committed_sha[:7]}:{branch}", kind="ok", color=color))
                        else:
                            self._emit(format_notice(f"push failed ({err_p}); commit kept locally.", kind="warn", color=color))

                    with self._live_lock:
                        should_pause = self._pause_requested or self._stop_requested
                    if should_pause:
                        self._emit(format_notice("paused by user request.", kind="warn", color=color))
                        break

                    if self.queued_prompt_count() > 0:
                        continue
                    if outcome.status == "PAUSED":
                        self._emit(format_notice(f"paused: {outcome.pause_reason}", kind="warn", color=color))
                        break
                    if outcome.control_signal == "DONE":
                        self._emit(format_notice("goal completed.", kind="ok", color=color))
                        break
                    if outcome.control_signal != "CONTINUE":
                        break
            finally:
                self._live_input = None
                self._live_status = "idle"

        return outcomes

    def _draw_header(self, pf: PreflightReport) -> Optional[str]:
        color = supports_color(self.out)
        clear_screen(self.out)
        quotas = self.quotas(pf)
        now = self._now()
        d_impl = select_provider("implement", quotas, now=now)
        d_rev = select_provider("review", quotas, implementer_provider=d_impl.provider or "", now=now)
        set_terminal_title(f"Overseer · {d_impl.provider or 'waiting'}", self.out)
        self._emit(
            render_banner(
                quotas,
                project_name=self.config.project_name,
                impl_provider=d_impl.provider,
                rev_provider=d_rev.provider,
                now=now,
                color=color,
            )
        )
        self._emit("")
        return d_impl.provider

    def run_repl(self, input_fn: Callable[[str], str] = input, *, draw_initial_header: bool = True) -> int:
        color = supports_color(self.out)
        pf = self.preflight()
        if not pf.ok:
            self._emit(format_notice("blocked by preflight:", kind="error", color=color))
            for chk in pf.checks:
                if not chk.ok:
                    self._emit(f"  [ERR] {chk.name}: {chk.detail}")
            return 1

        if draw_initial_header:
            active_provider = self._draw_header(pf) or ""
            if self.config.decisions_dir:
                ensure_decisions_server(
                    self.repo_root,
                    decisions_dir=self.config.decisions_dir,
                    port=self.config.decisions_port,
                )
        else:
            q_now = self.quotas(pf)
            active_provider = select_provider("implement", q_now, now=self._now()).provider or ""

        while True:
            try:
                raw = input_fn(format_prompt(active_provider, color=color)).strip()
            except (EOFError, KeyboardInterrupt):
                self._emit("\n" + format_notice("closed.", kind="info", color=color))
                return 0
            if not raw:
                continue
            if raw.lower() in ("/exit", "/quit", "exit", "quit"):
                self._emit(format_notice("closed.", kind="info", color=color))
                return 0
            if raw == "/clear":
                active_provider = self._draw_header(pf) or active_provider
                continue
            if raw == "/help":
                self._emit(
                    "Commands:\n"
                    "  /continue [goal]              start continuous autonomous loop\n"
                    "  /quotas                       show 5h + weekly quotas and routing\n"
                    "  /roles                        list specialist profiles\n"
                    "  /role [name|auto]             pin specialist role\n"
                    "  /switch [claude|codex|antigravity|auto]  pin preferred provider\n"
                    "  /decisions                    list pending human decisions\n"
                    "  /answer <id> <option> [note]  record answer for a pending decision\n"
                    "  /status                       show session state and cooldowns\n"
                    "  /clear                        redraw header\n"
                    "  /new                          clear session memory\n"
                    "  /exit                         exit Overseer"
                )
                continue
            if raw == "/quotas":
                q = self.quotas(pf)
                ts = self._now()
                for row in q.values():
                    self._emit(format_colored_quota_row(row, ts, color=color))
                d_impl = select_provider("implement", q, now=ts)
                d_rev = select_provider("review", q, implementer_provider=d_impl.provider or "", now=ts)
                active_provider = d_impl.provider or active_provider
                self._emit(format_notice(f"implement: {d_impl.provider or 'none'} │ review: {d_rev.provider or 'none'}", kind="info", color=color))
                continue
            if raw == "/roles":
                for p in SPECIALISTS.values():
                    self._emit(f"  {p.role:<18s} claude={p.claude_model}/{p.claude_effort:<6s} codex={p.codex_effort:<6s} agy={p.agy_model}")
                continue
            if raw.startswith("/role"):
                parts = raw.split(maxsplit=1)
                target = parts[1].strip().lower() if len(parts) > 1 else "auto"
                sdata = self.session.load()
                if target == "auto":
                    sdata["pinned_role"] = ""
                    self.session.save(sdata)
                    self._emit(format_notice("automatic specialist inference re-enabled.", kind="ok", color=color))
                elif target in SPECIALISTS:
                    sdata["pinned_role"] = target
                    self.session.save(sdata)
                    self._emit(format_notice(f"specialist pinned to '{target}'.", kind="ok", color=color))
                else:
                    self._emit(format_notice(f"valid roles: auto, {', '.join(SPECIALISTS.keys())}", kind="warn", color=color))
                continue
            if raw.startswith("/switch"):
                parts = raw.split(maxsplit=1)
                target = parts[1].strip().lower() if len(parts) > 1 else "auto"
                if target == "auto":
                    self.session.set_pinned_provider("")
                    self._emit(format_notice("automatic quota routing re-enabled.", kind="ok", color=color))
                elif target in ("claude", "codex", "antigravity"):
                    self.session.set_pinned_provider(target)
                    active_provider = target
                    self._emit(format_notice(f"preferred provider pinned to '{target}'.", kind="ok", color=color))
                else:
                    self._emit(format_notice("usage: /switch claude | codex | antigravity | auto", kind="warn", color=color))
                continue
            if raw == "/decisions":
                open_items, answered = self.decisions.open_and_answered()
                if not open_items and not answered:
                    self._emit(format_notice("no pending decisions.", kind="ok", color=color))
                    continue
                for item in open_items:
                    self._emit(f"  [open] {item.get('id')} — {item.get('title') or item.get('titulo')}")
                for pair in answered:
                    ans = pair["answer"]
                    opt = ans.get("option") or ans.get("opcao") or ans.get("escolha")
                    self._emit(f"  [answered] {pair['item'].get('id')} -> {opt}")
                url = ensure_decisions_server(
                    self.repo_root,
                    decisions_dir=self.config.decisions_dir,
                    port=self.config.decisions_port,
                )
                self._emit(format_notice(f"Pending Decisions UI: {url}", kind="info", color=color))
                continue
            if raw.startswith("/answer"):
                parts = raw.split(maxsplit=3)
                if len(parts) < 3:
                    self._emit(format_notice("usage: /answer <id> <option> [note]", kind="warn", color=color))
                    continue
                try:
                    entry = self.decisions.answer(parts[1], parts[2], parts[3] if len(parts) > 3 else "")
                    self._emit(format_notice(f"answer saved: {entry['item_id']} -> {entry['option']}", kind="ok", color=color))
                except KeyError as exc:
                    self._emit(format_notice(str(exc), kind="error", color=color))
                continue
            if raw == "/new":
                self.session.reset()
                active_provider = self._draw_header(pf) or active_provider
                self._emit(format_notice("session memory cleared.", kind="ok", color=color))
                continue
            if raw == "/status":
                sdata = self.session.load()
                self._emit(
                    format_notice(
                        f"turns={sdata.get('turn_count', 0)}, active={sdata.get('active_provider') or '-'}, "
                        f"pinned={sdata.get('pinned_provider') or 'auto'}, cooldowns={self.store.get_cooldowns()}",
                        kind="info",
                        color=color,
                    )
                )
                continue
            if raw.startswith("/continue"):
                goal = raw[len("/continue"):].strip() or "Continue the project following the current plan."
                try:
                    outcomes = self.run_autonomous_loop(goal, draw_header=False)
                except KeyboardInterrupt:
                    self.drain_queued_prompts()
                    self._emit("\n" + format_notice("interrupted — back at prompt.", kind="warn", color=color))
                    continue
                if outcomes and outcomes[-1].provider:
                    active_provider = outcomes[-1].provider
                continue

            pending_prompts: List[str] = [raw]
            while pending_prompts:
                current_prompt = pending_prompts.pop(0)
                live = LiveTerminalInput(self.handle_live_line, on_buffer_change=self._redraw_spinner)
                with live:
                    self._live_input = live
                    try:
                        outcome = self.ask(current_prompt)
                    except KeyboardInterrupt:
                        self.drain_queued_prompts()
                        pending_prompts.clear()
                        self._emit("\n" + format_notice("interrupted — back at prompt.", kind="warn", color=color))
                        outcome = None
                        break
                    except LockHeldError as exc:
                        self._emit(format_notice(str(exc), kind="warn", color=color))
                        outcome = None
                        break
                    finally:
                        self._live_input = None
                        self._live_status = "idle"
                if outcome is None:
                    break
                if outcome.provider:
                    active_provider = outcome.provider
                if outcome.response_text:
                    self._emit(format_response_block(outcome.provider, outcome.response_text, color=color))
                if not outcome.ok or outcome.status == "PAUSED":
                    self._emit(format_notice(outcome.pause_reason, kind="warn", color=color))
                queued = self.drain_queued_prompts()
                if queued:
                    self._emit(format_notice(f"processing {len(queued)} queued prompt(s)...", kind="ok", color=color))
                    pending_prompts.extend(queued)
