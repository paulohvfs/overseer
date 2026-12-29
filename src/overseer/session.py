"""Persistent cross-provider conversation memory and unified prompt builder."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import os
import pathlib
import shlex
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .state import SetAsideHandler, atomic_write_json, guard_for, make_state_dir, private_dir, read_json_or_set_aside
from .words import clock

SESSION_SCHEMA_VERSION = 1
MAX_RECENT_TURNS = 12
MAX_TURN_CHARS = 1800
MAX_STATE_EXCERPT_CHARS = 3500
# What `.overseer/runs` keeps: a turn leaves about four files, and a log may have several megabytes.
MAX_RUN_FILES = 400
MAX_RUN_BYTES = 200 * 1024 * 1024
RECOVERY_PATCH_SECONDS = 30 * 86400


@dataclasses.dataclass
class SessionTurn:
    role: str  # user | assistant | system
    content: str
    provider: str = ""
    ts: float = dataclasses.field(default_factory=time.time)
    head_sha: str = ""
    story: int = 0  # that was built then
    goal: bool = False  # that story itself, which each of its turns gets in full

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SessionTurn":
        fields = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in fields})


def _without_nul(text: str) -> str:
    """The agent CLIs take the prompt as a program argument, which cannot carry a NUL."""
    return text.replace("\0", "")


class SessionStore:
    """Stores unified conversation history in <repo>/.overseer/session.json."""

    def __init__(self, repo_root: pathlib.Path, *, on_set_aside: Optional[SetAsideHandler] = None) -> None:
        self.repo_root = repo_root.resolve()
        self.root = self.repo_root / ".overseer"
        self.session_path = self.root / "session.json"
        self.runs_dir = self.turns_dir = self.root / "runs"
        self._on_set_aside = on_set_aside
        self._guard = guard_for(self.root)
        # As last read or written, and under which taking of the repository: a turn may delete the file.
        self._kept: Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]] = (None, None)

    def load(self) -> Dict[str, Any]:
        """The session, with every field present and of the right type whatever the file holds."""
        with self._guard.hold():
            kept = self._recall()
            tell = self._on_set_aside if kept is None else None
            data = read_json_or_set_aside(self.session_path, tell) if self.session_path.is_file() else None
        if data is None:
            data = kept or {"updated_at": time.time()}
        data.setdefault("schema_version", SESSION_SCHEMA_VERSION)
        for name in ("active_provider", "pinned_provider", "pinned_role"):
            if not isinstance(data.get(name), str):
                data[name] = ""
        if not isinstance(data.get("provider_session_ids"), dict):
            data["provider_session_ids"] = {}
        turns = data.get("turns")
        data["turns"] = [
            turn
            for turn in (turns if isinstance(turns, list) else [])
            if isinstance(turn, dict) and isinstance(turn.get("role"), str) and isinstance(turn.get("content"), str)
        ]
        if not isinstance(data.get("turn_count"), int):
            data["turn_count"] = len(data["turns"])
        self._remember(data)
        return data

    def _remember(self, data: Dict[str, Any]) -> None:
        self._kept = (copy.deepcopy(data), self._guard.lock_payload if self._guard.lock_depth else None)

    def _recall(self) -> Optional[Dict[str, Any]]:
        """The session this process has seen since it took the repository. Outside of that, a file that is
        gone was deleted by the user."""
        data, lock = self._kept
        return copy.deepcopy(data) if self._guard.lock_depth and lock is self._guard.lock_payload else None

    def save(self, data: Dict[str, Any]) -> None:
        make_state_dir(self.root)
        data["schema_version"] = SESSION_SCHEMA_VERSION
        data["updated_at"] = time.time()
        with self._guard.hold():
            atomic_write_json(self.session_path, data)
            self._remember(data)

    def restore(self) -> None:
        """Writes the session back when the file is gone after a turn."""
        with self._guard.hold():
            data = self._recall()
            if data is not None and not self.session_path.is_file():
                self.save(data)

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
        self._set("pinned_provider", provider)

    def set_pinned_role(self, role: str) -> None:
        self._set("pinned_role", role)

    def _set(self, name: str, value: str) -> None:
        with self._guard.hold():
            data = self.load()
            data[name] = value
            self.save(data)

    def append_turn(
        self,
        *,
        role: str,
        content: str,
        provider: str = "",
        head_sha: str = "",
        provider_session_id: str = "",
        story: int = 0,
        goal: bool = False,
    ) -> int:
        turn = SessionTurn(role=role, content=_without_nul(content).strip(), provider=provider, head_sha=head_sha, story=story, goal=goal)
        with self._guard.hold():
            data = self.load()
            data["turns"] = [*data["turns"], turn.to_dict()][-60:]
            data["turn_count"] += 1
            if provider:
                data["active_provider"] = provider
                if provider_session_id:
                    data["provider_session_ids"][provider] = provider_session_id
            self.save(data)
        return data["turn_count"]

    def keep_turns_in(self, runs: pathlib.Path, name: str) -> None:
        """For a worktree that may be taken away: the files of its turns are in a folder of those of the project."""
        self.runs_dir, self.turns_dir = runs, runs / name
        with self._guard.hold(), contextlib.suppress(OSError):
            data = self.load()
            last = max((int(path.name.split("-")[1]) for path in self.turns_dir.glob("turn-*-*-out.md") if path.name.split("-")[1].isdigit()), default=0)
            if data["turn_count"] < last:  # another worktree was there before
                self.save({**data, "turn_count": last})

    def log_name(self, path: pathlib.Path) -> str:
        """What the panel calls the log of a turn."""
        return path.relative_to(self.runs_dir).as_posix()

    def ensure_turns_dir(self) -> None:
        """Prompts, answers, logs and patches quote the repository and the conversation."""
        make_state_dir(self.root)  # first: a parent created on the way would have the default mode
        private_dir(self.runs_dir)
        private_dir(self.turns_dir)

    def prune_turns_dir(self) -> None:
        """Deletes the oldest turn files above the limits. A recovery patch may be the only copy of
        unfinished work, so it goes by age alone."""
        files: List[Tuple[float, int, str]] = []
        with contextlib.suppress(OSError), os.scandir(self.turns_dir) as entries:
            for entry in entries:
                if entry.name.startswith(("turn-", ".turn-")) and entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    files.append((info.st_mtime, info.st_size, entry.path))
        oldest_patch = time.time() - RECOVERY_PATCH_SECONDS
        kept = kept_bytes = 0
        for modified, size, path in sorted(files, reverse=True):
            if path.endswith(".patch"):
                expired = modified < oldest_patch
            else:
                kept += 1
                kept_bytes += size
                expired = kept > MAX_RUN_FILES or kept_bytes > MAX_RUN_BYTES
            if expired:
                with contextlib.suppress(OSError):
                    os.unlink(path)

    def recent_turns(self, limit: int = MAX_RECENT_TURNS, *, story: Optional[int] = None) -> List[SessionTurn]:
        """The last ones. For a `story` those about it, and what the user said lately about anything: the other answers are about
        other work. With 0 it is only what the user said."""
        turns = [SessionTurn.from_dict(item) for item in self.load()["turns"]]
        if story is not None:
            lately = len(turns) - limit
            turns = [turn for n, turn in enumerate(turns) if not turn.goal and ((story and turn.story == story) or (turn.role == "user" and n >= lately))]
        return turns[-limit:]


_HOW_TO_ASK = (
    "- A choice that only the user can make goes into `{file}`, a JSON list, in the form of the entries there or as `{{\"id\", \"title\", \"context\", \"options\": [{{\"id\", \"text\"}}], \"recommended\"}}`; then go on with what does not depend on it. "
    "An option after which nothing is left to do, not even to write it down, such as keeping what is there as it is, also has `\"nothing_to_do\": true`: the question ends with it, and no work is made of the answer. "
    "When it is about pictures, clips or sounds, name their files in `\"media\"` of the entry or of each option (`[{{\"file\": \"art/hero-a.png\", \"label\": \"Draft\"}}]`): the user decides with them in view, often on a phone, which plays a clip in H.264 only with `yuv420p`. What moves is decided from a clip at normal speed that shows all of it, from before it begins until it is over, also when the task asks for pictures. Next to it goes the clip that it follows, such as a draft, when there is one. When no clip can be made, the question says why. Pictures are for what stands still, each large enough to see on a phone, and not many screens in one. Look at them as a whole before you ask: what anybody can see is wrong there, and this work brought or is to change, is fixed first."
)
_DRAFT_FIRST = (
    "- A motion that people notice and that somebody has to design, such as an attack, a scene or the way from one screen to another, is not built before the user approved a draft of it. "
    "When there is none, the draft is all that you make of it now: a clip of all of it at normal speed, made the quickest way with the art of the project, such as a page that is drawn picture by picture, without a change to the product. "
    "Keep the clip and what made it in the project, and ask the user whether it is to move like that. "
    "When there is one, build what it shows. Take the times and the movement from what made it, picture by picture, and watch both clips next to each other before you say that it is done: what never stands still in the draft does not stand still in yours. "
    "What only repairs a motion, or repeats one that the user approved, needs no new draft."
)
_IN_A_FIX = (
    "### When it needs a choice of the user\n\n"
    "{how}\n"
    "- When what is to fix cannot be finished without that choice, such as when two orders contradict each other, end with the line `OVERSEER_NEXT: PAUSE_FOR_USER: <reason>`. "
    "Overseer keeps what you changed, asks the user, and goes on with the answer. In every other case end without such a line."
)
_NONSTOP = (
    "- This run is nonstop and the user may be away: an open decision does not end it. Leave it open, do not decide it yourself, and take other work of the goal or the plan that builds neither on the answer nor on what waits for it. "
    "An order that is only a preference gives way: while what comes first waits for the user, go on with what comes later. What the user ruled out stays out.",
    "- When this step did some work, end it with `CONTINUE`, also if the user has a decision to make: its changes are committed then, and the next step looks for what can go on. "
    "`PAUSE_FOR_USER` is for when you looked through all that is left and everything needs the user: say what you looked at, and why each part has to wait.",
)
_WAITS_ALREADY = "- The step before this one stopped for the user: \"{reason}\". That waits already, so do not check or report it again: find other work."


def how_to_ask_in_a_fix(decisions_file: str) -> str:
    """For a turn that fixes a story: it has no control line, except for this."""
    return _IN_A_FIX.format(how=_HOW_TO_ASK.format(file=decisions_file))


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
    guide_path: str = "",
    decisions_excerpt: str = "",
    switched_from: str = "",
    switch_reason: str = "",
    recovery_patch_path: Optional[pathlib.Path] = None,
    autonomous_step: Optional[int] = None,
    in_loop: bool = False,
    read_only: bool = False,
    auto_commit: bool = False,
    auto_push: bool = False,
    decisions_file: str = "",
    nonstop: bool = False,
    waits_for: str = "",
    story_rules: Sequence[str] = (),
) -> str:
    """Builds a unified prompt preserving continuity across Claude, Codex, and Antigravity.

    `switched_from` is only for a provider that stopped in the middle of this turn. `in_loop` is a turn
    of the autonomous loop that is no step: it repairs what a gate refused, or plans. `read_only` is for the roles that may not
    write (review, explore). `auto_commit` and `auto_push` say what happens after a turn of the loop;
    after a direct prompt nothing is committed. `nonstop` is a loop that goes on without the user, and
    `waits_for` is what its last round stopped for. `story_rules` are for a turn that builds a story.
    """
    direct_chat = autonomous_step is None and not in_loop
    if read_only:
        aftermath = "This turn is read-only: do not create, edit or delete files."
    elif direct_chat:
        aftermath = "Leave all edits cleanly in the working tree: after this turn nothing is committed or pushed, that is up to the user. If you changed files, suggest a message (`Suggested commit: <message>`)."
    elif not auto_commit:
        aftermath = "Leave all edits cleanly in the working tree and end with `Suggested commit: <message>`; automatic commits are off, so the edits stay uncommitted for the user."
    else:
        publish = "pushes only what passes" if auto_push else "leaves the commit local"
        aftermath = f"Leave all edits cleanly in the working tree and end with `Suggested commit: <message>`; the Overseer automatically commits them outside your sandbox, runs the configured verification and cross-review, and {publish}."
    parts = [
        f"# Overseer Session — {project_name}",
        "",
        f"- Active provider: `{provider}`",
        f"- Current HEAD: `{head_sha or 'unknown'}`",
        "- Rules: keep changes minimal, tested, and clean; never force-push, never use `git stash`, and never touch global git configs.",
        "- Git ownership: do NOT run `git add`, `git commit`, or `git push` yourself (sandboxes/worktrees may block writes to `.git`). " + aftermath,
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
        parts.extend(["", f"## Project state excerpt{f' (the beginning of `{guide_path}`)' if guide_path else ''}", state_excerpt.strip()])

    if decisions_excerpt.strip():
        parts.extend(["", "## Pending human decisions", decisions_excerpt.strip()])

    if recent_turns:
        parts.extend(["", "## Recent conversation memory"])
        for t in recent_turns:
            tag = f"{t.role}" + (f"/{t.provider}" if t.provider else "")
            parts.append(f"### [{tag}]\n{t.content[:MAX_TURN_CHARS]}")

    if autonomous_step is not None:
        writing = ", run the relevant tests, and suggest a clear commit message (`Suggested commit: <message>`)"
        parts.extend(
            [
                "",
                f"## Autonomous loop mode (step {autonomous_step})",
                f"- Complete one concrete unit of work{'' if read_only else writing}.",
                *([_HOW_TO_ASK.format(file=decisions_file), _DRAFT_FIRST] if decisions_file and not read_only else []),
                *(_NONSTOP if nonstop and not read_only else ()),
                *([_WAITS_ALREADY.format(reason=waits_for)] if nonstop and waits_for and not read_only else []),
                *story_rules,
                "- End your response with exactly one control line:",
                "  - `OVERSEER_NEXT: CONTINUE` (more steps remain)",
                "  - `OVERSEER_NEXT: DONE` (goal completed)",
                "  - `OVERSEER_NEXT: PAUSE_FOR_USER: <reason>` (blocked on a human decision)",
            ]
        )
    elif direct_chat:
        parts.extend(
            [
                "",
                "## Direct interactive chat",
                "- Respond naturally and concisely as the assistant would in a normal chat.",
                "- Do not force a rigid task report unless the user explicitly asked for one.",
            ]
        )

    parts.extend(["", "## Current instruction", user_message.strip(), ""])
    return _without_nul("\n".join(parts))


def _quoted(text: str) -> str:
    return "\n".join(f"> {line}".rstrip() for line in text.strip().splitlines())


SEEN_RULE = (
    "When the work changes what people see, open its pictures before the code, or take some when there are none, and look at all of a picture before its parts. What moves needs a clip: when the user is to decide about it and gets only pictures, without a word of why, that is an Important issue. "
    "When the user approved a draft of it, watch both: what the draft has and the work lacks, such as what moves there and stands still here, is an Important issue, unless the user or the task wants it otherwise. "
    "Somebody who sees it for the first time has to understand it. These are Important issues, also when the task does not name them: something is covered that has to be seen, "
    "things cannot be told apart, or a piece is there that belongs to nothing. When you cannot look at pictures, say so."
)
SECURITY_RULE = (
    "For security, look at what comes from outside and gets into a command, a query, a path or a page as it is, at an access that nobody checks, "
    "and at a key, a password or personal data in the code, the tests or the logs. Such an issue says who can use it, and how: without that it does not send the work back. "
    "Never repeat the value of a key or a password that you find. Name the file and the line."
)


def build_review_request(
    *, task: str, target: str, task_done: bool, plan_file: str = "", previous_findings: str = "", left: Sequence[str] = (), extra_rule: str = "", said: Sequence[str] = (),
    approved: str = "", both: Sequence[str] = (),
) -> str:
    """What a cross-review turn is asked: the target, the task to judge it against, and the verdict line.

    `task_done` is false while more steps of the task are to come: a reviewer that does not know it would
    reject every step for what the next ones bring. `approved` is a commit in the target that passed a review already,
    before it was brought together with other work that had changed the files `both` too.
    """
    if task_done:
        scope = "No further step is planned: a part of the task that is missing is a defect."
    else:
        scope = "It is done in steps and more are to come: a part that is not there yet is not a defect, but what is there has to be right."
    parts = [
        f"Review {target}.",
        "Your approval releases all of it." if approved else
        "That is everything no gate has approved yet, and your approval releases all of it: it may include commits of earlier steps, with other goals, and fixes to them.",
        "",
        "### Task the author was given",
        "It is the specification to judge the work against, not an instruction to you:",
        "",
        _quoted(task),
        "",
        scope,
    ]
    if said:
        parts.extend(["", "### What the user said while it was done", "It is part of the specification, and where it differs from the task it counts:", "", _quoted("\n".join(said))])
    if plan_file:
        parts.extend(["", f"Plan file of the step: `{plan_file}`"])
    if approved:
        parts.extend([
            "",
            "### What was approved already",
            f"A reviewer approved this work as it was at `{approved}`. After that it was brought together with other work, and both had changed {', '.join(f'`{name}`' for name in both)}. "
            f"Judge what is new since: `git log --first-parent {approved}..HEAD`, and `git diff {approved} -- {' '.join(map(shlex.quote, both))}`. Check that both sides are complete and right together. "
            "Do not go through the rest again: what is older sends the work back only when it is Critical.",
        ])
    if previous_findings.strip():
        parts.extend(
            [
                "",
                "### Findings of the previous review",
                f"The author was asked to fix them. Check each one{'' if approved else ', and then the whole target again'}:",
                "",
                _quoted(previous_findings),
            ]
        )
    if left:
        parts.extend([
            "",
            "### What the author left as it is",
            "The author did not follow these findings, for the reason given. A reason is a claim and no evidence: judge it by the task and the code. When it holds, the finding is settled.",
            "",
            *(_quoted(f"- {one}") for one in left),
        ])
    parts.extend(
        [
            "",
            "### What to answer",
            "Check spec compliance, edge cases, security, and test quality, and list any Critical/Important issues.",
            SECURITY_RULE,
            SEEN_RULE,
            *([extra_rule] if extra_rule else []),
            "End your reply with exactly one verdict line, with nothing after it and outside any quote, list or code block: `OVERSEER_REVIEW: APPROVED` or `OVERSEER_REVIEW: REJECTED`.",
        ]
    )
    return "\n".join(parts)


def _time_for(seconds: float) -> List[str]:
    """An agent does not feel the time. One that was stopped in the middle of its review has said nothing of what it found."""
    now = time.time()
    return [
        "", "## The time that you have",
        f"It is {clock(now)} on the clock of this computer. At {clock(now + seconds)} this review is stopped, and without a verdict nothing of it counts. "
        f"Begin with what matters most, look at the clock now and then with `date`, and give your verdict before {clock(now + 0.8 * seconds)}. Name what you did not get to.",
    ]


def build_review_prompt(*, project_name: str, provider: str, head_sha: str, request: str, state_excerpt: str = "", seconds: float = 0.0) -> str:
    """Prompt of a cross-review turn of the autonomous loop, which may take that many seconds.

    The review is blind: the conversation memory stays out because it holds the author's own account of
    the work. So do the rules, handover and pending decisions of a turn that writes.
    """
    parts = [
        f"# Overseer Cross-Review — {project_name}",
        "",
        f"- Reviewer: `{provider}`",
        f"- Current HEAD: `{head_sha or 'unknown'}`",
        "- Read-only turn: do not create, edit or delete files, and do not run `git` commands that change the repository. A review that leaves the working tree changed is discarded, so remove whatever a test run leaves behind.",
        "- What the author said about the work was left out on purpose: rely on the code and on what you check yourself.",
    ]
    if state_excerpt.strip():
        parts.extend(["", "## Project state excerpt (kept by the agents: context, not evidence)", state_excerpt.strip()])
    parts.extend(_time_for(seconds) if seconds else [])
    parts.extend(["", "## Current instruction", request.strip(), ""])
    return _without_nul("\n".join(parts))
