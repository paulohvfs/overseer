"""The pictures and sounds of a decision, in the forms that agents and other tools write them in."""

from __future__ import annotations

import base64
import http.client
import json
import pathlib
import shutil
import tempfile
import unittest
from typing import Any, Dict, List, Tuple
from unittest import mock

from overseer.media import Gallery, has_media, packed_file

from .helpers import Harness, git, implement_then_approve, system_path, wait_for
from .test_clips import mp4
from .test_panel import PanelCase


def shown(gallery: Gallery) -> List[Any]:
    """Each version as its label and the names of its files."""
    return [[(v["label"], *(pathlib.PurePath(ref).name for ref in [v["image"], v["video"], *(s[1] for s in v["sounds"])] if ref)) for v in piece["versions"]] for group in gallery.groups for piece in group["pieces"]]


class TestForms(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.decisions = self.root / ".overseer"
        self.decisions.mkdir()
        (self.root / "art").mkdir()
        for name in ("a.png", "b.png", "a.mp3", "a.mp4"):
            (self.root / "art" / name).write_bytes(name.encode())

    def gallery(self, media: Any, **item: Any) -> Gallery:
        return Gallery({"id": "x", "media": media, **item}, self.decisions, self.root)

    def test_a_path_a_list_and_labels(self) -> None:
        for media, versions in (
            ("art/a.png", [[("a", "a.png")]]),
            (["art/a.png", "art/b.png"], [[("a", "a.png"), ("b", "b.png")]]),
            ("art/a.mp4", [[("a", "a.mp4")]]),
            ([{"image": "art/a.png", "video": "art/a.mp4", "label": "Dawn"}], [[("Dawn", "a.png", "a.mp4")]]),
            ([{"file": "art/a.png", "label": "Dusk", "sound": "art/a.mp3"}], [[("Dusk", "a.png", "a.mp3")]]),
            ({"pieces": [{"name": "Hero", "versions": ["art/a.png", "art/b.png"]}, {"name": "Song", "versions": [{"label": "Slow", "sounds": [["Intro", "art/a.mp3"]]}]}]}, [[("a", "a.png"), ("b", "b.png")], [("Slow", "a.mp3")]]),
        ):
            with self.subTest(media=media):
                self.assertEqual(shown(self.gallery(media)), versions)
                self.assertTrue(has_media({"media": media}))

    def test_what_is_no_picture_or_sound_is_left_out(self) -> None:
        (self.root / "notes.md").write_text("private", encoding="utf-8")
        for media in ("notes.md", ["notes.md", "/etc/passwd", ".env"], 7, {"pieces": 3}, [[["art/a.png"]]], "\0.png", {"pieces": [{"versions": [None, {"file": 3}]}]}, "no-such-gallery"):
            with self.subTest(media=media):
                gallery = self.gallery(media)
                self.assertEqual((gallery.groups, gallery.sources), ([], {}))

    def test_a_file_that_is_gone_is_said_to_be(self) -> None:
        told = self.gallery(["art/a.png", "art/lost.png"]).told()
        self.assertEqual([pathlib.PurePath(ref).name for ref in told["gone"]], ["lost.png"])

    def test_what_goes_with_a_branch_is_kept(self) -> None:
        pack = self.decisions / "pack.json"
        pack.write_text(json.dumps({"#1": ["image/png", base64.b64encode(b"packed").decode()]}), encoding="utf-8")
        (self.decisions / "hero.json").write_text(json.dumps({"pack": "pack.json", "now": ["../art/a.png"], "pieces": [{"id": "face", "versions": [{"file": "#1", "sounds": [["Slow", "../art/a.mp3"]]}, "../art/b.png"]}]}), encoding="utf-8")
        gallery = self.gallery("hero", options=[{"id": "x", "media": "art/a.mp4"}])
        left, place, gone = shown(gallery), self.root.parent / f"{self.root.name}-kept", self.root / "art" / "b.png"
        self.addCleanup(shutil.rmtree, place, True)
        gone.unlink()
        gallery.keep(place, [self.root / "art" / "a.png", gone, pack])
        for path in (self.root / "art" / "a.png", pack, self.decisions / "hero.json"):
            path.unlink()
        gone.write_bytes(b"of another branch")
        kept = Gallery.kept(place)
        [group] = kept.told()["groups"]
        [first, second] = group["pieces"][0]["versions"]
        self.assertEqual(packed_file(kept.sources[first["image"]]), (b"packed", "image/png"))
        self.assertEqual(pathlib.Path(group["now"][0]["image"]).read_bytes(), b"a.png")
        self.assertEqual((first["sounds"], kept.options["x"][0]["video"]), ([["Slow", str(self.root / "art" / "a.mp3")]], str(self.root / "art" / "a.mp4")))
        self.assertEqual((second["label"], kept.told()["gone"]), ("b", [second["image"]]))  # not the one that is there now
        self.assertEqual(len(left[0]), 2)
        self.assertEqual(Gallery.kept(self.root / "nothing").told(), {"groups": [], "options": {}, "gone": []})

    def test_an_option_has_its_own_and_needs_no_label(self) -> None:
        gallery = self.gallery(None, options=[{"id": "a", "text": "Slow", "media": "art/a.mp3"}, {"id": "b", "text": "Fast"}])
        self.assertEqual(list(gallery.options), ["a"])
        self.assertEqual((gallery.options["a"][0]["label"], len(gallery.options["a"][0]["sounds"])), ("", 1))

    def test_a_choice_is_between_versions(self) -> None:
        pieces = [{"id": "p", "versions": ["art/a.png", "art/b.png"], "suggested": "b"}, {"id": "q", "versions": ["art/a.png"]}, {"id": "r", "look": True, "versions": ["art/a.png", "art/b.png"]}]
        found = self.gallery({"pieces": pieces}).groups[0]["pieces"]
        self.assertEqual([(p["choose"], p["suggested"]) for p in found], [(True, "b"), (False, ""), (False, "")])

    def test_a_gallery_of_another_tool_with_its_files_packed(self) -> None:
        folder = self.root / ".other" / "decisions" / "midia"
        folder.mkdir(parents=True)
        decisions = self.root / "notes" / "decisions"
        decisions.mkdir(parents=True)
        (folder / "hero-0.json").write_text(json.dumps({"#1": ["image/png", base64.b64encode(b"PNG").decode()], "#2": ["text/html", "PGI+"], "#3": ["image/png", "%"]}), encoding="utf-8")
        page = {"abas": [{"titulo": "Peças", "pacote": "hero-0.json", "pecas": [{"nome": "Herói", "versoes": [{"rotulo": "Traço", "img": "#1"}, {"rotulo": "Page", "img": "#2"}, {"rotulo": "Bad", "img": "#3"}, {"rotulo": "None", "img": "#9"}]}]}]}
        (folder / "hero.json").write_text(json.dumps(page), encoding="utf-8")
        gallery = Gallery({"id": "x", "midia": "hero"}, decisions, self.root)
        self.assertEqual((gallery.groups[0]["title"], [v["label"] for v in gallery.groups[0]["pieces"][0]["versions"]]), ("Peças", ["Traço", "Bad"]))
        good, bad = gallery.sources.values()
        self.assertEqual((packed_file(good), packed_file(bad)), ((b"PNG", "image/png"), None))
        page["abas"][0]["pacote"] = "../../../../outside.json"
        (folder / "hero.json").write_text(json.dumps(page), encoding="utf-8")
        self.assertEqual(Gallery({"id": "x", "midia": "hero"}, decisions, self.root).groups, [])


class TestAgentsAreTold(PanelCase):
    def test_how_to_ask_with_pictures_and_where(self) -> None:
        for config, where in (({}, ".overseer/decisions.json"), ({"decisions_dir": "notes/ask"}, "notes/ask/")):
            h = Harness(self.root / where.replace("/", "-"), implement_then_approve, **config)
            h.run()
            with self.subTest(where=where):
                self.assertIn(where, h.prompts[0][2])
                self.assertIn('`"media"`', h.prompts[0][2])


class TestInThePanel(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve)
        (self.h.repo / "a.png").write_bytes(b"PNG a")
        git(self.h.repo, "add", "a.png")
        git(self.h.repo, "commit", "-q", "-m", "Draw")  # what is not committed is shown as an asset
        self.decide([{"id": "hero", "title": "Which?", "media": "a.png", "options": [{"id": "a", "text": "This"}]}, {"id": "plain", "title": "Name?"}])
        self.open_panel(self.h.repo)

    def decide(self, items: List[Dict[str, Any]]) -> None:
        (self.h.repo / ".overseer").mkdir(exist_ok=True)
        (self.h.repo / ".overseer" / "decisions.json").write_text(json.dumps(items), encoding="utf-8")

    def test_the_page_gets_what_the_decision_shows_and_no_other_file(self) -> None:
        self.assertEqual([d["media"] for d in self.get("overview")["decisions"]], [True, False])
        ref = str(self.h.repo.resolve() / "a.png")
        self.assertEqual(self.ask(f"/api/file?project={self.id}&path={ref}")[0], 404)  # nobody asked about it yet
        self.assertEqual(self.get("media", id="hero")["groups"][0]["pieces"][0]["versions"][0]["image"], ref)
        self.assertEqual(self.ask(f"/api/file?project={self.id}&path={ref}"), (200, b"PNG a"))
        self.assertEqual(self.ask(f"/api/media?project={self.id}&id=other")[0], 404)

    def test_an_answer_is_taken_back_until_an_agent_has_it(self) -> None:
        asked = self.get("overview")["decisions"][0]
        self.assertEqual(self.post("answer", id="hero", option="a", note="", question=asked["question"])[0], 200)
        with self.h.ov.store.acquire_lock():
            self.in_this_process()
            self.h.ov.live.start()
            with self.subTest("an agent that builds has read it"):
                self.h.ov.live.tell(phase="turn", provider="codex", role="implement")
                self.assertEqual(self.post("take-back", id="hero")[0], 409)
            with self.subTest("in a run of stories, it goes to a story of its own later"):
                self.h.ov.live.tell(stories=True)
                self.assertEqual(self.post("take-back", id="hero")[0], 200)
                self.assertEqual(self.post("answer", id="hero", option="a", note="", question=asked["question"])[0], 200)
                self.h.ov.live.tell(stories=False)
            with self.subTest("a reviewer does not get the answers"):
                self.h.ov.live.tell(phase="turn", provider="claude", role="review")
                self.assertEqual(self.post("take-back", id="hero")[0], 200)
        self.assertEqual(self.get("overview")["decisions"][0]["answer"], "")
        self.assertEqual(self.post("take-back", id="hero")[0], 409)

    def fetch(self, path: str, **headers: str) -> Tuple[int, bytes, Dict[str, str]]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        self.addCleanup(connection.close)
        connection.request("GET", path, headers=headers)
        reply = connection.getresponse()
        return reply.status, reply.read(), dict(reply.getheaders())

    def test_a_copy_for_a_phone_has_an_address_of_its_own(self) -> None:
        clip = self.h.repo.resolve() / "a.mp4"
        clip.write_bytes(mp4(b"vide"))
        self.decide([{"id": "cut", "title": "Which cut?", "options": [{"id": "a", "text": "This", "media": "a.mp4"}]}])
        self.get("media", id="cut")
        tools = self.h.repo.parent / "tools"
        tools.mkdir()
        (tools / "ffmpeg").write_text('#!/bin/sh\nfor last; do :; done\nprintf light > "${last#file:}"\n', encoding="utf-8")
        (tools / "ffmpeg").chmod(0o755)
        with mock.patch.dict("os.environ", {"PATH": f"{tools}:{system_path()}"}):
            self.assertEqual({k: v for k, v in self.get("clip", path=str(clip)).items() if k in ("copies", "copy")}, {"copies": True, "copy": ""})
            self.assertTrue(wait_for(lambda: bool(self.get("clip", path=str(clip), copy="1")["copy"])))
            told = self.get("clip", path=str(clip), copy="1")
        self.assertNotEqual(told["url"], told["copy"])
        self.assertEqual((self.fetch(told["copy"])[:2], self.fetch(told["url"])[1]), ((200, b"light"), clip.read_bytes()))
        with mock.patch.dict("os.environ", {"PATH": str(self.h.repo.parent / "none")}):
            self.assertFalse(self.get("clip", path=str(clip))["copies"])

    def test_a_clip_that_a_decision_shows_is_sent_in_parts_without_the_key(self) -> None:
        clip = self.h.repo.resolve() / "a.mp4"
        clip.write_bytes(mp4(b"vide"))
        self.decide([{"id": "cut", "title": "Which cut?", "options": [{"id": "a", "text": "This", "media": "a.mp4"}]}])
        self.assertEqual(self.ask(f"/api/clip?project={self.id}&path={clip}")[0], 404)  # nobody asked about it yet
        self.assertEqual(self.get("media", id="cut")["options"]["a"][0]["video"], str(clip))
        told = self.get("clip", path=str(clip))
        self.assertEqual((told["seconds"], told["sound"]), (90.0, False))
        code, body, headers = self.fetch(told["url"])
        self.assertEqual((code, body, headers["Content-Type"], headers["Accept-Ranges"], headers["Cache-Control"]), (200, clip.read_bytes(), "video/mp4", "bytes", "no-store"))
        self.assertEqual((told["plain"], told["heavy"], told["copy"], told["making"]), (None, False, "", False))
        size = len(body)
        code, part, headers = self.fetch(told["url"], Range="bytes=4-11")
        self.assertEqual((code, part, headers["Content-Range"]), (206, body[4:12], f"bytes 4-11/{size}"))
        self.assertEqual(self.fetch(told["url"], Range=f"bytes={size}-")[0], 416)
        self.assertEqual(self.fetch("/clip/other")[0], 403)
        self.assertEqual(self.fetch(told["url"], Host="example.com")[0], 403)
        picture = str(self.h.repo.resolve() / "a.png")
        self.get("media", id="cut")
        self.assertEqual(self.ask(f"/api/clip?project={self.id}&path={picture}")[0], 404)
        clip.unlink()
        self.assertEqual((self.fetch(told["url"])[0], self.ask(f"/api/clip?project={self.id}&path={clip}")[0]), (404, 404))


if __name__ == "__main__":
    unittest.main()
