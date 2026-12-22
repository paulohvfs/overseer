"""Responsive terminal UI (desktop + narrow mobile), 1-line spinner, live input, and activity stream."""

from __future__ import annotations

import codecs
import json
import os
import pathlib
import re
import select
import shutil
import signal
import sys
import textwrap
import threading
import time
from typing import Callable, Dict, List, Optional, TextIO

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - non-POSIX fallback
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

from .quotas import ProviderQuota

APP_NAME = "OVERSEER"
APP_SLUG = "overseer"

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
ITALIC = "\033[3m"
UNDERLINE = "\033[4m"

FG_CYAN = "\033[38;5;45m"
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
    "codex": FG_GREEN,
    "antigravity": FG_CYAN,
}

PROVIDER_ICONS = {
    "claude": "✦",
    "codex": "◈",
    "antigravity": "❖",
}

OVERSEER_LOGO = (
    "   ╱▔▔▔╲   ",
    " ╱ ╭───╮ ╲ ",
    " ╲ ╰─◉─╯ ╱ ",
    "   ╲▁▁▁╱   ",
)

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


def visible_len(text: str) -> int:
    return len(ANSI_RE.sub("", text))


def supports_color(stream: Optional[TextIO] = None) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    target = stream or sys.stdout
    try:
        return bool(target.isatty())
    except Exception:
        return False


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
        target.write(f"\033]0;{title}\007")
        target.flush()


def provider_badge(provider: str, *, color: bool = True) -> str:
    icon = PROVIDER_ICONS.get(provider, "●")
    col = PROVIDER_COLORS.get(provider, FG_MAGENTA)
    return style(f"{icon} {provider}", BOLD, col, enabled=color)


def _pct_color(used_pct: float) -> str:
    if used_pct >= 80.0:
        return FG_RED
    if used_pct >= 50.0:
        return FG_YELLOW
    return FG_GREEN


def _mini_bar(used_pct: float, *, width: int = 8, color: bool = True) -> str:
    clamped = max(0.0, min(100.0, used_pct))
    filled = int(round((clamped / 100.0) * width))
    bar = "█" * filled + "░" * (width - filled)
    return style(bar, _pct_color(clamped), enabled=color)


def _short_status(status: str) -> str:
    return {
        "limit_reached": "limit",
        "cooldown": "cooldown",
        "unavailable": "unavail.",
        "no_data": "no data",
    }.get(status, status)


def format_colored_quota_row(q: ProviderQuota, now: float, *, color: bool = True) -> str:
    icon = PROVIDER_ICONS.get(q.provider, "●")
    pcol = PROVIDER_COLORS.get(q.provider, FG_WHITE)
    name_col = style(f"{icon} {q.provider:<11s}", BOLD, pcol, enabled=color)

    if q.five_hour is None or q.weekly is None:
        tag = style(f"[{_short_status(q.status)}]", FG_RED if q.status == "unavailable" else FG_GRAY, enabled=color)
        reason = style(q.reason, DIM, enabled=color)
        return f"{name_col}  {tag} {reason}"

    bar_5h = _mini_bar(q.five_hour.used_pct, color=color)
    bar_wk = _mini_bar(q.weekly.used_pct, color=color)
    when = time.strftime("%m/%d %H:%M", time.localtime(q.weekly.resets_at))
    headroom = q.headroom_per_hour(now)
    hr_col = FG_GREEN if q.eligible else FG_GRAY

    parts = [
        name_col,
        f"5h {bar_5h} {q.five_hour.used_pct:3.0f}%",
        f"wk {bar_wk} {q.weekly.used_pct:3.0f}%",
        style(when, FG_GRAY, enabled=color),
        style(f"{headroom:.2f}%/h", hr_col, enabled=color),
    ]
    tags: List[str] = []
    if q.stale:
        tags.append(style("stale", DIM, FG_YELLOW, enabled=color))
    if not q.eligible:
        tags.append(style(_short_status(q.status), BOLD, FG_RED, enabled=color))
    if tags:
        parts.append(" · ".join(tags))
    return "  ".join(parts)


