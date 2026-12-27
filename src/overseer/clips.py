"""Video clips in the panel: what one can tell about a clip before it plays, and which part of it the browser asks for.

A browser plays a long clip at once when it can ask for parts of it. It does that by itself and cannot send the key of the
panel along, so each clip that the page shows gets an address of its own that nobody can guess.

What a computer plays may be nothing for a phone: the way the colors are kept, or 15 megabits a second away from home. So
ffmpeg, where the user has it, makes a copy that any device plays. The clip itself stays as it is.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import os
import pathlib
import re
import secrets
import subprocess
import threading
import time
from typing import Any, BinaryIO, Dict, Iterator, List, Optional, Set, Tuple

PART_BYTES = 4 * 1024 * 1024  # of one answer: the browser asks for the next part when it needs it
MAX_CLIPS = 300
_MAX_INDEX_BYTES = 32 * 1024 * 1024
HEAVY_BITS = 8_000_000  # of a second of it, for a phone that is not at home
MAX_COPIES = 24
COPY_SECONDS = 900.0
COPY_SIDE = 1280
_ANY_DEVICE = {66, 77, 88, 100}  # the profiles of H.264 with 8 bits and 4:2:0, which chips decode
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


class Copies:
    """The copies that any device plays. They are made one at a time, and the oldest go."""

    def __init__(self, folder: Optional[pathlib.Path]) -> None:
        self._folder = folder
        self._lock, self._one = threading.Lock(), threading.Lock()
        self._making: Set[pathlib.Path] = set()
        self._failed: Set[pathlib.Path] = set()

    def of(self, clip: pathlib.Path, ffmpeg: str) -> Tuple[Optional[pathlib.Path], bool]:
        """The copy, and whether it is being made. Without either there is none."""
        if not self._folder or not ffmpeg:
            return None, False
        is_now = clip.stat()
        copy = self._folder / f"{hashlib.sha256(f'{clip}|{is_now.st_mtime_ns}|{is_now.st_size}'.encode()).hexdigest()[:40]}.mp4"
        with self._lock:
            if copy.is_file():
                with contextlib.suppress(OSError):
                    os.utime(copy)
                return copy, False
            if copy in self._failed:
                return None, False
            if copy not in self._making:
                self._making.add(copy)
                threading.Thread(target=self._make, args=(clip, copy, ffmpeg), name="overseer-clip", daemon=True).start()
        return None, True

    def _make(self, clip: pathlib.Path, copy: pathlib.Path, ffmpeg: str) -> None:
        part = copy.with_suffix(".part")
        made = False
        with self._one:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                copy.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._tidy(copy.parent)
                made = subprocess.run(copy_command(ffmpeg, clip, part), stdin=subprocess.DEVNULL, capture_output=True, timeout=COPY_SECONDS, check=False).returncode == 0
                if made:
                    os.replace(part, copy)
            with contextlib.suppress(OSError):
                part.unlink()
        with self._lock:
            self._making.discard(copy)
            if not made or not copy.is_file():
                self._failed.add(copy)

    @staticmethod
    def _tidy(folder: pathlib.Path) -> None:
        for left in folder.glob("*.part"):  # the panel was closed in the middle of it
            if time.time() - left.stat().st_mtime > COPY_SECONDS:
                left.unlink()
        for old in sorted(folder.glob("*.mp4"), key=lambda file: file.stat().st_mtime, reverse=True)[MAX_COPIES - 1 :]:
            old.unlink()


def copy_command(ffmpeg: str, clip: pathlib.Path, copy: pathlib.Path) -> List[str]:
    """H.264 with 8 bits and 4:2:0, no side longer than COPY_SIDE, with its index first. A file cannot name another one, or an address."""
    side = f"trunc(min({COPY_SIDE},{{0}})/2)*2"
    size = f"scale=w='if(gte(iw,ih),{side.format('iw')},-2)':h='if(gte(iw,ih),-2,{side.format('ih')})':out_range=tv,format=yuv420p"
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "file", "-f", "matroska" if clip.suffix.lower() == ".webm" else "mov", "-i", f"file:{clip}",
        "-map", "0:v:0", "-map", "0:a:0?", "-vf", size, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "5M", "-bufsize", "10M", "-profile:v", "high",
        "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-movflags", "+faststart", "-f", "mp4", f"file:{copy}",
    ]  # fmt: skip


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
    """How many seconds it takes, whether it has sound, whether any device plays it (`plain`), and whether it is `heavy` for a
    phone. None for what its file does not tell."""
    about: Dict[str, Any] = {"seconds": None, "sound": None, "plain": None, "heavy": None}
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            about.update(_about_matroska(file) if path.suffix.lower() == ".webm" else _about_mp4(file, size))
        if about["seconds"]:
            about["heavy"] = size * 8 / about["seconds"] > HEAVY_BITS
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        pass
    return about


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
    return {}


def _about_index(index: bytes) -> Dict[str, Any]:
    seconds, sound = None, False
    for kind, body in _boxes(index):
        if kind == b"mvhd":
            wide = body[0] == 1
            scale = int.from_bytes(body[20:24] if wide else body[12:16], "big")
            seconds = int.from_bytes(body[24:32] if wide else body[16:20], "big") / scale or None
        elif kind == b"trak":
            sound = sound or any(k == b"hdlr" and b[8:12] == b"soun" for inner, media in _boxes(body) if inner == b"mdia" for k, b in _boxes(media))
    return {"seconds": seconds, "sound": sound, "plain": _plain(index)}


def _plain(index: bytes) -> Optional[bool]:
    """How the picture is kept, by what the index says of its track."""
    found = re.search(rb"avcC\x01(.)", index, re.S)
    if found:
        return found[1][0] in _ANY_DEVICE
    return False if re.search(rb"hvcC|ap(?:cn|ch|cs|co|4h|4x)|mp4v", index) else None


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
