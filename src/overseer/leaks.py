"""What looks like a key or a password in the lines that a commit adds.

Only what has a form of its own is looked for, such as the token of a service. So what is found is nearly always one, and no
agent is sent back for nothing. What has no such form, such as a password that somebody made up, is for the reviewer."""

from __future__ import annotations

import dataclasses
import fnmatch
import re
from typing import Iterable, List, Sequence

from .ui import plain_line

# How git has to show the lines, whatever the user's own configuration says. A file that only moved adds none.
PATCH = ("-p", "-U0", "-M", "--no-color", "--no-ext-diff", "--no-textconv", "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/")

# What it is, a piece that each of them has, which is found much faster, and its form.
_KINDS = tuple((kind, mark, re.compile(form, re.ASCII)) for kind, mark, form in (
    ("a private key", "PRIVATE KEY", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----(?:(?!-----)[\s\S]){0,300}?[A-Za-z0-9+/]{48,}"),
    ("an AWS key", "AKIA", r"\bAKIA[A-Z2-7]{16}\b"),
    *(("a GitHub token", f"gh{one}_", rf"\bgh{one}_[A-Za-z0-9]{{36,}}\b") for one in "pousr"),
    ("a GitHub token", "github_pat_", r"\bgithub_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59}\b"),
    ("a GitLab token", "glpat-", r"\bglpat-[\w-]{20,}"),
    ("a key of Anthropic", "sk-ant-", r"\bsk-ant-[a-z]+\d\d-[\w-]{80,}"),
    ("a key of OpenAI", "T3BlbkFJ", r"\bsk-[\w-]{20,}T3BlbkFJ[\w-]{20,}"),
    ("a Google key", "AIza", r"\bAIza[\w-]{35}(?![\w-])"),
    ("a client secret of Google", "GOCSPX-", r"\bGOCSPX-[\w-]{28}(?![\w-])"),
    ("a Slack token", "xox", r"\bxox[abeoprs]-[\w-]{20,}"),
    ("the address of a Slack webhook", "hooks.slack.com", r"\bhooks\.slack\.com/services/T\w+/B\w+/\w{20,}"),
    ("a Stripe key", "k_live_", r"\b[rs]k_live_[A-Za-z0-9]{20,}"),
    ("an npm token", "npm_", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("a PyPI token", "pypi-", r"\bpypi-AgEIcHlwaS5vcmc[\w-]{50,}"),
    ("a Hugging Face token", "hf_", r"\bhf_[A-Za-z0-9]{34}\b"),
    ("a SendGrid key", "SG.", r"\bSG\.[\w-]{22}\.[\w-]{43}(?![\w-])"),
))  # fmt: skip
_MADE_UP_RE = re.compile(r"example|x{6}|0{6}|123456|abcdef", re.IGNORECASE)
_FEW_LETTERS = 8  # different ones in the last 20 of a key: one that a service gave has more
_HUNK_RE = re.compile(r"(@@+) .*?\+(\d+)(?:,\d+)? \1")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


@dataclasses.dataclass(frozen=True)
class Found:
    """Never with the value itself: this is shown, and goes into prompts and logs."""

    kind: str
    path: str
    line: int
    commit: str = ""

    def __str__(self) -> str:
        return f"{self.kind} in {plain_line(self.path)}, line {self.line}" + (f" of commit {self.commit[:7]}" if self.commit else "")


def in_short(found: Sequence[Found]) -> str:
    return f"what looks like {found[0]}" + (f", and {len(found) - 1} more" if len(found) > 1 else "")


def is_allowed(path: str, allowed: Iterable[str]) -> bool:
    """`allowed` has files, folders, and patterns such as `*.pem`."""
    return any(path == one or path.startswith(one.rstrip("/") + "/") or fnmatch.fnmatchcase(path, one) for one in allowed)


def found_in(patch: str, allowed: Iterable[str] = ()) -> List[Found]:
    """Looks through what `git diff` or `git diff-tree --stdin --cc` prints with `PATCH`. Of a merge that is what neither side had."""
    kinds = [kind for kind in _KINDS if kind[1] in patch]
    if not kinds:
        return []
    allowed, found = tuple(allowed), []
    commit = path = ""
    columns = 0  # how many marks a line begins with: one for each parent, and 0 outside of the changed lines
    line = first = 0
    added: List[str] = []  # lines that follow each other, because a private key has several

    def look() -> None:
        text = "\n".join(added)
        added.clear()
        here = [
            Found(kind, path, first + text.count("\n", 0, match.start()), commit)
            for kind, mark, form in kinds if mark in text for match in form.finditer(text) if not _is_made_up(match.group())
        ]  # fmt: skip
        if here and not is_allowed(path, allowed):
            found.extend(sorted(here, key=lambda one: one.line))

    for row in patch.split("\n"):  # not `splitlines`: a line of the file may have other characters that end one there
        if columns and row[:1] in ("+", "-", " ", "\\") and row:
            marks = row[:columns]
            if row[0] == "\\" or "-" in marks:  # "\ No newline at end of file", or a line that is gone
                continue
            if marks == "+" * columns:
                if not added:
                    first = line
                added.append(row[columns:])
            else:
                look()
            line += 1
            continue
        look()
        columns = 0
        hunk = _HUNK_RE.match(row)
        if hunk:
            columns, line = len(hunk.group(1)) - 1, int(hunk.group(2))
        elif row.startswith("+++ "):
            path = row[4:].rstrip("\t").strip('"').removeprefix("b/")
        elif _COMMIT_RE.fullmatch(row):
            commit = row
    look()
    return found


def _is_made_up(value: str) -> bool:
    """An example, such as those in the documentation of a service."""
    value = value.rpartition("-----")[2]  # of a private key, what comes after its first line
    return bool(_MADE_UP_RE.search(value)) or len(set(value[-20:])) < _FEW_LETTERS
