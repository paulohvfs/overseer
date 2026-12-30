"""Open the panel in a real browser, on a phone and on a computer, and look for what a test of the files cannot see.

    python3 tools/look.py [--pictures FOLDER] [--only WORDS]

A made-up project fills it: many stories, long names, and a story in each state. On every page and window it asks

- whether each control and each text can be reached: once it is scrolled into view, is it the thing that is really there?
- whether a text runs out of its box or out of the screen, and
- whether "Show more" and "Show less" do what they say, also after scrolling.

It prints what is wrong and ends with 1 if there is something. No agent runs, and nothing of yours is read or changed. It
needs Google Chrome or Chromium (or its path in OVERSEER_BROWSER), on macOS or Linux, and takes about a minute."""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import pathlib
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
sys.dont_write_bytecode = True

from overseer import live, panel  # noqa: E402
from overseer.comments import Comments  # noqa: E402
from overseer.organize import TURNS_DIR, Conversation, read_answer  # noqa: E402
from overseer.stories import Plan, StoryBook  # noqa: E402
from tests.helpers import ScriptedClis  # noqa: E402

BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
MAC = "Applications/{0}.app/Contents/MacOS/{0}"
SCREENS = {"phone": (400, 860), "computer": (1280, 800)}
LONG = "Fishing boats come home at dusk, one after the other, each with its lamp lit, and go around whoever stands at the end of the pier"
PATH_NAME = "assets/lighthouse/beam_reaches_the_ferry_route_from_dusk_to_sunrise.svg"

# What a page is asked. `there` is what the browser finds at a point, which is what a finger or a mouse would hit.
LOOK = r"""(() => {
  const found = new Set();
  let looked = 0;
  const root = document.querySelector('dialog[open]') || document.body;
  const short = (e) => (e.getAttribute('aria-label') || e.innerText || e.value || e.dataset.k || e.tagName).trim().replace(/\s+/g, ' ').slice(0, 60);
  const called = (e) => { const of = e.closest('[data-k], .nav, header, section, nav, dialog') || e; return `“${short(e)}” (${of.dataset?.k || of.id || of.className || of.tagName.toLowerCase()})`; };
  const shown = (e) => e.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && !e.closest('[inert], [aria-hidden="true"]');
  const strange = (e, x, y) => { const at = document.elementFromPoint(x, y); return at && !e.contains(at) && !at.contains(e) && at.closest('label') !== e.closest('label, :root') ? at : null; };
  const heard = (e) => { for (let of = e; of; of = of.parentElement) if (of.offsetWidth <= 1 && getComputedStyle(of).position === 'absolute') return true; return false; }; // only for a screen reader
  const pressed = (e) => e.closest('a, button, summary, input, select, textarea') || /fixed|sticky/.test([...(function* up() { for (let of = e; of; of = of.parentElement) yield getComputedStyle(of).position; })()].join());
  const bring = (e) => e.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  const over = (e, x, y) => [...e.getClientRects()].some((r) => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom); // and not only a link that a whole card stands for
  const inside = (x, y) => x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;

  for (const e of root.querySelectorAll('button, a[href], summary, input, select, textarea')) {
    if (!shown(e)) continue;
    looked += 1;
    bring(e);
    const box = e.getClientRects()[0];
    if (!box || box.width < 2 || box.height < 2) continue;
    if (!inside(box.x + box.width / 2, box.y + box.height / 2)) { found.add(`cannot be reached: ${called(e)}`); continue; }
    for (const [w, h] of [[.5, .5], [.5, .15], [.5, .85], [.15, .5], [.85, .5]]) {
      const x = box.x + box.width * w, y = box.y + box.height * h;
      const other = inside(x, y) && strange(e, x, y);
      if (other && (w + h === 1 || pressed(other))) { found.add(`covered: ${called(e)} by ${called(other)}`); break; }
    }
  }

  const words = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  while (words.nextNode()) {
    const node = words.currentNode, e = node.parentElement;
    if (!node.data.trim() || !shown(e) || heard(e) || e.closest('option, script, style')) continue;
    range.selectNodeContents(node);
    if (!range.getClientRects().length) continue;
    looked += 1;
    bring(e);
    const lines = [...range.getClientRects()].filter((r) => r.width > 1 && r.height > 1);
    for (const line of [lines[0], lines[lines.length - 1]]) {
      if (!line) continue;
      const y = line.y + line.height / 2;
      for (const x of [line.x + 2, line.x + line.width / 2, line.right - 2]) { // another text often covers only the end
        const other = inside(x, y) && strange(e, x, y);
        if (other && over(other, x, y)) { found.add(`covered: the text ${called(e)} by ${called(other)}`); break; }
      }
    }
    const right = Math.max(...lines.map((r) => r.right)), left = Math.min(...lines.map((r) => r.left));
    for (let of = e; of && of !== document.documentElement; of = of.parentElement) {
      const style = getComputedStyle(of), box = of.getBoundingClientRect();
      if (/auto|scroll/.test(style.overflowX)) break; // it can be scrolled to
      const walls = style.overflowX !== 'visible' || parseFloat(style.borderRightWidth) || !/^(rgba\(0, 0, 0, 0\)|transparent)$/.test(style.backgroundColor);
      if (style.display !== 'inline' && walls && box.width > 1) {
        if (right > box.right + 1 || left < box.left - 1) found.add(`runs out of its box: the text ${called(e)}`);
        break;
      }
    }
    if (right > innerWidth + 1 && !lines.every((r) => r.right > innerWidth)) found.add(`runs out of the screen: the text ${called(e)}`);
  }
  if (document.documentElement.scrollWidth > innerWidth + 1) found.add(`the page is ${document.documentElement.scrollWidth - innerWidth} pixels wider than the screen`);
  return [looked, [...found]];
})()"""


