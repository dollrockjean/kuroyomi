"""Cold review (Gemini, 2026-12-15) of the burn-12-15 sync changes.

1. A save queued while an offline-queue flush was already running only went out at some later trigger; now one
   follow-up pass sends it right after the running flush.
2. Library-open reconcile gave up silently when /api/sync/state answered 401 (device not known to the account);
   now it relinks the device once and reads the state again.
"""
import unittest
from tests.test_reader_sync_audit import run, NODE


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class FlushFollowUpTests(unittest.TestCase):
    def test_save_queued_mid_flush_goes_out_right_after_it(self):
        res = run("flush-followup", "followup")
        self.assertEqual(sorted(res["sent"]), ["a", "b"], "the save queued mid-flush was left waiting")
        self.assertEqual(res["queued"], [])
        self.assertTrue(res["sameFollowUp"], "each caller started its own follow-up pass")
        self.assertFalse(res["flushPending"])
        self.assertFalse(res["followUpPending"])

    def test_follow_up_that_cannot_send_keeps_the_save(self):
        res = run("flush-followup", "offline")
        self.assertEqual(res["sent"], ["a"])
        self.assertEqual(res["queued"], ["b"])
        self.assertFalse(res["followUpPending"])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class StateRelinkTests(unittest.TestCase):
    def test_state_401_relinks_and_reconciles(self):
        res = run("state-401-relink", "ok")
        self.assertEqual(res["registerCalls"], 1)
        self.assertEqual(res["stateCalls"], 2)
        self.assertEqual(res["result"], {"pushed": 0, "pulled": 1})
        self.assertEqual(res["chapterId"], "theirs")

    def test_state_401_with_failed_relink_changes_nothing(self):
        res = run("state-401-relink", "fail")
        self.assertEqual(res["stateCalls"], 1)
        self.assertEqual(res["result"], {"pushed": 0, "pulled": 0, "error": "unauthorized"},
                         "reconcile must say it was refused, not look like 'already in sync'")
        self.assertEqual(res["chapterId"], "mine")


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class FlushFollowUpRejectTests(unittest.TestCase):
    def test_follow_up_still_runs_when_the_first_flush_rejects(self):
        res = run("flush-followup-throws")
        self.assertTrue(res["firstRejected"])
        self.assertFalse(res["followUpRejected"])
        self.assertEqual(res["sent"], ["n"], "the follow-up pass did not send the save")
        self.assertEqual(res["queued"], 0)
        self.assertIsNone(res["flushPromise"])
        self.assertIsNone(res["flushFollowUp"])


if __name__ == "__main__":
    unittest.main()
