"""Responsive terminal UI (desktop + narrow mobile), 1-line spinner, live input, and activity stream."""

from __future__ import annotations

import codecs
import contextlib
import functools
import json
import os
import pathlib
import re
import select
import shutil
import signal
import sys
import threading
import time
import unicodedata
import urllib.parse
from typing import Callable, Dict, List, Optional, Sequence, TextIO, Tuple

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - non-POSIX fallback
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

from .events import LIVE_LINE
from .providers import SAID_MARK, STORY_LINE_RE, TOOL_MARK, next_fence, parse_control_signal, parse_review_verdict
from .words import name_of, span

APP_SLUG = "overseer"

RESET = "\033[0m"
INVERTED = "\033[7m"
BOLD = "\033[1m"
DIM = "\033[2m"
ITALIC = "\033[3m"
UNDERLINE = "\033[4m"

FG_CYAN = "\033[38;5;45m"
FG_BLUE = "\033[38;5;111m"
FG_GREEN = "\033[38;5;78m"
FG_YELLOW = "\033[38;5;221m"
FG_ORANGE = "\033[38;5;209m"
FG_RED = "\033[38;5;203m"
FG_MAGENTA = "\033[38;5;177m"
FG_GRAY = "\033[38;5;244m"
FG_WHITE = "\033[38;5;255m"

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\x1b]*\x1b\\")

PROVIDER_COLORS = {
    "claude": FG_ORANGE,
    "codex": FG_BLUE,
    "antigravity": FG_GREEN,
}

PROVIDER_ICONS = {
    "claude": "✦",
    "codex": "◈",
    "antigravity": "❖",
}

MAX_RULE_COLUMNS = 100
MIN_MESSAGE_COLUMNS = 24  # of what the agent does: shorter says nothing

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


# What a terminal obeys instead of showing. Whole sequences come first, so their parameters do not stay
# behind as text; then any other control character. A string sequence without its terminator loses only
# the introducer: dropping the rest would hide what follows. Lone surrogates cannot be printed at all.
_CONTROL_RE = re.compile(
    r"(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f])[^\x00-\x1f\x7f-\x9f]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[0-~]"
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]"
)


def strip_control(text: str) -> str:
    """Text that came from an agent, a log or a repository file, made safe to print.

    Only newlines and tabs survive among the control characters. Style the result, not the input.
    """
    return _CONTROL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def plain_line(value: object) -> str:
    """`strip_control` for a value shown inside a line of our own: it cannot start a new line either."""
    return " ".join(strip_control(str(value)).split())


_EMOJI_SIGN = "\ufe0f"  # makes an emoji, two columns wide, of the character before it, such as ❤


@functools.lru_cache(maxsize=4096)
def _char_width(ch: str) -> int:
    if ch == _EMOJI_SIGN:
        return 1
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def visible_len(text: str) -> int:
    """Columns `text` takes on a terminal: escapes take none, CJK and emoji take two."""
    plain = ANSI_RE.sub("", text)
    return len(plain) if plain.isascii() else sum(map(_char_width, plain))


def _take_columns(text: str, width: int) -> str:
    """The longest start of `text` (no escapes) that fits in `width` columns."""
    if text.isascii():
        return text[:width]
    used = 0
    for idx, ch in enumerate(text):
        used += _char_width(ch)
        if used > width:
            return text[:idx]
    return text


def _rows_of(text: str, width: int) -> List[str]:
    """The rows that one line of `text` (no escapes) takes on a screen of `width` columns. An emoji sign is
    not parted from its character: its row may be one column wider."""
    if text.isascii():
        return [text[i : i + width] for i in range(0, len(text), width)] or [""]
    rows: List[str] = []
    start = used = 0
    for idx, ch in enumerate(text):
        used += _char_width(ch)
        if used > width and idx > start and ch != _EMOJI_SIGN:
            rows.append(text[start:idx])
            start, used = idx, _char_width(ch)
    return [*rows, text[start:]]


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - visible_len(text))


def _erase(rows: List[str], cols: int) -> str:
    """What clears these rows, which end where the cursor is, and leaves it at their start.

    A row is more than one where the window became narrower: terminals wrap it again.
    """
    drawn = sum(len(_rows_of(row, cols)) for row in rows)
    return "\r\033[2K" + "\033[A\033[2K" * (drawn - 1)


def _screen_size(screen: TextIO) -> Tuple[int, int]:
    """Columns and lines of the terminal itself: an exported COLUMNS does not follow a change of the window."""
    cols, lines = os.get_terminal_size(screen.fileno())
    return cols or 80, lines or 24


def is_tty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def supports_color(stream: Optional[TextIO] = None) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return is_tty(stream or sys.stdout)


def style(text: str, *codes: str, enabled: bool = True) -> str:
    if not enabled or not codes:
        return text
    return f"{''.join(codes)}{text}{RESET}"


def clear_screen(stream: Optional[TextIO] = None) -> None:
    target = stream or sys.stdout
    if supports_color(target):
        target.write("\033[2J\033[H")
        target.flush()


def set_terminal_title(title: str, stream: Optional[TextIO] = None) -> None:
    target = stream or sys.stdout
    if supports_color(target):
        target.write(f"\033]0;{plain_line(title)}\007")
        target.flush()


def _provider_look(provider: str) -> Tuple[str, str]:
    """Icon and color. An agent that the user plugged in has its own too, not those of another one."""
    if provider in ("", APP_SLUG):
        return "◈", FG_CYAN
    return PROVIDER_ICONS.get(provider, "●"), PROVIDER_COLORS.get(provider, FG_MAGENTA)


def provider_badge(provider: str, *, color: bool = True) -> str:
    icon, col = _provider_look(provider)
    return style(f"{icon} {name_of(provider)}", BOLD, col, enabled=color)


def provider_color(provider: str) -> str:
    return _provider_look(provider)[1]


def fit(content: str, max_width: int) -> str:
    """Cut `content` to `max_width` columns, marking the cut with an ellipsis and keeping its colors."""
    if visible_len(content) <= max_width:
        return content
    room = max(0, max_width - 1)
    kept: List[str] = []
    pos = 0
    for escape in [*ANSI_RE.finditer(content), None]:
        plain = content[pos : escape.start() if escape else len(content)]
        piece = _take_columns(plain, room)
        kept.append(piece)
        if escape is None or piece != plain:
            break
        room -= visible_len(piece)
        kept.append(escape.group())
        pos = escape.end()
    cut = "".join(kept).rstrip()
    return f"{cut}…{RESET}" if "\033" in cut else f"{cut}…"


def format_prompt(*, color: bool = True) -> str:
    return f"{style('›', BOLD, FG_CYAN, enabled=color)} "


