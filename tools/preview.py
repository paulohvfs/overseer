"""Put this folder as the next preview into another one, from which a panel runs. That panel then offers it, with its news.

    python3 tools/preview.py FOLDER [--next VERSION] [--without-look]

It opens the panel with `tools/look.py` first and stops when something is wrong there. What "Unreleased" of `CHANGELOG.md`
has and no earlier preview told becomes the news of this one. The earlier previews stay below it, as they told it.
`--next` is the version that the previews lead to, such as 0.19.0. It is only needed for the first of them."""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from typing import List, Optional

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from overseer.updates import installed, news, order  # noqa: E402

NAME = pathlib.Path("overseer") / "__init__.py"
LEFT_OUT = shutil.ignore_patterns("__pycache__", "*.orig", "*.rej")


class NoPreview(Exception):
    """What to tell who asked for it."""


def version_after(released: str, before: str, leads_to: Optional[str]) -> str:
    """The version of the next preview: `released` is the one of the source, and `before` that of the preview that is there."""
    base, _, number = before.partition("-preview")
    if leads_to and leads_to != base:
        base, number = leads_to, ""
    if not number.isdigit():
        number = "0"
    if not re.fullmatch(r"\d+\.\d+\.\d+", base) or order(base) <= order(released) or order(f"{base}-preview{int(number) + 1}") <= order(before):
        raise NoPreview(f"Say with --next which version after {max(released, before, key=order)} the previews lead to.")
    return f"{base}-preview{int(number) + 1}"


def changelog(ours: str, theirs: str, released: str, version: str) -> str:
    """Our changelog with "Unreleased" as this preview and those before it."""
    top, unreleased, rest = re.split(r"^(?=## )", ours, maxsplit=2, flags=re.M)
    if "unreleased" not in unreleased.splitlines()[0].lower():
        raise NoPreview('CHANGELOG.md has no "Unreleased" at its top.')
    before = news(theirs, released, version)
    told = set(before.splitlines())
    fresh = "\n".join(line for line in unreleased.splitlines()[1:] if not line.startswith("- ") or line not in told)
    fresh = re.sub(r"^### .*\n+(?=### |\Z)", "", fresh.strip() + "\n", flags=re.M).strip()
    if not re.search(r"^- ", fresh, re.M):
        raise NoPreview('Nothing under "Unreleased" is new since the preview that is there.')
    return "\n\n".join(part.strip() for part in (top, f"## [{version}]\n\n{fresh}", before, rest) if part.strip()) + "\n"


def put(new: pathlib.Path, there: pathlib.Path) -> None:
    """Each file takes the place of the old one whole, because a panel runs from them. The version comes last: with it, that
    panel sees that there is something new."""
    files = sorted((path.relative_to(new) for path in new.rglob("*") if path.is_file()), key=lambda path: path == NAME)
    for name in files:
        target = there / name
        if not target.is_file() or target.read_bytes() != (new / name).read_bytes():
            target.parent.mkdir(parents=True, exist_ok=True)
            beside = target.with_name(target.name + ".new")
            shutil.copy2(new / name, beside)
            os.replace(beside, target)
    for path in list(there.rglob("*")):
        if path.is_file() and path.relative_to(there) not in files and "__pycache__" not in path.parts:
            path.unlink()


def make(folder: pathlib.Path, leads_to: Optional[str] = None, root: pathlib.Path = ROOT) -> str:
    """The news of the preview that is in the folder now."""
    source, there = root / "src", folder / "src"
    if folder.exists() and any(folder.iterdir()) and not (there / NAME).is_file():
        raise NoPreview(f"{folder} has something else in it.")
    if folder == root or root in folder.parents or (folder / ".git").exists():
        raise NoPreview("A preview goes into a folder of its own, and not into a repository.")
    released, before = installed(source / "overseer"), installed(there / "overseer")
    version = version_after(released, before, leads_to)
    old = folder / "CHANGELOG.md"
    text = changelog((root / "CHANGELOG.md").read_text(encoding="utf-8"), old.read_text(encoding="utf-8") if old.is_file() else "", released, version)
    with tempfile.TemporaryDirectory() as temporary:
        new = pathlib.Path(temporary) / "src"
        shutil.copytree(source, new, ignore=LEFT_OUT)
        named = (new / NAME).read_text(encoding="utf-8")
        (new / NAME).write_text(named.replace(f'__version__ = "{released}"', f'__version__ = "{version}"'), encoding="utf-8")
        starts = subprocess.run(
            [sys.executable, "-c", "import overseer.cli, overseer.panel; print(overseer.__version__)"],
            cwd=temporary, env={**os.environ, "PYTHONPATH": str(new), "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True,
        )  # fmt: skip
        if starts.stdout.strip() != version:
            raise NoPreview(f"It does not start: {starts.stderr.strip()[-600:] or starts.stdout}")
        folder.mkdir(parents=True, exist_ok=True)
        old.write_text(text, encoding="utf-8")
        (folder / "README.txt").write_text(f"A copy of Overseer {version}, from which a panel runs. New previews go here too.\nDelete it once that panel runs from the installed version.\n", encoding="utf-8")
        put(new, there)
    return news(text, before or released, version)


def main(arguments: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("folder", type=pathlib.Path)
    parser.add_argument("--next", metavar="VERSION", help="the version that the previews lead to")
    parser.add_argument("--without-look", action="store_true", help="do not open the panel in a browser first")
    chosen = parser.parse_args(arguments)
    if not chosen.without_look:
        looked = subprocess.run([sys.executable, str(ROOT / "tools" / "look.py")]).returncode
        if looked:
            print("So there is no preview." if looked == 1 else "The panel could not be looked at. --without-look makes the preview all the same.", file=sys.stderr)
            return 1
    try:
        told = make(chosen.folder.expanduser().resolve(), chosen.next)
    except NoPreview as exc:
        print(exc, file=sys.stderr)
        return 1
    print(told)
    return 0


if __name__ == "__main__":
    sys.exit(main())