def format_compact_quota_row(q: ProviderQuota, now: float, *, color: bool = True) -> str:
    icon = PROVIDER_ICONS.get(q.provider, "●")
    pcol = PROVIDER_COLORS.get(q.provider, FG_WHITE)
    short_name = {"antigravity": "agy"}.get(q.provider, q.provider)
    name_col = style(f"{icon} {short_name:<6s}", BOLD, pcol, enabled=color)

    if q.five_hour is None or q.weekly is None:
        tag = style(f"[{_short_status(q.status)}]", FG_RED if q.status == "unavailable" else FG_GRAY, enabled=color)
        return f"{name_col} {tag}"

    p5 = style(f"{q.five_hour.used_pct:3.0f}%", _pct_color(q.five_hour.used_pct), enabled=color)
    pw = style(f"{q.weekly.used_pct:3.0f}%", _pct_color(q.weekly.used_pct), enabled=color)
    tail = (
        style(_short_status(q.status), BOLD, FG_RED, enabled=color)
        if not q.eligible
        else style(f"{q.headroom_per_hour(now):.2f}%/h", FG_GREEN, enabled=color)
    )
    return f"{name_col} 5h {p5} wk {pw} {tail}"


def _pad_box_line(content: str, inner_width: int, *, color: bool = True, margin: int = 2) -> str:
    pad = max(0, inner_width - visible_len(content))
    left = style("│", FG_CYAN, enabled=color)
    right = style("│", FG_CYAN, enabled=color)
    sp = " " * margin
    return f"{left}{sp}{content}{' ' * pad}{sp}{right}"


def _truncate_ansi(content: str, max_width: int) -> str:
    if visible_len(content) <= max_width:
        return content
    plain = ANSI_RE.sub("", content)
    return plain[: max(1, max_width - 1)].rstrip() + "…"