def _bare_name(name: str) -> str:
    """A host name to compare: without what a terminal does not show, and in the plain form of its letters."""
    visible = (c for c in unicodedata.normalize("NFKC", name) if unicodedata.category(c) not in ("Cf", "Mn", "Me"))
    return "".join(visible).strip().lower().removeprefix("www.")


# What reads like the address of a server: an IPv4 address, a name with dots, `localhost`, and any name with a port.
_ADDRESS_RE = re.compile(r"(?<![\w.-])((?:\d{1,3}\.){3}\d{1,3}|(?:[\w-]+\.)+[^\W\d_]{2,}|localhost\b|[\w-]+(?=:\d))(?::(\d+))?")


def _label_names_another_address(label: str, url: str) -> bool:
    """True when the label of a link reads like an address and it is not the one the link opens."""
    if "://" in label:
        return label.strip() != url
    if not url.lower().startswith("http"):
        return False  # file://: "app.py:42" is a file name there, not a host
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = _bare_name(parts.hostname or ""), str(parts.port or {"http": 80}.get(parts.scheme, 443))
    except ValueError:
        return True
    named = _ADDRESS_RE.findall(_bare_name(label))
    # A number before a colon is a time of the day.
    return any(_bare_name(name) != host or number not in ("", port) for name, number in named if not name.isdigit())


def _render_link(label_md: str, url: str, *, color: bool) -> str:
    label = _render_inline_md(label_md, color=color)
    shown = ANSI_RE.sub("", label)
    if color and re.match(r"(?i)(?:https?|file)://", url):
        link = f"\033]8;;{url}\033\\{style(label, UNDERLINE, FG_CYAN, enabled=True)}\033]8;;\033\\"
        return f"{link} ({url})" if _label_names_another_address(shown, url) else link
    # Nothing to click (no color, or a target a terminal does not open): the text has to carry the target.
    return label if shown == url else f"{label} ({url})"


# Code spans (closed by as many backticks as opened them) and links, whose target may hold balanced
# parentheses. No alternative overlaps another inside a repetition: these run on whatever an agent wrote.
_CODE_OR_LINK_RE = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)(?P<code>[^\n]+?)(?<!`)(?P=ticks)(?!`)"
    r"|\[(?P<label>(?:`[^`\n]+`|[^\[\]`\n])+)\]\((?P<url>(?:[^()\s]|\([^()\s]*\))+)\)"
)


def _render_inline_md(text: str, *, color: bool = True) -> str:
    """`text` has been through `strip_control`, so NUL is free to mark what emphasis must not touch."""
    literals: List[str] = []

    def _set_aside(m: re.Match[str]) -> str:
        if m["code"] is not None:
            literals.append(style(m["code"], FG_CYAN, enabled=color))
        else:
            literals.append(_render_link(m["label"], m["url"], color=color))
        return f"\0{len(literals) - 1}\0"

    out = _CODE_OR_LINK_RE.sub(_set_aside, text)
    # An asterisk next to a space neither opens nor closes emphasis: it is a multiplication or a glob.
    out = re.sub(r"\*\*(?=\S)([^\n*]+?)(?<=\S)\*\*", lambda m: style(m.group(1), BOLD, FG_WHITE, enabled=color), out)
    out = re.sub(r"(?<!\*)\*(?=\S)([^\n*]+?)(?<=\S)\*(?!\*)", lambda m: style(m.group(1), ITALIC, enabled=color), out)
    return re.sub(r"\0(\d+)\0", lambda m: literals[int(m.group(1))], out)


def _render_md_table(rows: List[List[str]], *, color: bool = True) -> List[str]:
    if not rows:
        return []
    ncols = max(len(r) for r in rows)
    norm = [r + [""] * (ncols - len(r)) for r in rows]
    styled_rows = [[_render_inline_md(cell.strip(), color=color) for cell in r] for r in norm]
    widths = [max(visible_len(styled_rows[i][c]) for i in range(len(styled_rows))) for c in range(ncols)]
    border = lambda s: style(s, FG_GRAY, enabled=color)
    top = border("┌" + "┬".join("─" * (w + 2) for w in widths) + "┐")
    mid = border("├" + "┼".join("─" * (w + 2) for w in widths) + "┤")
    bot = border("└" + "┴".join("─" * (w + 2) for w in widths) + "┘")

    def _fmt_row(cells: List[str], *, is_header: bool = False) -> str:
        parts = []
        for idx, cell in enumerate(cells):
            pad = max(0, widths[idx] - visible_len(cell))
            shown = style(cell, BOLD, FG_WHITE, enabled=color) if is_header else cell
            parts.append(f" {shown}{' ' * pad} ")
        return border("│") + border("│").join(parts) + border("│")

    out = [top, _fmt_row(styled_rows[0], is_header=True)]
    if len(styled_rows) > 1:
        out.append(mid)
        for r in styled_rows[1:]:
            out.append(_fmt_row(r))
    out.append(bot)
    return out


def render_markdown_ansi(text: str, *, color: bool = True) -> str:
    raw_lines = strip_control(text).strip().splitlines()
    out: List[str] = []
    fence = ""  # the one that opened the code block we are in
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        stripped = line.strip()
        if not fence and (parse_control_signal(line)[0] or parse_review_verdict(line) or STORY_LINE_RE.match(line)):  # meant for Overseer, which says what it does about it
            i += 1
            continue
        before, fence = fence, next_fence(fence, line)
        if fence != before:
            i += 1
            continue
        if fence:
            out.append(f"  {style('│', FG_GRAY, enabled=color)} {style(line, FG_CYAN, enabled=color)}")
            i += 1
            continue
        if stripped.startswith("|") and stripped.endswith("|") and i + 1 < len(raw_lines):
            if re.match(r"^\|[\s:|-]+\|$", raw_lines[i + 1].strip()):
                table_rows = [[c.strip() for c in stripped.strip("|").split("|")]]
                i += 2
                while i < len(raw_lines):
                    row_s = raw_lines[i].strip()
                    if not (row_s.startswith("|") and row_s.endswith("|")):
                        break
                    table_rows.append([c.strip() for c in row_s.strip("|").split("|")])
                    i += 1
                out.extend(_render_md_table(table_rows, color=color))
                continue
        m_head = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m_head:
            out.append(style(m_head.group(2), BOLD, FG_CYAN, enabled=color))
            i += 1
            continue
        m_list = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if m_list:
            out.append(f"{m_list.group(1)} {style('•', FG_CYAN, enabled=color)} {_render_inline_md(m_list.group(2), color=color)}")
            i += 1
            continue
        out.append(_render_inline_md(line, color=color))
        i += 1
    return "\n".join(out).rstrip().lstrip("\n")  # not strip(): the first line may be indented like the next ones


