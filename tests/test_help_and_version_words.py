"""`overseer help` and `overseer version` answer locally, like the flags of the same name."""

from __future__ import annotations

import contextlib
import io
import unittest
from typing import List, Tuple
from unittest import mock

from overseer import cli


class TestHelpAndVersionWords(unittest.TestCase):
    def _run(self, argv: List[str]) -> Tuple[object, str]:
        out = io.StringIO()
        # An Overseer is only created to run something: a turn, in the case of a prompt.
        with mock.patch.object(cli, "Overseer", side_effect=AssertionError("not answered locally")), \
                contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            cli.main(argv)
        return ctx.exception.code, out.getvalue()

    def test_words_print_the_same_as_the_flags(self) -> None:
        for word in ("help", "version"):
            expected = self._run([f"--{word}"])
            self.assertEqual(expected[0], 0)
            for argv in ([word], [word.upper()], ["--json", word], [word, "--json"]):
                with self.subTest(argv=argv):
                    self.assertEqual(self._run(argv), expected)

    def test_help_about_these_words(self) -> None:
        for word in ("help", "version"):
            for argv in (["help", word], ["HELP", word.upper()], ["help", word, "--json"]):
                with self.subTest(argv=argv):
                    self.assertEqual(self._run(argv), self._run([f"--{word}"]))

    def test_help_about_a_subcommand(self) -> None:
        for command in sorted(cli.KNOWN_SUBCOMMANDS):
            expected = self._run([command, "--help"])
            self.assertEqual(expected[0], 0)
            for argv in (["help", command], ["Help", command.upper()], ["--json", "help", command], ["help", command, "--json"]):
                with self.subTest(argv=argv):
                    self.assertEqual(self._run(argv), expected)

    def test_help_as_the_goal_of_continue_is_a_question_about_it(self) -> None:
        expected = self._run(["continue", "--help"])
        for argv in (["continue", "help"], ["continue", "HELP"], ["--json", "continue", "help", "--max-steps", "3"]):
            with self.subTest(argv=argv):
                self.assertEqual(self._run(argv), expected)

    def test_goals_that_start_with_help_still_run(self) -> None:
        with mock.patch.object(cli, "Overseer") as overseer, mock.patch.object(cli, "_loop_exit_code", return_value=0):
            self.assertEqual(cli.main(["continue", "help", "me", "migrate"]), 0)
        self.assertEqual(overseer.return_value.run_autonomous_loop.call_args.args, ("help me migrate",))

    def test_typos_after_help_are_refused(self) -> None:
        for argv, meant in ((["help", "contineu"], "help continue"), (["Help", "Statsu", "--json"], "help status")):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self._run(argv)[0], 2)
                self.assertIn(f"did you mean `{meant}`?", err.getvalue())

    def test_typos_are_refused_like_those_of_the_subcommands(self) -> None:
        for typo, meant in (("hlep", "help"), ("helpp", "help"), ("verison", "version"), ("VERSON", "version")):
            with self.subTest(typo=typo), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self._run([typo])[0], 2)
                self.assertIn(f"did you mean `{meant}`?", err.getvalue())

    def test_sentences_that_start_with_the_words_are_still_prompts(self) -> None:
        for argv in (["help", "me", "fix", "the", "build"], ["help me fix the build"], ["version", "bump"], ["help", "continue", "the", "migration"], ["help", "wanted"], ["help", "contineu", "the", "migration"]):
            with self.subTest(argv=argv):
                self.assertEqual(cli._normalize_argv(argv), (["chat"], " ".join(argv)))
                self.assertEqual(cli._mistyped_subcommand(" ".join(argv)), "")


if __name__ == "__main__":
    unittest.main()