def render_banner(
    quotas: Dict[str, ProviderQuota],
    *,
    project_name: str = "workspace",
    impl_provider: Optional[str],
    rev_provider: Optional[str],
    now: float,
    color: bool = True,
    max_cols: Optional[int] = None,
) -> str:
    term_cols = max_cols if max_cols is not None else shutil.get_terminal_size((100, 30)).columns

    if term_cols < 94:
        inner_width = max(28, term_cols - 4)
        header_rows = [
            f"{style('◈ ' + APP_NAME, BOLD, FG_CYAN, enabled=color)} {style('· ' + project_name, FG_GRAY, enabled=color)}",
        ]
        quota_rows = [format_compact_quota_row(q, now, color=color) for q in quotas.values()]
        impl_short = {"antigravity": "agy"}.get(impl_provider or "", impl_provider or "none")
        rev_short = {"antigravity": "agy"}.get(rev_provider or "", rev_provider or "pause")
        impl_badge = (
            style(f"{PROVIDER_ICONS.get(impl_provider, '●')} {impl_short}", BOLD, PROVIDER_COLORS.get(impl_provider, FG_WHITE), enabled=color)
            if impl_provider
            else style("none", FG_RED, enabled=color)
        )
        rev_badge = (
            style(f"{PROVIDER_ICONS.get(rev_provider, '●')} {rev_short}", BOLD, PROVIDER_COLORS.get(rev_provider, FG_WHITE), enabled=color)
            if rev_provider
            else style("pause", FG_YELLOW, enabled=color)
        )
        footer_rows = [
            f"{style('impl', DIM, FG_GRAY, enabled=color)} {impl_badge} {style('│', FG_GRAY, enabled=color)} {style('rev', DIM, FG_GRAY, enabled=color)} {rev_badge}",
            style("/continue /quotas /pause /status /exit", DIM, FG_GRAY, enabled=color),
        ]
        top = style("╭" + "─" * (inner_width + 2) + "╮", FG_CYAN, enabled=color)
        mid = style("├" + "─" * (inner_width + 2) + "┤", FG_GRAY, enabled=color)
        bot = style("╰" + "─" * (inner_width + 2) + "╯", FG_CYAN, enabled=color)
        lines = [top]
        lines.extend(_pad_box_line(_truncate_ansi(r, inner_width), inner_width, color=color, margin=1) for r in header_rows)
        lines.append(mid)
        lines.extend(_pad_box_line(_truncate_ansi(r, inner_width), inner_width, color=color, margin=1) for r in quota_rows)
        lines.append(mid)
        lines.extend(_pad_box_line(_truncate_ansi(r, inner_width), inner_width, color=color, margin=1) for r in footer_rows)
        lines.append(bot)
        return "\n".join(lines)

    title = style(APP_NAME, BOLD, FG_WHITE, enabled=color)
    subtitle = style(f"Multi-agent orchestrator · {project_name}", FG_GRAY, enabled=color)
    providers_line = "  ".join(provider_badge(name, color=color) for name in quotas.keys())
    tagline = style("5h+weekly quota routing · specialists · mandatory cross-review", DIM, FG_CYAN, enabled=color)

    header_rows = [
        f"{style(logo, BOLD, FG_CYAN, enabled=color)}   {info}"
        for logo, info in zip(OVERSEER_LOGO, (title, subtitle, providers_line, tagline))
    ]
    quota_rows = [format_colored_quota_row(q, now, color=color) for q in quotas.values()]

    impl_str = provider_badge(impl_provider, color=color) if impl_provider else style("none", FG_RED, enabled=color)
    rev_str = provider_badge(rev_provider, color=color) if rev_provider else style("pause for user", FG_YELLOW, enabled=color)
    footer_rows = [
        f"{style('Routing:', BOLD, FG_WHITE, enabled=color)}    implement {impl_str}   │   review {rev_str}",
        f"{style('Commands:', DIM, FG_GRAY, enabled=color)}   "
        + style("/continue  /quotas  /roles  /role  /switch  /status  /clear  /exit", DIM, FG_WHITE, enabled=color),
    ]

    all_rows = header_rows + quota_rows + footer_rows
    max_content = max((visible_len(r) for r in all_rows), default=72)
    inner_width = max(72, min(max_content, max(72, term_cols - 6)))
    if max_content > inner_width:
        inner_width = max_content

    top = style("╭" + "─" * (inner_width + 4) + "╮", FG_CYAN, enabled=color)
    mid = style("├" + "─" * (inner_width + 4) + "┤", FG_GRAY, enabled=color)
    bot = style("╰" + "─" * (inner_width + 4) + "╯", FG_CYAN, enabled=color)

    lines = [top]
    lines.extend(_pad_box_line(r, inner_width, color=color) for r in header_rows)
    lines.append(mid)
    lines.extend(_pad_box_line(r, inner_width, color=color) for r in quota_rows)
    lines.append(mid)
    lines.extend(_pad_box_line(r, inner_width, color=color) for r in footer_rows)
    lines.append(bot)
    return "\n".join(lines)


def format_prompt(active_provider: str, *, color: bool = True) -> str:
    if not color:
        tag = f"[{active_provider}]" if active_provider else ""
        return f"{APP_SLUG}{tag}> "
    col = PROVIDER_COLORS.get(active_provider, FG_CYAN)
    icon = PROVIDER_ICONS.get(active_provider, "◈")
    prov_part = f" {style(f'{icon} {active_provider}', col, enabled=True)}" if active_provider else ""
    return f"{style(APP_SLUG, BOLD, FG_WHITE, enabled=True)}{prov_part} {style('›', BOLD, FG_CYAN, enabled=True)} "


