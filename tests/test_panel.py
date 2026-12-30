"""The panel: who may use it, what it shows, and that what the user asks there reaches the agents."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import pathlib
import re
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ElementTree
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from overseer import accounts, live, orchestrator, panel, story_loop, tell, ui
from overseer.config import OverseerConfig
from overseer.decisions import DecisionStore, _question_digest
from overseer.elsewhere import this_computer
from overseer.alerts import asks
from overseer.media import Gallery
from overseer.messages import Messages
from overseer.organize import Conversation, answer_all
from overseer.quotas import ProviderQuota
from overseer.stories import Plan, StoryBook
from overseer.team import TEAM_NAME, Team, load_team
from overseer.words import runs_on
from overseer.about import instructions_of, models_of, skills_of

from .helpers import Harness, ScriptedClis, git, implement_then_approve, next_author_date, reply, reply_implemented, result, run_repl, system_path, wait_for
from .test_elsewhere import fake_ssh

JSON = "application/json"


class PanelCase(unittest.TestCase):
    """A panel over one repository. The state of the user goes to the temporary directory too, and no real agent is in
    the PATH: a message that nobody hears starts one."""

    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state"), "HOME": str(self.root / "home"), "PATH": system_path()})
        env.start()
        self.addCleanup(env.stop)

    def in_this_process(self) -> None:
        """The Overseer of these tests runs in the process of the panel, whose own lock counts as a leftover."""
        real = panel.owner_is_running
        patched = mock.patch.object(panel, "owner_is_running", lambda owner: owner.get("pid") == os.getpid() or real(owner))
        patched.start()
        self.addCleanup(patched.stop)

    def open_panel(self, repo: pathlib.Path) -> None:
        self.repo, self.id = repo, live.project_id(repo)
        server, url = panel.open_server([repo], port=0)
        self.port, self.token = server.server_port, url.split("#token=")[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def ask(self, path: str, body: Optional[Dict[str, Any]] = None, *, raw: bytes = b"", **headers: str) -> Tuple[int, bytes]:
        sent = {"X-Overseer-Token": self.token, "Content-Type": JSON, **{k.replace("_", "-"): v for k, v in headers.items()}}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            data = raw or (json.dumps(body).encode() if body is not None else None)
            connection.request("GET" if data is None else "POST", path, data, sent)
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()

    def get(self, name: str, **query: str) -> Dict[str, Any]:
        text = "&".join(f"{k}={v}" for k, v in {"project": self.id, **query}.items())
        code, body = self.ask(f"/api/{name}?{text}")
        self.assertEqual(code, 200, body)
        return json.loads(body)

    def post(self, name: str, **body: Any) -> Tuple[int, Dict[str, Any]]:
        code, reply = self.ask(f"/api/{name}", {"project": self.id, **body})
        return code, json.loads(reply)


class TestWhoMayUseIt(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_panel(Harness(self.root, implement_then_approve).repo)

    def test_only_the_page_with_the_token(self) -> None:
        self.assertEqual(self.ask("/api/projects")[0], 200)
        for name, headers in (("no token", {"X_Overseer_Token": ""}), ("another token", {"X_Overseer_Token": "é"}), ("another name", {"Host": f"evil.test:{self.port}"}), ("another site", {"Origin": "https://evil.test"})):
            with self.subTest(name):
                headers = {k: v.encode("utf-8").decode("latin-1") for k, v in headers.items()}
                self.assertEqual(self.ask("/api/projects", **headers)[0], 403)
                self.assertEqual(self.ask("/api/control", {"project": self.id, "action": "stop"}, **headers)[0], 403)
        self.assertEqual(self.ask("/api/control", raw=b"action=stop", Content_Type="application/x-www-form-urlencoded")[0], 403)
        self.assertEqual(self.ask("/api/control", raw=b"[1]")[0], 400)

    def test_a_browser_keeps_its_key_and_the_disk_does_not_have_it(self) -> None:
        path = self.root / "state" / "overseer" / "panel.json"
        first = self.token
        self.assertNotIn(first, path.read_text(encoding="utf-8"))
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.open_panel(self.repo)  # another day, another panel
        self.assertNotEqual(self.token, first)
        for key, code in ((first, 200), (self.token, 200), (live.read_json(path)["keys"][0], 403), ("", 403)):
            with self.subTest(code=code):
                self.assertEqual(self.ask("/api/projects", X_Overseer_Token=key)[0], code)
        for text in ("{", "[]", '{"keys": 3}', '{"keys": [1, "é"]}'):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.assertEqual([self.ask("/api/projects", X_Overseer_Token=key)[0] for key in (first, self.token)], [403, 200])

    def test_a_key_in_use_outlives_the_ones_that_were_only_printed(self) -> None:
        printed = panel._Keys().new()
        self.assertEqual(self.ask("/api/projects")[0], 200)  # an app on a phone, which has no address bar for another link
        for _ in range(panel.KEYS_KEPT):
            panel._Keys().new()
        another_day = panel._Keys()
        self.assertEqual([another_day.opens(key) for key in (self.token, printed)], [True, False])
        kept = live.read_json(self.root / "state" / "overseer" / "panel.json") or {}
        self.assertEqual([len(kept[name]) for name in ("keys", "browsers")], [panel.KEYS_KEPT, 1])

    def test_another_name_only_when_the_user_gave_it(self) -> None:
        name = "mac.tail.ts.net:4820"
        ways = ({"Host": name}, {"Host": name, "Origin": f"http://{name}"}, {"Host": name, "Origin": "https://evil.test"}, {"Host": name, "X_Overseer_Token": ""}, {"Host": "evil.test"})
        self.assertEqual({self.ask("/api/projects", **headers)[0] for headers in ways}, {403})
        server, url = panel.open_server([self.repo], port=0, also_at="Mac.tail.ts.net:4820")
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, self.token = server.server_port, url.split("#token=")[1]
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertEqual([self.ask("/api/projects", **headers)[0] for headers in ways], [200, 200, 403, 403, 403])
        self.assertEqual(panel._address(0, "k", at=name), f"http://{name}/#token=k")

    def test_the_other_name_may_come_with_https(self) -> None:
        server, url = panel.open_server([self.repo], port=0, also_at="https://mac.tail.ts.net:4820/")
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, self.token = server.server_port, url.split("#token=")[1]
        self.assertEqual(self.ask("/api/projects", Host="mac.tail.ts.net:4820", Origin="https://mac.tail.ts.net:4820")[0], 200)
        self.assertEqual(panel._address(0, "k", at="https://mac.tail.ts.net:4820"), "https://mac.tail.ts.net:4820/#token=k")

    def test_a_second_panel_opens_the_first(self) -> None:
        keys = panel._Keys()
        keys.tell_port(self.port)
        self.assertEqual(keys.open_port(), 0)  # a file of this very process is a leftover
        self.in_this_process()
        said = io.StringIO()
        with mock.patch.object(panel, "open_server", side_effect=AssertionError("a second server")), contextlib.redirect_stdout(said):
            self.assertEqual(panel.run([self.repo], open_page=False), 0)
        url = said.getvalue().split()[2]
        self.assertTrue(url.startswith(f"http://127.0.0.1:{self.port}/#token=") and url.endswith(f"&project={self.id}"), url)
        self.assertEqual(self.ask("/api/projects", X_Overseer_Token=url.split("#token=")[1].split("&")[0])[0], 200)

    def test_it_finds_the_other_repositories(self) -> None:
        for name in ("beta", "alpha", ".hidden", "no-repo"):
            (self.repo.parent / name / ("x" if name == "no-repo" else ".git")).mkdir(parents=True)
        usual = pathlib.Path(os.environ["HOME"]) / "Projects" / "game"
        (usual / ".git").mkdir(parents=True)
        (usual / ".overseer").mkdir()
        found = self.get("found")["found"]
        self.assertEqual([(r["name"], r["used"]) for r in found], [("game", True), ("alpha", False), ("beta", False)])
        code, made = self.post("projects/add", path=found[1]["path"])
        self.assertEqual((code, made["id"] in [p["id"] for p in self.get("projects")["projects"]]), (200, True))
        self.assertNotIn("alpha", [r["name"] for r in self.get("found")["found"]])

    def test_the_page_knows_which_version_it_is(self) -> None:
        with mock.patch.object(panel, "__version__", "9.8.7"):
            self.open_panel(self.repo)
            script = self.ask("/panel.js", X_Overseer_Token="")[1].decode()
        self.assertIn("const VERSION = '9.8.7';", script)
        self.assertNotIn("@VERSION@", script)

    def test_the_page_needs_no_token_and_tells_nothing(self) -> None:
        code, page = self.ask("/", X_Overseer_Token="")
        self.assertEqual(code, 200)
        self.assertNotIn(self.token.encode(), page)
        self.assertNotIn(self.repo.name.encode() + b"/", page)
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)) as connection:  # not every Python knows this kind
            connection.request("GET", "/art/pro/claude-on.webp")
            reply = connection.getresponse()
            self.assertEqual((reply.headers["Content-Type"], reply.read(4)), ("image/webp", b"RIFF"))
        for path in ("/../panel.py", "/art/../../panel.py", "/%2e%2e/panel.py", "/nothing.js"):
            self.assertNotEqual(self.ask(path, X_Overseer_Token="")[0], 200, path)

    def test_only_files_that_it_shows(self) -> None:
        secret = self.root / "secret.png"
        secret.write_bytes(b"x")
        for path in (str(secret), "/etc/hosts", "../secret.png"):
            for name in ("file", "text"):
                self.assertEqual(self.ask(f"/api/{name}?project={self.id}&path={path}")[0], 404, path)
        self.assertEqual(self.ask("/api/overview?project=nothing")[0], 404)

    def test_a_project_is_the_top_of_a_repository(self) -> None:
        for path in ("", "repo", str(self.root / "nothing"), str(self.root)):
            self.assertEqual(self.post("projects/add", path=path)[0], 400, path)
        self.assertEqual(self.post("projects/add", path=str(self.repo)), (200, {"id": self.id}))
        self.assertEqual([p["id"] for p in self.get("projects")["projects"]], [self.id])


class TestItsFiles(unittest.TestCase):
    def test_what_was_answered_leaves_the_list_at_once(self) -> None:
        script = (panel.WEB_DIR / "panel.js").read_text(encoding="utf-8")
        self.assertIn("const all = needsOf(o),", script)
        self.assertIn("paint(parts.asks, [o.id, all, ", script)
        self.assertIn("data.overview = withoutSettled(overview, since);", script)  # what was read before the answer still has the question

    def test_a_column_that_closes_is_measured_from_its_first_card(self) -> None:
        script = (panel.WEB_DIR / "panel.js").read_text(encoding="utf-8")
        fit = script[script.index("function fitLanes()"):]
        self.assertLess(fit.index("box.scrollTop = 0;"), fit.index("const fit = "))

    def test_everything_that_the_page_names_is_there(self) -> None:
        web = panel.WEB_DIR
        script = (web / "panel.js").read_text(encoding="utf-8")
        pictures = {p.stem: ElementTree.parse(p).getroot() for p in (web / "art").glob("*.svg")}
        names = re.search(r"const names = \[([^\]]+)\]", script)
        self.assertEqual(set(re.findall(r"'(\w+)'", names.group(1) if names else "")) | {"chevron"}, set(pictures))
        for sheet in ("panel.css", "pro.css"):
            for picture in re.findall(r"url\(/art/([^)]+)\)", (web / sheet).read_text(encoding="utf-8")):
                self.assertTrue((web / "art" / picture).is_file(), f"{sheet} names {picture}")
        ids = {e.get("id") for e in pictures["gear"].iter()} | {e.get("id") for e in pictures["icons"].iter()}
        borrowed = dict(re.findall(r"replace\(/(\w+)\$/, '(\w+)'\)", script))  # a role without a drawing of its own
        for role in panel.SPECIALISTS:
            wears = borrowed.get(role, role)
            self.assertLessEqual({f"hat-{wears}", f"tool-{wears}"}, ids)
            self.assertIn(f"  {role}: '", script.replace(", ", "\n  "))
            self.assertRegex(script.split("const JOBS = {")[1].split("}")[0], rf"\b{role}: 'i-")
        self.assertLessEqual(set(re.findall(r"'(i-[a-z0-9]+)'", script)), ids)

    def test_the_pro_look_has_a_picture_of_each_agent_in_each_light(self) -> None:
        script, shots = (panel.WEB_DIR / "panel.js").read_text(encoding="utf-8"), {p.stem for p in (panel.WEB_DIR / "art/pro").glob("*")}
        lights = set(re.findall(r": '(\w+)'", script.split("const LIGHTS = {")[1].split("}")[0])) | {"on", "on-1", "on-2"}
        agents = re.findall(r"(\w+): '", script.split("const AGENTS = {")[1].split("}")[0]) + ["other"]
        drawn = {runs_on(agent) for agent in agents}  # two agents of one CLI have one character, in two colors
        self.assertEqual(shots, {f"{agent}-{light}" for agent in drawn for light in lights} - {"codex-on-2"})  # its cursor is there or not
        source = (pathlib.Path(__file__).parents[1] / "design" / "characters.html").read_text(encoding="utf-8")
        for light in lights:
            self.assertRegex(source.split("const STATES = {")[1].split("}")[0], rf"'?{light}'?: \[")

    def test_both_looks_have_the_same_words_to_fill_in(self) -> None:
        script = (panel.WEB_DIR / "panel.js").read_text(encoding="utf-8")
        looks = dict(re.findall(r"^  (\w+): \{ (.*) \},$", script.split("const GONE = {")[1].split("\n};")[0], re.M))
        names = set(re.findall(r"^  (\w+): \{ name:", script.split("const LOOKS = {")[1].split("\n};")[0], re.M))
        self.assertEqual(set(looks), names)
        self.assertEqual(len({tuple(re.findall(r"(?:^|, )(\w+): (?=['(])", words)) for words in looks.values()}), 1)

    def test_no_script_or_style_that_the_policy_refuses(self) -> None:
        page = (panel.WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)|<style|\sstyle=|\son\w+=|https?://", page))
        self.assertIsNone(re.search(r"\binnerHTML|insertAdjacentHTML|\beval\(|document\.write", (panel.WEB_DIR / "panel.js").read_text(encoding="utf-8")))

    def test_it_can_be_installed_as_an_app(self) -> None:
        files, page = panel._web_files(), (panel.WEB_DIR / "index.html").read_text(encoding="utf-8")
        app = json.loads((panel.WEB_DIR / "app.webmanifest").read_text(encoding="utf-8"))
        self.assertIn('<link rel="manifest" href="/app.webmanifest">', page)
        self.assertEqual((app["start_url"], app["scope"], app["display"]), ("/", "/", "standalone"))
        self.assertEqual({(i["sizes"], i.get("purpose", "any")) for i in app["icons"]}, {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")})
        for picture in app["icons"]:
            head = files[picture["src"]].read_bytes()[:24]
            self.assertEqual((head[:8], "x".join(str(int.from_bytes(head[at:at + 4], "big")) for at in (16, 20))), (b"\x89PNG\r\n\x1a\n", picture["sizes"]))

    def test_the_worker_keeps_the_page_and_nothing_of_a_project(self) -> None:
        worker = (panel.WEB_DIR / "worker.js").read_text(encoding="utf-8")
        kept = set(re.findall(r"'(/[^']*)'", worker.split("const PAGE = [")[1].split("]")[0]))
        art = panel.WEB_DIR / "art"
        self.assertEqual(kept, {"/", "/panel.css", "/pro.css", "/panel.js", *(f"/art/{p.name}" for p in art.glob("*.svg")), *(f"/art/pro/{p.name}" for p in (art / "pro").glob("*"))})
        self.assertIn("!PAGE.includes(pathname)) return;", worker)

    def test_each_kind_of_event_has_its_sign(self) -> None:
        script = (panel.WEB_DIR / "panel.js").read_text(encoding="utf-8")
        signs = dict(re.findall(r"(\w+): '([\w-]+)'", script.split("const SIGNS = {")[1].split("}")[0]))
        said = "".join(pathlib.Path(m.__file__).read_text(encoding="utf-8") for m in (orchestrator, story_loop, ui))
        self.assertEqual(set(signs), set(re.findall(r'\babout="(\w+)"', said)))
        drawn = (panel.WEB_DIR / "art" / "icons.svg").read_text(encoding="utf-8")
        for sign in signs.values():
            self.assertIn(f'id="{sign}"', drawn)


class TestWhileItRuns(PanelCase):
    """The loop runs in a thread, and stops in the turn of the implementer until the test lets it go on."""

    def start(self, **config: Any) -> Harness:
        self.in_this_process()
        self.reached, self.go_on = threading.Event(), threading.Event()
        self.addCleanup(self.go_on.set)

        def behaviour(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> Any:
            if role == "implement" and not self.reached.is_set():
                (h.repo / "lamp.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
                out.with_name(f"{out.name}.log").write_text("codex\nI will draw it.\nexec\n/bin/zsh -lc 'draw lamp.svg' in /r\n", encoding="utf-8")
                self.reached.set()
                self.go_on.wait(20)
            return implement_then_approve(h, provider, role, prompt, out) if role != "explore" else reply_implemented(h, provider, role, out, name="seen.txt")

        h = Harness(self.root, behaviour, **config)
        self.open_panel(h.repo)
        self.loop = threading.Thread(target=h.run, kwargs={"max_steps": 2}, daemon=True)
        self.loop.start()
        self.addCleanup(self.loop.join, 20)
        self.addCleanup(self.go_on.set)
        self.assertTrue(self.reached.wait(20))
        return h

    def finish(self) -> None:
        self.go_on.set()
        self.loop.join(30)
        self.assertFalse(self.loop.is_alive())

    def test_the_repository_opens_from_the_overview(self) -> None:
        repo = Harness(self.root, implement_then_approve).repo
        git(repo, "remote", "remove", "origin", check=False)
        self.open_panel(repo)
        self.assertIsNone(self.get("overview")["home"])
        project = panel.Project(repo)
        self.addCleanup(project.close)
        git(repo, "remote", "add", "origin", "https://ada:secret@gitlab.com/group/bay.git")
        self.assertEqual(project.home(), {"name": "GitLab", "url": "https://gitlab.com/group/bay"})

    def test_it_shows_who_works_and_on_what(self) -> None:
        self.start()
        seen = self.get("overview")
        self.assertEqual((seen["running"], seen["live"]["phase"], seen["live"]["provider"], seen["live"]["step"], seen["live"]["goal"]), (True, "turn", "codex", 1, "Build feature"))
        self.assertEqual({a["name"]: a["state"] for a in seen["agents"]}["codex"], "working")
        self.assertEqual([(work["provider"], work["now"]["headline"]) for work in seen["works"]], [("codex", "Codex is building the next piece (step 1).")])
        turn = self.get("turn", agent="codex")
        self.assertTrue(turn["turn"]["running"])
        self.assertEqual((turn["story"]["said"], turn["story"]["now"]["command"]), ("I will draw it.", "draw lamp.svg"))
        self.assertEqual([(a["name"], a["made"]) for a in turn["assets"]], [("lamp.svg", True)])
        code, body = self.ask(f"/api/file?project={self.id}&path={turn['assets'][0]['path']}")
        self.assertEqual((code, body[:4]), (200, b"<svg"))
        self.finish()
        self.assertFalse(self.get("overview")["running"])
        ended = self.get("turn", agent="codex", log=turn["turn"]["log"])
        self.assertEqual((ended["turn"]["running"], ended["turn"]["role"], ended["turn"]["step"]), (False, "implement", 1))
        self.assertIn("was", ended["story"]["headline"])
        self.assertNotIn("running", ended["chapters"][-1]["steps"][-1])
        self.assertNotIn("OVERSEER_", ended["closing"])

    def test_a_message_reaches_the_agent_and_the_role_that_the_user_chose(self) -> None:
        h = self.start()
        self.assertEqual(self.post("send", agent="antigravity", role="explore", text=f"Where are the lamps? {'Look well. ' * 200}", mode="next"), (200, {"result": "queued"}))
        waits = self.get("overview")["messages"][0]
        self.assertEqual((waits["to"], waits["text"], waits["state"]), ("antigravity", f"Where are the lamps? {'Look well. ' * 200}".strip(), "waits"))
        self.finish()
        self.assertIn("Where are the lamps?", next(text for name, role, text in h.prompts if (name, role) == ("antigravity", "explore")))
        done = self.get("overview")["messages"][0]
        self.assertEqual((done["state"], [t["provider"] for t in done["turns"]]), ("answered", ["antigravity"]))

    def test_who_is_back_ends_the_wait_of_agents_that_build_next_to_each_other(self) -> None:
        repo = Harness(self.root, implement_then_approve).repo
        project = panel.Project(repo)
        self.addCleanup(project.close)
        for run, works, looks in (
            ("waiting", [], True), ("turn", [], False), ("agents", ["turn", "ci"], False), ("agents", ["waiting", "turn"], True), ("agents", ["waiting", "waiting"], True),
        ):
            with self.subTest(run=run, works=works), mock.patch.object(project, "live", lambda run=run: {"phase": run}), \
                    mock.patch.object(panel, "told_by", lambda _root, _live, works=works: [{"phase": phase} for phase in works]), mock.patch.object(panel, "send_request") as sent:
                project.somebody_is_back()
                self.assertEqual([call.args[1] for call in sent.call_args_list], ["resume"] if looks else [])

    def test_a_message_that_waits_can_be_changed_and_taken_back(self) -> None:
        h = self.start()
        for text in ("Paint the pier red", "Forget the ferry"):
            self.post("send", agent="codex", role="", text=text, mode="next")
        ids = {m["text"]: m["id"] for m in self.get("overview")["messages"]}
        self.assertEqual(self.post("messages", action="edit", id=ids["Paint the pier red"], text="  ")[0], 400)
        self.assertEqual(self.post("messages", action="edit", id=ids["Paint the pier red"], text="Paint the pier blue")[0], 200)
        self.assertEqual(self.post("messages", action="remove", id=ids["Forget the ferry"])[0], 200)
        self.assertEqual(self.post("messages", action="remove", id=ids["Forget the ferry"])[0], 409)
        self.finish()
        told = "".join(text for _name, _role, text in h.prompts)
        self.assertIn("Paint the pier blue", told)
        self.assertNotIn("Paint the pier red", told)
        self.assertNotIn("Forget the ferry", told)
        code, reply = self.post("messages", action="edit", id=ids["Paint the pier red"], text="Green")
        self.assertEqual((code, reply["error"]), (409, "this message was answered already"))

    def test_an_agent_that_is_interrupted_gets_the_message_at_once(self) -> None:
        h = self.start()
        self.assertEqual(self.post("send", agent="codex", role="", text="Use the blue one", mode="now"), (200, {"result": "steered"}))
        self.assertTrue(wait_for(lambda: h.ov._cancel_event.is_set()))
        self.finish()
        self.assertEqual([m["state"] for m in self.get("overview")["messages"]], ["answered"])
        self.assertIn("Use the blue one", h.prompts[-1][2] + h.prompts[1][2])

    def test_what_was_dropped_can_be_sent_again(self) -> None:
        self.start()
        self.post("send", agent="codex", role="", text="Paint the pier", mode="next")
        self.post("control", action="stop")
        self.assertTrue(wait_for(lambda: self.get("overview")["messages"][0]["state"] == "dropped"))
        self.finish()
        one = self.get("overview")["messages"][0]
        self.assertEqual(one["why"], "the run was stopped")
        with mock.patch.object(panel.Project, "send", return_value="started") as sent:
            self.assertEqual(self.post("messages", action="again", id=one["id"]), (200, {"result": "started"}))
        self.assertEqual((sent.call_args.args, self.get("overview")["messages"]), (("codex", "", "Paint the pier", "next"), []))

    def test_pause_waits_for_the_step_and_can_be_taken_back(self) -> None:
        h = self.start()
        for action, told in (("pause", "pause"), ("resume", ""), ("pause", "pause")):
            self.assertEqual(self.post("control", action=action)[0], 200)
            self.assertTrue(wait_for(lambda told=told: live.read_json(h.repo / ".overseer" / live.LIVE_NAME).get("pausing") == told), action)
        self.finish()
        self.assertEqual([role for _name, role in h.calls].count("implement"), 1)

    def test_cross_review_turned_off_while_an_agent_builds(self) -> None:
        h = self.start()
        self.assertTrue(self.get("overview")["team"]["review"])
        self.assertEqual(self.post("team", review=False)[0], 200)
        self.finish()
        self.assertEqual(h.review_calls(), [])
        self.assertIn("Nobody reviews", h.notices())
        self.assertFalse(self.get("overview")["gates"]["review"])

    def test_turned_on_again_before_the_step_ends(self) -> None:
        h = self.start(cross_review=False)
        self.assertEqual(self.post("team", review=True)[0], 200)
        self.finish()
        self.assertTrue(h.review_calls())

    def test_what_is_refused(self) -> None:
        self.start()
        for body in ({"agent": "codex", "text": " "}, {"agent": "codex", "text": "/stop"}, {"agent": "nobody", "text": "hi"}, {"agent": "codex", "role": "boss", "text": "hi"}, {"agent": "codex", "text": "x" * (live.MAX_PROMPT_CHARS + 1)}):
            self.assertEqual(self.post("send", mode="next", **body)[0], 400, str(body)[:60])
        self.assertEqual(self.post("control", action="shutdown")[0], 400)


class TestWithoutALoop(PanelCase):
    def test_an_older_overseer_does_not_hear_and_the_user_is_told(self) -> None:
        self.in_this_process()
        h = Harness(self.root, implement_then_approve)
        self.open_panel(h.repo)
        with h.ov.store.acquire_lock():
            self.assertFalse(self.get("overview")["live"]["talks"])
            for name, body in (("send", {"agent": "codex", "text": "hi", "mode": "next"}), ("control", {"action": "stop"})):
                code, reply = self.post(name, **body)
                self.assertEqual(code, 409)
                self.assertIn("older version", reply["error"])
            # It would write the list of stories without the comments, which it does not know
            StoryBook(h.repo).add("A bell")
            code, reply = self.post("stories", action="comment", id=1, text="Twice")
            self.assertEqual((code, self.get("overview")["live"]["comments"]), (409, False))
            self.assertIn("older than the comments", reply["error"])
            told = {"pid": os.getpid(), "phase": "between", "comments": True}
            (h.repo / ".overseer" / live.LIVE_NAME).write_text(json.dumps(told), encoding="utf-8")
            self.assertEqual(self.post("stories", action="comment", id=1, text="Twice")[0], 200)
        self.assertEqual(live.take_requests(h.repo), [])

    def test_an_answer_can_be_an_alert(self) -> None:
        repo = Harness(self.root, implement_then_approve).repo
        self.open_panel(repo)
        kept = Messages(repo)
        one = kept.add("When does it ring?", to="claude")
        kept.given(one.id, {"provider": "claude", "role": "implement", "log": "a.log"})
        self.assertEqual(self.get("overview")["messages"][0]["state"], "waits")  # no run has it
        kept.answered(one.id, "At\nmidnight.")
        project = panel.Project(repo)
        self.addCleanup(project.close)
        self.assertEqual(project.seen()["replies"], {one.id: ("Claude", "At midnight.")})

    def test_nothing_to_stop(self) -> None:
        self.open_panel(Harness(self.root, implement_then_approve).repo)
        self.assertEqual(self.post("control", action="stop")[0], 409)

    def test_a_decision_is_answered_once_it_was_read(self) -> None:
        h = Harness(self.root, implement_then_approve)
        self.open_panel(h.repo)
        (h.repo / ".overseer").mkdir(exist_ok=True)
        (h.repo / ".overseer" / "decisions.json").write_text(json.dumps([{"id": "pier", "title": "Colour?", "options": [{"id": "a", "text": "Amber"}]}]), encoding="utf-8")
        shown = self.get("overview")["decisions"][0]
        self.assertEqual((shown["id"], shown["answer"]), ("pier", ""))
        self.assertEqual(self.post("answer", id="pier", option="a", note="", question="another")[0], 409)
        self.assertEqual(self.post("answer", id="pier", option="a", note="like honey", question=shown["question"])[0], 200)
        self.assertIn("honey", self.get("overview")["decisions"][0]["answer"])

    def test_an_asset_and_what_it_was_before(self) -> None:
        h = Harness(self.root, implement_then_approve)
        (h.repo / "bay.svg").write_text("<svg>old</svg>", encoding="utf-8")
        git(h.repo, "add", "-A")
        next_author_date()
        git(h.repo, "commit", "-q", "-m", "bay")
        (h.repo / "bay.svg").write_text("<svg>new</svg>", encoding="utf-8")
        self.open_panel(h.repo)
        asset = next(a for a in self.get("overview")["assets"] if a["name"] == "bay.svg")
        self.assertEqual((asset["change"], bool(asset["before"])), ("M", True))
        for before, text in (("", b"<svg>new</svg>"), ("1", b"<svg>old</svg>")):
            self.assertEqual(self.ask(f"/api/file?project={self.id}&path={asset['path']}&before={before}"), (200, text))


class TestStart(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve, claude_5h=10.0)
        self.open_panel(self.h.repo)

    def test_it_starts_the_loop_in_a_process_of_its_own(self) -> None:
        with mock.patch.object(tell, "_run") as ran, mock.patch.object(panel.Project, "_read_usage", lambda _self: {"quotas": self.h.ov.quotas(), "env": {}, "problems": {}}):
            for goal, steps, said in (("Draw", 3, "3"), ("", None, "")):
                self.assertEqual(self.post("start", goal=goal, steps=steps)[0], 200)
                ran.assert_called_with([str(self.h.repo), "--loop", said], goal)
            self.assertEqual(self.post("start", goal="Draw", always=True)[0], 200)
            ran.assert_called_with([str(self.h.repo), "--loop", "always"], "Draw")
            for wrong in ({"always": True, "steps": 3}, {"always": "yes"}):
                self.assertEqual(self.post("start", goal="x", **wrong)[0], 400, wrong)
            for steps in (0, 1001, "3", True, 1.5):
                with self.subTest(steps=steps):
                    self.assertEqual(self.post("start", goal="x", steps=steps)[0], 400)
            self.assertEqual(ran.call_count, 3)

    def test_what_waited_in_a_run_of_an_older_version_goes_to_the_next(self) -> None:
        (self.h.repo / ".overseer").mkdir(exist_ok=True)
        (self.h.repo / ".overseer" / live.LIVE_NAME).write_text(json.dumps({"phase": "idle", "queue": [{"text": "Paint it", "to": "codex", "role": ""}, {"text": " "}, 3]}), encoding="utf-8")
        with mock.patch.object(tell, "_run"), mock.patch.object(panel.Project, "_read_usage", lambda _self: {"quotas": self.h.ov.quotas(), "env": {}, "problems": {}}):
            self.assertEqual(self.post("start", goal="Draw")[0], 200)
        self.assertEqual([(m["text"], m["to"], m["state"]) for m in self.get("overview")["messages"]], [("Paint it", "codex", "waits")])

    def test_always_may_begin_without_quota_and_not_without_agents(self) -> None:
        def quotas(status: str) -> Dict[str, Any]:
            return {"quotas": {"codex": ProviderQuota(provider="codex", status=status, reason="why")}, "env": {}, "problems": {}}

        for status, always, code in (("limit_reached", False, 409), ("limit_reached", True, 200), ("cooldown", True, 200), ("unavailable", True, 409), ("unpaid", True, 409)):
            with self.subTest(status=status, always=always), mock.patch.object(tell, "_run") as ran:
                project = panel.Project(self.h.repo)
                with mock.patch.object(project, "_usage", mock.Mock(get=lambda: quotas(status))), mock.patch.object(project, "running", lambda: False):
                    if code == 200:
                        project.begin("x", None, always)
                    else:
                        self.assertRaisesRegex(panel.Refused, "nobody can work now", project.begin, "x", None, always)
                self.assertEqual(ran.called, code == 200)

    def test_not_twice_and_not_without_anybody(self) -> None:
        with mock.patch.object(tell, "_run") as ran:
            code, reply = self.post("start", goal="x", steps=1)  # no agent is installed here
            self.assertEqual((code, "nobody can work now" in reply["error"] or "cannot start here" in reply["error"]), (409, True), reply)
            self.in_this_process()
            with self.h.ov.store.acquire_lock():
                self.assertEqual(self.post("start", goal="x", steps=1), (409, {"error": "Overseer already runs here"}))
            ran.assert_not_called()

    def test_the_process_runs_the_loop(self) -> None:
        with mock.patch.object(tell, "Overseer") as made, mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(b" Draw \n"))):
            made.return_value.loop_failed, made.return_value.left = False, None
            self.assertEqual(tell.main([str(self.h.repo), "--loop", "3"]), 0)
            made.return_value.run_autonomous_loop.assert_called_once_with("Draw", max_steps=3, always=False, stories=False)
        with mock.patch.object(tell, "Overseer") as made, mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(b"Draw"))):
            made.return_value.loop_failed, made.return_value.left = False, None
            self.assertEqual(tell.main([str(self.h.repo), "--loop", "always"]), 0)
            made.return_value.run_autonomous_loop.assert_called_once_with("Draw", max_steps=None, always=True, stories=False)

    def test_the_process_builds_stories(self) -> None:
        for how, always in (("", False), ("always", True)):
            with mock.patch.object(tell, "Overseer") as made, mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(b""))):
                made.return_value.loop_failed, made.return_value.left = always, None
                self.assertEqual(tell.main([str(self.h.repo), "--stories", how]), int(always))
                made.return_value.run_autonomous_loop.assert_called_once_with(max_steps=None, always=always, stories=True)

    def test_the_process_becomes_the_newer_version(self) -> None:
        self.addCleanup(os.chdir, os.getcwd())
        for how, can, left in (("always", os.name == "posix", {"from": "0.1.0", "hands": []}), ("", False, None)):
            with self.subTest(how), mock.patch.object(tell, "Overseer") as made, mock.patch.object(tell, "restart") as became, mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(b""))):
                made.return_value.loop_failed, made.return_value.left = False, left
                with mock.patch.dict("os.environ", {tell.LEFT_BY_RUN: '{"from": "0.0.9", "hands": []}'} if left else {}):
                    self.assertEqual(tell.main([str(self.h.repo), "--stories", how]), 0)
                    self.assertNotIn(tell.LEFT_BY_RUN, os.environ)  # nothing that it starts gets it
                self.assertEqual((made.return_value.may_renew, made.return_value.taken_over), (can, {"from": "0.0.9", "hands": []} if left else None))
                self.assertEqual([json.loads(call.kwargs[tell.LEFT_BY_RUN]) for call in became.mock_calls], [left] if left else [])

    def test_a_project_where_overseer_runs_goes_to_the_list_by_itself(self) -> None:
        other = self.h.repo.parent / "running"
        (other / ".git").mkdir(parents=True)
        (other / ".overseer").mkdir()
        (other / ".overseer" / "lock.json").write_text(json.dumps({"pid": os.getppid()}), encoding="utf-8")
        self.assertNotIn("running", [r["name"] for r in self.get("found")["found"]])
        self.assertIn(str(other), [p["path"] for p in self.get("projects")["projects"]])


class TestStories(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve, claude_5h=10.0)
        self.open_panel(self.h.repo)
        self.book = StoryBook(self.h.repo)
        usage = mock.patch.object(panel.Project, "_read_usage", lambda _self: {"quotas": self.h.ov.quotas(), "env": {}, "problems": {}})
        usage.start()
        self.addCleanup(usage.stop)

    def plan(self, *titles: str, approved: bool = False) -> None:
        self.book.planned(Plan({"title": "Night", "about": "Lamps and stars."}, [{"title": "Fair", "about": "", "done": False}], [{"title": t, "done_when": "it is there", "after": [], "asks": ""} for t in titles], False, False, ""), by="codex", source="PLAN.md", approved=approved)

    def told(self) -> Dict[str, Any]:
        return self.get("overview")["stories"]

    def do(self, action: str, number: Any = None, **said: Any) -> Tuple[int, Dict[str, Any]]:
        return self.post("stories", action=action, id=number, **said)

    def test_the_user_does_all_of_it_from_the_page(self) -> None:
        self.plan("A", "B")
        self.assertEqual(([s["title"] for s in self.told()["proposed"]], self.told()["needs"], self.told()["base"]), (["A", "B"], 1, "main"))
        self.assertEqual([p["waiting"] for p in self.get("projects")["projects"]], [1])
        self.assertEqual(self.do("edit", 1, title="A bell", about="## Context\n\nIt is quiet.", done_when="it rings"), (200, {}))
        self.assertEqual(self.told()["proposed"][0]["about"], "## Context\n\nIt is quiet.")
        self.assertEqual(self.do("change", text="Less"), (200, {}))
        self.assertEqual(self.told()["changes"], "Less")
        self.assertEqual(self.do("approve"), (200, {"count": 2}))
        self.assertEqual(self.do("add", text="Mine", done_when="it works"), (200, {"id": 3}))
        self.assertEqual(self.do("remove", 2), (200, {}))
        self.assertEqual([(s["title"], s["done_when"]) for s in self.told()["stories"]], [("Mine", "it works"), ("A bell", "it rings")])
        self.book.update(1, status="waiting", why="Which?")
        self.assertEqual(self.do("reply", 1, text="That one")[0], 200)
        self.book.add_ideas([("Paint it", "", 0), ("Test it", "", 1)], "claude", "x")
        self.assertEqual(self.do("take", 4), (200, {"id": 4}))
        self.assertEqual(self.do("take", 5, into="1")[0], 400)
        self.assertEqual(self.do("take", 5, into=1), (200, {"id": 1}))
        self.assertEqual([task["title"] for s in self.told()["stories"] for task in s["tasks"]], ["Test it"])
        self.assertEqual(self.do("take out", 1, title="Test it"), (200, {"id": 6}))
        self.assertEqual(self.do("remove", 6), (200, {}))
        self.book.update(3, status="ready")
        self.assertEqual(self.do("merged", 3), (200, {}))
        self.assertEqual([(s["title"], s["status"]) for s in self.told()["stories"]], [("A bell", "todo"), ("Paint it", "todo"), ("Mine", "done")])

    def test_the_epics_are_changed_from_the_page(self) -> None:
        def epics() -> List[Tuple[int, str, str]]:
            return [(e["id"], e["title"], e["state"]) for e in self.told()["epics"]]

        self.plan("A", approved=True)
        self.assertEqual(epics(), [(2, "Night", "now"), (1, "Fair", "later")])
        self.assertEqual(self.do("add epic", title="Boats", about="They come home.", after=1), (200, {"id": 3}))
        self.assertEqual(self.do("epic up", 3), (200, {"id": 3}))
        self.assertEqual(self.do("edit epic", 3, title="All the boats", about="Home.", goal="Nobody is lost.", done_when="- All are back\n- It is warm"), (200, {}))
        [boats] = [e for e in self.told()["epics"] if e["id"] == 3]
        self.assertEqual((boats["goal"], boats["done_when"]), ("Nobody is lost.", "All are back\nIt is warm"))
        self.assertEqual(self.get("epic", id="3")["criteria"], [{"text": "All are back", "met": False}, {"text": "It is warm", "met": False}])
        self.assertEqual(self.do("add epic", title="Ice", after=0), (200, {"id": 4}))
        self.assertEqual(self.do("epic down", 4)[0], 200)
        self.assertEqual(self.do("write epic", 1), (200, {"count": 1}))
        self.assertEqual({e["title"]: (e["written"], e["write"], e["writing"]) for e in self.told()["epics"] if e["state"] == "later"}, {"Fair": (False, True, False), "All the boats": (False, False, False), "Ice": (False, True, False)})
        self.assertEqual(self.do("write epic", 0), (200, {"count": 3}))
        self.assertEqual(self.do("remove epic", 1)[0], 200)
        self.assertEqual(epics(), [(2, "Night", "now"), (3, "All the boats", "later"), (4, "Ice", "later")])
        self.assertEqual(self.do("add", text="A lamp for each", epic=3), (200, {"id": 2}))
        self.assertEqual(self.do("add", text="Loose", epic=0), (200, {"id": 3}))
        self.assertEqual([[s["title"] for s in self.get("epic", id=n)["stories"]] for n in ("2", "3", "0", "9")], [["A"], ["A lamp for each"], ["Loose"], []])
        self.assertEqual(self.do("edit", 2, title="A lamp", epic=2), (200, {}))
        self.assertEqual([s["title"] for s in self.told()["stories"]], ["A lamp", "Loose", "A"])
        for code, action, number, said in ((409, "remove epic", 1, {}), (409, "epic up", 3, {}), (409, "write epic", 9, {}), (400, "add", None, {"text": "x", "epic": "3"}), (400, "add epic", None, {"title": "x", "after": 1.5}), (409, "add epic", None, {"title": "night"})):
            with self.subTest(action=action):
                self.assertEqual(self.do(action, number, **said)[0], code)
        self.assertEqual(self.ask(f"/api/epic?project={self.id}&id=x")[0], 400)

    def test_the_user_comments_on_a_story(self) -> None:
        self.plan("A", "B", approved=True)
        self.assertEqual(self.do("comment", 1, text="Keep it small")[0], 200)
        self.assertEqual([s["comments"] for s in self.told()["stories"]], [1, 0])
        [one] = self.get("comments", id="1")["comments"]
        self.assertEqual((one["by"], one["text"], one["state"], one["from"]), ("user", "Keep it small", "waits", None))
        self.assertEqual(self.do("edit comment", 1, comment=one["id"], text="Keep it tiny")[0], 200)
        self.assertEqual(self.do("edit comment", 1, comment=one["id"], text=" ")[0], 409)
        self.assertEqual([c["text"] for c in self.get("comments", id="1")["comments"]], ["Keep it tiny"])
        with self.book.on(1) as story:
            story["comments"][0].update(state="read", reader="claude", reply="It is tiny now.")
        project = panel.Project(self.h.repo)
        self.addCleanup(project.close)
        self.assertEqual(project.seen()["replies"], {one["id"]: ("Claude", "It is tiny now.")})
        self.assertEqual((self.do("edit comment", 1, comment=one["id"], text="Huge")[0], self.do("remove comment", 1, comment=one["id"])[0]), (409, 409))
        with self.book.on(1) as story:
            story["comments"][0].update(state="waits", reader="", reply="")
        self.assertEqual(self.do("remove comment", 1, comment=one["id"])[0], 200)
        self.assertEqual(self.do("remove comment", 1, comment=one["id"])[0], 409)
        self.assertEqual(self.get("comments", id="1")["comments"], [])
        for code, number, text in ((409, 1, " "), (409, 1, "x" * 4001), (409, 9, "Hello")):
            with self.subTest(number=number, text=text[:9]):
                self.assertEqual(self.do("comment", number, text=text)[0], code)
        self.assertEqual(self.get("comments", id="9")["comments"], [])
        self.assertEqual(self.ask(f"/api/comments?project={self.id}&id=x")[0], 400)

    def test_a_story_offers_answers_with_what_they_look_like(self) -> None:
        self.plan("A", approved=True)
        (self.h.repo / "white.png").write_bytes(b"\x89PNG")
        self.book.update(1, status="waiting", why="Which lamp?", options=[{"text": "White", "media": "white.png"}, {"text": "Amber", "media": "../amber.png"}], recommended=1)
        [story] = self.told()["stories"]
        self.assertEqual((story["options"], story["recommended"], story["media"]), ([{"id": "A", "text": "White"}, {"id": "B", "text": "Amber"}], "A", True))
        media = self.get("media", story="1")
        self.assertEqual((list(media["options"]), len(media["gone"])), (["A", "B"], 1), media)
        self.assertEqual(self.ask(f"/api/media?project={self.id}&story=9")[0], 404)
        self.assertEqual(self.do("reply", 1, option="C")[0], 409)
        self.assertEqual(self.do("reply", 1, option="B", text="Dimmed")[0], 200)
        self.assertEqual(self.told()["stories"][0]["said"], "Which lamp?\nAnswer: Amber\nDimmed")

    def test_a_question_that_is_only_on_the_branch_of_a_story(self) -> None:
        self.plan("A", approved=True)
        (self.h.repo / "white.png").write_bytes(b"old")
        asks = [{"id": "lamp", "title": "Which lamp?", "media": "white.png", "options": [{"id": "white", "text": "White"}]}, {"id": "rope", "title": "Which rope?"}]
        self.book.update(1, status="waiting", why="Waits for approval", questions=asks)
        [story] = self.told()["stories"]
        lamp, rope = story["questions"]
        self.assertEqual((lamp["title"], lamp["media"], rope["options"]), ("Which lamp?", True, []))
        place = self.book.shown_by(1, lamp["question"])
        assert place is not None
        (self.h.repo / "white.png").write_bytes(b"new")
        Gallery(asks[0], self.h.repo, self.h.repo).keep(place, [self.h.repo.resolve() / "white.png"])
        (self.h.repo / "white.png").write_bytes(b"old")
        [shown] = self.get("media", story="1", question=lamp["question"])["groups"][0]["pieces"][0]["versions"]
        self.assertEqual(self.ask(f"/api/file?project={self.id}&path={shown['image']}"), (200, b"new"))
        self.assertEqual(self.ask(f"/api/media?project={self.id}&story=1&question=../..")[0], 404)
        self.assertEqual(self.do("reply", 1, option="white", question=rope["question"])[0], 409)
        self.assertEqual(self.do("reply", 1, option="white", question=lamp["question"])[0], 200)
        self.assertEqual([q["title"] for q in self.told()["stories"][0]["questions"]], ["Which rope?"])

    def test_only_what_the_story_of_this_branch_changes_is_counted(self) -> None:
        def commit(name: str) -> str:
            (self.h.repo / name).write_text("<svg/>", encoding="utf-8")
            git(self.h.repo, "add", name)
            next_author_date()
            git(self.h.repo, "commit", "-q", "-m", name)
            return git(self.h.repo, "rev-parse", "HEAD")

        def told() -> Tuple[int, int, List[str]]:
            self.open_panel(self.h.repo)
            overview = self.get("overview")
            return overview["waiting_commits"], overview["changed"], [a["name"] for a in overview["assets"]]

        def waits(**commits: List[str]) -> None:
            path = self.h.repo / ".overseer" / "state.json"
            path.parent.mkdir(exist_ok=True)
            records = [{"ref": f"refs/heads/{ref}", "base": start, "commits": shas, "authors": ["claude"]} for ref, shas in commits.items()]
            path.write_text(json.dumps({"pending_reviews": records}), encoding="utf-8")

        start = git(self.h.repo, "rev-parse", "HEAD")
        self.plan("A", "B", approved=True)
        git(self.h.repo, "checkout", "-q", "-b", "waits")
        aside = commit("aside.svg")
        git(self.h.repo, "checkout", "-q", "main")
        commit("merged.svg")
        git(self.h.repo, "checkout", "-q", "-b", "lamp")
        mine = commit("lamp.svg")
        self.book.update(1, status="waiting", branch="waits", base="main")
        self.book.update(2, status="doing", branch="lamp", base="main")
        waits(waits=[aside], lamp=[mine])
        self.assertEqual(told(), (1, 1, ["lamp.svg"]))
        waits(waits=[aside])  # a review approved the lamp
        self.assertEqual(told(), (0, 1, ["lamp.svg"]))
        self.book.update(2, base="gone")
        self.assertEqual(told(), (0, 0, []))
        git(self.h.repo, "checkout", "-q", "main")
        self.assertEqual(told(), (0, 0, []))

    def test_an_answer_that_a_story_has_waits_for_no_agent(self) -> None:
        store = DecisionStore(self.h.repo)
        store.items_path.parent.mkdir(exist_ok=True)
        store.items_path.write_text(json.dumps([{"id": "rope", "title": "Which rope?"}]), encoding="utf-8")
        store.answer("rope", "", "The old one")
        self.assertEqual([d["answer"] for d in self.get("overview")["decisions"]], ["The old one"])
        [made] = self.book.decided(store.open_and_answered()[1])
        self.assertEqual((made["title"], self.get("overview")["decisions"]), ("Which rope? The old one", []))

    def test_a_question_says_what_was_there_before_and_an_answer_may_end_it(self) -> None:
        store = DecisionStore(self.h.repo)
        store.items_path.parent.mkdir(exist_ok=True)
        rope = {"id": "rope", "title": "Which rope?", "options": [{"id": "old", "text": "It stays", "nothing_to_do": True}]}
        store.items_path.write_text(json.dumps([rope]), encoding="utf-8")
        number = self.book.add("Moor the boat")["id"]
        self.book.opened_by(number, [_question_digest(rope)])
        [wet] = self.book.add_ideas([("The rope is wet", "", 0)], "claude", "")
        self.book.update(number, status="done", known=[wet["id"]])
        [told] = self.get("overview")["decisions"]
        self.assertEqual((told["context"], told["options"]), (f"It was there before this work, and waits by itself: “The rope is wet” (#{wet['id']}).", [{"id": "old", "text": "It stays"}]))
        self.assertEqual(self.post("answer", id="rope", option="old", note="", question=told["question"])[0], 200)
        self.assertEqual([one["answer"] for one in self.book.agreed(store.open_and_answered()[1])], ["It stays"])
        told = self.get("overview")
        self.assertEqual((told["decisions"], [s["title"] for s in told["stories"]["stories"]]), ([], ["Moor the boat"]))

    def test_an_answer_goes_at_once_to_the_story_that_waits_for_it(self) -> None:
        store = DecisionStore(self.h.repo)
        store.items_path.parent.mkdir(exist_ok=True)
        store.items_path.write_text(json.dumps([{"id": "rope", "title": "Which rope?", "options": [{"id": "old", "text": "The old one"}]}]), encoding="utf-8")
        number = self.book.add("Moor the boat")["id"]
        self.book.update(number, status="waiting", why="Which rope?", decisions=["rope"])
        told = self.get("overview")
        self.assertEqual([s["column"] for s in told["stories"]["stories"]], ["hold"])
        self.assertEqual(self.post("answer", id="rope", option="old", note="", question=told["decisions"][0]["question"])[0], 200)
        told = self.get("overview")
        self.assertEqual([(s["status"], s["answers"]) for s in told["stories"]["stories"]], [("todo", [{"asked": "Which rope?", "answer": "The old one"}])])
        self.assertEqual(told["decisions"], [])  # no other story is made of it

    def test_what_it_refuses(self) -> None:
        for code, action, number, said in ((400, "explode", 1, "unknown action"), (409, "remove", 7, "no story 7"), (409, "remove", "1", "no story 0"), (409, "approve", None, "no story waits"), (409, "add", None, "say what the story is")):
            with self.subTest(action=action):
                got, reply = self.do(action, number)
                self.assertEqual((got, said in reply["error"]), (code, True), reply)
        self.assertEqual(self.do("add", text="x" * (panel.MAX_PROMPT_CHARS + 1))[0], 400)
        self.assertEqual(self.ask("/api/stories", {"project": self.id, "action": "approve"}, X_Overseer_Token="")[0], 403)

    def test_a_run_of_stories_starts_and_the_choice_is_kept(self) -> None:
        with mock.patch.object(tell, "_run") as ran:
            code, said = self.post("start", goal="", way="stories")
            self.assertEqual((code, said["error"]), (409, "say first what to build here: write a guide, or add an epic or a story"))
            self.do("add epic", title="The bay")
            self.assertEqual(self.post("start", goal="", way="stories", deliver="pr", merge="overseer", always=True)[0], 200)
            ran.assert_called_once_with([str(self.h.repo), "--stories", "always"], "")
            told = self.told()
            self.assertEqual((told["way"], told["deliver"], told["merge"]), ("stories", "pr", "overseer"))
            self.assertEqual(self.post("start", goal="Draw", way="steps")[0], 200)
            ran.assert_called_with([str(self.h.repo), "--loop", ""], "Draw")
            self.assertEqual((self.told()["way"], self.told()["deliver"]), ("steps", "pr"))
            self.assertEqual(self.post("start", goal="", way="stories", deliver="ftp")[0], 409)
            self.plan("A")
            self.assertEqual(self.post("start", goal="", way="stories"), (409, {"error": "a story waits for your approval first"}))
            self.assertEqual(ran.call_count, 2)
            self.do("change", text="Less")  # it can plan again
            self.assertEqual(self.post("start", goal="", way="stories")[0], 200)

    def test_how_stories_are_delivered_is_a_setting_that_a_run_keeps_to(self) -> None:
        self.assertEqual(self.do("deliver", text="pr"), (200, {}))
        self.assertEqual(self.do("merge", text="overseer"), (200, {}))
        self.assertEqual((self.told()["deliver"], self.told()["merge"]), ("pr", "overseer"))
        self.assertEqual((self.do("deliver", text="ftp")[0], self.do("merge", text="nobody")[0]), (409, 409))
        with mock.patch.object(panel.Project, "running", return_value=True):
            for action, text in (("deliver", "main"), ("merge", "you")):
                self.assertEqual(self.do(action, text=text), (409, {"error": "A run keeps to what it began with. Change this once it has ended."}))
        self.assertEqual((self.told()["deliver"], self.told()["merge"]), ("pr", "overseer"))

    def test_the_last_stories_that_are_done_of_any_epic(self) -> None:
        self.assertEqual(self.told()["finished"], {"last": [], "at": []})
        self.plan("A", "B", "C", "D", "E", approved=True)
        now = time.time()
        for number, ago in enumerate((3 * 86400, 7200, 3600, 60), 1):
            self.book.update(number, status="done", ended=now - ago)
        told = self.told()["finished"]
        self.assertEqual([s["title"] for s in told["last"]], ["D", "C", "B"])
        self.assertEqual([round(now - at) for at in told["at"]], [60, 3600, 7200])  # of two days

    def test_what_is_told_on_the_phone(self) -> None:
        project = panel.Project(self.h.repo)

        def asked() -> List[str]:
            return list(asks(project.seen()).values())

        self.plan("A", "B")
        self.assertEqual(asked(), ["2 stories to approve"])
        self.book.approve()
        self.assertEqual(asked(), [])
        (self.h.repo / ".overseer" / "decisions.json").write_text(json.dumps([{"id": "beam", "title": "Which beam?", "options": ["a", "b"]}]), encoding="utf-8")
        self.book.update(1, status="waiting", why="Which beam?", decisions=["beam"])
        self.assertEqual(asked(), ["Which beam?"])  # once
        self.book.update(2, status="ready")
        self.assertEqual(asked(), ["B: its pull request waits for you to merge it", "Which beam?"])

    def test_a_question_that_a_story_has_the_answer_to_does_not_come_back(self) -> None:
        project, path = panel.Project(self.h.repo), self.h.repo / ".overseer" / "decisions.json"
        path.parent.mkdir(exist_ok=True)
        item = {"id": "beam", "title": "Which beam?", "options": [{"id": "white", "text": "White"}]}
        path.write_text(json.dumps([item]), encoding="utf-8")
        self.plan("A", approved=True)
        [key] = project.seen()["decisions"]
        self.book.update(1, status="waiting", why="Which beam?", questions=[item])
        self.assertEqual((self.get("overview")["decisions"], asks(project.seen())), ([], {key: "A: Which beam?"}))  # once, while the checkout is still there
        path.unlink()  # it is only on the branch of the story, and the checkout is on another one
        self.assertEqual(asks(project.seen()), {key: "A: Which beam?"})  # the same question by the same key
        self.book.reply(1, "white")
        self.book.update(1, status="doing")
        path.write_text(json.dumps([item, {"id": "rope", "title": "Which rope?"}]), encoding="utf-8")  # back on its branch
        self.assertEqual(list(asks(project.seen()).values()), ["Which rope?"])
        self.assertEqual([d["id"] for d in self.get("overview")["decisions"]], ["rope"])
        self.assertEqual(self.get("projects")["projects"][0]["waiting"], 1)
        self.book.update(1, status="waiting", decisions=["beam"])  # it asks again
        self.assertEqual(sorted(asks(project.seen()).values()), ["Which beam?", "Which rope?"])

    def test_a_question_is_shown_once_the_turn_that_asks_it_has_ended(self) -> None:
        """The agent may still change it, and the user would have to answer again."""
        self.in_this_process()
        project, store = panel.Project(self.h.repo), self.h.repo / ".overseer"
        store.mkdir(exist_ok=True)
        rope, beam = {"id": "rope", "title": "Which rope?"}, {"id": "beam", "title": "Which beam?", "options": ["White", "Amber"]}

        def shown() -> List[Any]:
            return [[d["id"] for d in self.get("overview")["decisions"]], sorted(asks(project.seen()).values()), self.get("projects")["projects"][0]["waiting"]]

        def tell(**what: Any) -> None:
            (store / live.LIVE_NAME).write_text(json.dumps({"pid": os.getpid(), "comments": True, **what}), encoding="utf-8")

        (store / "decisions.json").write_text(json.dumps([rope, beam]), encoding="utf-8")
        with self.h.ov.store.acquire_lock():
            tell(phase="turn", asked=[_question_digest(rope)])
            self.assertEqual(shown(), [["rope"], ["Which rope?"], 1])
            tell(phase="between")
            self.assertEqual(shown(), [["rope", "beam"], ["Which beam?", "Which rope?"], 2])
            tell(phase="turn")  # a run of an older version does not say what was there before
            self.assertEqual(shown()[0], ["rope", "beam"])

    def test_the_checks_can_be_left_to_ci(self) -> None:
        (self.h.repo / "overseer.json").write_text(json.dumps({"verify_command": "make test"}), encoding="utf-8")
        self.assertEqual((self.told()["checks"], self.told()["checkable"], self.get("overview")["gates"]["verify"]), ("here", True, True))
        self.assertEqual(self.post("stories", action="checks", text="ci")[0], 200)
        self.assertTrue(self.get("overview")["gates"]["verify"])  # the next run goes step by step, and has no pull requests
        self.book.choose(way="stories", deliver="pr")
        told = self.get("overview")
        self.assertEqual((told["stories"]["checks"], told["stories"]["ci"], told["gates"]["verify"]), ("ci", False, True))  # there is none that could do it
        workflow = self.h.repo / ".github" / "workflows" / "ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("on: pull_request\n", encoding="utf-8")
        told = self.get("overview")
        self.assertEqual((told["stories"]["ci"], told["gates"]["verify"], told["team"]["verify"]), (True, False, False))
        self.assertEqual(self.post("stories", action="checks", text="nowhere")[0], 409)

    def test_another_computer_for_the_checks(self) -> None:
        root = self.h.repo.parent
        fake_ssh(root)
        path = mock.patch.dict(os.environ, {"PATH": f"{root / 'bin'}:{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)

        def computer(**body: Any) -> Tuple[int, Dict[str, Any]]:
            code, reply = self.ask("/api/computers", {"project": self.id, **body})
            return code, json.loads(reply)

        (self.h.repo / "overseer.json").write_text(json.dumps({"verify_command": "make test"}), encoding="utf-8")
        self.assertEqual((self.told()["computers"], self.told()["on"], self.told()["here"]), ([], "", this_computer()))
        self.assertEqual(computer(action="add", name="PC", address="pc -v")[0], 400)
        self.assertEqual(computer(action="add", name="PC", address="ana@pc"), (200, {"name": "PC"}))
        self.assertEqual(self.told()["computers"], [{"name": "PC", "address": "ana@pc", "kind": "", "hours": "", "rests_until": 0.0}])
        self.assertEqual(computer(action="hours", name="PC", hours="08:00-20:00"), (200, {}))
        self.assertEqual(self.told()["computers"][0]["hours"], "08:00-20:00")
        self.assertEqual(computer(action="hours", name="PC", hours="late")[0], 400)
        self.assertEqual((computer(action="hours", name="PC")[0], self.told()["computers"][0]["hours"]), (200, ""))
        self.assertEqual(self.post("stories", action="computer", text="Moon")[0], 409)
        self.assertEqual(self.post("stories", action="computer", text="PC")[0], 200)
        self.assertEqual((self.told()["on"], self.told()["copy_works"], self.told()["fails_on"]), ("PC", False, []))
        self.book.tried_in_copy("make test", True)
        self.book.tried_there("PC", "make test", False)
        self.assertEqual((self.told()["on"], self.told()["copy_works"], self.told()["fails_on"]), ("", True, ["PC"]))
        self.assertEqual(self.post("stories", action="computer", text="all")[0], 200)
        self.assertEqual((self.told()["on"], self.told()["fails_on"]), ("all", []))
        self.assertEqual(computer(action="ask", name="PC")[0], 200)
        for name in ("PC", ""):
            code, reply = self.ask(f"/api/resources?name={name}")
            self.assertEqual((code, {"cores", "memory", "disk"} - set(json.loads(reply))), (200, set()))
        self.assertEqual(self.ask("/api/resources?name=Moon")[0], 404)
        (root / "away").touch()
        code, reply = self.ask("/api/resources?name=PC")
        self.assertEqual((code, json.loads(reply)), (409, {"error": "it does not answer"}))
        self.assertEqual(computer(action="ask", name="PC"), (409, {"error": "PC: it does not answer"}))
        self.assertEqual(computer(action="look", name="PC")[0], 400)
        self.post("stories", action="computer", text="PC")
        self.assertEqual(computer(action="remove", name="PC")[0], 200)
        self.assertEqual((self.told()["computers"], self.told()["on"], self.told()["fails_on"]), ([], "", []))

    def test_whether_the_checks_work_in_a_copy(self) -> None:
        (self.h.repo / "overseer.json").write_text(json.dumps({"verify_command": "make test"}), encoding="utf-8")
        self.assertEqual(self.post("stories", action="checks", text="copy")[0], 200)
        self.assertEqual((self.told()["checks"], self.told()["copy_fails"]), ("copy", False))
        self.book.tried_in_copy("make test", False)
        self.assertTrue(self.told()["copy_fails"])
        self.post("stories", action="checks", text="copy")
        self.assertFalse(self.told()["copy_fails"])  # it is tried once more
        self.book.tried_in_copy("make all", False)
        self.assertFalse(self.told()["copy_fails"])  # those were other checks

    def test_the_branch_of_a_story_is_not_the_branch_of_the_project(self) -> None:
        self.plan("A", approved=True)
        git(self.h.repo, "checkout", "-qb", "overseer/a")
        self.book.update(1, branch="overseer/a", base="main", status="doing")
        self.assertEqual(self.told()["base"], "overseer/a")  # the next run goes step by step, on this branch
        self.book.choose(way="stories")
        self.assertEqual(self.told()["base"], "main")


class TestTalk(PanelCase):
    """What the user says to Overseer on the page, with an agent that is not real."""

    def setUp(self) -> None:
        super().setUp()
        self.answers: List[str] = []
        self.h = Harness(self.root, self.behave, claude_5h=10.0)
        self.open_panel(self.h.repo)
        self.book = StoryBook(self.h.repo)
        usage = mock.patch.object(panel.Project, "_read_usage", lambda _self: {"quotas": self.h.ov.quotas(), "env": {}, "problems": {}})
        usage.start()
        self.addCleanup(usage.stop)
        starts = mock.patch.object(tell, "start_talk", lambda _root: self.started.append(1))
        starts.start()
        self.addCleanup(starts.stop)
        self.started: List[int] = []

    def behave(self, _h: Harness, provider: str, role: str, _prompt: str, out: pathlib.Path) -> Any:
        return reply(provider, role, out, self.answers.pop(0))

    def say(self, text: str, answer: str) -> Dict[str, Any]:
        self.assertEqual(self.post("talk", action="say", text=text), (200, {}))
        self.answers = [answer]
        answer_all(self.h.ov)
        return self.get("talk")["said"][-1]

    PROPOSAL = "Nobody stays in the rain.\n\n```json\n" + json.dumps({"looked": "Looked at the plan", "title": "The harbor in the rain", "epic": "none", "items": [
        {"what": "new", "title": "People open umbrellas", "short": "They stay.", "about": "x", "done_when": ["They are open"], "asks": "Which color?", "options": ["Red", "Blue"], "recommended": 2}]}) + "\n```"

    def test_a_proposal_waits_for_the_user_and_goes_into_the_plan_once(self) -> None:
        one = self.say("The harbor is empty when it rains", self.PROPOSAL)
        self.assertEqual((one["state"], one["proposal"]["old"], self.started), ("open", "", [1]))
        waits = self.get("overview")["talk"]["waits"]
        self.assertEqual((waits["title"], waits["new"], waits["asks"]), ("The harbor in the rain", 1, 1))
        self.assertEqual(([p["waiting"] for p in self.get("projects")["projects"]], self.book.read()["stories"]), ([1], []))
        code, result = self.post("talk", action="add", id=one["id"], picks={"0": 2})
        self.assertEqual((code, result["added"], result["picked"]), (200, 1, [{"asked": "Which color?", "answer": "Blue"}]))
        self.assertEqual(self.post("talk", action="add", id=one["id"])[0], 409)
        self.assertEqual([(s["title"], s["status"]) for s in self.book.read()["stories"]], [("People open umbrellas", "todo")])
        self.assertEqual(self.get("overview")["talk"], {"waits": None, "state": ""})

    def test_not_now(self) -> None:
        one = self.say("The harbor is empty when it rains", self.PROPOSAL)
        self.assertEqual(self.post("talk", action="leave", id=one["id"]), (200, {}))
        self.assertEqual((self.get("overview")["talk"]["waits"], self.get("talk")["said"][-1]["state"], self.book.read()["stories"]), (None, "left", []))

    def test_what_cannot_be_done_is_refused(self) -> None:
        for body in ({"action": "say", "text": " "}, {"action": "say", "text": "x" * 20001}, {"action": "dance"}, {"action": "add", "id": "none"}, {"action": "add", "id": "none", "picks": [1]}, {"action": "add", "id": "none", "picks": {"a": 1}}):
            with self.subTest(body={**body, "text": str(body.get("text"))[:9]}):
                self.assertIn(self.post("talk", **body)[0], (400, 409))
        self.assertEqual(self.started, [])

    def test_the_page_shows_what_the_agent_does_and_that_nobody_could_answer(self) -> None:
        self.post("talk", action="say", text="The bell is too loud")
        said = Conversation(self.h.repo)
        ids = said.take()
        said.tell(agent="claude", log="talk/turn-1-claude-out.md.log", began=time.time())
        self.assertEqual((self.get("talk")["turn"]["steps"], self.get("overview")["talk"]["state"]), ([], "answering"))
        said.failed(ids, "nobody has quota left")
        said.let_go()
        told = self.get("talk")
        self.assertEqual((told["turn"], told["said"][-1]["why"], self.get("overview")["talk"]["state"]), (None, "nobody has quota left", "failed"))
        self.assertEqual(self.post("talk", action="again", id=ids[0]), (200, {}))
        self.assertEqual(self.started, [1, 1])

    def test_an_alert_tells_of_a_proposal_and_of_an_answer(self) -> None:
        self.say("Is there a bell?", "Yes, it rings at each full hour.")
        self.say("The harbor is empty when it rains", self.PROPOSAL)
        seen = panel.Project(self.h.repo).seen()
        self.assertEqual(list(seen["replies"].values()), [("Overseer", "Yes, it rings at each full hour.")])
        self.assertEqual(list(seen["stories"].values()), ["Overseer proposes “The harbor in the rain”"])


class TestEndedPlan(PanelCase):
    """An agent that nobody pays for. Without a choice, antigravity and codex share the work."""

    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve, claude_5h=10.0)
        self.open_panel(self.h.repo)

    def pay(self, agent: str, paid: bool) -> int:
        return self.post("plan", agent=agent, paid=paid)[0]

    def states(self) -> Dict[str, str]:
        return {a["name"]: a["state"] for a in self.get("overview")["agents"]}

    def test_it_gets_nothing_until_it_is_paid_again(self) -> None:
        self.assertEqual(self.pay("codex", False), 200)
        seen = self.get("overview")
        dead = next(a for a in seen["agents"] if a["name"] == "codex")
        self.assertEqual((dead["state"], dead["plan"]["by_user"], dead["next"]), ("gone", True, ""))
        self.assertEqual(seen["team"]["words"], "Claude and Antigravity build and review. Nobody reviews their own work if someone else can.")
        for name, body in (("send", {"text": "hi", "mode": "next"}), ("tune", {"role": "*", "effort": "high"})):
            code, reply = self.post(name, agent="codex", **body)
            self.assertEqual((code, "is retired" in reply["error"]), (409, True), name)
        self.h.run(max_steps=2)
        self.assertEqual({who for who, _ in self.h.calls}, {"claude", "antigravity"})
        self.assertEqual(self.pay("codex", True), 200)
        self.assertNotEqual(self.states()["codex"], "gone")
        self.assertTrue(self.h.ov.quotas()["codex"].eligible)

    def test_a_message_that_was_for_it_goes_to_another(self) -> None:
        self.assertEqual(self.pay("codex", False), 200)
        outcome = self.h.ov.ask("hello", forced_provider="codex")
        self.assertEqual((outcome.ok, outcome.provider != "codex"), (True, True))
        self.assertIn("Codex cannot take this: you retired it in the panel", self.h.notices())

    def test_with_one_left_it_does_everything_and_with_none_the_loop_pauses(self) -> None:
        self.assertEqual([self.pay("codex", False), self.pay("antigravity", False)], [200, 200])
        self.h.run(max_steps=1)
        self.assertEqual(set(self.h.calls), {("claude", "implement"), ("claude", "review")})
        self.assertEqual(self.pay("claude", False), 200)
        self.assertEqual((set(self.states().values()), self.get("overview")["team"]["words"]), ({"gone"}, "Nobody is left to work here."))
        self.h.calls.clear()
        self.h.run(max_steps=1)
        self.assertEqual(self.h.calls, [])
        self.assertIn("no agent can take the turn now; Claude: you retired it in the panel", self.h.notices())

    def test_the_team_cannot_rest_on_the_dead(self) -> None:
        self.assertEqual(self.post("team", jobs={"claude": {"build": False}, "antigravity": {"build": False}})[0], 200)
        self.assertEqual(self.pay("codex", False), 200)
        self.assertIn("Nobody is left to build", self.get("overview")["team"]["words"])
        code, reply = self.post("team", jobs={"claude": {"review": False}})
        self.assertEqual((code, "somebody has to build" in reply["error"]), (400, True))
        self.assertEqual(self.post("team", jobs={"claude": {"build": True}})[0], 200)

    def test_it_holds_for_the_account_and_not_for_the_repository(self) -> None:
        self.assertEqual(self.pay("codex", False), 200)
        for home, gone in (("", True), (str(self.root / "work"), False)):
            other = OverseerConfig(repo_root=self.root / "other")
            env = {"HOME": os.environ["HOME"], **({"CODEX_HOME": home} if home else {})}
            with self.subTest(home=home):
                self.assertEqual("codex" in accounts.ended_plans(other, {"codex": env}), gone)

    def test_the_cli_says_so(self) -> None:
        def broke(h: Harness, provider: str, role: str, prompt: str, out: pathlib.Path) -> Any:
            if provider == "codex":
                return result(provider, role, out, status="PLAN_ENDED", code=1, reason="the plan of the account ended")
            return implement_then_approve(h, provider, role, prompt, out)

        ov = self.h.new_overseer(broke)
        outcome = ov.ask("hello", forced_provider="codex")
        self.assertEqual((outcome.ok, outcome.switched_from), (True, "codex"))
        quota = ov.quotas()["codex"]
        self.assertEqual((quota.status, "its own CLI says that the plan ended" in quota.reason), ("unpaid", True))
        self.h.clock += accounts.RETRY_SECONDS + 1  # it may have been a payment that was late
        self.assertTrue(ov.quotas()["codex"].eligible)

    def test_switch_tries_again_what_a_cli_said_and_not_what_the_user_said(self) -> None:
        account = accounts.account_of("codex", self.h.ov.config, {"HOME": os.environ["HOME"]})
        for by_user, eligible in ((False, True), (True, False)):
            accounts.end_plan("codex", account, by_user=by_user, now=self.h.clock)
            self.assertEqual(self.h.ov.quotas()["codex"].status, "unpaid")
            run_repl(self.h.ov, ["/switch codex"])
            with self.subTest(by_user=by_user):
                self.assertEqual(self.h.ov.quotas()["codex"].eligible, eligible)
        accounts.end_plan("codex", account, by_user=False)  # the word of the user stays
        self.assertTrue(accounts.ended_plans(self.h.ov.config, {"codex": {"HOME": os.environ["HOME"]}})["codex"].by_user)

    def test_a_damaged_file_kills_nobody(self) -> None:
        self.assertEqual(self.pay("codex", False), 200)
        path = self.root / "state" / "overseer" / accounts.ACCOUNTS_NAME
        for text in ("{", "[]", '{"ended": 3}', '{"ended": [1, {"provider": "codex"}]}'):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.assertTrue(self.h.ov.quotas()["codex"].eligible)


class TestTeam(PanelCase):
    """All three agents have quota. Without a choice, antigravity and codex share the work."""

    def setUp(self) -> None:
        super().setUp()
        self.h = Harness(self.root, implement_then_approve, claude_5h=10.0)
        self.open_panel(self.h.repo)

    def choose(self, **jobs: str) -> Tuple[int, Dict[str, Any]]:
        return self.post("team", jobs={name: {"build": "b" in given, "review": "r" in given} for name, given in jobs.items()})

    def loop(self, **config: Any) -> set:
        self.h.new_overseer(implement_then_approve, **config)
        self.h.run(max_steps=1)
        return set(self.h.calls)

    def test_who_builds_and_who_reviews(self) -> None:
        self.assertEqual(self.choose(claude="r", codex="b", antigravity="")[0], 200)
        seen = self.get("overview")
        self.assertEqual([decision.provider for decision in self.h.ov.current_route(self.h.ov.quotas(), self.h.clock)], ["codex", "claude"])
        self.assertEqual({a["name"]: a["state"] for a in seen["agents"]}["antigravity"], "left_out")
        self.assertEqual(seen["team"]["words"], "Codex builds. Claude reviews. Antigravity is left out.")
        self.assertEqual(self.loop(), {("codex", "implement"), ("claude", "review")})

    def test_only_one_reviews_its_own_work(self) -> None:
        self.assertEqual(self.choose(claude="br", codex="", antigravity="")[0], 200)
        self.assertEqual(self.loop(), {("claude", "implement"), ("claude", "review")})
        self.assertIn("is reviewing its own work", self.h.notices())

    def test_only_one_and_no_review(self) -> None:
        self.assertEqual(self.choose(claude="br", codex="", antigravity="")[0], 200)
        self.assertEqual(self.post("team", review=False)[0], 200)
        self.assertEqual(self.loop(), {("claude", "implement")})

    def test_an_author_that_may_not_review_does_not_even_when_nobody_else_can(self) -> None:
        self.assertEqual(self.choose(claude="r", codex="b", antigravity="")[0], 200)
        head = self.h.origin_ref()
        self.h.ov.store.set_cooldown("claude", self.h.clock + 3600)
        self.h.run(max_steps=1)
        self.assertEqual(set(self.h.calls), {("codex", "implement")})
        self.assertIn("does not review", self.h.notices())
        self.assertEqual(self.h.origin_ref(), head)

    def test_no_review_on_the_command_line_wins_for_that_run(self) -> None:
        self.assertEqual(self.post("team", review=True)[0], 200)
        self.h.ov.no_review = True
        self.h.run(max_steps=1)
        self.assertEqual(self.h.review_calls(), [])

    def test_somebody_has_to_build_and_to_review(self) -> None:
        self.assertEqual(self.choose(claude="r", codex="r", antigravity="r")[0], 400)
        self.assertEqual(self.choose(claude="b", codex="b", antigravity="b")[0], 400)
        self.assertEqual(self.choose(nobody="b")[0], 400)
        self.assertEqual(self.post("team", jobs={"claude": {"build": "no"}})[0], 400)
        self.assertFalse(self.get("overview")["team"]["chosen"])
        self.assertEqual(self.post("team", review=False)[0], 200)
        self.assertEqual(self.choose(claude="b", codex="b", antigravity="b")[0], 200)
        self.assertEqual(self.post("team", review=True)[0], 400)
        self.assertEqual(self.post("team", reset=True)[0], 200)
        self.assertEqual((self.get("overview")["team"]["chosen"], self.get("overview")["team"]["review"]), (False, True))

    def test_a_damaged_choice_is_no_choice(self) -> None:
        self.assertEqual(self.post("team", review=False)[0], 200)
        path = next((self.root / "state").rglob(TEAM_NAME))
        for text in ("{", "[]", json.dumps({"review": "off", "spared": {"claude": "build", "codex": ["shell"]}})):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(load_team(self.h.repo), Team(), text)


class TestModelAndEffort(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.clis = ScriptedClis(self.root)
        self.open_panel(self.clis.repo)

    def test_the_choice_reaches_the_command_of_the_agent(self) -> None:
        self.assertEqual(self.post("tune", agent="claude", role="review", model="opus", effort="max")[0], 200)
        row = next(r for r in self.get("about", agent="claude")["roles"] if r["role"] == "review")
        self.assertEqual((row["model"], row["effort"], row["tuned"]), ("opus", "max", True))
        self.clis.overseer().ask("Look at it", role="review", forced_provider="claude", forced_reason="test")
        argv = self.clis.argv_of("claude")[-1]
        self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]), ("opus", "max"))
        self.assertEqual(self.post("tune", agent="claude", role="*", model="", effort="")[0], 200)
        self.assertFalse(any(r["tuned"] for r in self.get("about", agent="claude")["roles"]))

    def test_what_comes_from_the_account_can_be_left_out_of_the_project(self) -> None:
        account = self.clis.home / ".claude"
        for path, plugins in ((account / "settings.json", {"bells@market": True, "lamps@market": True, "old@market": False}), (self.clis.repo / ".claude" / "settings.json", {"lamps@market": True})):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"enabledPlugins": plugins}), encoding="utf-8")
        self.assertEqual([(x["id"], x["on"]) for x in self.get("about", agent="claude")["extras"]], [("bells@market", True), ("account", True)])  # what the project asks for stays
        self.assertEqual(self.get("about", agent="codex")["extras"], [])
        self.turn()
        self.assertNotIn("--settings", self.clis.argv_of("claude")[-1])
        for extra in ("bells@market", "account"):
            self.assertEqual(self.post("extra", agent="claude", id=extra, on=False)[0], 200)
        self.assertEqual([x["on"] for x in self.get("about", agent="claude")["extras"]], [False, False])
        self.assertEqual(self.post("team", reset=True)[0], 200)  # it is not about who does what
        self.turn()
        argv = self.clis.argv_of("claude")[-1]
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), {"enabledPlugins": {"bells@market": False}, "disableClaudeAiConnectors": True})
        self.assertEqual(self.post("extra", agent="claude", id="bells@market", on=True)[0], 200)
        self.turn()
        argv = self.clis.argv_of("claude")[-1]
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), {"disableClaudeAiConnectors": True})
        for body in ({"id": "lamps@market", "on": False}, {"id": "account", "on": "no"}, {"id": "", "on": True}):
            self.assertEqual(self.post("extra", agent="claude", **body)[0], 400, body)
        self.assertEqual(self.post("extra", agent="codex", id="account", on=False)[0], 400)

    def turn(self) -> None:
        self.clis.overseer().ask("Look at it", role="review", forced_provider="claude", forced_reason="test")

    def test_what_does_not_exist_is_refused(self) -> None:
        for body in ({"role": "review", "effort": "absurd"}, {"role": "review", "model": "gpt"}, {"role": "boss", "effort": "low"}):
            self.assertEqual(self.post("tune", agent="claude", **body)[0], 400, body)
        self.assertEqual(live.load_tuning(self.clis.repo), {})

    def test_one_turn_when_nothing_runs(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": f"{self.clis.bin}{os.pathsep}{system_path()}"}):
            self.assertEqual(self.post("send", agent="codex", role="chat", text="How many lamps?", mode="next"), (200, {"result": "started"}))
            self.assertTrue(wait_for(lambda: any("How many lamps?" in " ".join(argv) for argv in self.clis.argv_of("codex")), 30))
            self.assertTrue(wait_for(lambda: not self.get("overview")["running"], 30))

    def test_that_turn_imports_nothing_from_the_repository(self) -> None:
        with mock.patch.object(tell.subprocess, "Popen") as popen:
            popen.return_value.stdin = mock.MagicMock()
            tell.start(self.clis.repo, "codex", "", "hi")
        self.assertEqual(pathlib.Path(popen.call_args.kwargs["cwd"]), pathlib.Path(tell.__file__).resolve().parents[1])


class TestAbout(unittest.TestCase):
    def test_skills_instructions_and_models(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            home, repo = root / "home", root / "repo"
            for path, text in (
                (home / ".claude/skills/lamps/SKILL.md", "---\nname: lamps\ndescription: >\n  How lamps\n  are drawn.\n---\n# Lamps\n"),
                (repo / ".claude/skills/bay/SKILL.md", "# no front matter\n"), (repo / "CLAUDE.md", "Be brief.\n"), (repo / "AGENTS.md", "Be kind.\n"),
                (home / ".codex/config.toml", 'model = "a"\n[profiles.x]\nmodel = "b"\n'),
                (home / ".codex/models_cache.json", json.dumps({"models": [{"slug": s, "visibility": v, "supported_reasoning_levels": [{"effort": e} for e in levels]} for s, v, levels in (("a", "list", ["low", "high"]), ("b", "list", ["low"]), ("c", "hide", []))]})),
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            config, env = OverseerConfig(repo_root=repo), {"HOME": str(home), "PATH": "/nonexistent"}
            with mock.patch.dict(os.environ, env):
                self._check(repo, config, env)

    def _check(self, repo: pathlib.Path, config: OverseerConfig, env: Dict[str, str]) -> None:
        skills = {s.title: s.summary for s in skills_of("claude", config, env)}
        self.assertEqual(skills["lamps"], "How lamps are drawn.")
        self.assertIn("bay", skills)
        self.assertIn(repo / "CLAUDE.md", [pathlib.Path(t.path) for t in instructions_of("claude", config, env)])
        self.assertIn(repo / "AGENTS.md", [pathlib.Path(t.path) for t in instructions_of("codex", config, env)])
        self.assertEqual([(m["id"], m["efforts"]) for m in models_of("codex", config, env)], [("", ["low", "high"]), ("a", ["low", "high"]), ("b", ["low"])])


if __name__ == "__main__":
    unittest.main()
