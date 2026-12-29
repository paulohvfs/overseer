"""Tells the user, on a phone or a computer where the panel is not in view, that Overseer needs them.

A page that is closed can only be woken by the push service of its browser (Google's for Chrome, Mozilla's, Apple's). What
goes through there is an empty message: no project, no text, nothing to read. The browser then asks this panel what
happened, over the same private way that brings the page, and says so. When it cannot reach it, it says only that Overseer
needs the user.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Collection, Dict, List, NamedTuple, Optional, Set, Tuple

from .live import keep_json, read_json, user_state_dir
from .state import finite_number, private_dir
from .words import name_of

ALERTS_NAME = "alerts.json"
KEY_NAME = "alerts-key.pem"
LOOK_SECONDS = 5.0
# Somebody who touched the panel within this time is still there, and needs no alert.
AWAY_SECONDS = 60.0
# A push service holds it this long for a phone that is off. What is older than a morning helps nobody.
TTL_SECONDS = 4 * 3600
SEND_TIMEOUT_SECONDS = 15
MAX_DEVICES = 12
# For its first seconds, a service may say that a device that was just added does not exist.
NEW_SECONDS = 120.0
NEW_WAITS = (2.0, 4.0, 8.0)
# The browser chooses its service, so these are only the ones that need no look at where they are.
_SERVICES = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
_SERVICE_ENDINGS = (".push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")
_NAME_RE = re.compile(r"(?:[a-z0-9_-]+\.)+[a-z][a-z0-9-]*")
# Whom a service may write to about the sender. It asks for one, and gets no address of the user.
_CONTACT = "https://overseer.example"


class Item(NamedTuple):
    """One thing to tell. `key` is of a question, and empty for something that happened."""

    project: str
    title: str
    text: str
    at: float
    key: str = ""


# For a phone that wakes up when all is settled. The browser wants each message to show something.
NOTHING = {"title": "Nothing needs you now", "text": "What Overseer asked has its answer already.", "project": "", "quiet": True, "over": True}


class CannotAlert(Exception):
    """Why no alert can be sent, for the user."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def digest_of(secret: str) -> str:
    """What is kept of a key or a secret: whoever reads the file cannot use it."""
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


def is_push_service(endpoint: str) -> bool:
    """Whether this may be the address of a push service: https, and a name. Where the name leads is checked at each alert."""
    try:
        parsed = urllib.parse.urlsplit(endpoint)
        _ = parsed.port
    except ValueError:
        return False
    return len(endpoint) <= 2048 and parsed.scheme == "https" and parsed.username is None and bool(_NAME_RE.fullmatch(_host(endpoint)))


def _host(endpoint: str) -> str:
    return (urllib.parse.urlsplit(endpoint).hostname or "").lower()


