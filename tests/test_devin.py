"""Devin: its turns, which models of it are free and which take from its plan, what it brings along, and its services."""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional, Type
from unittest import mock

from overseer import connections
from overseer.about import instructions_of, models_of, skills_of
from overseer.accounts import login_answered, login_command, lost_logins
from overseer.activity import TurnLog
from overseer.config import OverseerConfig, load_config
from overseer.connections import Wanted, connect, disconnect, services
from overseer.live import save_tuning
from overseer.preflight import run_preflight
from overseer.providers import DevinAdapter, DevinPlanAdapter, ProviderResult
from overseer.quotas import ProviderQuota, WindowQuota, collect_all_quotas, devin_windows, window_tag
from overseer.router import select_provider
from overseer.specialists import get_specialist, plain_model
from overseer.team import load_team
from overseer.words import why

from .helpers import NOW, agy_json, system_path

# As Devin 3000 draws it
SCREEN = """\x1b[2K \x1b[1mUsage\x1b[0m
 \x1b[38;2;128;128;128mDaily\x1b[0m   \u25a0\u25a0\u25a0\u25a0\x1b[38;2;72;72;72m\u25a0\x1b[0m  \x1b[38;2;248;81;73m75% used\x1b[0m\x1b[38;2;128;128;128m \u00b7 resets in 16h 43m\x1b[0m
 \x1b[38;2;128;128;128mWeekly\x1b[0m  \u25a0\u25a0\u25a0\u25a0\u25a0  \x1b[38;2;248;81;73m89% used\x1b[0m\x1b[38;2;128;128;128m \u00b7 resets in 5d 16h\x1b[0m

 No usage yet in this session.
"""
FAKE = pathlib.Path(__file__).with_name("fake_devin.py")


def says(text: str, message: str = "m1") -> Dict[str, Any]:
    return {"sessionUpdate": "agent_message_chunk", "messageId": message, "content": {"type": "text", "text": text}}


def tool(name: str, kind: str, given: Dict[str, Any], **more: Any) -> List[Dict[str, Any]]:
    return [{"sessionUpdate": "tool_call", "toolCallId": name, "title": f"Use {name}", "kind": kind, "status": "in_progress", "rawInput": given},
            {"sessionUpdate": "tool_call_update", "toolCallId": name, "status": "completed", **more}]


def question(kind: str) -> Dict[str, Any]:
    return {"ask": {"toolCall": {"toolCallId": "t9", "kind": kind}, "options": [{"optionId": "yes", "kind": "allow_once"}, {"optionId": "no", "kind": "reject_once"}]}}


def models(**tiers: str) -> str:
    def family(uid: str, label: str) -> Dict[str, Any]:
        return {"family_label": label, "family_uid": uid, "variants": [{"model_uid": f"{uid}-{effort}", "label": label, "cost_tier": tiers.get(uid.replace("-", "_"), "")} for effort in ("low", "medium", "high", "xhigh", "max")]}

    return json.dumps({"families": [family("swe-2-1", "SWE-2.1"), family("claude-opus-5-6", "Claude Opus 5.6")]})


