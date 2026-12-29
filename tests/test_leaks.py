"""A key or a password does not get into a commit, and none gets to the remote. What looks like one in here is put together while
the tests run, so that nobody takes this file for one that has some."""

from __future__ import annotations

import pathlib
import random
import string
import subprocess
import tempfile
import unittest
from typing import List
from unittest import mock

from overseer.leaks import PATCH, Found, found_in, in_short
from overseer.providers import ProviderResult

from .helpers import REVIEW_ROLES, Harness, git, init_repo, reply, reply_approved, wait_for
from .test_hands import BELL, LAMP, PIER, HandCase
from .test_story_run import StoryCase, a_plan, title_in

LETTERS = string.ascii_letters + string.digits


def made(form: str, letters: str = LETTERS, seed: int = 7) -> str:
    """`form` with as many letters by chance as a number in <> says."""
    dice = random.Random(seed)
    head, *rest = form.split("<")
    return head + "".join("".join(dice.choice(letters) for _ in range(int(part.partition(">")[0]))) + part.partition(">")[2] for part in rest)


TOKEN = made("ghp" + "_<36>")
BEGIN, END = ("-----" + word + " RSA PRIVATE" + " KEY-----" for word in ("BEGIN", "END"))
KEY = f"{BEGIN}\n{made('<64>')}\n{made('<64>', seed=8)}\n{END}\n"