def _render_inline_md(text: str, *, color: bool = True) -> str:
    def _link_repl(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        if not color:
            return label
        return f"\033]8;;{url}\033\\{style(label, UNDERLINE, FG_CYAN, enabled=True)}\033]8;;\033\\"

    out = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link_repl, text)
    out = re.sub(r"`([^`\n]+)`", lambda m: style(m.group(1), FG_CYAN, enabled=color), out)
    out = re.sub(r"\*\*([^\n*]+?)\*\*", lambda m: style(m.group(1), BOLD, FG_WHITE, enabled=color), out)
    out = re.sub(r"(?<!\*)\*([^\n*]+?)\*(?!\*)", lambda m: style(m.group(1), ITALIC, enabled=color), out)
    return out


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
    raw_lines = text.strip().splitlines()
    out: List[str] = []
    in_code = False
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        stripped = line.strip()
        if re.match(r"(?i)^OVERSEER_NEXT:\s*(CONTINUE|DONE|PAUSE_FOR_USER)", stripped):
            i += 1
            continue
        if stripped.startswith("```"):
            in_code = not in_code
            i += 1
            continue
        if in_code:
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
    return "\n".join(out).strip()


def _wrap_ansi_line(line: str, width: int) -> List[str]:
    """Word-wraps a line containing ANSI/OSC8 escapes using visible_len."""
    if width < 16 or visible_len(line) <= width:
        return [line]
    plain = ANSI_RE.sub("", line)
    # Keep table borders / code fences intact
    if plain.startswith(("┌", "├", "└", "│", "  │ ")):
        return [line]
    m_indent = re.match(r"^(\s*(?:•\s+)?)", plain)
    cont_indent = " " * len(m_indent.group(1)) if m_indent else ""
    if len(cont_indent) >= width - 8:
        cont_indent = "  "

    tokens = line.split(" ")
    out: List[str] = []
    cur = ""
    cur_len = 0
    for tok in tokens:
        tlen = visible_len(tok)
        if not cur:
            cur = tok
            cur_len = tlen
        elif cur_len + 1 + tlen <= width:
            cur = f"{cur} {tok}"
            cur_len += 1 + tlen
        else:
            out.append(cur)
            cur = f"{cont_indent}{tok}"
            cur_len = len(cont_indent) + tlen
    if cur:
        out.append(cur)
    return out or [line]


def format_response_block(
    provider: str,
    text: str,
    *,
    color: bool = True,
    max_cols: Optional[int] = None,
) -> str:
    badge = provider_badge(provider or APP_SLUG, color=color)
    col = PROVIDER_COLORS.get(provider, FG_CYAN)
    bar = style("┃", col, enabled=color)
    term_cols = max_cols if max_cols is not None else shutil.get_terminal_size((80, 24)).columns
    content_width = max(24, term_cols - 3)
    rendered = render_markdown_ansi(text, color=color)
    body: List[str] = []
    for raw_line in rendered.splitlines():
        if not raw_line:
            body.append(bar)
            continue
        for wrapped in _wrap_ansi_line(raw_line, content_width):
            body.append(f"{bar} {wrapped}")
    return "\n" + "\n".join([f"{bar} {badge}", *body]) + "\n"


def format_notice(text: str, *, kind: str = "info", color: bool = True) -> str:
    palette = {"info": FG_CYAN, "warn": FG_YELLOW, "error": FG_RED, "ok": FG_GREEN}
    col = palette.get(kind, FG_CYAN)
    prefix = style(f"◈ {APP_SLUG}", BOLD, col, enabled=color)
    return f"{prefix} {style(text, col if kind != 'info' else FG_WHITE, enabled=color)}"


