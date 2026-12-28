"""A stand-in for OpenCode 2.5: what it prints for the commands that Overseer uses. The tests run it as `opencode`, with a
folder in FAKE_OPENCODE where `usage`, `events` and `models` say what it tells, and `stays` for how long it is there after
the events, before those of `after`."""

import base64
import http.server
import json
import os
import pathlib
import sys
import time

here, words = pathlib.Path(os.environ["FAKE_OPENCODE"]), sys.argv[1:]
with (here / "calls").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"words": words, "cwd": os.getcwd(), "env": {k: v for k, v in os.environ.items() if k.startswith("OPENCODE_") and k != "OPENCODE_PASSWORD"}}) + "\n")


def kept(name, default):
    path = here / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


config = pathlib.Path(os.environ["HOME"]) / ".config" / "opencode" / "opencode.json"
if words[0] == "run":
    code = kept("exit", 0)
    for event in kept("events", []):
        print(json.dumps(event), flush=True)
    time.sleep(kept("stays", 0))  # as for a command that its agent left running
    for event in kept("after", []):
        print(json.dumps(event), flush=True)
    sys.exit(code)
if words[0] == "api":
    print(json.dumps({"location": {"directory": "/"}, "data": kept("usage", None)}))
if words[:2] == ["auth", "list"]:
    print("Anthropic  other@example.com  stored\nOpenCode   me@example.com     stored")
if words[:2] == ["mcp", "add"]:
    data = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    rest, keys, url = words[2:], {}, ""
    while rest and rest[0].startswith("--") and rest[0] != "--":
        flag = rest.pop(0)
        if flag == "--url":
            url = rest.pop(0)
        elif flag != "--global":
            name, _, value = rest.pop(0).partition("=")
            keys[name] = value
    told = {"type": "remote", "url": url, "headers": keys} if url else {"type": "local", "command": rest[2:], "environment": keys}
    data.setdefault("mcp", {}).setdefault("servers", {})[rest[0]] = told
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(data), encoding="utf-8")
if words[0] == "serve":
    began, right = time.monotonic(), "Basic " + base64.b64encode(f"opencode:{os.environ['OPENCODE_PASSWORD']}".encode()).decode()

    class Answers(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            mine, age = self.headers.get("Authorization") == right, time.monotonic() - began
            rows = kept("models", []) if self.path == "/api/model" else []
            if self.path == "/api/mcp":
                servers = json.loads(config.read_text(encoding="utf-8"))["mcp"]["servers"] if config.exists() else {}
                rows = [{"name": name, "status": {"status": "pending"} if age < 0.6 else kept("states", {}).get(name, {"status": "connected"})} for name in servers]
                rows += [{"name": "of-the-project", "status": {"status": "connected"}}] if kept("project", False) else []
            body = json.dumps({"data": rows if age > 0.3 else []} if mine else {"error": "no"}).encode()  # it has read nothing yet when it begins
            self.send_response(200 if mine else 401)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
    print(f"server listening on http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()
