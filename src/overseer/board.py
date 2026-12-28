"""What the terminal shows besides the work itself: the agents with their quotas, what was done while the user was away,
the decisions that wait, and how a run ended."""

from __future__ import annotations

import dataclasses
import shutil
from typing import Any, Dict, Iterable, List, Mapping, Optional

from .pace import even_use, pace
from .quotas import FIVE_HOUR_MINUTES, MONTHLY_MINUTES, WEEKLY_MINUTES, ProviderQuota, WindowQuota, window_tag
from .ui import (
    APP_SLUG, BOLD, DIM, FG_CYAN, FG_GRAY, FG_GREEN, FG_RED, FG_WHITE, FG_YELLOW, fit, fold, in_gray, pad, plain_line, provider_badge, provider_color, style, visible_len,
)
from .words import clock, listed, name_of, plural, span, when

WIDE_COLUMNS = 90
NEAR_PCT = 2.0  # that close to even use is on pace
_STATES = {"login_failed": "logged out", "unpaid": "retired", "unavailable": "not available", "left_out": "left out", "limit_reached": "resting", "cooldown": "resting"}


@dataclasses.dataclass(frozen=True)
class Standing:
    """What there is to tell of the agents besides their quotas."""

    builds: str = ""  # who builds next
    reviews: str = ""
    working: Mapping[str, str] = dataclasses.field(default_factory=dict)  # agent -> "building" or "reviewing"
    held: Mapping[str, float] = dataclasses.field(default_factory=dict)  # those with room only for reviews, and until when
    resets: Mapping[str, Dict[str, Any]] = dataclasses.field(default_factory=dict)  # as `resets.in_words` tells them


def _state(q: ProviderQuota, at: Standing, *, color: bool) -> str:
    if q.provider in at.working:
        return style(at.working[q.provider], provider_color(q.provider), enabled=color)
    if not q.eligible:
        return style(_STATES.get(q.status, q.status), FG_YELLOW if q.status != "unpaid" else FG_GRAY, enabled=color)
    if q.provider in at.held:
        return style("only reviews", FG_YELLOW, enabled=color)
    return style("builds next" if q.provider == at.builds else "reviews next" if q.provider == at.reviews else "ready", FG_GRAY, enabled=color)


def _bar(q: ProviderQuota, used: float, even: Optional[float], limit: float, width: int, *, color: bool) -> str:
    """The use, the limit, and a mark where even use would be by now."""
    def at(pct: float) -> int:
        return min(width - 1, max(0, int(pct / 100 * width)))

    full = round(min(100.0, max(0.0, used)) / 100 * width)
    cells = [style("━", provider_color(q.provider), enabled=color) if n < full else style("─", DIM, FG_GRAY, enabled=color) for n in range(width)]
    if at(limit) >= full:
        cells[at(limit)] = style("╷", FG_GRAY, enabled=color)
    if even is not None:
        cells[at(even)] = style("┃", BOLD, FG_RED if used - even > NEAR_PCT else FG_GREEN, enabled=color)
    return "".join(cells)


def _gap(used: float, even: Optional[float], *, color: bool) -> str:
    if even is None:
        return ""
    gap = round(used - even)
    if abs(gap) <= NEAR_PCT:
        return style("on pace", FG_GREEN, enabled=color)
    return style(f"{gap}% in deficit", FG_RED, enabled=color) if gap > 0 else style(f"{-gap}% in reserve", FG_GREEN, enabled=color)


def _window_rows(q: ProviderQuota, now: float, width: int, *, gaps: bool = True, tails: bool, color: bool) -> List[str]:
    rows = []
    windows = (("five_hour", "5h", FIVE_HOUR_MINUTES, q.five_hour, q.five_hour_limit_pct), ("weekly", "wk", WEEKLY_MINUTES, q.weekly, q.weekly_limit_pct), ("monthly", "mo", MONTHLY_MINUTES, q.monthly, q.weekly_limit_pct))
    for name, label, minutes, window, limit in windows:
        if window is None:
            continue
        length = (window.window_minutes or minutes) * 60.0
        even = even_use(window.resets_at, length, limit, now=now) if window.used_pct < limit else None
        tag = style(pad(window_tag(window, label), 2), FG_GRAY, enabled=color)
        row = f"{tag} {_bar(q, window.used_pct, even, limit, width, color=color)} {window.used_pct:3.0f}%  {_gap(window.used_pct, even, color=color) if gaps else ''}"
        rows.append(f"{pad(row, width + 27)}{_tail(q, name, window, length, limit, now, color=color)}".rstrip() if tails else row.rstrip())
    return rows


