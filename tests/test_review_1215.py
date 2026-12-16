"""12-15 fresh-eyes review (burn-12-15-review): failures that used to pass silently.

Keeper: a book copy the server would not send, or a newer reading spot / settings it refused outright, left the PC
copy stale while the pass logged "ok" and --once exited 0. They are now counted and make the pass a warning."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import byob_keeper  # noqa: E402


def http_error(code, body=b'{"error": "nope"}'):
    return urllib.error.HTTPError("http://x.invalid", code, "err", {}, io.BytesIO(body))


def make_keeper_dir(d, books=(), progress=None):
    def put(name, obj):
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)
    put("keeper.json", {"base_url": "http://x.invalid", "user_id": "u1", "sync_key": "KEY-AAAA-BBBB", "device_token": "dev_t"})
    put("state.json", {"linked": True})
    if progress is not None:
        put("progress.json", progress)
    os.makedirs(os.path.join(d, "books"), exist_ok=True)
    for nid in books:
        put(os.path.join("books", f"{nid}.json"), {"novels": [{"id": nid, "title": f"Book {nid}", "updated_at": 1}],
                                                   "volumes": [], "chapters": [{"id": "c", "novel_id": nid}]})


def log_text(d):
    p = os.path.join(d, "keeper.log")
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


def run_main(d):
    orig_argv = sys.argv
    sys.argv = ["byob_keeper.py", "--data", d, "--once"]
    try:
        return byob_keeper.main()
    finally:
        sys.argv = orig_argv


class KeeperFailuresAreNotOkTests(unittest.TestCase):
    def server(self, backup=None, progress_post=None, state_progress=()):
        """A fake server: one book "b1" on the server (3 chapters, newer than any local copy)."""
        def fake_req(keeper, method, path, body=None, timeout=60):
            if path.startswith("/health"):
                return {"boot_id": "boot1"}
            if path.startswith("/api/sync/state"):
                return {"exists": True, "novels": [{"id": "b1", "title": "Book one", "chapter_count": 3, "updated_at": 50}],
                        "progress": list(state_progress), "settings": {}}
            if path.startswith("/api/backup"):
                if backup is not None:
                    return backup()
                return {"novels": [{"id": "b1", "title": "Book one", "updated_at": 50}], "volumes": [],
                        "chapters": [{"id": f"c{i}", "novel_id": "b1"} for i in range(3)]}
            if method == "POST" and path == "/api/progress":
                if progress_post is not None:
                    return progress_post()
                return {"success": True}
            return {}
        return fake_req

    def test_a_book_copy_the_server_refuses_makes_the_pass_a_warning(self):
        with tempfile.TemporaryDirectory() as d:
            make_keeper_dir(d)

            def refuse():
                raise http_error(500, b'{"error": "boom"}')

            with mock.patch.object(byob_keeper.Keeper, "req", self.server(backup=refuse)):
                res = byob_keeper.Keeper(d).run_once()
                self.assertEqual(res["failed_copies"], 1, "a refused book copy was not counted")
                self.assertEqual(run_main(d), 1, "--once exited 0 although the book copy failed")
            self.assertIn("server refused copy of Book one", log_text(d))
            self.assertIn("warn {", log_text(d))
            self.assertFalse(os.path.exists(os.path.join(d, "books", "b1.json")))

    def test_a_copy_answer_without_the_book_is_counted_and_logged(self):
        with tempfile.TemporaryDirectory() as d:
            make_keeper_dir(d)
            with mock.patch.object(byob_keeper.Keeper, "req", self.server(backup=lambda: {"error": "no such book"})):
                res = byob_keeper.Keeper(d).run_once()
            self.assertEqual(res["failed_copies"], 1)
            self.assertIn("server sent no copy of Book one: no such book", log_text(d))

    def test_a_refused_newer_reading_spot_makes_the_pass_a_warning(self):
        with tempfile.TemporaryDirectory() as d:
            make_keeper_dir(d, books=["b1"], progress={"b1": {"novel_id": "b1", "chapter_id": "c2", "updated_at": 900}})

            def refuse():
                raise http_error(401)

            fake = self.server(progress_post=refuse,
                               state_progress=[{"novel_id": "b1", "chapter_id": "c0", "updated_at": 100}])
            with mock.patch.object(byob_keeper.Keeper, "req", fake):
                res = byob_keeper.Keeper(d).run_once()
                self.assertEqual(res["failed_sends"], 1, "a refused newer reading spot was not counted")
                self.assertEqual(run_main(d), 1)
            self.assertIn("server refused reading spot for b1: HTTP 401", log_text(d))

    def test_a_spot_refused_only_as_older_is_not_a_failure(self):
        # applied:false means another device saved a newer spot meanwhile: normal, not the keeper failing
        with tempfile.TemporaryDirectory() as d:
            make_keeper_dir(d, books=["b1"], progress={"b1": {"novel_id": "b1", "chapter_id": "c2", "updated_at": 900}})
            fake = self.server(progress_post=lambda: {"success": True, "applied": False},
                               state_progress=[{"novel_id": "b1", "chapter_id": "c0", "updated_at": 100}])
            with mock.patch.object(byob_keeper.Keeper, "req", fake):
                res = byob_keeper.Keeper(d).run_once()
            self.assertEqual(res["failed_sends"], 0)

    def test_a_clean_pass_is_ok_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as d:
            make_keeper_dir(d)
            with mock.patch.object(byob_keeper.Keeper, "req", self.server()):
                res = byob_keeper.Keeper(d).run_once()
                self.assertEqual((res["failed_copies"], res["failed_sends"], res["refused"]), (0, 0, 0))
                self.assertEqual(run_main(d), 0)
            self.assertTrue(os.path.exists(os.path.join(d, "books", "b1.json")))
            self.assertIn("ok {", log_text(d))


_NODE = shutil.which("node")
_REVIEW_HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_1215_harness.js")


def run_review_harness(name):
    out = subprocess.run([_NODE, _REVIEW_HARNESS, name], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (name, out.stderr[-1500:]))
    res = json.loads(out.stdout.strip().splitlines()[-1])
    if isinstance(res, dict) and "harnessError" in res:
        raise AssertionError("scenario %s errored: %s" % (name, res["harnessError"][:600]))
    return res


@unittest.skipUnless(_NODE, "node is not installed on this machine")
class AppPillAndRestoreTests(unittest.TestCase):
    """The sync pill tells the truth about queued reading spots; refused restores are said; unclaimed accounts are claimed."""

    def test_flush_fail_shows_local_only(self):
        r = run_review_harness("flush-fail")
        self.assertEqual(r["label"], "LOCAL ONLY")
        self.assertEqual(r["queue"], ["a"])

    def test_flush_partial_keeps_local_only(self):
        r = run_review_harness("flush-partial")
        self.assertEqual(r["label"], "LOCAL ONLY")
        self.assertEqual(r["queue"], ["b"])

    def test_flush_all_sent_says_synced(self):
        r = run_review_harness("flush-all-sent")
        self.assertEqual(r["label"], "SYNCED")
        self.assertEqual(r["queue"], [])

    def test_flush_foreign_only_leaves_label(self):
        r = run_review_harness("flush-foreign-only")
        self.assertEqual(r["label"], "SAVED")

    def test_flush_keeps_saved_copy_label(self):
        r = run_review_harness("flush-keeps-saved-copy")
        self.assertEqual(r["label"], "SAVED COPY")

    def test_online_with_queue_never_says_online(self):
        r = run_review_harness("online-with-queue")
        self.assertNotIn(["synced", "ONLINE"], r["queued"]["calls"])
        self.assertEqual(r["queued"]["label"], "LOCAL ONLY")
        self.assertEqual(r["empty"]["label"], "ONLINE")

    def test_live_save_with_queue_stays_local_only(self):
        r = run_review_harness("live-save-with-queue")
        self.assertEqual(r["label"], "LOCAL ONLY")

    def test_reconcile_claims_unclaimed_account(self):
        r = run_review_harness("reconcile-unclaimed")
        self.assertGreaterEqual(r["unclaimed"], 1)
        self.assertEqual(r["claimed"], 0)

    def test_unlink_sends_sync_key(self):
        r = run_review_harness("unlink-sends-key")
        self.assertEqual((r["body"] or {}).get("sync_key"), "KEY-AAAA-BBBB")

    def test_restore_refused_is_said_and_not_retried(self):
        r = run_review_harness("restore-refused")
        self.assertIs(r["first"], False)
        joined = " ".join(r["toastsFirst"])
        self.assertIn("Could not put 2 book(s) back on the server", joined)
        self.assertIn("not linked", joined)
        self.assertEqual(r["keySent"], "KEY-AAAA-BBBB")
        self.assertIs(r["second"], False)
        self.assertEqual(r["secondFetches"], 0)
        self.assertEqual(r["otherAccountFetches"], 1, "one account's refusal held back another account's restore")
        self.assertIs(r["third"], True)
        self.assertIn("Auto-restored 2", " ".join(r["toastsThird"]))
        self.assertIs(r["fourth"], False)
        self.assertIn("did not answer", " ".join(r["toastsFourth"]))

    def test_clear_offline_copy_respects_queue(self):
        r = run_review_harness("clear-offline-copy")
        self.assertEqual(r["queued"], "LOCAL ONLY")
        self.assertEqual(r["empty"], "SYNCED")


if __name__ == "__main__":
    unittest.main()
