"""GitHub through its CLI: which repository, which account, and what its answers mean."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from typing import Any, Dict, List, Mapping, Tuple
from unittest import mock

from overseer import forge
from overseer.forge import Check, ForgeError, GitHub, Place, has_workflows, home_of, link_in, place_of

LOGINS = """github.com
  ✓ Logged in to github.com account work (keyring)
  - Active account: true
  ✓ Logged in to github.com account ada (keyring)
  - Active account: false
"""


class TestTheRemote(unittest.TestCase):
    def test_what_an_address_says(self) -> None:
        there = Place("github.com", "ada/bay")
        for url in ("git@github.com:ada/bay.git", "https://github.com/ada/bay", "https://ada:secret@github.com/ada/bay.git/", "ssh://git@github.com:22/ada/bay.git", "GIT@GitHub.com:ada/bay"):
            self.assertEqual(place_of(url, named=lambda host: self.fail(host)), there, url)
        self.assertEqual(place_of("git@home:ada/bay.git", named={"home": "github.com"}.__getitem__), there)
        for url in ("/srv/bay.git", "../bay.git", "git@home:ada/bay.git", "https://gitlab.com/group/sub/bay.git", "file:///srv/a/b.git", "-oProxyCommand=x:ada/bay", ""):
            self.assertIsNone(place_of(url, named=lambda host: host), url)

    def test_the_page_of_the_repository(self) -> None:
        for url, name, page in (
            ("git@github.com:ada/bay.git", "GitHub", "https://github.com/ada/bay"), ("https://ada:secret@github.com/ada/bay.git", "GitHub", "https://github.com/ada/bay"),
            ("git@home:ada/bay.git", "GitHub", "https://github.com/ada/bay"), ("ssh://git@ssh.github.com:443/ada/bay.git", "GitHub", "https://github.com/ada/bay"),
            ("https://gitlab.com/group/sub/bay.git", "GitLab", "https://gitlab.com/group/sub/bay"), ("git@gitlab.acme.example:group/bay", "GitLab", "https://gitlab.acme.example/group/bay"),
            ("ssh://git@git.acme.example:2222/~ada/bay.git", "git.acme.example", "https://git.acme.example/~ada/bay"), ("http://git.acme.example:3000/ada/a b.git", "git.acme.example", "http://git.acme.example:3000/ada/a%20b"),
        ):
            with self.subTest(url=url):
                self.assertEqual(home_of(url, named={"home": "github.com"}.__getitem__), {"name": name, "url": page})
        for url in ("", "/srv/bay.git", "../ada/bay.git", "my.folder/ada/bay.git", "file:///srv/a/b.git", "home:ada/bay.git", "git@ssh.dev.azure.com:v3/ada/bay/bay", "-oProxyCommand=x.y:ada/bay", "javascript://x.y/%0aalert(1)"):
            with self.subTest(url=url):
                self.assertIsNone(home_of(url, named=lambda host: host))

    def test_the_link_in_the_answer_to_a_push(self) -> None:
        said = "remote:\nremote: Create a pull request for 'x' on GitHub by visiting:\nremote:      https://github.com/ada/bay/pull/new/x\nremote:"
        self.assertEqual(link_in(said), "https://github.com/ada/bay/pull/new/x")
        self.assertEqual(link_in("see https://example.com/help."), "")

    def test_whether_ci_has_something_to_run(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            self.assertFalse(has_workflows(root))
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "a.yml").write_text("on: push", encoding="utf-8")
            self.assertFalse(has_workflows(root))
            (root / ".github" / "workflows" / "b.yaml").write_text("on: [push, pull_request]", encoding="utf-8")
            self.assertTrue(has_workflows(root))


class TestGitHub(unittest.TestCase):
    def setUp(self) -> None:
        self.asked: List[Tuple[List[str], Mapping[str, str]]] = []
        self.answers: Dict[str, Any] = {
            "auth status": (0, LOGINS, ""), "auth token": (0, "tok\n", ""),
            "api": lambda env: {"permissions": {"push": "tok" in (env.get("GH_TOKEN"), env.get("GH_ENTERPRISE_TOKEN"))}, "allow_squash_merge": False, "allow_merge_commit": True},
        }
        found = mock.patch.object(forge, "find_executable", lambda *_a: "/bin/gh")
        found.start()
        self.addCleanup(found.stop)

    def run_gh(self, command: List[str], env: Mapping[str, str]) -> Tuple[int, str, str]:
        self.asked.append((command[1:], env))
        key = next(k for k in (" ".join(command[1:3]), command[1]) if k in self.answers)
        answer = self.answers[key]
        answer = answer(env) if callable(answer) else answer
        return answer if isinstance(answer, tuple) else (0, json.dumps(answer), "")

    def github(self, host: str = "github.com") -> GitHub:
        return GitHub(Place(host, "ada/bay"), pathlib.Path("/repo"), env={"PATH": "/bin", "GH_REPO": "else/where"}, run=self.run_gh).connect()

    def test_the_account_that_may_push(self) -> None:
        there = self.github()
        self.assertEqual((there.account, there._method), ("ada", "--merge"))
        self.answers["pr merge"] = (0, "", "")
        there.merge(7, "abc")
        command, env = self.asked[-1]
        self.assertEqual(command, ["pr", "merge", "7", "-R", "ada/bay", "--merge", "--match-head-commit", "abc"])
        self.assertEqual((env["GH_TOKEN"], env["GH_PROMPT_DISABLED"], "GH_REPO" in env), ("tok", "1", False))
        self.assertNotIn("tok", " ".join(" ".join(c) for c, _ in self.asked if c[:2] != ["auth", "token"]))

    def test_nobody_may_push(self) -> None:
        self.answers["api"] = {"permissions": {"push": False}}
        self.assertRaisesRegex(ForgeError, r"may push to ada/bay: work \(it may only read\), ada \(it may only read\)", self.github)
        self.answers["api"] = (1, "", "gh: Not Found (HTTP 404)\n")
        self.assertRaisesRegex(ForgeError, r"work \(Not Found \(HTTP 404\)\)", self.github)
        self.answers["auth status"] = (1, "", "You are not logged into any GitHub hosts.")
        self.assertRaisesRegex(ForgeError, "has no login for github.com. Run `gh auth login`", self.github)
        with mock.patch.object(forge, "find_executable", lambda *_a: ""):
            self.assertRaisesRegex(ForgeError, "is not installed", self.github)

    def test_the_pull_request_of_a_branch(self) -> None:
        there = self.github()
        self.answers["pr list"] = [{"number": 4, "url": "https://github.com/ada/bay/pull/4"}]
        self.assertEqual(there.open(branch="b", base="main", title="T", body="B").number, 4)
        self.answers["pr list"] = []
        bodies: List[str] = []

        def create(_env: Mapping[str, str]) -> Tuple[int, str, str]:
            command = self.asked[-1][0]
            path = pathlib.Path(command[command.index("--body-file") + 1])
            bodies.extend([path.read_text(encoding="utf-8"), str(path)])
            return 0, "Warning: 1 uncommitted change\nhttps://github.com/ada/bay/pull/12\n", ""

        self.answers["pr create"] = create
        self.assertEqual(there.open(branch="b", base="main", title="T", body="Café").number, 12)
        self.assertEqual((bodies[0], os.path.exists(bodies[1])), ("Café", False))
        self.answers["pr create"] = (1, "", "\x1b[31mGraphQL: No commits between main and b\x1b[0m\nmore")
        self.assertRaisesRegex(ForgeError, "^The pull request was not opened: GraphQL: No commits between main and b$", there.open, branch="b", base="main", title="T", body="")
        self.answers["pr create"] = (0, "made", "")
        self.assertRaisesRegex(ForgeError, "did not say which", there.open, branch="b", base="main", title="T", body="")
        self.answers["pr list"] = (0, "<html>", "")
        self.assertRaisesRegex(ForgeError, "not JSON", there.open, branch="b", base="main", title="T", body="")

    def test_how_far_a_pull_request_is(self) -> None:
        def run(name: str, conclusion: str = "", *, workflow: str = "", status: str = "COMPLETED") -> Dict[str, str]:
            return {"name": name, "workflowName": workflow, "status": status, "conclusion": conclusion, "detailsUrl": "https://github.com/ada/bay/actions/runs/55/job/9"}

        self.answers["pr view"] = {"url": "u", "state": "MERGED", "headRefOid": "abc", "mergeCommit": {"oid": "def"}, "statusCheckRollup": [
            run("tests", "FAILURE", workflow="CI"), run("lint", "SKIPPED"), run("slow", status="IN_PROGRESS"), run("gate", "ACTION_REQUIRED"), run("late", "TIMED_OUT"),
            {"context": "deploy/preview", "state": "SUCCESS", "targetUrl": "https://x"}, {"context": "scan", "state": "PENDING"}, {"context": "old", "state": "ERROR"}, "x", run("tests", "SUCCESS", workflow="CI"),
        ]}
        pull = self.github().look(7)
        self.assertEqual((pull.state, pull.head, pull.merged_as), ("MERGED", "abc", "def"))
        self.assertEqual({c.name: c.state for c in pull.checks}, {
            "CI: tests": "passed", "lint": "passed", "slow": "running", "gate": "stopped", "late": "failed", "deploy/preview": "passed", "scan": "running", "old": "failed",
        })
        self.assertFalse(self.github().look(7).conflicts)
        self.answers["pr view"] = {"state": "OPEN", "mergeable": "CONFLICTING"}
        self.assertTrue(self.github().look(7).conflicts)
        self.answers["pr view"] = {"state": "OPEN", "mergeCommit": None, "statusCheckRollup": None}
        self.assertEqual(self.github().look(7).checks, ())
        self.answers["pr view"] = [1]
        self.assertRaisesRegex(ForgeError, "does not tell how pull request 7 is", self.github().look, 7)

    def test_the_log_of_a_check(self) -> None:
        there = self.github()
        lines = [f"verify\tTest\t2026-12-26T02:54:31.123Z line {n}" for n in range(300)]
        self.answers["run view"] = (0, "\n".join(lines) + "\nverify\tTest\t\ufeff2026-12-26T02:54:31Z \x1b[31mFAILED\x1b[0m", "")
        log = there.log_of(Check("tests", "failed", "https://github.com/ada/bay/actions/runs/55/job/9"))
        self.assertEqual((log.splitlines()[-1], len(log.splitlines()), log.splitlines()[0]), ("FAILED", forge.LOG_LINES, "line 151"))
        self.assertEqual(self.asked[-1][0][:3], ["run", "view", "55"])
        self.assertEqual(there.log_of(Check("other", "failed", "https://ci.example.com/1")), "")
        self.answers["run view"] = (1, "", "gone")
        self.assertEqual(there.log_of(Check("tests", "failed", "https://github.com/ada/bay/actions/runs/55")), "")

    def test_a_check_that_never_ran(self) -> None:
        there = self.github()
        check = Check("tests", "failed", "https://github.com/ada/bay/actions/runs/55/job/9")
        answers = {"repos/ada/bay/actions/jobs/9": {"steps": []}, "repos/ada/bay/check-runs/9/annotations": [{"message": "The job was not started because the spending limit is reached.\nMore"}]}
        self.answers["api"] = lambda _env: answers[self.asked[-1][0][-1]]
        self.assertEqual(there.not_started(check), "The job was not started because the spending limit is reached.")
        answers["repos/ada/bay/check-runs/9/annotations"] = []
        self.assertEqual(there.not_started(check), "it did not say why")
        answers["repos/ada/bay/actions/jobs/9"] = {"steps": [{"name": "Set up job"}]}
        self.assertEqual(there.not_started(check), "")
        self.answers["api"] = (1, "", "gone")
        self.assertEqual(there.not_started(check), "")
        self.assertEqual(there.not_started(Check("other", "failed", "https://ci.example.com/1")), "")

    def test_a_server_of_a_company(self) -> None:
        there = self.github("git.example.com")
        self.answers["pr view"] = {"state": "OPEN"}
        self.assertEqual((self.asked[-1][1].get("GH_TOKEN"), self.asked[-1][1]["GH_ENTERPRISE_TOKEN"]), (None, "tok"))
        there.look(3)
        self.assertIn("git.example.com/ada/bay", self.asked[-1][0])
        self.answers["api"] = (1, "", "no")
        there.drop_branch("overseer/x")  # GitHub may have done it
        self.assertEqual(self.asked[-1][0][-1], "repos/ada/bay/git/refs/heads/overseer/x")

    def test_a_command_that_does_not_answer(self) -> None:
        with mock.patch.object(forge, "GH_SECONDS", 0.2):
            self.assertEqual(forge._run(["/bin/sleep", "5"], {})[0], 124)
        self.assertEqual(forge._run(["/nothing/gh"], {})[0], 127)
        self.assertEqual(forge._run(["/bin/sh", "-c", "printf '\\377'; pwd >&2"], {})[1], "\ufffd")


if __name__ == "__main__":
    unittest.main()
