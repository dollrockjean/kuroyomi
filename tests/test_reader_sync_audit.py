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

    def test_errored_live_save_is_queued_not_dropped(self):
        for mode in ("500-html", "500-json", "ok-nosuccess"):
            with self.subTest(mode=mode):
                res = run("errored-live-save", mode)
                self.assertEqual(res["queued"], [["nov-x", "c3"]], "an errored save was dropped")
                self.assertEqual(res["label"], "LOCAL ONLY")
                if mode.startswith("500"):
                    self.assertTrue(res["warned"], "no warning naming the novel and the HTTP status")

    def test_refused_live_save_does_not_show_saved(self):
        res = run("refused-not-saved", "live")
        self.assertNotEqual(res["label"], "SAVED")

    def test_replay_toast_excludes_refused_saves_but_queue_is_cleared(self):
        res = run("refused-not-saved", "queue")
        self.assertEqual(res["toasts"], ["Online: Synced 1 reading position(s)"])
        self.assertEqual(res["queueLeft"], 0, "a handled (refused) record must leave the queue")

    def test_hung_progress_posts_are_aborted_by_the_timeout(self):
        res = run("progress-timeout", "live")
        self.assertTrue(res["fired"], "no 15 s timer was armed for the live save")
        self.assertTrue(res["signalPassed"])
        self.assertTrue(res["aborted"])
        self.assertTrue(res["keepalive"], "live save lost keepalive")
        self.assertEqual(res["queued"], 1, "the aborted live save was not queued")
        res = run("progress-timeout", "queue")
        self.assertTrue(res["fired"])
        self.assertTrue(res["aborted"])
        self.assertEqual(res["queued"], 1)
        self.assertEqual(res["tries"], 0, "a timeout must not count as a strike")
        self.assertFalse(res["flagAfter"])
        res = run("progress-timeout", "reconcile")
        self.assertTrue(res["fired"])
        self.assertTrue(res["aborted"])
        self.assertEqual(res["pushed"], 0)
        self.assertEqual(res["localSavedAt"], 9000000)

    def test_queued_save_the_server_keeps_answering_with_errors_is_dropped_after_8(self):
        res = run("queue-strikes", "error")
        self.assertEqual(res["left"][:7], [1] * 7)
        self.assertEqual(res["tries"][:7], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(res["left"][7:], [0, 0, 0])
        self.assertTrue(res["warned"])

    def test_network_errors_and_missing_books_never_count_as_strikes(self):
        for mode in ("network", "missing"):
            with self.subTest(mode=mode):
                res = run("queue-strikes", mode)
                self.assertEqual(res["left"], [1] * 10)
                self.assertEqual(res["tries"], [0] * 10)

    def test_a_place_the_sleeping_server_missed_is_sent_again_by_itself(self):
        for mode in ("asleep", "network"):
            with self.subTest(mode=mode):
                res = run("queue-retry", mode)
                self.assertEqual(res["waits"][:6], [5000, 10000, 20000, 40000, 60000, 60000])
                self.assertEqual(res["during"], {"queued": 1, "tries": 0, "armed": 1})
                self.assertEqual((res["after"], res["armedAfter"], res["nextWait"]), (0, 0, 0))

    def test_no_retry_clock_for_a_missing_book_or_without_a_signal(self):
        self.assertEqual(run("queue-retry", "missing")["waits"], [])
        self.assertEqual(run("queue-retry", "offline"), {"posts": 1, "waits": [5000], "armed": False, "queued": 1})

    def test_autoscroll_pause_timer_cannot_advance_the_chapter_twice(self):
        res = run("autoscroll-advance")
        self.assertEqual(res["scheduledAfterResume"], 1)
        self.assertEqual(res["callsAfter"], 1)
        self.assertFalse(res["advancingAfter"])


if __name__ == "__main__":
    unittest.main()
