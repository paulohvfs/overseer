"""The last step before the remote: which identity commits, what exactly goes up, what goes along with
it, and an approved commit whose push did not happen."""

from __future__ import annotations

import subprocess
import unittest
from typing import Callable, Optional

from tests.helpers import Harness, REVIEW_ROLES, git, install_hook
from tests.test_pending_review import CONTINUE, DONE, PendingCase, Turn, _own_commit, _write

FORBIDDEN = "agent@corp-example.com"


def _new_file(h: Harness, n: int) -> None:
    _write(h, f"f{n}.txt")


class PushCase(PendingCase):
    def loop(self, turn: Turn, *, on_review: Optional[Callable[[Harness], object]] = None, **config: object) -> Harness:
        h = super().loop(turn, **config)
        for adapter in h.ov._custom_adapters.values() if on_review else ():  # type: ignore[union-attr]
            reply = adapter._handler  # type: ignore[attr-defined]

            def handler(role: str, *rest: object, reply: Callable = reply) -> object:
                if role in REVIEW_ROLES:
                    on_review(h)  # type: ignore[misc]
                return reply(role, *rest)

            adapter._handler = handler  # type: ignore[attr-defined]
        return h

    def break_push(self, h: Harness) -> None:
        git(h.repo, "remote", "set-url", "origin", str(h.root / "gone.git"))

    def repair_push(self, h: Harness) -> None:
        git(h.repo, "remote", "set-url", "origin", str(h.origin))


class TestIdentity(PushCase):
    def test_identity_changed_during_the_turn_commits_nothing(self) -> None:
        def turn(h: Harness, n: int) -> None:
            _new_file(h, n)
            git(h.repo, "config", "user.email", FORBIDDEN)

        h = self.loop(turn, forbidden_email_markers=("corp-example",))
        before = h.head()
        h.run(max_steps=3)
        self.assertEqual((h.head(), h.origin_ref()), (before, before))
        self.assertEqual(len(h.calls), 1)
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("matches forbidden marker 'corp-example'", h.notices())

    def test_identity_changed_after_the_commit_pushes_nothing(self) -> None:
        h = self.loop(
            _new_file,
            on_review=lambda h: git(h.repo, "config", "author.email", FORBIDDEN),
            forbidden_email_markers=("corp-example",),
        )
        before = h.head()
        h.run()
        self.assertEqual(h.origin_ref(), before)
        self.assertTrue(h.ov.loop_failed)

    def test_commit_the_agent_made_under_a_forbidden_identity_is_not_pushed(self) -> None:
        for who in ("user", "author", "committer"):
            with self.subTest(who=who):

                def turn(h: Harness, n: int) -> None:
                    _new_file(h, n)
                    git(h.repo, "add", "-A")
                    git(h.repo, "-c", f"{who}.email={FORBIDDEN}", "commit", "-q", "-m", "mine")

                h = self.loop(turn, forbidden_email_markers=("corp-example",))
                before = h.head()
                h.run()
                self.assertEqual(h.origin_ref(), before)
                self.assertTrue(h.ov.loop_failed)
                self.assertIn(h.head()[:7], h.notices().split("not pushed:")[1])

    def test_commits_of_the_user_are_the_users_business(self) -> None:
        h = self.loop(_new_file, forbidden_email_markers=("corp-example",))
        git(h.repo, "-c", f"user.email={FORBIDDEN}", "commit", "-q", "--allow-empty", "-m", "by the user")
        h.run()
        self.assertEqual(h.origin_ref(), h.head())


