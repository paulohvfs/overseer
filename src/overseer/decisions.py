"""Optional local Pending Decisions store and lightweight localhost HTTP UI."""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import hmac
import http.server
import json
import os
import pathlib
import re
import secrets
import socket
import socketserver
import threading
import time
import urllib.parse
from typing import Any, Callable, Collection, Dict, Iterator, List, Optional, Set, Tuple

from .state import atomic_write_bytes, atomic_write_json, encodable, git_dir, make_state_dir, read_json_or_set_aside

try:
    import fcntl
except ImportError:  # Windows
    import msvcrt

    def _try_lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4789
PORT_ATTEMPTS = 20

# Recording an answer takes milliseconds: a process that holds the lock for this long is stuck.
LOCK_WAIT_SECONDS = 10.0
_ANSWERS_LOCK = threading.Lock()

BUILTIN_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Overseer · Pending Decisions</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0d1117; color: #e6edf3; max-width: 760px; margin: 0 auto; padding: 24px 16px; }
  h1 { font-size: 1.4rem; margin: 0 0 6px; color: #38bdf8; }
  .sub { color: #8b949e; margin-bottom: 24px; font-size: 0.9rem; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 16px; margin-bottom: 16px; }
  .title { font-weight: 600; font-size: 1.05rem; margin-bottom: 6px; }
  .ctx { color: #8b949e; font-size: 0.92rem; margin-bottom: 12px; }
  .opt { display: block; width: 100%; text-align: left; background: #0d1117; color: #e6edf3; border: 1px solid #30363d; border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; cursor: pointer; }
  .opt:hover { border-color: #38bdf8; }
  .free { display: block; box-sizing: border-box; width: 100%; min-height: 72px; font: inherit; background: #0d1117; color: #e6edf3; border: 1px solid #30363d; border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
  .opt.chosen, .free.chosen { border-color: #4ade80; background: #0f2419; }
  .msg { color: #fbbf24; margin-bottom: 16px; }
  .empty { color: #4ade80; background: #0f2419; border: 1px solid #238636; padding: 16px; border-radius: 10px; }
</style>
</head>
<body>
  <h1>◈ Overseer · Pending Decisions</h1>
  <div class="sub">Updated __DATE__ · Localhost only</div>
  <div id="msg" class="msg" role="alert"></div>
  <div id="root"></div>
<script>
const ITEMS = __DATA__;
// What is being written and was not saved yet: the page is drawn again after every answer.
const drafts = new Map();
// Decision items are written by agents: build the page from text nodes only, never from markup.
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = String(text);
  return node;
}
async function render() {
  const res = await fetch('/api/answers');
  const data = await res.json();
  const answers = data.answers || {};
  if (data.warning) document.getElementById('msg').textContent = data.warning;
  const root = document.getElementById('root');
  root.replaceChildren();
  if (!ITEMS.length) { root.appendChild(el('div', 'empty', 'No pending decisions right now.')); return; }
  for (const it of ITEMS) {
    const id = String(it.id);
    const opts = [it.options, it.opcoes].find((v) => Array.isArray(v) && v.length) || [];
    const recorded = answers[id] || {};
    const ans = recorded.option || recorded.opcao || recorded.escolha;
    const card = el('div', 'card');
    card.appendChild(el('div', 'title', it.title || it.titulo || id));
    card.appendChild(el('div', 'ctx', it.context || it.contexto || ''));
    for (const o of opts) {
      // An option is an object with an id, which the server filled in, or just the id. Answers are recorded as text.
      const opt = o !== null && typeof o === 'object' ? o : {id: o};
      const optId = String(opt.id);
      const texts = [opt.text, opt.texto, opt.label, opt.name, opt.description, opt.descricao];
      const btn = el('button', 'opt' + (ans === optId ? ' chosen' : ''));
      btn.appendChild(el('strong', '', optId));
      for (const text of new Set(texts)) if (text && text !== optId) btn.appendChild(document.createTextNode(' — ' + text));
      btn.addEventListener('click', () => pick(id, optId));
      card.appendChild(btn);
    }
    if (!opts.length) {
      const text = [ans, recorded.note || recorded.nota || recorded.texto].filter(Boolean).join(' ');
      const box = el('textarea', 'free' + (text ? ' chosen' : ''));
      box.placeholder = 'Type your answer';
      box.maxLength = 10000; // the server takes requests of up to 64 KB
      box.value = drafts.get(id) ?? text;
      box.addEventListener('input', () => drafts.set(id, box.value));
      const btn = el('button', 'opt', 'Save answer');
      btn.addEventListener('click', () => send(id, {note: box.value}));
      card.appendChild(box);
      card.appendChild(btn);
    }
    root.appendChild(card);
  }
}
function pick(id, opt) { return send(id, {option: opt, opcao: opt, escolha: opt}); }
async function send(id, answer) {
  const res = await fetch('/api/answers/' + encodeURIComponent(id), {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(answer)
  }).catch(() => null);
  const reply = res ? await res.json().catch(() => ({})) : {};
  const saved = Boolean(res && res.ok);
  document.getElementById('msg').textContent = saved ? (reply.warning || '')
    : 'Not saved. ' + (reply.message || 'Type /decisions in a running Overseer session and open the link it prints.');
  if (!saved) return;
  if (drafts.get(id) === answer.note) drafts.delete(id);
  render();
}
render();
</script>
</body>
</html>
"""


# Goes in every page that is served, so that a custom template.html needs no code for it: every answer takes along
# the token of the link that Overseer printed, and which questions this page shows. The browser keeps the token
# for this tab and this port; a cookie would go to every other server on 127.0.0.1 too.
_PAGE_SCRIPT = """<script>
(() => {
  let token = new URLSearchParams(location.search).get('token');
  try {
    if (token) sessionStorage.setItem('overseer-token', token);
    else token = sessionStorage.getItem('overseer-token');
  } catch { /* The browser blocks storage: only the address has the token. */ }
  const headers = {'X-Overseer-Token': token || '', 'X-Overseer-Shown': '__SHOWN__'};
  const isAnswer = (method, url) => method.toUpperCase() === 'POST' && new URL(url, document.baseURI).origin === location.origin;
  const send = window.fetch;
  window.fetch = async (input, init) => {
    const request = new Request(input, init);
    if (isAnswer(request.method, request.url)) for (const name in headers) request.headers.set(name, headers[name]);
    return send(request);
  };
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    open.call(this, method, url, ...rest);
    if (isAnswer(method, url)) for (const name in headers) this.setRequestHeader(name, headers[name]);
  };
})();
</script>"""


class AnswerRefused(KeyError):
    """An answer that was not recorded. `reason` is the error code of the HTTP API."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason

    def __str__(self) -> str:  # KeyError would show the message quoted
        return str(self.args[0])


def _option_id(option: Any) -> str:
    """What names an option in an answer. No format is required of the agents that write them."""
    if isinstance(option, dict):
        names = (option.get(key) for key in ("id", "value", "text", "texto", "label", "name"))
        option = next((name for name in names if name not in (None, "")), option)
    # Written as in the file and on the page: `true`, not Python's `True`.
    return option if isinstance(option, str) else json.dumps(option)


def _option_ids(item: Dict[str, Any]) -> List[str]:
    options = item.get("options") or item.get("opcoes")
    return [_option_id(o) for o in options] if isinstance(options, list) else []


def in_words(item: Dict[str, Any]) -> Dict[str, Any]:
    """A decision as the user reads it, whatever names the agent gave to its parts."""
    options = item.get("options") or item.get("opcoes")
    listed = []
    for option in options if isinstance(options, list) else []:
        name = _option_id(option)
        texts = [option.get(k) for k in ("text", "texto", "label", "name", "description", "descricao")] if isinstance(option, dict) else []
        listed.append({"id": name, "text": " — ".join(dict.fromkeys(str(t) for t in texts if t and str(t) != name))})
    return {
        "id": str(item.get("id", "")), "title": str(item.get("title") or item.get("titulo") or item.get("id") or ""), "context": str(item.get("context") or item.get("contexto") or ""),
        "why": str(item.get("why") or item.get("porque") or ""), "options": listed, "recommended": str(item.get("recommended") or item.get("recomendada") or ""),
    }


def items_in(text: str) -> Optional[List[Dict[str, Any]]]:
    """The decisions in such a file, or None when it is not one. Agents write it by hand: an entry that is no object is skipped."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return [one for one in data if isinstance(one, dict)] if isinstance(data, list) else None


def _question_digest(item: Dict[str, Any]) -> str:
    """Tells a question from another one under the same id: agents use an id again, or rewrite the text."""
    shown = [item.get("id"), *(item.get(en) or item.get(pt) for en, pt in (("title", "titulo"), ("context", "contexto"), ("options", "opcoes")))]
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode("ascii")).hexdigest()[:16]


@contextlib.contextmanager
def _answers_lock(path: pathlib.Path) -> Iterator[None]:
    """Lets one answer be recorded at a time: each one reads, changes and rewrites the whole file.

    The others can be threads of this process (the page's requests, `/answer` in the terminal) or
    other processes (`overseer answer`, a second Overseer). The system drops the lock on `path` when
    its holder dies, so the file left there blocks nobody; it is never removed, because someone may
    already be waiting on it.
    """
    make_state_dir(path.parent)
    with _ANSWERS_LOCK, open(path, "ab") as fh:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        locked = False
        while not locked:
            try:
                _try_lock(fh.fileno())
                locked = True
            except (BlockingIOError, PermissionError):  # held by another process: POSIX, Windows
                if time.monotonic() >= deadline:
                    raise AnswerRefused("busy", "Another process is still recording an answer; try again") from None
                time.sleep(0.01)
            except OSError:
                # A filesystem without locks (some network ones) must not make answering impossible;
                # _ANSWERS_LOCK still covers the threads.
                break
        try:
            yield
        finally:
            if locked:
                _unlock(fh.fileno())


def answer_of(answer: Dict[str, Any]) -> Tuple[str, str]:
    """The option that was chosen, and what was written, in a recorded answer."""
    return str(answer.get("option") or answer.get("opcao") or answer.get("escolha") or ""), str(answer.get("note") or answer.get("nota") or answer.get("texto") or "")


def ends_there(item: Dict[str, Any], answer: Dict[str, Any]) -> bool:
    """Whether the user took an answer of which the question says that it leaves nothing to do, and wrote nothing besides."""
    option, note = answer_of(answer)
    options = item.get("options") or item.get("opcoes")
    return bool(option) and not note.strip() and any(
        isinstance(one, dict) and one.get("nothing_to_do") is True and _option_id(one) == option for one in (options if isinstance(options, list) else []))


def _named_answer(item: Dict[str, Any], answer: Dict[str, Any]) -> str:
    option, note = answer_of(answer)
    said = ", ".join(filter(None, (option and f"`{option}`", note)))
    return f"{item.get('id', '')} ({said})" if said else str(item.get("id", ""))


Snapshot = Tuple[Dict[pathlib.Path, bytes], Dict[str, Dict[str, Any]]]


class DecisionStore:
    """Tracks human-only design/product decisions so autonomous loops only pause when truly blocked."""

    def __init__(self, repo_root: pathlib.Path, *, decisions_dir: str = "") -> None:
        self.repo_root = repo_root.resolve()
        self.root = (self.repo_root / decisions_dir).resolve() if decisions_dir else (self.repo_root / ".overseer")
        # Support both English default (decisions.json/answers.json) and existing itens.json/respostas.json layouts
        if (self.root / "itens.json").is_file() or decisions_dir.endswith("pendencias"):
            self.items_path = self.root / "itens.json"
            self.answers_path = self.root / "respostas.json"
        else:
            self.items_path = self.root / "decisions.json"
            self.answers_path = self.root / "answers.json"
        # The answers that this turn's prompt has, each with its `item`, by the digest of the question.
        self._handed: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._lent: Dict[str, Tuple[str, str]] = {}  # the answered ones of the project with their answers, in the store of another worktree
        self.on_branches: List[Dict[str, Any]] = []  # what stories under way ask, for a panel: only their branches have it so far

    def _read_items(self) -> Tuple[List[Dict[str, Any]], bool]:
        """The decisions, and whether the file could be understood."""
        if not self.items_path.is_file():
            return [], True
        try:
            found = items_in(self.items_path.read_text(encoding="utf-8"))
        except Exception:
            found = None
        return (found or []), found is not None

    def load_items(self) -> List[Dict[str, Any]]:
        return self._read_items()[0]

    def all_items(self) -> List[Dict[str, Any]]:
        """Those of the checkout, and those that come with what is merged later."""
        there = self.load_items()
        ids = {str(item.get("id", "")) for item in there}
        return [*there, *(item for item in self.on_branches if str(item.get("id", "")) not in ids)]

    def _read_answers(self, path: Optional[pathlib.Path] = None) -> Tuple[Dict[str, Dict[str, Any]], bool]:
        """The answers, and whether the file could be understood."""
        path = path or self.answers_path
        if not path.is_file():
            return {}, True
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}, False
        if not isinstance(data, dict):
            return {}, False
        return {k: v for k, v in data.items() if isinstance(v, dict)}, True

    def load_answers(self) -> Dict[str, Dict[str, Any]]:
        return self._read_answers()[0]

    def answers_warning(self) -> str:
        """What to tell the user when the answers file cannot be understood, or "". Only `answer` moves the
        file aside: an agent may be in the middle of writing it."""
        if self._read_answers()[1]:
            return ""
        return f"{self.answers_path.name} is not valid: decisions already answered in it are shown as open. The next answer moves it aside."

    def unread_warning(self, *, at_work: bool = False) -> str:
        """The same for both files: a list that could not be read must not pass for an empty one. Not of the list while an
        agent is `at_work` here: it may be writing it, or resolving a conflict in it, and it is told to repair it."""
        items = "" if at_work or self._read_items()[1] else f"{self.items_path.name} is not valid: the decisions in it are not shown. Fix the file, or ask an agent to."
        return " ".join(filter(None, (items, self.answers_warning())))

    @property
    def _record_path(self) -> pathlib.Path:
        """The answers as Overseer recorded them, whatever the agents did to `answers_path` since."""
        return (git_dir(self.repo_root) or self.repo_root / ".overseer") / "overseer-answers.json"

    def snapshot(self) -> Snapshot:
        """What `restore` needs to know from before a turn. Taken before the prompt is written."""
        self._handed = {}
        files: Dict[pathlib.Path, bytes] = {}
        for path in (self.items_path, self.answers_path):
            with contextlib.suppress(OSError):
                files[path] = path.read_bytes()
        return files, self._read_answers(self._record_path)[0]

    def restore(self, before: Snapshot, *, wiped: bool) -> List[str]:
        """Undoes the damage of a turn to the questions and answers, and returns what to tell the user.
        `wiped` says that the turn deleted all of `.overseer`.

        An agent takes a question out once it applied the answer, and may delete a file that has nothing left. So
        a file comes back when a cleaning deleted it, without the questions whose answers the agent had to apply;
        and an answer when it was given during the turn to a question that is still there: the agent writes back
        what it read before the user answered.
        """
        files, recorded = before
        notices: List[str] = []
        # The answers that the prompt of the turn does not have. The user may have changed one that it has.
        late = {
            item_id: answer
            for item_id, answer in self._read_answers(self._record_path)[0].items()
            if answer != recorded.get(item_id) and answer != self._handed.get(str(answer.get("question")), {}).get("answer")
        }
        state_dir = self.repo_root / ".overseer"
        # Git ignores `.overseer`: without the rest of it, a file is missing there because an agent deleted it,
        # which it should not have done to a question that was answered in the meantime.
        cleanable = wiped or state_dir not in (self.root, *self.root.parents) or bool(late and not self.items_path.exists())
        back: List[str] = []
        applied: List[str] = []
        for path, content in files.items() if cleanable else ():
            if path.exists():
                continue
            if path == self.items_path and not wiped:
                content, applied = self._without_applied(content, late)
            if content and (path == self.items_path or self._still_answers(content)):
                atomic_write_bytes(path, content)
                back.append(path.relative_to(self.repo_root).as_posix())
        handed = f"{', '.join(applied)}. The agent had to apply what you answered: if it did not, ask for it again"
        if back and not wiped:
            notices.append(f"{' and '.join(back)} deleted during the turn, and put back{f', without {handed}' if applied else ''}")
        elif applied:  # nothing was left to put back
            notices.append(f"{self.items_path.relative_to(self.repo_root).as_posix()} deleted during the turn, with {handed}")
        items, understood = self._read_items()
        asked = {_question_digest(item) for item in items}
        answers = self.load_answers()
        lost = {item_id: answer for item_id, answer in late.items() if answer != answers.get(item_id) and (answer.get("question") in asked or answer.get("on_branch"))}
        if lost:
            names = ", ".join(sorted(lost))
            try:
                warning = self._record(lost)
                notices += [f"Your answer to {names}, given during the turn, was erased by the agent, and is back", *filter(None, [warning])]
            except (AnswerRefused, OSError) as exc:
                notices.append(f"Your answer to {names}, given during the turn, was lost ({exc}). Answer again")
        unasked = sorted(_named_answer({"id": item_id}, answer) for item_id, answer in late.items() if answer.get("question") not in asked and not answer.get("on_branch"))
        if unasked and understood:
            notices.append(f"You answered {', '.join(unasked)} during the turn, in which the agent took the question out. It may not have seen your answer: if it did not apply it, ask for it again")
        return notices

    def _without_applied(self, content: bytes, late: Dict[str, Dict[str, Any]]) -> Tuple[bytes, List[str]]:
        """A questions file without those whose answers the agent got in this turn, b"" when that leaves none;
        and those answers. A question with a `late` answer stays: the agent did not get that one."""
        try:
            items = json.loads(content)
        except ValueError:
            return content, []
        if not isinstance(items, list):
            return content, []
        applied = {question: pair for question, pair in self._handed.items() if question not in {answer.get("question") for answer in late.values()}}
        left = [i for i in items if not (isinstance(i, dict) and _question_digest(i) in applied)]
        if len(left) < len(items):
            content = encodable(json.dumps(left, ensure_ascii=False, indent=2)).encode("utf-8")
        return content if left else b"", [_named_answer(**pair) for pair in applied.values()]

    def _still_answers(self, content: bytes) -> bool:
        """Whether these answers have one to a question that is still there. An agent may delete the file once
        it applied all of them. In doubt, they do."""
        with contextlib.suppress(ValueError, AttributeError):
            return not {str(item.get("id", "")) for item in self.load_items()}.isdisjoint(json.loads(content).keys())
        return True

    def open_and_answered(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        answers = self.load_answers()
        open_items: List[Dict[str, Any]] = []
        answered: List[Dict[str, Any]] = []
        for item in self.all_items():
            answer = answers.get(str(item.get("id", "")))
            # An older version, or a person, wrote the entry without the question it answers.
            if answer is not None and answer.get("question") in (None, _question_digest(item)):
                answered.append({"item": item, "answer": answer})
            else:
                open_items.append(item)
        return open_items, answered

    def answer_typed(self, item_id: str, word: str, rest: str = "") -> Dict[str, Any]:
        """`answer` for a line typed in a terminal. The option was taken to be its first word, but it may have
        several, with or without quotes; the longest one that fits is the one meant."""
        text = f"{word} {rest}".strip()
        item = next((i for i in self.load_items() if str(i.get("id", "")) == item_id), {})
        for option in sorted(_option_ids(item), key=len, reverse=True):
            for typed in (option, f'"{option}"', f"'{option}'"):
                note = text[len(typed):]
                if word and text.startswith(typed) and not note[:1].strip():
                    return self.answer(item_id, option, note)
        return self.answer(item_id, word, rest)

    def answer(self, item_id: str, option_id: str, note: str = "", *, shown: Optional[str] = None) -> Dict[str, Any]:
        """Records the user's answer and returns it. `shown` has the digests of the questions on the page
        that sent it; without them the answer is to the question as it is now.

        When the answers file could not be understood it is moved aside first, and the returned
        entry (not the recorded one) has a `warning` to show to the user. Raises AnswerRefused when
        nothing was recorded.
        """
        option_id, note = encodable(option_id), encodable(note).strip()
        item = next((i for i in self.all_items() if str(i.get("id", "")) == item_id), None)
        if item is None:
            raise AnswerRefused("unknown_decision", f"Decision not found: {item_id}")
        question = _question_digest(item)
        if shown is not None and question not in shown.split(","):
            raise AnswerRefused("changed_question", f"The question {item_id} changed after the page was loaded. Reload the page and answer what it asks now.")
        valid = _option_ids(item)
        if option_id and valid and option_id not in valid:
            raise AnswerRefused("unknown_option", f"Unknown option for {item_id}: {option_id} (options: {', '.join(valid)})")
        if option_id and note and not valid:
            # Typed in a terminal, where the first word is taken for the option: here all of it is the answer.
            option_id, note = "", f"{option_id} {note}"
        if not option_id and not note:
            raise AnswerRefused("empty_answer", f"Empty answer for {item_id}: give an option or a note")
        entry = {
            "item_id": item_id,
            "option": option_id,
            "opcao": option_id,
            "escolha": option_id,
            "note": note,
            "nota": note,
            "texto": note,
            "question": question,
            "answered_at": time.time(),
            **({"on_branch": True} if item in self.on_branches else {}),  # so that it is kept until the question is here
        }
        warning = self._record({item_id: entry})
        return {**entry, "warning": warning} if warning else entry

    def take_from(self, project: "DecisionStore", *, items: bool, answers: bool) -> None:
        """This one is of another worktree. It gets the files of the project that do not come with the commits. What an agent asks here
        goes back with `give_to`."""
        make_state_dir(self.repo_root / ".overseer")
        there = project.load_items() if items else []
        if there:
            self.items_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.items_path, there)
        known = project.load_answers() if answers else {}
        if known:
            self._record(known)
        self._lent = {_question_digest(pair["item"]): answer_of(pair["answer"]) for pair in self.open_and_answered()[1]}

    def give_to(self, project: "DecisionStore") -> None:
        """The questions that the project does not have yet. Those whose answer an agent has applied here go from its list too,
        unless the user has given another answer meanwhile."""
        with _answers_lock(project.repo_root / ".overseer" / "answers.lock"):
            there, readable = project._read_items()
            here, sound = self._read_items()
            now = {_question_digest(pair["item"]): answer_of(pair["answer"]) for pair in project.open_and_answered()[1]}
            applied = {question for question, answer in self._lent.items() if now.get(question, answer) == answer} - {_question_digest(item) for item in here} if sound else set()
            kept = [item for item in there if _question_digest(item) not in applied]
            asked, ids = {_question_digest(item) for item in there}, {str(item.get("id")) for item in kept}
            new = [item for item in here if _question_digest(item) not in asked and str(item.get("id")) not in ids]
            if readable and (new or len(kept) < len(there)):
                atomic_write_json(project.items_path, [*kept, *new])

    def withdraw(self, item_id: str) -> None:
        """Takes back an answer that no agent was given yet, so that the decision is open again."""
        if not any(str(pair["item"].get("id", "")) == item_id for pair in self.open_and_answered()[1]):
            raise AnswerRefused("no_answer", f"There is no answer to {item_id} to take back")
        with _answers_lock(self.repo_root / ".overseer" / "answers.lock"):
            for path in (self.answers_path, self._record_path):
                answers, readable = self._read_answers(path)
                if readable and item_id in answers:
                    atomic_write_json(path, {k: v for k, v in answers.items() if k != item_id})

    def _record(self, entries: Dict[str, Dict[str, Any]]) -> str:
        """Adds these to the answers, and returns the warning to show to the user, or ""."""
        path = self.answers_path
        warning = ""
        # In `.overseer/`, which git ignores: a custom decisions directory may be tracked.
        with _answers_lock(self.repo_root / ".overseer" / "answers.lock"):
            # Not load_answers(), which skips malformed entries: rewriting the file would erase them.
            answers = read_json_or_set_aside(path) if path.is_file() else {}
            if answers is None:
                if path.exists():
                    raise AnswerRefused("unreadable_answers", f"{path} is not valid and could not be moved aside; fix it and answer again")
                copy = max(path.parent.glob(f"{path.name}.corrupt-*"))
                warning = f"{path.name} was not valid and is now {copy.name}; earlier answers are only in that file"
                answers = {}
            atomic_write_json(path, {**answers, **entries})
            asked = {_question_digest(item) for item in self.load_items()}
            known = {**self._read_answers(self._record_path)[0], **entries}
            with contextlib.suppress(OSError):  # the answer itself is saved
                atomic_write_json(self._record_path, {k: v for k, v in known.items() if v.get("question") in asked or v.get("on_branch")})
        return warning

    def summary_for_prompt(self, mine: Optional[Collection[str]] = None, is_kept: Callable[[Dict[str, Any]], bool] = lambda pair: False) -> str:
        """`mine` has the ids of the decisions that the story of this turn settles. The others are of other stories then.
        `is_kept` says whether an answer is written down elsewhere, so that nothing is lost when its question goes."""
        open_items, answered = self.open_and_answered()
        others = [] if mine is None else [pair for pair in answered if str(pair["item"].get("id", "")) not in mine]
        answered = [pair for pair in answered if pair not in others]
        ended = [pair for pair in others if ends_there(**pair) and is_kept(pair)]
        others = [pair for pair in others if pair not in ended]
        self._handed = {_question_digest(pair["item"]): pair for pair in [*answered, *ended]}
        lines: List[str] = []
        if not self._read_items()[1]:
            lines.append(f"### `{self.items_path.name}` is not valid (expected: a JSON list of objects)\nThe user cannot see the decisions in it. Repair the file without losing or answering any of them.")
        if not open_items and not answered and not others and not ended:
            return "\n".join(lines)
        if answered:
            # The branch of a story is not merged yet: elsewhere the question would be open again without its answer
            files = f"`{self.items_path.name}`" + ("" if mine is not None else f" + `{self.answers_path.name}`")
            lines.append(f"### Newly answered decisions (apply now and clear from {files}):")
            for pair in answered:
                item = pair["item"]
                ans = pair["answer"]
                opt, note_raw = answer_of(ans)
                note = f" (note: {note_raw})" if note_raw else ""
                title = item.get("title") or item.get("titulo") or item.get("id")
                lines.append(f"- `{item.get('id')}` — {title}: user chose `{opt or '(free text)'}`{note}")
        if ended:
            lines.append(f"### Answered, with nothing left to do (when this work changes `{self.items_path.name}` anyway, take these out of it too, and leave them otherwise):")
            for pair in ended:
                told = in_words(pair["item"])
                chosen = next(o["text"] or o["id"] for o in told["options"] if o["id"] == answer_of(pair["answer"])[0])
                lines.append(f"- `{told['id']}` — {told['title']}: {chosen}")
        if others:
            lines.append("### Answered decisions of other stories (leave them as they are, in the work and in the files): " + ", ".join(f"`{pair['item'].get('id')}`" for pair in others))
        if open_items:
            lines.append("### Open decisions waiting for the user (do not decide for them):")
            if self.answers_warning():
                lines.append(f"(`{self.answers_path.name}` is not valid, so an answer the user already gave may be missing here. Do not guess it, and leave the file as it is.)")
            for item in open_items:
                title = item.get("title") or item.get("titulo") or item.get("id")
                lines.append(f"- `{item.get('id')}` — {title}")
        return "\n".join(lines)


def is_server_running(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def render_decisions_html(store: DecisionStore) -> str:
    tpl_path = store.root / "template.html"
    tpl = tpl_path.read_text(encoding="utf-8") if tpl_path.is_file() else BUILTIN_HTML_TEMPLATE
    ended = {_question_digest(pair["item"]) for pair in store.open_and_answered()[1] if ends_there(**pair)}
    items = [item for item in store.load_items() if _question_digest(item) not in ended]
    script = _PAGE_SCRIPT.replace("__SHOWN__", ",".join(map(_question_digest, items)))
    for item in items:
        for key in ("options", "opcoes"):
            if isinstance(item.get(key), list):
                item[key] = [{**o, "id": _option_id(o)} if isinstance(o, dict) else o for o in item[key]]
    data = json.dumps(items, ensure_ascii=False).replace("<", "\\u003c")
    # Before the scripts of the template, but not before its doctype: that would change how browsers draw it.
    doctype = re.search(r"<!doctype[^>]*>", tpl, re.IGNORECASE)
    start = doctype.end() if doctype else 0
    tpl = tpl[start:].replace("__DATA__", data).replace("__DATE__", datetime.date.today().strftime("%Y-%m-%d"))
    return (doctype.string[:start] if doctype else "") + script + tpl


class _DecisionsServer(http.server.ThreadingHTTPServer):
    # On Windows this option lets two programs listen on the same port; elsewhere it only allows
    # reusing a port that was closed a moment ago.
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        # Skip HTTPServer's own version: its reverse DNS lookup can block the prompt for seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # The default prints a traceback, which would land in the middle of the user's prompt.
        return


# Servers of this process: (host, items file) -> (server, URL).
_SERVERS: Dict[Tuple[str, str], Tuple[_DecisionsServer, str]] = {}
_SERVERS_LOCK = threading.Lock()


def _bind_server(host: str, port: int, handler: Any) -> _DecisionsServer:
    error: object = "every port is in use"
    for candidate in range(port, port + PORT_ATTEMPTS):
        try:
            # Binding is what claims the port, but it is not enough: macOS lets 127.0.0.1 be bound
            # on top of a program that listens on every address, and we would take its traffic.
            if not is_server_running(host, candidate):
                return _DecisionsServer((host, candidate), handler)
        except (OSError, OverflowError) as exc:
            error = exc
    raise RuntimeError(f"could not start the decisions server on {host}, ports {port}-{port + PORT_ATTEMPTS - 1}: {error}")


def ensure_decisions_server(
    repo_root: pathlib.Path,
    *,
    decisions_dir: str = "",
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> str:
    """URL of this repository's decisions page, starting its server on the first call.

    The server is a thread of this process: it ends with Overseer, runs no code found through the
    target repository, and the URL always points at a port this process holds, never at whatever
    else listens there. The URL carries the token that allows answering. Raises RuntimeError when
    no port can be used.
    """
    store = DecisionStore(repo_root, decisions_dir=decisions_dir)
    key = (host, str(store.items_path))
    with _SERVERS_LOCK:
        if key not in _SERVERS:
            token = secrets.token_urlsafe(24)
            server = _bind_server(host, port, _make_handler(store, token))
            threading.Thread(target=server.serve_forever, name="overseer-decisions", daemon=True).start()
            _SERVERS[key] = (server, f"http://{host}:{server.server_port}/decisions?token={token}")
        return _SERVERS[key][1]


def stop_decisions_servers() -> None:
    """Stops the servers of this process before it ends."""
    with _SERVERS_LOCK:
        for server, _url in _SERVERS.values():
            server.shutdown()
            server.server_close()
        _SERVERS.clear()


def _make_handler(store: DecisionStore, token: Optional[str] = None):
    """Request handler for one store. Answering needs `token`; when it is not given, a random one
    is used and nobody can answer."""
    secret = (token or secrets.token_urlsafe(24)).encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _local_names(self) -> Tuple[str, ...]:
            port = self.server.server_address[1]
            return (f"127.0.0.1:{port}", f"localhost:{port}")

        def _request_allowed(self) -> bool:
            """Only the page this server serves may talk to it.

            The Host check stops DNS rebinding (a foreign name resolving to 127.0.0.1); the Origin
            check stops other sites' scripts and forms.
            """
            if self.headers.get("Host", "").strip().lower() not in self._local_names():
                return False
            origin = self.headers.get("Origin", "").strip().lower()
            return not origin or origin in tuple(f"http://{name}" for name in self._local_names())

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if not self._request_allowed():
                self._send_json(403, {"ok": False, "error": "forbidden"})
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/decisions", "/pendencias"):
                body = encodable(render_decisions_html(store)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                # Another site must not show the page in a frame and lead the user to click in it.
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path in ("/api/answers", "/api/respostas"):
                ans = {str(pair["item"].get("id", "")): pair["answer"] for pair in store.open_and_answered()[1]}
                warning = store.unread_warning()
                self._send_json(200, {"ok": True, "answers": ans, "respostas": ans, **({"warning": warning} if warning else {})})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            prefix = next((p for p in ("/api/answers/", "/api/respostas/") if parsed.path.startswith(p)), None)
            if not prefix:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            # An answer is treated by the agents as a human decision, so be strict about who can
            # write one. Requiring JSON also keeps other sites out: it is not a "simple" request,
            # so a browser sends a CORS preflight first, which this server never approves.
            if not self._request_allowed():
                self._send_json(403, {"ok": False, "error": "forbidden"})
                return
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                self._send_json(415, {"ok": False, "error": "content_type_must_be_application_json"})
                return
            # Origin and Host say nothing about a client that is not a browser: another user of this
            # machine, or a sandboxed process, can reach the port and send any header.
            if not hmac.compare_digest(self.headers.get("X-Overseer-Token", "").encode("utf-8"), secret):
                self._send_json(403, {"ok": False, "error": "missing_token"})
                return
            item_id = urllib.parse.unquote(parsed.path[len(prefix):]).strip()
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > 65536:
                self._send_json(400, {"ok": False, "error": "invalid_length"})
                return
            raw = self.rfile.read(length).decode("utf-8", errors="ignore")
            try:
                doc = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            if not isinstance(doc, dict):
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            opt = str(doc.get("option") or doc.get("escolha") or doc.get("opcao") or "")
            note = str(doc.get("note") or doc.get("texto") or doc.get("nota") or "")
            try:
                entry = store.answer(item_id, opt, note, shown=self.headers.get("X-Overseer-Shown"))
            except AnswerRefused as exc:
                code = {"unknown_decision": 404, "changed_question": 409, "busy": 503, "unreadable_answers": 500}.get(exc.reason, 400)
                self._send_json(code, {"ok": False, "error": exc.reason, "message": str(exc)})
                return
            from .stories import pass_on  # which needs this module

            pass_on(store, item_id)
            warning = {"warning": entry["warning"]} if "warning" in entry else {}
            self._send_json(200, {"ok": True, "item_id": item_id, **warning})

    return Handler
