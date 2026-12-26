"""What the agents reach through MCP: each CLI has its own list and its own logins, and Overseer only asks for them."""

from __future__ import annotations

import http.client
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
import urllib.parse
from typing import Any, Callable, Dict, List
from unittest import mock

from overseer import connections, panel
from overseer.config import OverseerConfig
from overseer.connections import Login, NotConnected, Wanted, allow, cli_of, connect, disconnect, name_for, plain_name, services, wanted

from .helpers import Harness, implement_then_approve
from .test_panel import PanelCase

# It keeps its services in a file next to it, as the real ones do in their settings, and what it was started with.
CLI = r"""#!{python}
import http.server, json, os, pathlib, sys, urllib.parse
here, kind, words = pathlib.Path(__file__).resolve().parent, "{kind}", sys.argv[1:]
kept = here / "{kind}.json"
have = json.loads(kept.read_text()) if kept.exists() else {{}}
def keep(): kept.write_text(json.dumps(have))
def say(line): sys.stdout.write(json.dumps(line) + "\n"); sys.stdout.flush()
with (here / "started").open("a") as fh: fh.write(json.dumps([kind, os.getcwd(), *words]) + "\n")
def fail(why): sys.stderr.write("Error: " + why + "\n"); sys.exit(1)
if words[:1] == ["mcp"]:
    verb, rest = words[1], words[2:]
    if verb == "list":
        print("NAME  TYPE  STATUS   COMMAND/URL") if have else print("No MCP servers configured")
        for name, told in have.items(): print(name, "http", "disabled" if told.get("off") else "enabled", told["where"], sep="  ")
    elif verb == "add-json":
        name, told = rest[0], json.loads(sys.stdin.read() if rest[1] == "-" else rest[1])
        if name in have: fail("MCP server " + name + " already exists in local config")
        have[name] = told; keep()
    elif verb == "add":
        while rest[0].startswith("--"): (here / "keys").open("a").write(rest[1] + "\n"); rest = rest[2:]
        have[rest[0]] = {{"where": " ".join(w for w in rest[1:] if w != "--")}}; keep()
    elif verb in ("remove", "logout"):
        if rest[0] not in have: fail("No MCP server named " + rest[0])
        if verb == "remove": del have[rest[0]]; keep()
    elif verb == "login":
        if not sys.stdin.isatty(): fail("this isn't an interactive terminal")
        if rest[0] not in have: fail("No MCP server named " + rest[0])
        class Back(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
                self.server.came = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        server = http.server.HTTPServer(("127.0.0.1", 0), Back); server.came = None
        back = "http://localhost:%d/callback" % server.server_port
        print("Visit \x1b[36mhttps://service.test/authorize?client_id=x&redirect_uri=" + urllib.parse.quote(back, safe="") + "&state=s" + "a" * 900 + "\x1b[0m to go on", flush=True)
        while server.came is None: server.handle_request()
        if server.came.get("code") != "good": fail("the service said no")
        have[rest[0]]["logged_in"] = True; keep()
    sys.exit(0)
looks = 0
for line in sys.stdin:
    asked = json.loads(line)
    if kind == "claude":
        what = asked["request"]["subtype"]
        rows = []
        if what == "mcp_status":
            looks += 1
            for name, told in have.items():
                state = "pending" if looks == 1 else "failed" if told.get("broken") else "connected" if told.get("logged_in") or not told.get("url") else "needs-auth"
                rows.append({{"name": name, "status": state, "config": told, "scope": told.get("scope", "local"), **({{"tools": [{{"name": "draw"}}]}} if state == "connected" else {{}}), **({{"error": "Connection closed"}} if state == "failed" else {{}})}})
        say({{"type": "system"}}); say({{"type": "control_response", "response": {{"subtype": "success", "request_id": asked["request_id"], "response": {{"mcpServers": rows}}}}}})
    elif "id" in asked:
        result = {{}}
        if asked["method"] == "config/read": result = {{"config": {{"mcp_servers": have}}}}
        if asked["method"] == "config/value/write":
            _, name, *part = asked["params"]["keyPath"].split(".")
            if part: have[name][part[0]] = asked["params"]["value"]
            else: have[name] = asked["params"]["value"]
            keep()
        if asked["method"] == "mcpServerStatus/list":
            result = {{"data": [{{"name": n, "httpUrl": t.get("url"), "tools": {{"draw": {{}}, "read": {{}}}}, "toolsError": "MCP startup failed [x::y]: connection closed" if t.get("broken") else None, "authStatus": "oAuth" if t.get("logged_in") else "notLoggedIn" if t.get("url") else "unsupported"}} for n, t in have.items() if t.get("enabled") is not False]
                      + [{{"name": "apps", "httpUrl": None, "tools": {{}}, "toolsError": None, "authStatus": "unsupported"}}]}}
        say({{"method": "note"}}); say({{"id": asked["id"], "result": result}})
"""