class TestDestination(PushCase):
    """Where the commits go is what the user had configured when the loop started."""

    def _refused(self, change: Callable[[Harness, str], object], *, before_the_loop: Callable[[Harness, str], object] = lambda _h, _url: None) -> str:
        h = self.loop(_new_file, on_review=lambda h: change(h, str(h.root / "elsewhere.git")))
        elsewhere = h.root / "elsewhere.git"
        subprocess.run(["git", "init", "-q", "--bare", str(elsewhere)], check=True)
        before_the_loop(h, str(elsewhere))
        before = h.head()
        h.run()
        self.assertEqual(h.origin_ref(), before)
        self.assertEqual(git(elsewhere, "for-each-ref"), "")
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("after the loop started", h.notices())
        return h.notices()

    def test_address_changed_by_an_agent(self) -> None:
        self._refused(lambda h, url: git(h.repo, "remote", "set-url", "origin", url))

    def test_push_address_changed_by_an_agent(self) -> None:
        self._refused(lambda h, url: git(h.repo, "remote", "set-url", "--push", "origin", url))

    def test_address_rewritten_by_an_agent(self) -> None:
        self._refused(lambda h, url: git(h.repo, "config", f"url.{url}.pushInsteadOf", str(h.origin)))

    def test_branch_sent_to_another_remote_by_an_agent(self) -> None:
        def change(h: Harness, url: str) -> None:
            git(h.repo, "remote", "add", "other", url)
            git(h.repo, "config", "branch.main.pushRemote", "other")

        self._refused(change)

    def test_branch_sent_by_an_agent_to_a_remote_that_the_user_has(self) -> None:
        """Its address is the one it had when the loop started: only the change of remote tells."""
        for name in ("branch.main.pushRemote", "remote.pushDefault"):
            with self.subTest(name=name):
                notices = self._refused(
                    lambda h, _url: git(h.repo, "config", name, "other"),
                    before_the_loop=lambda h, url: git(h.repo, "remote", "add", "other", url),
                )
                self.assertIn("the branch now goes to `other` instead of `origin`", notices)

    def test_branch_sent_to_an_address_by_an_agent(self) -> None:
        self._refused(lambda h, url: git(h.repo, "config", "branch.main.pushRemote", url))


