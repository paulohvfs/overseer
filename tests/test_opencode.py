"""OpenCode: its turns, its quota with a month, its models and its services, and that nobody sees it where it is not."""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional, Sequence
from unittest import mock

from overseer import connections, live, opencode
from overseer.about import instructions_of, models_of, skills_of
from overseer.accounts import measured_as
from overseer.activity import TurnLog
from overseer.config import OverseerConfig, ProviderSettings
from overseer.connections import Wanted, connect, disconnect, services
from overseer.events import OpenCodeEvents
from overseer.orchestrator import Overseer
from overseer.preflight import run_preflight
from overseer.providers import OpenCodeAdapter, ProviderResult
from overseer.quotas import ProviderQuota, WindowQuota, collect_all_quotas
from overseer.router import select_provider
from overseer.signed_in import signed_in_as
from overseer.specialists import SPECIALISTS, get_specialist
from overseer.team import Team, load_team, save_team
from overseer.words import name_of

from .helpers import NOW, agy_json, system_path

DAY = 86400.0
FAKE = pathlib.Path(__file__).with_name("fake_opencode.py")


def usage(hours: float = 12, week: float = 21, month: float = 14, **changed: Any) -> Dict[str, Any]:
    ends = {"rolling": NOW + 3 * 3600, "weekly": NOW + 2 * DAY, "monthly": NOW + 20 * DAY}
    used = {"rolling": hours, "weekly": week, "monthly": month}
    return {"workspace": {"id": "wrk_1", "usageURL": "https://x.test"}, "budgets": [], "go": {name: {"percent": used[name], "limited": False, "resetsAt": ends[name] * 1000, **changed.get(name, {})} for name in ends}}


def model(name: str, efforts: List[str], price: float, *, provider: str = "opencode-go", status: str = "active", label: str = "") -> Dict[str, Any]:
    return {"id": name, "providerID": provider, "name": label or name, "status": status, "variants": [{"id": e} for e in efforts], "cost": [{"input": price / 4, "output": price}]}


def event(kind: str, at: float = NOW, **part: Any) -> Dict[str, Any]:
    return {"type": kind, "timestamp": at * 1000, "sessionID": "ses_d4aeae42effeaSnc6DiZlOqE4s", "part": part}


def tool(name: str, given: Dict[str, Any], *, status: str = "completed", code: Optional[int] = None) -> Dict[str, Any]:
    about = {"metadata": {"truncated": False, **({} if code is None else {"exit": code})}}
    return event("tool_use", type="tool", id=f"call_{name}", tool=name, state={"status": status, "input": given, "output": "x", "metadata": about, "time": {"start": NOW * 1000, "end": (NOW + 2.5) * 1000}})


WORK = [
    event("step_start", messageID="m1"),
    event("text", messageID="m1", text="I read the diff first."),
    tool("shell", {"command": "git show HEAD"}),
    tool("read", {"path": "src/app.py"}),
    tool("shell", {"command": "make test"}, code=2),
    event("step_finish", messageID="m1", reason="tool-calls"),
    event("text", messageID="m2", text="OVERSEER_REVIEW: APPROVED"),
    event("text", messageID="m2", text="It does what it says."),
    event("step_finish", messageID="m2", reason="stop"),
]


ENDS = event("step_finish", reason="stop")


def said(message: str, text: str) -> Dict[str, Any]:
    return event("text", messageID=message, text=text)


