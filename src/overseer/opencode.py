"""What OpenCode tells about its models and its services. Its commands answer before it has read them, so a server of its
own is asked until the answer stays the same. It costs no quota."""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import pathlib
import queue
import re
import secrets
import subprocess
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Mapping

from .providers import start_process, stop_process_tree
from .specialists import EFFORTS

START_SECONDS = 15.0
SETTLE_SECONDS = 8.0  # for a list that goes on changing
STILL_SECONDS = 1.2  # as long as a list that is still being read may stay the same
GO = "opencode-go"

Ask = Callable[[str], List[Dict[str, Any]]]


class NoAnswer(Exception):
    """OpenCode did not start, or did not say what it was asked."""


@contextlib.contextmanager
def serving(binary: str, env: Mapping[str, str], cwd: str) -> Iterator[Ask]:
    """A server on this computer that only this process can ask, for as long as the block runs."""
    password = secrets.token_urlsafe(24)
    given = {**env, "OPENCODE_PASSWORD": password, "OPENCODE_DISABLE_AUTOUPDATE": "1"}
    try:
        proc = start_process([binary, "serve", "--hostname", "127.0.0.1", "--port", "0"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=given, cwd=cwd)
    except (OSError, ValueError) as exc:
        raise NoAnswer("OpenCode did not start") from exc
    try:
        port = _port_of(proc)
        key = base64.b64encode(f"opencode:{password}".encode("ascii")).decode("ascii")

        def ask(path: str) -> List[Dict[str, Any]]:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=START_SECONDS)
            try:
                connection.request("GET", path, headers={"Authorization": f"Basic {key}"})
                answer = connection.getresponse()
                told = json.loads(answer.read() or b"null")
            except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
                raise NoAnswer("OpenCode did not answer") from exc
            finally:
                connection.close()
            rows = told.get("data") if isinstance(told, dict) else None
            if answer.status != 200 or not isinstance(rows, list):
                raise NoAnswer("OpenCode did not answer")
            return [row for row in rows if isinstance(row, dict)]

        yield ask
    finally:
        stop_process_tree(proc)
        with contextlib.suppress(OSError):
            proc.stdout.close()


def _port_of(proc: "subprocess.Popen[Any]") -> int:
    said: "queue.Queue[bytes]" = queue.Queue()

    def listen() -> None:
        with contextlib.suppress(OSError, ValueError):
            for line in proc.stdout:
                said.put(line)
        said.put(b"")

    threading.Thread(target=listen, name="overseer-opencode", daemon=True).start()
    until = time.monotonic() + START_SECONDS
    with contextlib.suppress(queue.Empty):
        while line := said.get(timeout=max(0.0, until - time.monotonic())):
            found = re.search(rb"listening on http://127\.0\.0\.1:(\d+)", line)
            if found:
                return int(found.group(1))
    raise NoAnswer("OpenCode did not start")


def settled(ask: Ask, path: str, *, busy: Callable[[List[Dict[str, Any]]], bool] = lambda rows: False) -> List[Dict[str, Any]]:
    """The list, once it has not changed for a moment and is not `busy` any more."""
    until, rows, since = time.monotonic() + SETTLE_SECONDS, ask(path), time.monotonic()
    while time.monotonic() < until and (time.monotonic() - since < STILL_SECONDS or busy(rows)):
        time.sleep(0.2)
        now = ask(path)
        if now != rows:
            rows, since = now, time.monotonic()
    return rows


def models(binary: str, env: Mapping[str, str]) -> List[Dict[str, Any]]:
    """Those of OpenCode Go, the dearest first, each with the efforts that it takes, and `blind` when it cannot look at pictures.
    Without the ones that have no effort, since a role always has one, and the ones that cost nothing, since these are trained
    with what is sent to them."""
    with serving(binary, env, os.path.abspath(os.sep)) as ask:
        rows = settled(ask, "/api/model", busy=lambda rows: all(row.get("providerID") != GO for row in rows))  # those of an account come last
    found = []
    for row in rows:
        efforts = [e for e in EFFORTS if e in {str(v.get("id")) for v in row.get("variants") or () if isinstance(v, dict)}]
        prices = [p for p in row.get("cost") or () if isinstance(p, dict)]
        price = prices[0].get("output") if prices else None
        if row.get("providerID") == GO and row.get("status") == "active" and efforts and isinstance(price, (int, float)) and price > 0:
            takes = (row.get("capabilities") or {}).get("input")
            blind = isinstance(takes, list) and "image" not in takes
            label = f"{row.get('name') or row.get('id')}{', no pictures' if blind else ''}"
            found.append((-price, {"id": f"{GO}/{row.get('id')}", "label": label, "efforts": efforts, **({"blind": True} if blind else {})}))
    return [model for _, model in sorted(found, key=lambda one: (one[0], one[1]["label"]))]


# --- Its services, which its own file has: no command of OpenCode takes one out -----------------------------------


def config_file(env: Mapping[str, str]) -> pathlib.Path:
    base = env.get("XDG_CONFIG_HOME", "").strip() or os.path.join(env.get("HOME") or str(pathlib.Path.home()), ".config")
    return pathlib.Path(base) / "opencode" / "opencode.json"


def forget_service(env: Mapping[str, str], name: str) -> bool:
    """Whether it was there. Raises `NoAnswer` for a file that is not plain JSON, which the user has to change."""
    path = config_file(env)
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        there = kept["mcp"]["servers"]
        if name not in there:
            return False
        del there[name]
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise NoAnswer(f"take {name} out of {path} by hand: it has more than Overseer can read") from exc
    path = path.resolve()  # it may be a link into a folder of settings that the user keeps
    new = path.with_name(f".{path.name}.overseer")
    try:
        new.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        new.chmod(path.stat().st_mode & 0o777)
        os.replace(new, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            new.unlink()
        raise NoAnswer(f"{path} could not be written: {exc.strerror}") from exc
    return True
