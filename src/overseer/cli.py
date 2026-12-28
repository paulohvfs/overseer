"""Command-line entry point for Overseer."""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import time
from typing import Callable, List, Optional, Tuple

from . import __version__
from .board import agent_rows
from .config import CONFIG_FILENAMES, ConfigError, load_config
from .environment import clean, hidden, hide, those_like, unhide
from .live import remember_project
from .orchestrator import Overseer, TurnOutcome, command_meant, interrupted_notice
from .panel import DEFAULT_PANEL_PORT, run as run_panel
from .preflight import find_executable, path_outside_repo
from .providers import exit_on_termination
from .state import LockHeldError, StateDirError, git_dir, owner_is_running
from .stories import AGENTS, CHECKERS, DELIVERIES, MERGERS, StoryBook, StoryRefused, pass_on, view as view_stories
from .ui import format_notice, format_response_block, plain_line, restore_terminal, supports_color

KNOWN_SUBCOMMANDS = {"chat", "continue", "panel", "doctor", "recap", "quotas", "reset", "status", "decisions", "answer", "stories", "connections", "variables", "init"}
EXIT_INTERRUPTED = 130  # 128 + SIGINT, what a shell reports for a command stopped with Ctrl+C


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
    p_cont.add_argument("--stories", action="store_true", help="Go story by story: divide the next epic into stories, and build one, or with --always one after the other")
    p_cont.add_argument("--deliver", choices=DELIVERIES, help="With --stories: send each story straight to the branch (main), or as a pull request (pr). It is remembered")
    p_cont.add_argument("--merge", choices=MERGERS, help="With --deliver pr: who merges a pull request that passes. It is remembered")
    p_cont.add_argument("--checks", choices=CHECKERS, help="With --deliver pr: whether the checks run in the project while the agents wait (here), in a copy of it while they go on (copy), or only in CI (ci). It is remembered")
    p_cont.add_argument("--agents", type=int, choices=AGENTS, help="With --merge overseer and --always: how many agents build at the same time, each a story of its own. It is remembered")
    how_far.add_argument("--always", action="store_true", help="Keep going: wait when nobody has quota, and begin again after a pause, until nothing is left to do")

    p_panel = sub.add_parser("panel", help="Open the panel: every project and agent, live, in the browser")
    p_panel.add_argument("path", nargs="*", help="Repositories to add to the list (default: this one)")
    p_panel.add_argument("--port", type=int, default=DEFAULT_PANEL_PORT, help="First port to try (default: %(default)s)")
    p_panel.add_argument("--also-at", default="", metavar="[https://]NAME[:PORT]", help="Another name that leads here, such as the one of `tailscale serve`: it is accepted too, with the key")
    p_panel.add_argument("--no-open", action="store_true", help="Print the address and do not open the browser")

    sub.add_parser("doctor", help="Check available agent CLIs and Git configuration")
    sub.add_parser("quotas", help="Show what each agent has left of its quota, and until when")
    p_reset = sub.add_parser("reset", help="Show the free resets of the quota, or use one now")
    p_reset.add_argument("provider", nargs="?", default="", help="codex, to use the one that expires first")
    p_recap = sub.add_parser("recap", help="Tell what was done while you were away")
    p_recap.add_argument("all", nargs="?", choices=["all"], help="Also the turns that led to no commit")
    sub.add_parser("status", help="Show session state, cooldowns, and lock")
    sub.add_parser("decisions", help="Show the decisions that wait for your answer")

    p_ans = sub.add_parser("answer", help="Record an answer for a pending decision")
    p_ans.add_argument("item_id", help="Decision ID")
    p_ans.add_argument("option", help="Chosen option ID")
    p_ans.add_argument("note", nargs="*", help="Optional note")

    p_stories = sub.add_parser("stories", help="Show the stories of the project, or change them: `overseer stories help`")
    p_stories.add_argument("words", nargs="*", metavar="command", help="add, approve, change, reply, remove, merged, ideas, take, epics, epic, move, deliver, merge or agents, and what it needs")

    p_connections = sub.add_parser("connections", help="Show what the agents reach through MCP, such as Figma, or add a service")
    p_connections.add_argument("words", nargs=argparse.REMAINDER, metavar="command", help="add, login, allow or remove, and what it needs. The name of an agent before it means only that one")

    p_variables = sub.add_parser("variables", help="Show which variables of your terminal the agents do not get, such as the keys of other work, or hide some")
    p_variables.add_argument("what", nargs="?", choices=["hide", "unhide"])
    p_variables.add_argument("names", nargs="*", metavar="NAME", help="`*` stands for any letters, as in 'WORK_*'")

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


def main(argv: Optional[List[str]] = None) -> int:
    return in_terminal(lambda: _run(list(sys.argv[1:] if argv is None else argv)))


def in_terminal(run: Callable[[], int]) -> int:
    """Its exit code, whatever ends it, with the terminal as it was."""
    try:
        with exit_on_termination(restore_terminal):
            return run()
    except LockHeldError as exc:
        print(f"[overseer] {plain_line(exc)}", file=sys.stderr)
        return 1
    except StoryRefused as exc:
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


