"""A PC Studio line that ran out of its time budget (server: 503 + X-BYoB-Out-Of-Time) must not be retried.

Retrying a 503 three times, each up to 46 s, meant minutes of silence. Runs the real public/js/tts.js in Node
(tests/read_aloud_harness.js, scenario relay-out-of-time). Set TTS_JS_PATH to run against another copy of tts.js.
"""
import json
import os
import shutil
import subprocess
import unittest

HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "read_aloud_harness.js")
NODE = shutil.which("node")


def run(scenario):
    out = subprocess.run([NODE, HARNESS, scenario], capture_output=True, text=True, timeout=90)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (scenario, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class RelayOutOfTimeTests(unittest.TestCase):
    def setUp(self):
        self.r = run("relay-out-of-time")

    def test_out_of_time_is_not_retried(self):
        self.assertEqual(self.r["slow1Asked"], 1, "an out-of-time line was asked of the PC again")
        self.assertLess(self.r["slow1Ms"], 800, "the reader waited between retries")

    def test_that_line_uses_edge_and_the_pc_stays_the_voice(self):
        self.assertTrue(self.r["slow1"], "the line must still be read (by Edge)")
        self.assertEqual(self.r["slow1Edge"], 1)
        self.assertTrue(self.r["usableAfterFirst"], "one out-of-time line marked the PC down")

    def test_a_pc_success_in_between_starts_the_count_again(self):
        self.assertTrue(self.r["good2"])
        self.assertTrue(self.r["usableAfterReset"], "out-of-time lines with a success between them marked the PC down")

    def test_two_out_of_time_lines_in_a_row_mark_the_pc_down(self):
        self.assertTrue(self.r["slow3"], "the line must still be read (by Edge)")
        self.assertFalse(self.r["usableAfterTwoInARow"], "a PC that keeps running out of time was kept as the voice")


if __name__ == "__main__":
    unittest.main()
