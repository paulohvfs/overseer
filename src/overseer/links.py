"""The addresses that the user keeps at the top of a project, such as its file in Figma or its board."""

from __future__ import annotations

import pathlib
import re
import threading
import urllib.parse
from typing import Any, Dict, List

from .live import keep_json, project_dir, read_json
from .pages import PageRefused, in_a_line

MAX_LINKS = 12
_MAX_LENGTH = 2000
_KNOWN = {
    "figma.com": "Figma", "miro.com": "Miro", "linear.app": "Linear", "shortcut.com": "Shortcut", "trello.com": "Trello", "atlassian.net": "Atlassian", "notion.so": "Notion", "notion.com": "Notion",
    "docs.google.com": "Google Docs", "drive.google.com": "Google Drive", "github.com": "GitHub", "gitlab.com": "GitLab",
}  # fmt: skip
_lock = threading.Lock()


def is_link(told: str) -> bool:
    """Whether it is an address, and not the path of a page in the project. A browser may leave the https out of a copied one."""
    return bool(re.match(r"\s*(?:[a-z][a-z0-9+.-]*:|//|www\.)", told, re.IGNORECASE)) or _known(told.strip().split("/")[0]) != ""


def _known(host: str) -> str:
    return next((name for ending, name in _KNOWN.items() if f".{host.lower()}".endswith(f".{ending}")), "")


def _address(told: str) -> str:
    told = told.strip()
    if not re.match(r"[a-z][a-z0-9+.-]*:", told, re.IGNORECASE):
        told = f"https://{told.lstrip('/')}"
    try:
        parts = urllib.parse.urlsplit(told)
        host, _ = parts.hostname, parts.port  # a port that is not a number is refused here
    except ValueError:
        host = None
    if not host or parts.scheme not in ("http", "https") or re.search(r"[\s\x00-\x1f\x7f\\]", told) or len(told) > _MAX_LENGTH:
        raise PageRefused("Paste a whole web address, such as https://www.figma.com/design/…")
    if parts.username is not None:
        raise PageRefused("There is a login in this address. Paste it without that.")
    return told


def links_of(root: pathlib.Path) -> List[Dict[str, Any]]:
    folder = project_dir(root)
    data = read_json(folder / "links.json" if folder else None)
    rows = data if isinstance(data, list) else []
    return [{"url": r["url"], "name": r["name"]} for r in rows if isinstance(r, dict) and isinstance(r.get("name"), str) and isinstance(r.get("url"), str) and re.match(r"https?://", r["url"], re.IGNORECASE)]


def _keep(root: pathlib.Path, links: List[Dict[str, Any]]) -> None:
    folder = project_dir(root)
    keep_json(folder / "links.json" if folder else None, links)


def add_link(root: pathlib.Path, told: str, name: str = "") -> None:
    """One that is there already gets the new name."""
    url, name = _address(told), in_a_line(name)
    host = str(urllib.parse.urlsplit(url).hostname)
    link = {"url": url, "name": name or _known(host) or re.sub(r"^www\.", "", host)}
    with _lock:
        links = links_of(root)
        if not any(known["url"] == url for known in links):
            if len(links) >= MAX_LINKS:
                raise PageRefused(f"There are {MAX_LINKS} links already. Remove one first.")
            links.append(link)
        _keep(root, [link if known["url"] == url else known for known in links])


def drop_link(root: pathlib.Path, url: str) -> None:
    with _lock:
        _keep(root, [link for link in links_of(root) if link["url"] != url])
