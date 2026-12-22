"""Optional local Pending Decisions store and lightweight localhost HTTP UI."""

from __future__ import annotations

import datetime
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from .state import atomic_write_json

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4789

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
  .opt.chosen { border-color: #4ade80; background: #0f2419; }
  .empty { color: #4ade80; background: #0f2419; border: 1px solid #238636; padding: 16px; border-radius: 10px; }
</style>
</head>
<body>
  <h1>◈ Overseer · Pending Decisions</h1>
  <div class="sub">Updated __DATE__ · Localhost only</div>
  <div id="root"></div>
<script>
const ITEMS = __DATA__;
async function render() {
  const res = await fetch('/api/answers');
  const data = await res.json();
  const answers = data.answers || {};
  const root = document.getElementById('root');
  if (!ITEMS.length) { root.innerHTML = '<div class="empty">No pending decisions right now.</div>'; return; }
  root.innerHTML = ITEMS.map(it => {
    const id = it.id;
    const title = it.title || it.titulo || id;
    const ctx = it.context || it.contexto || '';
    const opts = it.options || it.opcoes || [];
    const ans = answers[id] && (answers[id].option || answers[id].opcao || answers[id].escolha);
    return `<div class="card"><div class="title">${title}</div><div class="ctx">${ctx}</div>` +
      opts.map(o => `<button class="opt ${ans === o.id ? 'chosen' : ''}" onclick="pick('${id}','${o.id}')"><strong>${o.id}</strong> — ${o.text || o.texto}</button>`).join('') +
      `</div>`;
  }).join('');
}
async function pick(id, opt) {
  await fetch('/api/answers/' + encodeURIComponent(id), {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({option: opt, opcao: opt, escolha: opt})
  });
  render();
}
render();
</script>
</body>
</html>
"""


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

    def load_items(self) -> List[Dict[str, Any]]:
        if not self.items_path.is_file():
            return []
        try:
            data = json.loads(self.items_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def load_answers(self) -> Dict[str, Dict[str, Any]]:
        if not self.answers_path.is_file():
            return {}
        try:
            data = json.loads(self.answers_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def open_and_answered(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        answers = self.load_answers()
        open_items: List[Dict[str, Any]] = []
        answered: List[Dict[str, Any]] = []
        for item in self.load_items():
            item_id = str(item.get("id", ""))
            if item_id in answers:
                answered.append({"item": item, "answer": answers[item_id]})
            else:
                open_items.append(item)
        return open_items, answered

    def answer(self, item_id: str, option_id: str, note: str = "") -> Dict[str, Any]:
        items = self.load_items()
        if not any(str(i.get("id", "")) == item_id for i in items):
            raise KeyError(f"Decision not found: {item_id}")
        answers = self.load_answers()
        entry = {
            "item_id": item_id,
            "option": option_id,
            "opcao": option_id,
            "escolha": option_id,
            "note": note.strip(),
            "nota": note.strip(),
            "answered_at": time.time(),
        }
        answers[item_id] = entry
        atomic_write_json(self.answers_path, answers)
        return entry

    def summary_for_prompt(self) -> str:
        open_items, answered = self.open_and_answered()
        if not open_items and not answered:
            return ""
        lines: List[str] = []
        if answered:
            lines.append(f"### Newly answered decisions (apply now and clear from `{self.items_path.name}` + `{self.answers_path.name}`):")
            for pair in answered:
                item = pair["item"]
                ans = pair["answer"]
                opt = ans.get("option") or ans.get("opcao") or ans.get("escolha") or "(free text)"
                note_raw = ans.get("note") or ans.get("nota") or ans.get("texto") or ""
                note = f" (note: {note_raw})" if note_raw else ""
                title = item.get("title") or item.get("titulo") or item.get("id")
                lines.append(f"- `{item.get('id')}` — {title}: user chose `{opt}`{note}")
        if open_items:
            lines.append("### Open decisions waiting for the user (do not decide for them):")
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
    data = json.dumps(store.load_items(), ensure_ascii=False).replace("<", "\\u003c")
    return tpl.replace("__DATA__", data).replace("__DATE__", datetime.date.today().strftime("%Y-%m-%d"))


def ensure_decisions_server(
    repo_root: pathlib.Path,
    *,
    decisions_dir: str = "",
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> str:
    url = f"http://{host}:{port}/decisions"
    if is_server_running(host, port):
        return url
    cmd = [
        sys.executable,
        "-m",
        "overseer.decisions",
        "--repo",
        str(repo_root.resolve()),
        "--host",
        host,
        "--port",
        str(port),
    ]
    if decisions_dir:
        cmd.extend(["--dir", decisions_dir])
    subprocess.Popen(
        cmd,
        cwd=str(repo_root.resolve()),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(15):
        if is_server_running(host, port):
            break
        time.sleep(0.1)
    return url


def _make_handler(store: DecisionStore):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/decisions", "/pendencias"):
                body = render_decisions_html(store).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path in ("/api/answers", "/api/respostas"):
                ans = store.load_answers()
                self._send_json(200, {"ok": True, "answers": ans, "respostas": ans})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            prefix = next((p for p in ("/api/answers/", "/api/respostas/") if parsed.path.startswith(p)), None)
            if not prefix:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            item_id = urllib.parse.unquote(parsed.path[len(prefix):]).strip()
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65536)).decode("utf-8", errors="ignore")
            try:
                doc = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            opt = doc.get("option") or doc.get("escolha") or doc.get("opcao") or ""
            note = str(doc.get("note") or doc.get("texto") or doc.get("nota") or "")
            answers = store.load_answers()
            answers[item_id] = {
                "item_id": item_id,
                "option": opt,
                "opcao": opt,
                "escolha": opt,
                "note": note,
                "nota": note,
                "texto": note,
                "answered_at": time.time(),
            }
            atomic_write_json(store.answers_path, answers)
            self._send_json(200, {"ok": True, "item_id": item_id})

    return Handler


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--dir", default="")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    store = DecisionStore(pathlib.Path(args.repo), decisions_dir=args.dir)
    server = http.server.ThreadingHTTPServer((args.host, args.port), _make_handler(store))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
