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


if __name__ == "__main__":
    unittest.main()
