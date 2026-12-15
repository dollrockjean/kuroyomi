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


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class RelinkGapTests(unittest.TestCase):
    """Added 2026-12-15 (test-gap burn): settings 401, live 401 with the badge, reconcile push 401, relink edges."""

    def test_settings_401_relinks_once_and_sends_again(self):
        res = run("settings-401", "ok")
        self.assertEqual(res["registerCalls"], 1)
        self.assertEqual(res["settingsPosts"], 2)
        self.assertEqual(res["localTheme"], "mine-theme")

    def test_settings_401_with_failed_relink_keeps_local_and_adopts_nothing(self):
        res = run("settings-401", "fail")
        self.assertEqual(res["registerCalls"], 1)
        self.assertEqual(res["settingsPosts"], 1)
        self.assertFalse(res["adopted"], "the 401 body must never be adopted")
        self.assertEqual(res["localTheme"], "mine-theme")

    def test_live_save_401_with_failed_relink_is_queued_and_badge_says_local_only(self):
        res = run("live-401", "fail")
        self.assertEqual(res["queueLen"], 1)
        self.assertEqual(res["progressPosts"], 1)
        self.assertEqual(res["registerCalls"], 1)
        self.assertEqual(res["label"], "LOCAL ONLY")

    def test_live_save_401_then_relink_ok_ends_synced_not_local_only(self):
        res = run("live-401", "ok")
        self.assertIn(res["label"], ("SYNCED", "SAVED"))
        self.assertEqual(res["queueLen"], 0)
        self.assertEqual(res["progressPosts"], 2)

    def test_reconcile_push_401_relinks_and_pushes(self):
        res = run("reconcile-push-401", "ok")
        self.assertEqual(res["result"]["pushed"], 1)
        self.assertEqual(res["registerCalls"], 1)

    def test_reconcile_push_401_with_failed_relink_pushes_nothing_and_keeps_spot(self):
        res = run("reconcile-push-401", "fail")
        self.assertEqual(res["result"], {"pushed": 0, "pulled": 0})
        self.assertEqual(res["chapterId"], "mine")
        self.assertEqual(res["savedAt"], 9000000)

    def test_simultaneous_401_triggers_share_one_relink(self):
        self.assertEqual(run("relink-edges", "simultaneous")["registerCalls"], 1)

    def test_register_answering_success_false_is_not_a_relink(self):
        res = run("relink-edges", "success-false")
        self.assertFalse(res["ok"])
        self.assertEqual(res["storedKey"], "KEY-AAAA-BBBB")

    def test_register_answering_invalid_json_is_not_a_relink_and_keeps_the_key(self):
        res = run("relink-edges", "bad-json")
        self.assertFalse(res["ok"])
        self.assertEqual(res["storedKey"], "KEY-AAAA-BBBB")
        self.assertEqual(res["currentSyncKey"], "KEY-AAAA-BBBB")

    def test_register_fetch_throwing_is_not_a_relink(self):
        self.assertFalse(run("relink-edges", "throws")["ok"])

    def test_queue_of_two_all_401_is_sent_after_relink(self):
        res = run("queue2-401", "ok")
        self.assertEqual(res["sent"], ["a", "b"])
        self.assertEqual(res["queued"], [])
        self.assertEqual(res["registerCalls"], 1)

    def test_queue_of_two_all_401_with_failed_relink_loses_nothing_and_no_strikes(self):
        res = run("queue2-401", "fail")
        self.assertEqual(res["queued"], ["a", "b"])
        self.assertEqual(res["tries"], [0, 0])
        self.assertEqual(res["registerCalls"], 1)


if __name__ == "__main__":
    unittest.main()
