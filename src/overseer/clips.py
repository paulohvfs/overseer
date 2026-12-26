"""Video clips in the panel: what one can tell about a clip before it plays, and which part of it the browser asks for.

A browser plays a long clip at once when it can ask for parts of it. It does that by itself and cannot send the key of the
panel along, so each clip that the page shows gets an address of its own that nobody can guess.
"""

from __future__ import annotations

import collections
import pathlib
import re
import secrets
import threading
from typing import Any, BinaryIO, Dict, Iterator, Optional, Tuple

PART_BYTES = 4 * 1024 * 1024  # of one answer: the browser asks for the next part when it needs it
MAX_CLIPS = 300
_MAX_INDEX_BYTES = 32 * 1024 * 1024
_RANGE_RE = re.compile(r"bytes=(\d{0,19})-(\d{0,19})")


class Clips:
    """The addresses of the clips, for as long as the panel is open."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: "collections.OrderedDict[str, pathlib.Path]" = collections.OrderedDict()

    def address(self, path: pathlib.Path) -> str:
        with self._lock:
            name = next((name for name, known in self._files.items() if known == path), "") or secrets.token_urlsafe(24)
            self._files[name] = path
            self._files.move_to_end(name)
            while len(self._files) > MAX_CLIPS:
                self._files.popitem(last=False)
        return f"/clip/{name}"

    def file(self, address: str) -> Optional[pathlib.Path]:
        with self._lock:
            return self._files.get(address[len("/clip/"):]) if address.startswith("/clip/") else None


def part_of(asked: str, size: int) -> Optional[Tuple[int, int]]:
    """The first byte and the one after the last, from what the `Range` header says. None when the clip has no such part."""
    found = _RANGE_RE.fullmatch(asked.strip())
    if not found or not any(found.groups()):
        return 0, size  # nothing asked, or in a form that a server may ignore
    first, last = found.groups()
    start = int(first) if first else max(size - int(last), 0)
    end = min(int(last) + 1, size) if first and last else size
    return (start, min(end, start + PART_BYTES)) if start < end else None


def about_clip(path: pathlib.Path) -> Dict[str, Any]:
    """How many seconds it takes and whether it has sound. None for what its file does not tell."""
    try:
        with path.open("rb") as file:
            return _about_matroska(file) if path.suffix.lower() == ".webm" else _about_mp4(file, path.stat().st_size)
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        return {"seconds": None, "sound": None}


def _about_mp4(file: BinaryIO, size: int) -> Dict[str, Any]:
    at = 0
    while at + 8 <= size:
        file.seek(at)
        head = file.read(16)
        length, skip = int.from_bytes(head[:4], "big"), 8
        if length == 1:
            length, skip = int.from_bytes(head[8:16], "big"), 16
        length = length or size - at
        if length < skip:
            break
        if head[4:8] == b"moov" and length <= _MAX_INDEX_BYTES:
            file.seek(at + skip)
            return _about_index(file.read(length - skip))
        at += length
    return {"seconds": None, "sound": None}


def _about_index(index: bytes) -> Dict[str, Any]:
    seconds, sound = None, False
    for kind, body in _boxes(index):
        if kind == b"mvhd":
            wide = body[0] == 1
            scale = int.from_bytes(body[20:24] if wide else body[12:16], "big")
            seconds = int.from_bytes(body[24:32] if wide else body[16:20], "big") / scale or None
        elif kind == b"trak":
            sound = sound or any(k == b"hdlr" and b[8:12] == b"soun" for inner, media in _boxes(body) if inner == b"mdia" for k, b in _boxes(media))
    return {"seconds": seconds, "sound": sound}


def _boxes(data: bytes) -> Iterator[Tuple[bytes, bytes]]:
    at = 0
    while at + 8 <= len(data):
        length = int.from_bytes(data[at:at + 4], "big")
        if length < 8:
            return
        yield data[at + 4:at + 8], data[at + 8:at + length]
        at += length


def _about_matroska(file: BinaryIO) -> Dict[str, Any]:
    """The tracks are named at the start of it."""
    start = file.read(256 * 1024)
    return {"seconds": None, "sound": True if re.search(rb"A_(?:OPUS|VORBIS)", start) else False if re.search(rb"V_(?:VP|AV)", start) else None}