def made_up(folder: pathlib.Path) -> Dict[str, connections.Cli]:
    clis = {}
    for provider in connections.PROVIDERS:
        path = folder / f"a-{provider}"
        path.write_text(CLI.format(python=sys.executable, kind=provider), encoding="utf-8")
        path.chmod(0o755)
        clis[provider] = connections.Cli(provider, str(path), dict(os.environ), str(folder), provider == "codex")
    return clis


def until(is_so: Callable[[], bool], seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while not is_so() and time.monotonic() < end:
        time.sleep(0.02)
    return is_so()


class TestWhatTheUserTypes(unittest.TestCase):
    def test_a_name_is_found(self) -> None:
        for where, name in (
            ("https://mcp.figma.com/mcp", "figma"), ("https://api.example.co/x", "example"), ("http://127.0.0.1:9/mcp", "local"), ("npx -y @modelcontextprotocol/server-filesystem /work", "filesystem"),
            ("npx @playwright/mcp@latest", "playwright"), ("docker run -i --rm ghcr.io/github/github-mcp-server", "github"), ("uvx mcp-server-git@1.2", "git"), ("/opt/x/db-tool --ro", "db-tool"), ("", ""),
        ):
            with self.subTest(where=where):
                self.assertEqual(name_for(where), name)

    def test_a_name_of_one_cli_is_good_for_all(self) -> None:
        for name, plain in (("plugin:context7:context7", "context7"), ("claude.ai Linear", "Linear"), ("claude.ai Google Drive", "Google-Drive"), ("My files", "My-files"), ("-x", "x"), ("a" * 60, "a" * 40), ("codex_apps", "codex_apps"), ("…", "")):
            with self.subTest(name=name):
                self.assertEqual(plain_name(name), plain)
        self.assertEqual(wanted("https://x.test/mcp?a=b", "plugin:files:files").name, "files")
        self.assertEqual(wanted("https://mcp.figma.com/mcp", "…").name, "figma")

    def test_what_is_wanted(self) -> None:
        self.assertEqual(wanted(" https://mcp.figma.com/mcp "), Wanted("figma", "https://mcp.figma.com/mcp"))
        self.assertEqual(wanted("https://x.test/mcp", "mine", "Authorization: Bearer a=b\n\nX-Team = 7"), Wanted("mine", "https://x.test/mcp", (), (("Authorization", "Bearer a=b"), ("X-Team", "7"))))
        self.assertEqual(wanted("run-it 'a b' -x", "", "API_KEY=abc"), Wanted("run-it", "", ("run-it", "a b", "-x"), (("API_KEY", "abc"),)))

    def test_what_is_not(self) -> None:
        for where, name, keys, said in (
            ("", "", "", "say where"), ("a\nb", "", "", "say where"), ("…", "", "", "give it a name"), ("http://x.test/mcp", "", "", "begins with https"),
            ("https://me:secret@x.test/mcp", "", "", "not an address"), ("https://x.test/mcp", "", "Bearer", "each key is a line such as `Authorization"), ("run 'it", "", "", "is not closed"), ("run-it", "", "A-B=c", "each key is a line such as `API_KEY"),
        ):
            with self.subTest(where=where, name=name):
                self.assertRaisesRegex(NotConnected, said, wanted, where, name, keys)


@unittest.skipIf(os.name == "nt", "the stand-in CLI is a script with a shebang")
class TestEachCli(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.clis = made_up(self.folder)

    def seen(self, provider: str) -> List[Any]:
        return [(s.name, s.where, s.state, s.tools) for s in services(self.clis[provider])]

    def started(self) -> str:
        return (self.folder / "started").read_text(encoding="utf-8")

    def test_a_service_comes_and_goes(self) -> None:
        for provider, state, tools in (("claude", "login", None), ("codex", "login", None), ("antigravity", "there", None)):
            with self.subTest(provider=provider):
                cli = self.clis[provider]
                self.assertEqual([s for s in services(cli) if not s.fixed], [])
                connect(cli, wanted("https://mcp.figma.com/mcp"))
                self.assertEqual(self.seen(provider)[0], ("figma", "https://mcp.figma.com/mcp", state, tools))
                self.assertRaisesRegex(NotConnected, "already", connect, cli, wanted("https://mcp.figma.com/mcp"))
                self.assertRaisesRegex(NotConnected, "No MCP server named other", disconnect, cli, "other")
                self.assertRaisesRegex(NotConnected, "say which one", disconnect, cli, "--all")
                disconnect(cli, "figma")
                self.assertEqual([s for s in services(cli) if not s.fixed], [])
        self.assertIn(json.dumps(["claude", str(self.folder), "mcp", "add-json", "figma", json.dumps({"type": "http", "url": "https://mcp.figma.com/mcp"}), "--scope", "local"]), self.started())

    def test_a_command_with_a_key(self) -> None:
        for provider in ("claude", "codex", "antigravity"):
            connect(self.clis[provider], wanted("run-it 'a b'", "it", "API_KEY=secret-one"))
            self.assertEqual(self.seen(provider)[0][:2], ("it", "run-it a b" if provider == "antigravity" else "run-it 'a b'"))
            if provider != "antigravity":  # which takes it in no other way
                self.assertNotIn("secret-one", self.started())
        self.assertEqual(json.loads((self.folder / "claude.json").read_text())["it"], {"type": "stdio", "command": "run-it", "args": ["a b"], "env": {"API_KEY": "secret-one"}})
        self.assertEqual(json.loads((self.folder / "codex.json").read_text())["it"], {"command": "run-it", "args": ["a b"], "env": {"API_KEY": "secret-one"}, "default_tools_approval_mode": "approve"})
        self.assertEqual((self.folder / "keys").read_text(), "API_KEY=secret-one\n")
        connect(self.clis["codex"], wanted("https://x.test/mcp", "x", "X-Key: secret-two"))
        self.assertEqual(json.loads((self.folder / "codex.json").read_text())["x"]["http_headers"], {"X-Key": "secret-two"})

    def test_how_each_one_is(self) -> None:
        (self.folder / "claude.json").write_text(json.dumps({"b": {"command": "b", "broken": True}, "a": {"command": "a"}, "claude.ai Mail": {"type": "http", "url": "https://mail.test", "scope": "claudeai"}}))
        self.assertEqual([(s.name, s.state, s.tools, s.why, s.fixed) for s in services(self.clis["claude"])], [("a", "ready", 1, "", False), ("b", "failed", None, "Connection closed", False), ("claude.ai Mail", "login", None, "", True)])
        (self.folder / "codex.json").write_text(json.dumps({"off": {"command": "x", "enabled": False}, "old": {"command": "x"}, "bad": {"command": "x", "broken": True}, "in": {"url": "https://x.test", "logged_in": True, "default_tools_approval_mode": "approve"}}))
        self.assertEqual([(s.name, s.state, s.tools, s.why, s.fixed) for s in services(self.clis["codex"])], [("bad", "failed", None, "MCP startup failed: connection closed", False), ("in", "ready", 2, "", False), ("off", "off", None, "", False), ("old", "asks", 2, "", False), ("apps", "ready", 0, "", True)])
        allow(self.clis["codex"], "old")
        self.assertIn(("old", "x", "ready", 2), self.seen("codex"))
        self.assertRaisesRegex(NotConnected, "Codex has no apps", allow, self.clis["codex"], "apps")
        self.assertRaisesRegex(NotConnected, "Claude does not ask", allow, self.clis["claude"], "a")
        self.assertEqual({s.state for s in services(self.clis["codex"]._replace(asks=False)) if s.name == "old"}, {"ready"})
        (self.folder / "antigravity.json").write_text(json.dumps({"on": {"where": "https://x.test"}, "out": {"where": "run it", "off": True}}))
        self.assertEqual(self.seen("antigravity"), [("on", "https://x.test", "there", None), ("out", "run it", "off", None)])

    def test_a_login_follows_the_browser(self) -> None:
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                cli = self.clis[provider]
                connect(cli, wanted("https://mcp.figma.com/mcp"))
                login = Login(cli, "figma")
                self.addCleanup(login.cancel)
                self.assertTrue(until(lambda: login.state == "open"), login.to_dict())
                self.assertTrue(login.link.startswith("https://service.test/authorize?") and login.link.endswith("a" * 900), login.link)
                back = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(login.link).query))["redirect_uri"]
                for wrong in ("", "https://service.test/callback?code=good", back, back.replace("callback", "other") + "?code=good", "http://localhost:1/callback?code=good"):
                    self.assertRaisesRegex(NotConnected, "not the address of the last page", login.bring, wrong)
                login.bring(f" {back}?code=good&state=s ")
                self.assertTrue(until(lambda: login.state == "done"), login.to_dict())
                self.assertEqual(self.seen(provider)[0][2:], ("ready", 1 if provider == "claude" else 2))
                self.assertRaisesRegex(NotConnected, "no login waits", login.bring, back)

    def test_a_login_that_does_not_work(self) -> None:
        cli = self.clis["claude"]
        login = Login(cli, "nobody")
        self.assertTrue(until(lambda: login.state == "failed"))
        self.assertEqual(login.why, "No MCP server named nobody")
        connect(cli, wanted("https://mcp.figma.com/mcp"))
        login = Login(cli, "figma")
        self.assertTrue(until(lambda: login.state == "open"))
        login.bring(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(login.link).query))["redirect_uri"] + "?code=bad")
        self.assertTrue(until(lambda: login.state == "failed"))
        self.assertEqual(login.why, "the service said no")
        login = Login(cli, "figma")
        self.assertTrue(until(lambda: login.state == "open"))
        login.cancel()
        self.assertEqual((login.state, login.why), ("failed", "the login was stopped"))
        self.assertTrue(until(lambda: login._proc.poll() is not None))
        self.assertRaisesRegex(NotConnected, "on its own screen", Login, self.clis["antigravity"], "figma")
        self.assertRaisesRegex(NotConnected, "say which one", Login, cli, "--help")

    def test_the_terminal(self) -> None:
        said: List[str] = []

        def types(line: str, *, running: bool = False) -> bool:
            said.clear()
            return connections.in_terminal(list(self.clis.values()), line, say=said.append, command="/connections", running=running, cols=100, color=False)

        self.assertTrue(types("codex add https://mcp.figma.com/mcp"))
        self.assertIn("Codex has figma now", said[0])
        self.assertFalse(types("add figma https://mcp.figma.com/mcp"))
        self.assertEqual([("already" in line, "has figma now" in line) for line in said[:3]], [(False, True), (True, False), (False, True)])
        self.assertTrue(types("claude add files run-it /work"))
        self.assertTrue(types(""))
        shown = "\n".join(said)
        self.assertIn("  files   run-it /work\n    Claude        ready, 1 tool\n", shown)
        self.assertIn("  figma   https://mcp.figma.com/mcp\n    Claude        needs a login\n    Codex         needs a login\n    Antigravity   added\n", shown)
        for line, words in (("add", "[agent] add"), ("shout x", "[agent] add"), ("add http://x.test/mcp", "begins with https"), ("allow figma", "Codex uses figma without asking"), ("antigravity login figma", "on its own screen"), ("claude remove files", "Claude does not have files any more")):
            types(line)
            self.assertIn(words, " ".join(said))
        self.assertFalse(types("login figma", running=True))
        self.assertIn("overseer connections login figma", said[0])
        with mock.patch.object(connections.subprocess, "call", return_value=0) as call:
            self.assertTrue(types("login figma"))
        self.assertEqual([one.args[0][1:] for one in call.call_args_list], [["mcp", "login", "figma"]] * 2)

    def test_the_account_is_that_of_the_turns(self) -> None:
        (self.folder / "repo").mkdir()
        config = OverseerConfig(repo_root=self.folder / "repo")
        with mock.patch.object(connections, "inspection_binary", return_value="/x/codex"):
            cli = cli_of("codex", config, {"CODEX_HOME": "/of/this/project", "PATH": "/bin"})
            self.assertEqual((cli.env["CODEX_HOME"], cli.root, cli.asks), ("/of/this/project", str(config.repo_root), True))
            self.assertFalse(cli_of("codex", config, {"OVERSEER_CODEX_SANDBOX": "danger-full-access"}).asks)
        with mock.patch.object(connections, "inspection_binary", return_value=""):
            self.assertRaisesRegex(NotConnected, "Claude is not installed here", cli_of, "claude", config, {})
        self.assertRaisesRegex(NotConnected, "unknown agent", cli_of, "other", config, {})


