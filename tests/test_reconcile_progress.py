"""Library-open reconcileProgress: adopt the server's spot when a push is refused, store server time after a push."""
import unittest
from tests.test_reader_sync_audit import run, NODE


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ReconcileProgressTests(unittest.TestCase):
    def test_refused_push_adopts_server_spot_and_is_not_repeated(self):
        res = run("reconcile", "refused")
        self.assertEqual(res["chapterId"], "theirs")
        self.assertEqual(res["savedAt"], 2000000)
        self.assertEqual(res["paragraphIndex"], 7)
        self.assertEqual(res["posts"], 1, "the refused push was sent again")
        self.assertEqual(res["second"], {"pushed": 0, "pulled": 0})

    def test_accepted_push_stores_server_time_stamp(self):
        res = run("reconcile", "accepted")
        self.assertEqual(res["chapterId"], "mine")
        self.assertEqual(res["savedAt"], 4000000)
        self.assertEqual(len(res["ofOldPlace"]), 3)

    def test_newer_remote_spot_is_pulled(self):
        res = run("reconcile", "newer-remote")
        self.assertEqual(res["posts"], 0)
        self.assertEqual(res["chapterId"], "theirs")
        self.assertEqual(res["savedAt"], 5000000)
        self.assertEqual(res["ofOldPlace"], [], "percent or title of the old place kept for the new one")


if __name__ == "__main__":
    unittest.main()
