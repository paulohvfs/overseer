"""Changes of two stories in the same place of a file that need no agent to have both."""

from __future__ import annotations

import json
import subprocess
import unittest
from typing import Any, List, Optional, Tuple

from overseer.both_sides import entries, notes


def git(*args: str) -> Tuple[int, str]:
    ran = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return ran.returncode, ran.stdout


def asks(*names: str, **titles: str) -> List[Any]:
    return [{"id": name, "title": titles.get(name, f"Which {name}? Ação")} for name in names]


def written(data: Any, **how: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, **how) + "\n"


class TestTheListOfDecisions(unittest.TestCase):
    def both(self, base: Any, ours: Any, theirs: Any) -> Any:
        made = entries(*map(written, (base, ours, theirs)))
        return None if made is None else json.loads(made)

    def test_what_each_added_and_took_out(self) -> None:
        self.assertEqual(self.both(asks("beam", "bell"), asks("bell", "door"), asks("beam", "bell", "roof")), asks("bell", "roof", "door"))
        self.assertEqual(self.both(asks("beam"), asks(), asks()), [])
        self.assertEqual(self.both(asks("beam"), asks("beam", beam="Which one?"), asks("beam", "roof")), asks("beam", "roof", beam="Which one?"))
        self.assertEqual(self.both(asks(), asks("roof"), asks("roof")), asks("roof"))

    def test_the_same_entry_in_two_ways_is_for_an_agent(self) -> None:
        self.assertIsNone(self.both(asks("beam"), asks("beam", beam="This?"), asks("beam", beam="That?")))
        self.assertIsNone(self.both(asks("beam"), asks(), asks("beam", beam="That?")))
        self.assertIsNone(self.both(asks(), asks("beam", beam="This?"), asks("beam", beam="That?")))

    def test_the_answers_have_their_names_outside(self) -> None:
        self.assertEqual(self.both({"a": {"option": "x"}}, {"a": {"option": "x"}, "b": {"option": "y"}}, {"c": {"option": "z"}}), {"c": {"option": "z"}, "b": {"option": "y"}})
        self.assertEqual(entries("", written({"a": 1}), written({"b": 2})), written({"b": 2, "a": 1}))
        self.assertEqual(entries("", written(asks("a")), written(asks("b"))), written(asks("b", "a")))

    def test_what_is_no_such_list_is_for_an_agent(self) -> None:
        for wrong in ("[", '"x"', "[1]", '[{"title": "no id"}]', '[{"id": "a"}, {"id": "a"}]', "{}"):
            with self.subTest(wrong=wrong):
                self.assertIsNone(entries("[]", wrong, '[{"id": "b"}]'))

    def test_the_file_keeps_its_form(self) -> None:
        for how in ({"indent": 2, "ensure_ascii": False}, {"indent": 4, "ensure_ascii": True}, {"indent": "\t", "ensure_ascii": False}, {"ensure_ascii": True}):
            for end in ("\n", ""):
                with self.subTest(how=how, end=end):
                    base, ours, theirs = (json.dumps(data, **how) + end for data in (asks("beam"), asks("beam", "door"), asks("beam", "roof")))
                    self.assertEqual(entries(base, ours, theirs), json.dumps(asks("beam", "roof", "door"), **how) + end)


class TestNotes(unittest.TestCase):
    def both(self, base: str, ours: str, theirs: str) -> Optional[str]:
        return notes(base, ours, theirs, git)

    def test_the_lines_of_both(self) -> None:
        self.assertEqual(self.both("# Done\n\n- pier\n\n# Next\n", "# Done\n\n- pier\n- bell\n\n# Next\n", "# Done\n\n- pier\n- lamp\n\n# Next\n"), "# Done\n\n- pier\n- lamp\n- bell\n\n# Next\n")
        self.assertEqual(self.both("- pier", "- pier\n- bell", "- pier\n- lamp"), "- pier\n- lamp\n- bell\n")
        self.assertEqual(self.both("", "# A\n", "# B\n"), "# B\n# A\n")

    def test_a_section_of_each_stays_a_section(self) -> None:
        self.assertEqual(self.both("# Bay\n", "# Bay\n\n## Bell\n\nIt rings.\n", "# Bay\n\n## Lamp\n\nIt is lit.\n"), "# Bay\n\n## Lamp\n\nIt is lit.\n\n## Bell\n\nIt rings.\n")
        base, end = "# Bay\n\n", "## End\n"
        self.assertEqual(self.both(base + end, f"{base}## Bell\n\nIt rings.\n\n{end}", f"{base}## Lamp\n\nIt is lit.\n\n{end}"), f"{base}## Lamp\n\nIt is lit.\n\n## Bell\n\nIt rings.\n\n{end}")

    def test_a_heading_that_both_added_is_there_once(self) -> None:
        self.assertEqual(self.both("# Log\n", "# Log\n\n## Friday\n\n- bell\n", "# Log\n\n## Friday\n\n- lamp\n"), "# Log\n\n## Friday\n\n- lamp\n- bell\n")

    def test_a_line_that_was_there_is_for_an_agent(self) -> None:
        self.assertIsNone(self.both("The pier is dark.\n", "The pier is lit.\n", "The pier is wet.\n"))
        self.assertIsNone(self.both("- pier\n- bell\n", "- bell\n- lamp\n", "- pier is lit\n- bell\n"))
        self.assertIsNone(self.both("- a\n\n\n\n\n- x\n", "- a\n- b\n\n\n\n\n- y\n", "- a\n- c\n\n\n\n\n- z\n"))  # one place would do, the other not

    def test_several_places_and_what_only_one_changed(self) -> None:
        base = "- a\n\n\n\n\n- x\n\n\n\n\nold\n"
        self.assertEqual(self.both(base, base.replace("- a\n", "- a\n- b\n").replace("- x\n", "- x\n- y\n"), base.replace("- a\n", "- a\n- c\n").replace("- x\n", "- x\n- z\n").replace("old", "new")), "- a\n- c\n- b\n\n\n\n\n- x\n- z\n- y\n\n\n\n\nnew\n")

    def test_a_file_with_such_markers_is_left_alone(self) -> None:
        marker = "<" * 23 + " here\n"
        self.assertIsNone(self.both(marker, f"{marker}- a\n", f"{marker}- b\n"))


if __name__ == "__main__":
    unittest.main()