def _tail(q: ProviderQuota, name: str, window: WindowQuota, length: float, limit: float, now: float, *, color: bool) -> str:
    """When something changes: the limit is reached, or the window begins again."""
    if window.resets_at <= now:
        return style(f"renewed {clock(window.resets_at, now)}", FG_GRAY, enabled=color)
    if window.used_pct >= limit:
        return style(f"back {when(window.resets_at, now, brief=True)}", FG_YELLOW, enabled=color)
    found = pace(q.measured_as, name, window.used_pct, window.resets_at, length, limit, now=now)
    if found and found.limit_at:
        return style(f"{limit:.0f}% {when(round(found.limit_at / 300) * 300, now, brief=True, about=True)}", FG_YELLOW, enabled=color)
    return style(f"resets {clock(window.resets_at, now, brief=True)}", FG_GRAY, enabled=color)


def _share(value: float) -> str:
    return "less than 1%" if value < 1 else f"{value:.0f}%"


def _usual(q: ProviderQuota) -> str:
    """What its turns take on average, of the window that shows it best."""
    for name, of in (("five_hour", "the 5 hours"), ("weekly", "the week")):
        taken = {job: value for job in ("build", "review") if job in q.costs and (value := getattr(q.costs[job], name))}
        if taken:
            said = [f"a {job} usually takes {_share(value)}{f' of {of}' if n == 0 else ''}" if n == 0 else f"a {job} {_share(value)}" for n, (job, value) in enumerate(taken.items())]
            return f"{', and '.join(said)}.".capitalize()
    return ""


def _more(q: ProviderQuota, at: Standing, now: float, *, wide: bool, detail: bool, shell: bool, color: bool) -> List[str]:
    """What the bars do not tell."""
    soft = in_gray(color)
    said = []
    back = q.back_at(now)
    if not q.eligible and q.status not in ("limit_reached", "cooldown"):
        said.append(soft(f"{plain_line(q.reason)[:1].upper()}{plain_line(q.reason)[1:]}"))
    elif back and not any(w and abs(w.resets_at - back) < 60 for w in (q.five_hour, q.weekly, q.monthly)):
        said.append(style(f"Back {when(back, now)}", FG_YELLOW, enabled=color))
    elif q.free:
        said.append(soft("Its model is free, so it has no limit of 5 hours or week"))
    elif q.charged:
        said.append(soft(f"Its plan is used up. It is tried again {when(q.charged_until, now)}, and its free models go on" if q.charged_until else "It does not tell what its plan has left. Once that is used up, the others take over"))
    elif q.status == "no_data" and not (q.five_hour or q.weekly):
        said.append(soft(f"Its usage is not known{f': {plain_line(q.reason)}' if detail and q.reason else ''}"))
    if detail:
        usual = _usual(q) if q.eligible or q.status == "limit_reached" else ""
        again = f"Until {clock(at.held[q.provider], now)} it only reviews." if q.provider in at.held else ""
        if usual or again:
            said.append(soft(" ".join(filter(None, (usual, again)))))
        if q.stale:
            said.append(soft("Last read a while ago. The next turn reads it again."))
    free = at.resets.get(q.provider)
    if free and free["count"]:
        ends = f", {'expires' if free['count'] == 1 else 'the first expires'} {clock(free['ends'][0], now)}" if free["ends"] else ""
        command = f"{APP_SLUG} reset {q.provider}" if shell else f"/reset {q.provider}"
        chip = f"{style('↻ ' + plural(free['count'], 'free reset'), BOLD, FG_CYAN, enabled=color)}{style(ends, FG_WHITE, enabled=color)}"
        use = soft(f"{command} uses it now" if detail else command)
        said += [f"{chip}   {use}"] if wide else [chip, use]
        if detail and free["ends"]:
            said.append(soft("If you forget it, Overseer uses it in its last half hour." if free["auto"] else "If you forget it, it expires."))
    if detail and free and free["used_at"]:
        said.append(soft(f"{'You' if free['by_user'] else 'Overseer'} used a free reset, {clock(free['used_at'], now)}"))
    return said