def format_spinner_line(
    frame: str,
    provider: str,
    message: str,
    elapsed: int,
    *,
    max_cols: int = 80,
    color: bool = True,
    queued: int = 0,
    input_preview: str = "",
) -> str:
    budget = max(16, max_cols)
    if input_preview:
        avail = max(4, budget - 2)
        shown = input_preview if len(input_preview) <= avail else "…" + input_preview[-(avail - 1):]
        return f"{style('›', BOLD, FG_CYAN, enabled=color)} {style(shown, FG_WHITE, enabled=color)}"

    col = PROVIDER_COLORS.get(provider, FG_CYAN)
    icon = PROVIDER_ICONS.get(provider, "◈")
    suffix_plain = f" ({elapsed}s)" + (f" [+{queued}]" if queued > 0 else "")
    head_plain = f"{frame} {icon} {provider}"

    if len(head_plain) + len(suffix_plain) >= budget:
        compact = f"{frame} {provider}{suffix_plain}"
        if len(compact) > budget:
            compact = compact[: max(1, budget - 1)] + "…"
        return style(compact, BOLD, col, enabled=color)

    msg_budget = budget - len(head_plain) - len(suffix_plain) - 1
    clean_msg = " ".join(message.split())
    if msg_budget <= 2:
        msg_part = ""
    else:
        if len(clean_msg) > msg_budget:
            clean_msg = clean_msg[: msg_budget - 1].rstrip() + "…"
        msg_part = " " + style(clean_msg, ITALIC, FG_GRAY, enabled=color)

    q_part = " " + style(f"[+{queued}]", BOLD, FG_YELLOW, enabled=color) if queued > 0 else ""
    return (
        f"{style(frame, BOLD, col, enabled=color)} "
        f"{style(f'{icon} {provider}', BOLD, col, enabled=color)}"
        f"{msg_part} "
        f"{style(f'({elapsed}s)', DIM, FG_GRAY, enabled=color)}"
        f"{q_part}"
    )


class LiveTerminalInput:
    """Non-blocking cbreak keyboard reader while Overseer executes provider turns."""

    def __init__(
        self,
        on_line: Callable[[str], None],
        *,
        in_stream: Optional[TextIO] = None,
        on_buffer_change: Optional[Callable[[], None]] = None,
        on_interrupt: Optional[Callable[[], None]] = None,
    ) -> None:
        self.on_line = on_line
        self.in_stream = in_stream or sys.stdin
        self.on_buffer_change = on_buffer_change
        self.on_interrupt = on_interrupt
        self._lock = threading.Lock()
        self._buf: List[str] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._fd: Optional[int] = None
        self._old_attrs = None
        self.active = False

    def current_buffer(self) -> str:
        with self._lock:
            return "".join(self._buf)

    def __enter__(self) -> "LiveTerminalInput":
        if termios is None or tty is None:
            return self
        try:
            if not self.in_stream.isatty():
                return self
            fd = self.in_stream.fileno()
            old_attrs = termios.tcgetattr(fd)
        except Exception:
            return self

        self._fd = fd
        self._old_attrs = old_attrs
        try:
            tty.setcbreak(fd)
            new_attrs = termios.tcgetattr(fd)
            new_attrs[3] = new_attrs[3] & ~termios.ECHO
            termios.tcsetattr(fd, termios.TCSADRAIN, new_attrs)
        except Exception:
            self._fd = None
            self._old_attrs = None
            return self

        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _notify(self) -> None:
        if self.on_buffer_change is not None:
            try:
                self.on_buffer_change()
            except Exception:
                pass

    def _run(self) -> None:
        assert self._fd is not None
        decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        in_escape = False
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([self._fd], [], [], 0.1)
            except Exception:
                break
            if not ready:
                continue
            try:
                chunk = os.read(self._fd, 64)
            except OSError:
                break
            if not chunk:
                break
            for ch in decoder.decode(chunk):
                if in_escape:
                    if "@" <= ch <= "~":
                        in_escape = False
                    continue
                if ch == "\x1b":
                    in_escape = True
                    continue
                if ch == "\x03":
                    with self._lock:
                        self._buf.clear()
                    if self.on_interrupt is not None:
                        self.on_interrupt()
                    else:
                        os.kill(os.getpid(), signal.SIGINT)
                    continue
                if ch in ("\r", "\n"):
                    with self._lock:
                        line = "".join(self._buf).strip()
                        self._buf.clear()
                    self._notify()
                    if line:
                        try:
                            self.on_line(line)
                        except Exception:
                            pass
                    continue
                if ch in ("\x7f", "\x08"):
                    with self._lock:
                        if self._buf:
                            self._buf.pop()
                    self._notify()
                    continue
                if ch == "\x15":
                    with self._lock:
                        self._buf.clear()
                    self._notify()
                    continue
                if ch >= " " or ch == "\t":
                    with self._lock:
                        self._buf.append(" " if ch == "\t" else ch)
                    self._notify()

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        if self._fd is not None and self._old_attrs is not None and termios is not None:
            try:
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
            except Exception:
                pass
        self.active = False


