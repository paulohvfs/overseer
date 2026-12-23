"""What the decisions page does in a browser: it offers, and gets accepted, every option format the store takes,
a text field for a decision without options, and only answers what it shows."""

from __future__ import annotations

import http.client
import http.server
import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from typing import Any, Dict, List, Optional, Sequence, Tuple

from overseer.decisions import BUILTIN_HTML_TEMPLATE, DecisionStore, _make_handler, render_decisions_html

TOKEN = "token-shown-in-the-terminal"

# A browser just big enough for the page's scripts: it renders, fills the text fields with TYPED, clicks in turn
# the buttons named in CLICK (null: every one), and prints what the buttons say, which ones are marked as
# chosen, the requests the clicks sent, what the text fields showed at the start and at the end, and what the
# tab keeps for the next page of the same address.
HARNESS = r"""
globalThis.window = globalThis;
globalThis.location = new URL('http://127.0.0.1:4789/decisions' + __QUERY__);
const kept = __KEPT__;
Object.defineProperty(globalThis, 'sessionStorage', { get() {
  if (!kept) throw new Error('storage is blocked');
  return { getItem: (key) => kept[key] ?? null, setItem: (key, value) => { kept[key] = value; } };
} });
// Node has no page address to complete '/api/...' with.
const NodeRequest = Request;
globalThis.Request = class extends NodeRequest {
  constructor(input, init) { super(input instanceof NodeRequest ? input : new URL(input, location), init); }
};
globalThis.XMLHttpRequest = class {
  open(method, url) { Object.assign(this, { method, url: new URL(url, location).href, headers: {} }); }
  setRequestHeader(name, value) { this.headers[name.toLowerCase()] = value; }
  send(body) { requests.push({ url: this.url, headers: this.headers, body }); }
};
const node = (tag) => ({
  tag, className: '', textContent: '', children: [], on: {},
  appendChild(child) { this.children.push(child); },
  replaceChildren() { this.children = []; },
  addEventListener(name, run) { this.on[name] = run; },
});
const nodes = { root: node('div'), msg: node('div') };
globalThis.document = {
  baseURI: location.href,
  getElementById: (id) => nodes[id],
  createElement: node,
  createTextNode: (text) => ({ ...node('#text'), textContent: text }),
};
const text = (n) => n.textContent + n.children.map(text).join('');
const find = (n, tag) => (n.tag === tag ? [n] : n.children.flatMap((child) => find(child, tag)));
const fields = () => find(nodes.root, 'textarea').map((n) => n.value);
const requests = [];
globalThis.fetch = async (input, init) => {
  const sent = new Request(input, init);
  if (sent.method === 'POST') requests.push({ url: sent.url, headers: Object.fromEntries(sent.headers), body: await sent.text() });
  return { ok: true, json: async () => ({ ok: true, answers: __ANSWERS__ }) };
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
__SCRIPT__
(async () => {
  await settle();
  const shown = find(nodes.root, 'button');
  const cards = nodes.root.children.length;
  const recorded = fields();
  const typed = __TYPED__;
  find(nodes.root, 'textarea').forEach((n, i) => { if (i in typed) { n.value = typed[i]; n.on.input(); } });
  const click = __CLICK__;
  for (const button of shown) {
    if (!click || click.includes(text(button))) { button.on.click(); await settle(); }
  }
  console.log(JSON.stringify({
    cards,
    labels: shown.map(text),
    chosen: shown.filter((b) => b.className.includes('chosen')).map(text),
    requests,
    recorded,
    left: fields(),
    kept,
  }));
})();
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageOptionsCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name) / ".overseer"
        self.root.mkdir()
        self.store = DecisionStore(pathlib.Path(td.name))

    def _items(self, items: List[Dict[str, Any]]) -> None:
        (self.root / "decisions.json").write_text(json.dumps(items), encoding="utf-8")

    def _open_page(
        self,
        items: List[Dict[str, Any]],
        typed: Sequence[str] = (),
        click: Optional[List[str]] = None,
        *,
        query: str = f"?token={TOKEN}",
        kept: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        self._items(items)
        script = "\n".join(re.findall(r"<script>(.*?)</script>", render_decisions_html(self.store), re.S))
        values = {"ANSWERS": self.store.load_answers(), "TYPED": typed, "CLICK": click, "QUERY": query, "KEPT": kept}
        code = HARNESS
        for name, value in values.items():
            code = code.replace(f"__{name}__", json.dumps(value))
        code = code.replace("__SCRIPT__", script)
        proc = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        return json.loads(proc.stdout)

    def _send(self, request: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Sends a request of the page to a real server, the way the page made it."""
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.store, TOKEN))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            conn.request("POST", urllib.parse.urlsplit(request["url"]).path, body=request["body"].encode("utf-8"), headers=request["headers"])
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()
            server.shutdown()
            server.server_close()

    def _recorded_by(self, requests: List[Dict[str, Any]], item_id: str = "theme", field: str = "option") -> List[str]:
        """What each request of the page recorded."""
        recorded = []
        for request in requests:
            status, reply = self._send(request)
            self.assertEqual(status, 200, reply)
            recorded.append(self.store.load_answers()[item_id][field])
        return recorded

    def test_plain_text_options_are_shown_and_can_be_picked(self) -> None:
        for key in ("options", "opcoes"):
            with self.subTest(key=key):
                page = self._open_page([{"id": "theme", key: ["dark", "light"]}])
                self.assertEqual(page["labels"], ["dark", "light"])
                self.assertEqual(self._recorded_by(page["requests"]), ["dark", "light"])

    def test_options_with_id_and_text_keep_working(self) -> None:
        for key, text_key in (("options", "text"), ("opcoes", "texto")):
            with self.subTest(key=key):
                page = self._open_page([{"id": "theme", key: [{"id": "a", text_key: "Dark"}, {"id": "b"}]}])
                self.assertEqual(page["labels"], ["a — Dark", "b"])
                self.assertEqual(self._recorded_by(page["requests"]), ["a", "b"])

    def test_options_that_are_numbers_or_booleans_can_be_picked(self) -> None:
        for options in ([0, 2, True, False], [{"id": 0}, {"id": 2}, {"id": True}, {"id": False}]):
            with self.subTest(options=options):
                page = self._open_page([{"id": "theme", "options": options}])
                self.assertEqual(page["labels"], ["0", "2", "true", "false"])
                self.assertEqual(self._recorded_by(page["requests"]), ["0", "2", "true", "false"])

    def test_the_recorded_option_is_marked(self) -> None:
        for options, picked in ((["dark", "light"], "light"), ([1, 2], "2"), ([{"id": 1}, {"id": 2}], "2")):
            with self.subTest(options=options):
                self._open_page([{"id": "theme", "options": options}])
                self.store.answer("theme", picked)
                page = self._open_page([{"id": "theme", "options": options}])
                self.assertEqual(page["chosen"], [picked])

    def test_options_that_are_not_a_list_do_not_hide_the_other_decisions(self) -> None:
        page = self._open_page([{"id": "name", "options": 5}, {"id": "city", "options": "any"}, {"id": "theme", "options": ["dark"]}])
        self.assertEqual(page["cards"], 3)
        self.assertEqual(page["labels"], ["Save answer", "Save answer", "dark"])

    def test_a_decision_without_options_is_answered_in_writing(self) -> None:
        for item in ({"id": "name"}, {"id": "name", "options": []}, {"id": "name", "options": "any"}):
            with self.subTest(item=item):
                page = self._open_page([item], typed=["Ana & <b>co</b>\nsecond line"])
                self.assertEqual(self._recorded_by(page["requests"], "name", "note"), ["Ana & <b>co</b>\nsecond line"])
                self.assertIn("Ana & <b>co</b>", self.store.summary_for_prompt())

    def test_what_was_written_is_shown_again(self) -> None:
        for option, note, shown in (("", "Ana Maria", "Ana Maria"), ("Ana", "", "Ana"), ("Ana", "Maria", "Ana Maria")):
            with self.subTest(option=option, note=note):
                self._open_page([{"id": "name"}])
                self.store.answer("name", option, note)
                self.assertEqual(self._open_page([{"id": "name"}])["recorded"], [shown])

    def test_answering_another_decision_does_not_erase_what_is_being_written(self) -> None:
        items = [{"id": "name"}, {"id": "theme", "options": ["dark"]}]
        page = self._open_page(items, typed=["half a sen"], click=["dark"])
        self.assertEqual([r["url"] for r in page["requests"]], ["http://127.0.0.1:4789/api/answers/theme"])
        self.assertEqual(page["left"], ["half a sen"])

    def test_text_that_was_saved_gives_way_to_what_is_recorded(self) -> None:
        self._open_page([{"id": "name"}])
        self.store.answer("name", "", "recorded")
        self.assertEqual(self._open_page([{"id": "name"}], typed=["typed"])["left"], ["recorded"])

    def test_a_long_text_fits_in_a_request(self) -> None:
        limit = int(re.search(r"maxLength = (\d+)", BUILTIN_HTML_TEMPLATE)[1])  # type: ignore[index]
        page = self._open_page([{"id": "name"}], typed=["\u20ac" * limit])
        self.assertEqual(self._recorded_by(page["requests"], "name", "note"), ["\u20ac" * limit])

    def test_options_without_an_id_are_shown_and_can_be_picked(self) -> None:
        options = [{"label": "Redis", "description": "fast"}, {"name": "SQS"}, {"value": 3, "label": "Three"}, {"cost": 1}]
        page = self._open_page([{"id": "queue", "options": options}])
        self.assertEqual(page["labels"], ["Redis — fast", "SQS", "3 — Three", '{"cost": 1}'])
        self.assertEqual(self._recorded_by(page["requests"], "queue"), ["Redis", "SQS", "3", '{"cost": 1}'])

    def test_a_click_on_a_question_that_changed_is_not_an_answer_to_the_new_one(self) -> None:
        shown = {"id": "D1", "title": "Rename the flag?", "context": "Before 1.0", "options": [{"id": "A", "text": "Yes"}]}
        for change in ({"title": "Drop the users table?"}, {"context": "After 1.0"}, {"options": [{"id": "A", "text": "No"}]}):
            with self.subTest(change=change):
                page = self._open_page([shown, {"id": "D2", "options": ["ok"]}])
                self._items([{**shown, **change}, {"id": "D2", "options": ["ok"], "priority": "high"}])
                first, second = page["requests"]
                status, reply = self._send(first)
                self.assertEqual((status, reply["error"]), (409, "changed_question"))
                self.assertIn("Reload the page", reply["message"])
                self.assertEqual(self.store.load_answers(), {})
                self.assertEqual(self._recorded_by([second], "D2"), ["ok"])
                self.store.answers_path.unlink()

    def test_the_tab_can_answer_after_it_loses_the_token_from_its_address(self) -> None:
        items = [{"id": "theme", "options": ["dark"]}]
        first = self._open_page(items, kept={})
        again = self._open_page(items, query="", kept=first["kept"])
        self.assertEqual(self._recorded_by(again["requests"]), ["dark"])
        self.assertEqual(self._send(self._open_page(items, query="", kept={})["requests"][0])[0], 403)

    def test_a_custom_template_needs_no_code_for_the_token(self) -> None:
        url, sent = "'/api/answers/theme'", "JSON.stringify({option: 'dark'})"
        calls = {
            "fetch": f"fetch({url}, {{method: 'post', headers: {{'Content-Type': 'application/json'}}, body: {sent}}});",
            "Request": f"fetch(new Request({url}, {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: {sent}}}));",
            "XMLHttpRequest": f"const x = new XMLHttpRequest(); x.open('POST', {url}); x.setRequestHeader('Content-Type', 'application/json'); x.send({sent});",
        }
        for name, call in calls.items():
            for doctype in ("<!-- mine -->\n<!DOCTYPE html>\n", ""):
                with self.subTest(call=name, doctype=doctype):
                    (self.root / "template.html").write_text(f"{doctype}<p>__DATE__</p><script>{call}</script>", encoding="utf-8")
                    page = self._open_page([{"id": "theme", "options": ["dark"]}])
                    self.assertTrue(render_decisions_html(self.store).startswith(doctype.strip()))
                    self.assertEqual(self._recorded_by(page["requests"]), ["dark"])

    def test_the_token_goes_to_no_other_server(self) -> None:
        post = "{method: 'POST', body: '{}'}"
        call = f"fetch('http://127.0.0.1:3000/api/answers/theme', {post}); fetch('http://localhost:4789/x', {post}); fetch('/api/answers', {post});"
        (self.root / "template.html").write_text(f"<script>{call}</script>", encoding="utf-8")
        page = self._open_page([])
        self.assertEqual([TOKEN in r["headers"].values() for r in page["requests"]], [False, False, True])


if __name__ == "__main__":
    unittest.main()
