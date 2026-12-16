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


if __name__ == "__main__":
    unittest.main()
