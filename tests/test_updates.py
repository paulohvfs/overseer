"""A newer version: how the panel hears of it, takes it, and has the runs go on with it."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from overseer import __version__, updates
from overseer.live import take_requests
from overseer.updates import CannotUpdate, Updates, Way

from .helpers import git, init_repo, is_running, wait_for

SOURCE = pathlib.Path(updates.__file__).resolve().parents[1]
NEWER = "99.1.0"


class FakeProject:
    """A project as the panel has it, with a run that does what the test says."""

    def __init__(self, root: pathlib.Path, name: str = "bay", **live: Any) -> None:
        self.id, self.state_dir, self.name = name, root / name, name
        self.state_dir.mkdir(parents=True)
        self.runs, self.did = True, []  # type: ignore[var-annotated]
        self.live = {"version": "0.1.0", "always": True, "loop": True, "pid": 7, "goal": "Light it", **live}
        self.tell()

    def tell(self, **what: Any) -> None:
        self.live.update(what)
        (self.state_dir / "live.json").write_text(json.dumps(self.live), encoding="utf-8")

    def running(self) -> bool:
        return self.runs

    def config(self) -> Any:
        return mock.Mock(project_name=self.name.capitalize())

    def control(self, action: str) -> None:
        self.did.append(action)

    def begin(self, goal: str, steps: Any, always: Any, *, way: str) -> None:
        self.did.append((goal, steps, always, way))


class UpdateCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.package = self.root / "checkout" / "src" / "overseer"
        self.package.mkdir(parents=True)
        self.files(__version__)
        self.asked: List[str] = []
        self.answer: Any = {"tag_name": f"v{NEWER}", "html_url": f"{updates.PLACE}/releases/tag/v{NEWER}", "body": "- It rings"}
        for change in (mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}), mock.patch.object(updates, "_ps", lambda _field, pid: "python -m overseer.tell" if pid == 7 else "overseer")):
            change.start()
            self.addCleanup(change.stop)
        os.environ.pop(updates.OFF, None)
        self.updates = self.panel()

    def files(self, version: str) -> None:
        (self.package / "__init__.py").write_text(f'"""x"""\n__version__ = "{version}"\n', encoding="utf-8")

    def panel(self) -> Updates:
        def fetch(url: str) -> Any:
            self.asked.append(url)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

        return Updates(fetch, self.package)

    def told(self, *projects: FakeProject) -> Dict[str, Any]:
        return self.updates.told(projects) or {}


class TestWhatIsNew(UpdateCase):
    def test_the_order_of_versions(self) -> None:
        row = ["", "main", "0.9.0", "0.15.0", "0.16.0-preview2", "0.16.0-preview10", "v0.16.0", "0.16.1", "1.0"]
        self.assertEqual(sorted(reversed(row), key=updates.order)[2:], row[2:])

    def test_the_files_changed(self) -> None:
        self.assertIsNone(self.updates.told([]))
        self.files("0.16.0-preview3")
        self.assertEqual({k: self.told()[k] for k in ("kind", "to", "from", "runs")}, {"kind": "ready", "to": "0.16.0-preview3", "from": __version__, "runs": []})
        self.assertEqual(self.told(FakeProject(self.root))["runs"], ["Bay"])
        (self.package / "__init__.py").unlink()  # in the middle of an installation
        self.assertIsNone(self.updates.told([]))

    def test_a_release(self) -> None:
        self.updates.look(1000.0)
        self.updates.look(1000.0 + updates.LOOK_SECONDS - 1)
        self.assertEqual(self.asked, [updates.LATEST])
        told = self.told(FakeProject(self.root))
        self.assertEqual((told["kind"], told["to"], told["alone"], told["runs"]), ("release", NEWER, False, []))
        self.assertIn("#install", told["command"])
        self.assertEqual(self.updates.news(), {"version": NEWER, "text": "- It rings", "page": f"{updates.PLACE}/releases/tag/v{NEWER}"})
        self.updates = self.panel()  # it is known after a restart, too
        self.assertEqual(self.told()["to"], NEWER)
        self.files(NEWER)
        self.assertEqual(self.told()["kind"], "ready")
        self.updates.look(1000.0 + updates.LOOK_SECONDS)
        self.assertEqual(len(self.asked), 2)

    def test_what_is_no_news(self) -> None:
        for n, answer in enumerate((OSError("no network"), {}, [], {"tag_name": "nightly"}, {"tag_name": f"v{__version__}"}, {"tag_name": "v0.0.1"})):
            with self.subTest(answer=answer):
                self.answer = answer
                self.updates.look(1e6 * (n + 1))
                self.assertIsNone(self.updates.told([]))
        self.assertEqual(len(self.asked), 6)
        self.answer = {"tag_name": NEWER, "html_url": "https://evil.test/"}
        self.updates.look(1e8)
        self.assertEqual(self.told()["page"], updates.PLACE)
        os.environ[updates.OFF] = "1"
        self.assertIsNone(self.updates.told([]))
        self.updates.look(1e9)
        self.assertEqual(len(self.asked), 7)

    def test_the_part_of_the_changelog(self) -> None:
        text = "# Changelog\n\n## [Unreleased]\n\n- Soon\n\n## [0.17.0] - x\n\n- Bells\n\n## [0.16.0]\n\n- Lamps\n\n## [0.15.0]\n\n- Old\n"
        self.assertEqual(updates.news(text, "0.15.0", "0.17.0"), "## [0.17.0] - x\n\n- Bells\n\n## [0.16.0]\n\n- Lamps")
        self.assertEqual(updates.news(text, "0.17.0", "0.18.0-preview1"), "## [Unreleased]\n\n- Soon")
        self.assertEqual(updates.news("", "0.1", "0.2"), "")
        (self.package.parents[1] / "CHANGELOG.md").write_text(f"## [{NEWER}]\n\n- Bells\n", encoding="utf-8")
        self.files(NEWER)
        self.assertEqual(self.updates.news(), {"version": NEWER, "text": f"## [{NEWER}]\n\n- Bells", "page": ""})


class TestInstall(UpdateCase):
    def way(self, url: str, *, editable: bool, place: Optional[pathlib.Path] = None) -> Way:
        source = json.dumps({"url": url, "dir_info": {"editable": editable}})
        with mock.patch.object(updates.metadata, "distribution", return_value=mock.Mock(read_text=lambda _name: source, locate_file=lambda _name: place or self.package)):
            return updates.way_of(self.package)

    def test_how_it_was_installed(self) -> None:
        checkout = self.root / "checkout"
        url, pull = checkout.as_uri(), ("git", "-C", str(checkout), "pull", "--ff-only")
        self.assertEqual(self.way(url, editable=True), Way(None, (), False))  # a folder that is no checkout
        (checkout / ".git").mkdir()
        self.assertEqual(self.way(url, editable=True), Way(checkout, (pull,), True))
        plain = self.way(url, editable=False)
        self.assertEqual((plain.alone, plain.commands[0], plain.commands[1][1:]), (False, pull, ("-m", "pip", "install", str(checkout))))
        (self.root / "pipx_metadata.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(sys, "prefix", str(self.root)), mock.patch.object(updates.shutil, "which", return_value="/bin/pipx"):
            self.assertEqual(self.way(url, editable=False), Way(checkout, (pull, ("pipx", "upgrade", self.root.name)), True))
        self.assertEqual(self.way("https://github.com/ada/overseer", editable=False), Way(None, (), False))
        self.assertEqual(self.way(url, editable=False, place=self.root), Way(None, (), False))  # this one is another Overseer

    def test_a_release_is_brought_into_the_checkout(self) -> None:
        above = init_repo(self.root / "above")
        (above / "src" / "overseer").mkdir(parents=True)
        (above / "src" / "overseer" / "__init__.py").write_text(f'__version__ = "{__version__}"\n', encoding="utf-8")
        git(above, "add", "-A")
        git(above, "commit", "-q", "-m", "one")
        here = self.root / "here"
        subprocess.run(["git", "clone", "-q", str(above), str(here)], check=True)
        self.updates = Updates(lambda _url: self.answer, here / "src" / "overseer")
        way = Way(here, (("git", "-C", str(here), "pull", "--ff-only"),), True)
        with mock.patch.object(updates, "way_of", return_value=way):
            with self.assertRaisesRegex(CannotUpdate, "nothing newer"):
                self.updates._install()
            (above / "src" / "overseer" / "__init__.py").write_text(f'__version__ = "{NEWER}"\n', encoding="utf-8")
            git(above, "commit", "-q", "-a", "-m", "two")
            (here / "README.md").write_text("mine", encoding="utf-8")
            with self.assertRaisesRegex(CannotUpdate, "not committed"):
                self.updates._install()
            git(here, "checkout", "-q", "README.md")
            self.updates._install()
        self.assertEqual(updates.installed(here / "src" / "overseer"), NEWER)
        with mock.patch.object(updates, "way_of", return_value=Way(None, (), False)), self.assertRaisesRegex(CannotUpdate, "cannot tell how"):
            self.updates._install()

    def test_the_panel_stays_when_the_new_version_does_not_start(self) -> None:
        self.files(NEWER)
        left: List[str] = []
        self.updates.leave = lambda: left.append("left")
        with mock.patch.object(updates, "_starts", side_effect=CannotUpdate("no module named bell")):
            self.updates._take()
        self.assertEqual((left, self.updates.again, self.told()["trouble"], self.told()["busy"]), ([], False, "no module named bell", False))
        with mock.patch.object(updates, "_starts"):
            self.updates._take()
        self.assertEqual((left, self.updates.again), (["left"], True))
        with self.assertRaisesRegex(CannotUpdate, "No module named"):
            updates._run([sys.executable, "-c", "import bell"])


class TestTheRuns(UpdateCase):
    def test_which_ones_can_go_on(self) -> None:
        def runs(name: str, **live: Any) -> FakeProject:
            return FakeProject(self.root, name, **live)

        found = [runs("old"), runs("new", version=__version__), runs("ends", always=False), runs("asked", loop=False), runs("terminal", pid=8), runs("odd", pid="7")]
        idle = runs("idle")
        idle.runs = False
        self.assertEqual([p.name for p in self.updates.older_runs([*found, idle])], ["old"])
        told = self.told(*found)
        self.assertEqual((told["kind"], told["to"], told["runs"], told["meanwhile"]), ("runs", __version__, ["Old"], False))
        beside = [{"hand": 1, "phase": "agent"}]
        self.assertTrue(self.told(runs("renews", renews=True, hands=beside))["meanwhile"])
        self.assertFalse(self.told(*found, runs("renews too", renews=True, hands=beside))["meanwhile"])  # one of them ends first
        self.assertFalse(self.told(runs("alone", renews=True))["meanwhile"])  # it is at a step itself

    def go(self, *steps: Tuple[Dict[str, Any], bool], **live: Any) -> FakeProject:
        """What it does with a run that tells this, one look after the other, and whether it is there."""
        project = FakeProject(self.root, f"p{len(list(self.root.glob('p*')))}", **live)
        self.updates.take([project])
        for what, running in steps:
            project.tell(**what)
            project.runs = running
            self.updates.follow([project])
        return project

    def test_one_goes_on_with_the_new_version(self) -> None:
        for live, begun in (({}, ("Light it", None, True, "")), ({"stories": True}, ("", None, True, "stories"))):
            with self.subTest(live=live):
                project = self.go(({}, True), ({}, True), ({"pausing": "pause"}, True), ({"pausing": "pause"}, False), ({}, False), **live)
                self.assertEqual(project.did, ["pause", begun])
                self.assertEqual(self.updates._renewing(), {})

    def test_one_whose_agents_work_on_becomes_the_new_version(self) -> None:
        project = self.go(({}, True), ({"renewing": True}, True), ({"renewing": True}, True), ({"version": __version__, "renewing": None}, True), ({}, False), renews=True, stories=True)
        self.assertEqual((project.did, self.updates._renewing()), (["renew"], {}))

    def test_one_that_does_not_become_it_is_started_again(self) -> None:
        project = self.go(({}, True), ({"renewing": True}, True), ({}, False), ({}, False), renews=True, stories=True)
        self.assertEqual((project.did, self.updates._renewing()), (["renew", ("", None, True, "stories")], {}))

    def test_it_is_told_until_then_and_a_new_panel_knows(self) -> None:
        for renews in (False, True):
            with self.subTest(renews=renews):
                project = self.go(({}, True), renews=renews, hands=[{"hand": 1, "phase": "agent"}])
                self.updates = self.panel()
                told = self.told(project)
                self.assertEqual((told["kind"], told["runs"], told["meanwhile"]), ("renewing", [project.name.capitalize()], renews))

    def test_the_user_has_the_last_word(self) -> None:
        cases: Dict[str, List[Tuple[Dict[str, Any], bool]]] = {
            "went on": [({}, True), ({"pausing": "pause"}, True), ({"pausing": ""}, True), ({}, False)],
            "stopped": [({}, True), ({"pausing": "pause"}, True), ({"pausing": "stop"}, False)],
            "another run": [({}, True), ({"pid": 9}, True), ({"pausing": "pause"}, False)],
            "ended before": [({}, False)],
        }
        for name, steps in cases.items():
            with self.subTest(name):
                did = self.go(*steps).did
                self.assertEqual(did, [] if name == "ended before" else ["pause"])
                self.assertEqual(self.updates._renewing(), {})
        for wish in ("pause", "stop"):
            with self.subTest(meanwhile=wish):
                self.assertEqual(self.go(({}, True), ({"renewing": True}, True), ({"renewing": False, "pausing": wish}, True), ({}, False), renews=True).did, ["renew"])
                self.assertEqual(self.updates._renewing(), {})

    def test_one_that_does_not_hear_it_is_let_go(self) -> None:
        with mock.patch.object(updates, "UNHEARD_SECONDS", 0.0):
            self.assertEqual(self.go(({}, True), ({}, True), ({"pausing": "pause"}, False)).did, ["pause"])
        self.assertEqual(self.updates._renewing(), {})

    def test_one_that_does_not_start_again_is_told(self) -> None:
        project = FakeProject(self.root)
        self.updates.take([project])
        self.updates.follow([project])
        project.begin = mock.Mock(side_effect=RuntimeError("nobody can work now"))  # type: ignore[method-assign]
        project.tell(pausing="pause")
        project.runs = False
        self.updates.follow([project])
        self.assertEqual(self.told(project)["trouble"], "Bay did not start again: nobody can work now")


class TestTheWholeWay(unittest.TestCase):
    def test_a_panel_gives_its_place_to_the_new_version(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name).resolve()
        repo, home = init_repo(root), root / "home"
        home.mkdir()
        shutil.copytree(SOURCE, root / "src", ignore=shutil.ignore_patterns("__pycache__"))
        first, often = root / "src" / "overseer" / "__init__.py", root / "src" / "overseer" / "updates.py"
        often.write_text(often.read_text(encoding="utf-8").replace("FOLLOW_SECONDS = 2.0", "FOLLOW_SECONDS = 0.02"), encoding="utf-8")
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(root / "src"), updates.OFF: "1"}
        run = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "overseer.tell"])
        self.addCleanup(run.wait, 10)
        self.addCleanup(run.kill)
        (repo / ".overseer").mkdir()
        for name, what in (("lock", {"pid": run.pid, "acquired_at": time.time()}), ("live", {"pid": run.pid, "version": __version__, "phase": "between", "always": True, "loop": True})):
            (repo / ".overseer" / f"{name}.json").write_text(json.dumps(what), encoding="utf-8")
        said = root / "said.txt"
        with said.open("w") as out:
            panel = subprocess.Popen([sys.executable, "-u", "-m", "overseer.cli", "panel", "--no-open", "--port", "0"], cwd=repo, env=env, stdout=out, stderr=out, stdin=subprocess.DEVNULL)
        self.addCleanup(panel.wait, 10)
        self.addCleanup(panel.terminate)

        def until(form: str) -> "re.Match[str]":
            end = time.monotonic() + 30
            while time.monotonic() < end:
                found = re.search(form, said.read_text(encoding="utf-8"))
                if found:
                    return found
                time.sleep(0.05)
            raise AssertionError(said.read_text(encoding="utf-8"))

        address, key = until(r"panel: (http://127\.0\.0\.1:\d+)/#token=([^&\s]+)").groups()

        def ask(path: str, body: Optional[Dict[str, Any]] = None, at: str = "") -> bytes:
            request = urllib.request.Request((at or address) + path, data=None if body is None else json.dumps(body).encode(), headers={"X-Overseer-Token": key, "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=20) as reply:
                return bytes(reply.read())

        self.assertIsNone(json.loads(ask("/api/projects"))["update"])
        script = root / "src" / "overseer" / "panel_web" / "panel.js"
        script.write_text("// of the new version @VERSION@\n", encoding="utf-8")
        first.write_text(re.sub(r"__version__ = .*", f'__version__ = "{NEWER}"', first.read_text(encoding="utf-8")), encoding="utf-8")
        self.assertIn(f"const VERSION = '{__version__}'".encode(), ask("/panel.js"))  # the page of the version that answers it
        self.assertEqual(json.loads(ask("/api/projects"))["update"]["to"], NEWER)
        ask("/api/update", {})
        again = until(rf"updated from {re.escape(__version__)} to {re.escape(NEWER)}\.\n(?:.*\n)*?Overseer panel: (http://127\.0\.0\.1:\d+)/").group(1)
        told = json.loads(ask("/api/projects", at=again))
        self.assertEqual((told["version"], told["update"]["kind"], told["update"]["runs"], panel.poll()), (NEWER, "renewing", [repo.name], None))
        with mock.patch.dict(os.environ, {"HOME": str(home)}):  # the run goes on with the new version, without another word of the user
            self.assertTrue(wait_for(lambda: [asked["kind"] for asked in take_requests(repo)] == ["pause"]))
        self.assertEqual(ask("/panel.js", at=again), f"// of the new version {NEWER}\n".encode())

    @unittest.skipUnless(os.name == "posix", "a program that becomes another one")
    def test_what_a_cli_is_asked_ends_before_that(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name).resolve()
        (root / "tmp").mkdir()
        cli, panel = root / "devin", root / "panel.py"
        # It does not leave when its terminal is gone, as Devin does not
        cli.write_text(f"#!{sys.executable}\nimport os, pathlib, time\npathlib.Path({str(root / 'pid')!r}).write_text(str(os.getpid()) + ' ')\ntime.sleep(60)\n", encoding="utf-8")
        cli.chmod(0o755)
        panel.write_text(
            "import os, pathlib, sys, time\n"
            "from overseer import quotas, updates\n"
            "root = pathlib.Path(sys.argv[1])\n"
            "if os.environ.get('AGAIN'):\n"
            "    sys.exit(print('again'))\n"
            "quotas._in_background(root / 'kept', lambda: quotas.ask_devin_usage(dict(os.environ), str(root / 'devin')))\n"
            "while not (root / 'pid').is_file() or not (root / 'pid').read_text().endswith(' '):\n"
            "    time.sleep(0.01)\n"
            "updates.restart(AGAIN='1')\n",
            encoding="utf-8",
        )
        env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(SOURCE), "TMPDIR": str(root / "tmp")}
        done = subprocess.run([sys.executable, str(panel), str(root)], env=env, capture_output=True, text=True, timeout=50)
        pid = int((root / "pid").read_text())
        left = is_running(pid)
        if left:
            os.kill(pid, signal.SIGKILL)
        self.assertEqual((done.stdout, done.stderr, left, os.listdir(root / "tmp")), ("again\n", "", False, []))


if __name__ == "__main__":
    unittest.main()