def agent_rows(quotas: Mapping[str, ProviderQuota], at: Standing, *, now: float, cols: int, detail: bool = False, shell: bool = False, color: bool = True) -> List[str]:
    """Two bars for each agent. `detail` adds what a turn takes and what can be done about it."""
    rows: List[str] = []
    wide = cols >= WIDE_COLUMNS
    for q in quotas.values():
        badge, state = provider_badge(q.provider, color=color), _state(q, at, color=color)
        more = [line for text in _more(q, at, now, wide=wide, detail=detail, shell=shell, color=color) for line in fold(text, max(16, cols - 6))]
        if wide:
            left = [badge, f"  {state}"]
            bars = _window_rows(q, now, 20, tails=True, color=color) or [""]
            bars += [""] * (len(left) - len(bars))
            shown = [f"{pad(name, 17)}{bar}".rstrip() for name, bar in zip(left, bars)]
        else:
            shown = [f"{pad(badge, 16)}{state}", *(f"  {bar}" for bar in _window_rows(q, now, 12, gaps=cols >= 42, tails=False, color=color))]
        rows += [f"  {line}" for line in (*shown, *(f"  {line}" for line in more))]
        if wide:
            rows.append("")
    return [fit(row, cols) for row in (rows[:-1] if wide and rows else rows)]


def render_header(
    quotas: Mapping[str, ProviderQuota], at: Standing = Standing(), *, project_name: str, branch: str = "", now: float, color: bool = True, cols: Optional[int] = None,
) -> str:
    """The project and its agents, for the top of a session."""
    width = cols if cols is not None else shutil.get_terminal_size((100, 30)).columns
    title = f"  {style('◉', BOLD, FG_CYAN, enabled=color)} {style(name_of(APP_SLUG), BOLD, FG_WHITE, enabled=color)}   {style(plain_line(project_name), FG_WHITE, enabled=color)}"
    where = style(f" · {plain_line(branch)}", FG_GRAY, enabled=color) if branch else ""
    return "\n".join([fit(f"{title}{where}", width), "", *agent_rows(quotas, at, now=now, cols=width, color=color)])


# --- What was done, and what waits for the user -----------------------------------------------------------------------

RECENT = 15  # of what was done, unless the user asks for all


def _amounts(done: Mapping[str, Any]) -> str:
    counts = ((len(done["commits"]), "commit", ""), (done["approved"], "approval", ""), (done["rejected"], "sent back", "sent back"))
    return ", ".join(plural(n, one, many) for n, one, many in counts if n)


def away_row(done: Mapping[str, Any], *, now: float, cols: int, color: bool = True) -> List[str]:
    """One line for somebody who comes back, or none when nothing was done."""
    said = _amounts(done)
    if not said:
        return []
    since = style(f"since {clock(done['at'], now)}", FG_GRAY, enabled=color)
    return fold(f"  {style('While you were away', BOLD, FG_WHITE, enabled=color)}  {since}  {style(said, FG_WHITE, enabled=color)}   {style('/recap', FG_GRAY, enabled=color)}", cols - 1)