class ThinkingSpinner:
    """Single-line terminal spinner that never wraps on narrow screens and supports live output above it."""

    def __init__(
        self,
        stream: Optional[TextIO],
        provider: str,
        message: str = "thinking...",
        *,
        input_preview_fn: Optional[Callable[[], str]] = None,
        queued_count_fn: Optional[Callable[[], int]] = None,
    ) -> None:
        self.stream = stream or sys.stdout
        self.provider = provider
        self.message = message
        self.input_preview_fn = input_preview_fn
        self.queued_count_fn = queued_count_fn
        self.enabled = supports_color(self.stream)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._write_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._start = 0.0
        self._idx = 0

    def trigger_redraw(self) -> None:
        self._wake.set()

    def set_message(self, message: str) -> None:
        if message and message != self.message:
            self.message = message
            self._wake.set()

    def write_above(self, text: str) -> None:
        with self._write_lock:
            try:
                if self.enabled:
                    self.stream.write(f"\r\033[2K{text}\n")
                else:
                    self.stream.write(f"{text}\n")
                self.stream.flush()
            except Exception:
                pass
        self._wake.set()

    def __enter__(self) -> "ThinkingSpinner":
        self._start = time.monotonic()
        if not self.enabled:
            return self
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _render_once(self) -> None:
        frame = SPINNER_FRAMES[self._idx % len(SPINNER_FRAMES)]
        elapsed = int(time.monotonic() - self._start)
        cols = shutil.get_terminal_size((80, 24)).columns
        preview = self.input_preview_fn() if self.input_preview_fn is not None else ""
        queued = self.queued_count_fn() if self.queued_count_fn is not None else 0
        rendered = format_spinner_line(
            frame,
            self.provider,
            self.message,
            elapsed,
            max_cols=max(16, cols - 2),
            color=True,
            queued=queued,
            input_preview=preview,
        )
        with self._write_lock:
            self.stream.write(f"\r\033[2K{rendered}")
            self.stream.flush()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._render_once()
            except Exception:
                break
            self._idx += 1
            self._wake.wait(0.2)
            self._wake.clear()

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.enabled:
            return
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        with self._write_lock:
            try:
                self.stream.write("\r\033[2K")
                self.stream.flush()
            except Exception:
                pass


def _shorten_exec_command(raw_cmd: str) -> str:
    cmd = raw_cmd.strip()
    m = re.match(r'^/(?:bin|usr/bin)/(?:zsh|bash|sh)\s+-[a-z]*c\s+["\'](.*?)["\']\s+in\s+\S+$', cmd)
    if m:
        cmd = m.group(1)
    else:
        cmd = re.sub(r'^/(?:bin|usr/bin)/(?:zsh|bash|sh)\s+-[a-z]*c\s+["\']?', "", cmd)
        cmd = re.sub(r"\s+in\s+/\S+$", "", cmd)
    return " ".join(cmd.split())


