"""What a computer has free, from what each system says about itself."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from overseer.elsewhere import Unreachable, add_computer
from overseer.resources import read, resources

from .test_elsewhere import ElsewhereCase

GB = 1024**3
LINUX = """Welcome to the pier
overseer-cores 8
overseer-disk /dev/sda1 202000000 120000000 74000000 62% /
overseer-cpu cpu 1000 0 500 8000 500 0 0 0 0 0
overseer-clock 100.00 700.00
overseer-spent
overseer-memory MemTotal=25165824 MemFree=1048576 MemAvailable=16777216
overseer-share
overseer-most
overseer-cpu cpu 1200 0 500 8500 600 0 0 0 0 0
overseer-clock 101.00 707.00
overseer-spent
"""


class TestWhatTheySay(unittest.TestCase):
    def test_linux(self) -> None:
        self.assertEqual(read(LINUX), {"cores": 8, "busy": 25, "memory": [16 * GB, 24 * GB], "disk": [74000000 * 1024, 202000000 * 1024]})

    def test_a_container_has_its_own_share(self) -> None:
        said = LINUX.replace("overseer-share", "overseer-share 400000 100000").replace("overseer-most", f"overseer-most {8 * GB} {5 * GB} {2 * GB}")
        said = said.replace("overseer-spent\n", "overseer-spent usage_usec 5000000\n", 1).replace("overseer-spent\n", "overseer-spent usage_usec 7000000\n", 1)
        found = read(said)
        self.assertEqual((found["cores"], found["busy"], found["memory"]), (4, 50, [5 * GB, 8 * GB]))

    def test_a_container_without_a_limit(self) -> None:
        said = LINUX.replace("overseer-share", "overseer-share max 100000").replace("overseer-most", f"overseer-most max {5 * GB} {2 * GB}")
        self.assertEqual(read(said), read(LINUX))

    def test_a_mac(self) -> None:
        said = "overseer-cores 10\noverseer-disk /dev/disk3s5 239362496 200126072 12603448 95% /System/Volumes/Data\noverseer-pages 17179869184 16384 5000 280000 1500\noverseer-idle 81.82\n"
        self.assertEqual(read(said), {"cores": 10, "busy": 18, "memory": [286500 * 16384, 16 * GB], "disk": [12603448 * 1024, 239362496 * 1024]})

    def test_git_for_windows(self) -> None:
        """Its folder has a space in the name, and nothing says what is free with the files that are only at hand."""
        said = LINUX.replace("/dev/sda1", "C:/Program Files/Git").replace(" MemAvailable=16777216", "")
        self.assertEqual((read(said)["memory"], read(said)["disk"]), ([GB, 24 * GB], read(LINUX)["disk"]))

    def test_what_it_does_not_say_is_left_out(self) -> None:
        self.assertEqual(read("overseer-cores 4\noverseer-disk\noverseer-cpu\n"), {"cores": 4})
        self.assertEqual(read("sh: not found"), {})


class TestResources(ElsewhereCase):
    def setUp(self) -> None:
        super().setUp()
        home = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        home.start()
        self.addCleanup(home.stop)

    def there(self, found: "dict[str, object]") -> None:
        self.assertEqual(set(found), {"cores", "busy", "memory", "disk"})
        for free, every in (found["memory"], found["disk"]):  # type: ignore[misc]
            self.assertTrue(0 <= free <= every, found)

    def test_this_one_and_another_one(self) -> None:
        self.there(resources(""))
        add_computer("PC", "pc")
        self.there(resources("pc"))

    def test_without_a_shell_it_still_says_something(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": str(self.root)}):
            self.assertEqual(set(resources("")), {"cores", "disk"})

    def test_one_that_is_off(self) -> None:
        add_computer("PC", "pc")
        (self.root / "away").touch()
        with self.assertRaisesRegex(Unreachable, "does not answer"):
            resources("PC")
        with self.assertRaises(ValueError):
            resources("Moon")


if __name__ == "__main__":
    unittest.main()