class Browser:
    """Chrome without a window. It is told what to do through two pipes, so there is no port, and nothing to install."""

    def __init__(self, program: str, folder: pathlib.Path) -> None:
        to_read, self._write = os.pipe()
        self._read, to_write = os.pipe()

        def pipes() -> None:  # the browser reads from 3 and writes to 4
            import fcntl

            ends = [fcntl.fcntl(end, fcntl.F_DUPFD, 10) for end in (to_read, to_write)]
            for end, number in zip(ends, (3, 4)):
                os.dup2(end, number)

        self._process = subprocess.Popen(
            [program, "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={folder}", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars", "--mute-audio", "--use-mock-keychain", "--password-store=basic", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=False, preexec_fn=pipes,
        )  # fmt: skip
        for end in (to_read, to_write):
            os.close(end)
        self._left, self._number, self._page = b"", 0, ""
        self.errors: List[str] = []
        page = next(t for t in self.do("Target.getTargets")["targetInfos"] if t["type"] == "page")
        self._page = self.do("Target.attachToTarget", targetId=page["targetId"], flatten=True)["sessionId"]
        for name in ("Page.enable", "Runtime.enable"):
            self.do(name)

    def do(self, method: str, **params: Any) -> Dict[str, Any]:
        number = self._send(method, params)
        while True:
            told = self._next()
            if told.get("method") == "Runtime.exceptionThrown":
                about = told["params"]["exceptionDetails"]
                self.errors.append(str(about.get("exception", {}).get("description") or about.get("text")).split("\n")[0])
            elif told.get("method") == "Page.javascriptDialogOpening":
                self._send("Page.handleJavaScriptDialog", {"accept": False})
            elif told.get("id") == number:
                if "error" in told:
                    raise RuntimeError(f"{method}: {told['error'].get('message')}")
                return told["result"]

    def _send(self, method: str, params: Dict[str, Any]) -> int:
        self._number += 1
        os.write(self._write, json.dumps({"id": self._number, "method": method, "params": params, **({"sessionId": self._page} if self._page else {})}).encode() + b"\0")
        return self._number

    def _next(self) -> Dict[str, Any]:
        while b"\0" not in self._left:
            if not select.select([self._read], [], [], 12)[0]:
                raise RuntimeError("the browser does not answer")
            more = os.read(self._read, 1 << 20)
            if not more:
                raise RuntimeError("the browser closed")
            self._left += more
        one, self._left = self._left.split(b"\0", 1)
        return json.loads(one)

    def js(self, code: str) -> Any:
        told = self.do("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in told:
            raise RuntimeError(told["exceptionDetails"].get("exception", {}).get("description") or "the page could not do that")
        return told["result"].get("value")

    def until(self, code: str, seconds: float = 8.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.js(f"Boolean({code})"):
                return True
            time.sleep(0.05)
        return False

    def press(self, one: str) -> bool:
        """What a finger or a mouse does: it hits what is at that point, and not always the control that was meant."""
        at = self.js(f"(() => {{ const e = {one}; if (!e) return null; e.scrollIntoView({{ block: 'center', inline: 'center', behavior: 'instant' }}); const b = e.getClientRects()[0]; return b && [b.x + b.width / 2, b.y + b.height / 2]; }})()")
        if not at:
            return False
        for kind in ("mousePressed", "mouseReleased"):
            self.do("Input.dispatchMouseEvent", type=kind, x=at[0], y=at[1], button="left", clickCount=1)
        return True

    def picture(self, path: pathlib.Path) -> None:
        path.write_bytes(base64.b64decode(self.do("Page.captureScreenshot", format="png")["data"]))

    def close(self) -> None:
        with contextlib.suppress(OSError, RuntimeError):
            self.do("Browser.close")
        try:
            self._process.wait(5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        for end in (self._read, self._write):
            os.close(end)


def browser_here() -> str:
    named = os.environ.get("OVERSEER_BROWSER")
    places = [str(base / MAC.format(name)) for base in (pathlib.Path("/"), pathlib.Path.home()) for name in ("Google Chrome", "Chromium")]
    return named or next((p for p in places if os.access(p, os.X_OK)), "") or next(filter(None, map(shutil.which, BROWSERS)), "")


def fill(repo: pathlib.Path) -> Dict[str, int]:
    """A plan with more of everything than fits, and a story in each state. Returns the ones whose window is looked at."""
    book, now = StoryBook(repo), time.time()
    book.choose(way="stories", deliver="pr", merge="overseer")

    def pull(number: int) -> Dict[str, Any]:
        return {"number": number, "url": f"https://github.com/ana/lantern-bay/pull/{number}"}

    def story(title: str, **what: Any) -> Dict[str, Any]:
        about = f"## Context\n\nThe pier is dark at night. `{PATH_NAME}` has the beam.\n\n## What to do\n\n- Light it at dusk\n- Put it out at sunrise"
        return {"title": title, "about": about, "done_when": "It is lit at dusk\nIt is out by day", "after": [], "asks": "", "options": [], "recommended": 0, **what}

    epics = [{"title": title, "about": "Each of them has its own light.", "done": False} for title in ("The bay at night", "The winter fair, with stands from the beach to the end of the pier", *(f"Part {n} of the bay" for n in range(1, 12)))]
    done = [story(LONG if n % 9 == 0 else f"Lamp {n + 1} along the pier") for n in range(60)]
    waits = [story(f"Window {n + 1} lights up", after=[0]) for n in range(12)]
    asks = story("White or amber beam?", asks="White or amber beam?", options=[{"text": "White, like the lamps of the pier"}, {"text": "Amber, like the windows of the houses on the far shore"}], recommended=2)
    book.planned(Plan({"title": "The bay at night"}, epics, [*[story(f"House {n + 1}, {LONG[:50].lower()}") for n in range(10)], *waits, asks, *done], False, False, ""), by="claude", source="PLAN.md", approved=True)
    all_of = book.read()["stories"]
    by_title = {s["title"]: s["id"] for s in all_of}
    for n, one in enumerate(all_of[-len(done):]):
        book.update(one["id"], status="done", ended=now - 600 * (len(done) - n), pr=pull(100 + n), sha="a1b2c3d4e5", built_by=["claude"], reviewed_by=["codex"])
    built, ready, begun = (s["id"] for s in all_of[:3])
    book.update(built, status="doing", began=now - 900, stage="ci", branch="overseer/house-1", pr=pull(200), built_by=["codex"])
    book.update(begun, status="doing", began=now - 300, stage="build", branch="overseer/house-3")
    book.update(ready, status="ready", branch="overseer/house-2", pr=pull(201), why="GitHub asks for a second approval", built_by=["codex"], reviewed_by=["claude"])
    book.comment(ready, f"The lamp in `{PATH_NAME}` is too bright. " * 3)
    said = Comments(book, ready)
    said.reviewed("codex", f"OVERSEER_FINDING: The lamp in `{PATH_NAME}` is dark.\nOVERSEER_FINDING: The rope of the bell is torn.", approved=False)
    said.resolved("claude", "OVERSEER_FIXED: 1 | It is lit at dusk.\nOVERSEER_LEFT: 2 | It was torn before.")
    said.looked("antigravity", "The rope was torn before this story, and each fix of the lamp moved it.", choice="take_out", how=f"- Leave the rope\n- Light the lamp in `{PATH_NAME}`", later=[LONG])
    book.add_ideas([(f"Let the gulls sleep, {n}", "They cry all night, because nothing stops the sound.", built if n % 2 else 0) for n in range(9)], "claude", "Claude noticed it")
    idea = next(s["id"] for s in book.read()["stories"] if s["status"] == "idea")
    talk(repo, book, by_title["Window 1 lights up"], idea)
    return {"done": all_of[-1]["id"], "asks": by_title[asks["title"]], "built": built, "ready": ready, "waits": by_title["Window 1 lights up"], "idea": idea}


def talk(repo: pathlib.Path, book: StoryBook, change: int, idea: int) -> None:
    """What the user said to Overseer: one thing is in the plan, one proposal waits, and somebody answers the last one now."""
    said = Conversation(repo)

    def proposes(words: str, answer: str, **what: Any) -> str:
        said.say(words)
        block = json.dumps({"looked": f"Looked at the guide, the plan and `{PATH_NAME}`", "title": "The harbor in the rain", "epic": "#1", "place": "next", **what})
        return said.answered(said.take(), read_answer(f"{answer}\n\n```json\n{block}\n```", book.read()), agent="claude", took=134.0)

    def new(title: str, **what: Any) -> Dict[str, Any]:
        return {"what": "new", "title": title, "short": "Nobody leaves the pier because of the rain.", "about": f"## Context\n\nThe pier is empty. `{PATH_NAME}`", "done_when": ["They are open in the rain", "They are closed when it ends"], **what}

    asks = {"asks": "Does the ferry sail in the rain?", "options": ["Yes, with its lamp lit", "No, it stays at the pier until the rain is over and everybody is back"], "recommended": 1}
    said.add(proposes("The bell is too loud at night.", "It rings at each full hour, also at three.", items=[new("The bell is soft after ten", **asks)]), {0: 1})
    proposes("The harbor looks empty when it rains. Take a look and see what is missing.", f"The lamps go dark in the rain and everybody goes home, so nothing moves any more.\n\n- “The bay at night” has the fog already\n- `{PATH_NAME}` is not used in the rain", items=[
        new("People open umbrellas"), new(LONG, **asks), {"what": "from_backlog", "story": idea, "short": "Claude left it there as an idea.", "done_when": ["They sleep"]}, {"what": "changed", "story": change, "short": "New in it: they stay lit in the rain.", "done_when": ["They are lit in the rain"]},
    ])  # fmt: skip
    said.say(f"And what about {PATH_NAME}? " + LONG)
    said.take()
    said.say("The gulls too.")
    log = repo / ".overseer" / "runs" / TURNS_DIR / "turn-3-claude-out.md.log"
    log.parent.mkdir(parents=True)
    began = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 40))
    steps = [("Reading the guide", {"tool": "Read", "path": PATH_NAME}), (f"Looking for {LONG[:60]}", {"tool": "Grep", "query": "gull"})]
    log.write_text("".join(f"▸ {words}\n· {json.dumps({'id': str(n), 'at': began, **step})}\n" for n, (words, step) in enumerate(steps)), encoding="utf-8")
    said.tell(agent="claude", log=f"{TURNS_DIR}/{log.name}", began=time.time() - 40)


# One computer answers, with what this one has, and the other one is off
SSH = """#!/bin/sh
case "$*" in *workshop*) echo "ssh: connect to host workshop port 22: Operation timed out" >&2; exit 255;; *) exec sh -s;; esac
"""


@contextlib.contextmanager
def example() -> Iterator[Tuple[str, str, Dict[str, int]]]:
    """The panel of the made-up project, while its run is at work: its address, the name of the project in it, and its stories."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder).resolve()
        clis = ScriptedClis(root)
        (clis.repo / "overseer.json").write_text(json.dumps({"project_name": "Lantern Bay", "verify_command": "true"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state"), "HOME": str(clis.home), "PATH": f"{clis.bin}{os.pathsep}/usr/bin{os.pathsep}/bin", "GIT_CONFIG_NOSYSTEM": "1"}):
            stories, overseer, real = fill(clis.repo), clis.overseer(), panel.owner_is_running
            with mock.patch.object(panel, "owner_is_running", lambda owner: owner.get("pid") == os.getpid() or real(owner)), overseer.store.acquire_lock():
                now = time.time()
                told = {"pid": os.getpid(), "comments": True, "phase": "turn", "provider": "claude", "role": "implement", "detail": "sonnet/high", "since": now - 200, "began": now - 4000, "always": True, "story": stories["built"], "goal": LONG}
                (clis.repo / ".overseer" / live.LIVE_NAME).write_text(json.dumps(told), encoding="utf-8")
                others = [{"name": "PC", "address": "ada@pc", "shell": "sh", "hours": "08:00-20:00"}, {"name": "Workshop", "address": "workshop", "shell": "sh"}]
                (root / "state" / "overseer" / "computers.json").write_text(json.dumps(others), encoding="utf-8")
                (clis.bin / "ssh").write_text(SSH, encoding="utf-8")
                (clis.bin / "ssh").chmod(0o755)
                overseer.store.set_cooldown("antigravity", now + 26 * 86400)  # a long name, next to a day that is far off
                server, url = panel.open_server([clis.repo], port=0)
                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
                try:
                    yield url, live.project_id(clis.repo), stories
                finally:
                    server.shutdown()
                    server.server_close()
                    for project in server.panel.projects():
                        project.close()


# The pages, and what is pressed on each to open a window
def places(stories: Dict[str, int]) -> List[Tuple[str, str, List[str]]]:
    return [
        ("overview", "", ["run-settings", "projects"]),
        ("plan", "stories", [f"story-{n}" for n in stories.values()]),
        ("epics", "stories/epics", []),
        ("an epic", "stories/epic/1", ["epic-edit", "story-add"]),
        ("what Overseer is told", "stories/talk", ["by-hand", "item-0"]),
        ("agents", "agents", []),
        ("Claude", "claude", []),
        ("its commands", "claude/commands", []),
        ("its roles", "claude/roles", []),
        ("its skills", "claude/skills", []),
        ("its instructions", "claude/instructions", []),
        ("connections", "connections", ["service-add"]),
        ("settings", "settings", ["computer-add", "look"]),
        ("activity", "activity", []),
    ]


class Look:
    def __init__(self, browser: Browser, screen: str, pictures: Optional[pathlib.Path]) -> None:
        self.browser, self.screen, self.pictures = browser, screen, pictures
        self.found: Dict[str, List[str]] = {}
        self.at: List[str] = []
        self.opened: Set[str] = set()
        self.looked = self.places = 0

    def say(self, what: str, where: str) -> None:
        self.found.setdefault(what, []).append(f"{where} ({self.screen})")

    def ask(self, where: str) -> None:
        looked, found = self.browser.js(LOOK)
        self.looked, self.places = self.looked + looked, self.places + 1
        for what in found:
            self.say(what, where)
        while self.browser.errors:
            self.say(f"an error in the page: {self.browser.errors.pop()}", where)
        if self.pictures:
            self.browser.js("scrollTo(0, 0)")
            self.browser.picture(self.pictures / f"{self.screen}-{re.sub('[^A-Za-z0-9]+', '-', where)}.png")

    def page(self, name: str, address: str, windows: List[str]) -> None:
        browser = self.browser
        page = address.split("/")[:3]  # the tabs of an agent, and what a plan shows, change only a part of it
        browser.js(f"document.querySelector('dialog[open]')?.close(); document.querySelectorAll('#view > *').forEach((e) => e.setAttribute('data-before', '')); location.hash = {json.dumps(address)}; scrollTo(0, 0)")
        if page != self.at and not browser.until("document.querySelector('#rail .nav [aria-current=page]') && document.querySelector('#view > :not([data-before])')"):
            self.say("the page does not open", name)
            return
        self.at = page
        time.sleep(0.8)  # what it asks for once it is there
        self.ask(name)
        self.more_and_less(name)
        for key in windows:
            if browser.press(f"[...document.querySelectorAll('[data-k={json.dumps(key)}]')].find((e) => e.checkVisibility())"):
                if browser.until("document.querySelector('dialog[open]')", 2):
                    self.opened.add(f"{name}, {key}")
                    time.sleep(0.2)
                    self.ask(f"{name}, {key}")
                    self.more_and_less(f"{name}, {key}")
                else:
                    self.say(f"pressing “{key}” opens nothing", name)
                browser.js("document.querySelector('dialog[open]')?.close()")
                time.sleep(0.1)

    def more_and_less(self, where: str) -> None:
        """Each of them is pressed twice, at the place where it is after everything was scrolled through."""
        browser = self.browser
        inside = "(document.querySelector('dialog[open]') || document.getElementById('view'))"
        keys = browser.js(f"[...{inside}.querySelectorAll('.more-of, details.fold > summary')].filter((e) => e.checkVisibility()).map((e) => e.dataset.k)")
        for key in keys:
            one = f"{inside}.querySelector('[data-k={json.dumps(key)}]')"
            is_open = f"((e) => e && (e.tagName === 'SUMMARY' ? e.parentElement.open : e.getAttribute('aria-expanded') === 'true'))({one})"
            browser.press(one)
            if not browser.until(is_open, 1.5):
                self.say(f"pressing “Show more” ({key}) does nothing", where)
                continue
            time.sleep(0.1)
            self.ask(f"{where}, all of {key}")
            browser.press(one)
            if not browser.until(f"!{is_open}", 1.5):
                self.say(f"pressing “Show less” ({key}) does nothing", where)
            elif not browser.until(f"((b) => b && b.bottom > 0 && b.top < innerHeight)({one}?.getBoundingClientRect())", 1.5):
                self.say(f"after “Show less” ({key}) the list is out of sight", where)


HEADING = "document.querySelector('#view h1')?.textContent || document.querySelector('#view')?.textContent.trim()"
NO_NETWORK = "const real = window.fetch.bind(window); window.network = false; window.fetch = (what, how) => (window.network || !String(what).startsWith('/api/') ? real(what, how) : Promise.reject(new TypeError('Failed to fetch')));"


def wakes_up(browser: Browser) -> List[str]:
    """What is wrong with the page while a device that woke up has no network yet. The clock of the page is moved, so that nobody
    waits as long as somebody who looks at it."""

    def after(seconds: int, network: bool) -> str:
        browser.js(f"window.network = {str(network).lower()}; Date.now = ((was) => () => was() + {seconds * 1000})(Date.now); 1")
        time.sleep(2)  # it asks every second and a half
        return str(browser.js(HEADING))

    def looks(yes: bool) -> None:
        browser.js(f"Object.defineProperty(document, 'hidden', {{ configurable: true, get: () => {str(not yes).lower()} }}); document.dispatchEvent(new Event('visibilitychange')); 1")

    found = []
    there = str(browser.js(HEADING))
    browser.js(f"{NO_NETWORK} 1")
    if after(0, False) != there:
        found.append("without network for a moment, the page is gone at once")
    if after(9, False) != "The panel doesn’t answer":
        found.append("nothing says that the panel does not answer")
    if after(0, True) != there:
        found.append("the page does not come back with the network")
    looks(False)
    after(0, False)
    after(60, False)
    browser.js("new Promise((done) => setTimeout(done, 8000))")  # in the background it asks every nine seconds
    looks(True)
    if after(0, False) != there:
        found.append("who comes back to the page does not find it as it was")
    kept = browser.do("Page.addScriptToEvaluateOnNewDocument", source=NO_NETWORK)["identifier"]
    browser.do("Page.reload")
    time.sleep(1)
    if after(0, False) != "Connecting to your computer":
        found.append("a page that opens without network does not say that it connects")
    if after(0, True) != there:
        found.append("a page that opened without network does not go on with it")
    browser.do("Page.removeScriptToEvaluateOnNewDocument", identifier=kept)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--pictures", type=pathlib.Path, help="keep a picture of each page and window in this folder")
    parser.add_argument("--only", default="", help="only the pages with these words in their name, such as `plan`")
    chosen = parser.parse_args()
    program = browser_here()
    if not program:
        print("There is no Google Chrome or Chromium here. OVERSEER_BROWSER can say where one is.", file=sys.stderr)
        return 2
    if chosen.pictures:
        chosen.pictures.mkdir(parents=True, exist_ok=True)
    began, found, opened = time.monotonic(), {}, set()  # type: Tuple[float, Dict[str, List[str]], Set[str]]
    looked = seen = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        browser = Browser(program, pathlib.Path(folder))
        try:
            with example() as (url, project, stories):
                browser.do("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark"}, {"name": "prefers-reduced-motion", "value": "reduce"}])
                browser.do("Page.navigate", url=f"{url}&project={project}")
                for screen, (width, height) in SCREENS.items():
                    phone = screen == "phone"
                    browser.do("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=phone)
                    browser.do("Emulation.setTouchEmulationEnabled", enabled=phone, maxTouchPoints=5 if phone else 1)
                    browser.do("Page.reload")
                    if not browser.until("document.querySelector('#rail .nav')"):
                        raise RuntimeError("the panel does not open")
                    browser.js("location.hash = '#/'")  # so that the first page is drawn anew too
                    browser.until("!document.querySelector('#rail .nav')")
                    look = Look(browser, screen, chosen.pictures)
                    for name, page, windows in places(stories):
                        if chosen.only in name:
                            look.page(name, f"#/{project}/{page}".rstrip("/"), windows)
                    for what, where in look.found.items():
                        found.setdefault(what, []).extend(where)
                    looked, seen, opened = looked + look.looked, seen + look.places, opened | look.opened
                if chosen.only in "overview":
                    browser.js("document.querySelector('dialog[open]')?.close(); location.hash = '#/" + project + "'")
                    browser.until("document.querySelector('#view h1')")
                    time.sleep(1)
                    found.update({what: ["overview"] for what in wakes_up(browser)})
                for name, _, windows in places(stories):
                    for key in windows:
                        if chosen.only in name and f"{name}, {key}" not in opened:  # some are there on one of the screens only
                            found[f"“{key}” is not there to be pressed"] = [name]
        finally:
            browser.close()
    for what, where in sorted(found.items()):
        print(f"- {what}\n    {', '.join(where[:3])}{f' and {len(where) - 3} more' if len(where) > 3 else ''}")
    print(f"{len(found) or 'Nothing'} {'things are' if len(found) > 1 else 'is'} wrong. {looked} controls and texts on {seen} pages and windows, {time.monotonic() - began:.0f} seconds")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
