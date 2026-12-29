"""Alerts: who gets them, what goes through the push service of a browser (nothing to read), and what is worth one."""

from __future__ import annotations

import base64
import json
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, List, Tuple
from unittest import mock

from overseer import alerts, panel
from overseer.alerts import Alerts, CannotAlert, is_push_service

from .helpers import Harness, implement_then_approve
from .test_panel import PanelCase

HERE = "https://fcm.googleapis.com/fcm/send/abc"
SECRET = "s" * 22
TELL = Alerts.tell


def plain(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


class AlertCase(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.sent: List[Tuple[str, Dict[str, str]]] = []
        self.status = 201
        self.alerts = Alerts(self.post_there)

    def post_there(self, endpoint: str, headers: Dict[str, str]) -> int:
        self.sent.append((endpoint, headers))
        return self.status


class TestDevices(AlertCase):
    def test_the_browser_names_its_push_service(self) -> None:
        for endpoint, known in (
            (HERE, True), ("https://updates.push.services.mozilla.com/wpush/v2/x", True), ("https://web.push.apple.com/x", True), ("https://wns2-am3p.notify.windows.com/w/?token=x", True),
            ("https://ap1.push.maker-of-phones.example/v1/send/x", True), ("https://push.example:8090/x", True),
            ("http://fcm.googleapis.com/x", False), ("https://fcm.googleapis.com@evil.example/x", False), ("https://@push.example/x", False), ("https://127.0.0.1/x", False), ("https://[::1]/x", False),
            ("https://localhost/x", False), ("https://router/x", False), ("https://push.example:x/", False), ("https://[", False), ("", False), (HERE + "x" * 3000, False),
        ):
            with self.subTest(endpoint=endpoint[:60]):
                self.assertEqual(is_push_service(endpoint), known)
                if not known:
                    self.assertRaises(CannotAlert, self.alerts.add, endpoint, SECRET)
        self.assertFalse(self.alerts.wanted)

    def test_the_disk_has_no_secret_and_the_key_is_only_for_the_user(self) -> None:
        self.alerts.add(HERE, SECRET)
        self.alerts.public_key()
        kept = self.root / "state" / "overseer"
        self.assertNotIn(SECRET, (kept / alerts.ALERTS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((kept / alerts.KEY_NAME).stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.alerts.knows(SECRET), self.alerts.knows("other"), self.alerts.knows("")), (True, False, False))
        self.assertRaises(CannotAlert, self.alerts.add, HERE, "short")

    def test_the_same_device_counts_once_and_the_list_has_an_end(self) -> None:
        for n in (1, 1, *range(2, 20)):
            self.alerts.add(f"{HERE}{n}", SECRET)
        self.assertEqual(self.alerts.tell("x", "y"), alerts.MAX_DEVICES)
        self.assertEqual(len({endpoint for endpoint, _ in self.sent}), alerts.MAX_DEVICES)

    def test_a_device_that_left_is_forgotten(self) -> None:
        self.alerts.add(HERE, SECRET)
        with mock.patch.object(alerts, "NEW_WAITS", ()):
            for status, stays in ((500, True), (429, True), (410, False)):
                self.status = status
                self.assertEqual(self.alerts.tell("x", "y"), 0)
                self.assertEqual(self.alerts.wanted, stays, status)

    def test_a_new_device_gets_time_to_be_known(self) -> None:
        waited: List[float] = []
        says = [410, 404, 201]
        self.alerts._post = lambda endpoint, headers: says.pop(0)
        self.alerts.add(HERE, SECRET)
        with mock.patch.object(alerts.time, "sleep", lambda seconds: waited.append(seconds) if seconds >= 1 else None):  # openssl is waited for too
            self.assertEqual(self.alerts.tell("x", "y", only=HERE), 1)
            self.assertEqual((waited, says, self.alerts.wanted), ([2.0, 4.0], [], True))
            says += [410] * 4
            self.assertRaisesRegex(CannotAlert, "turn them on again", self.alerts.tell, "x", "y", only=HERE)
            self.assertEqual((waited[2:], says, self.alerts.wanted), ([2.0, 4.0, 8.0], [], False))
            # One that was there for long has left
            self.alerts.add(HERE, SECRET)
            says += [410, 201]
            with mock.patch.object(alerts.time, "time", lambda now=time.time() + alerts.NEW_SECONDS + 5: now):
                self.assertEqual(self.alerts.tell("x", "y"), 0)
            self.assertEqual((waited[5:], says, self.alerts.wanted), ([], [201], False))

    def test_a_test_says_what_went_wrong(self) -> None:
        self.assertRaisesRegex(CannotAlert, "are off", self.alerts.tell, "x", "y", only=HERE)
        self.alerts.add(HERE, SECRET)
        self.status = 403
        self.assertRaisesRegex(CannotAlert, "fcm.googleapis.com, refused the alert .status 403", self.alerts.tell, "x", "y", only=HERE)

    def test_nothing_in_the_network_of_the_user_is_written_to(self) -> None:
        def leads_to(*addresses: str) -> Any:
            return mock.patch.object(alerts.socket, "getaddrinfo", return_value=[(0, 0, 0, "", (address, 0)) for address in addresses])

        there, opened = "https://push.example/x", mock.MagicMock()
        opened.return_value.open.return_value.__enter__.return_value.status = 201
        self.alerts = Alerts()
        self.alerts.add(there, SECRET)
        with mock.patch.object(alerts.urllib.request, "build_opener", opened):
            for address in ("127.0.0.1", "192.168.1.1", "10.0.0.2", "169.254.169.254", "100.101.1.2", "::1", "fe80::1%en0", "fd00::1"):
                with self.subTest(address=address), leads_to("142.250.1.95", address):
                    self.assertRaisesRegex(CannotAlert, "push.example, is not on the internet", self.alerts.tell, "x", "y", only=there)
            with mock.patch.object(alerts.socket, "getaddrinfo", side_effect=OSError("no such name")):
                self.assertRaisesRegex(CannotAlert, "push.example, could not be reached: no such name", self.alerts.tell, "x", "y", only=there)
            opened.assert_not_called()
            with leads_to("142.250.1.95", "2a00:1450:4001::5f"):
                self.assertEqual(self.alerts.tell("x", "y", only=there), 1)
            # The known ones need no look: with some proxies their names lead nowhere
            self.alerts.add(HERE, SECRET)
            with leads_to("198.18.0.4"):
                self.assertEqual(self.alerts.tell("x", "y", only=HERE), 1)
        self.assertTrue(self.alerts.wanted)

    def test_a_damaged_file_has_no_devices(self) -> None:
        self.alerts.add(HERE, SECRET)
        path = self.root / "state" / "overseer" / alerts.ALERTS_NAME
        for text in ("{", "[]", '{"devices": 3}', '{"devices": [3, {"endpoint": 3}, {"endpoint": "x"}]}'):
            path.write_text(text, encoding="utf-8")
            self.assertEqual((self.alerts.wanted, self.alerts.knows(SECRET)), (False, False))


class TestWhatIsSent(AlertCase):
    def test_nothing_of_the_project_goes_through_the_service(self) -> None:
        self.alerts.add(HERE, SECRET)
        self.assertEqual(self.alerts.tell("Harbor: your call", "Which lamp?", "the-id-of-harbor"), 1)
        endpoint, headers = self.sent[0]
        token = headers["Authorization"].split("t=")[1].split(",")[0]
        everything = " ".join([endpoint, *headers, *headers.values(), *(plain(p).decode("latin-1") for p in token.split("."))])
        for word in ("Harbor", "lamp", "the-id-of-harbor", SECRET, str(self.root), pathlib.Path.home().name):
            self.assertNotIn(word, everything)
        self.assertEqual(self.alerts.last()["text"], "Which lamp?")

    def test_the_message_itself_is_empty(self) -> None:
        asked: List[Any] = []

        class Reply:
            status = 201
            __enter__ = lambda self: self  # noqa: E731
            __exit__ = lambda self, *_: None  # noqa: E731

        def opener(*_handlers: Any) -> Any:
            return mock.Mock(open=lambda request, timeout: asked.append(request) or Reply())

        with mock.patch.object(alerts.urllib.request, "build_opener", opener):
            self.assertEqual(alerts._post(HERE, {"TTL": "1"}), 201)
        self.assertEqual((asked[0].data, asked[0].get_method(), asked[0].headers["User-agent"]), (b"", "POST", "overseer"))

    def test_it_is_signed_as_the_services_want(self) -> None:
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("openssl is not on this computer")
        self.alerts.add(HERE, SECRET)
        public = plain(self.alerts.public_key())
        self.assertEqual((len(public), public[:1]), (65, b"\x04"))
        for _ in range(4):  # a number of the signature may begin with zeros, or need one in front
            self.alerts.tell("x", "y")
            head, claims, signature = self.sent[-1][1]["Authorization"].split("t=")[1].split(",")[0].split(".")
            self.assertEqual(json.loads(plain(head)), {"typ": "JWT", "alg": "ES256"})
            self.assertEqual({k: v for k, v in json.loads(plain(claims)).items() if k != "exp"}, {"aud": "https://fcm.googleapis.com", "sub": "https://overseer.example"})
            raw = plain(signature)
            self.assertEqual(len(raw), 64)
            numbers = [part.lstrip(b"\0") for part in (raw[:32], raw[32:])]
            coded = b"".join(b"\x02" + bytes([len(n)]) + n for n in ((b"\0" + p if p[0] & 0x80 else p) for p in numbers))
            with tempfile.TemporaryDirectory() as td:
                (pathlib.Path(td) / "sig").write_bytes(b"\x30" + bytes([len(coded)]) + coded)
                done = subprocess.run([openssl, "dgst", "-sha256", "-prverify", str(self.root / "state" / "overseer" / alerts.KEY_NAME), "-signature", str(pathlib.Path(td) / "sig")], input=f"{head}.{claims}".encode(), capture_output=True, check=False)
            self.assertIn(b"Verified OK", done.stdout, done.stderr)


class TestNews(unittest.TestCase):
    def setUp(self) -> None:
        self.told: List[Tuple[Any, ...]] = []
        self.hushed: List[Tuple[Any, ...]] = []  # without a sound
        self.alerts = Alerts()
        self.alerts._save = lambda devices: None  # type: ignore[method-assign]
        self.alerts.tell = self.tell  # type: ignore[method-assign]
        self.eye = alerts.Watch(self.alerts)
        self.now, self.awake = 1000.0, True
        clock = mock.patch.object(alerts.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def tell(self, title: str, text: str, project: str = "", *, only: str = "", of: Any = None, quiet: bool = False) -> int:
        self.alerts._items, self.alerts._said = of or [], {"title": title, "text": text, "project": project, "at": self.alerts._said["at"] if quiet else self.now, "quiet": quiet}
        if quiet:
            self.hushed.append((title, text, project))
            return 1
        self.told.append((title, text, project))
        if self.awake:
            self.alerts._asked["phone"] = self.now
        return 1

    def test_an_answer_of_an_agent_is_told_once(self) -> None:
        self.look(replies={"1": ("Codex", "It is blue.")})
        self.assertEqual(self.look(replies={"1": ("Codex", "It is blue."), "2": ("Claude", "It rings at midnight.")})[0][:2], ("Bay: Claude answered you", "It rings at midnight."))
        self.assertEqual(self.look(replies={"1": ("Codex", "It is blue."), "2": ("Claude", "It rings at midnight.")}), [])

    def seen(self, **what: Any) -> Dict[str, Any]:
        return {"name": "Bay", "running": True, "ended": "", "decisions": {}, "stuck": "", **what}

    def look(self, **what: Any) -> List[Tuple[Any, ...]]:
        """What is told at a look 5 seconds after the last one."""
        self.now += 5
        self.told.clear()
        self.eye.look({"p": self.seen(**what)})
        return list(self.told)

    def test_what_was_there_at_the_first_look_is_no_news(self) -> None:
        self.assertEqual(self.look(decisions={"a": "Which?"}, stuck="x"), [])
        self.assertEqual(self.look(decisions={"a": "Which?"}, stuck="x"), [])

    def test_decisions_the_end_and_a_run_that_looks_stuck(self) -> None:
        self.look(decisions={"a": "Which?"})
        self.assertEqual(self.look(decisions={"a": "Which?", "b": "How?", "c": "When?"}), [("Bay: your call", "How?, and 1 more", "p")])
        self.assertEqual(self.look(stuck="Quiet."), [("Bay: this may be stuck", "Quiet.", "p")])
        self.assertEqual(self.look(stuck="Quiet."), [])
        self.assertEqual(self.look(running=False, ended="goal completed"), [("Bay: the run ended", "goal completed", "p")])
        self.assertEqual(self.look(), [])

    def test_what_the_user_did_is_no_news_to_them(self) -> None:
        for ended in ("Paused, as you asked", "The run ends here, as you asked"):
            self.look()
            self.assertEqual(self.look(running=False, ended=ended), [], ended)

    def test_a_question_is_told_once(self) -> None:
        self.look()
        self.assertEqual(len(self.look(decisions={"beam/1": "Which beam?"})), 1)
        self.assertEqual(self.look(stories={"beam/1": "Light the pier: Which beam?"}), [])  # its turn ended, and the story waits for it
        self.assertEqual(self.look(stories={"beam/1": "Light the pier: Which beam?"}, decisions={"beam/1": "Which beam?"}), [])
        self.assertEqual(self.look(), [])  # it has its answer
        self.assertEqual(len(self.look(stories={"beam/1": "Light the pier: Which beam?"})), 1)  # and is asked again
        self.look(decisions={"rope/1": "Which rope?"})
        self.look()  # the checkout is on a branch that does not have it
        self.assertEqual(self.look(decisions={"rope/1": "Which rope?"}), [])
        self.look(answered=["rope/1"])
        self.assertEqual(len(self.look(decisions={"rope/1": "Which rope?"})), 1)

    def test_what_was_dealt_with_elsewhere_goes_from_the_phone(self) -> None:
        self.alerts._devices = lambda: [{"endpoint": HERE, "secret": alerts.digest_of(SECRET)}]  # type: ignore[method-assign]
        nothing = (alerts.NOTHING["title"], alerts.NOTHING["text"], "")
        self.look()
        self.look(decisions={"a": "Which?", "b": "How?"})
        self.alerts.ask(SECRET)
        self.look(decisions={"b": "How?"}, answered=["a"])
        self.assertEqual(self.hushed, [("Bay: your call", "How?", "p")])
        self.assertTrue((self.alerts.ask(SECRET) or {})["quiet"])
        self.look()  # the checkout is on a branch that does not have it: the question still stands
        self.assertEqual(len(self.hushed), 1)
        self.look(answered=["b"])
        self.assertEqual(self.hushed[1:], [nothing])
        self.assertEqual((self.alerts.ask(SECRET) or {})["over"], True)
        self.look(running=False, ended="x")  # that is no question: who comes to the panel has seen it
        self.look(running=False, ended="x")
        self.assertEqual(len(self.hushed), 2)
        self.alerts.is_here(0)
        self.look(running=False, ended="x")
        self.look(running=False, ended="x")
        self.assertEqual(self.hushed[2:], [nothing])

    def test_nobody_is_called_who_is_at_the_panel(self) -> None:
        self.look()
        self.alerts.is_here(3)
        self.assertEqual(self.look(decisions={"a": "Which?", "b": "How?"}), [])
        self.assertEqual(self.look(decisions={"b": "How?"}, answered=["a"]), [])
        self.now += alerts.AWAY_SECONDS
        self.assertEqual(self.look(decisions={"b": "How?"}, answered=["a"]), [("Bay: your call", "How?", "p")])  # they left without an answer
        self.alerts.is_here(0)
        self.look(decisions={"b": "How?"}, running=False, ended="goal completed")
        self.alerts.is_here(0)  # so they saw that it ended
        self.now += alerts.AWAY_SECONDS
        self.assertEqual(self.look(decisions={"b": "How?"}, running=False, ended="goal completed"), [])
        self.alerts.is_here(alerts.AWAY_SECONDS - 10)
        self.look(decisions={"b": "How?"})
        self.assertEqual(self.look(decisions={"b": "How?"}, running=False, ended="x"), [("Bay: the run ended", "x", "p")])  # they had left just before

    def test_a_project_that_cannot_be_read_for_a_moment_loses_nothing(self) -> None:
        self.look()
        self.eye.look({})
        self.assertEqual(self.look(decisions={"a": "Which?"}), [("Bay: your call", "Which?", "p")])

    def test_a_phone_that_wakes_late_hears_how_it_is_by_then(self) -> None:
        self.alerts._devices = lambda: [{"endpoint": HERE, "secret": alerts.digest_of(SECRET)}]  # type: ignore[method-assign]
        self.awake = False
        self.look()
        self.look(decisions={"a": "Which?", "b": "How?"})
        self.look(decisions={"b": "How?"}, answered=["a"])
        self.assertEqual((self.alerts.ask(SECRET) or {})["text"], "How?")
        self.assertEqual(self.alerts.took(HERE), 5)
        self.look(answered=["a", "b"])
        self.assertEqual(self.alerts.ask(SECRET), {**alerts.NOTHING, "at": self.now - 10})
        self.assertEqual(self.alerts.took(HERE), 5)  # the first time that it asks is when it woke up
        # A service keeps one message for a phone that is off, so the next one has all that it missed
        self.look(decisions={"c": "When?"})
        self.assertEqual(self.look(decisions={"c": "When?"}, running=False, ended="x"), [("2 things need you", "Bay: your call · Bay: the run ended", "")])

    def test_several_at_once_are_one_alert(self) -> None:
        told: List[Tuple[Any, ...]] = []
        looks = iter([{"p": self.seen(), "q": self.seen(name="Sea")}, {"p": self.seen(running=False, ended="x"), "q": self.seen(name="Sea", stuck="Quiet.")}, {"p": self.seen(running=False, ended="x"), "q": self.seen(name="Sea", decisions={"a": "Which?"})}])
        stop = threading.Event()

        def look() -> Dict[str, Any]:
            try:
                return next(looks)
            except StopIteration:
                stop.set()
                raise

        def tell(items: List[alerts.Item]) -> int:
            told.append(alerts.in_words(items))
            raise OSError("no network")  # one that fails must not end the ones after it

        with mock.patch.object(alerts, "LOOK_SECONDS", 0.01):
            alerts.watch(look, mock.Mock(wanted=True, tell_of=tell, here=0.0), stop)
        self.assertEqual([t[0] for t in told], ["2 things need you", "Sea: your call"])
        self.assertEqual(told[1][2], "q")


class TestInThePanel(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_panel(Harness(self.root, implement_then_approve).repo)

    def test_a_browser_turns_them_on_and_asks_what_happened(self) -> None:
        self.assertEqual(self.ask("/api/alert", X_Overseer_Token="", X_Overseer_Alert=SECRET)[0], 403)
        self.assertEqual(len(plain(self.get("alerts")["key"])), 65)
        with mock.patch.object(alerts, "_post", return_value=201):
            self.assertEqual(self.post("alerts", action="on", endpoint=HERE, secret=SECRET)[0], 200)
            panel_alerts = Alerts()
            self.assertTrue(panel_alerts.knows(SECRET))
        self.assertEqual(self.ask("/api/alert", X_Overseer_Token="", X_Overseer_Alert=SECRET), (200, b"{}"))
        self.assertEqual(self.ask("/api/alert", X_Overseer_Token="", X_Overseer_Alert="x" * 22)[0], 403)
        self.assertEqual(self.ask("/api/overview?project=" + self.id, X_Overseer_Token="", X_Overseer_Alert=SECRET)[0], 403)  # it opens nothing else
        self.assertEqual(self.post("alerts", action="off", endpoint=HERE, secret="")[0], 200)
        self.assertEqual(self.ask("/api/alert", X_Overseer_Token="", X_Overseer_Alert=SECRET)[0], 403)

    @staticmethod
    def taken(given: Alerts, title: str, text: str, project: str = "", *, only: str = "", of: Any = None) -> int:
        """A push service that takes everything."""
        given._post = lambda endpoint, headers: 201
        return TELL(given, title, text, project, only=only)

    def test_a_device_that_wakes_is_told_from_one_that_does_not(self) -> None:
        other = HERE + "-other"
        for endpoint, secret in ((HERE, SECRET), (other, "o" * 22)):
            self.assertEqual(self.post("alerts", action="on", endpoint=endpoint, secret=secret)[0], 200)
        with mock.patch.object(Alerts, "tell", autospec=True, side_effect=self.taken):
            began = self.post("alerts", action="test", endpoint=HERE, secret=SECRET)[1]["at"]

        def asked(endpoint: str) -> float:
            return self.post("alerts", action="asked", endpoint=endpoint, secret="")[1]["at"]

        self.assertEqual((asked(HERE), asked(other)), (0, 0))  # the service took it, and nothing woke up
        self.assertEqual(self.ask("/api/alert", X_Overseer_Token="", X_Overseer_Alert="x" * 22)[0], 403)
        self.assertEqual((asked(HERE), asked(other)), (0, 0))
        self.assertIn(b"Alerts work", self.ask("/api/alert", X_Overseer_Token="", X_Overseer_Alert=SECRET)[1])
        self.assertGreaterEqual(asked(HERE), began)
        self.assertEqual((asked(other), asked("https://push.example/nobody")), (0, 0))
        self.assertLess(self.post("alerts", action="asked", endpoint=HERE, secret="")[1]["took"], 30)
        self.assertIsNone(self.post("alerts", action="asked", endpoint=other, secret="")[1]["took"])

    def test_a_page_says_that_somebody_is_there(self) -> None:
        with mock.patch.object(Alerts, "is_here") as here:
            self.ask("/api/projects", X_Overseer_Touched="12")
            self.ask("/api/projects", X_Overseer_Touched="-1")
            self.ask("/api/projects")
            self.ask("/api/projects", X_Overseer_Token="", X_Overseer_Touched="1")
        self.assertEqual([call.args for call in here.call_args_list], [(12.0,)])

    def test_what_is_refused(self) -> None:
        self.assertEqual(self.post("alerts", action="on", endpoint="https://127.0.0.1/x", secret=SECRET)[0], 409)
        self.assertEqual(self.post("alerts", action="test", endpoint=HERE, secret="")[0], 409)
        self.assertEqual(self.post("alerts", action="shout", endpoint=HERE, secret="")[0], 400)
        self.assertEqual(self.ask("/api/alerts", {"action": "on", "endpoint": HERE, "secret": SECRET}, X_Overseer_Token="")[0], 403)

    def test_a_look_at_a_project(self) -> None:
        seen = panel.Project(self.repo).seen()
        self.assertEqual((seen["running"], seen["decisions"], seen["stuck"]), (False, {}, ""))
        (self.repo / ".overseer").mkdir(exist_ok=True)
        (self.repo / ".overseer" / "decisions.json").write_text(json.dumps([{"id": "pier", "title": "Colour?"}]), encoding="utf-8")
        self.assertEqual(list(panel.Project(self.repo).seen()["decisions"].values()), ["Colour?"])


if __name__ == "__main__":
    unittest.main()
