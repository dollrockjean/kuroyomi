"""Five ways a paragraph could stall with the phone locked, offline or throttled.

Runs the real public/js/tts.js in Node (tests/read_aloud_harness.js, the stall-* scenarios) with a fake phone
tank (window.AudioTank) and a clock that can be pushed forward. Set TTS_JS_PATH to run against another copy of
tts.js (for example the old one, to see each test fail).
"""
import json
import os
import shutil
import subprocess
import unittest

HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "read_aloud_harness.js")
NODE = shutil.which("node")


def run(scenario):
    out = subprocess.run([NODE, HARNESS, scenario], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (scenario, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ParagraphStallPathTests(unittest.TestCase):
    def test_offline_line_waiting_on_the_phone_tank_keeps_the_silent_hold(self):
        r = run("stall-hold-offline")
        self.assertTrue(r["isLoading"])
        self.assertTrue(r["loop"], "audio went silent while the line was fetched offline, so the phone may suspend the page")

    def test_a_tank_read_that_never_answers_falls_through_to_the_network(self):
        r = run("stall-tank-hangs")
        self.assertIn("Line zero here.", r["fetched"], "the line was never fetched: it waited on the tank forever")
        self.assertEqual(r["pending"], 0, "a line stayed pending")
        self.assertTrue(r["playing"])

    def test_throttled_timers_still_skip_a_stuck_line_in_a_few_ticks(self):
        r = run("stall-throttled")
        self.assertEqual(r["index"], 1, "a stuck line was not skipped")
        self.assertLessEqual(r["ticks"], 4)

    def test_timeupdate_alone_skips_a_stuck_line(self):
        r = run("stall-timeupdate")
        self.assertNotIn("handlerError", r)
        self.assertEqual(r["index"], 1, "the silent loop's timeupdate did not check health")
        self.assertLessEqual(r["calls"], 4)

    def test_system_pause_of_the_silent_hold_during_a_download_is_recovered(self):
        r = run("stall-loading-pause")
        self.assertGreaterEqual(r["recovery"], 1, "a system pause during a download was ignored")

    def test_giving_up_on_an_interrupted_audio_pauses_with_a_message(self):
        r = run("stall-giveup")
        self.assertTrue(r["isPaused"])
        self.assertEqual(len(r["events"]), 1, "gave up without saying why")
        self.assertTrue(any("Audio was interrupted" in t for t in r["toasts"]))
        self.assertTrue(r["notified"], "the phone was not told that read aloud stopped")


if __name__ == "__main__":
    unittest.main()