def fold(line: str, width: int, *, hang: int = 0) -> List[str]:
    """Word-wraps a line containing ANSI/OSC8 escapes using visible_len. `hang` indents its next rows by that much more."""
    if width < 16 or visible_len(line) <= width:
        return [line]
    plain = ANSI_RE.sub("", line)
    # Keep table borders / code fences intact
    if plain.startswith(("┌", "├", "└", "│", "  │ ")):
        return [line]
    m_indent = re.match(r"^(\s*(?:•\s+)?)", plain)
    cont_indent = " " * ((len(m_indent.group(1)) if m_indent else 0) + hang)
    if len(cont_indent) >= width - 8:
        cont_indent = "  "

    body = line.lstrip(" ")
    first, *tokens = body.split(" ")
    out: List[str] = []
    cur = line[: len(line) - len(body)] + first
    cur_len = visible_len(cur)
    for tok in tokens:
        tlen = visible_len(tok)
        if cur_len + 1 + tlen <= width:
            cur = f"{cur} {tok}"
            cur_len += 1 + tlen
        else:
            out.append(cur)
            cur = f"{cont_indent}{tok}"
            cur_len = len(cont_indent) + tlen
    if cur:
        out.append(cur)
    return out or [line]


def _wrap_columns(text: str, width: int) -> List[str]:
    """Word-wraps text without escapes, cutting a word only when it is wider than a whole line."""
    lines: List[str] = []
    cur = ""
    for word in text.split():
        joined = f"{cur} {word}" if cur else word
        if visible_len(joined) <= width:
            cur = joined
            continue
        if cur:
            lines.append(cur)
        cur = word
        while (head := _take_columns(cur, width)) != cur:
            lines.append(head)
            cur = cur[len(head):]
    lines.append(cur)
    return lines


def format_response_block(
    provider: str,
    text: str,
    *,
    color: bool = True,
    max_cols: Optional[int] = None,
) -> str:
    """What an agent answered, with a bar of its color at its side: the line above it says whose turn it was."""
    bar = f"  {style('┃', provider_color(provider), enabled=color)}"
    term_cols = max_cols if max_cols is not None else shutil.get_terminal_size((80, 24)).columns
    content_width = max(16, term_cols - 5)
    lines = render_markdown_ansi(text, color=color).splitlines()
    return "\n".join(f"{bar} {row}" if row else bar for line in lines for row in fold(line, content_width))


class Notice(str):
    """A line of Overseer's own, as it goes to the terminal. The panel gets its text without the colors, and what it is
    about, for its icon."""

    text: str = ""
    kind: str = "info"
    about: str = ""

    @classmethod
    def of(cls, line: str, text: str, *, kind: str = "info", about: str = "") -> "Notice":
        notice = cls(line)
        notice.text, notice.kind, notice.about = strip_control(text), kind, about
        return notice

    def within(self, cols: int) -> str:
        """The same for a terminal of this width: its next rows begin under the text, and not under the sign."""
        hang = 0 if self.kind == "info" and not self.about else 2
        return "\n".join(row for line in self.split("\n") for row in fold(line, cols - 1, hang=hang))


_SIGNS = {"ok": "✓", "warn": "!", "error": "!", "push": "↑", "back": "↩", "wait": "◷", "reset": "↻"}
_NOTICE_COLORS = {"ok": FG_GREEN, "warn": FG_YELLOW, "error": FG_RED}


def format_notice(text: str, *, kind: str = "info", about: str = "", more: str = "", color: bool = True) -> str:
    """`more` is a detail, or what can be done about it, in a softer color."""
    sign, col = _SIGNS.get(about) or _SIGNS.get(kind, ""), _NOTICE_COLORS.get(kind, FG_GRAY)
    first, *rest = strip_control(text).split("\n")
    shown = [f"  {f'{style(sign, BOLD, col, enabled=color)} ' if sign else ''}{style(first, col, enabled=color)}", *(f"    {style(line, FG_GRAY, enabled=color)}" for line in rest if line.strip())]
    after = f"  {style(plain_line(more), FG_GRAY, enabled=color)}" if more else ""
    typed = more.startswith(("/", "-", "`"))  # a command to type, which means nothing in the panel
    return Notice.of("\n".join(shown) + after, f"{text} · {more}" if more and not typed else text, kind=kind, about=about)


def format_headline(provider: str, does: str, *, more: str = "", kind: str = "info", color: bool = True) -> str:
    """Who has the turn, and for what."""
    after = f"   {style(plain_line(more), FG_GRAY, enabled=color)}" if more else ""
    tone = _NOTICE_COLORS.get(kind, FG_WHITE)
    return Notice.of(f"\n  {provider_badge(provider, color=color)} {style(does, tone, enabled=color)}{after}", f"{name_of(provider)} {does}", kind=kind, about="agent")


def format_rule(text: str, *, tail: str = "", cols: int, color: bool = True) -> str:
    """What parts one step from the next: a line with its name, and the time at its end."""
    room = max(2, min(cols, MAX_RULE_COLUMNS) - 5 - visible_len(text) - (visible_len(tail) + 1 if tail else 0))
    line = f"{style('──', DIM, FG_GRAY, enabled=color)} {style(text, BOLD, FG_WHITE, enabled=color)} {style('─' * room, DIM, FG_GRAY, enabled=color)}"
    return f"{line} {style(tail, FG_GRAY, enabled=color)}" if tail else line


def _typed_end(text: str, width: int) -> str:
    """Typed text on one line of `width` columns: the end is what is being typed."""
    line = text.replace("\n", "⏎").replace("\t", " ")
    return line if visible_len(line) <= width else "…" + _take_columns(line[::-1], width - 1)[::-1]


def format_typed_line(text: str, *, max_cols: int = 80, color: bool = True) -> str:
    shown = _typed_end(text, max(4, max_cols - 2))
    return f"{style('›', BOLD, FG_CYAN, enabled=color)} {style(shown, FG_WHITE, enabled=color)}"


def format_spinner_line(
    frame: str,
    provider: str,
    message: str,
    elapsed: int,
    *,
    max_cols: int = 80,
    color: bool = True,
    queued: int = 0,
    stages: Sequence[str] = (),
    stage: str = "",
) -> str:
    """What runs now: where the step is, who works, what it does, and for how long. What does not fit goes away, the
    least needed first."""
    budget = max(16, max_cols)
    icon, col = _provider_look(provider)
    turning = style(frame, BOLD, col, enabled=color)
    after = f"  {span(elapsed)}"
    waiting = f"  +{queued}" if queued > 0 else ""
    here = (style(f" {stage} ", BOLD, FG_CYAN, INVERTED, enabled=True) if color else f"[{stage}]") if stage else ""
    path = style(" ─ ", FG_GRAY, enabled=color).join(here if name == stage else style(name, FG_GRAY, enabled=color) for name in stages)
    who = provider_badge(provider, color=color) if provider not in ("", APP_SLUG) else ""
    words = plain_line(message)
    for parts in ((path, who), (path,), (here, who), (here,) if here else (who,)):
        head = "".join((turning, " " if any(parts) else "", "  ".join(filter(None, parts))))
        gap = "  " if any(parts) else " "
        room = budget - visible_len(head) - len(after) - len(waiting) - len(gap)
        if room >= min(visible_len(words), MIN_MESSAGE_COLUMNS):
            break
    said = f"{gap}{style(fit(words, room), FG_WHITE, enabled=color)}" if room > 2 else ""
    line = f"{head}{said}{style(after, FG_GRAY, enabled=color)}{style(waiting, BOLD, FG_YELLOW, enabled=color) if waiting else ''}"
    return fit(line, budget)


