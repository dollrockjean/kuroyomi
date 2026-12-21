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
        self.assertEqual(r["afterRelay"], [True, True], "a flicker of signal re-armed the warnings with little audio stored")
        self.assertEqual(r["afterRefill"], [False, False], "the warnings did not come back once the tank was built up")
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

    def test_a_storage_error_that_is_not_quota_is_not_called_storage_full(self):
        r = run("gap-storage-lost")
        self.assertNotIn("storage full", r["statusFull"].lower(), "a lost connection was reported as full storage")
        self.assertEqual(r["toastsFull"], 0)

    def test_leftover_clips_go_before_the_lines_about_to_play(self):
        r = run("gap-evict-ahead")
        self.assertEqual(r["leftoversFirst"], ["other0", "other1", "other2", "other3"],
                         "other books' clips must go before this book's upcoming lines")
        self.assertEqual(r["thenFarthest"], ["other0", "other1", "other2", "other3", "mine5", "mine4"],
                         "when still over, the protected lines farthest ahead go first")
        self.assertEqual(r["noProtect"], ["other0", "other1", "other2", "other3"])

    def test_the_timed_trim_after_a_save_keeps_the_running_fills_lines(self):
        r = run("gap-trim-protect")
        self.assertEqual(r["left"], ["mine0", "mine1", "mine2", "mine3", "mine4", "mine5"])

    def test_network_errors_rest_two_minutes_and_are_ended_by_the_online_event(self):
        r = run("tts-fill-net-rest")
        self.assertEqual(r["rests"], [120, 120], "network errors escalated the storage rest")
        self.assertTrue(r["restIsNet"])
        src = open(os.path.join(PUBLIC, "js", "tts.js"), encoding="utf-8").read()
        self.assertRegex(src, re.compile(r"_tankRestIsNet\)\s*this\._tankFillRestUntil\s*=\s*0"))

    def test_init_finishes_when_the_clip_list_read_aborts(self):
        r = run("gap-init-abort")
        self.assertEqual(r["result"], "done", "init() never finished after an aborted read")

    def test_fill_does_not_wait_forever_for_a_tank_that_never_gets_ready(self):
        r = run("tts-fill-ready-hang")
        self.assertEqual(r["settled"], "done")
        self.assertFalse(r["filling"], "the fill stayed marked as running")
        self.assertGreater(r["stored"], 0, "the fill never carried on after giving up the wait")

    def test_the_clip_list_is_made_to_match_the_disk(self):
        r = run("gap-reconcile")
        self.assertTrue(r["beforeGhost"])
        self.assertFalse(r["beforeMissing"])
        self.assertTrue(r["ghostGone"], "a clip Safari cleared still counted as stored")
        self.assertTrue(r["missingAdded"], "a clip on disk that the start-up read missed was never listed")
        self.assertTrue(r["keptK2"])
        self.assertEqual(r["afterAbortedInit"], [True, True, False], "init did not recover from an aborted list read")

    def test_a_clip_found_only_on_disk_counts_against_the_cap(self):
        r = run("gap-reconcile")
        self.assertGreater(r["k3Bytes"], 0, "a clip found only on disk counted as 0 bytes and escaped the storage cap")
        self.assertGreater(r["k3Seconds"], 0, "a clip found only on disk counted as 0 seconds in the minutes stored")
        self.assertEqual(r["k3Bytes"], r["listedBytes"], "the estimate is the average of the clips already listed")
        self.assertEqual(r["k3Seconds"], 3)
        self.assertEqual(r["statsSeconds"], 6)
        self.assertEqual(r["statsBytes"], 2 * r["listedBytes"])
        self.assertGreater(r["rawBytes"], 0, "with nothing measured, a constant guess should still be used")
        self.assertGreater(r["rawSeconds"], 0)

    def test_fill_counts_a_line_stored_under_the_other_engines_key(self):
        r = run("tts-fill-fallback-key")
        self.assertTrue(r["keysDiffer"])
        self.assertEqual(r["fetched"], 0, "lines already stored under the Edge key were fetched again")

    def test_a_failed_open_of_the_database_is_tried_again(self):
        r = run("gap-open-retry")
        self.assertFalse(r["first"])
        self.assertFalse(r["disabledAfterFirst"], "one failed open switched the tank off for good")
        self.assertTrue(r["second"], "the next save did not retry the open")
        self.assertEqual(r["opens"], 2)


if __name__ == "__main__":
    unittest.main()
