"""The first use of a project: the command of its tests is found, tried and kept, and one story begins."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any, Dict
from unittest import mock

from overseer import first_use, panel, tell
from overseer.config import ConfigError, OverseerConfig, load_config
from overseer.first_use import Trial, clean_command, find_command, keep_command
from overseer.quotas import ProviderQuota
from overseer.signed_in import has_login
from overseer.stories import StoryBook

from .helpers import Harness, implement_then_approve, wait_for
from .test_panel import PanelCase

PYTHON = "python" if os.name == "nt" else "python3"


class FilesCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve() / "project"
        self.root.mkdir()

    def write(self, files: Dict[str, str]) -> None:
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")


class FindTests(FilesCase):
    def test_what_the_files_of_a_project_say(self) -> None:
        scripts = json.dumps({"scripts": {"test": "vitest run"}})
        for files, command, file in (
            ({"package.json": scripts}, "npm test", "package.json"),
            ({"package.json": scripts, "pnpm-lock.yaml": ""}, "pnpm test", "package.json"),
            ({"package.json": scripts, "bun.lock": ""}, "bun run test", "package.json"),
            ({"package.json": json.dumps({"packageManager": "yarn@4.1.0", "scripts": {"test": "jest"}})}, "yarn test", "package.json"),
            ({"package.json": json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}), "go.mod": "module x"}, "go test ./...", "go.mod"),
            ({"Makefile": "build:\n\tcc a.c\ntest: build\n\t./a.out\n"}, "make test", "Makefile"),
            ({"Makefile": "test := 3\ntests:\n\ttrue\n", "Cargo.toml": ""}, "cargo test", "Cargo.toml"),
            ({"pyproject.toml": "[tool.pytest.ini_options]\n"}, f"{PYTHON} -m pytest", "pyproject.toml"),
            ({"pyproject.toml": "[tool.pytest.ini_options]\n", "uv.lock": ""}, "uv run pytest", "pyproject.toml"),
            ({"pyproject.toml": "[project]\n", "tests/test_a.py": ""}, f"{PYTHON} -m unittest discover -s tests", "tests/test_a.py"),
            ({"tests/__init__.py": "", "tests/test_a.py": ""}, f"{PYTHON} -m unittest discover -s tests -t .", "tests/test_a.py"),
            ({"manage.py": "import django"}, f"{PYTHON} manage.py test", "manage.py"),
            ({"Gemfile": "", ".rspec": ""}, "bundle exec rspec", ".rspec"),
            ({"composer.json": json.dumps({"scripts": {"test": ["@lint", "phpunit"]}})}, "composer test", "composer.json"),
            ({"Shop.sln": ""}, "dotnet test", "Shop.sln"),
            ({"README.md": "npm test"}, "", ""),
            ({"package.json": "{"}, "", ""),
            ({"package.json": "[1]"}, "", ""),
            ({"package.json": '{"scripts": 3}'}, "", ""),
        ):
            with self.subTest(files=files), tempfile.TemporaryDirectory() as td:
                self.root = pathlib.Path(td)
                self.write(files)
                self.assertEqual(find_command(self.root), first_use.Found(command, file))
        self.assertEqual(find_command(self.root / "gone"), first_use.Found())

    @unittest.skipIf(os.name == "nt", "a link needs a right there")
    def test_a_link_out_of_the_project_is_not_read(self) -> None:
        other = self.root.parent / "package.json"
        other.write_text(json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8")
        (self.root / "package.json").symlink_to(other)
        self.assertEqual(find_command(self.root).command, "")


class WordsTests(unittest.TestCase):
    def test_the_first_sentence_is_the_title(self) -> None:
        for text, title, about in (
            ("A search field above the list. It finds stalls by name.", "A search field above the list", "It finds stalls by name."),
            ("A search field\nIt finds stalls\nand what they sell", "A search field", "It finds stalls\nand what they sell"),
            ("  Fix the search. ", "Fix the search", ""),
            ("Update to version 2.0 of the map", "Update to version 2.0 of the map", ""),
            ("Does it open? It should open at once", "Does it open", "It should open at once"),
            ("Dark mode", "Dark mode", ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(first_use.first_sentence(text), (title, about))


class KeepTests(FilesCase):
    def test_it_goes_into_the_file_that_is_there_and_the_rest_stays(self) -> None:
        self.assertEqual(keep_command(self.root, "npm test"), "overseer.json")
        self.assertEqual(json.loads((self.root / "overseer.json").read_text()), {"verify_command": "npm test"})
        (self.root / "overseer.json").unlink()
        self.write({".overseer.json": '{\n\t"project_name": "Café",\n\t"weekly_limit_pct": 70\n}\n'})
        self.assertEqual(keep_command(self.root, "make test"), ".overseer.json")
        self.assertEqual((self.root / ".overseer.json").read_text(encoding="utf-8"), '{\n\t"project_name": "Café",\n\t"weekly_limit_pct": 70,\n\t"verify_command": "make test"\n}\n')
        self.assertEqual(load_config(self.root).verify_command, "make test")
        self.assertFalse((self.root / "overseer.json").exists())

    def test_a_file_that_is_not_valid_is_left_alone(self) -> None:
        self.write({"overseer.json": '{"verify_command": '})
        with self.assertRaises(ConfigError):
            keep_command(self.root, "npm test")
        self.assertEqual((self.root / "overseer.json").read_text(), '{"verify_command": ')

    def test_one_line(self) -> None:
        self.assertEqual(clean_command("  npm test \n"), "npm test")
        for text in ("", " \n", "npm test\nrm x", "a\0b", "x" * 2001):
            with self.subTest(text=text[:20]), self.assertRaises(ValueError):
                clean_command(text)


class TrialTests(FilesCase):
    def tried(self, code: str, limit: float = 60) -> Dict[str, Any]:
        (self.root / "t.py").write_text(code, encoding="utf-8")
        trial = Trial(self.root, f'"{sys.executable}" t.py', limit)
        self.addCleanup(trial.stop)
        wait_for(lambda: trial.state != "running")
        return trial.to_dict()

    def test_how_it_ends(self) -> None:
        passed = self.tried("print('all good')")
        self.assertEqual((passed["state"], passed["said"]), ("passed", []))
        failed = self.tried("print('\\x1b[31m1 failed\\x1b[0m'); print(); raise SystemExit(3)")
        self.assertEqual((failed["state"], failed["said"]), ("failed", ["1 failed"]))
        self.assertGreater(failed["seconds"], 0)
        slow = self.tried("import time; print('waits', flush=True); time.sleep(60)", limit=1.5)
        self.assertEqual((slow["state"], slow["said"]), ("slow", ["waits"]))

    def test_it_can_be_stopped(self) -> None:
        trial = Trial(self.root, f'"{sys.executable}" -c "import time; time.sleep(60)"', 60)
        self.assertEqual(trial.to_dict()["state"], "running")
        trial.stop()
        self.assertEqual(trial.to_dict()["state"], "stopped")


class SetupTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve)
        (self.h.repo / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8")
        self.quotas = {"claude": ProviderQuota(provider="claude", status="available"), "codex": ProviderQuota(provider="codex", status="no_data"), "antigravity": ProviderQuota(provider="antigravity", status="unavailable")}
        self.problems = {"any_provider": "no agent CLI found"}
        usage = mock.patch.object(panel.Project, "_read_usage", lambda _self: {"quotas": self.quotas, "env": {name: {"HOME": str(self.root / "home")} for name in self.quotas}, "problems": self.problems})
        usage.start()
        self.addCleanup(usage.stop)
        emails = mock.patch.object(panel.Project, "_emails", lambda *_: {"claude": "ana@market.example"})
        emails.start()
        self.addCleanup(emails.stop)
        self.open_panel(self.h.repo)

    def setup_now(self) -> Any:
        return self.get("overview")["setup"]

    def test_who_is_ready_and_what_the_others_miss(self) -> None:
        told = self.get("overview")
        agents = {a.pop("name"): a for a in told["setup"]["agents"]}
        self.assertEqual(agents["claude"], {"state": "ready", "email": "ana@market.example"})
        self.assertEqual((agents["codex"]["state"], agents["codex"]["command"].endswith("codex login")), ("login", True))
        self.assertEqual([agents[name] for name in ("antigravity", "opencode")], [{"state": "missing", "link": first_use.INSTALL[name]} for name in ("antigravity", "opencode")])
        self.assertEqual(told["problem"], "")  # the first question says it, with what to do
        self.quotas["codex"] = ProviderQuota(provider="codex", status="unpaid")
        self.assertEqual(self.post("setup", action="look"), (200, {}))
        self.assertEqual(self.setup_now()["agents"][1], {"name": "codex", "state": "off"})

    def test_the_command_is_tried_and_kept(self) -> None:
        setup = self.setup_now()
        self.assertEqual((setup["found"], setup["command"], setup["trial"]), ({"command": "npm test", "file": "package.json"}, "", None))
        command = f'"{sys.executable}" -c "print(1)"'
        self.assertEqual(self.post("setup", action="try", command=command)[0], 200)
        wait_for(lambda: self.setup_now()["trial"]["state"] == "passed")
        self.assertEqual(self.post("setup", action="use", command=command), (200, {"file": "overseer.json"}))
        self.assertEqual((self.setup_now()["command"], self.get("overview")["gates"]["command"]), (command, command))
        self.assertEqual(self.post("setup", action="untested")[0], 200)
        self.assertEqual((self.setup_now()["command"], self.setup_now()["untested"]), ("", True))
        self.assertEqual(self.post("setup", action="use", command="a\nb")[0], 409)
        self.assertEqual(self.post("setup", action="dance")[0], 400)

    def test_one_at_a_time_and_stopped_by_the_user(self) -> None:
        command = f'"{sys.executable}" -c "import time; time.sleep(60)"'
        self.assertEqual(self.post("setup", action="try", command=command)[0], 200)
        self.assertEqual(self.post("setup", action="try", command=command)[0], 409)
        self.assertEqual(self.post("setup", action="stop")[0], 200)
        self.assertEqual(self.setup_now()["trial"]["state"], "stopped")

    def test_the_first_words_are_the_first_story(self) -> None:
        self.assertEqual(self.post("setup", action="agents")[0], 200)
        self.assertTrue(self.setup_now()["seen"])
        with mock.patch.object(panel.Project, "begin", side_effect=panel.Refused("nobody can work now", 409)):
            self.assertEqual(self.post("setup", action="start", text="A search field")[0], 409)
        self.assertIsNotNone(self.setup_now())  # it did not begin, so it still asks
        self.assertEqual(self.post("setup", action="start", text="")[0], 409)  # nothing says what to build
        self.problems.clear()
        with mock.patch.object(tell, "start_stories") as started:
            self.assertEqual(self.post("setup", action="start", text="A search field\nIt finds stalls")[0], 200)
        started.assert_called_once_with(self.h.repo.resolve(), False)
        told = self.get("overview")
        self.assertEqual([(s["title"], s["about"], s["by"]) for s in told["stories"]["stories"]], [("A search field", "It finds stalls", "user")])
        self.assertIsNone(told["setup"])

    def test_not_where_something_was_planned_or_done(self) -> None:
        book = StoryBook(self.h.repo)
        story = book.add("One of mine")
        self.assertIsNone(self.setup_now())
        book.remove(story["id"])
        self.assertIsNotNone(self.setup_now())
        with mock.patch.object(panel.Project, "turns", lambda *_a, **_k: [{"provider": "claude", "role": "implement", "log": "x", "at": time.time()}]):
            self.assertIsNone(panel.Project(self.h.repo)._setup(None, {}, True))


class LoginTests(FilesCase):
    def test_what_says_that_an_agent_can_work(self) -> None:
        config, env = OverseerConfig(repo_root=self.root), {"HOME": str(self.root)}
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertEqual([has_login(name, config, env) for name in ("claude", "codex", "opencode")], [False, False, False])
            self.write({".claude/.credentials.json": "{}", ".codex/auth.json": '{"auth_mode": "apikey"}'})
            self.assertEqual([has_login(name, config, {**env, "CODEX_HOME": str(self.root / ".codex")}) for name in ("claude", "codex")], [True, True])
            self.assertTrue(has_login("opencode", config, {**env, "OPENCODE_API_KEY": "k"}))


if __name__ == "__main__":
    unittest.main()