# The live input reading the terminal right now. Spinners need it to take over showing what is typed,
# and a signal handler needs it to give the terminal back.
_live_input: Optional["LiveTerminalInput"] = None

# With this mode on, the terminal puts a mark before and after what is pasted.
_MARK_PASTES, _DO_NOT_MARK_PASTES = b"\033[?2004h", b"\033[?2004l"
_PASTE_START, _PASTE_END = "\x1b[200~", "\x1b[201~"
_UNFINISHED_ESCAPE = re.compile(r"\x1b(?:O|\[\[|\[[ -?]*)?")  # ESC [ [ A is F1 on the Linux console
# Without the marks (an old terminal, or its own line editing is still on), text that goes on this soon
# after the end of a line was pasted, unless it was there before anyone read it.
_PASTE_GAP_SECONDS = 0.03
# Never a part of such a text: it may be a /stop.
_COMMAND_LINE = re.compile(r"(?i)!|/[a-z]+(?:\s|$)|(?:exit|quit)\s*$")
# Lines that came along with the one that a prompt returned. The next reader starts with them.
_left_over: List[str] = []


def _in_background(fd: int) -> bool:
    """Whether the terminal is another job's: reading it or changing its mode would stop this process."""
    try:
        return os.tcgetpgrp(fd) != os.getpgrp()
    except OSError:
        return False  # not our controlling terminal, so there is no job control to respect


def restore_terminal() -> None:
    """Give the terminal back in the mode the live input found it in, for a process about to end.

    Idempotent and lock-free, so a signal handler may call it at any time.
    """
    live = _live_input
    if live is not None:
        live._restore_mode()


def write_above_typing(text: str) -> bool:
    """Prints `text` above what is being typed, or returns False when nothing shows typed text now."""
    live = _live_input
    return live is not None and live.write_above(text)


def _restore_terminal_and_die(signum: int, _frame: object) -> None:
    restore_terminal()
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _suspend(signum: int, _frame: object) -> None:
    """Ctrl+Z: the shell gets its terminal back, and `fg` takes it again."""
    live = _live_input
    restore_terminal()
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)  # stops here
    signal.signal(signum, _suspend)
    if live is not None and live._screen is not None:
        live._old_attrs = None
        live._drawn = []  # the shell wrote below it
        if live._spinner is not None:
            live._spinner._drawn = []
        live._take_terminal(live._screen)
        live._changed = True


def _interrupt_prompt(_signum: int, _frame: object) -> None:
    """Ctrl+C at the prompt: `read_prompt` raises once the reader has ended. An exception raised here could
    come before `__exit__` can run, cut it short, or break a lock of `threading`."""
    live = _live_input
    if live is not None and not live.interrupted:
        live.interrupted = True
        return
    restore_terminal()  # the second one does not wait for the reader
    raise KeyboardInterrupt


# What takes the place of the default handler of a signal while the terminal is taken.
_GUARDS = {
    "SIGINT": _interrupt_prompt,
    "SIGTERM": _restore_terminal_and_die,
    "SIGHUP": _restore_terminal_and_die,
    "SIGQUIT": _restore_terminal_and_die,
    "SIGTSTP": _suspend,
}


def read_prompt(prompt: str) -> str:
    """`input()` for a person at a terminal: a line has no maximum length (1024 bytes on macOS), and a
    pasted text is one entry, whatever number of lines it has."""
    if (
        termios is None
        or not (is_tty(sys.stdin) and is_tty(sys.stdout))
        or os.environ.get("TERM") == "dumb"
        or _in_background(sys.stdin.fileno())  # stops, like any program that asks something from there
    ):
        return input(prompt)
    entered: List[str] = []
    with LiveTerminalInput(entered.append, prompt=prompt) as reader:
        reader.ended.wait()
    if reader.interrupted:
        raise KeyboardInterrupt
    if not entered:
        raise EOFError
    _left_over.extend(entered[1:])
    cols, _ = _screen_size(sys.stdout)
    sys.stdout.write(f"{reader.erase_drawing(cols)}{prompt}{entered[0]}\n")
    sys.stdout.flush()
    return entered[0]