def _variables(what: Optional[str], given: List[str]) -> int:
    if what and not given:
        print(f"[overseer] which ones? As in `overseer variables {what} 'WORK_*'`", file=sys.stderr)
        return 1
    try:
        if what:
            (hide if what == "hide" else unhide)(given)
    except ValueError as exc:
        print(f"[overseer] {plain_line(exc)}", file=sys.stderr)
        return 1
    names = hidden()
    here = those_like(names, os.environ)
    print(f"Hidden from the agents: {plain_line(', '.join(names))}" if names else "Nothing is hidden: agents get every variable of the terminal that Overseer is started in. Hide some with `overseer variables hide 'WORK_*'`")
    if names:
        print(f"In this terminal: {plain_line(', '.join(here))}" if here else "This terminal has none of them")
    return 0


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

    if args.command == "variables":
        return _variables(args.what, args.names)
    clean(os.environ)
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
            standing, cols = overseer.standing(quotas, now), shutil.get_terminal_size((100, 30)).columns
            print("\n".join(agent_rows(quotas, standing, now=now, cols=cols, detail=True, shell=True, color=supports_color())))
        return 0

    if args.command == "reset":
        return 0 if overseer.reset_command(args.provider, shell=True, color=supports_color()) else 1

    if args.command == "recap":
        print(overseer.recap(every=bool(args.all), shell=True, color=supports_color()))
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
            color, pid = supports_color(), lock.get("pid") if lock else None
            left = f". PID {pid} left its lock behind, and the next run replaces it" if payload["lock_stale"] else ""
            print("\n".join([format_notice(f"Overseer works here now (PID {pid})" if lock and not left else f"Nothing runs here{left}", color=color), *overseer.told_status(color=color)]))
        return 0

    if args.command == "decisions":
        unread = overseer.decisions.unread_warning()
        if unread:
            print(f"[overseer] {unread}", file=sys.stderr)
        open_items, answered = overseer.decisions.open_and_answered()
        if args.json:
            print(json.dumps({"open": open_items, "answered": answered}, indent=2))
        else:
            color = supports_color()
            none = [] if unread else [format_notice("No decision waits for you", kind="ok", color=color)]
            print("\n".join(overseer.told_decisions(open_items, answered, shell=True, color=color) or none))
        return 0

    if args.command == "answer":
        try:
            entry = overseer.decisions.answer_typed(args.item_id, args.option, " ".join(args.note))
        except (KeyError, ValueError) as exc:
            # str() of a KeyError is the repr of its message, quotes included.
            print(f"[overseer] {plain_line(exc.args[0] if exc.args else exc)}", file=sys.stderr)
            return 2
        pass_on(overseer.decisions, args.item_id)
        if entry.get("warning"):
            print(f"[overseer] {plain_line(entry['warning'])}", file=sys.stderr)
        saved = plain_line(f"Saved: {entry['item_id']} -> {entry['option'] or entry['note']}")
        print(json.dumps({"ok": True, "answer": entry}, indent=2) if args.json else saved)
        return 0

    if args.command == "connections":
        # `add files "npx -y a-server"` has the command in one word, and `add files npx -y a-server "/my work"` does not
        whole = " ".join(args.words) if len(args.words) <= 4 and " " in "".join(args.words[-1:]) else shlex.join(args.words)
        return 0 if overseer.connections_command(whole, shell=True, color=supports_color()) else 1

    if args.command == "stories":
        words = " ".join(args.words)
        if args.json and not words:
            print(json.dumps(view_stories(StoryBook(repo_root).read()), indent=2, ensure_ascii=False))
            return 0
        if words.lower() in ("start", "nonstop"):
            parser.error(f"`overseer continue --stories{' --always' if words.lower() == 'nonstop' else ''}` starts it")
        remember_project(repo_root)
        return 0 if overseer.stories_command(words, shell=True, color=supports_color()) else 1

    if args.command == "continue" and (args.stories or args.deliver or args.merge or args.checks or args.agents):
        if not args.stories:
            parser.error("--deliver, --merge, --checks and --agents go with --stories")
        if args.goal or args.max_steps is not None:
            parser.error("with --stories the goal of a run is one story after the other. `overseer stories add` puts one of yours in")
        StoryBook(repo_root).choose(way="stories", deliver=args.deliver or "", merge=args.merge or "", checks=args.checks or "", agents=args.agents or 0)
    remember_project(repo_root)  # what is left runs agents here
    overseer.presence.typed(time.time())
    if args.command == "continue":
        goal = " ".join(args.goal).strip()
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        try:
            code = _loop_exit_code(overseer, overseer.run_autonomous_loop(goal, max_steps=args.max_steps, always=args.always, stories=args.stories))
        except KeyboardInterrupt:
            if not interactive:
                raise
            # Typed for the loop that was just stopped: the prompt must not run them later.
            print("\n" + interrupted_notice(len(overseer.drain_queued_prompts()), color=supports_color()))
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
