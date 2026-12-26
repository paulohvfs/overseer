"""What it costs to say in words what a command does.

label_of() runs in the thread of LogActivityWatcher: a slow regex there holds the GIL, and freezes the spinner, the live
input and the loop that watches the process of the provider. In the panel it holds the page.
"""

from __future__ import annotations

import time
import unittest

from overseer.commands import label_of, unwrap_command


class TestActivitySummaryCost(unittest.TestCase):
    def test_a_long_word_in_the_command_takes_no_time(self) -> None:
        for command, word in (("cat", "a"), ("cat", "-"), ("cat", "/"), ("rm", "a"), ("rm", "-"), ("./tool", "=")):  # hex, base64, a line of dashes
            with self.subTest(command=command, word=word):
                raw = f'/bin/zsh -lc "{command} {word * 20000}" in /tmp/repo'
                t0 = time.perf_counter()
                label = label_of(unwrap_command(raw))
                elapsed = time.perf_counter() - t0
                self.assertTrue(label)
                self.assertLess(elapsed, 1.0, f"{elapsed:.2f} s")


if __name__ == "__main__":
    unittest.main()
