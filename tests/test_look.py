"""The measures of the page: letters, corners, spaces and weights come from one scale, and colors can be read."""
import pathlib
import re
import unittest
from typing import Dict, Iterator, List, Tuple

WEB = pathlib.Path(__file__).resolve().parents[1] / "src" / "overseer" / "panel_web"
SPACES = {0, 1, 2, 4, 8, 12, 16, 24, 32, 40, 48, 64}
WEIGHTS = {"400", "500", "600", "700", "inherit"}
LETTERS = {"--tiny", "--small", "--body", "--head", "--lead", "--title"}


def rules(name: str) -> Iterator[Tuple[str, str, str]]:
    """Each declaration of a style sheet: the selector, the property and the value."""
    text = re.sub(r"/\*.*?\*/", "", (WEB / name).read_text(encoding="utf-8"), flags=re.S)
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
        for declaration in re.split(r";(?![^(]*\))", body):
            key, colon, value = declaration.partition(":")
            if colon:
                yield " ".join(selector.split()), key.strip(), value.strip()


def off_scale(value: str) -> List[str]:
    """The lengths in px of a value that are not on the scale. What is computed from a token is, and so is what grows with the letter."""
    plain = re.sub(r"(?:calc|var|min|max|env)\((?:[^()]|\([^()]*\))*\)", "", value)
    return [n for n in re.findall(r"-?(\d*\.?\d+)px", plain) if float(n) not in SPACES]


class ScaleTests(unittest.TestCase):
    def found(self, wrong: List[str]) -> None:
        self.assertEqual(wrong, [], "\n" + "\n".join(wrong))

    def test_spaces_are_on_the_scale(self) -> None:
        self.found([f"{name}: {where} {{ {key}: {value} }}" for name in ("panel.css", "pro.css") for where, key, value in rules(name)
                    if re.fullmatch(r"(?:margin|padding)(?:-[a-z-]+)?|(?:row-|column-)?gap", key) and off_scale(value)])

    def test_letters_have_one_of_six_sizes(self) -> None:
        wrong = []
        for name in ("panel.css", "pro.css"):
            for where, key, value in rules(name):
                size = re.search(r"var\((--[\w-]+)\)|([\d.]+)(px|rem)", value) if key in ("font-size", "font") else None
                if size and size[1] not in LETTERS:
                    wrong.append(f"{name}: {where} {{ {key}: {value} }}")
        self.found(wrong)

    def test_corners_are_those_of_the_look(self) -> None:
        self.found([f"{name}: {where} {{ {key}: {value} }}" for name in ("panel.css", "pro.css") for where, key, value in rules(name)
                    if key == "border-radius" and [n for n in re.findall(r"([\d.]+)px", value) if n not in ("2", "99")]])

    def test_weights(self) -> None:
        self.found([f"{name}: {where} {{ {key}: {value} }}" for name in ("panel.css", "pro.css") for where, key, value in rules(name) if key == "font-weight" and value not in WEIGHTS])

    def test_a_sign_has_one_of_five_sizes(self) -> None:
        self.found([f"{name}: {where} {{ {key}: {value} }}" for name in ("panel.css", "pro.css") for where, key, value in rules(name)
                    if re.search(r"\.icon$", where) and ".mark" not in where and key in ("width", "height", "--icon") and value not in ("var(--icon)", "12px", "16px", "20px", "24px", "32px")])

    def test_each_sign_has_a_drawing_of_its_own_and_is_used(self) -> None:
        drawn = re.findall(r'<symbol id="(i-[\w-]+)"[^>]*>(.*?)</symbol>', (WEB / "art" / "icons.svg").read_text(encoding="utf-8"), re.S)
        self.assertEqual(len({drawing for _, drawing in drawn}), len(drawn))
        script = (WEB / "panel.js").read_text(encoding="utf-8")
        kinds = re.search(r"const KINDS = \{([^}]*)\}", script)
        named = set(re.findall(r"'(i-[\w-]+)'", script)) | {f"i-{kind}" for kind in re.findall(r"(\w+):", kinds[1] if kinds else "")} | {"i-planned", "i-todo"}
        self.assertEqual(named, {name for name, _ in drawn})

    def test_a_token_is_given_once(self) -> None:
        # The deck in the drawing once took the name of the border of a field, and changed its color in the whole page.
        text = (WEB / "panel.css").read_text(encoding="utf-8")
        for block in re.findall(r":root\s*\{([^{}]*)\}", text):
            names = re.findall(r"(--[\w-]+)\s*:", block)
            self.assertEqual(sorted(names), sorted(set(names)))


def tokens(name: str, light: bool, first: Dict[str, str]) -> Dict[str, str]:
    """The colors of a look, in the dark or in the light."""
    text = (WEB / name).read_text(encoding="utf-8")
    made = dict(first)
    for scheme, body in re.findall(r"(@media \(prefers-color-scheme: light\) \{\s*)?:root\s*\{([^{}]*)\}", text):
        if light or not scheme:
            made.update((key, value.strip()) for key, value in re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{3,6})\b", body))
    return made


