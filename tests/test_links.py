"""The links at the top of a project: what is taken for one, what it is called, and what is refused."""

from __future__ import annotations

import stat

from overseer import links
from overseer.links import add_link, drop_link, is_link, links_of
from overseer.live import project_dir
from overseer.pages import PageRefused, add_page, pages_of

from .test_pages import PagesCase


class TestLinks(PagesCase):
    def test_an_address_and_not_a_page_of_the_project(self) -> None:
        for told, expected in {
            "https://www.figma.com/design/k3y": True, " HTTP://localhost:3000": True, "www.example.com/board": True, "figma.com/file/k3y": True, "//example.com": True, "javascript:alert(1)": True,
            "docs/index.html": False, "/home/me/repo/docs/index.html": False, "~/repo/a.html": False, "figma/index.html": False, "": False,
        }.items():  # fmt: skip
            with self.subTest(told):
                self.assertEqual(is_link(told), expected)

    def test_it_goes_by_the_service_or_by_what_the_user_calls_it(self) -> None:
        for told, name, expected in (
            ("https://www.figma.com/design/k3y/Bay?node-id=0-1", "", ("https://www.figma.com/design/k3y/Bay?node-id=0-1", "Figma")), ("figma.com/file/other", "Icons", ("https://figma.com/file/other", "Icons")),
            ("https://notfigma.com/x", "", ("https://notfigma.com/x", "notfigma.com")), ("www.example.com", "", ("https://www.example.com", "example.com")), ("http://localhost:3000/", "", ("http://localhost:3000/", "localhost")),
        ):  # fmt: skip
            with self.subTest(told):
                add_link(self.root, told, name)
                self.assertEqual(tuple(links_of(self.root)[-1].values()), expected)
        folder = project_dir(self.root)
        assert folder is not None
        self.assertEqual(stat.S_IMODE((folder / "links.json").stat().st_mode), 0o600)

    def test_a_new_name_stays_in_its_place(self) -> None:
        for host in ("one.test", "two.test"):
            add_link(self.root, f"https://{host}/")
        add_link(self.root, "https://one.test/", "First")
        self.assertEqual([link["name"] for link in links_of(self.root)], ["First", "two.test"])
        add_page(self.root, "docs/index.html")
        drop_link(self.root, "https://one.test/")
        self.assertEqual(([link["name"] for link in links_of(self.root)], len(pages_of(self.root))), (["two.test"], 1))

    def test_what_is_refused(self) -> None:
        for told in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,x", "https://", "https://a b.test", "https://a.test/\nx", "https://a.test:port/", "https://[", "https://a.test\\@b.test/", f"https://a.test/{'x' * 2000}"):
            with self.subTest(told), self.assertRaisesRegex(PageRefused, "whole web address"):
                add_link(self.root, told)
        with self.assertRaisesRegex(PageRefused, "a login in this address"):
            add_link(self.root, "https://me:secret@a.test/")
        with self.assertRaisesRegex(PageRefused, "up to 40 characters"):
            add_link(self.root, "https://a.test/", "x" * 41)
        self.assertEqual(links_of(self.root), [])
        for n in range(links.MAX_LINKS):
            add_link(self.root, f"https://a.test/{n}")
        with self.assertRaisesRegex(PageRefused, "Remove one first"):
            add_link(self.root, "https://a.test/more")
        add_link(self.root, "https://a.test/0", "The first")  # a new name takes no more room

    def test_a_damaged_list_opens_nothing_that_is_not_the_web(self) -> None:
        folder = project_dir(self.root)
        assert folder is not None
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "links.json").write_text('[{"url": "javascript:alert(1)", "name": "x"}, {"url": "https://a.test/"}, 3, {"url": "https://b.test/", "name": "B"}]', encoding="utf-8")
        self.assertEqual(links_of(self.root), [{"url": "https://b.test/", "name": "B"}])


if __name__ == "__main__":
    import unittest

    unittest.main()