def recap_rows(done: Mapping[str, Any], *, now: float, cols: int, every: bool = False, color: bool = True) -> List[str]:
    """What was done, in the words of the agents: the last of it is next to the prompt. What led to no commit is left out
    when something did, unless the user asks for all."""
    made = [w for w in done["work"] if w["commits"]]
    told = done["work"] if every or not made else made
    shown = list(reversed(told if every else told[:RECENT]))
    took = f"since {clock(done['at'], now)}" + (f", {span(done['seconds'])} of work by {listed([name_of(n) for n in done['agents']])}" if done["seconds"] >= 60 else "")
    top = [f"  {style('What was done', BOLD, FG_WHITE, enabled=color)}   {style(took, FG_GRAY, enabled=color)}"]
    if _amounts(done):
        top.append(f"  {style(_amounts(done), FG_WHITE, enabled=color)}")
    left = len(done["work"]) - len(shown)
    if left:
        others = plural(left, "other turn")
        top.append(f"  {style(f'{others} on the way there: /recap all', FG_GRAY, enabled=color)}")
    rows = [row for line in top for row in fold(line, cols - 1)]
    for work in shown:
        at = clock(work["at"], now)
        said = plain_line(work["said"] or ", ".join(work["commits"]))
        who = name_of(work["agent"])
        more = " · ".join([who, *work["commits"]]) if work["commits"] else f"{who} sent the work back" if work["rejected"] else f"{who}, without a commit"
        under = " " * (len(at) + 4)
        rows += ["", *fold(f"  {style(at, FG_GRAY, enabled=color)}  {style(said, FG_WHITE, enabled=color)}", cols - 1, hang=len(at) + 2)]
        if work["said"]:
            rows += fold(f"{under}{style(plain_line(more), FG_GRAY, enabled=color)}", cols - 1)
    return rows


def waiting_row(opened: List[Mapping[str, Any]], *, cols: int, shell: bool = False, color: bool = True) -> List[str]:
    """That decisions wait, with the first of them. They are as `decisions.in_words` tells them."""
    if not opened:
        return []
    count = style(f"! {plural(len(opened), 'decision waits', 'decisions wait')} for you", BOLD, FG_YELLOW, enabled=color)
    command = f"{APP_SLUG} decisions" if shell else "/decisions"
    return fold(f"  {count}   {style(plain_line(opened[0]['title']), FG_WHITE, enabled=color)}   {style(command, FG_GRAY, enabled=color)}", cols - 1, hang=2)


def decision_rows(opened: Iterable[Mapping[str, Any]], *, cols: int, shell: bool = False, color: bool = True) -> List[str]:
    """Each decision with its options, and the line that answers it."""
    rows: List[str] = []
    for item in opened:
        name = plain_line(item["id"])
        rows += [*([""] if rows else []), *fold(f"  {style('!', BOLD, FG_YELLOW, enabled=color)} {style(plain_line(item['title']), BOLD, FG_WHITE, enabled=color)}", cols - 1, hang=2)]
        for text in filter(None, (item["context"], item["why"])):
            rows += fold(f"    {style(plain_line(text), FG_GRAY, enabled=color)}", cols - 1)
        for option in item["options"]:
            word = plain_line(option["id"])
            parts = [style(word, BOLD, FG_CYAN, enabled=color), plain_line(option["text"]), style("recommended", FG_GREEN, enabled=color) if option["id"] == item["recommended"] else ""]
            rows += fold(f"    {'  '.join(filter(None, parts))}", cols - 1, hang=visible_len(word) + 2)
        first = item["recommended"] or (item["options"][0]["id"] if item["options"] else "<your answer>")
        command = f"{APP_SLUG} answer" if shell else "/answer"
        rows += fold(f"    {style(f'{command} {name} {plain_line(first)}', FG_GRAY, enabled=color)}", cols - 1)
    return rows


def ended_rows(did: Mapping[str, Mapping[str, int]], *, steps: int, commits: int, waiting: int, gated: bool, pushed: bool, cols: int, color: bool = True) -> List[str]:
    """What a run amounts to. `waiting` is how many commits have no approval, and `pushed` whether all are published."""
    said = f"{plural(steps, 'step')}, {plural(commits, 'commit') if commits else 'no commit'}" if steps or commits else "Nothing was built"
    if waiting:
        said += f", {waiting} not approved yet"
    elif commits:
        good = " and ".join(word for word, so in (("approved", gated), ("pushed", pushed)) if so)
        said += f", {'all ' if commits > 1 else ''}{good}" if good else ""
    jobs = [f"{name_of(who)} {listed(['planned' if job == 'planned' else f'{job} {n}' for job, n in counts.items() if n])}" for who, counts in did.items()]
    return [row for text, tone in ((f"{said}.", FG_WHITE), (" · ".join(jobs), FG_GRAY)) if text for row in fold(f"  {style(text, tone, enabled=color)}", cols - 1)]
