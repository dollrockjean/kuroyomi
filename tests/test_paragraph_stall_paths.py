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
        self.assertTrue(r["playing"], "the silent hold was not actually playing")

    def test_a_tank_read_that_hangs_offline_drops_the_connection_and_tries_again(self):
        r = run("stall-tank-reset")
        self.assertGreaterEqual(r["resets"], 1, "the hung tank connection was never dropped")
        self.assertEqual(r["fetched"], [], "offline, the line went to the network instead of the phone's copy")
        self.assertTrue(r["playing"], "the phone's copy was not played after the retry")

    def test_a_slow_tank_ready_is_not_treated_as_a_hung_read(self):
        r = run("stall-tank-ready-slow")
        self.assertEqual(r["timedOut"], 0, "waiting for the tank to get ready used the single-read timeout")
        self.assertEqual(r["resets"], 0)
        self.assertEqual(r["fetched"], [])
        self.assertTrue(r["playing"])

    def test_a_page_thawed_after_an_hour_does_not_skip_the_line_at_once(self):
        r = run("stall-thaw")
        self.assertEqual(r["index"], 0)
        self.assertEqual(r["events"], [])

    def test_a_line_that_is_playing_is_not_skipped_under_a_jumping_clock(self):
        r = run("stall-moving")
        self.assertEqual(r["index"], 0)
        self.assertEqual(r["events"], [])

    def test_a_tank_read_that_never_answers_falls_through_to_the_network(self):
        r = run("stall-tank-hangs")
        self.assertIn("Line zero here.", r["fetched"], "the line was never fetched: it waited on the tank forever")
        self.assertEqual(r["pending"], 0, "a line stayed pending")
        self.assertTrue(r["playing"])
        self.assertTrue(r["newerSurvives"], "a finished fetch deleted the entry of a newer fetch for the same line")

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
        self.assertGreaterEqual(r["playCalls"], 1, "recovery was logged but play() was never called")

    def test_giving_up_on_an_interrupted_audio_pauses_with_a_message(self):
        r = run("stall-giveup")
        self.assertTrue(r["isPaused"])
        self.assertEqual(len(r["events"]), 1, "gave up without saying why")
        self.assertTrue(any("Audio was interrupted" in t for t in r["toasts"]))
        self.assertTrue(r["notified"], "the phone was not told that read aloud stopped")

    def test_giving_up_on_a_visible_page_shows_one_message_not_two(self):
        r = run("stall-giveup-visible")
        self.assertTrue(r["isPaused"])
        self.assertEqual(len(r["toasts"]), 1)
        self.assertEqual(r["notified"], [], "a page being looked at got the notification banner as well")

    def test_a_last_play_aborted_by_a_new_line_does_not_pause_that_line(self):
        r = run("stall-giveup-aborted")
        self.assertFalse(r["isPaused"], "a fine new line was paused by the old recovery")
        self.assertEqual(r["events"], [])
        self.assertEqual(r["notified"], [])


if __name__ == "__main__":
    unittest.main()
