"""A session.json that is valid JSON with a field of the wrong type."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from overseer.session import SessionStore


class TestWrongTypedField(unittest.TestCase):
    def test_provider_session_ids_of_the_wrong_type_do_not_lose_the_turn(self) -> None:
        for value in ("[]", "null", '"x"'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as td:
                store = SessionStore(pathlib.Path(td))
                store.root.mkdir()
                store.session_path.write_text(f'{{"provider_session_ids": {value}}}', encoding="utf-8")
                store.append_turn(role="assistant", content="hi", provider="codex", provider_session_id="s1")
                self.assertEqual(store.load()["provider_session_ids"], {"codex": "s1"})
                self.assertEqual([turn.content for turn in store.recent_turns()], ["hi"])


class TestTheMemoryOfAStory(unittest.TestCase):
    def test_it_has_what_is_about_the_story_and_what_the_user_said_lately(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = SessionStore(pathlib.Path(td))
            store.append_turn(role="user", content="long ago")
            store.append_turn(role="user", content="story 1", story=1, goal=True)
            store.append_turn(role="assistant", content="built 1", story=1)
            for n in range(8):
                store.append_turn(role="assistant", content=f"built 2, step {n}", story=2)
            store.append_turn(role="user", content="use tabs", story=2)
            store.append_turn(role="user", content="story 3", story=3, goal=True)
            store.append_turn(role="assistant", content="built 3", story=3)
            store.append_turn(role="assistant", content="the plan")
            said = {story: [turn.content for turn in store.recent_turns(story=story)] for story in (1, 3, 0)}
            self.assertEqual(said, {1: ["built 1", "use tabs"], 3: ["use tabs", "built 3"], 0: ["use tabs"]})
            self.assertEqual(len(store.recent_turns()), 12)  # without a story it is all of it


if __name__ == "__main__":
    unittest.main()
