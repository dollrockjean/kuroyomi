"""Round 2 sync fixes: offline queue strikes, stalled body, settings kept until sent, reconcile push check,
the 401 relink-and-retry in the storage.js fetch wrapper, and the app.js auto-restore guard.

Runs the real public/js files in Node through reader_sync_harness.js (scenarios named r2-*).
"""
import os
import re
import unittest

from tests.test_reader_sync_audit import run, NODE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class QueueStrikeTests(unittest.TestCase):
    def tries(self, mode):
        return run("r2-queue-strike", mode)["history"]

    def test_fresh_503_with_html_body_is_kept_with_no_strike(self):
        self.assertEqual(self.tries("503html"), [0] * 10)

    def test_fresh_500_json_is_kept_with_no_strike(self):
        self.assertEqual(self.tries("500json"), [0] * 10)

    def test_429_is_never_a_strike(self):
        self.assertEqual(self.tries("429json"), [0] * 10)

    def test_400_counts_strikes_and_drops_after_eight(self):
        self.assertEqual(self.tries("400json"), [1, 2, 3, 4, 5, 6, 7] + ["dropped"] * 3)

    def test_200_without_success_counts_strikes(self):
        self.assertEqual(self.tries("200nosuccess")[:3], [1, 2, 3])
        self.assertEqual(self.tries("200nosuccess")[7], "dropped")

    def test_old_record_with_503_counts_strikes(self):
        # Final half hour (cold review): an outage never strikes, however old the save. Before, a spot saved during
        # 3+ days offline was dropped after 8 flushes against a server that was only waking up.
        self.assertEqual(self.tries("old503"), [0] * 10)

    def test_a_save_older_than_45_days_is_bounded_even_by_outages(self):
        # Gemini cold read: with no age rule at all a save could be retried forever against a broken proxy.
        self.assertEqual(self.tries("ancient503"), [1, 2, 3, 4, 5, 6, 7] + ["dropped"] * 3)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class Foreign401Tests(unittest.TestCase):
    def test_other_accounts_save_under_401_is_dropped_after_eight_flushes(self):
        h = run("r2-foreign-401", "foreign")["history"]
        self.assertEqual(h[:7], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(h[7:], ["dropped"] * 3)

    def test_his_own_save_under_401_with_failed_relink_keeps_zero_tries(self):
        self.assertEqual(run("r2-foreign-401", "own")["history"], [0] * 10)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class StalledBodyTests(unittest.TestCase):
    def test_timeout_aborts_a_body_that_never_arrives_and_the_flush_settles(self):
        res = run("r2-stalled-body")
        self.assertEqual(res["liveTimersFired"], 1, "the 15 s timer must still be armed while the body is read")
        self.assertTrue(res["settled"], "the flush hung on a stalled body")
        self.assertEqual(res["queued"], 1, "the save must stay queued")
        self.assertTrue(res["flushPromiseNull"])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class SettingsPendingTests(unittest.TestCase):
    def test_503_keeps_settings_pending_and_resend_sends_same_stamp(self):
        res = run("r2-settings", "pending-resend")
        self.assertTrue(res["hasResend"], "resendPendingSettings is missing")
        self.assertTrue(res["pendingAfterFirst"])
        self.assertEqual(res["localFontSize"], 20)
        self.assertEqual(res["posts"], 2)
        self.assertTrue(res["sameStamp"], "the re-send must keep the original changed_at stamp")
        self.assertFalse(res["pendingAfterResend"])
        self.assertEqual(res["localFontSizeAfter"], 20)

    def test_failed_tapped_just_now_resend_stays_pending_and_adopts_nothing(self):
        res = run("r2-settings", "tapped-resend")
        self.assertEqual(res["postsAfterFirst"], 2, "expected the first send and the tapped-just-now re-send")
        self.assertTrue(res["pendingAfterFirst"])
        self.assertEqual(res["adopted"], 0, "the server copy must not replace his newer tap")
        self.assertEqual(res["localFontSize"], 20)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ReconcilePushTests(unittest.TestCase):
    def test_push_answered_200_without_success_is_not_counted(self):
        res = run("r2-reconcile-refused")
        self.assertEqual(res["posts"], 1)
        self.assertEqual(res["result"]["pushed"], 0)
        self.assertEqual(res["chapterId"], "mine")
        self.assertEqual(res["savedAt"], 9000000)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class FetchWrapperTests(unittest.TestCase):
    def test_get_401_relinks_and_retries_once_with_token_on_both(self):
        res = run("r2-wrapper", "get-401-relink")
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["registers"], 1)
        self.assertEqual(res["sent"], 2)
        self.assertTrue(all(t and t.startswith("dev_") for t in res["tokens"]), res["tokens"])

    def test_get_401_with_failing_relink_returns_the_401_without_throwing(self):
        res = run("r2-wrapper", "get-401-relink-fails")
        self.assertIsNone(res["threw"])
        self.assertEqual(res["status"], 401)
        self.assertEqual(res["sent"], 1)

    def test_post_401_is_not_retried_by_the_wrapper(self):
        res = run("r2-wrapper", "post-401")
        self.assertEqual(res["sent"], 1)
        self.assertEqual(res["registers"], 0)

    def test_device_session_401_is_not_retried(self):
        res = run("r2-wrapper", "device-session")
        self.assertEqual(res["sent"], 1)
        self.assertEqual(res["registers"], 0)

    def test_cross_origin_get_401_is_not_retried_and_carries_no_token(self):
        res = run("r2-wrapper", "cross-origin")
        self.assertEqual(res["sent"], 1)
        self.assertEqual(res["registers"], 0)
        self.assertEqual(res["tokens"], [None])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class NextRoundQueueAndSettingsTests(unittest.TestCase):
    """Raised by the last cold reviews and fixed in the next round."""

    def test_two_accounts_on_one_device_each_keep_their_save_for_a_book(self):
        res = run("r5-two-accounts")
        self.assertEqual(res["queuedBoth"], ["guest", "u1"], "a guest save replaced his own account's save")
        self.assertEqual(res["afterNewer"], ["guest:1", "u1:3"])
        self.assertEqual(res["afterOutage"], ["guest:1", "u1:3"], "a flush merged the two accounts' saves")

    def test_a_save_for_a_lost_book_is_kept_but_not_forever(self):
        res = run("queue-strikes", "missing-ancient")
        self.assertEqual(res["tries"][:7], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(res["left"][7:], [0, 0, 0], "a save for a book gone 45+ days was kept forever")

    def test_a_refused_settings_save_is_not_re_sent_on_every_reconnect(self):
        res = run("r5-settings-answer", "400")
        self.assertFalse(res["pending"], "a settings value the server refuses was queued to be re-sent")
        self.assertEqual(res["kept"], "big", "the change was dropped from this device")

    def test_a_full_phone_storage_frees_covers_and_keeps_the_waiting_spot(self):
        res = run("r5-queue-quota")
        self.assertTrue(res["ok"])
        self.assertEqual(res["queued"], 1, "the waiting reading spot was lost because storage was full")
        self.assertFalse(res["coverLeft"])

    def test_a_refused_reconcile_push_is_not_counted_and_the_newer_spot_wins_next_time(self):
        res = run("r5-reconcile-refused")
        self.assertEqual(res["pushes"], 1)
        self.assertEqual(res["pushed"], 0, "a push the server refused was counted as done")
        self.assertLessEqual(res["savedAt"], 1_700_000_200 * 1000 - 2000,
                             "the refused spot kept its stamp and would be pushed again at every library open")
        self.assertEqual(res["chapter"], "c-local")

    def test_an_outage_still_keeps_the_settings_pending(self):
        for status in ("503", "429"):
            with self.subTest(status=status):
                self.assertTrue(run("r5-settings-answer", status)["pending"])


if __name__ == "__main__":
    unittest.main()
