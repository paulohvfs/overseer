"""Video clips in the panel: what is told about each one, and the parts that a browser asks for."""

from __future__ import annotations

import os
import pathlib
import tempfile
import time
import unittest

from overseer import clips
from overseer.clips import Clips, Copies, about_clip, copy_command, part_of

from .helpers import wait_for


def box(kind: bytes, *inside: bytes) -> bytes:
    body = b"".join(inside)
    return (len(body) + 8).to_bytes(4, "big") + kind + body


def mp4(*tracks: bytes, seconds: float = 90, wide: bool = False, index_last: bool = False) -> bytes:
    n = 8 if wide else 4
    length = bytes([int(wide), 0, 0, 0]) + bytes(2 * n) + (1000).to_bytes(4, "big") + int(seconds * 1000).to_bytes(n, "big") + bytes(80)
    index = box(b"moov", box(b"mvhd", length), *(box(b"trak", box(b"tkhd", bytes(84)), box(b"mdia", box(b"hdlr", bytes(8) + track + bytes(13)))) for track in tracks))
    content = box(b"mdat", b"x" * 5000)
    return box(b"ftyp", b"isom") + (content + index if index_last else index + content)


class TestAboutAClip(unittest.TestCase):
    def test_its_length_and_whether_it_has_sound(self) -> None:
        known = dict.fromkeys(("seconds", "sound", "plain", "heavy"))
        big = (1).to_bytes(4, "big") + b"mdat" + (16 + 9).to_bytes(8, "big") + b"x" * 9
        for name, content, told in (
            ("both.mp4", mp4(b"vide", b"soun"), {"seconds": 90.0, "sound": True}),
            ("silent.mov", mp4(b"vide", seconds=2.5, wide=True, index_last=True), {"seconds": 2.5, "sound": False}),
            ("large.mp4", box(b"ftyp", b"isom") + big + mp4(b"soun", b"vide")[12:], {"seconds": 90.0, "sound": True}),
            ("no-length.mp4", mp4(b"vide", seconds=0), {"seconds": None, "sound": False}),
            ("spoken.webm", b"\x1aE\xdf\xa3 V_VP9 A_OPUS", {"seconds": None, "sound": True}),
            ("silent.webm", b"\x1aE\xdf\xa3 V_AV1", {"seconds": None, "sound": False}),
            ("other.webm", b"nothing", known), ("cut.mp4", mp4(b"vide")[:40], known), ("empty.mp4", b"", known), ("zeros.mp4", bytes(64), known),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = pathlib.Path(folder) / name
                path.write_bytes(content)
                self.assertEqual(about_clip(path), {**known, "heavy": False if told["seconds"] else None, **told})
        self.assertEqual(about_clip(pathlib.Path("/none/a.mp4")), known)

    def test_whether_a_phone_plays_it(self) -> None:
        def track(*kept: bytes) -> bytes:
            return box(b"ftyp", b"isom") + box(b"moov", box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", box(b"stsd", *kept))))))

        for name, content, plain in (
            ("High", track(box(b"avc1", box(b"avcC", b"\x01\x64\x00\x2a"))), True), ("High 4:4:4", track(box(b"avc1", box(b"avcC", b"\x01\xf4\x00\x2a"))), False),
            ("10 bits", track(box(b"avc1", box(b"avcC", b"\x01\x6e\x00\x2a"))), False), ("HEVC", track(box(b"hvc1", box(b"hvcC", b"\x01"))), False), ("AV1", track(box(b"av01", box(b"av1C", b"\x81"))), None),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = pathlib.Path(folder) / "a.mp4"
                path.write_bytes(content)
                self.assertIs(about_clip(path)["plain"], plain)
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "a.mp4"
            path.write_bytes(mp4(b"vide", seconds=1) + bytes(1_100_000))
            self.assertTrue(about_clip(path)["heavy"])

    def test_the_part_that_is_asked_for(self) -> None:
        for asked, part in (("", (0, 100)), ("bytes=0-", (0, 100)), ("bytes=10-19", (10, 20)), ("bytes=90-500", (90, 100)), ("bytes=-5", (95, 100)), ("bytes=100-", None), ("bytes=-0", None), ("lines=1-2", (0, 100))):
            with self.subTest(asked):
                self.assertEqual(part_of(asked, 100), part)
        self.assertEqual(part_of("bytes=5-", 3 * clips.PART_BYTES), (5, 5 + clips.PART_BYTES))

    def test_each_clip_has_one_address_and_the_oldest_go(self) -> None:
        known, first = Clips(), pathlib.Path("/a.mp4")
        address = known.address(first)
        self.assertEqual((known.address(first), known.file(address), known.file("/clip/other"), known.file(address[6:])), (address, first, None, None))
        for n in range(clips.MAX_CLIPS):
            known.address(pathlib.Path(f"/{n}.mp4"))
        self.assertIsNone(known.file(address))


class TestCopies(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        self.clip, self.kept, self.ran = self.root / "a cut.mp4", self.root / "state" / "clips", self.root / "ran"
        self.clip.write_bytes(b"in 4:4:4")

    def ffmpeg(self, does: str) -> str:
        tool = self.root / "ffmpeg"
        tool.write_text(f"#!/bin/sh\necho once >> '{self.ran}'\nfor last; do :; done\nout=\"${{last#file:}}\"\n{does}\n", encoding="utf-8")
        tool.chmod(0o755)
        return str(tool)

    def test_it_is_made_once_and_again_when_the_clip_changes(self) -> None:
        copies, tool = Copies(self.kept), self.ffmpeg('sleep 0.2; echo light > "$out"')
        self.assertEqual([copies.of(self.clip, tool) for _ in range(2)], [(None, True)] * 2)
        self.assertTrue(wait_for(lambda: not copies.of(self.clip, tool)[1]))
        copy, _ = copies.of(self.clip, tool)
        assert copy is not None
        self.assertEqual((copy.read_text(encoding="utf-8"), self.clip.read_bytes(), copy.parent.stat().st_mode & 0o777), ("light\n", b"in 4:4:4", 0o700))
        self.assertEqual((self.ran.read_text(encoding="utf-8"), [file.suffix for file in self.kept.iterdir()]), ("once\n", [".mp4"]))
        self.clip.write_bytes(b"another cut in 4:4:4")
        self.assertEqual(copies.of(self.clip, tool), (None, True))
        self.assertTrue(wait_for(lambda: copies.of(self.clip, tool)[0] not in (None, copy)))

    def test_what_cannot_be_copied_is_not_tried_again(self) -> None:
        copies, tool = Copies(self.kept), self.ffmpeg('echo half > "$out"; exit 1')
        self.assertEqual(copies.of(self.clip, tool), (None, True))
        self.assertTrue(wait_for(lambda: copies.of(self.clip, tool) == (None, False)))
        self.assertEqual((self.ran.read_text(encoding="utf-8"), list(self.kept.iterdir())), ("once\n", []))

    def test_without_ffmpeg_or_a_home_there_is_none(self) -> None:
        self.assertEqual((Copies(self.kept).of(self.clip, ""), Copies(None).of(self.clip, "/bin/true")), ((None, False), (None, False)))

    def test_the_oldest_go_and_so_does_what_was_not_finished(self) -> None:
        self.kept.mkdir(parents=True)
        for n in range(clips.MAX_COPIES + 3):
            (self.kept / f"{n}.mp4").write_bytes(b"x")
            os.utime(self.kept / f"{n}.mp4", (1000 + n, 1000 + n))
        for name, at in (("old.part", 1000.0), ("new.part", time.time())):
            (self.kept / name).write_bytes(b"x")
            os.utime(self.kept / name, (at, at))
        copies, tool = Copies(self.kept), self.ffmpeg('echo light > "$out"')
        self.assertTrue(wait_for(lambda: copies.of(self.clip, tool)[0] is not None))
        left = {file.name for file in self.kept.iterdir()}
        self.assertEqual((len(left), "new.part" in left, "old.part" in left, "3.mp4" in left, "4.mp4" in left), (clips.MAX_COPIES + 1, True, False, False, True))

    def test_a_clip_cannot_name_another_file(self) -> None:
        for name, kind in (("-i.mp4", "mov"), ("a.webm", "matroska")):
            said = copy_command("/bin/ffmpeg", pathlib.Path("/x") / name, pathlib.Path("/y/b.part"))
            at = said.index("-i")
            self.assertEqual(said[at - 4:at + 2], ["-protocol_whitelist", "file", "-f", kind, "-i", f"file:/x/{name}"])


if __name__ == "__main__":
    unittest.main()
