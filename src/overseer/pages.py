"""The pages of a project that the panel opens, such as a gallery that the agents build or the report of a test run.

A page opens in a tab of its own, and there the browser cannot send the key of the panel along. So each one gets an address
that nobody can guess. It stays the same until the page is taken off the list: it can be a bookmark on a phone.
"""

from __future__ import annotations

import functools
import html
import itertools
import os
import pathlib
import re
import secrets
import threading
import urllib.parse
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

from .live import keep_json, project_dir, read_json

PREFIX = "/page/"
_HTML = "text/html; charset=utf-8"
_SCRIPT = "text/javascript; charset=utf-8"
# What a page may bring from its own folder. Nothing else in there has an address: no keys, no databases, no archives.
KINDS = {
    ".html": _HTML, ".htm": _HTML, ".css": "text/css; charset=utf-8", ".js": _SCRIPT, ".mjs": _SCRIPT, ".json": "application/json", ".wasm": "application/wasm", ".txt": "text/plain; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".avif": "image/avif", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav", ".mp4": "video/mp4", ".webm": "video/webm",
}  # fmt: skip
# Its scripts run, with nothing of the panel in reach: the sandbox makes it a site of its own, without the key that the
# browser keeps for the panel. It loads what is served here and nothing from elsewhere.
POLICY = "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; sandbox allow-scripts allow-modals allow-popups"
MAX_PAGES = 12
MAX_FOUND = 8
MAX_NAME = 40
_MAX_LOOKED = 4000  # files and folders, when looking for pages to offer
_NOT_OURS = {"node_modules", "vendor", "venv", "env", "site-packages", "__pycache__", "target"}
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TITLE_BYTES = 64 * 1024
_lock = threading.Lock()


class PageRefused(Exception):
    """A page that cannot be put on the list, with what to tell the user."""


class _Page(NamedTuple):
    secret: str  # in its address
    name: str = ""  # what the user calls it, when that is not what it calls itself


def _kept(root: pathlib.Path) -> Dict[str, _Page]:
    """Each page by its path in the project."""
    folder = project_dir(root)
    data = read_json(folder / "pages.json" if folder else None)
    rows = data if isinstance(data, list) else []
    return {r["path"]: _Page(r["secret"], str(r.get("name") or "")) for r in rows if isinstance(r, dict) and isinstance(r.get("path"), str) and isinstance(r.get("secret"), str) and len(r["secret"]) >= 32}


def _keep(root: pathlib.Path, pages: Dict[str, _Page]) -> None:
    folder = project_dir(root)
    keep_json(folder / "pages.json" if folder else None, [{"path": path, **page._asdict()} for path, page in pages.items()])


def in_a_line(name: str) -> str:
    """The name that the user gives to a page or a link."""
    name = " ".join(name.split())
    if len(name) > MAX_NAME:
        raise PageRefused(f"Its name can have up to {MAX_NAME} characters")
    return name


def _inside(root: pathlib.Path, told: str) -> str:
    """The path in the project. A link in it may lead out, because it is the user who names it: builds often live elsewhere."""
    told = told.strip()
    path = pathlib.Path(os.path.normpath(root / pathlib.Path(told).expanduser())) if told and "\0" not in told else root
    if path == root or root not in path.parents:
        raise PageRefused("Type the path of a page in this project, such as docs/index.html, or a whole web address")
    if path.suffix.lower() not in (".html", ".htm"):
        raise PageRefused("Only an .html file opens as a page")
    if not path.is_file():
        raise PageRefused(f"There is no {path.relative_to(root).as_posix()} in this project")
    return path.relative_to(root).as_posix()


def add_page(root: pathlib.Path, told: str, name: str = "") -> None:
    """One that is there already gets the new name, and keeps its address."""
    name = in_a_line(name)
    with _lock:
        pages = _kept(root)
        path = told if told in pages else _inside(root, told)  # its file may be gone for now
        if path not in pages and len(pages) >= MAX_PAGES:
            raise PageRefused(f"There are {MAX_PAGES} pages already. Remove one first.")
        _keep(root, {**pages, path: _Page(pages[path].secret if path in pages else secrets.token_urlsafe(24), name)})


def drop_page(root: pathlib.Path, path: str) -> None:
    """Its address stops working. The file stays."""
    with _lock:
        _keep(root, {p: page for p, page in _kept(root).items() if p != path})


@functools.lru_cache(maxsize=256)
def _title(path: pathlib.Path, _changed: int) -> str:
    try:
        with path.open("rb") as file:
            found = _TITLE_RE.search(file.read(_TITLE_BYTES).decode("utf-8", "replace"))
    except OSError:
        found = None
    return " ".join(html.unescape(found.group(1)).split()) if found else ""


def _told(root: pathlib.Path, path: str) -> Dict[str, Any]:
    """What it calls itself and when it was made. `at` is None while the file is not there."""
    file = root / path
    try:
        about = file.stat()
    except OSError:
        return {"path": path, "name": file.stem, "at": None}
    return {"path": path, "name": _title(file, about.st_mtime_ns) or (file.parent.name if file.stem == "index" else "") or file.stem, "at": about.st_mtime}


def pages_of(root: pathlib.Path) -> List[Dict[str, Any]]:
    pages = _kept(root).items()
    return [{**_told(root, path), **({"name": page.name} if page.name else {}), "url": f"{PREFIX}{page.secret}/{urllib.parse.quote(pathlib.PurePosixPath(path).name)}"} for path, page in pages]


def _look(folder: pathlib.Path, deeper: int) -> Iterator[Optional[pathlib.Path]]:
    """Each page in there, and None for anything else. Of a folder with an index, that one: the others open from it."""
    try:
        inside = sorted(p for p in folder.iterdir() if not p.name.startswith(".") and p.name not in _NOT_OURS)
    except OSError:
        return
    here = [p for p in inside if p.suffix.lower() in (".html", ".htm")]
    index = [p for p in here if p.stem == "index"]
    yield from index or here
    for path in inside:
        yield None
        if deeper and not index and path.is_dir():
            yield from _look(path, deeper - 1)


def found_pages(root: pathlib.Path) -> List[Dict[str, Any]]:
    """Pages of the project that are not on the list yet, the newest first."""
    known = _kept(root)
    found = {p.relative_to(root).as_posix() for p in itertools.islice(_look(root, 3), _MAX_LOOKED) if p and p.is_file()}
    made = sorted((_told(root, path) for path in found - set(known)), key=lambda page: (-(page["at"] or 0), page["path"]))
    return made[:MAX_FOUND]


def file_at(roots: Iterable[pathlib.Path], address: str) -> Optional[Tuple[pathlib.Path, str]]:
    """The file that an address leads to, and its kind: a page of the list, or what is next to it or below."""
    secret, _, rest = address[len(PREFIX):].partition("/")
    name = urllib.parse.unquote(rest)
    parts = name.split("/")
    if not address.startswith(PREFIX) or len(secret) < 32 or "\0" in name or any(part.startswith(".") or not part for part in parts):
        return None
    for root in roots:
        for path, own in _kept(root).items():
            if secrets.compare_digest(own.secret.encode(), secret.encode()):
                page = root / path
                file = page.parent.joinpath(*parts)
                kind = KINDS.get(file.suffix.lower())
                # The page itself may be a link, and so may its folder. What it brings along stays in that folder.
                inside = file == page or page.parent.resolve() in file.resolve().parents
                return (file, kind) if kind and inside and file.is_file() else None
    return None
