"""The decisions page against other sites, other programs, and the text and files that agents write."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from typing import Dict, Optional, Sequence, Tuple

from overseer.decisions import DecisionStore, _make_handler, ensure_decisions_server, render_decisions_html

from tests.helpers import DecisionServersCase


def _raw_request(port: int, method: str, path: str, headers: Sequence[Tuple[str, str]], body: Optional[bytes] = None) -> Tuple[int, Dict[str, str], str]:
    """A request made by hand, to choose Host, Origin, Content-Type and Content-Length."""
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in headers]
    if body is not None and not any(k.lower() == "content-length" for k, _ in headers):
        lines.append(f"Content-Length: {len(body)}")
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + (body or b""))
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        sock.close()
    head, _, rest = b"".join(chunks).partition(b"\r\n\r\n")
    head_lines = head.decode("utf-8", "replace").split("\r\n")
    status = int(head_lines[0].split()[1])
    parsed = {line.split(":", 1)[0].strip().lower(): line.split(":", 1)[1].strip() for line in head_lines[1:] if ":" in line}
    return status, parsed, rest.decode("utf-8", "replace")


class TestDecisionsHttpRefusals(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        repo = pathlib.Path(self._td.name)
        (repo / ".overseer").mkdir()
        items = [
            {"id": "theme", "title": "Pick theme", "options": [{"id": "a", "text": "Dark"}, {"id": "b", "text": "Light"}]},
            {"id": "free", "title": "Free text"},
        ]
        (repo / ".overseer" / "decisions.json").write_text(json.dumps(items), encoding="utf-8")
        self.store = DecisionStore(repo)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.store, "test-token"))
        self.port = self.server.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._td.cleanup()

    def _post(self, headers: Sequence[Tuple[str, str]], body: bytes = b'{"option": "a"}', path: str = "/api/answers/theme") -> int:
        return _raw_request(self.port, "POST", path, headers, body)[0]

    def test_cross_site_posts_are_refused(self) -> None:
        """Another Origin (another site, `null`, another port, https), a Host that is not the server's (DNS
        rebinding), or a Content-Type that a browser sends without a preflight."""
        json_ct = ("Content-Type", "application/json")
        host = ("Host", self.host)
        token = ("X-Overseer-Token", "test-token")  # so that nothing else is missing
        forbidden = [
            [host, json_ct, ("Origin", "https://evil.example")],
            [host, json_ct, ("Origin", "null")],
            [host, json_ct, ("Origin", "http://localhost:3000")],
            [host, json_ct, ("Origin", f"https://127.0.0.1:{self.port}")],
            [host, json_ct, ("Origin", f"http://127.0.0.1:{self.port}.evil.example")],
            [("Host", f"evil.example:{self.port}"), json_ct],
            [("Host", "127.0.0.1:1"), json_ct],
            [("Host", "127.0.0.1"), json_ct],
            [("Host", f"127.0.0.1:{self.port}.evil.example"), json_ct],
            [("Host", "evil.example"), host, json_ct],
            [json_ct],
        ]
        for headers in forbidden:
            with self.subTest(headers=headers):
                self.assertEqual(self._post([token, *headers]), 403)
        for content_type in ("text/plain", "text/plain; application/json", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""):
            with self.subTest(content_type=content_type):
                headers = [token, host] + ([("Content-Type", content_type)] if content_type else [])
                self.assertEqual(self._post(headers), 415)
        self.assertEqual(self.store.load_answers(), {})

    def test_malformed_requests_are_refused(self) -> None:
        """Nothing is recorded, and a path with a query string goes on working."""
        base = [("Host", self.host), ("Content-Type", "application/json"), ("X-Overseer-Token", "test-token")]
        for length in ("abc", "-5", "99999999999", "65537"):
            with self.subTest(content_length=length):
                self.assertEqual(self._post(base + [("Content-Length", length)]), 400)
        for body in (b'["a"]', b'"a"', b"null", b"{nope", b"", b"{}", b'{"option": "", "note": "   "}', b'{"option": "zzz"}', b'{"option": ["a"]}', b'{"option": "", "escolha": "zzz"}'):
            with self.subTest(body=body):
                self.assertEqual(self._post(base, body), 400)
        for path in ("/api/answers/missing", "/api/answers/../../etc/passwd", "/api/answers/%2e%2e%2ftheme", "/api/answers/theme/", "/api/answers", "/decisions"):
            with self.subTest(path=path):
                self.assertEqual(self._post(base, path=path), 404)
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            with self.subTest(method=method):
                extra = [("Origin", "https://evil.example"), ("Access-Control-Request-Method", "POST")]
                status, headers, _ = _raw_request(self.port, method, "/api/answers/theme", base + extra, b'{"option": "a"}')
                self.assertEqual(status, 501)
                self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(self.store.load_answers(), {})
        status = self._post(base + [("Origin", f"http://localhost:{self.port}")], path="/api/answers/theme?x=1")
        self.assertNotEqual(status, 404)
        if status == 200:
            self.assertEqual(self.store.load_answers()["theme"]["option"], "a")

    def test_reads_need_a_local_host_and_carry_no_cors_header(self) -> None:
        for path in ("/decisions", "/", "/api/answers", "/api/answers?cb=x"):
            with self.subTest(path=path):
                status, headers, _ = _raw_request(self.port, "GET", path, [("Host", self.host)])
                self.assertEqual(status, 200)
                self.assertNotIn("access-control-allow-origin", headers)
                for bad in ([("Host", f"evil.example:{self.port}")], [], [("Host", self.host), ("Origin", "https://evil.example")], [("Host", self.host), ("Origin", "null")]):
                    self.assertEqual(_raw_request(self.port, "GET", path, bad)[0], 403, f"{path} {bad}")
        self.assertEqual(_raw_request(self.port, "GET", f"http://127.0.0.1:{self.port}/decisions", [("Host", "evil.example")])[0], 403)


PAGE_HARNESS_HEAD = r"""
const sinks = [];
const texts = [];
function node(tag) {
  const n = {
    tag, children: [], _cls: '',
    set className(v) { n._cls = v; if (/[<>"']/.test(v)) sinks.push(['className', v]); }, get className() { return n._cls; },
    set textContent(v) { texts.push(String(v)); }, get textContent() { return ''; },
    set innerHTML(v) { sinks.push(['innerHTML', v]); },
    set outerHTML(v) { sinks.push(['outerHTML', v]); },
    insertAdjacentHTML(_p, v) { sinks.push(['insertAdjacentHTML', v]); },
    setAttribute(k, v) { sinks.push(['setAttribute', k, v]); },
    appendChild(c) { n.children.push(c); return c; },
    replaceChildren() { n.children = []; },
    addEventListener() {},
  };
  return n;
}
const root = node('root');
globalThis.document = {
  getElementById: () => root,
  createElement: (t) => node(t),
  createTextNode: (t) => { texts.push(String(t)); return {text: String(t)}; },
  write: (v) => sinks.push(['document.write', v]),
};
globalThis.fetch = async () => ({ json: async () => ({answers: {}}) });
"""

PAGE_HARNESS_TAIL = r"""
setTimeout(() => { console.log(JSON.stringify({sinks, texts, pwned: globalThis.PWNED === 1, cards: root.children.length})); }, 50);
"""


class TestBuiltinPage(unittest.TestCase):
    PAYLOADS = [
        {
            "id": "d1",
            "title": 'Pick DB <img src=x onerror="alert(1)">',
            "context": "</script><script>globalThis.PWNED=1</script><svg onload=alert(2)>",
            "options": [{"id": "a');alert(document.domain);('", "text": "<b onmouseover=alert(3)>sqlite</b>"}],
        },
        {"id": 'x" onclick="alert(4)', "titulo": "<!-- --><iframe src=javascript:alert(5)>", "contexto": "' \" ` ${alert(6)}", "opcoes": [{"id": "<script>", "texto": "t"}]},
    ]

    def _page(self, td: str) -> str:
        repo = pathlib.Path(td)
        (repo / ".overseer").mkdir()
        (repo / ".overseer" / "decisions.json").write_text(json.dumps(self.PAYLOADS, ensure_ascii=False), encoding="utf-8")
        return render_decisions_html(DecisionStore(repo))

    def test_item_text_cannot_close_the_script_element(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            html = self._page(td)
        # Overseer's own script and the one of the template.
        self.assertEqual(html.lower().count("<script"), 2)
        self.assertEqual(html.lower().count("</script"), 2)
        for tag in ("<img", "<svg", "<iframe", "<b onmouseover"):
            self.assertNotIn(tag, html)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_page_script_never_feeds_item_text_to_an_html_sink(self) -> None:
        """The script runs in a minimal DOM that notes every use of innerHTML, outerHTML, insertAdjacentHTML,
        setAttribute and document.write."""
        with tempfile.TemporaryDirectory() as td:
            html = self._page(td)
            script = html.split("<script>")[-1].split("</script>")[0]
            harness = pathlib.Path(td) / "harness.js"
            harness.write_text(PAGE_HARNESS_HEAD + script + PAGE_HARNESS_TAIL, encoding="utf-8")
            proc = subprocess.run(["node", str(harness)], capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        result = json.loads(proc.stdout)
        self.assertEqual(result["sinks"], [])
        self.assertFalse(result["pwned"])
        self.assertEqual(result["cards"], 2)
        self.assertIn('Pick DB <img src=x onerror="alert(1)">', result["texts"])


class TestDecisionsServerLauncher(DecisionServersCase):
    def _answer(self, url: str, item: str) -> int:
        origin, token = url.split("/decisions?token=")
        headers = {"Content-Type": "application/json", "Origin": origin, "X-Overseer-Token": token}
        req = urllib.request.Request(f"{origin}/api/answers/{item}", data=b'{"option": "a"}', method="POST", headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=2) as resp:
                return int(resp.status)
        except urllib.error.HTTPError as exc:
            return int(exc.code)

    def test_each_repo_gets_its_own_server_one_after_the_other(self) -> None:
        """Both repositories have the same port configured. A repository that is asked for again, even through
        a link, keeps its server, and a port that another program uses is skipped."""
        other = socket.socket()
        other.bind(("127.0.0.1", self.base))
        other.listen(8)  # another program, on the first port
        try:
            repo_a, repo_b = self.make_repo("A"), self.make_repo("B")
            url_a = ensure_decisions_server(repo_a, port=self.base)
            url_b = ensure_decisions_server(repo_b, port=self.base)
            self.assertNotEqual(url_a, url_b)
            self.assertNotIn(f":{self.base}/", url_a)
            self.assertIn("MARKER-A", self.fetch(url_a))
            page_b = self.fetch(url_b)
            self.assertIn("MARKER-B", page_b)
            self.assertNotIn("MARKER-A", page_b)
            self.assertEqual(self._answer(url_b, "id-B"), 200)
            self.assertEqual(self._answer(url_a, "id-B"), 404)
            self.assertTrue((repo_b / ".overseer" / "answers.json").is_file())
            self.assertFalse((repo_a / ".overseer" / "answers.json").exists())
            self.assertEqual(ensure_decisions_server(repo_a, port=self.base), url_a)
            link = self.root / "link-to-A"
            link.symlink_to(repo_a)
            self.assertEqual(ensure_decisions_server(link, port=self.base), url_a)
        finally:
            other.close()

    def test_modules_in_the_target_repository_are_not_imported_by_the_server(self) -> None:
        """socketserver.py, json.py, overseer/, sitecustomize.py...: Overseer runs from inside the
        repository."""
        repo = self.make_repo("C")
        marker = self.root / "imported-from-repo.txt"
        payload = f"import pathlib\npathlib.Path({str(marker)!r}).open('a').write(__name__ + '\\n')\n"
        names = ("socketserver", "json", "types", "random", "string", "email", "html", "http", "overseer", "socket", "argparse", "datetime", "urllib", "subprocess", "sitecustomize", "usercustomize")
        for name in names:
            (repo / f"{name}.py").write_text(payload, encoding="utf-8")
        (repo / "overseer").mkdir()
        (repo / "overseer" / "__init__.py").write_text(payload, encoding="utf-8")
        (repo / "overseer" / "decisions.py").write_text(payload, encoding="utf-8")
        old_cwd = os.getcwd()
        os.chdir(repo)
        try:
            url = ensure_decisions_server(repo, port=self.base)
        finally:
            os.chdir(old_cwd)
        self.assertIn("MARKER-C", self.fetch(url))
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
