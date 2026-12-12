import os
import re
import unittest
from unittest import mock

import database
import server
import sample_books

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T0 = 1_900_000_000.0  # fixed "real" time, seconds


class MockHandler:
    def __init__(self):
        self.sent_json = None
        self.headers = {}

    def send_json(self, data, status=200):
        self.sent_json = data


class ClockSkewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_db = os.path.join(os.path.dirname(__file__), "test_progress_clock_skew.db")
        for s in ("", "-wal", "-shm"):
            if os.path.exists(cls.test_db + s):
                os.remove(cls.test_db + s)
        database.DB_PATH = cls.test_db
        os.environ["READER_DB_PATH"] = cls.test_db
        database.init_db()
        cls.user_id = database.get_or_create_user("READER-SKEWTEST", "Skew Test")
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

    def save(self, para, real_now, client_id, clock_offset_s, stamp_real=None, send_client_now=True, junk_now=None):
        """Device whose clock is real+clock_offset_s saves at real time stamp_real, arriving at real_now."""
        stamp_real = real_now if stamp_real is None else stamp_real
        ch = self.chapters[0]
        body = {
            "user_id": self.user_id, "novel_id": self.novel_id, "volume_id": ch["volume_id"], "chapter_id": ch["id"],
            "paragraph_index": para, "scroll_percent": 0,
            "client_id": client_id, "client_ts": (stamp_real + clock_offset_s) * 1000,
        }
        if junk_now is not None:
            body["client_now"] = junk_now
        elif send_client_now:
            body["client_now"] = (real_now + clock_offset_s) * 1000
        h = MockHandler()
        with mock.patch("server.time.time", return_value=real_now):
            server.NovelReaderHandler.handle_api_post(h, "/api/progress", body)
        self.assertTrue(h.sent_json.get("success"), h.sent_json)
        return h.sent_json

    def stored_para(self):
        conn = database.get_db()
        row = conn.execute("SELECT paragraph_index, updated_at FROM reading_progress WHERE user_id = ? AND novel_id = ?",
                           (self.user_id, self.novel_id)).fetchone()
        conn.close()
        return row[0], row[1]

    def test_fast_clock_does_not_beat_newer_save(self):
        self.save(10, T0, "phone", 90)          # phone clock +90 s
        self.save(20, T0 + 30, "pc", 0)         # pc, correct clock, 30 s later
        self.assertEqual(self.stored_para()[0], 20)

    def test_queued_save_keeps_its_age(self):
        # Phone saved 5 min ago (real) while offline, replays now; pc saved 2 min ago in between.
        self.save(20, T0 - 120, "pc", 0)
        out = self.save(10, T0, "phone", 90, stamp_real=T0 - 300)
        self.assertFalse(out["applied"])
        self.assertEqual(self.stored_para()[0], 20)
        # and a queued save that really is newer than the stored one still wins, with its true age stored
        self.save(30, T0 + 10, "phone", 90, stamp_real=T0 - 60)
        para, upd = self.stored_para()
        self.assertEqual(para, 30)
        self.assertAlmostEqual(upd, T0 - 60, delta=0.01)

    def test_no_client_now_unchanged(self):
        self.save(10, T0, "phone", 90, send_client_now=False)   # +90 s stamp accepted as today (inside 120 s)
        self.assertEqual(self.stored_para()[0], 10)
        self.assertAlmostEqual(self.stored_para()[1], T0 + 90, delta=0.01)
        self.save(20, T0 + 30, "pc", 0, send_client_now=False)  # old behaviour: fast clock still wins
        self.assertEqual(self.stored_para()[0], 10)

    def test_junk_client_now_ignored(self):
        for junk in ("abc", float("inf"), float("nan"), 1e300, -5):
            self.setUp()
            self.save(10, T0, "phone", 0, junk_now=junk)
            self.assertEqual(self.stored_para()[0], 10)
            self.assertAlmostEqual(self.stored_para()[1], T0, delta=0.01)

    def test_sync_js_sends_client_now(self):
        with open(os.path.join(ROOT, "public", "js", "sync.js"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(len(re.findall(r"client_now:\s*Date\.now\(\)", src)), 2)  # live save + queue replay
        self.assertIn("client_ts: localTs, saved_at: localTs / 1000", src)  # reconcile: stamp may already be server time
        self.assertIn("localTs > remoteTs + 1500 && !queued.has(n.id)", src)  # queued device-time saves go via the queue
        self.assertIn("remoteTs > localTs + 1500 && !queued.has(n.id)", src)  # and are not overwritten by a pull first
        self.assertIn("(!r.user_id || r.user_id === uid)", src)  # another account's leftover record does not block this book
        self.assertEqual(len(re.findall(r"(?:fetchWithTimeout|fetch)\('/api/progress'", src)), 3)


if __name__ == "__main__":
    unittest.main()
