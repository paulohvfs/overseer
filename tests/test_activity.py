"""What the panel reads in the log of a turn: the steps, what they are, and the turn in plain words."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from overseer.activity import TurnLog, assets_of, chapters_of, files_of, headline, summarize
from overseer.commands import kind_of, label_of, parts_of, unwrap_command

CODEX = """OpenAI Codex v0.179.0
session id: 01a2adb9-31c1-7a30-9f58-c4e93bb48480
user
exec the plan
codex
I will read
the plan first.
exec
/bin/zsh -lc "cat docs/plan.md
sed -n '1,9p' notes.md" in /r
 succeeded in 120ms:
exec
codex
exec
/bin/zsh -lc 'python3 -m unittest' in /r
 exited 1 in 2.5s:
FAILED
file update:
M src/main.py
exec
/bin/zsh -lc 'rg -n lamp' in /r
"""


class TestKinds(unittest.TestCase):
    def test_a_chain_is_the_strongest_of_its_parts(self) -> None:
        for command, kind in (
            ("cat a.txt; bash .claude/scripts/verificar", "test"),
            ("X=1 timeout 60 python3 -m unittest", "test"),
            ("rg 'make test' src | head", "search"),
            ("echo 'rm x'; ls", "read"),
            ("f=$(git rev-parse HEAD); git log -3", "read"),
            ("git -C /x status", "read"),
            ("cd a && git commit -m 'run pytest; now'", "git"),
            ("git status && git push", "git"),
            ("cat > x.py <<'E'\nrm -rf a\nE", "edit"),
            ("for f in *.py; do sed -i '' s/a/b/ $f; done", "edit"),
            ("apply_patch <<'E'\n*** Begin Patch\n*** Update File: a.py\nE", "edit"),
            ("npm run build", "build"),
            ("T=/tmp/x; rm -rf $T; cat notes.md", "read"),
            ("cat > /tmp/draw.py <<'E'\nx\nE", "run"),
            ("cp /tmp/new.svg art/new.svg", "edit"),
            ("curl -s http://x", "web"),
            ("./tool --now", "run"),
            ("cd /somewhere", "run"),
        ):
            with self.subTest(command=command):
                self.assertEqual(kind_of("Bash", command), kind)
        self.assertEqual([kind_of(tool, "") for tool in ("Read", "Edit", "Agent", "Skill", "Unheard")], ["read", "edit", "agent", "skill", "run"])

    def test_the_text_of_a_here_document_is_no_command(self) -> None:
        self.assertEqual(parts_of("cat > a <<E\nrm b\nE"), ["cat > a <<E"])
        self.assertEqual(parts_of("a 'x; y' && b \"p | q\" | c\\;d"), ["a 'x; y'", 'b "p | q"', "c\\;d"])

    def test_labels(self) -> None:
        for command, label in (
            ("cat docs/a.md docs/b.md | head", "Reading a.md and b.md"),
            ("rg -n '^RESULT|\\bHEAD\\b|x|third' logs", "Searching for RESULT, HEAD and 1 more"),
            ("git log -3", "Reading the git history"),
            ("bash .claude/scripts/verificar", "Running verificar"),
            ("rm old.txt", "Removing old.txt"),
            ("cd a && python3 - <<'E'\nimport re\nE", "Running a Python script"),
            ("python3 - <<'E' import re def sub(p):", "Running a Python script"),
            ("node -e 'x()'", "Running a Node script"),
            ("python3 -m http.server", "Running python3 -m http.server"),
            ("venv/bin/python -B tests/test_fog.py > \"$d/fog.log\" 2>&1", "Running test_fog.py"),
            ("python3 -B - <<'E'", "Running a Python script"),
            ("./draw 'a > b'", "Running draw 'a > b'"),
            ("pytest -q", "Running test suite"),
            ("make test", "Running test suite"),
            ("make", "Building project"),
            ("cat *.test.js", "Looking around"),
            ("", "Running a command"),
        ):
            with self.subTest(command=command):
                self.assertEqual(label_of(command), label)

    def test_the_command_that_a_shell_was_given(self) -> None:
        for raw, command in (
            ('/bin/zsh -lc "rg -n \\"a b\\" src" in /tmp/repo', 'rg -n "a b" src'),
            ('/bin/zsh -lc "echo \\"one\\" \\$HOME', 'echo "one" $HOME'),  # the first line of more
            ("/bin/bash -lc 'echo one", "echo one"),
            ("/bin/bash -lc ls in /tmp/repo", "ls"),
            ("git status", "git status"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(unwrap_command(raw), command)


class LogCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = pathlib.Path(td.name).resolve()
        self.path = self.root / "turn-1-codex-out.md.log"

    def read(self, text: str, provider: str) -> TurnLog:
        self.path.write_text(text, encoding="utf-8")
        log = TurnLog(self.path, provider)
        log.refresh()
        return log


class TestTurnLog(LogCase):
    def test_codex(self) -> None:
        log = self.read(CODEX, "codex")
        self.assertEqual(log.session, "01a2adb9-31c1-7a30-9f58-c4e93bb48480")
        self.assertEqual([(e["kind"], e.get("ok"), bool(e.get("running"))) for e in log.entries],
                         [("say", None, False), ("read", True, False), ("test", False, False), ("edit", None, False), ("search", None, True)])
        self.assertEqual(log.entries[0]["label"], "I will read the plan first.")
        self.assertEqual((log.entries[2]["exit"], log.entries[2]["seconds"]), (1, 2.5))
        self.assertIn("notes.md", log.entries[1]["command"])

    def test_it_follows_a_log_that_grows_in_the_middle_of_a_line(self) -> None:
        log = self.read(CODEX[:200], "codex")
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(CODEX[200:])
        log.refresh()
        self.assertEqual([e["label"] for e in log.entries], [e["label"] for e in self.read(CODEX, "codex").entries])

    def test_the_details_of_a_step(self) -> None:
        def step(**told: object) -> str:
            return f"· {json.dumps(told)}\n"

        log = self.read(
            "session id: s\n◦ Now the tests\n▸ Run them\n" + step(id="1", at="2026-12-25T10:00:00Z", tool="Bash", command="pytest -q")
            + step(id="1", at="2026-12-25T10:00:07Z", ok=False) + "▸ Editing a.py\n" + step(id="2", at="2026-12-25T10:00:09Z", tool="Edit", path="/r/a.py") + "· {broken\n",
            "claude",
        )
        said, tests, edit = log.entries
        self.assertEqual((tests["label"], tests["kind"], tests["command"], tests["ok"], tests["seconds"]), ("Run them", "test", "pytest -q", False, 7.0))
        self.assertEqual((edit["kind"], edit["path"], edit["running"]), ("edit", "/r/a.py", True))
        self.assertEqual(said["label"], "Now the tests")

    def test_a_log_that_is_gone_is_no_error(self) -> None:
        log = TurnLog(self.root / "none.md.log", "codex")
        log.refresh()
        self.assertEqual(log.entries, [])


class TestInWords(LogCase):
    def test_summary(self) -> None:
        story = summarize(self.read(CODEX, "codex").entries, running=True)
        self.assertEqual(story["sentences"], ["So far it looked things up twice, edited main.py and ran the checks once.", "1 step did not work: Running test suite."])
        self.assertEqual((story["now"]["kind"], story["said"], story["files"]), ("search", "I will read the plan first.", ["src/main.py"]))
        self.assertEqual(summarize([], running=False)["sentences"], [])

    def test_what_an_agent_says_keeps_its_paragraphs_and_loses_what_is_for_overseer(self) -> None:
        log = TurnLog(pathlib.Path("none.log"), "claude")
        log._say("The flame is in.\n\n- Nine drawings\n- `docs/art.md`\nOVERSEER_NEXT: DONE")
        log._say("One line\nthat goes on.")
        self.assertEqual([(e["label"], e.get("text")) for e in log.entries], [("The flame is in. - Nine drawings - `docs/art.md`", "The flame is in.\n\n- Nine drawings\n- `docs/art.md`"), ("One line that goes on.", None)])

    def test_chapters_put_steps_under_what_was_said(self) -> None:
        chapters = chapters_of(self.read(CODEX, "codex").entries)
        self.assertEqual([(c["said"], len(c["steps"])) for c in chapters], [("I will read the plan first.", 4)])
        parts = "It is in.\n\n- Nine drawings"
        self.assertEqual(chapters_of([{"kind": "say", "n": 1, "label": "It is in. - Nine drawings", "text": parts}])[0]["said"], parts)

    def test_chapters_have_what_the_user_said_where_the_agent_read_it(self) -> None:
        log = TurnLog(pathlib.Path("none.log"), "claude")
        for line in ("◦ I begin.", "▸ $ make bells", '· {"heard": "m1", "at": "2026-12-26T18:16:58Z"}', '· {"reply": "Two rings.", "kind": "reply", "number": 1}', "▸ $ make test", "◦ It rings."):
            log._take_marked(line)
        chapters = chapters_of(log.entries)
        self.assertEqual([(c["kind"], c["said"], c.get("id"), len(c["steps"])) for c in chapters], [("say", "I begin.", None, 1), ("you", "", "m1", 0), ("reply", "Two rings.", None, 1), ("say", "It rings.", None, 0)])
        self.assertEqual([c["said"] for c in chapters_of(log.entries, "It rings.\nOVERSEER_NEXT: DONE")], ["I begin.", "", "Two rings."])

    def test_headline(self) -> None:
        self.assertEqual(headline("Codex", "review", authors=["claude", "codex"]), "Codex is reviewing Claude's work.")
        self.assertEqual(headline("Claude", "implement", step=3, done=True), "Claude was building the next piece (step 3).")

    def test_assets_are_files_that_exist(self) -> None:
        (self.root / "a.svg").write_text("<svg/>", encoding="utf-8")
        entries = [{"kind": "run", "command": "draw a.svg missing.png"}, {"kind": "edit", "path": str(self.root / "a.svg")}]
        self.assertEqual(assets_of(entries, self.root), [self.root / "a.svg"])
        self.assertEqual(files_of(entries), [str(self.root / "a.svg")])


if __name__ == "__main__":
    unittest.main()