def summarize_exec_command(raw_cmd: str) -> str:
    """Converts raw shell invocations into short, human-readable activity labels."""
    cmd = _shorten_exec_command(raw_cmd)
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

    return f"run: {cmd}"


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
        if provider == "codex":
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
                    events.append(("tool", f"edit: {m_f.group(1).strip()}"))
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
                events.append(("status", "starting language server..."))
            elif "Sending user message" in line:
                events.append(("status", "sending prompt..."))
            elif "streamGenerateContent" in line:
                step = int(state.get("agy_turns", 0)) + 1
                state["agy_turns"] = step
                events.append(("status", f"reasoning (step {step})..."))
        elif provider == "claude":
            if re.match(r"^(Reading|Editing|Writing|Running|Searching)\b", line):
                events.append(("tool", line))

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
    budget = max(24, max_cols)
    clean = " ".join(text.split())
    if kind == "thought":
        avail = max(16, budget - 4)
        wrapped = textwrap.wrap(clean, width=avail) or [clean]
        if len(wrapped) > 4:
            wrapped = wrapped[:4]
            wrapped[-1] = wrapped[-1][: max(1, avail - 1)].rstrip() + "…"
        lines = [f"  {style('◦', BOLD, FG_CYAN, enabled=color)} {style(wrapped[0], FG_WHITE, enabled=color)}"]
        for cont in wrapped[1:]:
            lines.append(f"    {style(cont, FG_WHITE, enabled=color)}")
        return "\n".join(lines)
    avail = max(8, budget - 4)
    shown = clean if len(clean) <= avail else clean[: avail - 1].rstrip() + "…"
    return f"  {style('•', FG_GRAY, enabled=color)} {style(shown, DIM, FG_GRAY, enabled=color)}"


class LogActivityWatcher:
    """Tails a provider's live log file and prints clean activity updates above the spinner."""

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
        self._offset = 0
        self._agy_tx_offset = 0
        self._state: Dict[str, object] = {}

    def __enter__(self) -> "LogActivityWatcher":
        try:
            if self.log_path.is_file():
                self._offset = self.log_path.stat().st_size
        except OSError:
            self._offset = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _poll_once(self) -> None:
        events: List[tuple[str, str]] = []
        if self.log_path.is_file():
            try:
                size = self.log_path.stat().st_size
                if size > self._offset:
                    with self.log_path.open("rb") as fh:
                        fh.seek(self._offset)
                        raw = fh.read(min(size - self._offset, 65536))
                        self._offset += len(raw)
                    if raw:
                        events.extend(parse_live_activity(self.provider, raw.decode("utf-8", errors="ignore"), self._state))
            except OSError:
                pass

        if self.provider == "antigravity" and self._state.get("agy_conv_id"):
            app_dir = str(self._state.get("agy_app_data_dir") or (pathlib.Path.home() / ".gemini" / "antigravity-cli"))
            conv_id = str(self._state["agy_conv_id"])
            tx_path = pathlib.Path(app_dir) / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            if tx_path.is_file():
                try:
                    tx_size = tx_path.stat().st_size
                    if tx_size > self._agy_tx_offset:
                        with tx_path.open("rb") as fh:
                            fh.seek(self._agy_tx_offset)
                            tx_raw = fh.read(min(tx_size - self._agy_tx_offset, 131072))
                            self._agy_tx_offset += len(tx_raw)
                        if tx_raw:
                            events.extend(parse_antigravity_transcript_chunk(tx_raw.decode("utf-8", errors="ignore"), self._state))
                except OSError:
                    pass

        if not events:
            return
        cols = shutil.get_terminal_size((80, 24)).columns
        max_cols = max(24, cols - 2)
        for kind, text in events:
            if kind == "status":
                self.spinner.set_message(text)
            elif kind == "tool":
                if self._state.get("last_tool") != text:
                    self._state["last_tool"] = text
                    self.spinner.write_above(format_activity_line(kind, text, max_cols=max_cols, color=self.color))
                self.spinner.set_message(text)
            elif kind == "thought":
                self._state["last_tool"] = ""
                self.spinner.write_above(format_activity_line(kind, text, max_cols=max_cols, color=self.color))
                self.spinner.set_message("working...")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception:
                pass
            self._stop.wait(self.poll_interval)

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
