"""A stand-in for Devin 3000: its server for editors, and what its commands print. The tests run it as `devin`, with a folder
in FAKE_DEVIN where `updates` has what it does in a turn, `breaks` how often it ends without an answer, `ends` how the turn ends, `session` how the start of one does, `silent` how often its
model does not answer, and `stays` for how long it is there after the turn. `screen` has what its own screen shows after `/usage`,
and `menu` what its menu says when somebody types that."""

import json
import os
import pathlib
import sys
import time

here, words = pathlib.Path(os.environ["FAKE_DEVIN"]), sys.argv[1:]


def kept(name, default):
    path = here / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def note(what):
    with (here / "calls").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(what) + "\n")


def tell(what):
    print(json.dumps({"jsonrpc": "2.0", **what}), flush=True)


note({"words": words, "cwd": os.getcwd()})
if words[:2] == ["auth", "status"]:
    print("Logged in (via Devin).\nEmail: me@example.com" if kept("in", True) else "Not logged in.")
if words[:2] == ["models", "list"]:
    print((here / "models").read_text(encoding="utf-8") if (here / "models").exists() else '{"families": []}')
if words[:2] == ["mcp", "list"]:
    print(json.dumps(kept("services", [])))
if words[:1] == ["--process-model=in-process"] and (here / "screen").exists():
    import tty

    tty.setraw(0)
    settings = json.loads(pathlib.Path(words[words.index("--config") + 1]).read_text(encoding="utf-8"))
    note({"screen": settings, "sessions": os.environ["DEVIN_SESSIONS_DIR"], "there": os.listdir(".")})

    def draw(text):
        os.write(1, text.encode("utf-8"))

    draw("\x1b]10;?\x07\x1b[c\x1b[6n")
    typed = b""
    while not typed.endswith(b"R"):  # where the cursor is
        typed += os.read(0, 1)
    draw("\x1b[1mDevin CLI\x1b[0m\r\n\u276d Ask Devin to build features\r\n")
    typed = os.read(0, 6)
    draw(f"\x1b[38;2;108;182;255m/usage\x1b[0m      \r\x1b[92Ctab\r\n\u2503 {(here / 'menu').read_text() if (here / 'menu').exists() else '/usage              Show session usage'}\x1b[K")
    note({"typed": (typed + os.read(0, 1)).decode()})
    draw("\r Fetching account usage\u2026")
    time.sleep(0.05)
    draw((here / "screen").read_text(encoding="utf-8").replace("\n", "\r\n"))
    time.sleep(60)
if words[:1] == ["acp"]:
    for line in sys.stdin:
        asked = json.loads(line)
        if "method" not in asked:
            note({"answer": asked["result"]})
            continue
        method, number = asked["method"], asked["id"]
        note({"asked": method, "given": asked["params"]})
        if method == "session/new" and "error" in kept("session", {}):
            tell({"id": number, **kept("session", {})})
        elif method == "session/new":
            tell({"id": number, "result": {"sessionId": "quiet-otter", "modes": {"currentModeId": "accept-edits"}}})
        elif method == "session/prompt" and (silent := kept("silent", 0)):
            (here / "silent").write_text(str(silent - 1))
            tell({"method": "session/update", "params": {"sessionId": "quiet-otter", "update": {"sessionUpdate": "session_info_update", "title": "Check this"}}})
        elif method == "session/prompt" and (breaks := kept("breaks", 0)):
            (here / "breaks").write_text(str(breaks - 1))
            tell({"id": number, "error": {"code": -32021, "message": "The model ended its turn without a response. Send a message to continue."}})
        elif method == "session/prompt":
            for update in kept("updates", []):
                if "ask" in update:
                    tell({"id": "q1", "method": "session/request_permission", "params": {"sessionId": "quiet-otter", **update["ask"]}})
                    note({"answer": json.loads(sys.stdin.readline()).get("result")})
                else:
                    tell({"method": "session/update", "params": {"sessionId": update.pop("session", "quiet-otter"), "update": update}})
            tell({"id": number, **kept("ends", {"result": {"stopReason": "end_turn"}})})
            time.sleep(kept("stays", 0))
        else:
            tell({"id": number, "result": {}})