class LiveTerminalInput:
    """Keyboard reader for the time Overseer spends working instead of prompting.

    The terminal keeps its own line editing and echo until a spinner that shows the typed text starts;
    only then is echo turned off, and from there on this class draws the text whenever no spinner does.
    Typed text is therefore visible with or without color, a spinner, or a terminal on stdout.

    With a `prompt` it reads one entry only, draws from the start, and Ctrl+D on an empty line ends it.
    """

    def __init__(
        self,
        on_line: Callable[[str], None],
        *,
        in_stream: Optional[TextIO] = None,
        on_buffer_change: Optional[Callable[[], None]] = None,
        on_interrupt: Optional[Callable[[], None]] = None,
        prompt: str = "",
    ) -> None:
        self.on_line = on_line
        self.in_stream = in_stream or sys.stdin
        self.on_buffer_change = on_buffer_change
        self.on_interrupt = on_interrupt
        self.prompt = prompt
        self.ended = threading.Event()  # nothing is read any more
        self._done = False  # the prompt has its entry, or got Ctrl+D
        self.interrupted = False  # Ctrl+C at the prompt
        self._lock = threading.Lock()
        self._buf: List[str] = []
        self._line_start = 0  # in `_buf`, of the last line that was joined without paste marks
        self._pasting = False  # between the marks of a paste
        self._catching_up = False  # reading what came before this reader: lines typed one by one, for all one can tell
        self._changed = False  # what is drawn is not what is in `_buf`
        self._escape = ""  # the escape sequence that is arriving
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._fd: Optional[int] = None
        self._old_attrs = None
        self._guarded_signals: List[Tuple[int, object]] = []  # each with the handler to put back
        # Where the typed text is drawn once echo is off; None while the terminal echoes by itself.
        self._draw_lock = threading.Lock()
        self._screen: Optional[TextIO] = None
        self._drawn: List[str] = []  # the rows of the prompt with its text, as they are on the screen
        self._spinner: Optional["ThinkingSpinner"] = None  # it draws what is typed under its own line
        self.active = False

    def current_buffer(self) -> str:
        with self._lock:
            return "".join(self._buf)

    def __enter__(self) -> "LiveTerminalInput":
        global _live_input
        if termios is None or tty is None:
            return self
        try:
            if not self.in_stream.isatty():
                return self
            self._fd = self.in_stream.fileno()
        except Exception:
            return self

        self.active = True
        _live_input = self
        self._catching_up = self._ready(0)
        if self.prompt and self._take_terminal(sys.stdout):
            self._draw_preview()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _spinner_started(self, spinner: "ThinkingSpinner") -> bool:
        """A spinner shows the typed text from now on: stop the terminal from echoing it too."""
        with self._draw_lock:
            if self._take_terminal(spinner.stream):
                self._spinner = spinner
            return self._spinner is not None

    def _take_terminal(self, screen: TextIO) -> bool:
        """Turns off the terminal's own line editing and echo: the typed text is drawn on `screen`."""
        if not self.active or self._fd is None:
            return False
        if self._old_attrs is None:
            if _in_background(self._fd):
                return False
            try:
                old_attrs = termios.tcgetattr(self._fd)
                self._old_attrs = old_attrs
                self._guard_signals()
                # Not the default TCSAFLUSH: it throws away what was typed before the spinner started.
                tty.setcbreak(self._fd, termios.TCSANOW)
            except Exception:
                self._old_attrs = None
                return False
            self._screen = screen
            self._tell_terminal(_MARK_PASTES)
        self._screen = screen
        return True

    def _tell_terminal(self, sequence: bytes) -> None:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            os.write(self._screen.fileno(), sequence)  # type: ignore[union-attr]

    def _spinner_stopped(self) -> None:
        with self._draw_lock:
            self._spinner = None
            if self._screen is not None and self.current_buffer():
                self._draw_preview()

    def _draw_preview(self, above: str = "") -> None:
        """Redraw the typed text: all of it at the prompt, or else its end on the current line. The caller
        holds `_draw_lock`."""
        assert self._screen is not None
        preview = self.current_buffer()
        line = ""
        try:
            cols, lines = _screen_size(self._screen)
            start = self.erase_drawing(cols)
            if self.prompt:
                line = self._lay_out_prompt(preview, cols, lines)
            elif preview:
                line = format_typed_line(preview, max_cols=max(16, cols - 2), color=supports_color(self._screen))
            self._screen.write(f"{start}{above}{line}")
            self._screen.flush()
        except Exception:
            pass

    def _lay_out_prompt(self, typed: str, cols: int, lines: int) -> str:
        """The prompt with the typed text, or with its end when the screen is not tall enough.

        The rows are broken here, one column early: how a terminal goes on after the last column varies,
        and to erase the drawing the number of its rows must be known.
        """
        prompt = ANSI_RE.sub("", self.prompt)
        text = f"{prompt}{typed}".replace("\t", " ")
        rows = [row for line in text.split("\n") for row in _rows_of(line, cols - 1)]
        if len(rows) > lines:
            first = _rows_of(f"{prompt}…", cols - 1)
            rows = first + rows[len(rows) + len(first) - lines :]
        self._drawn = rows
        shown = "\n".join(rows)
        return self.prompt + shown[len(prompt) :] if shown.startswith(prompt) else shown

    def erase_drawing(self, cols: int) -> str:
        return _erase(self._drawn, cols)

    def write_above(self, text: str) -> bool:
        """Print `text` without gluing it to the typed text shown between spinners.

        Returns False when this object is not drawing anything; the caller then prints as usual.
        """
        with self._draw_lock:
            if self._screen is None or self._spinner is not None:
                return False
            self._draw_preview(above=f"{text}\n")
            return True

    def _show_error(self, text: str) -> None:
        with self._draw_lock:
            screen = self._screen or sys.stderr
            notice = format_notice(plain_line(text), kind="error", color=supports_color(screen))
            if self._spinner is not None:
                self._spinner.write_above(notice)
                return
            if self._screen is not None:
                self._draw_preview(above=f"{notice}\n")
                return
        try:
            print(notice, file=screen, flush=True)
        except Exception:
            pass

    def _guard_signals(self) -> None:
        """Dying or stopping from a signal skips `__exit__`, which would leave the shell without echo."""
        for name, guard in _GUARDS.items():
            signum = getattr(signal, name, None)
            default = signal.default_int_handler if name == "SIGINT" else signal.SIG_DFL
            # Someone else's handler (or `nohup`) stays: it unwinds normally or calls restore_terminal().
            if signum is None or signal.getsignal(signum) != default:
                continue
            if name == "SIGINT" and not self.prompt:
                continue  # it cancels a turn, and what is typed until that has ended is still drawn here
            self._guarded_signals.append((signum, default))
            try:
                signal.signal(signum, guard)
            except ValueError:  # only the main thread may install handlers
                return

    def _unguard_signals(self) -> None:
        while self._guarded_signals:
            signum, default = self._guarded_signals.pop()
            if signal.getsignal(signum) in _GUARDS.values():
                signal.signal(signum, default)

    def _restore_mode(self) -> None:
        if self._fd is None or self._old_attrs is None or _in_background(self._fd):
            return
        self._tell_terminal(_DO_NOT_MARK_PASTES)
        try:
            termios.tcsetattr(self._fd, termios.TCSANOW, self._old_attrs)
        except Exception:
            pass

    def _notify(self) -> None:
        if self.on_buffer_change is not None:
            try:
                self.on_buffer_change()
            except Exception:
                pass
        with self._draw_lock:
            if self._screen is not None and self._spinner is None:
                self._draw_preview()

    def _ready(self, seconds: float) -> bool:
        """Whether there is something to read now, or comes in this time."""
        return self._fd is not None and bool(select.select([self._fd], [], [], seconds)[0])

    def _run(self) -> None:
        try:
            while _left_over and not self._done:
                self._submit(_left_over.pop(0))
            self._read()
        except (OSError, ValueError):
            pass  # the terminal is gone
        finally:
            self.ended.set()

    def _read(self) -> None:
        assert self._fd is not None
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while not (self._done or self.interrupted):
            if not self._ready(0.1):
                if self._stop.is_set():
                    return
                if self._escape == "\x1b":
                    self._escape = ""  # nothing followed: it was the Esc key itself
                self._show_changes()
                continue
            if _in_background(self._fd):  # what is typed is for the shell; `fg` may bring this job back
                if self._stop.wait(0.1):
                    return
                continue
            if not self._ready(0):
                continue  # typed for the shell while this process was stopped, and read there
            # One byte at a time: what follows the entry of a prompt is for the next reader.
            byte = os.read(self._fd, 1)
            if byte:
                self._feed(decoder.decode(byte))
                if not self._ready(0):
                    self._catching_up = False
                    self._show_changes()
            elif self.prompt or self._stop.wait(0.1):
                return
            # Otherwise Ctrl+D on an empty line, while the terminal does the line editing: typing may go on.

    def _show_changes(self) -> None:
        if self._changed:
            self._changed = False
            self._notify()

    def _feed(self, text: str) -> None:
        for ch in text:
            if self._escape and " " <= ch <= "~":
                self._escape += ch
                if not _UNFINISHED_ESCAPE.fullmatch(self._escape):
                    if self._escape in (_PASTE_START, _PASTE_END):
                        self._pasting = self._escape == _PASTE_START
                    self._escape = ""
                continue
            # A sequence cut short by a control or non-ASCII character is over, and the character counts by itself.
            self._escape = ch if ch == "\x1b" else ""
            if self._escape:
                continue
            if ch in "\r\n" and not self._pasting:
                self._end_line()
                continue
            if ch == "\x04" and self.prompt and not self._buf:
                self._done = True
                return
            with self._lock:
                if ch >= " " and not "\x7f" <= ch <= "\x9f":
                    self._buf.append(ch)
                elif self._pasting:
                    if ch in "\r\n\t":
                        self._buf.append("\t" if ch == "\t" else "\n")
                elif ch in "\x7f\x08":
                    del self._buf[-1:]
                elif ch == "\x17":  # Ctrl+W
                    while self._buf and self._buf[-1].isspace():
                        self._buf.pop()
                    while self._buf and not self._buf[-1].isspace():
                        self._buf.pop()
                elif ch in "\x15\x03":
                    self._buf.clear()
                elif ch == "\t":
                    self._buf.append(" ")
                self._line_start = min(self._line_start, len(self._buf))
            self._changed = True
            if ch == "\x03" and not self._pasting:
                if self.on_interrupt is not None:
                    self.on_interrupt()
                else:
                    os.kill(os.getpid(), signal.SIGINT)

    def _end_line(self) -> None:
        """Enter, or the end of a line in a text that was pasted without marks."""
        line = "".join(self._buf[self._line_start :])  # without the lines before it: a paste may have thousands
        command = _COMMAND_LINE.match(line)
        if not command and not self._catching_up and self._ready(_PASTE_GAP_SECONDS):
            with self._lock:
                self._buf.append("\n")
                self._line_start = len(self._buf)
            self._changed = True
            return
        with self._lock:
            before = "".join(self._buf[: self._line_start])
            self._buf.clear()
            self._line_start = 0
        self._changed = False
        self._notify()
        for entry in (before, line) if command and before else (before + line,):
            self._submit(entry)

    def _submit(self, text: str) -> None:
        line = text.strip()
        if not line and not self.prompt:
            return
        self._done = bool(self.prompt)
        try:
            self.on_line(line)
        except Exception as exc:
            self._show_error(f"`{line}` failed: {type(exc).__name__}: {exc}")

    def __exit__(self, exc_type, exc, tb) -> None:
        global _live_input
        self._stop.set()
        try:
            # Before the mode changes: a reader caught between select and read would block on, and
            # then steal, the next line typed at the prompt.
            if self._thread is not None:
                self._thread.join(timeout=0.5)
        finally:
            self._restore_mode()
            self._unguard_signals()
            if _live_input is self:
                _live_input = None
            self.active = False
            with self._draw_lock:
                screen, self._screen = self._screen, None
        unsent = self.current_buffer().strip()
        if screen is not None and unsent and not self.prompt:
            notice = format_notice(f"Not sent: {unsent}", kind="warn", more="It was typed, and not entered", color=supports_color(screen))
            try:
                screen.write(f"\r\033[2K{notice}\n")
                screen.flush()
            except Exception:
                pass


