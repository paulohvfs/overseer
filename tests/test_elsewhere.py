"""The checks on another computer. The `ssh` of these tests is a script that runs what it gets in another home directory."""

from __future__ import annotations

import os
import pathlib
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, List, Tuple
from unittest import mock

from overseer import elsewhere
from overseer.copy_checks import FAILED, PASSED, STOPPED, CheckRun, CopyChecks, steady
from overseer.elsewhere import Chosen, Computer, Place, Unreachable, add_computer, computer_named, computers, drop_computer, leave_alone
from overseer.stories import StoryBook, StoryRefused

from .helpers import git, wait_for

SSH = """#!/bin/sh
while [ "$1" != -- ] && [ "$1" != -T -o "$#" -gt 0 ]; do case "$1" in -T) shift;; -o) shift 2;; -*) shift;; *) break;; esac; done
[ "$1" = -- ] && shift
echo "$*" >> '{log}'; echo $$ >> '{pids}'
[ -e '{away}' ] && {{ echo "ssh: connect to host $1 port 22: Operation timed out" >&2; exit 255; }}
shift
case "$*" in {refuses}) echo "'$1' is not recognized" >&2; exit 1;; esac
export HOME='{home}' PATH='{path}'
cd "$HOME" && exec sh -c "$*"
"""


def fake_ssh(root: pathlib.Path, *, refuses: str = "nothing-*", setsid: bool = False) -> pathlib.Path:
    """The other home, with `ssh` for it in root/bin. While root/away exists it does not answer."""
    home, there, here = root / "pc", root / "pc-bin", root / "bin"
    for folder in (home, there, here):
        folder.mkdir(exist_ok=True)
    if setsid:  # Linux has it, and a Mac does not
        (there / "setsid").write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \"$@\"\n", encoding="utf-8")
        (there / "setsid").chmod(0o755)
    (here / "ssh").write_text(SSH.format(log=root / "ssh.log", pids=root / "ssh.pids", away=root / "away", refuses=refuses, home=home, path=f"{there}:{os.environ['PATH']}"), encoding="utf-8")
    (here / "ssh").chmod(0o755)
    return home


def cut(root: pathlib.Path) -> None:
    """The connection of that `ssh` that is open ends in the middle, and no other one on this computer."""
    os.kill(int((root / "ssh.pids").read_text(encoding="utf-8").split()[-1]), signal.SIGKILL)


class ElsewhereCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.home, self.repo = fake_ssh(self.root), self.root / "the bay"
        patched = mock.patch.dict(os.environ, {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "XDG_STATE_HOME": str(self.root / "state")})
        patched.start()
        self.addCleanup(patched.stop)
        self.repo.mkdir()
        git(self.repo, "init", "-qb", "main")
        for name, value in (("user.name", "Ada"), ("user.email", "ada@example.com")):
            git(self.repo, "config", name, value)
        self.place = Place(Computer("PC", "pc"), self.repo)

    def commit(self, name: str, text: str) -> str:
        (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", name)
        return git(self.repo, "rev-parse", "HEAD")

    def check(self, sha: str, command: str, limit: float = 30.0) -> object:
        self.assertTrue(self.place.send(sha, command, lambda: False))
        return self.place.run(sha, limit, lambda: False)

    def there(self) -> pathlib.Path:
        [found] = (self.home / ".overseer-checks").glob("*/work/the bay")
        return found


class TestPlace(ElsewhereCase):
    def test_what_runs_there_is_the_commit(self) -> None:
        first = self.commit("a.txt", "one\n")
        self.assertEqual(self.check(first, "cat a.txt; basename \"$(pwd)\"; git rev-parse HEAD"), ("", f"one\nthe bay\n{first}"))
        second = self.commit("a.txt", "it's \"two\" $HOME\n")
        self.assertEqual(self.check(second, "cat a.txt; exit 3"), ("exit 3", "it's \"two\" $HOME"))
        self.assertEqual(self.check(first, "cat a.txt"), ("", "one"))  # any of them, in any order
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(git(self.repo, "for-each-ref", "--format=%(refname)"), "refs/heads/main")

    def test_what_git_ignores_stays_there_and_nothing_else(self) -> None:
        sha = self.commit(".gitignore", "deps/\n")
        self.check(sha, "mkdir deps && touch deps/one stray && echo changed > .gitignore")
        self.assertEqual(self.check(sha, "ls deps; ls; cat .gitignore"), ("", "one\ndeps\ndeps/"))

    def test_the_command_is_run_as_it_is_written(self) -> None:
        sha = self.commit("a.txt", "one\n")
        self.assertEqual(self.check(sha, "x='a  b'; for n in 1 2; do echo \"$n $x\"; done | tail -1 && test -z \"$(cat)\""), ("", "2 a  b"))

    def test_they_have_what_a_login_has(self) -> None:
        for name in (".profile", ".zprofile", ".bash_profile"):
            (self.home / name).write_text('export PATH="$HOME/tools:$PATH"\n', encoding="utf-8")
        (self.home / "tools").mkdir()
        (self.home / "tools" / "lamp").write_text("#!/bin/sh\necho lit\n", encoding="utf-8")
        (self.home / "tools" / "lamp").chmod(0o755)
        self.assertEqual(self.check(self.commit("a.txt", "one\n"), "lamp"), ("", "lit"))
        # Windows names a shell that has no such file. The one of Git for Windows is Bash
        for name in (".profile", ".zprofile"):
            (self.home / name).unlink()
        with mock.patch.dict(os.environ, {"SHELL": "C:\\Windows\\system32\\cmd.exe"}):
            self.assertEqual(self.check(self.commit("b.txt", "one\n"), "lamp"), ("", "lit"))

    def test_only_checks_that_ran_can_pass(self) -> None:
        sha = self.commit("a.txt", "one\n")
        for name, shell in (("cmd.exe", ""), ("quiet", "exit 0")):
            (self.root / name).write_text(f"#!/bin/sh\n{shell}\n", encoding="utf-8")
            (self.root / name).chmod(0o755)
        with mock.patch.dict(os.environ, {"SHELL": str(self.root / "cmd.exe")}):  # what Windows says
            self.assertEqual(self.check(sha, "cat a.txt; exit 3"), ("exit 3", "one"))
        with mock.patch.dict(os.environ, {"SHELL": str(self.root / "quiet")}), self.assertRaisesRegex(Unreachable, "did not run to their end"):
            self.check(sha, "cat a.txt")
        with self.assertRaisesRegex(Unreachable, "did not run to their end"):
            self.check(sha, "kill -KILL $PPID; sleep 5")

    def test_a_profile_that_goes_somewhere_else(self) -> None:
        for name in (".profile", ".zprofile", ".bash_profile"):
            (self.home / name).write_text("cd /\n", encoding="utf-8")
        self.assertEqual(self.check(self.commit("a.txt", "one\n"), "cat a.txt"), ("", "one"))

    def test_they_end_when_nobody_wants_them(self) -> None:
        for setsid in (False, True):
            with self.subTest(setsid=setsid):
                fake_ssh(self.root, setsid=setsid)
                sha, pids = self.commit("a.txt", f"{setsid}\n"), self.root / f"pids-{setsid}"
                self.assertTrue(self.place.send(sha, f"sleep 60 & echo $! $$ > '{pids}'; wait", lambda: False))
                self.assertIsNone(self.place.run(sha, 30, pids.exists))
                self.assertTrue(wait_for(lambda: not any(_lives(int(pid)) for pid in pids.read_text(encoding="utf-8").split()), 10))

    def test_what_they_leave_in_the_background_holds_nobody_up(self) -> None:
        sha, began = self.commit("a.txt", "one\n"), time.monotonic()
        self.assertEqual(self.check(sha, "sleep 60 & echo done"), ("", "done"))
        self.assertLess(time.monotonic() - began, 20)

    def test_they_have_a_limit(self) -> None:
        self.assertEqual(self.check(self.commit("a.txt", "one\n"), "echo slow; sleep 60", 1.0)[0], "late")  # type: ignore[index]

    def test_a_computer_that_is_off_says_nothing_about_the_checks(self) -> None:
        sha = self.commit("a.txt", "one\n")
        (self.root / "away").touch()
        with self.assertRaisesRegex(Unreachable, "it does not answer"):
            self.place.send(sha, "true", lambda: False)
        (self.root / "away").unlink()
        self.assertTrue(self.place.send(sha, "true", lambda: False))
        (self.root / "away").touch()
        with self.assertRaisesRegex(Unreachable, "it does not answer"):
            self.place.run(sha, 30, lambda: False)

    def test_a_connection_that_ends_says_nothing_about_them_either(self) -> None:
        sha = self.commit("a.txt", "one\n")
        self.assertTrue(self.place.send(sha, f"touch '{self.root}/began'; sleep 60", lambda: False))
        threading.Thread(target=lambda: (wait_for((self.root / "began").exists, 20), cut(self.root))).start()
        with self.assertRaisesRegex(Unreachable, "the connection ended before the checks did"):
            self.place.run(sha, 60, lambda: False)

    def test_a_folder_that_somebody_removed_is_made_again(self) -> None:
        sha = self.commit("a.txt", "one\n")
        self.check(sha, "true")
        subprocess.run(["rm", "-rf", str(self.home / ".overseer-checks")], check=True)
        with self.assertRaises(Unreachable):
            self.place.send(sha, "true", lambda: False)
        self.assertEqual(self.check(sha, "cat a.txt"), ("", "one"))


class TestComputers(ElsewhereCase):
    def test_adding_one(self) -> None:
        self.assertEqual(add_computer(" The  PC ", "ana@pc"), Computer("The PC", "ana@pc", "sh"))
        self.assertEqual(computers(), [Computer("The PC", "ana@pc", "sh")])
        self.assertEqual((computer_named("the pc"), computer_named(""), computer_named("x")), (computers()[0], None, None))
        with self.assertRaisesRegex(ValueError, "there is one with the name"):
            add_computer("the pc", "bob@pc")
        self.assertEqual(add_computer("the pc", "ana@pc").name, "the pc")
        self.assertEqual((len(computers()), drop_computer("THE PC"), drop_computer("the pc"), computers()), (1, True, False, []))

    def test_the_hours_that_it_is_left_alone(self) -> None:
        def until(hours: str, *day_and_time: int) -> str:
            ends = Computer("PC", "pc", "sh", hours).rests_until(time.mktime((*day_and_time, 0, 0, 0, -1)))  # type: ignore[arg-type]
            return time.strftime("%d %H:%M", time.localtime(ends)) if ends else ""

        # 2027 begins on a Friday
        for hours, when, ends in (
            ("08:00-20:00", (2027, 1, 1, 7, 59), ""), ("08:00-20:00", (2027, 1, 1, 8, 0), "01 20:00"), ("08:00-20:00", (2027, 1, 1, 19, 59), "01 20:00"), ("08:00-20:00", (2027, 1, 1, 20, 0), ""),
            ("08:00-20:00", (2027, 1, 2, 12, 0), ""), ("08:00-20:00", (2027, 1, 4, 12, 0), "04 20:00"), ("22:30-06:00", (2027, 1, 1, 23, 0), "02 06:00"), ("22:30-06:00", (2027, 1, 2, 5, 0), "02 06:00"),
            ("22:30-06:00", (2027, 1, 2, 23, 0), ""), ("22:30-06:00", (2027, 1, 4, 5, 0), ""), ("22:30-06:00", (2027, 1, 1, 1, 0), "01 06:00"), ("", (2027, 1, 1, 12, 0), ""),
        ):  # fmt: skip
            with self.subTest(hours=hours, when=when):
                self.assertEqual(until(hours, *when), ends)

    def test_what_the_user_says_about_the_hours(self) -> None:
        add_computer("PC", "pc")
        add_computer("Attic", "attic")
        self.assertEqual(leave_alone("pc", " 08:00-20:00 "), Computer("PC", "pc", "sh", "08:00-20:00"))
        self.assertEqual([one.hours for one in computers()], ["08:00-20:00", ""])
        elsewhere.ask_computer("PC")  # it is written down again, with its hours
        self.assertEqual({one.name: one.hours for one in computers()}, {"PC": "08:00-20:00", "Attic": ""})
        for hours in ("8-20", "08:00-24:00", "08:00", "08:00-08:00", "none"):
            with self.subTest(hours=hours), self.assertRaisesRegex(ValueError, "two different times"):
                leave_alone("PC", hours)
        with self.assertRaisesRegex(ValueError, "no computer with the name Moon"):
            leave_alone("Moon", "08:00-20:00")
        self.assertEqual(leave_alone("PC", "").hours, "")
        kept = self.root / "state" / "overseer" / elsewhere.COMPUTERS_NAME
        kept.write_text('[{"name": "PC", "address": "pc", "shell": "sh"}, {"name": "Attic", "address": "attic", "shell": "sh", "hours": "at night"}]', encoding="utf-8")
        self.assertEqual([one.hours for one in computers()], ["", ""])  # as an older version wrote it, and as nobody should

    def test_windows_has_a_shell_in_one_way_or_another(self) -> None:
        (self.root / "pc-bin" / "wsl").write_text("#!/bin/sh\nshift 3\nexec \"$@\"\n", encoding="utf-8")
        (self.root / "pc-bin" / "wsl").chmod(0o755)
        fake_ssh(self.root, refuses="sh\\ *")
        self.assertEqual(add_computer("PC", "pc").shell, "wsl --cd ~ -- sh")
        self.place = Place(computers()[0], self.repo)
        sha = self.commit("a.txt", "one\n")
        self.assertEqual(self.check(sha, "cat a.txt"), ("", "one"))
        fake_ssh(self.root, refuses="sh\\ *|wsl\\ *")
        self.assertEqual(add_computer("PC", "pc").shell, "git -c alias.overseer=!sh overseer")
        self.place = Place(computers()[0], self.repo)
        self.assertEqual(self.check(sha, "cat a.txt; echo \"$GIT_PREFIX$GIT_DIR.\""), ("", "one\n."))
        fake_ssh(self.root, refuses="*")
        with self.assertRaisesRegex(Unreachable, "On Windows, install Linux"):
            add_computer("PC", "pc")

    def test_what_is_no_address(self) -> None:
        for address in ("", "-oProxyCommand=x", "pc; true", "pc -p 2222", "$(x)", "a:b"):
            with self.subTest(address=address), self.assertRaisesRegex(ValueError, "what you type after `ssh`"):
                add_computer("PC", address)
        self.assertFalse((self.root / "ssh.log").exists())
        with self.assertRaisesRegex(ValueError, "give it a name"):
            add_computer(" ", "pc")
        for name in ("here", elsewhere.this_computer().upper()):
            with self.assertRaisesRegex(ValueError, "is this computer"):
                add_computer(name, "pc")

    def test_one_that_does_not_answer_is_not_added(self) -> None:
        (self.root / "away").touch()
        with self.assertRaisesRegex(Unreachable, "it does not answer"):
            add_computer("PC", "pc")
        self.assertEqual(computers(), [])

    def test_what_ssh_says_is_put_in_words(self) -> None:
        for said, words in (("Error: it is not running\nConnection closed by UNKNOWN port 65535", "it does not answer"), ("ana@pc: Permission denied (publickey).", "it does not let this computer in"), ("bad words", "bad words"), ("", "it does not answer")):
            self.assertIn(words, elsewhere._why(said))


class ChecksCase(ElsewhereCase):
    """A run that has its checks in copies, and a computer PC."""

    def setUp(self) -> None:
        super().setUp()
        self.sha, self.log = self.commit("a.txt", "one\n"), self.root / "log"
        self.book, self.told, self.where = StoryBook(self.repo), [], []  # type: Tuple[StoryBook, List[Tuple[str, str, str]], List[Tuple[str, str]]]
        self.checks = CopyChecks(self.repo, self.root / "copies", steady(self.git), lambda runs: self.where.append((runs[-1].state, runs[-1].on)) if runs else None, Chosen(self.repo, self.book, lambda *what: self.told.append(what)))
        self.addCleanup(self.checks.stop)
        add_computer("PC", "pc")

    def git(self, *args: str, timeout: Any = None) -> "subprocess.CompletedProcess[bytes]":
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, timeout=timeout, check=False)


