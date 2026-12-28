"""What of the terminal that Overseer was started in goes on to the agents, and what the user hides from them."""

from __future__ import annotations

import io
import os
import pathlib
import tempfile
import unittest
from typing import Dict, List, Optional
from unittest import mock

from overseer import cli, environment, tell
from overseer.config import load_config
from overseer.preflight import build_provider_env
from overseer.providers import CodexAdapter

from tests.helpers import CliCase

OF_A_SESSION = {"AI_AGENT": "x", "CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_MESSAGING_TOKEN": "x", "CLAUDE_CODE_SESSION_ID": "x"}
# The login and the settings of an account, and the keys of other work.
OF_THE_USER = {"PATH": "/nonexistent", "HOME": "/nonexistent", "CLAUDE_CODE_OAUTH_TOKEN": "x", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "9", "WORK_TOKEN": "s3cret", "Work_User": "x", "OTHER": "x"}


class TestWhatAnAgentGets(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)

    def missing(self, config: str = "{}") -> List[str]:
        (self.root / "overseer.json").write_text(config, encoding="utf-8")
        env = build_provider_env("claude", load_config(self.root), base_env={**OF_A_SESSION, **OF_THE_USER})
        return [name for name, value in OF_THE_USER.items() if env.get(name) != value] + [name for name in OF_A_SESSION if name in env]

    def test_all_but_what_is_of_the_session_that_overseer_was_started_in(self) -> None:
        self.assertEqual(self.missing(), [])

    def test_what_the_user_hides(self) -> None:
        environment.hide(["WORK_*", "OTHER"])
        environment.hide(["OTHER"])  # once is enough
        self.assertEqual((environment.hidden(), self.missing()), (["WORK_*", "OTHER"], ["WORK_TOKEN", "Work_User", "OTHER"]))
        environment.unhide(["WORK_*"])
        self.assertEqual(self.missing(), ["OTHER"])
        self.assertRaisesRegex(ValueError, "“WORK_\\*” is not hidden", environment.unhide, ["WORK_*"])

    def test_a_project_can_give_one_all_the_same(self) -> None:
        environment.hide(["OTHER"])
        self.assertEqual(self.missing('{"providers": {"claude": {"extra_env": {"OTHER": "x"}}}}'), [])

    def test_what_cannot_be_hidden(self) -> None:
        for name, why in (("*", "HOME and PATH"), ("p*", "hide PATH"), ("home", "hide HOME"), ("a b", "not the name"), ("A=b", "not the name"), ("", "not the name")):
            with self.subTest(name):
                self.assertRaisesRegex(ValueError, why, environment.hide, ["OTHER", name])
                self.assertEqual(environment.hidden(), [])

    def test_a_damaged_list_is_told(self) -> None:
        environment.hide(["OTHER"])
        path = self.root / "state" / "overseer" / environment.HIDDEN_NAME
        for text in ("[", '{"OTHER": 1}', "[1]", "null"):
            with self.subTest(text):
                path.write_text(text, encoding="utf-8")
                self.assertRaisesRegex(OSError, "does not say which variables are hidden", self.missing)

    def test_codex_does_not_get_it_back_from_its_copy_of_the_shell(self) -> None:
        account, mine = self.root / "account", self.root / ".codex"
        account.mkdir()
        mine.mkdir()

        def left_out(resume: Optional[str] = None, **env: str) -> List[str]:
            adapter = CodexAdapter(self.root, {"CODEX_HOME": str(account), **env})
            command = adapter.build_command("implement", self.root / "prompt.md", self.root / "out.md", self.root / "log", resume_id=resume)
            self.assertEqual(command[1], "exec" if resume or env else "app-server")
            return [option.partition("=")[2] for flag, option in zip(command, command[1:]) if flag == "-c" and option.startswith("shell_environment_policy.exclude=")]

        (self.root / "prompt.md").write_text("hi", encoding="utf-8")
        self.assertEqual(left_out(), [])
        environment.hide(["WORK_*", "OTHER"])
        for how in ({}, {"resume": "x"}, {"OVERSEER_LIVE_MESSAGES": "off"}):
            self.assertEqual(left_out(**how), ['["WORK_*", "OTHER"]'])
        table = """model = "x" # exclude = ["NOT_THIS"]
[shell_environment_policy]
include_only = ["PATH"]
# exclude = ["NOR_THIS"]
exclude = [
    "AWS_*", # not "THAT"
    'KEY[0-9]', "OTHER",
]
[other]
exclude = ["NOR_THAT"]
"""
        for text in (table, """shell_environment_policy = { inherit = "core", exclude = ["AWS_*", 'KEY[0-9]'] }""", """shell_environment_policy.exclude = ["AWS_*",'KEY[0-9]',]"""):
            with self.subTest(text):
                (account / "config.toml").write_text(text, encoding="utf-8")
                self.assertEqual(left_out(), ["""["WORK_*", "OTHER", "AWS_*", 'KEY[0-9]']"""])
        (mine / "config.toml").write_text("""[shell_environment_policy]\nexclude = ["OF_THE_PROJECT"]""", encoding="utf-8")
        self.assertEqual(left_out(), ["""["WORK_*", "OTHER", "AWS_*", 'KEY[0-9]', "OF_THE_PROJECT"]"""])


