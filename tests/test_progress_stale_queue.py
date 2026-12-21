import os
import unittest
from unittest import mock

import database
import server
import sample_books

T0 = 1_900_000_000.0  # fixed "real" time, seconds


class MockHandler:
    def __init__(self):
        self.sent_json = None
        self.headers = {}

    def send_json(self, data, status=200):
        self.sent_json = data


class StaleQueueTests(unittest.TestCase):
    """A queued save whose stamp cannot be trusted (over 45 days old, or after its own send time) must not replace
    a stored place from another device. With nothing stored it still fills the empty slot."""

    @classmethod
    def setUpClass(cls):
        cls.test_db = os.path.join(os.path.dirname(__file__), "test_progress_stale_queue.db")
        for s in ("", "-wal", "-shm"):
            if os.path.exists(cls.test_db + s):
                os.remove(cls.test_db + s)
        database.DB_PATH = cls.test_db
        os.environ["READER_DB_PATH"] = cls.test_db
        database.init_db()
        cls.user_id = database.get_or_create_user("READER-STALEQ", "Stale Queue Test")
        cls.novel_id = sample_books.seed_demo_novel(cls.user_id)
        conn = database.get_db()
        cur = conn.cursor()
        cur.execute("SELECT id, volume_id FROM chapters WHERE novel_id = ? ORDER BY global_index ASC", (cls.novel_id,))
        cls.chapters = [dict(r) for r in cur.fetchall()]
        conn.close()

    @classmethod
    def tearDownClass(cls):
        for s in ("", "-wal", "-shm"):
            try:
                os.remove(cls.test_db + s)
            except OSError:
                pass

    def setUp(self):
        conn = database.get_db()
        conn.execute("DELETE FROM reading_progress WHERE user_id = ?", (self.user_id,))
        conn.commit()
        conn.close()

    def save(self, para, real_now, client_id, stamp_real, send_client_now=True):
        ch = self.chapters[0]
        body = {
            "user_id": self.user_id, "novel_id": self.novel_id, "volume_id": ch["volume_id"], "chapter_id": ch["id"],
            "paragraph_index": para, "scroll_percent": 0,
            "client_id": client_id, "client_ts": stamp_real * 1000,
        }
        if send_client_now:
            body["client_now"] = real_now * 1000
        h = MockHandler()
        with mock.patch("server.time.time", return_value=real_now):
            server.NovelReaderHandler.handle_api_post(h, "/api/progress", body)
        self.assertTrue(h.sent_json.get("success"), h.sent_json)
        return h.sent_json

    def stored(self):
        conn = database.get_db()
        row = conn.execute("SELECT paragraph_index, updated_at FROM reading_progress WHERE user_id = ? AND novel_id = ?",
                           (self.user_id, self.novel_id)).fetchone()
        conn.close()
        return None if row is None else (row[0], row[1])

    def test_over_45_days_old_does_not_replace_a_stored_place(self):
        self.save(20, T0 - 60, "pc", T0 - 60)
        out = self.save(10, T0, "phone", T0 - 50 * 86400)
        self.assertFalse(out["applied"])
        self.assertAlmostEqual(out["updated_at"], T0 - 60, delta=0.01)
        self.assertEqual(self.stored()[0], 20)

    def test_stamp_after_its_own_send_time_does_not_replace_a_stored_place(self):
        self.save(20, T0 - 60, "pc", T0 - 60)
        out = self.save(10, T0, "phone", T0 + 3600)      # clock corrected while offline: stamp is after the send time
        self.assertFalse(out["applied"])
        self.assertAlmostEqual(out["updated_at"], T0 - 60, delta=0.01)
        self.assertEqual(self.stored()[0], 20)

    def test_with_nothing_stored_the_save_still_lands_at_arrival_time(self):
        out = self.save(10, T0, "phone", T0 - 50 * 86400)
        self.assertTrue(out["applied"])
        self.assertEqual(self.stored()[0], 10)
        self.assertAlmostEqual(self.stored()[1], T0, delta=0.01)
        self.setUp()
        out = self.save(11, T0, "phone", T0 + 3600)
        self.assertTrue(out["applied"])
        self.assertAlmostEqual(self.stored()[1], T0, delta=0.01)

    def test_old_client_without_client_now_is_unchanged(self):
        self.save(20, T0 - 60, "pc", T0 - 60, send_client_now=False)
        out = self.save(10, T0, "phone", T0 - 50 * 86400, send_client_now=False)   # no client_now: arrival time wins as before
        self.assertTrue(out["applied"])
        self.assertEqual(self.stored()[0], 10)


if __name__ == "__main__":
    unittest.main()
