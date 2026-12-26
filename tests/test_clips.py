"""Video clips in the panel: what is told about each one, and the parts that a browser asks for."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer import clips
from overseer.clips import Clips, about_clip, part_of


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
        known = {"seconds": None, "sound": None}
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
                self.assertEqual(about_clip(path), told)
        self.assertEqual(about_clip(pathlib.Path("/none/a.mp4")), known)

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


if __name__ == "__main__":
    unittest.main()
