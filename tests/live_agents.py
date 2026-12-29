"""Stand-ins for Claude Code and for the app server of Codex, which take in a message while they work.

`<name>.plan`, next to them, says what one does, a step to a line: `say <text>`, `run <command>`, `hear` (waits for a message,
says that it read it, and keeps it), `deaf` (waits for one, and does not read it), `fail <message>` and `answer <text>`,
where `{heard}` is the last message. Codex has `edit <file>` too, and `look <query>` and `open <url>` for the web: what those
two were is told only at their end. What came in is in `<name>.heard`, one JSON text to a line."""

from __future__ import annotations

import json
import pathlib
import sys
from typing import List

SCRIPT = r'''#!{python}
import json, pathlib, queue, sys, threading, time
here, name, args = pathlib.Path(__file__).resolve().parent, pathlib.Path(__file__).name, sys.argv[1:]
with (here / (name + ".calls")).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\n")
plan = [line.partition(" ")[::2] for line in (here / (name + ".plan")).read_text(encoding="utf-8").splitlines() if line]
lines = queue.Queue()
def listen():
    for line in sys.stdin:
        lines.put(json.loads(line))
    lines.put(None)
threading.Thread(target=listen, daemon=True).start()
def show(**event):
    print(json.dumps(event), flush=True)
def keep(text):
    with (here / (name + ".heard")).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(text) + "\n")
def when():
    return int(time.time() * 1000)
def next_line(wait=20):
    try:
        return lines.get(timeout=wait)
    except queue.Empty:
        sys.exit(9)
heard, count = "", 0

if name == "claude":
    if "stream-json" not in args[args.index("--input-format") + 1:][:1]:
        sys.exit(8)
    first = next_line()
    keep(first["message"]["content"])
    show(type="system", subtype="init", session_id="0a1b2c3d-1111-4222-8333-444455556666")
    show(**first, isReplay=True)
    def says(*blocks):
        show(type="assistant", message={{"content": list(blocks)}}, parent_tool_use_id=None, timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    for word, rest in plan:
        rest = rest.replace("\\n", "\n").replace("{{heard}}", heard)
        count += 1
        if word == "say":
            says({{"type": "text", "text": rest}})
        elif word == "run":
            says({{"type": "tool_use", "id": "t%d" % count, "name": "Bash", "input": {{"command": rest}}}})
            show(type="user", message={{"content": [{{"type": "tool_result", "tool_use_id": "t%d" % count, "is_error": False}}]}})
        elif word in ("hear", "deaf"):
            got = next_line()
            heard = got["message"]["content"]
            keep(heard)
            if word == "hear":
                show(**got, isReplay=True)
        elif word == "fail":
            show(type="result", subtype="error_during_execution", is_error=True, result=rest)
            sys.exit(1)
        elif word == "answer":
            says({{"type": "text", "text": rest}})
            show(type="result", subtype="success", is_error=False, result=rest)
    while next_line() is not None:
        pass
    sys.exit(0)

if args[:1] == ["exec"]:
    pathlib.Path(args[args.index("-o") + 1]).write_text("by exec\nOVERSEER_NEXT: DONE\n", encoding="utf-8")
    keep(args[-1])
    sys.exit(0)
if args != ["app-server"] or (here / "codex.old").exists():
    sys.exit(2)
def answer(asked, **result):
    show(id=asked["id"], result=result)
def notice(method, thread="thread-1", **params):
    show(method=method, params={{"threadId": thread, "turnId": "turn-1", **params}})
def item(kind, ended, at=None, **what):
    notice("item/completed" if ended else "item/started", item={{"type": kind, "id": "i%d" % count, **what}}, **{{"completedAtMs" if ended else "startedAtMs": at or when()}})
asked = next_line(); assert asked["method"] == "initialize"; answer(asked, userAgent="fake")
assert next_line() == {{"method": "initialized"}}
asked = next_line(); assert asked["method"] == "thread/start"; keep(asked["params"])
answer(asked, thread={{"id": "0199-thread-1"}})
notice("thread/started", thread="0199-thread-1")
asked = next_line(); assert asked["method"] == "turn/start"; keep(asked["params"])
answer(asked, turn={{"id": "turn-1", "status": "inProgress"}})
real = notice
def notice(method, **params):
    real(method, thread="0199-thread-1", **params)
for word, rest in plan:
    rest = rest.replace("\\n", "\n").replace("{{heard}}", heard)
    count += 1
    if word in ("say", "answer"):
        item("agentMessage", True, text=rest)
    elif word == "run":
        command = "/bin/zsh -lc '%s'" % rest
        item("commandExecution", False, command=command, status="inProgress")
        item("commandExecution", True, command=command, status="completed", exitCode=0)
    elif word in ("hear", "deaf"):
        got = next_line()
        assert got["method"] == "turn/steer" and got["params"]["expectedTurnId"] == "turn-1"
        heard = got["params"]["input"][0]["text"]
        keep(heard)
        if word == "deaf":
            show(id=got["id"], error={{"code": -32600, "message": "no active turn to steer"}})
        else:
            answer(got, turnId="turn-1")
            item("userMessage", True, clientId=got["params"]["clientUserMessageId"], content=[])
    elif word in ("look", "open"):
        item("webSearch", False, query="", action=None)
        item("webSearch", True, query=rest, action={{"type": "search", "query": rest}} if word == "look" else {{"type": "openPage", "url": rest}})
    elif word == "edit":
        item("fileChange", True, changes=[{{"path": rest, "diff": "", "kind": {{"type": "update"}}}}], status="completed")
    elif word == "fail":
        notice("error", error={{"message": rest}}, willRetry=False)
        notice("turn/completed", turn={{"id": "turn-1", "status": "failed", "error": {{"message": rest}}}})
        break
else:
    # An agent of the agent ends first, and that is not the end.
    real("turn/completed", thread="another", turn={{"id": "x", "status": "completed"}})
    notice("turn/completed", turn={{"id": "turn-1", "status": "completed"}})
while next_line() is not None:
    pass
'''


def install(directory: pathlib.Path, name: str, *plan: str) -> None:
    path = directory / name
    path.write_text(SCRIPT.format(python=sys.executable), encoding="utf-8")
    path.chmod(0o755)
    (directory / f"{name}.plan").write_text("\n".join(plan) + "\n", encoding="utf-8")


def heard_by(directory: pathlib.Path, name: str) -> List[object]:
    path = directory / f"{name}.heard"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []
