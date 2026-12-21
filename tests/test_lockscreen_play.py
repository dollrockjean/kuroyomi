"""Lock-screen and car controls must always get the listener playing again.

These run the real public/js/tts.js in Node (tests/read_aloud_harness.js, the lockscreen-* scenarios) with a
fake navigator.mediaSession that records the handlers the app registers, and an audio element that fires
play / playing / pause the way the real one does.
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
class LockScreenPlayTests(unittest.TestCase):
    def test_next_then_play_while_paused_starts_the_skipped_to_line(self):
        r = run("lockscreen-skip-offline")
        self.assertEqual(r["indexAfterSkip"], 1)
        self.assertEqual(r["spokeAfterPlay"], [1], "play after a skip resumed the old line instead of the new one")
        self.assertEqual(r["indexAfterPlay"], 1, "the skip was lost")

    def test_system_pause_while_hidden_shows_paused_until_audio_returns(self):
        r = run("lockscreen-interrupted")
        self.assertEqual(r["stateWhilePlaying"], "playing")
        self.assertFalse(r["isPaused"], "the retry must stay on: this is not a listener pause")
        self.assertEqual(r["stateWhileRetrying"], "paused",
                         "the lock screen said playing with no sound, so the car's pause press did nothing")
        self.assertEqual(r["stateAfterPlay"], "playing", "the lock screen did not return to playing")

    def test_slow_audio_routing_is_not_rebuilt(self):
        r = run("lockscreen-route-delay")
        self.assertEqual(r["rebuilds"], [], "audio that was still reaching the car was restarted")
        self.assertTrue(r["audioMoved"])

    def test_audio_that_never_arrives_is_rebuilt_but_not_at_1_5_seconds(self):
        r = run("lockscreen-route-stuck")
        self.assertTrue(r["rebuilds"], "audio that never moved was never rebuilt")
        self.assertGreaterEqual(r["rebuilds"][0]["at"], 4500, "gave up on the audio after only 1.5 s")

    def test_a_dead_element_is_rebuilt_quickly(self):
        r = run("lockscreen-dead-element")
        self.assertTrue(r["rebuilds"], "a paused element was not rebuilt")
        self.assertEqual(r["rebuilds"][0]["i"], 0)
        self.assertLess(r["rebuilds"][0]["at"], 2200)

    def test_os_resume_after_a_skip_while_paused_starts_the_new_line(self):
        r = run("lockscreen-play-event-reload")
        self.assertEqual(r["indexAfterSkip"], 1)
        self.assertEqual(r["spokeAfterPlay"], [1], "the OS resume played the old line")
        self.assertEqual(r["indexAfterPlay"], 1)

    def test_a_skip_before_the_no_progress_check_is_not_rebuilt_over(self):
        r = run("lockscreen-skip-in-window")
        self.assertEqual(r["rebuilds"], [], "the old play's timer rebuilt a line the listener had skipped past")

    def test_play_with_nothing_to_read_does_not_claim_playing(self):
        r = run("lockscreen-nothing")
        self.assertFalse(r["isPlaying"])
        self.assertNotEqual(r["playbackState"], "playing")


if __name__ == "__main__":
    unittest.main()