class Here(unittest.TestCase):
    """A repository and a home, with a stand-in for Devin in the PATH."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.repo, self.home, self.bin, self.says = (self.root / name for name in ("repo", "home", "bin", "says"))
        for directory in (self.repo, self.home, self.bin, self.says):
            directory.mkdir()
        state = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.binary = self.bin / "devin"
        self.binary.write_text(f"#!{sys.executable}\n{FAKE.read_text(encoding='utf-8')}", encoding="utf-8")
        self.binary.chmod(0o755)
        self.config = OverseerConfig(repo_root=self.repo)
        self.env = {"PATH": f"{self.bin}{os.pathsep}{system_path()}", "HOME": str(self.home), "FAKE_DEVIN": str(self.says)}

    def tell(self, name: str, what: Any) -> None:
        (self.says / name).write_text(what if isinstance(what, str) else json.dumps(what), encoding="utf-8")

    def calls(self) -> List[Dict[str, Any]]:
        return [json.loads(line) for line in (self.says / "calls").read_text(encoding="utf-8").splitlines()]

    def asked(self) -> Dict[str, Any]:
        return {call["asked"]: call["given"] for call in self.calls() if "asked" in call}

    def answers(self) -> List[str]:
        return [call["answer"]["outcome"].get("optionId", call["answer"]["outcome"]["outcome"]) for call in self.calls() if "answer" in call]

    def turn(self, role: str = "review", timeout: int = 30, *, kind: Type[DevinAdapter] = DevinAdapter, **tuning: str) -> ProviderResult:
        adapter = kind(self.repo, self.env)
        adapter.binary, adapter.tuning = str(self.binary), {role: tuning} if tuning else {}
        prompt, self.out = self.root / "prompt.md", self.root / "out" / "turn-out.md"
        prompt.write_text("Check this", encoding="utf-8")
        return adapter.run(role, prompt, self.out, timeout=timeout)

    def quota(self, cache_dir: Optional[pathlib.Path] = None, of: str = "devin", at: float = NOW, **more: Any) -> ProviderQuota:
        return collect_all_quotas(self.config, cache_dir=cache_dir, **more, home_dir=self.home, provider_envs={of: self.env, "antigravity": self.env}, now=at, agy_runner=lambda env: (0, agy_json(10, 10)))[of]


class TestATurn(Here):
    def test_a_review(self) -> None:
        self.tell("updates", [says("I read the diff first."), *tool("t1", "execute", {"command": "git show HEAD"}), says("OVERSEER_REVIEW: ", "m2"), says("APPROVED", "m2")])
        result = self.turn()
        self.assertEqual(result.status, "DONE", result.reason)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "OVERSEER_REVIEW: APPROVED")
        self.assertEqual(self.calls()[0]["words"], ["acp", "--process-model=in-process", "--model", "swe-2-1-high", "--agent-type", "review"])
        asked = self.asked()
        self.assertEqual((asked["session/new"]["cwd"], asked["session/set_mode"]["modeId"]), (str(self.repo), "bypass"))
        self.assertEqual(asked["session/prompt"]["prompt"], [{"type": "text", "text": "Check this"}])

    def test_a_review_counts_when_devin_stays_after_it(self) -> None:
        self.tell("updates", [says("OVERSEER_REVIEW: REJECTED", "m1")])
        self.tell("stays", 20)
        with mock.patch("overseer.providers.STAYS_SECONDS", 0.3):
            began = time.monotonic()
            self.assertEqual(self.turn().status, "DONE")
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "OVERSEER_REVIEW: REJECTED")

    def test_a_build_with_the_model_that_the_user_chose(self) -> None:
        self.tell("updates", [question("edit"), says("Done")])
        self.turn("implement", model="glm-5-3", effort="max")
        self.assertEqual(self.calls()[0]["words"][2:], ["--model", "glm-5-3-max"])
        self.assertEqual(self.answers(), ["yes"])

    def test_a_review_with_its_plan(self) -> None:
        self.tell("updates", [says("OVERSEER_REVIEW: APPROVED")])
        result = self.turn(kind=DevinPlanAdapter)
        self.assertEqual((result.status, result.provider), ("DONE", "devin_plan"), result.reason)
        self.assertEqual(self.calls()[0]["words"][2:], ["--model", "claude-sonnet-5-6-high", "--agent-type", "review"])

    def test_who_only_reads_may_run_commands_and_not_edit(self) -> None:
        self.tell("updates", [question("execute"), question("edit"), question("delete"), says("Done")])
        self.turn()
        self.assertEqual(self.answers(), ["yes", "no", "no"])

    def test_the_steps_are_in_the_log(self) -> None:
        self.tell("updates", [says("I look around."), *tool("t1", "read", {"file_path": "src/app.py"}), *tool("t2", "execute", {"command": "make test"}, rawOutput={"exitCode": 2}), says("Done", "m2")])
        self.turn()
        log = TurnLog(pathlib.Path(f"{self.out}.log"), "devin")
        log.refresh()
        self.assertEqual([entry["label"] for entry in log.entries], ["I look around.", "Reading app.py", "Running test suite"])
        self.assertEqual([entry.get("ok") for entry in log.entries], [None, True, False])

    def test_what_it_thinks_is_in_the_log_and_not_in_its_answer(self) -> None:
        self.tell("updates", [says("Done"), {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "\n\nIs the test\nreal?"}}])
        self.turn()
        self.assertIn("◦ Is the test real?\n", pathlib.Path(f"{self.out}.log").read_text(encoding="utf-8"))
        self.assertEqual(self.out.read_text(encoding="utf-8"), "Done")

    def test_a_model_that_does_not_answer_is_asked_again(self) -> None:
        self.tell("silent", 1)
        self.tell("updates", [says("Done")])
        with mock.patch("overseer.providers.SILENT_SECONDS", 0.8):
            result = self.turn()
        self.assertEqual((result.status, self.out.read_text(encoding="utf-8")), ("DONE", "Done"))
        self.assertEqual([call["words"][0] for call in self.calls() if "words" in call], ["acp", "acp"])
        self.assertIn("asking again (2 of 3)", pathlib.Path(f"{self.out}.log").read_text(encoding="utf-8"))

    def test_one_that_ends_its_turn_without_an_answer_goes_on(self) -> None:
        self.tell("breaks", 1)
        self.tell("updates", [says("Done")])
        self.assertEqual((self.turn().status, self.out.read_text(encoding="utf-8")), ("DONE", "Done"))
        self.assertEqual(["Go on where you were" in call["given"]["prompt"][0]["text"] for call in self.calls() if call.get("asked") == "session/prompt"], [False, True])
        self.tell("breaks", 2)
        result = self.turn()
        self.assertEqual((result.status, result.reason), ("CRASH", "The model ended its turn without a response. Send a message to continue."))

    def test_the_last_time_it_may_take_as_long_as_the_turn(self) -> None:
        self.tell("silent", 9)
        with mock.patch("overseer.providers.SILENT_SECONDS", 0.5):
            result = self.turn(timeout=3)
        self.assertEqual(result.status, "TIMEOUT")
        self.assertEqual(sum("words" in call for call in self.calls()), 3)

    def test_what_another_session_says_is_not_its_answer(self) -> None:
        self.tell("updates", [says("Mine"), {**says("Of a helper", "m9"), "session": "other"}])
        self.turn()
        self.assertEqual(self.out.read_text(encoding="utf-8"), "Mine")

    def test_why_it_stopped(self) -> None:
        used_up = {"error": {"code": -32011, "message": "Quota exhausted.", "data": {"cognition.ai/errorKind": "resource_exhausted", "cognition.ai/retryable": True}}}
        for name, ends, status in (
            ("ends", used_up, "RATE_LIMIT"),
            ("ends", {"result": {"stopReason": "end_turn", "_meta": {"cognition.ai/outcome": "free_model_limit"}}}, "RATE_LIMIT"),
            ("session", {"error": {"code": -32000, "message": "Authentication required", "data": {"kind": "auth_required"}}}, "AUTH_ERROR"),
            ("ends", {"result": {"stopReason": "refusal"}}, "CRASH"),
        ):
            with self.subTest(ends=ends):
                for old in ("ends", "session"):
                    (self.says / old).unlink(missing_ok=True)
                self.tell(name, ends)
                result = self.turn()
                self.assertEqual(result.status, status, result.reason)


class TestItsQuota(Here):
    def test_a_free_model_has_no_limit(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        quota = self.quota()
        self.assertEqual((quota.status, quota.free, quota.untold, quota.five_hour, quota.weekly), ("available", True, False, None, None))

    def test_only_the_free_ones_are_written_down(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        self.assertTrue(self.quota(self.root / "kept").free)
        kept = (self.root / "kept" / "devin_usage_cache.json").read_text(encoding="utf-8")
        self.assertIn("swe-2-1-high", kept)
        self.assertNotIn("claude-opus", kept)
        self.tell("models", "nothing")  # the next question is for later: what is there says it
        self.assertTrue(self.quota(self.root / "kept").free)
        self.assertTrue(self.quota(self.root / "kept", of="devin_plan").untold)  # and it says it for both

    def test_what_takes_from_the_plan_does_not_tell_what_is_left(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        quota = self.quota(of="devin_plan")
        self.assertEqual((quota.status, quota.free, quota.untold), ("available", False, True))
        save_tuning(self.repo, "devin", "implement", {"model": "claude-opus-5-6"})  # no longer in its list, and chosen before
        self.assertTrue(self.quota().untold)

    def test_its_screen_tells_what_the_plan_has_left(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        self.tell("screen", SCREEN)
        (self.home / ".config" / "devin").mkdir(parents=True)
        (self.home / ".config" / "devin" / "config.json").write_text('{"devin": {"org_id": "org-1"}, "hooks": {"Stop": []}, "theme_mode": "dark"}', encoding="utf-8")
        quota = self.quota(self.root / "kept", of="devin_plan")
        self.assertEqual({name: used for name, (used, _) in quota.windows().items()}, {"five_hour": 75.0, "weekly": 89.0})
        self.assertTrue(0 <= quota.five_hour.resets_at - NOW - (16 * 3600 + 43 * 60) < 60)
        self.assertEqual((quota.status, quota.untold, quota.free, quota.reason, window_tag(quota.five_hour, "5h")), ("available", False, False, "available", "1d"))
        opened = next(call for call in self.calls() if "screen" in call)
        self.assertEqual((opened["there"], opened["screen"]["devin"], "hooks" in opened["screen"]), ([], {"org_id": "org-1"}, False))
        self.assertFalse(pathlib.Path(opened["sessions"]).parent.exists())
        self.assertEqual([call["typed"] for call in self.calls() if "typed" in call], ["/usage\r"])
        (self.says / "screen").unlink()  # the next question is for later
        self.assertEqual(self.quota(self.root / "kept", of="devin_plan").windows(), quota.windows())

    def test_a_plan_at_the_limit_of_its_week_rests_until_the_next_one(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        self.tell("screen", SCREEN.replace("89%", "90%"))
        quota = self.quota(of="devin_plan")
        self.assertEqual((quota.status, quota.eligible, quota.back_at(NOW)), ("limit_reached", False, quota.weekly.resets_at))
        self.assertTrue(self.quota().eligible)  # the free models go on

    def test_only_a_command_that_is_in_its_menu_is_sent(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        self.tell("screen", SCREEN)
        self.tell("menu", "Nothing has this name")
        with mock.patch("overseer.quotas.ASK_TIMEOUT_SECONDS", 2):
            self.assertTrue(self.quota(self.root / "kept", of="devin_plan").untold)
        self.assertEqual([call for call in self.calls() if "typed" in call], [])
        opened = sum("screen" in call for call in self.calls())
        self.assertTrue(self.quota(self.root / "kept", of="devin_plan", at=NOW + 300).untold)  # one that took so long is not opened again at once
        self.assertEqual((opened, sum("screen" in call for call in self.calls())), (1, 1))

    def test_when_a_window_ends(self) -> None:
        def ends(shown: str, at: str = "2026-12-28T15:16:24") -> Dict[str, str]:
            read = datetime.datetime.fromisoformat(f"{at}+00:00").timestamp()
            return {name: datetime.datetime.fromtimestamp(window["ends"], datetime.timezone.utc).strftime("%d %H:%M:%S") for name, window in json.loads(devin_windows(shown, read)).items()}

        both = "Daily  \u25a0\u25a0  85% used \u00b7 resets in 16h 43m\nWeekly  \u25a0  89% used \u00b7 resets in 5d 16h"
        self.assertEqual(ends(both), {"Daily": "29 08:00:00", "Weekly": "03 08:00:00"})
        self.assertEqual(ends(both.replace("43m", "1m"), "2026-12-28T15:58:59"), {"Daily": "29 08:00:00", "Weekly": "03 08:00:00"})  # the same ones, 42 minutes later
        self.assertEqual(ends("Weekly  0% used \u00b7 resets in 7d"), {"Weekly": "04 16:00:00"})
        self.assertEqual(ends("Weekly  100% used \u00b7 resets in 12m"), {"Weekly": "28 15:29:00"})
        self.assertRaises(ValueError, devin_windows, "No usage yet in this session.", NOW)

    def test_a_plan_that_is_used_up_leaves_the_free_models(self) -> None:
        self.tell("models", models(swe_2_1="Free"))
        used_up = {"devin_plan": NOW + 3600}
        rests = self.quota(of="devin_plan", cooldowns=used_up)
        self.assertEqual((rests.status, rests.eligible, rests.back_at(NOW)), ("cooldown", False, NOW + 3600))
        self.assertTrue(self.quota(cooldowns=used_up).eligible)

    def test_a_plan_that_does_not_tell_what_is_left_is_used(self) -> None:
        week = WindowQuota(used_pct=20, resets_at=NOW + 86400)
        self.tell("models", models(swe_2_1="Free"))
        quotas = {"codex": ProviderQuota("codex", "available", week, week), "devin_plan": self.quota(of="devin_plan")}
        got = []
        for n in range(6):
            route = select_provider("review", quotas, implementer_provider="claude", now=NOW)
            got.append(route.provider)
            quotas[route.provider].lately.setdefault("review", []).append(NOW - 60 + n)
        self.assertEqual((got.count("codex"), got.count("devin_plan")), (3, 3))
        self.assertEqual(why(select_provider("review", {"devin_plan": quotas["devin_plan"]}, now=NOW).reason), "its plan has room, as far as it tells")

    def there(self, **providers: Dict[str, Any]) -> Dict[str, bool]:
        (self.repo / "overseer.json").write_text(json.dumps({"providers": providers}), encoding="utf-8")
        report = run_preflight(load_config(self.repo), base_env=self.env, home_dir=self.home)
        return {name: report.provider_ok(name) for name in report.provider_env if name.startswith("devin")}

    def test_it_is_not_there_for_who_does_not_have_it(self) -> None:
        self.assertEqual(self.there(), {"devin": True, "devin_plan": True})
        self.binary.unlink()
        self.assertEqual(self.there(), {})

    def test_its_plan_can_be_left_out_and_the_rest_not_without_it(self) -> None:
        self.assertEqual(self.there(devin_plan={"enabled": False}), {"devin": True})
        self.assertEqual(self.there(devin={"enabled": False}), {})
        self.assertEqual(self.there(devin={"extra_env": {"HOME": str(self.root)}}), {"devin": True, "devin_plan": True})
        self.assertEqual(load_config(self.repo).providers["devin_plan"].extra_env, {"HOME": str(self.root)})

    def test_what_the_free_one_wrote_goes_to_the_plan(self) -> None:
        quotas = {"devin": ProviderQuota("devin", "available", free=True), "devin_plan": ProviderQuota("devin_plan", "available", untold=True)}
        for role, got in (("implement", "devin"), ("review", "devin_plan")):
            self.assertEqual(select_provider(role, load_team(self.repo).quotas_for(role, quotas), exclude=() if role == "implement" else ("devin",), now=NOW).provider, got)

    def test_a_free_one_shares_the_reviews_and_does_not_get_all_of_them(self) -> None:
        week = WindowQuota(used_pct=20, resets_at=NOW + 86400)
        quotas = {
            "codex": ProviderQuota("codex", "available", week, week),
            "devin": ProviderQuota("devin", "available", reason="its model is free", free=True),
        }
        got = []
        for n in range(6):
            route = select_provider("review", quotas, implementer_provider="claude", now=NOW)
            got.append(route.provider)
            quotas[route.provider].lately.setdefault("review", []).append(NOW - 60 + n)
        self.assertEqual((got.count("codex"), got.count("devin")), (3, 3))
        alone = select_provider("review", {"devin": quotas["devin"]}, now=NOW)
        self.assertEqual(why(alone.reason), "its model is free")

    def test_a_free_one_works_when_nobody_else_has_quota(self) -> None:
        full = WindowQuota(used_pct=100, resets_at=NOW + 3600)
        quotas = {"codex": ProviderQuota("codex", "limit_reached", full, full), "devin": ProviderQuota("devin", "available", free=True)}
        self.assertEqual(select_provider("review", quotas, implementer_provider="claude", now=NOW).provider, "devin")

    def test_the_free_one_builds_and_the_plan_reviews_until_the_user_says_otherwise(self) -> None:
        self.assertEqual([load_team(self.repo).takes(name, job) for name in ("devin", "devin_plan") for job in ("build", "review")], [True, False, False, True])

    def test_both_have_one_login(self) -> None:
        envs = {"devin": self.env, "devin_plan": self.env, "antigravity": self.env}
        login_answered("devin_plan", str(self.home), False, now=NOW)
        self.assertEqual(lost_logins(self.config, envs), {"devin": NOW, "devin_plan": NOW})
        login_answered("devin", str(self.home), True)
        self.assertEqual(lost_logins(self.config, envs), {})
        self.assertIn("devin auth login", login_command("devin_plan", self.config, str(self.home), home_dir=self.home))


class TestWhatItHas(Here):
    def test_its_models(self) -> None:
        self.tell("models", models(swe_2_1="Free", claude_opus_5_6="High cost"))
        self.assertEqual([(m["id"], m["label"]) for m in models_of("devin", self.config, self.env)], [("swe-2-1", "SWE-2.1")])
        self.assertEqual([(m["id"], m["label"]) for m in models_of("devin_plan", self.config, self.env)], [("claude-opus-5-6", "Claude Opus 5.6, $$$")])
        self.assertEqual(plain_model("swe-2-1"), "SWE-2.1")

    def test_what_it_makes_out_of_other_models_is_not_in_the_list(self) -> None:
        def family(uid: str, label: str, *names: str) -> dict:  # type: ignore[type-arg]
            return {"family_label": label, "family_uid": uid, "variants": [{"model_uid": name, "cost_tier": "High cost"} for name in names]}

        told = [family("claude-opus-4.8", "Claude Opus 4.8", "claude-opus-4-8-low", "claude-opus-4-8-fast-low"), family("fusion", "Fusion", "fusion-claude-opus-4-8-sidekick-swe-2-high")]
        self.tell("models", json.dumps({"families": told}))
        self.assertEqual([(m["id"], m["label"], m["efforts"]) for m in models_of("devin_plan", self.config, self.env)], [("claude-opus-4-8", "Claude Opus 4.8, $$$", ["low"])])
        self.assertEqual([get_specialist("review").describe_for(name) for name in ("devin", "devin_plan")], ["SWE-2.1/high", "Claude Sonnet 5.6/high"])

    def test_it_reads_what_the_user_wrote_for_claude_code_until_its_settings_say_no(self) -> None:
        own = self.home / ".config" / "devin"
        for path in (own / "AGENTS.md", self.repo / "AGENTS.md", self.repo / "CLAUDE.md", self.home / ".claude" / "CLAUDE.md", self.repo / ".devin" / "rules" / "style.md"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Be brief", encoding="utf-8")
        self.assertEqual([t.title for t in instructions_of("devin", self.config, self.env)], ["AGENTS.md", "AGENTS.md", "style.md", "CLAUDE.md", "CLAUDE.md"])
        (own / "config.json").write_text('{"read_config_from": {"claude": false}}', encoding="utf-8")
        self.assertEqual([t.title for t in instructions_of("devin", self.config, self.env)], ["AGENTS.md", "AGENTS.md", "style.md"])

    def test_its_skills(self) -> None:
        for place in (self.repo / ".devin", self.repo / ".agents", self.home / ".config" / "devin", self.home / ".agents"):
            skill = place / "skills" / place.name.strip(".")
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: x\ndescription: y\n---\n", encoding="utf-8")
        for name in ("devin", "devin_plan"):
            self.assertEqual([t.group for t in skills_of(name, self.config, self.env)], ["This project", "This project", "Yours", "Shared by your agents"])


class TestItsServices(Here):
    def cli(self) -> connections.Cli:
        return connections.Cli("devin", str(self.binary), self.env, str(self.repo))

    def test_both_have_the_same_ones(self) -> None:
        self.assertEqual(connections.cli_of("devin_plan", self.config, self.env), connections.cli_of("devin", self.config, self.env))

    def test_what_there_is(self) -> None:
        self.tell("services", [
            {"name": "docs", "enabled": True, "url": "https://docs.example.com/mcp", "command": None, "args": [], "source": "~/.config/devin/mcp_config.json"},
            {"name": "files", "enabled": False, "url": None, "command": "npx", "args": ["files", "/work"], "source": ".devin/mcp_config.json"},
        ])
        self.assertEqual([(s.name, s.where, s.state, s.fixed) for s in services(self.cli())], [("docs", "https://docs.example.com/mcp", "there", False), ("files", "npx files /work", "off", True)])

    def test_one_more_and_one_less(self) -> None:
        self.tell("services", [])
        connect(self.cli(), Wanted("docs", url="https://docs.example.com/mcp", keys=(("Authorization", "Bearer x"),)))
        connect(self.cli(), Wanted("files", command=("npx", "files"), keys=(("KEY", "1"),)))
        disconnect(self.cli(), "docs")
        self.assertEqual([c["words"] for c in self.calls() if c.get("words", [""])[0] == "mcp" and c["words"][1] != "list"], [
            ["mcp", "add", "-s", "user", "-H", "Authorization: Bearer x", "docs", "https://docs.example.com/mcp"],
            ["mcp", "add", "-s", "user", "-e", "KEY=1", "files", "--", "npx", "files"],
            ["mcp", "remove", "-s", "user", "docs"],
        ])

    def test_one_that_is_there_is_not_written_over(self) -> None:
        self.tell("services", [{"name": "docs", "enabled": True, "url": "https://a.example/mcp", "source": "~/.config/devin/mcp_config.json"}])
        with self.assertRaises(connections.NotConnected):
            connect(self.cli(), Wanted("docs", url="https://b.example/mcp"))


if __name__ == "__main__":
    unittest.main()
