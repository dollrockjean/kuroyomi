"""Silent-failure gaps in the phone audio tank (found in a read-only hunt, 2026-12-11).

Runs the real public/js/tank.js and tts.js in Node with an in-memory IndexedDB (tests/tank_harness.js,
the gap-* and a few tts-* scenarios).
"""
import json
import os
import re
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.join(HERE, "tank_harness.js")
PUBLIC = os.path.join(HERE, "..", "public")
NODE = shutil.which("node")


def run(scenario):
    out = subprocess.run([NODE, HARNESS, scenario], capture_output=True, text=True, timeout=90)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (scenario, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class TankGapTests(unittest.TestCase):
    def test_warnings_fire_again_after_the_pc_voice_answers_following_a_dead_zone(self):
        r = run("tts-low-kokoro")
        self.assertEqual(r["firstLow"], 1)
        self.assertEqual(r["warnedBefore"], [True, True])
        self.assertEqual(r["afterRelay"], [False, False], "a PC voice answer did not re-arm the warnings")
        self.assertEqual(r["secondLow"], 1, "the second dead zone gave no warning")

    def test_online_event_re_arms_the_warnings(self):
        src = open(os.path.join(PUBLIC, "js", "tts.js"), encoding="utf-8").read()
        self.assertRegex(src, re.compile(r"addEventListener\('online',\s*\(\)\s*=>\s*\{\s*this\.noteNetworkBack\(\)"))

    def test_storage_full_is_shown_once_and_clears_when_a_save_works(self):
        r = run("gap-storage-full")
        self.assertNotIn("storage full", r["statusBefore"])
        self.assertEqual(r["statusFull"], "Phone storage full. Free up space.")
        self.assertLessEqual(len(r["statusFull"]), 40, "keep it short so the settings row never cuts it off")
        self.assertEqual(r["toastsFull"], 1, "one message, not one per failed save")
        self.assertTrue(r["putOk"])
        self.assertNotIn("storage full", r["statusAfter"].lower())

    def test_fill_rest_doubles_up_to_thirty_minutes_while_storage_stays_full(self):
        r = run("tts-fill-backoff")
        self.assertEqual(r["rests"], [120, 240, 480, 960, 1800, 1800])

    def test_trim_keeps_the_nearest_unplayed_lines(self):
        r = run("gap-evict-ahead")
        self.assertEqual(sorted(r["plan"]), ["k6", "k7", "k8", "k9"], "the lines about to play were evicted first")

    def test_init_finishes_when_the_clip_list_read_aborts(self):
        r = run("gap-init-abort")
        self.assertEqual(r["result"], "done", "init() never finished after an aborted read")

    def test_fill_does_not_wait_forever_for_a_tank_that_never_gets_ready(self):
        r = run("tts-fill-ready-hang")
        self.assertEqual(r["settled"], "done")
        self.assertFalse(r["filling"], "the fill stayed marked as running")
        self.assertGreater(r["stored"], 0, "the fill never carried on after giving up the wait")

    def test_a_failed_open_of_the_database_is_tried_again(self):
        r = run("gap-open-retry")
        self.assertFalse(r["first"])
        self.assertFalse(r["disabledAfterFirst"], "one failed open switched the tank off for good")
        self.assertTrue(r["second"], "the next save did not retry the open")
        self.assertEqual(r["opens"], 2)


if __name__ == "__main__":
    unittest.main()
