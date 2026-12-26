"""The pages of a project that the panel opens: which ones may be listed, and what their addresses lead to."""

from __future__ import annotations

import http.client
import os
import pathlib
import stat
import tempfile
import unittest
from typing import Dict, List, Optional, Tuple
from unittest import mock

from overseer import pages
from overseer.live import project_dir
from overseer.pages import PageRefused, add_page, drop_page, file_at, found_pages, pages_of

from .helpers import Harness, implement_then_approve
from .test_panel import PanelCase


class PagesCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = pathlib.Path(td.name).resolve()
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(base / "state"), "HOME": str(base / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.root, self.elsewhere = base / "repo", base / "elsewhere"
        self.write("docs/index.html", "<!doctype html><title>\n The &amp; docs </title>")

    def write(self, path: str, text: str = "", *, under: Optional[pathlib.Path] = None) -> pathlib.Path:
        file = (under or self.root) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        return file

    def leads_to(self, address: str) -> Optional[pathlib.Path]:
        found = file_at([self.root], address)
        return found[0] if found else None


class TestTheList(PagesCase):
    def test_a_page_goes_by_its_title_and_keeps_its_address(self) -> None:
        add_page(self.root, " docs/index.html ")
        (page,) = pages_of(self.root)
        self.assertEqual((page["path"], page["name"], page["at"]), ("docs/index.html", "The & docs", (self.root / "docs/index.html").stat().st_mtime))
        add_page(self.root, str(self.root / "docs" / "index.html"))
        self.write("docs/index.html", "<title>Anew, and longer</title>")
        self.assertEqual([(p["url"], p["name"]) for p in pages_of(self.root)], [(page["url"], "Anew, and longer")])
        folder = project_dir(self.root)
        assert folder is not None
        self.assertEqual(stat.S_IMODE((folder / "pages.json").stat().st_mode), 0o600)

    def test_one_without_a_title_goes_by_its_file_or_its_folder(self) -> None:
        self.write("report/index.html")
        self.write("report/last.html")
        for path in ("report/index.html", "report/last.html"):
            add_page(self.root, path)
        self.assertEqual([p["name"] for p in pages_of(self.root)], ["report", "last"])

    def test_the_user_may_call_it_something_else(self) -> None:
        add_page(self.root, "docs/index.html")
        url = pages_of(self.root)[0]["url"]
        add_page(self.root, "docs/index.html", " The \n manual ")
        self.assertEqual([(p["name"], p["url"]) for p in pages_of(self.root)], [("The manual", url)])
        with self.assertRaisesRegex(PageRefused, "up to 40 characters"):
            add_page(self.root, "docs/index.html", "x" * 41)
        (self.root / "docs/index.html").unlink()  # it can be given its own name again while its file is gone
        add_page(self.root, "docs/index.html", "")
        self.assertEqual([(p["name"], p["at"], p["url"]) for p in pages_of(self.root)], [("index", None, url)])

    def test_one_whose_file_is_gone_stays_on_the_list(self) -> None:
        add_page(self.root, "docs/index.html")
        url = pages_of(self.root)[0]["url"]
        (self.root / "docs/index.html").unlink()
        self.assertEqual([(p["at"], p["url"]) for p in pages_of(self.root)], [(None, url)])
        self.assertIsNone(self.leads_to(url))

    def test_what_cannot_be_listed(self) -> None:
        self.write("notes.md")
        self.write("out.html", under=self.elsewhere)
        for told in ("", ".", "notes.md", "missing.html", "docs", "../elsewhere/out.html", str(self.elsewhere / "out.html"), "docs/../../elsewhere/out.html", "a\0.html"):
            with self.subTest(told), self.assertRaises(PageRefused):
                add_page(self.root, told)
        self.assertEqual(pages_of(self.root), [])
        for n in range(pages.MAX_PAGES):
            self.write(f"{n}.html")
            add_page(self.root, f"{n}.html")
        with self.assertRaisesRegex(PageRefused, "Remove one first"):
            add_page(self.root, "docs/index.html")

    def test_a_damaged_list_is_an_empty_one(self) -> None:
        folder = project_dir(self.root)
        assert folder is not None
        for text in ("{", "{}", '[1, {"path": "a.html"}, {"path": "a.html", "secret": "short"}]'):
            with self.subTest(text):
                self.write("pages.json", text, under=folder)
                self.assertEqual(pages_of(self.root), [])

    def test_what_it_offers(self) -> None:
        """Not each page of a report: its index leads to them. Nor what others wrote."""
        for age, path in enumerate(("builds/gallery.html", "coverage/index.html", "coverage/a.html", "coverage/more/b.html", "node_modules/x/index.html", ".hidden/c.html", "a/b/c/deep.html", "a/b/c/d/deeper.html")):
            os.utime(self.write(path), (1000 - age, 1000 - age))
        add_page(self.root, "docs/index.html")
        self.assertEqual([p["path"] for p in found_pages(self.root)], ["builds/gallery.html", "coverage/index.html", "a/b/c/deep.html"])
        with mock.patch.object(pages, "MAX_FOUND", 1):
            self.assertEqual(len(found_pages(self.root)), 1)


class TestItsAddress(PagesCase):
    def addresses(self) -> List[str]:
        return [p["url"] for p in pages_of(self.root)]

    def test_it_leads_to_the_page_and_to_what_is_next_to_it(self) -> None:
        for path in ("docs/a b.css", "docs/img/logo.svg", "docs/.env", "docs/key.pem", "docs/.git/x.json", "top.json"):
            self.write(path)
        add_page(self.root, "docs/index.html")
        (own,) = self.addresses()
        base = own.rpartition("/")[0]
        for rest, path in (("index.html", "docs/index.html"), ("a%20b.css", "docs/a b.css"), ("img/logo.svg", "docs/img/logo.svg")):
            self.assertEqual(self.leads_to(f"{base}/{rest}"), self.root / path)
        for rest in ("", "img", "img/", ".env", "key.pem", ".git/x.json", "../top.json", "%2e%2e/top.json", "img/..%2f..%2ftop.json", "%2fetc/hosts", "none.css", "a%00.css"):
            with self.subTest(rest):
                self.assertIsNone(self.leads_to(f"{base}/{rest}"))
        self.assertEqual(file_at([self.root], own), (self.root / "docs/index.html", pages.KINDS[".html"]))

    def test_only_a_known_one_and_only_while_it_is_on_the_list(self) -> None:
        add_page(self.root, "docs/index.html")
        (own,) = self.addresses()
        for other in ("/page/", "/page//index.html", f"/page/{'x' * 32}/index.html", f"/page/{'é' * 32}/index.html", own[5:]):
            self.assertIsNone(self.leads_to(other))
        drop_page(self.root, "docs/index.html")
        self.assertIsNone(self.leads_to(own))
        self.assertTrue((self.root / "docs/index.html").is_file())
        add_page(self.root, "docs/index.html")
        self.assertNotEqual(self.addresses(), [own])

    def test_builds_that_live_elsewhere(self) -> None:
        """The user named a folder that is a link. What is in it opens, and a link in there leads no further."""
        self.write("gallery.html", under=self.elsewhere / "builds")
        self.write("art.png", under=self.elsewhere / "builds")
        secret = self.write("secret.json", under=self.elsewhere)
        (self.elsewhere / "builds" / "out.json").symlink_to(secret)
        (self.root / "builds").symlink_to(self.elsewhere / "builds")
        self.assertEqual([p["path"] for p in found_pages(self.root)], ["builds/gallery.html", "docs/index.html"])
        add_page(self.root, "builds/gallery.html")
        base = self.addresses()[0].rpartition("/")[0]
        self.assertEqual([bool(self.leads_to(f"{base}/{name}")) for name in ("gallery.html", "art.png", "out.json")], [True, True, False])


class TestInThePanel(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_panel(Harness(self.root, implement_then_approve).repo)
        self.page = self.repo / "gallery.html"
        self.page.write_text("<title>The gallery</title><script src=art.js></script>", encoding="utf-8")
        (self.repo / "art.js").write_text("1", encoding="utf-8")

    def fetch(self, path: str, **headers: str) -> Tuple[int, bytes, Dict[str, str]]:
        """As a browser opens a page: without the key."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            connection.request("GET", path, headers={k.replace("_", "-"): v for k, v in headers.items()})
            reply = connection.getresponse()
            return reply.status, reply.read(), dict(reply.getheaders())
        finally:
            connection.close()

    def test_from_the_offer_to_the_page_and_off_the_list(self) -> None:
        self.assertEqual([p["name"] for p in self.get("pages")["found"]], ["The gallery"])
        self.assertEqual(self.post("pages", action="add", path="gallery.html")[0], 200)
        self.assertEqual(self.get("pages")["found"], [])
        (page,) = self.get("overview")["pages"]
        code, body, headers = self.fetch(page["url"])
        self.assertEqual((code, body, headers["Content-Type"], headers["Cache-Control"]), (200, self.page.read_bytes(), "text/html; charset=utf-8", "no-cache"))
        self.assertEqual(self.fetch(page["url"], If_None_Match=headers["ETag"])[:2], (304, b""))
        self.page.write_text("<title>The gallery</title>Today", encoding="utf-8")
        self.assertEqual(self.fetch(page["url"], If_None_Match=headers["ETag"])[:2], (200, self.page.read_bytes()))
        self.assertEqual(self.post("pages", action="remove", path="gallery.html")[0], 200)
        code, body, _ = self.fetch(page["url"])
        self.assertEqual((code, b"not here any more" in body, self.get("overview")["pages"]), (404, True, []))

    def test_a_link_is_next_to_them(self) -> None:
        file = "https://www.figma.com/design/k3y/Lantern-Bay?node-id=0-1"
        self.assertEqual(self.post("pages", action="add", path=file)[0], 200)
        self.assertEqual(self.ask("/api/pages", {"project": self.id, "action": "add", "path": "gallery.html", "name": "All pictures"})[0], 200)
        told = self.get("overview")
        self.assertEqual((told["links"], [p["name"] for p in told["pages"]]), ([{"url": file, "name": "Figma"}], ["All pictures"]))
        self.assertEqual(self.post("pages", action="add", path="ftp://files.test/x"), (400, {"error": "Paste a whole web address, such as https://www.figma.com/design/…"}))
        self.assertEqual(self.post("pages", action="remove", path=file)[0], 200)
        self.assertEqual(self.get("overview")["links"], [])

    def test_it_is_apart_from_the_panel(self) -> None:
        self.post("pages", action="add", path="gallery.html")
        url = self.get("overview")["pages"][0]["url"]
        policy = self.fetch(url)[2]["Content-Security-Policy"]
        sandbox = next(rule for rule in policy.split("; ") if rule.startswith("sandbox"))
        self.assertNotIn("allow-same-origin", sandbox)  # or its scripts could read the key that the browser keeps
        self.assertNotIn("http", policy)
        script = url.replace("gallery.html", "art.js")
        # In a sandbox, what a page asks for comes from "null". That opens its own files and nothing of the panel.
        self.assertEqual([self.fetch(script, Origin=origin)[0] for origin in ("null", "https://evil.test")], [200, 403])
        self.assertEqual(self.fetch(url, Host=f"evil.test:{self.port}")[0], 403)
        self.assertEqual(self.ask("/api/projects", Origin="null")[0], 403)
        self.assertEqual(self.ask("/api/control", {"project": self.id, "action": "stop"}, Origin="null")[0], 403)

    def test_what_is_refused_says_why(self) -> None:
        self.assertEqual(self.post("pages", action="add", path="none.html"), (400, {"error": "There is no none.html in this project"}))
        self.assertEqual(self.post("pages", action="open", path="gallery.html")[0], 400)


if __name__ == "__main__":
    unittest.main()
