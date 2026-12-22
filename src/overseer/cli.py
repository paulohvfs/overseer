"""Command-line entry point for Overseer."""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time
from typing import List, Optional, Tuple

from .config import load_config
from .orchestrator import Overseer
from .quotas import format_quota_line
from .router import select_provider
from .ui import format_notice, format_response_block, supports_color

KNOWN_SUBCOMMANDS = {"chat", "continue", "doctor", "quotas", "status", "decisions", "answer", "init"}


def _find_repo_root() -> pathlib.Path:
    proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return pathlib.Path(proc.stdout.strip()).resolve()
    return pathlib.Path.cwd().resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="overseer",
        description="Local multi-agent CLI orchestrator (Claude Code, Codex, Antigravity + pluggable adapters).",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output where supported")
    parser.add_argument("--auto-commit", dest="auto_commit", action="store_true", default=None, help="Enable local auto-commit")
    parser.add_argument("--no-commit", dest="auto_commit", action="store_false", help="Disable local auto-commit")
    parser.add_argument("--auto-push", dest="auto_push", action="store_true", default=None, help="Enable auto-push after green verification and cross-review")
    parser.add_argument("--no-push", dest="auto_push", action="store_false", help="Disable auto-push")
    parser.add_argument("--no-verify", action="store_true", help="Skip configured verify_command")
    parser.add_argument("--no-review", action="store_true", help="Skip mandatory cross-review")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("chat", help="Open interactive orchestrator REPL (default)")

    p_cont = sub.add_parser("continue", help="Run continuous autonomous loop with quota balancing and cross-review")
    p_cont.add_argument("goal", nargs="*", help="Optional goal override")
    p_cont.add_argument("--max-steps", type=int, default=10, help="Maximum autonomous steps per run")

    sub.add_parser("doctor", help="Check available agent CLIs and Git configuration")
    sub.add_parser("quotas", help="Show 5h + weekly quotas and current routing")
    sub.add_parser("status", help="Show session state, cooldowns, and lock")
    sub.add_parser("decisions", help="List open and answered pending decisions")

    p_ans = sub.add_parser("answer", help="Record an answer for a pending decision")
    p_ans.add_argument("item_id", help="Decision ID")
    p_ans.add_argument("option", help="Chosen option ID")
    p_ans.add_argument("note", nargs="*", help="Optional note")

    sub.add_parser("init", help="Create a starter overseer.json in the repository root")
    return parser