class TestTheCommand(CliCase):
    terminal = {**OF_A_SESSION, "WORK_TOKEN": "s3cret", "WORK_USER": "x"}

    def variables(self, *words: str) -> str:
        code, out, err = self.sb.run_cli(["variables", *words], extra_env=self.terminal)
        self.assertNotIn("s3cret", out + err)
        return f"{code}: {out}{err}"

    def test_hide_and_unhide(self) -> None:
        self.assertIn("0: Nothing is hidden", self.variables())
        self.assertEqual(self.variables("hide", "WORK_*"), "0: Hidden from the agents: WORK_*\nIn this terminal: WORK_TOKEN, WORK_USER\n")
        self.assertEqual(self.variables("hide", "NOBODY"), "0: Hidden from the agents: WORK_*, NOBODY\nIn this terminal: WORK_TOKEN, WORK_USER\n")
        self.assertEqual(self.variables("hide", "PATH"), "1: [overseer] “PATH” would hide PATH too, and nothing runs without that\n")
        self.assertEqual(self.variables("hide"), "1: [overseer] which ones? As in `overseer variables hide 'WORK_*'`\n")
        self.assertEqual(self.variables("unhide", "WORK_*"), "0: Hidden from the agents: NOBODY\nThis terminal has none of them\n")
        self.assertIn("0: Nothing is hidden", self.variables("unhide", "NOBODY"))
        self.assertIn("invalid choice", self.variables("WORK_*"))

    def test_what_overseer_itself_goes_on_with(self) -> None:
        self.variables("hide", "WORK_TOKEN")
        seen: Dict[str, List[str]] = {}

        def look(where: str) -> List[str]:
            seen[where] = [name for name in self.terminal if name in os.environ]
            raise KeyboardInterrupt

        with mock.patch.object(cli, "run_panel", side_effect=lambda *_a, **_k: look("panel")):
            self.sb.run_cli(["panel"], extra_env=self.terminal)
        with mock.patch.dict(os.environ, {**self.sb.env(), **self.terminal}), mock.patch.object(tell, "Overseer", side_effect=lambda *_a: look("run")), mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(b""))):
            self.assertRaises(KeyboardInterrupt, tell.main, [str(self.sb.repo), "--stories", ""])
        self.assertEqual(seen, {"panel": ["WORK_USER"], "run": ["WORK_USER"]})

    def test_a_damaged_list_starts_nothing(self) -> None:
        self.variables("hide", "WORK_TOKEN")
        (self.sb.home / ".local" / "state" / "overseer" / environment.HIDDEN_NAME).write_text("[", encoding="utf-8")
        for words in (["variables"], ["status"], ["do", "something"]):
            code, _out, err = self.sb.run_cli(words)
            self.assertEqual((code, "does not say which variables are hidden" in err), (1, True), err)
        self.assertEqual(self.sb.agent_runs(), [])


if __name__ == "__main__":
    unittest.main()
