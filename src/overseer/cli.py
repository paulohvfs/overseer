"""Command-line entry point for Overseer."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import itertools
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

from . import __version__, resets
from .accounts import account_of
from .config import CONFIG_FILENAMES, ConfigError, load_config
from .live import remember_project
from .orchestrator import Overseer, TurnOutcome, command_meant
from .panel import DEFAULT_PANEL_PORT, run as run_panel
from .preflight import find_executable, path_outside_repo
from .quotas import format_quota_line
from .state import LockHeldError, StateDirError, git_dir, owner_is_running
from .ui import format_notice, format_response_block, plain_line, restore_terminal, supports_color

KNOWN_SUBCOMMANDS = {"chat", "continue", "panel", "doctor", "quotas", "status", "decisions", "answer", "init"}
EXIT_INTERRUPTED = 130  # 128 + SIGINT, what a shell reports for a command stopped with Ctrl+C
# More than it takes to stop what is running and release the lock. A process that is still here after
# this lost the exception that was to end it: Python drops one raised inside a finalizer.
TERMINATION_GRACE_SECONDS = 15.0


def _find_repo_root() -> pathlib.Path:
    """The repository of the working directory, or that directory. This runs before every command, `doctor`
    included, so it must not execute what a clone ships."""
    cwd = pathlib.Path.cwd().resolve()
    # What git will find too. It also has to do when there is no git, or it refuses the repository: with another
    # root the configuration, and the account it names, would not be found.
    root = next((d for d in (cwd, *cwd.parents) if os.path.isfile(d / ".git") or os.path.lexists(d / ".git" / "HEAD")), cwd)
    git = find_executable("git", os.environ.get("PATH"), root)
    if git:
        env = {**os.environ, "PATH": path_outside_repo(os.environ.get("PATH"), root)}
        proc = subprocess.run([git, "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False, env=env)
        if proc.returncode == 0 and proc.stdout.strip():
            return pathlib.Path(proc.stdout.strip()).resolve()
    return root


def _add_global_flags(parser: argparse.ArgumentParser, **default: str) -> None:
    parser.add_argument("--json", action="store_true", help="Emit JSON output where supported", **default)
    parser.add_argument("--auto-commit", dest="auto_commit", action="store_true", help="Enable local auto-commit", **default)
    parser.add_argument("--no-commit", dest="auto_commit", action="store_false", help="Disable local auto-commit", **default)
    parser.add_argument("--auto-push", dest="auto_push", action="store_true", help="Enable auto-push after green verification and cross-review", **default)
    parser.add_argument("--no-push", dest="auto_push", action="store_false", help="Disable auto-push", **default)
    parser.add_argument("--no-verify", action="store_true", help="Skip configured verify_command", **default)
    parser.add_argument("--no-review", action="store_true", help="Skip mandatory cross-review", **default)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="overseer",
        description="Local multi-agent CLI orchestrator (Claude Code, Codex, Antigravity + pluggable adapters).",
    )
    parser.add_argument("--version", action="version", version=f"overseer {__version__}")
    _add_global_flags(parser)
    parser.set_defaults(auto_commit=None, auto_push=None)  # None: keep what the configuration says

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("chat", help="Open interactive orchestrator REPL (default)")

    p_cont = sub.add_parser("continue", help="Run continuous autonomous loop with quota balancing and cross-review")
    p_cont.add_argument("goal", nargs="*", help="Optional goal override")
    how_far = p_cont.add_mutually_exclusive_group()
    how_far.add_argument("--max-steps", type=int, help="Maximum autonomous steps per run (default: no limit)")
    how_far.add_argument("--always", action="store_true", help="Keep going: wait when nobody has quota, and begin again after a pause, until nothing is left to do")

    p_panel = sub.add_parser("panel", help="Open the panel: every project and agent, live, in the browser")
    p_panel.add_argument("path", nargs="*", help="Repositories to add to the list (default: this one)")
    p_panel.add_argument("--port", type=int, default=DEFAULT_PANEL_PORT, help="First port to try (default: %(default)s)")
    p_panel.add_argument("--also-at", default="", metavar="[https://]NAME[:PORT]", help="Another name that leads here, such as the one of `tailscale serve`: it is accepted too, with the key")
    p_panel.add_argument("--no-open", action="store_true", help="Print the address and do not open the browser")

    sub.add_parser("doctor", help="Check available agent CLIs and Git configuration")
    sub.add_parser("quotas", help="Show 5h + weekly quotas and current routing")
    sub.add_parser("status", help="Show session state, cooldowns, and lock")
    sub.add_parser("decisions", help="List open and answered pending decisions")

    p_ans = sub.add_parser("answer", help="Record an answer for a pending decision")
    p_ans.add_argument("item_id", help="Decision ID")
    p_ans.add_argument("option", help="Chosen option ID")
    p_ans.add_argument("note", nargs="*", help="Optional note")

    sub.add_parser("init", help="Create a starter overseer.json in the repository root")

    for command in sub.choices.values():
        # Accepted after the subcommand too. Without a default here, a subcommand that does not
        # repeat the flag keeps the value given before it.
        _add_global_flags(command, default=argparse.SUPPRESS)
    return parser


def _normalize_argv(argv: List[str]) -> Tuple[List[str], Optional[str]]:
    if not argv:
        return ["chat"], None
    global_flags = {"--json", "--auto-commit", "--no-commit", "--auto-push", "--no-push", "--no-verify", "--no-review"}
    idx = 0
    while idx < len(argv) and argv[idx] in global_flags:
        idx += 1
    if idx == len(argv):
        return argv + ["chat"], None
    alone = len(argv) == idx + 1 or argv[idx + 1].startswith("-")
    if alone and argv[idx].lower() in ("help", "version"):
        # A question about Overseer itself; followed by other words it is a prompt ("help me fix...").
        return argv[:idx] + [f"--{argv[idx].lower()}"] + argv[idx + 1:], None
    if not alone and argv[idx].lower() == "help" and argv[idx + 1].lower() in KNOWN_SUBCOMMANDS | {"help", "version"}:
        if len(argv) == idx + 2 or argv[idx + 2].startswith("-"):
            if argv[idx + 1].lower() not in KNOWN_SUBCOMMANDS:
                return argv[:idx] + [f"--{argv[idx + 1].lower()}"] + argv[idx + 2:], None
            return argv[:idx] + [argv[idx + 1].lower(), "--help"] + argv[idx + 2:], None
    if argv[idx] in KNOWN_SUBCOMMANDS or argv[idx].startswith("-"):
        # Anything that looks like a flag goes to argparse (which rejects unknown ones) instead
        # of being sent to an agent as a prompt.
        return argv, None
    return argv[:idx] + ["chat"], " ".join(argv[idx:]).strip()


def _mistyped_subcommand(prompt: str) -> str:
    """The command that a prompt of one word, or of `help` and one word, probably meant (flags aside),
    or "" when it is a prompt."""
    words = [word.lower() for word in itertools.takewhile(lambda word: not word.startswith("-"), prompt.split())]
    known, before = KNOWN_SUBCOMMANDS | {"help", "version"}, ""
    if len(words) == 2 and words[0] == "help":
        known, before = KNOWN_SUBCOMMANDS, "help "
    elif len(words) != 1:
        return ""
    meant = command_meant(words[-1], known)
    return before + meant if meant else ""


def _loop_exit_code(overseer: Overseer, outcomes: List[TurnOutcome]) -> int:
    """0 only when nothing is left for the user to solve. `outcomes` holds the implementation
    turns; a failed gate or push shows only in `loop_failed`, and a /pause or /stop between
    turns only in the request flags."""
    last = outcomes[-1] if outcomes else None
    if last is None or not last.ok or last.status == "PAUSED":
        return 1
    return 1 if overseer.loop_failed or overseer._pause_requested or overseer._stop_requested else 0


@contextlib.contextmanager
def _exit_on_termination() -> Iterator[None]:
    """Makes SIGTERM, SIGHUP (the terminal was closed) and SIGQUIT (Ctrl+\\) end Overseer with an exception.

    Agents, git and the verify command run in sessions of their own, which these signals do not reach.
    They are stopped, and the lock released, only by unwinding. While that happens other signals are
    ignored, Ctrl+C included: one more exception could cut it short.
    """
    previous: Dict[int, Any] = {}
    leaving_since: Optional[float] = None

    def leave(signum: int, _frame: object) -> None:
        nonlocal leaving_since
        now = time.monotonic()
        if leaving_since is not None and now - leaving_since < TERMINATION_GRACE_SECONDS:
            return
        leaving_since = now
        if signal.SIGINT not in previous:
            previous[signal.SIGINT] = signal.signal(signal.SIGINT, leave)
        restore_terminal()
        raise SystemExit(128 + signum)

    if threading.current_thread() is threading.main_thread():  # the only one that may set handlers
        for name in ("SIGTERM", "SIGHUP", "SIGQUIT"):  # Windows has only the first
            signum = getattr(signal, name, None)
            if signum is not None and signal.getsignal(signum) is signal.SIG_DFL:  # `nohup` stays in charge
                previous[signum] = signal.signal(signum, leave)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def main(argv: Optional[List[str]] = None) -> int:
    try:
        with _exit_on_termination():
            return _run(list(sys.argv[1:] if argv is None else argv))
    except LockHeldError as exc:
        print(f"[overseer] {plain_line(exc)}", file=sys.stderr)
        return 1
    except StateDirError as exc:
        print(f"[overseer] {plain_line(exc)}", file=sys.stderr)
        return 2
    except OSError as exc:  # a full disk, a file that cannot be replaced
        print(f"[overseer] {plain_line(exc)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n[overseer] interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    finally:
        restore_terminal()  # a Ctrl+C may have cut short what gives it back after a turn


def _run(raw_argv: List[str]) -> int:
    for name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, name) is None:  # closed by whoever started Overseer: the next file opened would take its number
            setattr(sys, name, open(os.devnull, mode, encoding="utf-8"))
    normalized, direct_prompt = _normalize_argv(raw_argv)
    parser = build_parser()
    args = parser.parse_args(normalized)
    meant = _mistyped_subcommand(direct_prompt or "")
    if meant:
        parser.error(f"unknown command `{direct_prompt}` (did you mean `{meant}`?)")
    if direct_prompt and direct_prompt.startswith("/"):
        name = direct_prompt.split()[0][1:].lower()
        command = f"; from the shell, use `overseer {name}`" if name in KNOWN_SUBCOMMANDS else ""
        parser.error(
            "nothing was sent to an agent: a prompt cannot start with `/`. "
            f"Slash commands are typed inside a session, which `overseer` starts{command}."
        )
    if args.command == "continue" and [word.lower() for word in args.goal] == ["help"]:
        parser.parse_args(["continue", "--help"])  # prints it and exits
    # A typed byte that is not UTF-8 becomes U+FFFD, and not an error that ends the prompt. Not possible
    # when stdin is not a text file, or was read already.
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdin.reconfigure(errors="replace")  # type: ignore[union-attr]

    repo_root = _find_repo_root()
    if args.command == "panel":
        roots = [pathlib.Path(path).expanduser().resolve() for path in args.path] or ([repo_root] if git_dir(repo_root) else [])
        for missing in (root for root in roots if not root.is_dir()):
            parser.error(f"no such folder: {plain_line(missing)}")
        for root in reversed(roots):
            remember_project(root)
        return run_panel(roots, port=args.port, open_page=not args.no_open, also_at=args.also_at)
    try:
        cfg = load_config(repo_root)
    except ConfigError as exc:
        print(f"[overseer] invalid configuration: {plain_line(exc)}", file=sys.stderr)
        return 2
    if cfg.default_branch != "main":
        print("[overseer] `default_branch` has no effect any more: pushes go to the branch you are on. Remove it from the configuration.", file=sys.stderr)
    if args.auto_commit is not None:
        cfg.auto_commit = args.auto_commit
    if args.auto_push is not None:
        cfg.auto_push = args.auto_push
    if args.no_verify:
        cfg.run_verify = False
    if args.no_review:
        cfg.cross_review = False

    overseer = Overseer(cfg)
    overseer.no_review = args.no_review

    if args.command == "init":
        for name in CONFIG_FILENAMES:
            if os.path.lexists(repo_root / name):
                print(f"Already exists: {repo_root / name}", file=sys.stderr)
                return 1
        target = repo_root / CONFIG_FILENAMES[0]
        starter = {
            "project_name": repo_root.name,
            "state_file": "",
            "verify_command": "",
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
            print(f"Repository: {plain_line(pf.repo_root)}")
            for chk in pf.checks:
                mark = "OK  " if chk.ok else "FAIL"
                print(f"  [{mark}] {plain_line(f'{chk.name}: {chk.detail}')}")
            print(f"Overall: {'READY' if pf.ok else 'BLOCKED'}")
        return 0 if pf.ok else 1

    if args.command == "quotas":
        pf = overseer.preflight()
        quotas = overseer.quotas(pf, wait=True)
        now = time.time()
        impl, rev = overseer.current_route(quotas, now)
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
                print(format_quota_line(dataclasses.replace(q, reason=plain_line(q.reason)), now))
            free = resets.in_words(account_of(resets.PROVIDER, cfg, pf.provider_env.get(resets.PROVIDER, {})), now)
            if free and free["count"]:
                until = f", {'expires' if free['count'] == 1 else 'the first expires'} {time.strftime('%m/%d %H:%M', time.localtime(free['ends'][0]))}" if free["ends"] else ""
                print(f"{resets.PROVIDER:11s}: {free['count']} free reset{'' if free['count'] == 1 else 's'} of its quota{until}. Its page in `overseer panel` uses it")
            for label, decision in (("implement", impl), ("review", rev)):
                print(f"{label:11s}: {decision.provider or 'none'} ({plain_line(decision.reason)})")
        return 0

    if args.command == "status":
        sdata = overseer.session.load()
        lock = overseer.store.read_lock()
        payload = {
            "lock": lock,
            # Left by a process that was killed: nobody holds the repository.
            "lock_stale": lock is not None and not owner_is_running(lock),
            "cooldowns": overseer.store.get_cooldowns(),
            "failed_logins": sorted(overseer.store.failed_logins()),
            "active_provider": sdata.get("active_provider"),
            "pinned_provider": sdata.get("pinned_provider"),
            "turn_count": sdata.get("turn_count", 0),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            stale = f"no (stale: left by PID {lock.get('pid')}, which has ended; the next run replaces it)" if payload["lock_stale"] else ""
            for label, value in (
                ("Lock active", stale or lock or "no"),
                ("Active provider", payload["active_provider"] or "-"),
                ("Pinned provider", payload["pinned_provider"] or "auto"),
                ("Turns", payload["turn_count"]),
                ("Cooldowns", payload["cooldowns"] or "{}"),
                *([("Login failed", ", ".join(payload["failed_logins"]))] if payload["failed_logins"] else []),
            ):
                print(f"{label:15s} : {plain_line(value)}")
        return 0

    if args.command == "decisions":
        unread = overseer.decisions.unread_warning()
        if unread:
            print(f"[overseer] {unread}", file=sys.stderr)
        open_items, answered = overseer.decisions.open_and_answered()
        if args.json:
            print(json.dumps({"open": open_items, "answered": answered}, indent=2))
        else:
            for item in open_items:
                print(plain_line(f"[open] {item.get('id')}: {item.get('title') or item.get('titulo') or ''}"))
            for pair in answered:
                ans = pair["answer"]
                opt = ans.get("option") or ans.get("opcao") or ans.get("escolha")
                note = ans.get("note") or ans.get("nota") or ans.get("texto") or ""
                suffix = f" ({note})" if note else ""
                print(plain_line(f"[answered] {pair['item'].get('id')}: {opt}{suffix}"))
        return 0

    if args.command == "answer":
        try:
            entry = overseer.decisions.answer_typed(args.item_id, args.option, " ".join(args.note))
        except (KeyError, ValueError) as exc:
            # str() of a KeyError is the repr of its message, quotes included.
            print(f"[overseer] {plain_line(exc.args[0] if exc.args else exc)}", file=sys.stderr)
            return 2
        if entry.get("warning"):
            print(f"[overseer] {plain_line(entry['warning'])}", file=sys.stderr)
        saved = plain_line(f"Saved: {entry['item_id']} -> {entry['option'] or entry['note']}")
        print(json.dumps({"ok": True, "answer": entry}, indent=2) if args.json else saved)
        return 0

    remember_project(repo_root)  # what is left runs agents here
    if args.command == "continue":
        goal = " ".join(args.goal).strip()
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        try:
            code = _loop_exit_code(overseer, overseer.run_autonomous_loop(goal, max_steps=args.max_steps, always=args.always))
        except KeyboardInterrupt:
            if not interactive:
                raise
            # Typed for the loop that was just stopped: the prompt must not run them later.
            dropped = len(overseer.drain_queued_prompts())
            detail = f" {dropped} queued prompt(s) discarded." if dropped else ""
            print("\n" + format_notice(f"interrupted — back at prompt.{detail}", kind="warn", color=supports_color()))
            code = EXIT_INTERRUPTED
        if interactive:
            # The exit code is about the loop this command ran, not about what is typed afterwards.
            return overseer.run_repl(draw_initial_header=False) or code
        return code

    if direct_prompt:
        pf = overseer.preflight()
        if pf.ok:
            overseer._draw_header(pf)
        outcome = overseer.ask(direct_prompt)
        if outcome.response_text:
            print(format_response_block(outcome.provider, outcome.response_text, color=supports_color()))
        if not outcome.ok or outcome.status == "PAUSED":
            print(f"[overseer] {plain_line(outcome.pause_reason)}", file=sys.stderr)
            return 1
        overseer.tell_uncommitted("overseer continue", color=supports_color())
        return 0

    return overseer.run_repl()


if __name__ == "__main__":
    raise SystemExit(main())
