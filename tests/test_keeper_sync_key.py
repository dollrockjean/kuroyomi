"""The PC keeper sends its sync key in the body of the progress and settings POSTs it makes, so the write gate
(device token or sync key of the account) lets them through even before its device token is registered."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import byob_keeper  # noqa: E402


class KeeperSyncKeyTests(unittest.TestCase):
    def test_progress_and_settings_posts_carry_the_sync_key(self):
        with tempfile.TemporaryDirectory() as d:
            def put(name, obj):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    json.dump(obj, f)
            put("keeper.json", {"base_url": "http://x.invalid", "user_id": "u1", "sync_key": "KEY-AAAA-BBBB", "device_token": "dev_t"})
            put("state.json", {"linked": True})
            put("progress.json", {"n1": {"novel_id": "n1", "volume_id": "v", "chapter_id": "c", "paragraph_index": 2,
                                         "scroll_percent": 5, "updated_at": 100}})
            put("settings.json", {"updated_at": 100, "font_size": 20})
            keeper = byob_keeper.Keeper(d)
            posts = []

            def fake_req(method, path, body=None, timeout=60):
                if method == "POST":
                    posts.append((path, body))
                    return {"success": True}
                if path.startswith("/health"):
                    return {"boot_id": "b1", "version": "t"}
                if path.startswith("/api/sync/state"):
                    return {"exists": True, "novels": [{"id": "n1", "chapter_count": 1, "updated_at": 0}], "progress": [], "settings": {}}
                return {}  # /api/backup: nothing to save

            keeper.req = fake_req
            keeper.run_once()
            by_path = {p: b for p, b in posts}
            self.assertIn("/api/progress", by_path)
            self.assertIn("/api/settings", by_path)
            self.assertEqual(by_path["/api/progress"].get("sync_key"), "KEY-AAAA-BBBB")
            self.assertEqual(by_path["/api/settings"].get("sync_key"), "KEY-AAAA-BBBB")

    def _run_keeper(self, post_result):
        """Run one keeper pass whose progress and settings POSTs are answered with post_result; return keeper.log."""
        with tempfile.TemporaryDirectory() as d:
            def put(name, obj):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    json.dump(obj, f)
            put("keeper.json", {"base_url": "http://x.invalid", "user_id": "u1", "sync_key": "KEY-AAAA-BBBB", "device_token": "dev_t"})
            put("state.json", {"linked": True})
            put("progress.json", {"n1": {"novel_id": "n1", "volume_id": "v", "chapter_id": "c", "paragraph_index": 2,
                                         "scroll_percent": 5, "updated_at": 100}})
            put("settings.json", {"updated_at": 100, "font_size": 20})
            keeper = byob_keeper.Keeper(d)

            def fake_req(method, path, body=None, timeout=60):
                if method == "POST":
                    return post_result
                if path.startswith("/health"):
                    return {"boot_id": "b1", "version": "t"}
                if path.startswith("/api/sync/state"):
                    return {"exists": True, "novels": [{"id": "n1", "chapter_count": 1, "updated_at": 0}], "progress": [], "settings": {}}
                return {}

            keeper.req = fake_req
            keeper.run_once()
            with open(os.path.join(d, "keeper.log"), encoding="utf-8") as f:
                return f.read()

    def test_log_says_did_not_take_when_server_refuses_as_older_or_errors(self):
        for answer in ({"success": True, "applied": False}, {"error": "x"}):
            with self.subTest(answer=answer):
                log = self._run_keeper(answer)
                self.assertEqual(log.count("did not take"), 2, log)
                self.assertNotIn("sent newer", log)

    def test_log_says_sent_newer_when_server_took_it(self):
        log = self._run_keeper({"success": True})
        self.assertIn("sent newer reading spot", log)
        self.assertIn("sent newer settings", log)
        self.assertNotIn("did not take", log)


if __name__ == "__main__":
    unittest.main()