class ThinkingSpinner:
    """The last line of the terminal while something runs, with what the user types under it. It never wraps, and what
    is printed meanwhile goes above it."""

    def __init__(
        self,
        stream: Optional[TextIO],
        provider: str,
        message: str = "Thinking",
        *,
        stages: Sequence[str] = (),
        stage: str = "",
        input_preview_fn: Optional[Callable[[], str]] = None,
        queued_count_fn: Optional[Callable[[], int]] = None,
        waits_since: Optional[float] = None,
    ) -> None:
        """With `waits_since`, of time.monotonic(), nothing runs: the sign stands still."""
        self.stream = stream or sys.stdout
        self.provider = provider
        self.message = message
        self.stages, self.stage = tuple(stages), stage
        self.input_preview_fn = input_preview_fn
        self.queued_count_fn = queued_count_fn
        # Drawing needs a terminal, not color: with NO_COLOR this line still shows what is being typed.
        self.enabled = is_tty(self.stream)
        self.color = supports_color(self.stream)
        self._live: Optional[LiveTerminalInput] = None
        self._typing = False  # what is typed has a line here
        self._drawn: List[str] = []  # the rows on the screen, without their colors
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._write_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._start = 0.0
        self._idx = 0
        self._waits_since = waits_since
        self._frames, self._every = (SPINNER_FRAMES, 0.2) if waits_since is None else (("◷",), 1.0)

    def trigger_redraw(self) -> None:
        self._wake.set()

    def set_message(self, message: str) -> None:
        if message and message != self.message:
            self.message = message
            self._wake.set()

    def write_above(self, text: str) -> None:
        with self._write_lock:
            with contextlib.suppress(Exception):
                if self._drawn:
                    self._draw(above=f"{text}\n")
                else:
                    self.stream.write(f"\r\033[2K{text}\n" if self.enabled else f"{text}\n")
                    self.stream.flush()
        self._wake.set()

    def __enter__(self) -> "ThinkingSpinner":
        self._start = time.monotonic() if self._waits_since is None else self._waits_since
        if not self.enabled:
            return self
        if self.input_preview_fn is not None and _live_input is not None:
            self._live = _live_input
            self._typing = self._live._spinner_started(self)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _draw(self, above: str = "") -> None:
        """Draws the line again, in one write so that nothing blinks. The caller holds `_write_lock`."""
        cols = shutil.get_terminal_size((80, 24)).columns
        room = max(16, cols - 2)
        rows = [
            format_spinner_line(
                self._frames[self._idx % len(self._frames)], self.provider, self.message, int(time.monotonic() - self._start), max_cols=room, color=self.color,
                queued=self.queued_count_fn() if self.queued_count_fn is not None else 0, stages=self.stages, stage=self.stage,
            )
        ]
        typed = self.input_preview_fn() if self.input_preview_fn is not None else ""
        if self._typing or typed:
            rows.append(format_typed_line(typed, max_cols=room, color=self.color))
        self.stream.write(f"{_erase(self._drawn, cols)}{above}{chr(10).join(rows)}")
        self._drawn = [ANSI_RE.sub("", row) for row in rows]
        self.stream.flush()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                with self._write_lock:
                    self._draw()
            except Exception:
                break
            self._idx += 1
            self._wake.wait(self._every)
            self._wake.clear()

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.enabled:
            return
        self._stop.set()
        self._wake.set()
        try:
            if self._thread is not None:
                self._thread.join(timeout=0.5)
            with self._write_lock:
                with contextlib.suppress(Exception):
                    self.stream.write(_erase(self._drawn, shutil.get_terminal_size((80, 24)).columns))
                    self.stream.flush()
                self._drawn = []
        finally:
            if self._live is not None:
                self._live._spinner_stopped()


