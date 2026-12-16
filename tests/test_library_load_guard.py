"""App.loadLibrary must only re-upload the offline mirror (Auto-Shield) when the server really listed its books.

Runs the real public/js/app.js loadLibrary in Node (see library_load_harness.js) with a fake fetch and a 2-book mirror.
"""
import json
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.join(HERE, "library_load_harness.js")
NODE = shutil.which("node")


def run(*args):
    out = subprocess.run([NODE, HARNESS, *args], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (args, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class LibraryLoadGuardTests(unittest.TestCase):
    def test_401_on_book_list_shows_mirror_and_uploads_nothing(self):
        res = run("401")
        self.assertFalse(res["restoreSent"], "a 401 must not trigger a full-library re-upload")
        self.assertEqual(res["novels"], ["a", "b"])
        self.assertEqual(len(res["toasts"]), 1)
        self.assertIn("not linked", res["toasts"][0])

    def test_timeout_on_book_list_shows_mirror_and_uploads_nothing(self):
        res = run("timeout")
        self.assertFalse(res["restoreSent"], "a network failure must not trigger a full-library re-upload")
        self.assertEqual(res["novels"], ["a", "b"])

    def test_empty_server_list_still_restores_both_books(self):
        res = run("server-empty")
        self.assertTrue(res["restoreSent"])
        self.assertEqual(sorted(res["restoreNovelIds"]), ["a", "b"])

    def test_server_that_has_the_books_gets_no_restore(self):
        res = run("server-has-them")
        self.assertFalse(res["restoreSent"])
        self.assertEqual(res["novels"], ["a", "b"])


    # ---- round 3: a broken answer, a stalled body, the toast reset, the empty mirror, the badge ----
    def assert_mirror_shown_with_one_unreachable_toast(self, res):
        self.assertFalse(res["restoreSent"], "a broken book list must not trigger a full-library re-upload")
        self.assertEqual(res["novels"], ["a", "b"])
        self.assertEqual(len(res["toasts"]), 1)
        self.assertIn("Could not reach your library", res["toasts"][0])

    def test_200_with_a_body_that_is_not_json_counts_as_unreachable(self):
        self.assert_mirror_shown_with_one_unreachable_toast(run("bad-json"))

    def test_200_json_without_a_novels_array_counts_as_unreachable(self):
        self.assert_mirror_shown_with_one_unreachable_toast(run("no-novels-array"))

    def test_stalled_body_is_cut_off_by_the_20s_timer_and_the_mirror_shows(self):
        res = run("stall-body")
        self.assertFalse(res["hung"], "loadLibrary never settled after the 20 s timer fired")
        self.assert_mirror_shown_with_one_unreachable_toast(res)

    def test_toast_shows_again_after_a_good_load_but_once_for_two_refusals_in_a_row(self):
        res = run("seq:401,401")
        self.assertEqual([len(t) for t in res["toastsPerStep"]], [1, 0])
        res = run("seq:401,ok,401")
        self.assertEqual([len(t) for t in res["toastsPerStep"]], [1, 0, 1])
        self.assertIn("not linked", res["toastsPerStep"][2][0])

    def test_refused_load_with_an_empty_mirror_says_nothing_is_saved_here(self):
        for mode in ("empty-mirror-401", "empty-mirror-timeout"):
            res = run(mode)
            self.assertFalse(res["restoreSent"], mode)
            self.assertEqual(res["novels"], [], mode)
            self.assertEqual(len(res["toasts"]), 1, mode)
            self.assertIn("Nothing is saved on this device", res["toasts"][0], mode)

    def test_sync_badge_says_not_linked_for_401_and_saved_copy_for_an_outage(self):
        self.assertEqual(run("401")["badgeText"], "NOT LINKED")
        self.assertEqual(run("timeout")["badgeText"], "SAVED COPY")
        self.assertEqual(run("bad-json")["badgeText"], "SAVED COPY")

    def test_phone_offline_gets_no_toast_and_no_badge_change(self):
        res = run("offline")
        self.assertEqual(res["toasts"], [])
        self.assertEqual(res["statuses"], [])
        self.assertEqual(res["novels"], ["a", "b"])
        self.assertFalse(res["restoreSent"])


if __name__ == "__main__":
    unittest.main()