def _stay_outside(endpoint: str) -> None:
    """Nothing in the network of the user gets a request because a browser named it."""
    host = _host(endpoint)
    if host in _SERVICES or host.endswith(_SERVICE_ENDINGS):
        return
    try:
        found = {str(info[4][0]).split("%")[0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError) as exc:
        raise CannotAlert(f"the push service of this browser, {host}, could not be reached: {exc}") from exc
    if not all(ipaddress.ip_address(address).is_global for address in found):
        raise CannotAlert(f"the push service of this browser, {host}, is not on the internet, so Overseer does not write to it")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _post(endpoint: str, headers: Dict[str, str]) -> int:
    """Sends an empty message, and returns the status."""
    _stay_outside(endpoint)
    request = urllib.request.Request(endpoint, data=b"", headers={"User-Agent": "overseer", **headers}, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=SEND_TIMEOUT_SECONDS) as reply:
            return int(reply.status)
    except urllib.error.HTTPError as exc:
        exc.close()
        return int(exc.code)
    except (OSError, ValueError) as exc:
        raise CannotAlert(f"the push service of this browser, {_host(endpoint)}, could not be reached: {getattr(exc, 'reason', exc)}") from exc


def _raw_signature(der: bytes) -> bytes:
    """The two numbers of an ECDSA signature, which openssl writes in DER, as JSON Web Tokens want them."""
    numbers, at = [], 2
    for _ in range(2):
        length = der[at + 1]
        numbers.append(int.from_bytes(der[at + 2 : at + 2 + length], "big").to_bytes(32, "big"))
        at += 2 + length
    return b"".join(numbers)


class Alerts:
    """The devices that asked to be told, and how to tell them."""

    def __init__(self, post: Callable[[str, Dict[str, str]], int] = _post) -> None:
        base = user_state_dir()
        self._base = base
        self._path = base / ALERTS_NAME if base else None
        self._post = post
        self._lock = threading.Lock()
        self._said: Dict[str, Any] = {}  # the last thing to tell
        self._items: List[Item] = []  # what that is made of, when it came from the projects
        self._shown: List[Item] = []  # all that was told and the user has not dealt with, which a device may still show
        self._asked: Dict[str, float] = {}  # by the digest of the secret of a device, when it last asked
        self._took: Dict[str, float] = {}  # and how long the alert that woke it was on its way
        self.open: Set[Tuple[str, str]] = set()  # the questions without an answer, as project and key
        self.here = 0.0  # when somebody last did something at a page of the panel

    # --- The key that a push service knows this panel by

    def _openssl(self, *args: str, given: bytes = b"") -> bytes:
        # The system's own: a repository cannot put another one there, as it could in the PATH.
        tool = next((p for p in ("/usr/bin/openssl", "/bin/openssl") if os.access(p, os.X_OK)), "") or shutil.which("openssl")
        if not tool or not os.path.isabs(tool):
            raise CannotAlert("alerts need the `openssl` command, which is not on this computer")
        try:
            done = subprocess.run([tool, *args], input=given, capture_output=True, timeout=20, cwd=str(self._base), check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CannotAlert(f"openssl could not make the key for alerts: {exc}") from exc
        return done.stdout

    def _key(self) -> pathlib.Path:
        if self._base is None:
            raise CannotAlert("there is no home directory to keep the key in")
        path = self._base / KEY_NAME
        with self._lock:
            if not path.is_file():
                private_dir(self._base)
                made = self._openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout")
                partial = path.with_name(f"{KEY_NAME}.new")
                with contextlib.suppress(FileNotFoundError):
                    partial.unlink()
                with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
                    fh.write(made)
                os.replace(partial, path)
        return path

    def public_key(self) -> str:
        """What the browser needs to accept messages from this panel and from nobody else."""
        return _b64(self._openssl("ec", "-in", str(self._key()), "-pubout", "-outform", "DER")[-65:])

    def _headers(self, endpoint: str) -> Dict[str, str]:
        parsed = urllib.parse.urlsplit(endpoint)
        claims = {"aud": f"https://{parsed.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": _CONTACT}
        unsigned = ".".join(_b64(json.dumps(part, separators=(",", ":")).encode()) for part in ({"typ": "JWT", "alg": "ES256"}, claims))
        signature = _raw_signature(self._openssl("dgst", "-sha256", "-sign", str(self._key()), given=unsigned.encode("ascii")))
        # With a topic, a phone that was off gets the last message and not all of them.
        return {"Authorization": f"vapid t={unsigned}.{_b64(signature)}, k={self.public_key()}", "TTL": str(TTL_SECONDS), "Urgency": "high", "Topic": "overseer"}

    # --- The devices

    def _devices(self) -> List[Dict[str, Any]]:
        data = read_json(self._path)
        found = data.get("devices") if isinstance(data, dict) else None
        return [d for d in (found if isinstance(found, list) else ()) if isinstance(d, dict) and isinstance(d.get("endpoint"), str) and isinstance(d.get("secret"), str)]

    def _save(self, devices: List[Dict[str, Any]]) -> None:
        keep_json(self._path, {"devices": devices[:MAX_DEVICES]})

    def add(self, endpoint: str, secret: str) -> None:
        """`secret` is known to the browser and to this panel. Only its digest is kept."""
        if not is_push_service(endpoint):
            raise CannotAlert("this browser gave an address for its alerts that Overseer cannot use")
        if len(secret) < 16:
            raise CannotAlert("the browser gave no secret for its alerts")
        with self._lock:
            self._save([{"endpoint": endpoint, "secret": digest_of(secret), "since": time.time()}, *(d for d in self._devices() if d["endpoint"] != endpoint)])

    def remove(self, endpoint: str) -> None:
        with self._lock:
            before = self._devices()
            after = [d for d in before if d["endpoint"] != endpoint]
            if after != before:
                self._save(after)

    def knows(self, secret: str) -> bool:
        given = digest_of(secret)
        return any([hmac.compare_digest(given, d["secret"].encode("ascii", "replace").decode()) for d in self._devices()])

    def ask(self, secret: str) -> Optional[Dict[str, Any]]:
        """What a device that was woken gets to show, or None when it is not one of ours. That it asked says that it woke up."""
        if not self.knows(secret):
            return None
        now, device = time.time(), digest_of(secret)
        first = self._asked.get(device, 0.0) < self._said.get("at", 0.0)
        if first:
            self._took[device] = now - self._said["at"]
        self._asked[device] = now
        if not self._items:
            return {**NOTHING, "at": self._said["at"]} if self._said.get("quiet") else dict(self._said)
        left = [item for item in self._items if not item.key or (item.project, item.key) in self.open]
        title, text, project = in_words(left) if left else ("", "", "")
        # One that was off did not hear of it yet, so it is told aloud also when some of it is settled by now
        return {"title": title, "text": text, "project": project, "at": self._said["at"], **({"quiet": True} if self._said.get("quiet") and not first else {})} if left else {**NOTHING, "at": self._said["at"]}

    def asked(self, endpoint: str) -> float:
        """When this device last asked, or 0 when it did not since the panel was opened."""
        return max((self._asked.get(d["secret"], 0.0) for d in self._devices() if d["endpoint"] == endpoint), default=0.0)

    def took(self, endpoint: str) -> Optional[float]:
        """How long the last alert that woke this device was on its way, in seconds."""
        return next((self._took[d["secret"]] for d in self._devices() if d["endpoint"] == endpoint and d["secret"] in self._took), None)

    def is_here(self, ago: float) -> None:
        """Somebody did something at a page of the panel, on any device, so many seconds ago."""
        self.here = max(self.here, time.time() - max(0.0, ago))

    @property
    def wanted(self) -> bool:
        return bool(self._devices())

    # --- Telling them

    def last(self) -> Dict[str, Any]:
        return dict(self._said)

    def tell_of(self, items: List[Item]) -> int:
        """The same for what `Watch` found. A service keeps only the last message for a device that is off, so what no
        device came for yet is told again with it."""
        waiting = [] if self._asked and max(self._asked.values()) >= self._said.get("at", 0.0) else [item for item in self._items if not item.key or (item.project, item.key) in self.open]
        every = [*waiting, *(item for item in items if item not in waiting)]
        self._shown += [item for item in every if item not in self._shown]
        return self.tell(*in_words(every), of=every)

    def settle(self, asked: Collection[Tuple[str, str]]) -> None:
        """A device goes on showing what it was told. Once the user has dealt with it, on any device, each is woken without
        a sound, and shows what is left of it, or nothing. `asked` has the questions that are not settled, as project and key."""
        left = [item for item in self._shown if ((item.project, item.key) in asked if item.key else self.here < item.at)]
        if len(left) < len(self._shown):
            self._shown = left
            self.tell(*(in_words(left) if left else (NOTHING["title"], NOTHING["text"])), of=left, quiet=True)

    def tell(self, title: str, text: str, project: str = "", *, only: str = "", of: Optional[List[Item]] = None, quiet: bool = False) -> int:
        """Wakes the devices, or only the one with this endpoint, and returns how many the services took it for."""
        self._items = of or []
        self._said = {"title": title, "text": text, "project": project, "at": self._said["at"], "quiet": True} if quiet else {"title": title, "text": text, "project": project, "at": time.time()}
        taken, trouble = 0, ""
        for device in self._devices():
            endpoint = device["endpoint"]
            if (only and endpoint != only) or not is_push_service(endpoint):
                continue
            try:
                status = self._post(endpoint, self._headers(endpoint))
                for wait in NEW_WAITS if time.time() - (finite_number(device.get("since")) or 0.0) < NEW_SECONDS else ():
                    if status not in (404, 410):
                        break
                    time.sleep(wait)
                    status = self._post(endpoint, self._headers(endpoint))
            except CannotAlert as exc:
                trouble = str(exc)
                continue
            if status in (404, 410):  # the user turned them off in the browser, or removed the app
                self.remove(endpoint)
                trouble = "this device does not take alerts any more: turn them on again"
            elif 200 <= status < 300:
                taken += 1
            else:
                trouble = f"the push service of this browser, {_host(endpoint)}, refused the alert (status {status})"
        if only and not taken:
            raise CannotAlert(trouble or "alerts are off on this device")
        return taken


# --- What is worth an alert -----------------------------------------------------------------------------------------

Seen = Dict[str, Any]
_BY_THE_USER_RE = re.compile(r"as you asked|by user request|the wait is over|^will pause|^pausing after|^stopping", re.IGNORECASE)


def events(before: Seen, seen: Seen) -> List[Tuple[str, str]]:
    """What happened in a project since the last look that the user has to know, as titles and texts. What it asks of
    them is not among it: see `asks`."""
    name, found = seen["name"], []
    locked = [who for who in seen.get("logins", {}) if who not in before.get("logins", {})] if seen["running"] else []
    if locked:
        found.append((f"{name}: {' and '.join(name_of(who) for who in locked)} need{'s' if len(locked) == 1 else ''} you to log in", "No work goes there until you do. Overseer shows the command."))
    if before["running"] and not seen["running"]:
        if not _BY_THE_USER_RE.search(seen["ended"]):
            found.append((f"{name}: the run ended", seen["ended"] or "Open Overseer to see why."))
    elif seen["running"] and seen["stuck"] and seen["stuck"] != before["stuck"]:
        found.append((f"{name}: this may be stuck", seen["stuck"]))
    for message, (who, said) in seen.get("replies", {}).items():
        if message not in before.get("replies", {}):
            found.append((f"{name}: {who} answered you", said))
    if seen.get("reset") and seen["reset"] != before.get("reset"):
        found.append(("Overseer used a free reset of Codex", "It was about to expire. The 5 hours and the week of Codex begin again from zero."))
    return found


def asks(seen: Seen) -> Dict[str, str]:
    """What a project asks of the user: decisions, and stories that wait for them. A question keeps its key when it goes
    from one to the other, which happens when the turn that asked it ends."""
    return {**seen.get("stories", {}), **seen.get("decisions", {})}


def in_words(items: List[Item]) -> Tuple[str, str, str]:
    """Several things as one alert: its title, its text, and the project it opens."""
    parts: List[Tuple[str, str, str]] = []
    for project in dict.fromkeys(item.project for item in items if item.key):
        asked = [item for item in items if item.key and item.project == project]
        parts.append((asked[0].title, asked[0].text if len(asked) == 1 else f"{asked[0].text}, and {len(asked) - 1} more", project))
    # What is of an account comes from each project that uses it, and is said once.
    parts += {(item.title, item.text): (item.title, item.text, item.project) for item in items if not item.key}.values()
    return parts[0] if len(parts) == 1 else (f"{len(parts)} things need you", " · ".join(title for title, _, _ in parts), "")


class Watch:
    """Finds what is new from one look at the projects to the next. Each question is told once. Nothing is told to somebody
    who is at the panel: they see it there. What they have not answered when they leave is told then."""

    def __init__(self, alerts: Alerts) -> None:
        self._alerts = alerts
        self._before: Dict[str, Seen] = {}
        self._known: Dict[str, Dict[str, bool]] = {}  # for each project the questions that were there, and whether a story has it
        self._held: List[Item] = []

    def forget(self) -> None:
        self.__init__(self._alerts)  # type: ignore[misc]

    def look(self, seen: Dict[str, Seen]) -> None:
        now = time.time()
        for project, each in seen.items():
            before, known, asked = self._before.get(project), self._known.setdefault(project, {}), asks(each)
            for key in [key for key in known if key not in asked and (known[key] or key in each.get("answered", ()))]:
                del known[key]  # it is settled, so the same question would be a new one. A branch may only not have it
            if before is not None:  # what was there at the first look is no news
                self._held += [Item(project, f"{each['name']}: your call", text, now, key) for key, text in asked.items() if key not in known]
                self._held += [Item(project, title, text, now) for title, text in events(before, each)]
            known.update({key: key in each.get("stories", {}) for key in asked})
            self._before[project] = each  # one that could not be read this time stays as it was
        self._alerts.open = {(project, key) for project, each in self._before.items() for key in asks(each)}
        # Whoever did something at the panel after it happened has seen it. A question stays one until it has its answer.
        self._alerts.settle({(project, key) for project, known in self._known.items() for key in known})
        self._held = [item for item in self._held if ((item.project, item.key) in self._alerts.open if item.key else self._alerts.here < item.at)]
        if self._held and now - self._alerts.here >= AWAY_SECONDS:
            held, self._held = self._held, []
            self._alerts.tell_of(held)


def watch(look: Callable[[], Dict[str, Seen]], alerts: Alerts, stop: threading.Event) -> None:
    """Looks at the projects from time to time while the panel is open. It has a thread of its own."""
    eye = Watch(alerts)
    while not stop.wait(LOOK_SECONDS):
        with contextlib.suppress(Exception):  # an alert that fails must not end the ones after it
            if alerts.wanted:
                eye.look(look())
            else:
                eye.forget()
