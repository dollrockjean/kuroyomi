"""POST /api/progress and POST /api/settings need the account's device token or sync key."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid

import database
import sample_books
import server


class ProgressWriteGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls._old_db_env = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = os.path.join(cls.tmp, "gate.db")
        database.DB_PATH = os.environ["READER_DB_PATH"]
        database.init_db()
        server.RATE_LIMITER = server.RateLimiter()
        cls.httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.NovelReaderHandler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.owner = cls.register("owner")
        cls.other = cls.register("other")
        cls.novel_id = sample_books.seed_demo_novel(cls.owner["user"])
        conn = database.get_db()
        cur = conn.cursor()
        cur.execute("SELECT id, volume_id FROM chapters WHERE novel_id = ? ORDER BY global_index ASC", (cls.novel_id,))
        cls.chapters = [dict(r) for r in cur.fetchall()]
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.RATE_LIMITER = server.RateLimiter()
        os.environ.pop("BYOB_OPEN_PROGRESS_WRITES", None)
        if cls._old_db_env is None:
            os.environ.pop("READER_DB_PATH", None)
        else:
            os.environ["READER_DB_PATH"] = cls._old_db_env

    def setUp(self):
        os.environ.pop("BYOB_OPEN_PROGRESS_WRITES", None)

    @classmethod
    def call(cls, path, body, token=None):
        hdrs = {"Content-Type": "application/json"}
        if token:
            hdrs["X-Device-Token"] = token
        req = urllib.request.Request(cls.base + path, data=json.dumps(body).encode(), method="POST", headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    @classmethod
    def register(cls, name):
        token = "dev_" + uuid.uuid4().hex
        status, data = cls.call("/api/auth/register-device", {"sync_key": "", "device_token": token, "device_name": name})
        assert status == 200 and data["success"], data
        return {"user": data["user_id"], "key": data["sync_key"], "token": token}

    def progress_body(self, user, idx=1, **extra):
        ch = self.chapters[idx]
        body = {"user_id": user, "novel_id": self.novel_id, "volume_id": ch["volume_id"], "chapter_id": ch["id"],
                "paragraph_index": 7, "scroll_percent": 40.0}
        body.update(extra)
        return body

    def stored_progress(self, user):
        conn = database.get_db()
        try:
            cur = conn.cursor()
            cur.execute("SELECT chapter_id, paragraph_index FROM reading_progress WHERE user_id = ? AND novel_id = ?", (user, self.novel_id))
            row = cur.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def stored_font(self, user):
        conn = database.get_db()
        try:
            cur = conn.cursor()
            cur.execute("SELECT font_size FROM user_settings WHERE user_id = ?", (user,))
            row = cur.fetchone()
            return row["font_size"] if row else None
        finally:
            conn.close()

    # ---- progress
    def test_progress_without_token_or_key_is_refused_and_nothing_changes(self):
        before = self.stored_progress(self.owner["user"])
        status, _ = self.call("/api/progress", self.progress_body(self.owner["user"], 2, paragraph_index=99))
        self.assertEqual(status, 401)
        self.assertEqual(self.stored_progress(self.owner["user"]), before)

    def test_progress_with_someone_elses_token_is_refused(self):
        status, _ = self.call("/api/progress", self.progress_body(self.owner["user"]), token=self.other["token"])
        self.assertEqual(status, 401)
        status, _ = self.call("/api/progress", self.progress_body(self.owner["user"]), token="dev_nonsense")
        self.assertEqual(status, 401)

    def test_progress_with_own_token_is_saved(self):
        status, data = self.call("/api/progress", self.progress_body(self.owner["user"], 1, paragraph_index=11), token=self.owner["token"])
        self.assertEqual(status, 200, data)
        self.assertTrue(data["success"])
        self.assertEqual(self.stored_progress(self.owner["user"])["paragraph_index"], 11)

    def test_progress_with_sync_key_in_body_is_saved(self):
        status, data = self.call("/api/progress", self.progress_body(self.owner["user"], 1, paragraph_index=12, sync_key=self.owner["key"]))
        self.assertEqual(status, 200, data)
        self.assertEqual(self.stored_progress(self.owner["user"])["paragraph_index"], 12)

    def test_progress_for_an_account_that_does_not_exist_yet_is_allowed(self):
        status, data = self.call("/api/progress", self.progress_body("brand_new_" + uuid.uuid4().hex[:8]))
        self.assertEqual(status, 200, data)

    def test_open_switch_lets_a_tokenless_write_through(self):
        os.environ["BYOB_OPEN_PROGRESS_WRITES"] = "1"
        status, data = self.call("/api/progress", self.progress_body(self.owner["user"], 1, paragraph_index=13))
        self.assertEqual(status, 200, data)
        self.assertEqual(self.stored_progress(self.owner["user"])["paragraph_index"], 13)
        status, _ = self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 23})
        self.assertEqual(status, 200)

    def test_guest_progress_is_exempt(self):
        # "guest" is the shared spot for a reader with no account: it has no device to prove.
        for _ in range(2):
            status, data = self.call("/api/progress", self.progress_body(None))
            self.assertEqual(status, 200, data)
        status, data = self.call("/api/progress", self.progress_body("guest"))
        self.assertEqual(status, 200, data)

    # ---- settings
    def test_settings_without_token_or_key_is_refused_and_nothing_changes(self):
        self.assertEqual(self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 20}, token=self.owner["token"])[0], 200)
        status, _ = self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 31})
        self.assertEqual(status, 401)
        self.assertEqual(self.stored_font(self.owner["user"]), 20)

    def test_settings_with_wrong_token_is_refused(self):
        status, _ = self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 31}, token=self.other["token"])
        self.assertEqual(status, 401)

    def test_settings_with_own_token_or_sync_key_are_saved(self):
        status, _ = self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 21}, token=self.owner["token"])
        self.assertEqual(status, 200)
        self.assertEqual(self.stored_font(self.owner["user"]), 21)
        status, _ = self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 22, "sync_key": self.owner["key"]})
        self.assertEqual(status, 200)
        self.assertEqual(self.stored_font(self.owner["user"]), 22)

    def test_settings_for_an_account_that_does_not_exist_yet_is_allowed(self):
        status, _ = self.call("/api/settings", {"user_id": "fresh_" + uuid.uuid4().hex[:8], "font_size": 18})
        self.assertEqual(status, 200)

    def test_settings_without_user_id_stays_a_400(self):
        status, _ = self.call("/api/settings", {"font_size": 18})
        self.assertEqual(status, 400)

    # ---- added 2026-12-15 (test-gap burn)
    def test_progress_with_a_non_string_user_id_is_refused_and_nothing_changes(self):
        before = self.stored_progress(self.owner["user"])
        for bad in ([self.owner["user"]], 12345, {"id": self.owner["user"]}):
            status, _ = self.call("/api/progress", self.progress_body(bad, 2, paragraph_index=98))
            self.assertIn(status, (400, 401), "user_id %r was not refused" % (bad,))
            self.assertEqual(self.stored_progress(self.owner["user"]), before)

    def test_settings_with_a_non_string_user_id_is_refused(self):
        self.assertEqual(self.call("/api/settings", {"user_id": self.owner["user"], "font_size": 24}, token=self.owner["token"])[0], 200)
        for bad in ([self.owner["user"]], 12345):
            status, _ = self.call("/api/settings", {"user_id": bad, "font_size": 33})
            self.assertIn(status, (400, 401), "user_id %r was not refused" % (bad,))
        self.assertEqual(self.stored_font(self.owner["user"]), 24)

    def test_settings_for_user_id_guest_skips_the_gate(self):
        # Pinned current behaviour (server.py: target "guest" is never checked): guest has no owner to prove.
        status, _ = self.call("/api/settings", {"user_id": "guest", "font_size": 19})
        self.assertEqual(status, 200)

    def test_open_writes_switch_values(self):
        owner = self.owner["user"]
        for value, expected in (("", 401), ("0", 401), ("false", 401), ("TRUE", 200), (" yes ", 200)):
            with self.subTest(value=value):
                os.environ["BYOB_OPEN_PROGRESS_WRITES"] = value
                try:
                    status, _ = self.call("/api/progress", self.progress_body(owner, 1, paragraph_index=5))
                finally:
                    os.environ.pop("BYOB_OPEN_PROGRESS_WRITES", None)
                self.assertEqual(status, expected)


    # ---- volume (12-11 audit: phantom volume)
    def test_wrong_or_missing_volume_id_uses_the_chapters_own_volume(self):
        def volumes():
            conn = database.get_db()
            try:
                cur = conn.cursor()
                cur.execute("SELECT id FROM volumes WHERE novel_id = ? ORDER BY id", (self.novel_id,))
                return [r[0] for r in cur.fetchall()]
            finally:
                conn.close()

        def stored_volume():
            conn = database.get_db()
            try:
                cur = conn.cursor()
                cur.execute("SELECT volume_id FROM reading_progress WHERE user_id = ? AND novel_id = ?", (self.owner["user"], self.novel_id))
                return cur.fetchone()[0]
            finally:
                conn.close()

        before = volumes()
        real = self.chapters[1]["volume_id"]
        for sent in ("vol_default", "vol_" + uuid.uuid4().hex[:8], None):
            body = self.progress_body(self.owner["user"], volume_id=sent)
            status, data = self.call("/api/progress", body, token=self.owner["token"])
            self.assertEqual(status, 200, data)
            self.assertEqual(stored_volume(), real, "spot saved under volume %r" % sent)
        self.assertEqual(volumes(), before, "a phantom volume row was created")


if __name__ == "__main__":
    unittest.main()
