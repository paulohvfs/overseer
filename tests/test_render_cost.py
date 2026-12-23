"""What it costs to summarize a command read from the log of a provider.

summarize_exec_command() runs in the thread of LogActivityWatcher: a slow regex there holds the GIL, and freezes
the spinner, the live input and the loop that watches the process of the provider.
"""

from __future__ import annotations

import time
import unittest

from overseer.ui import summarize_exec_command


class TestActivitySummaryCost(unittest.TestCase):
    def test_long_token_in_command_is_summarized_quickly(self) -> None:
        """A `cat` with a token of 20 kB (hex, base64url)."""
        cmd = '/bin/zsh -lc "cat ' + "a" * 20000 + '" in /tmp/repo'
        t0 = time.perf_counter()
        summary = summarize_exec_command(cmd)
        elapsed = time.perf_counter() - t0
        self.assertTrue(summary)
        self.assertLess(elapsed, 1.0, f"{elapsed:.2f} s")


if __name__ == "__main__":
    unittest.main()
