"""A long run of dots must not freeze the voice cleaners.

Found 2026-12-10: the ellipsis pattern could split a run of dots in exponentially many ways, so a
table-of-contents line like "Chapter 1 ........ 5" with 40 dots took seconds and 60+ dots took
hours, on the BYoB server (every /api/tts/speak call), on the PC voice server and in the phone's
own normalizer. Each run of dots is now taken whole.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import server  # noqa: E402
from tools import speechclean  # noqa: E402

LINES = [
    "Chapter 1" + "." * 300 + "5",
    "a" + "." * 5000 + "x",
    "The End " + ". " * 2000 + "x",
    "Wait" + "." * 80,
    "." * 400,
    "Prologue " + ".\t" * 500 + "Begin",
]


class DotLeaders(unittest.TestCase):
    def test_python_cleaners_stay_fast(self):
        for line in LINES:
            t = time.time()
            speechclean.for_voice(line)
            server.normalize_text_for_narration(line)
            self.assertLess(time.time() - t, 0.5, "slow on %r..." % line[:30])

    def test_a_dot_leader_still_reads_as_one_pause(self):
        self.assertEqual(speechclean.for_voice("Chapter one" + "." * 300 + "x and 5"), "Chapter one — x and 5")
        self.assertEqual(speechclean.for_voice("Wait" + "." * 80), "Wait.")
        self.assertEqual(speechclean.for_voice("Wait... Then"), "Wait. Then")

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the app's own normalizer")
    def test_the_phone_normalizer_stays_fast(self):
        harness = os.path.join(ROOT, "tests", "normalize_harness.js")
        t = time.time()
        res = subprocess.run(["node", harness], input=json.dumps(LINES), capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertLess(time.time() - t, 10)
        out = json.loads(res.stdout)
        self.assertEqual(len(out), len(LINES))


if __name__ == "__main__":
    unittest.main()