class TestSwitch(ChecksCase):
    """The checks of stories, and the user who moves them from one computer to the other."""

    def begin(self, then: str = "true", *, known: bool = True, there: bool = False) -> CheckRun:
        """They note where they run: the other home has another name."""
        command = f"echo \"${{HOME##*/}}\" >> '{self.log}'; {then}"
        if known:
            self.book.tried_in_copy(command, True)
        if there:
            self.book.tried_there("PC", command, True)
        self.command = command
        return self.checks.begin(1, self.sha, command, 60)

    def over(self, run: CheckRun) -> Tuple[str, str, List[str]]:
        self.assertTrue(wait_for(lambda: run.over, 30), (run.state, self.told))
        here = os.environ["HOME"].rpartition("/")[2]
        return run.state, run.on, [{"pc": "PC", here: "here"}.get(line, line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_they_run_where_the_user_wants_them(self) -> None:
        self.assertEqual(self.over(self.begin()), (PASSED, "", ["here"]))
        self.book.choose(on="pc")
        self.assertEqual(self.over(self.begin()), (PASSED, "PC", ["here", "PC"]))
        self.assertEqual(self.book.read()["there"], {"PC": {"command": self.command, "works": True}})
        self.book.choose(on="")
        self.assertEqual(self.over(self.begin()), (PASSED, "", ["here", "PC", "here"]))
        self.assertEqual(self.told, [("answered", "PC", "")])
        with self.assertRaisesRegex(StoryRefused, "no computer with the name Moon"):
            self.book.choose(on="Moon")

    def test_the_first_time_they_run_here(self) -> None:
        self.book.choose(on="PC")
        self.assertEqual(self.over(self.begin(known=False)), (PASSED, "", ["here"]))

    def test_the_user_moves_them_while_they_run(self) -> None:
        self.book.choose(on="PC")
        run = self.begin(f"[ \"$(tail -1 '{self.log}')\" = last ] || while [ ! -e '{self.root}/go' ]; do sleep 0.05; done")
        ran = lambda count: wait_for(lambda: self.log.exists() and len(self.log.read_text(encoding="utf-8").splitlines()) == count, 20)  # noqa: E731
        self.assertTrue(ran(1))
        self.book.choose(on="")
        self.assertTrue(ran(2))
        self.book.choose(on="PC")
        self.assertTrue(ran(3))
        (self.root / "go").touch()
        self.assertEqual(self.over(run), (PASSED, "PC", ["PC", "here", "PC"]))
        self.assertEqual([one for one in self.where if one[0] != "waiting"], [("running", "PC"), ("running", ""), ("running", "PC"), (PASSED, "PC")])

    def test_one_that_is_left_alone_now(self) -> None:
        self.book.choose(on="PC")
        with mock.patch.object(Computer, "rests_until", lambda one, now=None: 1.0 if one.hours else 0.0):
            leave_alone("PC", "08:00-20:00")
            self.assertEqual(self.over(self.begin()), (PASSED, "", ["here"]))
            leave_alone("PC", "")
            self.assertEqual(self.over(self.begin()), (PASSED, "PC", ["here", "PC"]))
        self.assertEqual((self.told, self.book.read()["on"]), ([("answered", "PC", "")], "PC"))  # nothing is wrong with it

    def test_what_runs_there_goes_on_here_when_its_hours_begin(self) -> None:
        self.book.choose(on="PC")
        leave_alone("PC", "08:00-20:00")
        rests: List[float] = [0.0]
        with mock.patch.object(Computer, "rests_until", lambda one, now=None: rests[0]):
            run = self.begin(f"[ \"${{HOME##*/}}\" != pc ] || while [ ! -e '{self.root}/go' ]; do sleep 0.05; done")
            self.assertTrue(wait_for(lambda: self.log.exists() and self.log.read_text(encoding="utf-8"), 20))
            rests[0] = 1.0
            self.assertEqual(self.over(run), (PASSED, "", ["PC", "here"]))
        self.assertEqual(self.told, [])

    def test_one_that_is_off_holds_nobody_up_and_is_asked_again(self) -> None:
        self.book.choose(on="PC")
        (self.root / "away").touch()
        self.assertEqual(self.over(self.begin()), (PASSED, "", ["here"]))
        self.assertEqual(self.told, [("silent", "PC", "it does not answer")])
        (self.root / "away").unlink()
        self.assertEqual(self.over(self.begin()), (PASSED, "PC", ["here", "PC"]))
        self.assertEqual((self.told[1:], self.book.read()["on"]), ([("answered", "PC", "")], "PC"))

    def test_what_fails_only_there_is_about_that_computer(self) -> None:
        self.book.choose(on="PC")
        self.assertEqual(self.over(self.begin("[ \"${HOME##*/}\" != pc ]")), (PASSED, "", ["PC", "here"]))
        self.assertEqual((self.told, self.book.read()["on"], self.book.read()["there"]), ([("fails", "PC", "")], "", {"PC": {"command": self.command, "works": False}}))
        self.book.choose(on="PC")
        self.assertEqual(self.book.read()["there"], {})  # it is tried again

    def test_what_fails_in_both_is_about_the_story(self) -> None:
        self.book.choose(on="PC")
        run = self.begin("echo broken; exit 4")
        self.assertEqual((self.over(run), run.failure, run.said), ((FAILED, "", ["PC", "here"]), "exit 4", "broken"))
        self.assertEqual((self.told, self.book.read()["on"], self.book.read()["there"]), ([], "PC", {}))

    def test_once_they_passed_there_they_can_fail_there(self) -> None:
        self.book.choose(on="PC")
        run = self.begin("echo broken; seq 1 9000; exit 4", there=True)
        self.assertEqual((self.over(run), run.failure, run.said[-5:]), ((FAILED, "PC", ["PC"]), "exit 4", "\n9000"))
        self.assertTrue(wait_for(lambda: not run.place.exists()))  # nothing ran in it
        self.assertEqual((run.left, run.printed.read_text(encoding="utf-8").split()[::9000]), ((str(run.printed), ""), ["broken", "9000"]))

    def test_one_that_was_removed(self) -> None:
        self.book.choose(on="PC")
        drop_computer("PC")
        self.assertEqual(self.over(self.begin()), (PASSED, "", ["here"]))


class TestAllOfThem(ChecksCase):
    """Each computer has a check of its own."""

    def setUp(self) -> None:
        super().setUp()
        self.under = self.sha
        self.over_it = self.commit("b.txt", "two\n")
        self.command = f"n=$(ls [ab].txt | wc -l | tr -d ' '); echo $n${{HOME##*/}} >> '{self.log}'; while [ ! -e '{self.root}/go'$n ]; do sleep 0.02; done; read -r code < '{self.root}/go'$n; exit $code"
        self.book.tried_in_copy(self.command, True)
        self.book.tried_there("PC", self.command, True)
        self.book.choose(on="All")

    def lets(self, files: int, code: int = 0) -> None:
        """The check of the commit with so many files ends."""
        (self.root / "end").write_text(f"{code}\n", encoding="utf-8")
        (self.root / "end").rename(self.root / f"go{files}")

    def both(self) -> List[CheckRun]:
        """The story that comes first runs here, and the one on top of it there."""
        runs = []
        for story, sha in enumerate((self.under, self.over_it), 1):
            runs.append(self.checks.begin(story, sha, self.command, 60))
            self.assertTrue(wait_for(lambda: runs[-1].state == "running", 20), self.told)
        self.assertEqual([run.on for run in runs], ["", "PC"])
        return runs

    def came(self, *runs: CheckRun) -> List[str]:
        self.assertTrue(wait_for(lambda: all(run.over for run in runs), 30), [run.state for run in runs])
        return [run.state for run in runs]

    def test_two_at_the_same_time(self) -> None:
        first, second = self.both()
        self.lets(1)
        self.assertEqual(self.came(first), [PASSED])
        self.assertEqual(second.state, "running")
        self.lets(2)
        self.assertEqual((self.came(second), second.together, first.together), ([PASSED], False, False))

    def test_what_passes_with_it_need_not_be_waited_for(self) -> None:
        first, second = self.both()
        self.lets(2)
        self.assertEqual((self.came(second, first), first.together, second.together), ([PASSED, PASSED], True, False))
        self.assertTrue(wait_for(lambda: not any(thread.name == "overseer-checks-here" for thread in threading.enumerate()), 30))

    def test_what_fails_on_top_waits_for_the_one_under_it(self) -> None:
        for code, comes in ((0, [PASSED, FAILED]), (3, [FAILED, STOPPED])):
            with self.subTest(code=code):
                first, second = self.both()
                self.lets(2, 4)
                self.assertTrue(wait_for(lambda: second.state == "waiting", 20))
                self.assertEqual((first.state, second.by_itself), ("running", True))
                self.lets(1, code)
                self.assertEqual(self.came(first, second), comes)
                for left in ("go1", "go2"):
                    (self.root / left).unlink()

    def test_the_quickest_gets_the_next_one(self) -> None:
        self.both()
        self.lets(2)
        self.assertTrue(wait_for(lambda: self.checks._took.get("PC"), 20))
        run = self.checks.begin(3, self.over_it, self.command, 60)
        self.assertEqual((self.came(run), run.on), ([PASSED], "PC"))  # nobody knows yet how long they take here

    def test_one_that_is_off(self) -> None:
        (self.root / "away").touch()
        first = self.checks.begin(1, self.under, self.command, 60)
        self.assertTrue(wait_for(lambda: first.state == "running", 20))
        second = self.checks.begin(2, self.over_it, self.command, 60)
        self.assertTrue(wait_for(lambda: bool(self.told), 20))
        self.assertEqual((self.told, second.on, second.over), ([("silent", "PC", "it does not answer")], "", False))
        self.lets(1)
        self.lets(2)
        self.assertEqual((self.came(first, second), first.on, second.on), ([PASSED, PASSED], "", ""))

    def test_one_where_they_only_fail_is_left_out(self) -> None:
        self.assertEqual(len(self.checks._chosen.places(self.command)), 2)  # type: ignore[union-attr]
        self.book.tried_there("PC", self.command, False)
        self.assertEqual((self.checks._chosen.places(self.command), self.book.read()["on"]), ([None], "all"))  # type: ignore[union-attr]
        self.book.choose(on="all")
        self.assertEqual(len(self.checks._chosen.places(self.command)), 2)  # type: ignore[union-attr]

    def test_all_is_no_name(self) -> None:
        with self.assertRaisesRegex(ValueError, "what all of them are called"):
            add_computer("ALL", "pc")
        drop_computer("PC")
        self.assertEqual(self.checks._chosen.places(self.command), [None])  # type: ignore[union-attr]
        with self.assertRaisesRegex(StoryRefused, "the only computer"):
            self.book.choose(on="all")


def _lives(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


if __name__ == "__main__":
    unittest.main()
