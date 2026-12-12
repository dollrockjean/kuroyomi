"""Browser-side race and sync bugs found by reading reader.js, sync.js, storage.js and autoscroll.js.

These run the real public/js files in Node (see reader_sync_harness.js) with minimal browser stubs.
"""
import json
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.join(HERE, "reader_sync_harness.js")
NODE = shutil.which("node")


def run(*args):
    out = subprocess.run([NODE, HARNESS, *args], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (args, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ReaderSyncAuditTests(unittest.TestCase):
    def test_slow_earlier_chapter_load_does_not_replace_the_newer_one(self):
        res = run("load-race")
        self.assertEqual(res["current"], "B")
        self.assertIsNone(res["resultA"], "the superseded load should report null")
        self.assertEqual(res["resultB"], "B")
        self.assertNotIn("A", res["progressSaves"], "the old chapter was saved as the position")

    def test_superseded_load_failure_paints_no_error_screen_or_toast(self):
        res = run("load-race-error")
        self.assertEqual(res["current"], "B")
        self.assertEqual(res["toasts"], [])
        self.assertEqual(res["errorPaints"], 0)

    def test_remote_sync_after_switching_books_writes_nothing(self):
        res = run("remote-sync", "1")
        self.assertEqual(res["saves"], [])
        self.assertEqual(res["loads"], [])

    def test_remote_sync_still_works_when_nothing_changed(self):
        res = run("remote-sync", "0")
        self.assertEqual(res["saves"], [["novel-old", "c9"]])
        self.assertEqual(res["loads"], ["c9"])

    def test_offline_queue_keeps_the_newer_client_ts(self):
        res = run("queue-keeps-newer")
        self.assertEqual(res["afterOlder"], ["new"])
        self.assertEqual(res["afterNewer"], ["newest"])

    def test_corrupt_offline_queue_reads_as_empty_list(self):
        res = run("queue-corrupt")
        self.assertEqual(res["objectQueue"], [])
        self.assertEqual(res["stringQueue"], [])

    def test_flush_queue_flag_resets_after_a_throw(self):
        res = run("flush-throws")
        self.assertTrue(res["threw"])
        self.assertFalse(res["flagAfterThrow"])
        self.assertEqual(res["fetchCallsAfterRecovery"], 1, "later flushes silently stopped")

    def test_rejected_stale_save_does_not_overwrite_local_progress(self):
        res = run("applied-false", "false")
        self.assertEqual(res["chapterId"], "mine")
        self.assertEqual(res["savedAt"], 1000)

    def test_refused_save_is_restamped_older_than_the_servers_winner(self):
        # Phone clock 3 min fast: the refused spot was stamped 5180 s, the server's winner is 5000 s. Left alone,
        # the next library open would push the phone's older spot over the PC's newer one.
        for mode in ("live", "queue"):
            with self.subTest(mode=mode):
                res = run("refused-restamp", mode)
                self.assertEqual(res["chapterId"], "c8")
                self.assertEqual(res["paragraphIndex"], 5)
                self.assertLess(res["savedAt"], 5000 * 1000 - 1500, "refused spot still looks newer than the winner")

    def test_accepted_save_still_updates_local_progress(self):
        res = run("applied-false", "true")
        self.assertEqual(res["chapterId"], "rejected")
        self.assertEqual(res["savedAt"], 9999000)

    def test_autoscroll_pause_timer_cannot_advance_the_chapter_twice(self):
        res = run("autoscroll-advance")
        self.assertEqual(res["scheduledAfterResume"], 1)
        self.assertEqual(res["callsAfter"], 1)
        self.assertFalse(res["advancingAfter"])


if __name__ == "__main__":
    unittest.main()