class TestWhatIsFound(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = init_repo(pathlib.Path(folder.name))

    def commit(self, **files: str) -> str:
        for name, text in files.items():
            path = self.repo / name.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "x")
        return git(self.repo, "rev-parse", "HEAD")

    def look(self, *commits: str, allowed: tuple = ()) -> List[Found]:
        done = subprocess.run(["git", "-C", str(self.repo), "diff-tree", "--stdin", "-r", "--root", "--cc", *PATCH], input="\n".join(commits) + "\n", capture_output=True, text=True, check=True)
        return found_in(done.stdout, allowed)

    def kinds(self, text: str) -> List[str]:
        """As if a new file had it."""
        rows = text.split("\n")
        return [found.kind for found in found_in("\n".join(["+++ b/a", f"@@ -0,0 +1,{len(rows)} @@", *(f"+{row}" for row in rows)]))]

    def test_what_each_service_gives(self) -> None:
        for kind, value in (
            ("an AWS key", made("AK" + "IA<16>", "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")),
            ("a GitHub token", TOKEN),
            ("a GitHub token", made("github" + "_pat_<22>_<59>")),
            ("a GitLab token", made("gl" + "pat-<20>")),
            ("a key of Anthropic", made("sk-" + "ant-api03-<93>AA")),
            ("a key of OpenAI", made("sk-" + "proj-<40>T3Blbk" + "FJ<40>")),
            ("a Google key", made("AI" + "za<35>")),
            ("a client secret of Google", made("GOC" + "SPX-<28>")),
            ("a Slack token", made("xo" + "xb-<12>-<12>-<24>")),
            ("the address of a Slack webhook", made("https://hooks." + "slack.com/services/T<8>/B<8>/<24>")),
            ("a Stripe key", made("sk" + "_live_<24>")),
            ("an npm token", made("np" + "m_<36>")),
            ("a PyPI token", made("pyp" + "i-AgEIcHlwaS5vcmc<80>")),
            ("a Hugging Face token", made("h" + "f_<34>")),
            ("a SendGrid key", made("S" + "G.<22>.<43>")),
            ("a private key", KEY),
            ("a private key", 'key = "' + KEY.replace("\n", "\\n") + '"'),
            ("a private key", "".join(f'    "{row}\\n"\n' for row in KEY.splitlines())),
        ):
            with self.subTest(kind=kind, value=value[:12]):
                self.assertEqual(self.kinds(f"x\nthe_key = '{value}'\ny" if "\n" not in value else value), [kind])

    def test_what_is_none(self) -> None:
        for text in (
            "AK" + "IAIOSFODNN7" + "EXAMPLE",
            "ghp" + "_" + "x" * 36,
            "ghp" + "_" + "abcdefghijklmnopqrstuvwxyz0123456789",
            f"{BEGIN}\n...\n{END}",
            f"{BEGIN}\nyours\n{END}\n-----BEGIN CERTIFICATE-----\n{made('<64>')}",
            f"It begins with `{BEGIN}`, and ends with `{END}`.",
            f"-----BEGIN PUBLIC KEY-----\n{made('<64>')}",
            made("<40>", "0123456789abcdef"),
            f"sha512-{made('<86>')}==",
            "password = os.environ['PASSWORD']",
        ):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.kinds(text), [])

    def test_only_what_a_commit_adds_with_its_place(self) -> None:
        old = made("ghp" + "_<36>", seed=1)
        first = self.commit(a=f"1\n{old}\n3\n", **{"b c__d é.py": "1\n2\n"})
        second = self.commit(a=f"1\n{old}\n3\n4\n", **{"b c__d é.py": f"1\n2\n3\n+++ b/other\n{TOKEN}\n"})
        third = self.commit(**{"b c__d é.py": "1\n"})
        self.assertEqual(self.look(first), [Found("a GitHub token", "a", 2, first)])
        self.assertEqual(str(self.look(second, third)), str([Found("a GitHub token", self.look(second)[0].path, 5, second)]))
        self.assertIn("b c/d ", self.look(second)[0].path)
        self.assertNotIn(TOKEN, str(self.look(second)[0]) + in_short(self.look(first, second)))
        self.assertEqual(in_short(self.look(first, second)), f"what looks like a GitHub token in a, line 2 of commit {first[:7]}, and 1 more")
        git(self.repo, "mv", "a", "moved")
        self.assertEqual(self.look(self.commit()), [])

    def test_a_merge_only_has_what_neither_side_had(self) -> None:
        base = self.commit(a="1\n2\n3\n")
        git(self.repo, "switch", "-qc", "side")
        self.commit(a=f"1\n{made('ghp' + '_<36>', seed=2)}\n3\n")
        git(self.repo, "switch", "-q", "main")
        self.commit(a="1\nmine\n3\n")
        git(self.repo, "merge", "-q", "side", check=False)
        merge = self.commit(a=f"1\nmine\n{made('ghp' + '_<36>', seed=2)}\n{TOKEN}\n3\n")
        self.assertEqual(len(git(self.repo, "rev-list", "--parents", "-n1", merge).split()), 3)
        self.assertEqual(self.look(merge), [Found("a GitHub token", "a", 4, merge)])
        self.assertTrue(base)

    def test_where_the_user_allows_them(self) -> None:
        sha = self.commit(tests__keys__a=TOKEN, app__b=TOKEN)
        for allowed, left in ((("tests",), ["app/b"]), (("tests/keys/",), ["app/b"]), (("app/*",), ["tests/keys/a"]), (("app/b", "*/a"), []), (("*",), []), (("test", "b"), ["app/b", "tests/keys/a"])):
            with self.subTest(allowed=allowed):
                self.assertEqual([found.path for found in self.look(sha, allowed=allowed)], left)


