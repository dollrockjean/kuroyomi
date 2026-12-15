"""Library-open reconcile sends saves still in the offline queue and waits for them before it reads the server state.

Before 2026-12-15 reconcile started the queue flush without waiting and read the server state at the same time, so
it decided on a state that did not hold the queued save yet (cold review 2026-12-12, finding 2: no single time base).
"""
import unittest
from tests.test_reader_sync_audit import run, NODE


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ReconcileQueueFirstTests(unittest.TestCase):
    def test_queue_is_sent_before_the_state_is_read(self):
        res = run("reconcile-queue-first", "first")
        self.assertEqual(res["log"], ["post-start", "post-done", "state"], "state was read before the queued save landed")
        self.assertEqual(res["queued"], 0)
        self.assertEqual(res["chapterId"], "mine")
        self.assertEqual(res["savedAt"], 3000000, "local spot should carry the server-time stamp")
        self.assertEqual(res["result"], {"pushed": 0, "pulled": 0})
        self.assertEqual(res["posts"], 1, "the queued save was sent twice")

    def test_waits_for_a_flush_that_is_already_running(self):
        res = run("reconcile-queue-first", "running")
        self.assertEqual(res["posts"], 1, "reconcile started a second flush of the same save")
        self.assertLess(res["log"].index("release"), res["log"].index("state"),
                        "state was read while the queued save was still in flight")
        self.assertEqual(res["chapterId"], "mine")
        self.assertEqual(res["queued"], 0)

    def test_unsent_queued_save_is_not_pulled_over(self):
        res = run("reconcile-queue-first", "fails")
        self.assertEqual(res["queued"], 1, "the unsent save left the queue")
        self.assertEqual(res["chapterId"], "mine", "the server's older spot was pulled over an unsent save")
        self.assertEqual(res["result"], {"pushed": 0, "pulled": 0})

    def test_flush_that_throws_still_reads_state_and_does_not_pull_over_the_queued_book(self):
        res = run("reconcile-flush-throws")
        self.assertEqual(res["stateCalls"], 1, "reconcile gave up when the flush threw")
        self.assertEqual(res["chapterId"], "mine", "the server spot was pulled over a queued save")
        self.assertEqual(res["queued"], 1)
        self.assertEqual(res["result"], {"pushed": 0, "pulled": 0})
        self.assertEqual(res["posts"], 0)



if __name__ == "__main__":
    unittest.main()
