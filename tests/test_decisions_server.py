"""ensure_decisions_server: the URL it returns is always the one of this repository's own server."""

from __future__ import annotations

import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import unittest
from typing import Dict, List

import overseer
from overseer.decisions import ensure_decisions_server

from tests.helpers import DecisionServersCase

CHILD_LAUNCHER = """
import pathlib, sys
from overseer.decisions import ensure_decisions_server
print(ensure_decisions_server(pathlib.Path(sys.argv[1]), port=int(sys.argv[2])))
"""


class TestDecisionsServer(DecisionServersCase):
    def test_two_repos_started_at_the_same_time_get_their_own_server(self) -> None:
        """Two tabs of a terminal that open the page at the same time, with the same port configured."""
        repo_a, repo_b = self.make_repo("A"), self.make_repo("B")
        barrier = threading.Barrier(2)
        result: Dict[str, object] = {}

        def start(key: str, repo: pathlib.Path) -> None:
            barrier.wait(timeout=5)
            try:
                result[key] = ensure_decisions_server(repo, port=self.base)
            except Exception as exc:  # noqa: BLE001
                result[key] = exc

        threads = [threading.Thread(target=start, args=("A", repo_a)), threading.Thread(target=start, args=("B", repo_b))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        for key, other in (("A", "B"), ("B", "A")):
            self.assertIsInstance(result.get(key), str, repr(result.get(key)))
            page = self.fetch(str(result[key]))
            self.assertTrue(f"MARKER-{key}" in page, key)
            self.assertFalse(f"MARKER-{other}" in page, key)

    def test_no_url_when_the_server_cannot_start(self) -> None:
        """Port 70000: a RuntimeError, the only error that the callers handle, and not a URL where nobody
        answers."""
        repo = self.make_repo("C")
        with self.assertRaises(RuntimeError):
            ensure_decisions_server(repo, port=70000)

    def test_port_of_a_program_that_listens_on_every_address_is_skipped(self) -> None:
        """macOS allows 127.0.0.1 to be bound on top of such a program, taking its local traffic."""
        repo = self.make_repo("G")
        with socket.socket() as foreign:
            foreign.bind(("0.0.0.0", self.base))
            foreign.listen(8)
            url = ensure_decisions_server(repo, port=self.base)
        self.assertNotIn(f":{self.base}/", url)
        self.assertIn("MARKER-G", self.fetch(url))

    def test_same_repo_asked_from_two_threads_gets_one_server(self) -> None:
        repo = self.make_repo("H")
        urls: List[str] = []
        threads = [threading.Thread(target=lambda: urls.append(ensure_decisions_server(repo, port=self.base))) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(urls), 4)
        self.assertEqual(len(set(urls)), 1)

    def test_no_url_for_a_foreign_listener_that_took_the_port(self) -> None:
        """Another program may take the port between the check and the bind."""
        repo = self.make_repo("D")
        foreign = socket.socket()
        foreign.bind(("127.0.0.1", self.base))  # taken, but it does not listen yet: it looks free
        timer = threading.Timer(1.0, lambda: foreign.listen(8))  # ...and accepts connections later
        timer.start()
        try:
            try:
                url = ensure_decisions_server(repo, port=self.base)
            except Exception:
                return
            self.assertTrue("MARKER-D" in (self.fetch(url)), url)
        finally:
            timer.cancel()
            timer.join(timeout=2)
            foreign.close()

    def test_changed_decisions_dir_is_served(self) -> None:
        """The `decisions_dir` of overseer.json changed while the first server ran."""
        repo = self.make_repo("E", marker="OLD-DIR-ITEM")
        self.make_repo("E", sub="alt", marker="NEW-DIR-ITEM")
        first = ensure_decisions_server(repo, port=self.base)
        self.assertTrue("OLD-DIR-ITEM" in (self.fetch(first)))
        second = ensure_decisions_server(repo, decisions_dir="alt", port=self.base)
        page = self.fetch(second)
        self.assertTrue("NEW-DIR-ITEM" in page, second)
        self.assertFalse("OLD-DIR-ITEM" in page)

    def test_server_does_not_outlive_the_process_that_started_it(self) -> None:
        repo = self.make_repo("F")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(pathlib.Path(overseer.__file__).resolve().parent.parent)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        child = subprocess.run(
            [sys.executable, "-c", CHILD_LAUNCHER, str(repo), str(self.base)],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(self.root),
            timeout=30,
            check=False,
        )
        self.assertEqual(child.returncode, 0, child.stderr[-400:])
        url = child.stdout.strip()
        still_up = True
        deadline = time.time() + 2.0
        while time.time() < deadline:
            still_up = "MARKER-F" in (self.fetch(url))
            if not still_up:
                break
            time.sleep(0.2)
        self.assertFalse(still_up, url)


if __name__ == "__main__":
    unittest.main()