def _normalize_argv(argv: List[str]) -> Tuple[List[str], Optional[str]]:
    if not argv:
        return ["chat"], None
    global_flags = {"--json", "--auto-commit", "--no-commit", "--auto-push", "--no-push", "--no-verify", "--no-review"}
    idx = 0
    while idx < len(argv) and argv[idx] in global_flags:
        idx += 1
    if idx >= len(argv):
        return argv + ["chat"], None
    if argv[idx] in ("-h", "--help") or argv[idx] in KNOWN_SUBCOMMANDS:
        return argv, None
    return argv[:idx] + ["chat"], " ".join(argv[idx:]).strip()


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    normalized, direct_prompt = _normalize_argv(raw_argv)
    args = build_parser().parse_args(normalized)

    repo_root = _find_repo_root()
    cfg = load_config(repo_root)
    if args.auto_commit is not None:
        cfg.auto_commit = args.auto_commit
    if args.auto_push is not None:
        cfg.auto_push = args.auto_push
    if args.no_verify:
        cfg.run_verify = False
    if args.no_review:
        cfg.cross_review = False

    overseer = Overseer(cfg)

    if args.command == "init":
        target = repo_root / "overseer.json"
        if target.exists():
            print(f"Already exists: {target}", file=sys.stderr)
            return 1
        starter = {
            "project_name": repo_root.name,
            "state_file": "",
            "verify_command": "",
            "default_branch": "main",
            "auto_commit": True,
            "auto_push": False,
            "cross_review": True,
            "five_hour_limit_pct": 80,
            "weekly_limit_pct": 90,
        }
        target.write_text(json.dumps(starter, indent=2) + "\n", encoding="utf-8")
        print(f"Created {target}")
        return 0

    if args.command == "doctor":
        pf = overseer.preflight()
        if args.json:
            print(json.dumps(pf.to_dict(), indent=2))
        else:
            print(f"Repository: {pf.repo_root}")
            for chk in pf.checks:
                mark = "OK  " if chk.ok else "FAIL"
                print(f"  [{mark}] {chk.name}: {chk.detail}")
            print(f"Overall: {'READY' if pf.ok else 'BLOCKED'}")
        return 0 if pf.ok else 1

    if args.command == "quotas":
        pf = overseer.preflight()
        quotas = overseer.quotas(pf)
        now = time.time()
        impl = select_provider("implement", quotas, now=now)
        rev = select_provider("review", quotas, implementer_provider=impl.provider or "", now=now)
        if args.json:
            print(
                json.dumps(
                    {
                        "quotas": {k: v.to_dict(now) for k, v in quotas.items()},
                        "routing": {
                            "implement": impl.provider,
                            "implement_reason": impl.reason,
                            "review": rev.provider,
                            "review_reason": rev.reason,
                        },
                    },
                    indent=2,
                )
            )
        else:
            for q in quotas.values():
                print(format_quota_line(q, now))
            print(f"implement  : {impl.provider or 'none'} ({impl.reason})")
            print(f"review     : {rev.provider or 'none'} ({rev.reason})")
        return 0

    if args.command == "status":
        sdata = overseer.session.load()
        payload = {
            "lock": overseer.store.read_lock(),
            "cooldowns": overseer.store.get_cooldowns(),
            "active_provider": sdata.get("active_provider"),
            "pinned_provider": sdata.get("pinned_provider"),
            "turn_count": sdata.get("turn_count", 0),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Lock active     : {payload['lock'] or 'no'}")
            print(f"Active provider : {payload['active_provider'] or '-'}")
            print(f"Pinned provider : {payload['pinned_provider'] or 'auto'}")
            print(f"Turns           : {payload['turn_count']}")
            print(f"Cooldowns       : {payload['cooldowns'] or '{}'}")
        return 0

    if args.command == "decisions":
        open_items, answered = overseer.decisions.open_and_answered()
        if args.json:
            print(json.dumps({"open": open_items, "answered": answered}, indent=2))
        else:
            for item in open_items:
                print(f"[open] {item.get('id')}: {item.get('title') or item.get('titulo') or ''}")
            for pair in answered:
                ans = pair["answer"]
                opt = ans.get("option") or ans.get("opcao") or ans.get("escolha")
                note = ans.get("note") or ans.get("nota") or ans.get("texto") or ""
                suffix = f" ({note})" if note else ""
                print(f"[answered] {pair['item'].get('id')}: {opt}{suffix}")
        return 0

    if args.command == "answer":
        try:
            entry = overseer.decisions.answer(args.item_id, args.option, " ".join(args.note))
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"ok": True, "answer": entry}, indent=2) if args.json else f"Saved: {entry['item_id']} -> {entry['option']}")
        return 0

    if args.command == "continue":
        goal = " ".join(args.goal).strip() or "Continue the project following the current plan."
        try:
            outcomes = overseer.run_autonomous_loop(goal, max_steps=args.max_steps)
        except KeyboardInterrupt:
            print("\n" + format_notice("interrupted — back at prompt.", kind="warn", color=supports_color()))
            outcomes = []
        if sys.stdin.isatty() and sys.stdout.isatty():
            return overseer.run_repl(draw_initial_header=False)
        return 0 if outcomes and outcomes[-1].ok else 1

    if direct_prompt:
        pf = overseer.preflight()
        if pf.ok:
            overseer._draw_header(pf)
        outcome = overseer.ask(direct_prompt)
        if outcome.response_text:
            print(format_response_block(outcome.provider, outcome.response_text, color=supports_color()))
        if not outcome.ok or outcome.status == "PAUSED":
            print(f"[overseer] {outcome.pause_reason}", file=sys.stderr)
            return 1
        return 0

    return overseer.run_repl()


if __name__ == "__main__":
    raise SystemExit(main())
