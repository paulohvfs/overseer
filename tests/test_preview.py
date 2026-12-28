"""`tools/preview.py`: what a preview puts into the folder that a panel runs from, and what it tells there."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

from tests import helpers  # noqa: F401  (keeps the suite apart from this machine)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import preview  # noqa: E402

sys.path.pop(0)

RELEASED = "## [1.0.0] - 2026-01-01\n\n- The first one.\n"


class TestPreview(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.folder = pathlib.Path(temporary.name).resolve() / "ours", pathlib.Path(temporary.name).resolve() / "preview"
        package = self.root / "src" / "overseer"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text('__version__ = "1.0.0"\n')
        for name in ("cli", "panel", "old"):
            (package / f"{name}.py").write_text("")
        self.unreleased("### Added\n\n- A door.\n\n### Fixed\n\n- A window.")

    def unreleased(self, text: str) -> None:
        (self.root / "CHANGELOG.md").write_text(f"# Changelog\n\n## [Unreleased]\n\n{text}\n\n{RELEASED}")

    def test_each_tells_what_is_new_in_it(self) -> None:
        self.assertEqual(preview.make(self.folder, "1.1.0", self.root), "## [1.1.0-preview1]\n\n### Added\n\n- A door.\n\n### Fixed\n\n- A window.")
        self.unreleased("### Added\n\n- A door.\n- A roof.\n\n### Fixed\n\n- A window that closes.")
        (self.root / "src" / "overseer" / "old.py").unlink()
        self.assertEqual(preview.make(self.folder, None, self.root), "## [1.1.0-preview2]\n\n### Added\n\n- A roof.\n\n### Fixed\n\n- A window that closes.")
        text = (self.folder / "CHANGELOG.md").read_text()
        self.assertEqual([line for line in text.splitlines() if line.startswith("## ")], ["## [1.1.0-preview2]", "## [1.1.0-preview1]", "## [1.0.0] - 2026-01-01"])
        self.assertIn("- A window.\n", text)  # the first one stays as it told it
        self.assertEqual(sorted(p.name for p in (self.folder / "src" / "overseer").glob("*.py*")), ["__init__.py", "cli.py", "panel.py"])
        self.assertEqual(preview.installed(self.folder / "src" / "overseer"), "1.1.0-preview2")

    def test_what_cannot_be_one_leaves_the_folder_as_it_was(self) -> None:
        with self.assertRaisesRegex(preview.NoPreview, "--next"):
            preview.make(self.folder, None, self.root)
        preview.make(self.folder, "1.1.0", self.root)
        before = {p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        with self.assertRaisesRegex(preview.NoPreview, "is new"):
            preview.make(self.folder, None, self.root)
        self.unreleased("- A cellar.")
        (self.root / "src" / "overseer" / "cli.py").write_text("import nothing_like_this\n")
        with self.assertRaisesRegex(preview.NoPreview, "nothing_like_this"):
            preview.make(self.folder, None, self.root)
        self.assertEqual({p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}, before)
        with self.assertRaisesRegex(preview.NoPreview, "something else"):
            preview.make(self.root / "src", "1.1.0", self.root)


if __name__ == "__main__":
    unittest.main()
