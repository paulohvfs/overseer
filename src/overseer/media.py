"""The pictures, clips and sounds that a pending decision is about, so that the user decides with them in view.

Agents write the decisions, so `media` is read in every form that makes sense: the path of a file, a list of them,
`{"file": …, "label": …}`, or a whole gallery with groups and pieces, each in several versions. An option of the decision
may have media of its own. The name of a gallery (`"media": "hero"`) is that of a JSON file next to the decisions, with the
files that it names or with their content packed in it.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import pathlib
import shutil
from typing import Any, Collection, Dict, Iterator, List, Optional, Tuple

from .activity import ASSET_SUFFIXES
from .decisions import _option_id
from .live import read_json
from .state import atomic_write_json, private_dir

MAX_PACK_BYTES = 60 * 1024 * 1024
MAX_PIECES = 200
_FOLDERS = ("", "media", "midia", "spec")
_TYPES = frozenset(ASSET_SUFFIXES.values())
_NAMES = ("media", "midia", "images", "image", "videos", "video", "sounds", "sound")  # where a decision or an option says what it shows
_KEPT = "gallery.json"
# A picture, a clip or a sound: where it is, and its place in a pack when it is not a file of its own.
Source = Tuple[pathlib.Path, str]


def _first(data: Dict[str, Any], *names: str) -> Any:
    return next((data[name] for name in names if data.get(name) not in (None, "")), None)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else ""


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else [] if value in (None, "") else [value]


class Gallery:
    """What one decision shows. `sources` tells the panel what each reference stands for: it serves nothing else."""

    def __init__(self, item: Dict[str, Any], decisions_dir: pathlib.Path, root: pathlib.Path) -> None:
        self._root = root = root.resolve()
        self._places = self._look(decisions_dir.resolve(), root)
        self.sources: Dict[str, Source] = {}
        self.groups: List[Dict[str, Any]] = []
        self.options: Dict[str, List[Dict[str, Any]]] = {}
        self._pieces = 0
        given = _first(item, *_NAMES)
        found = self._named(given) if isinstance(given, str) and pathlib.PurePath(given).suffix.lower() not in ASSET_SUFFIXES else None
        self._add(found[0] if found else given, found[1] if found else root)
        for option in _list(item.get("options") or item.get("opcoes")):
            if isinstance(option, dict):
                shown = self._shown(_first(option, *_NAMES, "img"), root, "", by_file=False)
                if shown:
                    self.options[_option_id(option)] = shown

    @staticmethod
    def _look(decisions_dir: pathlib.Path, root: pathlib.Path) -> List[pathlib.Path]:
        """Next to the decisions, or in a folder of the same name that another tool keeps in the repository."""
        bases = [decisions_dir]
        if decisions_dir.name != ".overseer":
            bases += sorted(p for p in root.glob(f".*/{decisions_dir.name}") if p.is_dir() and p.resolve() != decisions_dir)
        return [base / folder for base in bases for folder in _FOLDERS]

    def _named(self, name: str) -> Optional[Tuple[Any, pathlib.Path]]:
        """The newest file with this name: a pack may be older than the list that it was made from."""
        if not name or len(name) > 200 or "\0" in name:
            return None
        file = name if name.endswith(".json") else f"{name}.json"
        found: List[Tuple[float, pathlib.Path]] = []
        for place in (self._root, *self._places):
            path = (place / file).resolve()
            try:
                if self._root in path.parents and path.is_file() and path.stat().st_size <= MAX_PACK_BYTES:
                    found.append((path.stat().st_mtime, path))
            except OSError:
                continue
        for _, path in sorted(found, reverse=True):
            data = read_json(path)
            if isinstance(data, (dict, list)):
                return data, path.parent
        return None

    def _add(self, data: Any, at: pathlib.Path) -> None:
        if isinstance(data, dict):
            groups = _first(data, "groups", "abas")
            if isinstance(groups, list):
                for group in groups:
                    if isinstance(group, dict):
                        self._group(group, at)
                return
            if _first(data, "pieces", "pecas") is not None:
                self._group(data, at)
                return
        entries = _list(data)
        if any(isinstance(e, dict) and _first(e, "versions", "versoes") is not None for e in entries):
            self._group({"pieces": entries}, at)
            return
        shown = self._shown(entries, at, "")
        if shown:
            self.groups.append({"title": "", "now": [], "pieces": [{"id": "", "name": "", "text": "", "choose": False, "suggested": "", "versions": shown}]})

    def _group(self, group: Dict[str, Any], at: pathlib.Path) -> None:
        pack = _text(_first(group, "pack", "pacote"))
        packed = str((at / pack).resolve()) if pack else ""
        if packed and self._root not in pathlib.Path(packed).parents:
            packed = ""
        pieces = []
        for piece in _list(_first(group, "pieces", "pecas")):
            if not isinstance(piece, dict) or self._pieces >= MAX_PIECES:
                continue
            versions = self._shown(_first(piece, "versions", "versoes", "media"), at, packed)
            if versions:
                self._pieces += 1
                name = _text(_first(piece, "name", "nome", "title", "id"))
                pieces.append({
                    "id": _text(piece.get("id")) or name, "name": name, "text": _text(_first(piece, "text", "texto")),
                    "choose": len(versions) > 1 and not _first(piece, "look", "ver"), "suggested": _text(_first(piece, "suggested", "sugestao")), "versions": versions,
                })
        now = self._shown(_first(group, "now", "hoje"), at, packed)
        if pieces or now:
            self.groups.append({"title": _text(_first(group, "title", "titulo")), "now": now, "pieces": pieces})

    def _shown(self, given: Any, at: pathlib.Path, pack: str, by_file: bool = True) -> List[Dict[str, Any]]:
        """Versions of one thing, side by side: each has a picture, a clip, sounds, or more of them. One without a label gets the name of
        its file, except in an option, which says by itself what it is."""
        versions = []
        for n, entry in enumerate(_list(given)):
            entry = {"file": entry} if isinstance(entry, str) else entry
            if not isinstance(entry, dict):
                continue
            files = [_first(entry, "image", "img", "file", "path", "arquivo"), _first(entry, "video"), _first(entry, "sound", "som")]
            picture, clip, sounds = "", "", []
            for file in files:
                kind, ref = self._source(file, at, pack)
                if kind.startswith("image/"):
                    picture = ref
                elif kind.startswith("video/"):
                    clip = ref
                elif ref:
                    sounds.append(["", ref])
            for sound in _list(_first(entry, "sounds", "sons")):
                label, file = (sound[0], sound[1]) if isinstance(sound, list) and len(sound) == 2 else ("", sound)
                ref = self._source(file, at, pack)[1]
                if ref:
                    sounds.append([_text(label), ref])
            if picture or clip or sounds:
                named = next((pathlib.PurePath(f).stem for f in files if isinstance(f, str) and not f.startswith("#")), "")
                label = _text(_first(entry, "label", "rotulo", "name", "nome")) or (named if by_file else "")
                versions.append({"id": _text(entry.get("id")) or label or str(n + 1), "label": label, "image": picture, "video": clip, "sounds": sounds})
        return versions

    def _source(self, file: Any, at: pathlib.Path, pack: str) -> Tuple[str, str]:
        """The type of what this names, "" when only the pack knows it, and the reference for the page."""
        if not isinstance(file, str) or not file or "\0" in file:
            return "", ""
        if file.startswith("#"):
            if not pack:
                return "", ""
            source: Source = (pathlib.Path(pack), file)
            kind = self._packed_type(source)
        else:
            path = pathlib.Path(file).expanduser()
            here = [path] if path.is_absolute() else [at / path, self._root / path]
            source = (next((p for p in here if p.is_file()), here[-1]).resolve(), "")
            kind = ASSET_SUFFIXES.get(source[0].suffix.lower(), "")
        if kind not in _TYPES:
            return "", ""
        ref = f"{source[0]}{source[1]}"
        self.sources[ref] = source
        return kind, ref

    def _packed_type(self, source: Source) -> str:
        entry = _pack(source[0]).get(source[1])
        return entry[0] if isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str) and isinstance(entry[1], str) else ""

    def told(self) -> Dict[str, Any]:
        return {"groups": self.groups, "options": self.options, "gone": [ref for ref, (path, _) in self.sources.items() if not path.is_file()]}

    def keep(self, into: pathlib.Path, leaving: Collection[pathlib.Path]) -> None:
        """For a decision that is only on the branch of a story: what it shows, for when the checkout is on another branch.
        The files in `leaving` go with the branch, so there is a copy of them. The others stay where they are."""
        shutil.rmtree(into, ignore_errors=True)
        private_dir(into)
        copies: Dict[pathlib.Path, pathlib.Path] = {}
        for number, path in enumerate(sorted({path for path, _ in self.sources.values()} & set(leaving))):
            copy = into / f"{number}{path.suffix.lower()}"
            copies[path] = copy
            with contextlib.suppress(OSError):  # it is told as gone then: at its own place, the other branch may have another one
                shutil.copyfile(path, copy)
        named = {ref: f"{copies.get(path, path)}{entry}" for ref, (path, entry) in self.sources.items()}
        for version in self._versions():
            version.update(image=named.get(version["image"], ""), video=named.get(version["video"], ""), sounds=[[label, named[ref]] for label, ref in version["sounds"]])
        self.sources = {named[ref]: (copies.get(path, path), entry) for ref, (path, entry) in self.sources.items()}
        atomic_write_json(into / _KEPT, {"groups": self.groups, "options": self.options, "sources": {ref: [str(path), entry] for ref, (path, entry) in self.sources.items()}})

    def _versions(self) -> Iterator[Dict[str, Any]]:
        for group in self.groups:
            yield from group["now"]
            for piece in group["pieces"]:
                yield from piece["versions"]
        for shown in self.options.values():
            yield from shown

    @classmethod
    def kept(cls, at: pathlib.Path) -> "Gallery":
        """What `keep` left there. It is empty when that is gone."""
        gallery, data = cls({}, at, at), read_json(at / _KEPT)
        if isinstance(data, dict):
            gallery.groups, gallery.options = data["groups"], data["options"]
            gallery.sources = {ref: (pathlib.Path(path), entry) for ref, (path, entry) in data["sources"].items()}
        return gallery


_last_pack: Tuple[Tuple[str, float], Dict[str, Any]] = (("", 0.0), {})


def _pack(path: pathlib.Path) -> Dict[str, Any]:
    """The content of a pack. The last one is kept: the page asks for its pictures one by one."""
    global _last_pack
    try:
        about = path.stat()
    except OSError:
        return {}
    key = (str(path), about.st_mtime)
    if _last_pack[0] != key:
        data = read_json(path) if about.st_size <= MAX_PACK_BYTES else None
        _last_pack = (key, data if isinstance(data, dict) else {})
    return _last_pack[1]


def packed_file(source: Source) -> Optional[Tuple[bytes, str]]:
    entry = _pack(source[0]).get(source[1])
    try:
        return (base64.b64decode(entry[1], validate=True), entry[0]) if entry and entry[0] in _TYPES else None
    except (binascii.Error, IndexError, KeyError, TypeError, ValueError):
        return None


def has_media(item: Dict[str, Any]) -> bool:
    """Whether there may be something to show. It is asked for every decision in each look at the page, so it opens no file."""
    options = _list(item.get("options") or item.get("opcoes"))
    return _first(item, *_NAMES) is not None or any(isinstance(o, dict) and _first(o, *_NAMES, "img") is not None for o in options)