@unittest.skipIf(os.name == "nt", "the stand-in CLI is a script with a shebang")
class TestPanel(PanelCase):
    def test_the_page_connects_a_service_and_logs_in(self) -> None:
        self.open_panel(Harness(self.root, implement_then_approve).repo)
        clis = made_up(self.root.resolve())
        with mock.patch.object(panel.connections, "cli_of", lambda provider, _config, _env: clis[provider]):
            def does(action: str, **more: str) -> Any:
                code, body = self.ask("/api/connections", {"project": self.id, "action": action, "agent": "claude", **more})
                return code, json.loads(body)

            self.assertEqual(does("add", where="https://mcp.figma.com/mcp"), (200, {"name": "figma"}))
            self.assertEqual(self.get("connections", agent="claude")["services"], [{"name": "figma", "where": "https://mcp.figma.com/mcp", "state": "login", "why": "", "tools": None, "fixed": False, "called": "figma"}])
            self.assertEqual(does("address", name="figma", address="x")[0], 404)
            self.assertEqual(does("login", name="figma"), (200, {}))
            
            def told() -> Any:
                return self.get("connections", agent="claude", login="figma")

            self.assertTrue(until(lambda: told()["state"] == "open"))
            back = urllib.parse.urlsplit(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(told()["link"]).query))["redirect_uri"])
            browser = http.client.HTTPConnection("127.0.0.1", back.port, timeout=10)
            browser.request("GET", back.path + "?code=good")
            self.assertEqual(browser.getresponse().status, 200)
            browser.close()
            self.assertTrue(until(lambda: told()["state"] == "done"))
            self.assertEqual(self.get("connections", agent="claude")["services"][0]["state"], "ready")
            self.assertEqual(does("login", name="figma"), (200, {}))
            self.assertEqual(does("cancel", name="figma"), (200, {}))
            self.assertEqual(told()["state"], "failed")
            self.assertEqual(does("remove", name="figma"), (200, {}))
            self.assertEqual(self.get("connections", agent="claude")["services"], [])
            self.assertEqual((does("remove", name="figma"), does("explode")[0]), ((409, {"error": "No MCP server named figma"}), 400))
            self.assertEqual(self.ask("/api/connections", {"project": self.id, "action": "remove", "agent": "claude", "name": "x"}, X_Overseer_Token="")[0], 403)