class Here(unittest.TestCase):
    """A repository and a home, with a stand-in for OpenCode in the PATH."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.repo, self.home, self.bin, self.says = (self.root / name for name in ("repo", "home", "bin", "says"))
        for directory in (self.repo, self.home, self.bin, self.says):
            directory.mkdir()
        self.binary = self.bin / "opencode"
        self.binary.write_text(f"#!{sys.executable}\n{FAKE.read_text(encoding='utf-8')}", encoding="utf-8")
        self.binary.chmod(0o755)
        self.config = OverseerConfig(repo_root=self.repo)
        self.env = {"PATH": f"{self.bin}{os.pathsep}{system_path()}", "HOME": str(self.home), "FAKE_OPENCODE": str(self.says)}

    def tell(self, name: str, what: Any) -> None:
        (self.says / name).write_text(json.dumps(what), encoding="utf-8")

    def calls(self) -> List[Dict[str, Any]]:
        return [json.loads(line) for line in (self.says / "calls").read_text(encoding="utf-8").splitlines()]

    def quota(self, **options: Any) -> ProviderQuota:
        return collect_all_quotas(self.config, home_dir=self.home, provider_envs={"opencode": self.env, "antigravity": self.env}, now=NOW, agy_runner=lambda env: (0, agy_json(10, 10)), **options)["opencode"]

    def turn(self, role: str = "review", limit: int = 30, **tuning: str) -> ProviderResult:
        adapter = OpenCodeAdapter(self.repo, self.env)
        adapter.binary, adapter.tuning = str(self.binary), {role: tuning} if tuning else {}
        prompt, self.out = self.root / "prompt.md", self.root / "out" / "turn-out.md"
        prompt.write_text("--check this", encoding="utf-8")
        return adapter.run(role, prompt, self.out, timeout=limit)


class TestATurn(Here):
    def test_a_review(self) -> None:
        self.tell("events", WORK)
        result = self.turn()
        self.assertEqual(result.status, "DONE", result.reason)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "OVERSEER_REVIEW: APPROVED\n\nIt does what it says.")
        self.assertEqual(result.session_id, "ses_d4aeae42effeaSnc6DiZlOqE4s")
        call = self.calls()[0]
        self.assertEqual(call["cwd"], str(self.repo))
        self.assertEqual(call["words"][:9], ["run", "--standalone", "--auto", "--format", "json", "--model", "opencode-go/glm-5.3#high", "--agent", "plan"])
        self.assertEqual(call["words"][-2:], ["--", "--check this"])

    def stays(self, seconds: float, *last: Dict[str, Any], wait: float = 0.3, limit: int = 30, after: Sequence[Dict[str, Any]] = ()) -> ProviderResult:
        """A turn that ends with these events, while a command of the agent keeps OpenCode there."""
        self.tell("events", [*WORK[:6], *last])
        self.tell("stays", seconds)
        self.tell("after", after)
        with mock.patch("overseer.providers.STAYS_SECONDS", wait):
            began = time.monotonic()
            result = self.turn(limit=limit)
        self.took = time.monotonic() - began
        return result

    def test_an_answer_counts_when_opencode_stays_after_it(self) -> None:
        for wait, limit in ((0.3, 30), (60, 1)):  # also when its time is over while it is waited for
            with self.subTest(wait=wait, limit=limit):
                result = self.stays(20, said("m2", "All is well.\n\nOVERSEER_REVIEW: APPROVED"), ENDS, wait=wait, limit=limit)
                self.assertEqual((result.status, result.exit_code), ("DONE", 0), result.reason)
                self.assertEqual(self.out.read_text(encoding="utf-8"), "All is well.\n\nOVERSEER_REVIEW: APPROVED")
                self.assertLess(self.took, 10)
                self.assertIn("it was still there after the answer", pathlib.Path(f"{self.out}.log").read_text(encoding="utf-8"))

    def test_the_time_of_a_turn_still_ends_one_without_a_last_word(self) -> None:
        for last in ([said("m2", "I wait for the tests that I started."), ENDS], [said("m2", "OVERSEER_REVIEW: APPROVED")]):
            with self.subTest(last=last):
                self.assertEqual(self.stays(20, *last, limit=1).status, "TIMEOUT")

    def test_what_it_says_once_its_command_is_over_counts(self) -> None:
        after = [event("step_start", messageID="m3"), said("m3", "The tests fail.\n\nOVERSEER_REVIEW: REJECTED"), ENDS]
        self.stays(1, said("m2", "OVERSEER_REVIEW: APPROVED"), ENDS, wait=15, after=after)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "The tests fail.\n\nOVERSEER_REVIEW: REJECTED")

    def test_what_the_user_wrote_for_claude_code_is_kept_from_it(self) -> None:
        self.turn()
        given = self.calls()[0]["env"]
        self.assertEqual({given[name] for name in ("OPENCODE_DISABLE_CLAUDE_CODE", "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT")}, {"1"})

    def test_a_build_may_edit_with_the_model_that_the_user_chose(self) -> None:
        self.turn("implement", model="opencode-go/kimi-k3.1-pro", effort="low")
        words = self.calls()[0]["words"]
        self.assertEqual((words[6], words[8]), ("opencode-go/kimi-k3.1-pro#low", "build"))

    def test_the_steps_are_in_the_log(self) -> None:
        self.tell("events", WORK)
        self.turn()
        log = TurnLog(pathlib.Path(f"{self.out}.log"), "opencode")
        log.refresh()
        self.assertEqual([entry["label"] for entry in log.entries], ["I read the diff first.", "Reading the changes", "Reading app.py", "Running test suite"])
        self.assertEqual([entry.get("ok") for entry in log.entries], [None, True, True, False])
        self.assertEqual((log.entries[1]["seconds"], log.entries[3]["exit"], log.entries[2]["path"]), (2.5, 2, "src/app.py"))

    def test_why_it_stopped(self) -> None:
        for error, status in (
            ({"type": "provider.go-limit", "status": 429, "message": "OpenCode Go weekly usage limit reached. Switch to a free model"}, "RATE_LIMIT"),
            ({"type": "provider.rate-limit", "status": 429, "message": "Slow down"}, "RATE_LIMIT"),
            ({"type": "provider.auth", "status": 401, "message": "Invalid key"}, "AUTH_ERROR"),
            ({"type": "provider.go-access", "status": 403, "message": "Not for you"}, "PLAN_ENDED"),
            ({"type": "provider.no-route", "message": "Model unavailable: opencode-go/none"}, "CRASH"),
            ("what", "CRASH"),
        ):
            with self.subTest(error=error):
                self.tell("events", [WORK[0], {"type": "error", "sessionID": "ses_1", "error": error}])
                self.tell("exit", 1)
                self.assertEqual(self.turn().status, status)

    def test_a_file_about_limits_is_no_limit(self) -> None:
        self.tell("events", [tool("read", {"path": "rate limit exceeded.md"}), event("text", messageID="m", text="429 too many requests is handled.")])
        self.assertEqual(self.turn().status, "DONE")

    def test_lines_that_are_no_events(self) -> None:
        events = OpenCodeEvents(io.TextIOWrapper(io.BytesIO()), self.root / "log")
        self.assertEqual([events.notes_of(line) for line in ("plain", "[1]", '{"type": 3}', "")], [[], [], [], []])
        self.assertEqual(events.answer(), 'plain\n[1]\n{"type": 3}\n')
        self.assertEqual(events.notes_of('{"type": "text", "part": 4}'), [])
        self.assertEqual(events.notes_of('{"type": "tool_use", "part": {"state": []}}')[0], "▸ Running a tool")


class TestItsQuota(Here):
    def test_three_windows(self) -> None:
        self.tell("usage", usage())
        quota = self.quota()
        self.assertEqual((quota.status, quota.reason), ("available", "available"))
        self.assertEqual({name: used for name, (used, _) in quota.windows().items()}, {"five_hour": 12, "weekly": 21, "monthly": 14})
        assert quota.monthly
        self.assertIn(quota.monthly.window_minutes, {days * 1440 for days in (28, 29, 30, 31)})
        self.assertEqual(quota.to_dict(NOW)["monthly"]["used_pct"], 14)
        self.assertEqual(self.calls()[0]["words"], ["api", "--standalone", "get", "/api/experimental/usage/limits"])
        self.assertEqual(self.calls()[0]["cwd"], os.path.abspath(os.sep))

    def test_a_month_that_is_used_up(self) -> None:
        self.tell("usage", usage(month=91))
        quota = self.quota()
        self.assertEqual((quota.status, quota.reason, quota.back_at(NOW)), ("limit_reached", "monthly window at 91% (>= 90%)", NOW + 20 * DAY))

    def test_a_limit_below_its_percentage(self) -> None:
        self.tell("usage", usage(weekly={"limited": True}))
        self.assertEqual(self.quota().status, "limit_reached")

    def test_who_cannot_use_it(self) -> None:
        for said, words in ((None, "it is not logged in"), ({"workspace": {"id": "w", "usageURL": "u"}, "budgets": []}, "no OpenCode Go plan")):
            with self.subTest(said=said):
                self.tell("usage", said)
                quota = self.quota()
                self.assertEqual((quota.status, quota.eligible), ("unavailable", False))
                self.assertIn(words, quota.reason)

    def test_an_answer_that_is_not_understood(self) -> None:
        self.tell("usage", {"go": 4})
        self.assertEqual(self.quota().status, "no_data")

    def test_a_model_of_the_users_own(self) -> None:
        self.env["OVERSEER_OPENCODE_MODEL"] = "anthropic/claude"
        self.assertEqual(self.quota().status, "no_data")
        self.assertFalse((self.says / "calls").exists())

    def test_the_answer_is_kept_for_a_moment(self) -> None:
        self.tell("usage", usage())
        for _ in range(2):
            self.quota(cache_dir=self.repo / ".overseer")
        self.assertEqual(len(self.calls()), 1)

    def test_what_its_turns_take_is_kept_apart_from_antigravity_in_the_same_home(self) -> None:
        self.assertEqual(measured_as("antigravity", "/home/ana"), "/home/ana")
        self.assertEqual(len({measured_as(name, "/home/ana") for name in ("antigravity", "opencode", "zeta")}), 3)
        self.assertEqual(measured_as("opencode", ""), "")
        self.assertEqual(ProviderQuota("opencode", "available", account="/home/ana").measured_as, measured_as("opencode", "/home/ana"))

    def test_the_month_sets_the_pace_when_it_has_less_left(self) -> None:
        week = WindowQuota(20, NOW + 100 * 3600)
        alone = ProviderQuota("opencode", "available", weekly=week)
        self.assertAlmostEqual(alone.headroom_per_hour(NOW), 0.8)
        for used, headroom in ((20, 0.32), (0, 0.4)):
            self.assertAlmostEqual(ProviderQuota("opencode", "available", weekly=week, monthly=WindowQuota(used, NOW + 500 * 3600)).headroom_per_hour(NOW), headroom)
        self.assertAlmostEqual(ProviderQuota("opencode", "available", weekly=week, monthly=WindowQuota(0, NOW + 100 * 3600)).headroom_per_hour(NOW), 0.8)


class TestWhereItIsNot(Here):
    def names(self) -> List[str]:
        report = run_preflight(self.config, base_env=self.env, home_dir=self.home)
        self.assertEqual("provider_opencode" in [check.name for check in report.checks], "opencode" in report.provider_env)
        return list(report.provider_env)

    def test_it_is_there_once_it_is_installed(self) -> None:
        self.assertIn("opencode", self.names())
        self.binary.unlink()
        self.assertNotIn("opencode", self.names())
        self.assertIn("antigravity", self.names())

    def test_overseer_json_has_the_last_word(self) -> None:
        self.config.providers["opencode"] = ProviderSettings(enabled=False)
        self.assertNotIn("opencode", self.names())
        self.config.providers["opencode"] = ProviderSettings(enabled=True)
        self.binary.unlink()
        self.assertIn("opencode", self.names())

    def test_it_has_no_quota_there(self) -> None:
        self.assertNotIn("opencode", collect_all_quotas(self.config, home_dir=self.home, provider_envs={"codex": self.env}, now=NOW, agy_runner=lambda env: (0, agy_json(10, 10))))


class TestItsJobs(Here):
    def test_it_only_reviews_until_the_user_says_so(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            team = load_team(self.repo)
            self.assertEqual([team.takes("opencode", job) for job in ("build", "review")], [False, True])
            self.assertEqual([team.takes("claude", job) for job in ("build", "review")], [True, True])
            for takes in (True, False):
                save_team(self.repo, load_team(self.repo).with_choices(jobs={"opencode": {"build": takes}}))
                self.assertEqual(load_team(self.repo).takes("opencode", "build"), takes)
            self.assertEqual(load_team(self.repo), Team())
            save_team(self.repo, load_team(self.repo).with_choices(jobs={"opencode": {"review": False}}))
            self.assertEqual([load_team(self.repo).takes("opencode", job) for job in ("build", "review")], [False, False])

    def test_the_terminal_names_it_with_the_others(self) -> None:
        self.config.providers["codex"] = ProviderSettings(enabled=False)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            save_team(self.repo, load_team(self.repo).with_choices(jobs={"opencode": {"build": True}}))
            said = io.StringIO()
            Overseer(self.config, out_stream=said, home_dir=self.home, base_env=self.env)._tell_team(review=True, color=False)
        self.assertIn("Your choice in the panel: Claude, Antigravity and OpenCode build and review.", said.getvalue())

    def test_who_gets_the_turn(self) -> None:
        quotas = {name: ProviderQuota(name, "available", WindowQuota(used, NOW + 3600), WindowQuota(used, NOW + DAY)) for name, used in (("claude", 50), ("opencode", 5))}
        team = Team()
        self.assertEqual(select_provider("implement", team.quotas_for("implement", quotas), now=NOW).provider, "claude")
        self.assertEqual(select_provider("review", team.quotas_for("review", quotas), implementer_provider="claude", now=NOW).provider, "opencode")
        self.assertIn("until you say so", team.quotas_for("implement", quotas)["opencode"].reason)

    def test_every_role_has_a_model_and_an_effort(self) -> None:
        for role in SPECIALISTS:
            chosen, effort = get_specialist(role).model_and_effort("opencode")
            self.assertTrue(chosen.startswith(opencode.GO + "/") and effort, role)
        self.assertEqual(get_specialist("review").describe_for("opencode"), "GLM-5.3/high")
        self.assertEqual(get_specialist("review").tuned_for("opencode", {"model": "opencode-go/kimi-k3.1-pro", "effort": "max"}).describe_for("opencode"), "Kimi K3.1 Pro/max")
        self.assertEqual(name_of("opencode"), "OpenCode")


class TestWhatItHas(Here):
    def test_its_models(self) -> None:
        self.tell("models", [
            model("glm-5.4", ["low", "high", "max"], 4.4, label="GLM-5.4"), model("kimi-k3", ["max"], 15), model("free", ["low"], 0), model("plain", [], 1), model("old", ["low"], 1, status="beta"),
            model("qwen", ["none", "xhigh", "low"], 4.4), model("deepseek", ["high"], 2, provider="opencode"), {"id": 4, "variants": 3, "cost": None},
        ][:-1])
        self.assertEqual(models_of("opencode", self.config, self.env), [
            {"id": "opencode-go/kimi-k3", "label": "kimi-k3", "efforts": ["max"]},
            {"id": "opencode-go/glm-5.4", "label": "GLM-5.4", "efforts": ["low", "high", "max"]},
            {"id": "opencode-go/qwen", "label": "qwen", "efforts": ["low", "xhigh"]},
        ])

    def test_which_models_take_no_pictures(self) -> None:
        self.tell("models", [
            {**model("sees", ["high"], 3), "capabilities": {"input": ["text", "image"]}}, {**model("reads", ["high"], 2), "capabilities": {"input": ["text"]}}, {**model("untold", ["high"], 1), "capabilities": {}},
        ])
        self.assertEqual([(m["label"], m.get("blind", False)) for m in models_of("opencode", self.config, self.env)], [("sees", False), ("reads, no pictures", True), ("untold", False)])

    def test_who_cannot_look_at_the_pictures_of_the_work(self) -> None:
        self.tell("models", [{**model("glm-5.3", ["high"], 3), "capabilities": {"input": ["text"]}}, {**model("sees", ["high"], 2), "capabilities": {"input": ["text", "image"]}}])
        ready = {"opencode": ProviderQuota(provider="opencode", status="available"), "claude": ProviderQuota(provider="claude", status="available")}
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            ov = Overseer(self.config, out_stream=io.StringIO(), home_dir=self.home, base_env=self.env)
            with mock.patch.object(ov, "_shows_pictures", lambda: False):
                self.assertEqual(ov._blind("review", ready), set())
            self.assertFalse((self.says / "calls").exists())  # nobody asks it for nothing
            with mock.patch.object(ov, "_shows_pictures", lambda: True):
                self.assertEqual(ov._blind("review", {"claude": ready["claude"]}), set())
                self.assertEqual([ov._blind(role, ready) for role in ("review", "re_review")], [{"opencode"}] * 2)
                self.assertEqual(sum(call["words"][0] == "serve" for call in self.calls()), 1)
                live.save_tuning(self.repo, "opencode", "review", {"model": "opencode-go/sees", "effort": "high"})
                self.assertEqual([ov._blind(role, ready) for role in ("review", "re_review")], [set(), {"opencode"}])

    def test_no_models_when_it_does_not_start(self) -> None:
        self.binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        self.assertEqual(models_of("opencode", self.config, self.env), [])

    def test_whose_account(self) -> None:
        self.assertEqual(signed_in_as("opencode", self.config, self.env), "me@example.com")
        self.assertEqual(signed_in_as("opencode", self.config, {**self.env, "OPENCODE_API_KEY": "k"}), "")

    def test_what_it_reads(self) -> None:
        mine = self.home / ".config" / "opencode"
        for path in (mine / "AGENTS.md", self.repo / "AGENTS.md", self.repo / "CLAUDE.md"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        for folder in (mine / "skills" / "mine", self.repo / ".opencode" / "skills" / "ours", self.home / ".claude" / "skills" / "not"):
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
        self.assertEqual([text.path for text in instructions_of("opencode", self.config, self.env)], [mine / "AGENTS.md", self.repo / "AGENTS.md"])
        self.assertEqual([text.path.parent.name for text in skills_of("opencode", self.config, self.env)], ["ours", "mine"])


class TestItsServices(Here):
    def setUp(self) -> None:
        super().setUp()
        self.cli = connections.cli_of("opencode", self.config, self.env)
        self.file = self.home / ".config" / "opencode" / "opencode.json"

    def test_one_is_added_shown_and_taken_out(self) -> None:
        connect(self.cli, Wanted("docs", url="https://docs.test/mcp", keys=(("Authorization", "Bearer a b"),)))
        connect(self.cli, Wanted("files", command=("npx", "server-files", "/a b")))
        self.assertRaisesRegex(connections.NotConnected, "has a docs already", connect, self.cli, Wanted("docs", url="https://other.test"))
        self.tell("states", {"docs": {"status": "needs_auth", "error": "log in"}})
        self.tell("project", True)
        self.assertEqual([(s.name, s.where, s.state, s.fixed) for s in services(self.cli)], [
            ("docs", "https://docs.test/mcp", "login", False), ("files", "npx server-files '/a b'", "ready", False), ("of-the-project", "", "ready", True),
        ])
        self.assertIn("--global", next(call["words"] for call in self.calls() if call["words"][:2] == ["mcp", "add"]))
        disconnect(self.cli, "docs")
        self.assertEqual(list(json.loads(self.file.read_text(encoding="utf-8"))["mcp"]["servers"]), ["files"])
        self.assertRaisesRegex(connections.NotConnected, "has no docs", disconnect, self.cli, "docs")

    def test_a_file_that_the_user_wrote_with_comments_stays(self) -> None:
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{\n  // mine\n  "mcp": {}\n}', encoding="utf-8")
        self.assertRaisesRegex(connections.NotConnected, "by hand", disconnect, self.cli, "docs")
        self.assertIn("// mine", self.file.read_text(encoding="utf-8"))

    def test_a_login_is_done_by_hand(self) -> None:
        self.assertRaisesRegex(connections.NotConnected, "opencode mcp auth docs", connections.Login, self.cli, "docs")


if __name__ == "__main__":
    unittest.main()