class TestWhatGoesUp(PushCase):
    def test_commit_that_appears_during_the_push_stays_local(self) -> None:
        h = self.loop(_new_file)
        install_hook(h.repo, "pre-push", "git commit -q --allow-empty --no-verify -m late")
        h.run()
        self.assertEqual(h.origin_ref(), git(h.repo, "rev-parse", "HEAD~1"))

    def test_tags_do_not_go_along(self) -> None:
        def turn(h: Harness, n: int) -> None:
            _own_commit(h, "a.txt")
            git(h.repo, "tag", "-a", "-m", "x", "v9")

        h = self.loop(turn)
        git(h.repo, "config", "push.followTags", "true")
        h.run()
        self.assertEqual(h.origin_ref(), h.head())
        self.assertEqual(git(h.origin, "tag"), "")

    def test_commits_of_a_submodule_do_not_go_along(self) -> None:
        def turn(h: Harness, _n: int) -> None:
            git(h.repo / "lib", "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "unseen")

        h = self.loop(turn)
        git(h.repo, "config", "protocol.file.allow", "always")
        lib = h.root / "lib.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(h.origin), str(lib)], check=True)
        git(h.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "lib")
        git(h.repo / "lib", "config", "protocol.file.allow", "always")
        git(h.repo, "commit", "-q", "-m", "add lib")
        # With a remote given by its address git pushes the submodule to wherever that one is set to go.
        git(h.repo, "config", "branch.main.remote", str(h.origin))
        published = git(lib, "rev-parse", "main")
        for name, value in (("push.recurseSubmodules", "on-demand"), ("submodule.recurse", "true")):
            with self.subTest(setting=name):
                git(h.repo, "config", name, value)
                h.run()
                self.assertEqual(git(lib, "rev-parse", "main"), published)
                self.assertTrue(h.ov.loop_failed)
                git(h.repo, "config", "--unset", name)

    def test_the_users_unpushed_commits_are_counted_before_the_push(self) -> None:
        def turn(h: Harness, n: int) -> None:
            _own_commit(h, f"agent{n}.txt")
            _new_file(h, n)

        h = self.loop(turn)
        first, second = _own_commit(h, "u1.txt"), _own_commit(h, "u2.txt")
        h.run()
        self.assertEqual(h.origin_ref(), h.head())
        said = h.notices()
        self.assertIn("2 commit(s) that neither Overseer nor an agent made go along with this push", said)
        self.assertTrue(first[:7] in said and second[:7] in said)
        self.assertLess(said.index("go along with this push"), said.index("pushed: origin"))
        h.run()
        self.assertEqual(h.notices().count("go along with this push"), 1)

    def test_commits_of_the_agents_in_earlier_runs_are_not_counted_as_the_users(self) -> None:
        h = self.loop(_new_file, auto_push=False)
        h.run()
        h.ov.config.auto_push = True
        h.run()
        self.assertEqual(h.origin_ref(), h.head())
        self.assertNotIn("go along with this push", h.notices())


class TestDetachedHead(PushCase):
    def test_a_checkout_on_no_branch_pauses_like_a_missing_remote(self) -> None:
        h = self.loop(lambda h, n: (_new_file(h, n), CONTINUE)[1])
        git(h.repo, "checkout", "-q", "--detach")
        before = h.origin_ref()
        h.run(max_steps=3)
        self.assertEqual(h.origin_ref(), before)
        self.assertEqual(len(h.review_calls()), 1)
        self.assertTrue(h.ov.loop_failed)
        self.assertIn("HEAD is detached", h.notices())

    def test_it_is_no_problem_with_auto_push_off(self) -> None:
        h = self.loop(_new_file, auto_push=False)
        git(h.repo, "checkout", "-q", "--detach")
        h.run()
        self.assertFalse(h.ov.loop_failed)


class TestPushThatDidNotHappen(PushCase):
    def _failed_push(self, turn: Turn) -> Harness:
        h = self.loop(turn)
        self.break_push(h)
        h.run()
        self.assertTrue(h.ov.loop_failed)
        return h

    def test_the_next_run_pushes_it_before_the_first_step(self) -> None:
        seen = []

        def turn(h: Harness, n: int) -> str:
            seen.append(h.origin_ref())
            if n == 1:
                _new_file(h, n)
            return DONE

        h = self._failed_push(turn)
        self.repair_push(h)
        h.run()
        self.assertEqual(seen[1], h.head())
        self.assertFalse(h.ov.loop_failed)
        self.assertEqual(len(h.review_calls()), 1)
        h.run()
        self.assertEqual(h.notices().count("pushed: origin"), 1)

    def test_it_pauses_again_before_any_agent_runs_when_the_push_still_fails(self) -> None:
        h = self._failed_push(_new_file)
        calls = len(h.calls)
        h.run()
        self.assertEqual(len(h.calls), calls)
        self.assertTrue(h.ov.loop_failed)

    def test_newer_commits_wait_for_the_gate_and_take_it_along(self) -> None:
        seen = []

        def turn(h: Harness, n: int) -> None:
            seen.append(h.origin_ref())
            _new_file(h, n)

        h = self._failed_push(turn)
        self.repair_push(h)
        before = h.origin_ref()
        _own_commit(h, "user.txt")
        h.run()
        self.assertEqual(seen[1], before)
        self.assertIn("approved by an earlier run and not pushed", h.notices())
        self.assertEqual(h.origin_ref(), h.head())

    def test_with_auto_push_off_it_is_only_mentioned(self) -> None:
        h = self._failed_push(lambda h, n: _new_file(h, n) if n == 1 else None)
        self.repair_push(h)
        before = h.origin_ref()
        h.ov.config.auto_push = False
        h.run()
        self.assertEqual(h.origin_ref(), before)
        self.assertIn("approved by an earlier run and not pushed", h.notices())
        self.assertFalse(h.ov.loop_failed)

    def test_it_is_per_branch(self) -> None:
        h = self._failed_push(lambda h, n: _new_file(h, n) if n == 1 else None)
        approved, before = h.head(), h.origin_ref()
        self.repair_push(h)
        git(h.repo, "checkout", "-q", "-b", "other", "HEAD~1")
        h.run()
        self.assertEqual((h.origin_ref(), h.origin_ref("other")), (before, ""))
        git(h.repo, "checkout", "-q", "main")
        h.run()
        self.assertEqual(h.origin_ref(), approved)

    def test_a_fix_that_went_to_another_branch_is_left_for_the_user(self) -> None:
        def turn(h: Harness, n: int) -> None:
            if n == 2:
                git(h.repo, "checkout", "-q", "-b", "stray")
            if n < 3:
                _new_file(h, n)

        self.verdicts = [False]
        h = self.loop(turn, max_consecutive_failures=2)
        h.run()
        self.assertIn("the checkout moved from main to stray", h.notices())
        h.run()
        self.assertEqual(h.origin_ref("stray"), "")

    def test_nothing_is_said_when_the_user_pushed_it(self) -> None:
        h = self._failed_push(lambda h, n: _new_file(h, n) if n == 1 else None)
        self.repair_push(h)
        git(h.repo, "push", "-q", "origin", "main")
        h.run()
        self.assertNotIn("approved by an earlier run", h.notices())
        self.assertFalse(h.ov.loop_failed)


if __name__ == "__main__":
    unittest.main()