class TestARun(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()

    def harness(self, *writes: str, commits: bool = False, **config: object) -> Harness:
        """The n-th turn that writes leaves the n-th of these, and the last one again after that."""
        texts = list(writes)

        def turn(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            if role in REVIEW_ROLES:
                return reply_approved(provider, role, out)
            (h.repo / "feature.txt").write_text(texts.pop(0) if len(texts) > 1 else texts[0], encoding="utf-8")
            if commits:
                git(h.repo, "add", "-A")
                git(h.repo, "commit", "-qm", "mine")
            return reply(provider, role, out, "Suggested commit: feat: the lamp\nOVERSEER_NEXT: DONE\n")

        return Harness(self.root, turn, **config)

    def everything_told(self, h: Harness) -> str:
        return h.notices() + "".join(text for _p, _role, text in h.prompts)

    def test_an_agent_takes_it_out_before_the_commit(self) -> None:
        h = self.harness(f"one\n{TOKEN}\n", "os.environ\n")
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        self.assertEqual(h.calls, [("codex", "implement"), ("codex", "implement"), ("antigravity", "review")])
        self.assertIn("- a GitHub token in feature.txt, line 2", h.prompts[1][2])
        self.assertIn("Not committed: what looks like a GitHub token in feature.txt, line 2. It goes back to an agent", h.notices())
        self.assertEqual((git(h.repo, "log", "-1", "--format=%s"), git(h.origin, "show", "main:feature.txt")), ("feat: the lamp", "os.environ"))
        self.assertNotIn(TOKEN, git(h.repo, "log", "--all", "-p") + self.everything_told(h))

    def test_after_two_tries_somebody_has_to_look(self) -> None:
        h = self.harness(f"{TOKEN}\n")
        before = h.head()
        h.run()
        self.assertEqual(h.calls, [("codex", "implement")] * 3)
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual((h.head(), h.origin_ref()), (before, before))
        self.assertIn("name the file in `secrets_allowed_in`", h.notices())
        self.assertNotIn(TOKEN, self.everything_told(h))

    def test_where_it_is_allowed_it_goes_through(self) -> None:
        h = self.harness(f"{TOKEN}\n", secrets_allowed_in=("feature.txt",))
        h.run()
        self.assertFalse(h.ov.loop_failed, h.notices())
        self.assertEqual(h.origin_ref(), h.head())

    def test_a_commit_of_an_agent_or_of_the_user_does_not_get_to_the_remote(self) -> None:
        h = self.harness(f"{TOKEN}\n", commits=True)
        before = h.origin_ref()
        h.run()
        self.assertTrue(h.ov.loop_failed)
        self.assertEqual(h.origin_ref(), before)
        self.assertRegex(h.notices(), r"Not pushed: what looks like a GitHub token in feature\.txt, line 1 of commit [0-9a-f]{7}\. Take it out of the commits too")
        self.assertNotIn(TOKEN, self.everything_told(h))

    def test_also_when_a_later_commit_took_it_out(self) -> None:
        h = self.harness("done\n")
        for text in (TOKEN, "nothing"):
            (h.repo / "notes.txt").write_text(text, encoding="utf-8")
            git(h.repo, "add", "-A")
            git(h.repo, "commit", "-qm", "docs: notes")
        before = h.origin_ref()
        h.run()
        self.assertEqual(h.origin_ref(), before)
        self.assertIn("in notes.txt, line 1 of commit", h.notices())

    def test_without_an_answer_of_git_nothing_is_committed_or_pushed(self) -> None:
        for command, told in (("diff", "git diff failed: it does not show"), ("diff-tree", "git does not show what this push would publish")):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as folder:
                self.root = pathlib.Path(folder).resolve()
                h = self.harness("done\n")
                before, git_bytes = h.origin_ref(), h.ov._git_bytes

                def fails(*args: str, **given: object) -> "subprocess.CompletedProcess[bytes]":
                    return subprocess.CompletedProcess(args, 128, b"", b"broken") if command in args and PATCH[1] in args else git_bytes(*args, **given)  # type: ignore[arg-type]

                with mock.patch.object(h.ov, "_git_bytes", fails):
                    h.run()
                self.assertTrue(h.ov.loop_failed)
                self.assertEqual(h.origin_ref(), before)
                self.assertIn(told, h.notices())

    def test_the_first_commit_of_a_repository(self) -> None:
        h = self.harness("done\n")
        git(h.repo, "switch", "-q", "--orphan", "new")
        (h.repo / "a").write_text(TOKEN, encoding="utf-8")
        git(h.repo, "add", "-A")
        self.assertEqual(h.ov._keys_in_files(["a"]), [Found("a GitHub token", "a", 1)])

    def test_the_reviewer_looks_at_security(self) -> None:
        h = self.harness("done\n")
        h.run()
        self.assertIn("edge cases, security, and test quality", h.review_prompts()[0])
        self.assertIn("Never repeat the value of a key", h.review_prompts()[0])


class TestStories(StoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.plans = [a_plan(PIER, BELL)]

    def commits_a_key(self) -> None:
        """The agent that builds the pier commits by itself, and its commit has one."""
        turn = self.turn

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            done = turn(h, provider, role, prompt, out)
            if role.startswith("implement") and "nothing beyond it" in prompt and title_in(prompt) == PIER:
                (h.repo / "pier.txt").write_text(f"{TOKEN}\n", encoding="utf-8")
                git(h.repo, "add", "-A")
                git(h.repo, "commit", "-qm", "feat: the pier")
            return done

        self.h.new_overseer(writes)

    def one_waits_and_the_other_is_done(self) -> None:
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"} and self.phase() == "waiting", 90.0), f"{self.status()}\n{self.h.notices()}")
        story = self.book.read()["stories"][0]
        self.assertIn("Its branch has what looks like a GitHub token in pier.txt, line 1 of commit", story["why"])
        self.assertNotIn(story["branch"], git(self.h.origin, "branch", "--format=%(refname:short)").splitlines())
        self.assertEqual(self.h.notices().count("Not pushed: what looks like"), 1)
        self.assertNotIn("the run stops", self.h.notices())
        self.assertNotIn(TOKEN, git(self.h.origin, "log", "--all", "-p"))
        self.assertEqual((git(self.h.repo, "branch", "--show-current"), git(self.h.repo, "status", "--porcelain")), ("main", ""))

    def test_a_story_with_one_waits_and_the_others_go_on(self) -> None:
        self.book.choose(deliver="pr", merge="overseer")
        self.commits_a_key()
        self.one_waits_and_the_other_is_done()

    def test_also_when_its_checks_ran_in_a_copy(self) -> None:
        self.book.choose(deliver="pr", merge="overseer", checks="copy")
        self.commits_a_key()
        self.book.tried_in_copy(self.h.ov.config.verify_command, True)
        self.one_waits_and_the_other_is_done()

    def test_one_that_no_agent_takes_out_is_put_aside_here(self) -> None:
        self.book.choose(deliver="pr", merge="overseer")
        turn, texts = self.turn, [f"{TOKEN}\n"] * 6 + ["os.environ\n"]

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            done = turn(h, provider, role, prompt, out)
            if role.startswith("implement") and (PIER in prompt and BELL.lower() not in prompt.partition("Current instruction")[2].lower()):
                (h.repo / "pier.txt").write_text(texts.pop(0) if len(texts) > 1 else texts[0], encoding="utf-8")
            return done

        self.h.new_overseer(writes)
        self.in_background()
        self.assertTrue(wait_for(lambda: self.status() == {PIER: "waiting", BELL: "done"} and self.phase() == "waiting", 90.0), f"{self.status()}\n{self.h.notices()}")
        story = self.book.read()["stories"][0]
        self.assertIn("a GitHub token in pier.txt, line 1", story["why"])
        self.assertTrue(story["aside"])
        texts[:] = ["os.environ\n"]
        self.book.reply(story["id"], "Read it from the environment")
        self.assertTrue(wait_for(lambda: self.status()[PIER] == "done", 90.0), self.h.notices())
        self.assertEqual(git(self.h.origin, "show", "main:pier.txt"), "os.environ")
        self.assertNotIn(TOKEN, git(self.h.origin, "log", "--all", "-p"))


class TestTwoAtATime(HandCase):
    def test_what_one_of_them_commits_is_looked_through_too(self) -> None:
        self.plans = [a_plan(PIER, BELL, LAMP)]
        turn, given = self.builds, []

        def writes(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> ProviderResult:
            done = turn(h, provider, role, prompt, out)
            if role.startswith("implement") and "nothing beyond it" in prompt and title_in(prompt) == PIER and not given:
                given.append(True)
                (h.repo / "pier.txt").write_text(f"{TOKEN}\n", encoding="utf-8")
            elif role.startswith("implement") and "Your work was not committed" in prompt:
                (h.repo / "pier.txt").write_text("os.environ\n", encoding="utf-8")
            return done

        self.builds = writes
        self.checks()
        self.in_background()
        self.assertTrue(wait_for(lambda: set(self.status().values()) == {"done"} and len(self.status()) == 3, 120.0), f"{self.status()}\n{self.h.notices()}")
        self.assertTrue(given)
        self.assertEqual(git(self.h.origin, "show", "main:pier.txt"), "os.environ")
        self.assertNotIn(TOKEN, git(self.h.origin, "log", "--all", "-p"))