def ratio(one: str, other: str) -> float:
    """How far two colors are apart, as WCAG counts it."""
    def light(color: str) -> float:
        digits = color[1:] if len(color) == 7 else "".join(c * 2 for c in color[1:])
        parts = [int(digits[n:n + 2], 16) / 255 for n in (0, 2, 4)]
        return sum(weight * (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for weight, c in zip((0.2126, 0.7152, 0.0722), parts))
    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class ColorTests(unittest.TestCase):
    def looks(self) -> Iterator[Tuple[str, Dict[str, str]]]:
        for light in (False, True):
            playful = tokens("panel.css", light, {})
            yield f"playful, {'light' if light else 'dark'}", playful
            yield f"pro, {'light' if light else 'dark'}", tokens("pro.css", light, playful)

    def test_text_can_be_read(self) -> None:
        for look, color in self.looks():
            for text in ("--ink", "--soft", "--good", "--warn", "--bad"):
                for ground in ("--page", "--panel", "--raised"):
                    with self.subTest(look=look, text=text, ground=ground):
                        self.assertGreaterEqual(round(ratio(color[text], color[ground]), 2), 4.5)

    def test_the_border_of_a_field_can_be_seen(self) -> None:
        for look, color in self.looks():
            for ground in ("--page", "--panel", "--raised"):
                with self.subTest(look=look, ground=ground):
                    self.assertGreaterEqual(round(ratio(color["--edge"], color[ground]), 2), 3.0)



class RoomTests(unittest.TestCase):
    """What docs/design.md gives each page room for. When something new does not fit, something else goes out first."""
    def setUp(self) -> None:
        self.script = (WEB / "panel.js").read_text(encoding="utf-8")

    def line(self, start: str) -> str:
        return next(line for line in self.script.splitlines() if line.startswith(start))

    def test_the_navigation_and_the_pages_have_no_more_than_they_have_room_for(self) -> None:
        settings = self.script.split("function drawSettings(", 1)[1].split("\n}\n", 1)[0]
        for what, found, room in (
            ("entries in the navigation", self.line("const NAV = ").count("], [") + 1, 5),
            ("parts of the overview", self.line("  '': () => ").count("part("), 6),
            ("groups of settings", settings.count("settingsOf("), 4),
            ("tabs of an agent", self.line("const TABS = ").count("], [") + 1, 6),
        ):
            with self.subTest(what):
                self.assertGreater(found, 1)
                self.assertLessEqual(found, room)

    def test_no_ornament_gives_the_page_away(self) -> None:
        styles = re.sub(r"/\*.*?\*/", "", "".join((WEB / name).read_text(encoding="utf-8") for name in ("panel.css", "pro.css")), flags=re.S)
        page = self.script + (WEB / "index.html").read_text(encoding="utf-8")
        for what, sign, where in (
            ("labels in capitals", r"text-transform:\s*uppercase", styles),
            ("glows", r"text-shadow|box-shadow:[^;}]*(?<!0 )\b0 0 [1-9]", styles),
            ("letters filled with a gradient", r"background-clip:\s*text", styles),
            ("everything that changes moves", r"transition:\s*all", styles),
            ("emoji", "[\U0001f300-\U0001faff\u2728\u2b50]", page),
            ("exclamation marks", r"""[a-z]!['"`<]""", page),
            ("words that sell", r"(?i)supercharge|seamless|effortless|powerful|magical|welcome back,", page),
        ):
            with self.subTest(what):
                self.assertEqual(re.findall(sign, where), [])

    def test_a_mark_of_the_small_bar_has_the_size_of_the_others(self) -> None:
        # A rule for any element with the name of a mark would change the mark too
        self.assertIn("? 'next' : 'at'", self.script)
        self.assertEqual([(selector, key) for selector, key, _ in rules("panel.css") for one in selector.split(",") if one.strip() in (".past", ".at", ".bad", ".next") and key != "color"], [])

    def test_nothing_ends_behind_the_navigation_of_a_phone(self) -> None:
        # What is given for one page wins over the room that every page leaves for the bar at the bottom
        last = {selector: value for selector, key, value in rules("panel.css") if key == "padding-bottom" and selector.startswith("#view")}
        self.assertIn("#view:has(.board)", last)
        self.assertEqual([selector for selector, value in last.items() if "var(--bar)" not in value], [])

    def test_nothing_in_a_column_sticks_to_the_screen(self) -> None:
        # The board scrolls sideways, so what sticks in it sticks to the board, over the last story
        self.assertEqual([selector for selector, key, value in rules("panel.css") if key == "position" and value == "sticky" and re.search(r"\.lane(?![\w-])", selector)], [])

    def test_what_went_out_went_out_whole(self) -> None:
        named = re.findall(r"^(?:async )?function (\w+)|^(?:const|let) (\w+) =", self.script, re.M)
        self.assertEqual([name for pair in named for name in pair if name and len(re.findall(rf"(?<![\w.$]){name}\b", self.script)) < 2], [])
        styles = re.sub(r"/\*.*?\*/", "", "".join((WEB / name).read_text(encoding="utf-8") for name in ("panel.css", "pro.css")), flags=re.S)
        page = self.script + (WEB / "index.html").read_text(encoding="utf-8") + "".join(p.read_text(encoding="utf-8") for p in sorted((WEB / "art").glob("*.svg")))
        made = tuple(re.findall(r"([a-z]+-)\$\{", self.script))  # `is-${state}`. In capitals it is what a reviewer said
        classes = set(re.findall(r"\.([a-zA-Z][\w-]*)", " ".join(re.findall(r"([^{}]+)\{", styles))))
        self.assertEqual(sorted(c for c in classes if not c.startswith(made) and not c.isupper() and not re.search(rf"(?<![\w-]){c}(?![\w-])", page)), [])
        self.assertEqual(sorted(t for t in set(re.findall(r"(--[\w-]+)\s*:", styles)) if f"var({t}" not in styles + page), [])
        self.assertEqual([k for k in re.findall(r"@keyframes ([\w-]+)", styles) if len(re.findall(rf"(?<![\w-]){k}(?![\w-])", styles)) < 2], [])


if __name__ == "__main__":
    unittest.main()