def _shorten_exec_command(raw_cmd: str) -> str:
    cmd = raw_cmd.strip()
    m = re.match(r'^/(?:bin|usr/bin)/(?:zsh|bash|sh)\s+-[a-z]*c\s+["\'](.*?)["\']\s+in\s+\S+$', cmd)
    if m:
        cmd = m.group(1)
    else:
        cmd = re.sub(r'^/(?:bin|usr/bin)/(?:zsh|bash|sh)\s+-[a-z]*c\s+["\']?', "", cmd)
        cmd = re.sub(r"\s+in\s+/\S+$", "", cmd)
    return " ".join(cmd.split())


def summarize_exec_command(raw_cmd: str, *, known_only: bool = False) -> str:
    """Converts raw shell invocations into short, human-readable activity labels. `known_only` returns "" for the others."""
    # The start of a command is enough for a label. Without the limit, the searches below take time that
    # grows with the square of the length, holding the GIL against the spinner and the live input.
    cmd = _shorten_exec_command(raw_cmd[:2000])
    if not cmd:
        return ""
    lower = cmd.lower()

    if re.search(r"\b(pytest|unittest|npm\s+test|pnpm\s+test|cargo\s+test|go\s+test|jest|vitest)\b", lower):
        return "Running test suite"
    if re.search(r"\b(npm\s+run\s+build|pnpm\s+build|cargo\s+build|go\s+build|make)\b", lower):
        return "Building project"

    m_write = re.search(r"(?:cat\s*>\s*|tee\s+)([^\s;<>'\"&|]+)", cmd)
    if m_write:
        return f"Writing {pathlib.Path(m_write.group(1)).name}"

    if "python" in lower:
        m_py = re.search(r"([A-Za-z0-9_./-]+\.py)\b", cmd)
        if m_py:
            return f"Running {pathlib.Path(m_py.group(1)).name}"
        return "Running Python script"

    if re.search(r"\bgit\s+diff\b", lower):
        return "Checking git diff"
    if re.search(r"\bgit\s+log\b", lower):
        return "Checking git history"
    if re.search(r"\bgit\s+status\b", lower):
        return "Checking git status"

    if re.search(r"\b(rg|grep)\b", lower):
        m_pat = re.search(r"\b(?:rg|grep)\b[^'\"]*['\"]([^'\"]{2,28})['\"]", cmd)
        return f"Searching '{m_pat.group(1)}'" if m_pat else "Searching codebase"

    if re.search(r"\b(cat|sed|head|tail|ls|wc)\b", lower):
        paths = re.findall(r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.*-]+)+)", cmd)
        names: List[str] = []
        for p in paths:
            base = pathlib.Path(p.rstrip(";,:'\"")).name
            if base and base not in names and base not in ("bin", "zsh", "bash"):
                names.append(base)
        if names:
            shown = ", ".join(names[:3]) + ("…" if len(names) > 3 else "")
            return f"Inspecting {shown}"
        return "Inspecting files"

    return "" if known_only else f"Running {cmd}"


def parse_live_activity(provider: str, chunk: str, state: Dict[str, object]) -> List[tuple[str, str]]:
    events: List[tuple[str, str]] = []
    carry = str(state.get("carry", ""))
    lines = (carry + chunk).splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        state["carry"] = lines.pop()
    else:
        state["carry"] = ""

    expect = str(state.get("expect", ""))
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line == LIVE_LINE:
            state["live"] = True
        if provider == "codex" and not state.get("live"):
            if line == "codex":
                expect = "codex_thought"
                continue
            if line == "exec":
                expect = "codex_exec"
                continue
            if line.startswith("file update"):
                expect = "codex_file"
                continue
            if expect == "codex_thought":
                expect = ""
                if not line.startswith(("succeeded in ", "failed in ", "tokens used")):
                    events.append(("thought", line))
                continue
            if expect == "codex_exec":
                expect = ""
                summary = summarize_exec_command(line)
                if summary:
                    events.append(("tool", summary))
                continue
            if expect == "codex_file":
                m_f = re.match(r"^[MAD]\s+(.+)$", line)
                if m_f:
                    events.append(("tool", f"Editing {m_f.group(1).strip()}"))
                    continue
                expect = ""
        elif provider == "antigravity":
            m_dir = re.search(r"CLI app data directory:\s*(\S+)", line)
            if m_dir:
                state["agy_app_data_dir"] = m_dir.group(1).strip()
            m_conv = re.search(r"(?:Created|Streaming) conversation\s+([0-9a-fA-F-]{8,})", line)
            if m_conv:
                state["agy_conv_id"] = m_conv.group(1).strip()
            if "Starting language server" in line:
                events.append(("status", "Starting"))
            elif "Sending user message" in line:
                events.append(("status", "Starting"))
            elif "streamGenerateContent" in line:
                step = int(state.get("agy_turns", 0)) + 1
                state["agy_turns"] = step
                events.append(("status", "Thinking"))
        elif line.startswith(TOOL_MARK):
            label = line.removeprefix(TOOL_MARK)
            events.append(("tool", summarize_exec_command(label[2:]) if label.startswith("$ ") else label))
        elif line.startswith(SAID_MARK):
            events.append(("thought", line.removeprefix(SAID_MARK)))

    state["expect"] = expect
    return events


def _unquote_arg(value: object) -> str:
    s = str(value or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded.strip()
        except Exception:
            return s[1:-1].strip()
    return s


def parse_antigravity_transcript_chunk(chunk: str, state: Dict[str, object]) -> List[tuple[str, str]]:
    """Extracts readable thoughts and tool actions from Antigravity's live transcript.jsonl."""
    events: List[tuple[str, str]] = []
    carry = str(state.get("agy_tx_carry", ""))
    lines = (carry + chunk).splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        state["agy_tx_carry"] = lines.pop()
    else:
        state["agy_tx_carry"] = ""

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict) or obj.get("type") != "PLANNER_RESPONSE":
            continue

        thinking = " ".join(str(obj.get("thinking") or "").split())
        if thinking:
            snippet = thinking if len(thinking) <= 200 else thinking[:199].rstrip() + "…"
            events.append(("thought", snippet))

        for tc in obj.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or "").strip()
            args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            if name == "run_command":
                summary = _unquote_arg(args.get("toolSummary"))
                if not summary:
                    summary = summarize_exec_command(_unquote_arg(args.get("CommandLine")))
                if summary:
                    events.append(("tool", summary))
            elif name == "read_file":
                path = _unquote_arg(args.get("Path"))
                if path:
                    events.append(("tool", f"Reading {pathlib.Path(path).name}"))
            elif name == "edit_file":
                path = _unquote_arg(args.get("Path"))
                if path:
                    events.append(("tool", f"Editing {pathlib.Path(path).name}"))
            elif name == "write_file":
                path = _unquote_arg(args.get("Path"))
                if path:
                    events.append(("tool", f"Writing {pathlib.Path(path).name}"))
            elif name == "search_web":
                query = _unquote_arg(args.get("query"))
                events.append(("tool", f"Searching web: {query[:48]}" if query else "Searching web"))
            elif name:
                events.append(("tool", f"Running {name}"))
    return events


