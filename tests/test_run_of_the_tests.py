"""`tools/test.py`: nothing that a test starts goes on when the run is over, however that ends."""

from __future__ import annotations

import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

from .helpers import is_running, wait_for

TOOL = pathlib.Path(__file__).resolve().parent.parent / "tools" / "test.py"
LEAVES = """
import os, pathlib, subprocess, tempfile, time, unittest

class TestIt(unittest.TestCase):
    def test_it(self):
        told = pathlib.Path(os.environ["TOLD"])
        left = subprocess.Popen(["/bin/sh", "-c", "trap '' TERM; n=0; while [ $n -lt 600 ]; do n=$((n+1)); sleep 0.1; done"], cwd=tempfile.mkdtemp(), start_new_session=True)
        told.with_suffix(".new").write_text(f"{left.pid} {os.getcwd()}")
        told.with_suffix(".new").rename(told)
        time.sleep(float(os.environ["GOES_ON"]))
"""


@unittest.skipUnless(os.name == "posix", "it looks for them where they work")
class TestNothingGoesOn(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        for name in ("tools", "src", "tests"):
            (self.root / name).mkdir()
        shutil.copy(TOOL, self.root / "tools" / "test.py")
        (self.root / "tests" / "__init__.py").touch()
        (self.root / "tests" / "test_it.py").write_text(LEAVES, encoding="utf-8")
        self.told = self.root / "told"

    def run_it(self, goes_on: float) -> "subprocess.Popen[str]":
        run = subprocess.Popen([sys.executable, str(self.root / "tools" / "test.py"), "--jobs", "1"], env={**os.environ, "TOLD": str(self.told), "GOES_ON": str(goes_on)}, stdout=subprocess.PIPE, text=True)
        self.addCleanup(run.communicate)
        self.addCleanup(run.kill)
        self.assertTrue(wait_for(self.told.exists))
        pid, where = self.told.read_text(encoding="utf-8").split(" ", 1)
        self.left, self.folder = int(pid), pathlib.Path(where).parent
        return run

    def test_after_the_last_test(self) -> None:
        run = self.run_it(0)
        said = run.communicate(timeout=60)[0]
        self.assertFalse(is_running(self.left))
        self.assertIn("Still at work after the tests, and ended now:\n- /bin/sh -c trap", said)
        self.assertIn("1 tests ran in", said)
        self.assertEqual((run.returncode, self.folder.exists()), (0, False))

    def test_when_the_run_is_stopped_or_killed(self) -> None:
        for signum in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signum=signum):
                self.told.unlink(missing_ok=True)
                run = self.run_it(600)
                self.assertTrue(is_running(self.left))
                run.send_signal(signum)
                self.assertTrue(wait_for(lambda: not is_running(self.left) and not self.folder.exists()))
