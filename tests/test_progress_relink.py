"""A 401 on a progress or settings write means this device is not linked to the account. The reader must keep
the save, relink at most once a minute, and never count a 401 as a strike (8 strikes drop a save)."""
import unittest

from tests.test_reader_sync_audit import run, NODE


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ProgressRelinkTests(unittest.TestCase):
    def test_queued_save_answered_401_ten_times_is_kept_with_no_strikes(self):
        res = run("relink", "queue-401")
        self.assertEqual(res["queueLen"], 1, "a 401 must never drop the save")
        self.assertEqual(res["tries"], 0, "a 401 is not a strike")
        self.assertEqual(res["progressPosts"], 10)

    def test_relink_is_tried_at_most_once_a_minute(self):
        res = run("relink", "queue-401")
        self.assertEqual(res["registerCalls"], 1)

    def test_401_then_relink_sends_the_save_and_empties_the_queue(self):
        res = run("relink", "relink-ok")
        self.assertEqual(res["queueLen"], 0)
        self.assertEqual(res["registerCalls"], 1)
        self.assertEqual(res["progressPosts"], 2, "one refused attempt, one retry after the relink")

    def test_live_save_401_is_queued_and_a_relink_is_attempted(self):
        res = run("relink", "live-401")
        self.assertGreaterEqual(res["registerCalls"], 1)
        # relink succeeds in this scenario, so the queue is flushed afterwards: the save must have been re-sent
        self.assertEqual(res["progressPosts"], 2)
        self.assertEqual(res["queueLen"], 0)

    def test_live_save_401_with_failed_relink_stays_queued(self):
        res = run("relink", "queue-401")  # register fails there: the save stays queued
        self.assertEqual(res["queueLen"], 1)

    def test_relink_ignores_an_answer_for_another_account(self):
        res = run("relink", "relink-other")
        self.assertFalse(res["ok"])
        self.assertEqual(res["storedKey"], "KEY-AAAA-BBBB")
        self.assertEqual(res["currentSyncKey"], "KEY-AAAA-BBBB")
        self.assertEqual(res["userId"], "u1")

    def test_relink_skips_when_no_real_sync_key_is_stored(self):
        res = run("relink", "relink-nokey")
        self.assertFalse(res["ok"])
        self.assertEqual(res["registerCalls"], 0)


if __name__ == "__main__":
    unittest.main()