def format_activity_line(kind: str, text: str, *, max_cols: int = 80, color: bool = True) -> str:
    """What the agent did, or what it said on the way, which is easier to read without a sign of its own."""
    room = max(16, max_cols - 6)
    clean = plain_line(text)
    if kind != "thought":
        return f"    {style('·', FG_GRAY, enabled=color)} {style(fit(clean, room), DIM, FG_GRAY, enabled=color)}"
    rows = _wrap_columns(clean, room)
    if len(rows) > 4:
        rows = rows[:4]
        rows[-1] = _take_columns(rows[-1], room - 1).rstrip() + "…"
    return "\n".join(f"    {style(row, FG_WHITE, enabled=color)}" for row in rows)


class _LogTail:
    """Reads what a log gained since the last read, from the top again when it became another log."""

    _ANCHOR_BYTES = 256

    def __init__(self, path: pathlib.Path, *, skip_existing: bool = False) -> None:
        self.path = path
        self._offset = 0
        # The bytes right before the offset. The size alone does not tell a rewritten log from one that
        # grew: between two reads the new content can get longer than the old one was.
        self._anchor = b""
        self._decoder = codecs.getincrementaldecoder("utf-8")("ignore")  # a read may end inside a character
        if skip_existing:
            try:
                with path.open("rb") as fh:
                    self._offset = fh.seek(0, os.SEEK_END)
                    fh.seek(max(0, self._offset - self._ANCHOR_BYTES))
                    self._anchor = fh.read(self._ANCHOR_BYTES)
            except OSError:
                pass

    def read(self, limit: int) -> tuple[str, bool]:
        """Returns the new text and whether it comes from a rewritten log."""
        try:
            with self.path.open("rb", buffering=0) as fh:
                fh.seek(self._offset - len(self._anchor))
                # In one read: between two of them the log may be written anew.
                raw = fh.read(len(self._anchor) + limit) or b""
                rewritten = not raw.startswith(self._anchor)
                if rewritten:
                    fh.seek(0)
                    self._offset = 0
                    self._anchor = b""
                    self._decoder.reset()
                    raw = fh.read(limit) or b""
                raw = raw[len(self._anchor) :]
        except OSError:
            return "", False
        self._offset += len(raw)
        self._anchor = (self._anchor + raw)[-self._ANCHOR_BYTES :]
        return self._decoder.decode(raw), rewritten


class LogActivityWatcher:
    """Tails a provider's live log file and prints clean activity updates above the spinner. What an agent says last is
    its answer, which is printed by itself: so what it says waits a moment here, for the end or for what it does next."""

    _HOLD_SECONDS = 3.0

    def __init__(
        self,
        log_path: pathlib.Path,
        provider: str,
        spinner: ThinkingSpinner,
        *,
        color: bool = True,
        poll_interval: float = 0.4,
    ) -> None:
        self.log_path = log_path
        self.provider = provider
        self.spinner = spinner
        self.color = color
        self.poll_interval = poll_interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._log: Optional[_LogTail] = None
        self._transcript: Optional[_LogTail] = None
        self._state: Dict[str, object] = {}
        self._held, self._held_until = "", 0.0

    def __enter__(self) -> "LogActivityWatcher":
        # An earlier attempt at the same turn leaves its log here until the adapter starts a new one.
        self._log = _LogTail(self.log_path, skip_existing=True)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _poll_once(self, *, last: bool = False) -> None:
        assert self._log is not None
        text, rewritten = self._log.read(4 * 1024 * 1024 if last else 65536)
        if rewritten:
            self._state.clear()
            self._transcript = None
        if last:
            text = self._without_answer(text) + "\n"  # nothing will complete a line left without its newline
        events = parse_live_activity(self.provider, text, self._state) if text else []

        if self.provider == "antigravity" and self._state.get("agy_conv_id"):
            app_dir = str(self._state.get("agy_app_data_dir") or (pathlib.Path.home() / ".gemini" / "antigravity-cli"))
            conv_id = str(self._state["agy_conv_id"])
            tx_path = pathlib.Path(app_dir) / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            if self._transcript is None or self._transcript.path != tx_path:
                self._transcript = _LogTail(tx_path)
            tx_text, _ = self._transcript.read(4 * 1024 * 1024 if last else 131072)
            if last:
                tx_text += "\n"
            if tx_text:
                events.extend(parse_antigravity_transcript_chunk(tx_text, self._state))

        for kind, text in events:
            if kind == "status":
                self.spinner.set_message(text)
            elif kind == "thought":
                self._tell_held()
                self.spinner.set_message("Thinking")
                self._held, self._held_until = text, time.monotonic() + self._HOLD_SECONDS
            elif kind == "tool":
                self._tell_held()
                self.spinner.set_message(text)  # first: the line above draws the spinner again
                if self._state.get("last_tool") != text:
                    self._tell(kind, text)
                self._state["last_tool"] = text
        if last and self._held.strip() in (line.strip() for line in self._answer().splitlines()):
            self._held = ""
        if last or time.monotonic() >= self._held_until:
            self._tell_held()

    def _tell(self, kind: str, text: str) -> None:
        cols = shutil.get_terminal_size((80, 24)).columns
        self.spinner.write_above(format_activity_line(kind, text, max_cols=max(24, cols - 2), color=self.color))

    def _tell_held(self) -> None:
        if self._held:
            held, self._held = self._held, ""
            self._tell("thought", held)
            self._state["last_tool"] = ""

    def _answer(self) -> str:
        if self.log_path.suffix != ".log":
            return ""
        try:
            return self.log_path.with_suffix("").read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return ""

    def _without_answer(self, text: str) -> str:
        """The adapter copies the answer to the end of the log. It is printed by itself; it is not activity."""
        return text.rstrip().removesuffix(self._answer())

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception:
                pass
            self._stop.wait(self.poll_interval)
        # The provider is done; what it wrote after the read above has not been shown yet.
        try:
            self._poll_once(last=True)
        except Exception:
            pass

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
