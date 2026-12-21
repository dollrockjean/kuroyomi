"""Server and restore fixes from the 2026-12-11 audit.

- A request body that is not UTF-8, or JSON with NaN/Infinity, crashed the handler or stored a value the browser
  could not read back.
- A half-sent body pinned a worker thread forever (no socket timeout).
- One out-of-window client stamp froze every later progress save from that device.
- A one-book backup could not be restored (foreign key), restoring replaced novels and cascaded away newer
  chapters, and restoring into a same-titled book added another copy of every chapter each time.
"""
import os
import socket
import threading
import time
import unittest

import database
import server


class MockHandler:
    def __init__(self):
        self.sent_json = None
        self.sent_status = 200
        self.headers = {}

    def send_json(self, data, status=200):
        self.sent_json = data
        self.sent_status = status


class _DbCase(unittest.TestCase):
    db_name = "test_server_audit.db"

    @classmethod
    def setUpClass(cls):
        cls.test_db = os.path.join(os.path.dirname(__file__), cls.db_name)
        cls._wipe()
        cls._old_db = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = cls.test_db
        database.init_db()

    @classmethod
    def tearDownClass(cls):
        if cls._old_db is None:
            os.environ.pop("READER_DB_PATH", None)
        else:
            os.environ["READER_DB_PATH"] = cls._old_db
        cls._wipe()

    @classmethod
    def _wipe(cls):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(cls.test_db + suffix)
            except OSError:
                pass

    @staticmethod
    def make_novel(user_id, novel_id, title, n_chapters):
        conn = database.get_db()
        cur = conn.cursor()
        now = time.time()
        cur.execute("INSERT INTO novels (id, title, author, description, cover_data, user_id, created_at, updated_at)"
                    " VALUES (?, ?, 'A', '', NULL, ?, ?, ?)", (novel_id, title, user_id, now, now))
        vol = f"vol_{novel_id}"
        cur.execute("INSERT INTO volumes (id, novel_id, volume_number, title, file_name, total_chapters, created_at)"
                    " VALUES (?, ?, 1, 'Volume 1', 'x.epub', ?, ?)", (vol, novel_id, n_chapters, now))
        for i in range(1, n_chapters + 1):
            cur.execute("INSERT INTO chapters (id, novel_id, volume_id, chapter_index, global_index, title, content_html,"
                        " word_count) VALUES (?, ?, ?, ?, ?, ?, ?, 3)",
                        (f"{novel_id}_c{i}", novel_id, vol, i, i, f"Chapter {i}", f"<p>Text {i}</p>"))
        conn.commit()
        conn.close()
        return vol

    @staticmethod
    def count(sql, args):
        conn = database.get_db()
        n = conn.execute(sql, args).fetchone()[0]
        conn.close()
        return n


class JsonBodyTests(unittest.TestCase):
    def test_bad_utf8_is_an_empty_body_not_a_crash(self):
        self.assertEqual(server.parse_json_body(b"\xff\xfe{"), {})

    def test_nan_and_infinity_are_refused(self):
        for raw in (b'{"tts_rate": Infinity}', b'{"x": NaN}', b'{"x": -Infinity}', b'{"font_size": 1e400}'):
            self.assertEqual(server.parse_json_body(raw), {}, raw)

    def test_normal_json_still_parses(self):
        self.assertEqual(server.parse_json_body(b'{"a": 1.5, "b": [1, 2], "c": "x"}'), {"a": 1.5, "b": [1, 2], "c": "x"})
        self.assertEqual(server.parse_json_body(b"[1, 2]"), {})
        self.assertEqual(server.parse_json_body(b""), {})


class LiveSocketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.NovelReaderHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def raw(self, payload, wait=10):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=wait)
        try:
            s.sendall(payload)
            chunks = []
            while True:
                try:
                    c = s.recv(65536)
                except socket.timeout:
                    break
                if not c:
                    break
                chunks.append(c)
            return b"".join(chunks)
        finally:
            s.close()

    def test_non_utf8_body_gets_an_answer(self):
        body = b"\xff\xfe{"
        reply = self.raw(b"POST /api/settings HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)
        self.assertTrue(reply.startswith(b"HTTP/1."), reply[:200])
        self.assertIn(b" 400 ", reply.split(b"\r\n", 1)[0])

    def test_handler_has_a_socket_timeout(self):
        # Without it, a client that promised 1000 bytes and sent 1 held a worker thread forever.
        self.assertIsNotNone(server.NovelReaderHandler.timeout)
        self.assertLessEqual(server.NovelReaderHandler.timeout, 300)


class ProgressStampTests(_DbCase):
    db_name = "test_server_audit_progress.db"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user_id = database.get_or_create_user("READER-STAMPTEST", "Stamp Test")
        cls.novel_id = "nov_stamp"
        cls.vol = cls.make_novel(cls.user_id, cls.novel_id, "Stamp Book", 3)

    def save(self, chapter, client_id, client_ts):
        h = MockHandler()
        server.NovelReaderHandler.handle_api_post(h, "/api/progress", {
            "user_id": self.user_id, "novel_id": self.novel_id, "volume_id": self.vol,
            "chapter_id": f"{self.novel_id}_c{chapter}", "paragraph_index": 1, "scroll_percent": 5,
            "client_id": client_id, "client_ts": client_ts})
        self.assertEqual(h.sent_status, 200, h.sent_json)
        return h.sent_json

    def stored_chapter(self):
        conn = database.get_db()
        row = conn.execute("SELECT chapter_id FROM reading_progress WHERE user_id = ? AND novel_id = ?",
                           (self.user_id, self.novel_id)).fetchone()
        conn.close()
        return row[0]

    def test_01_clock_a_day_ahead_does_not_freeze_later_saves(self):
        now_ms = time.time() * 1000
        self.save(1, "dev-ahead", now_ms + 86400 * 1000)
        time.sleep(0.01)
        r = self.save(2, "dev-ahead", time.time() * 1000)
        self.assertTrue(r["applied"])
        self.assertEqual(self.stored_chapter(), f"{self.novel_id}_c2")

    def test_02_junk_stamp_already_stored_does_not_freeze_the_device(self):
        # A row written by the old code, before this fix, with a junk stamp from this device
        conn = database.get_db()
        conn.execute("UPDATE reading_progress SET client_id = 'dev-junk', client_ts = 1e300, updated_at = ?"
                     " WHERE user_id = ? AND novel_id = ?", (time.time() - 5, self.user_id, self.novel_id))
        conn.commit()
        conn.close()
        r = self.save(3, "dev-junk", time.time() * 1000)
        self.assertTrue(r["applied"])
        self.assertEqual(self.stored_chapter(), f"{self.novel_id}_c3")

    def test_03_older_save_from_same_device_is_still_dropped(self):
        t = time.time() * 1000
        self.save(1, "dev-ok", t)
        r = self.save(2, "dev-ok", t - 5000)
        self.assertFalse(r["applied"])
        self.assertEqual(self.stored_chapter(), f"{self.novel_id}_c1")


class RestoreTests(_DbCase):
    db_name = "test_server_audit_restore.db"

    def test_one_book_backup_restores_into_a_fresh_account(self):
        owner = database.get_or_create_user("READER-RESTA", "A")
        self.make_novel(owner, "nov_ra1", "Book One", 2)
        self.make_novel(owner, "nov_ra2", "Book Two", 2)
        for nid in ("nov_ra1", "nov_ra2"):
            conn = database.get_db()
            conn.execute("INSERT INTO reading_progress (id, user_id, novel_id, volume_id, chapter_id, paragraph_index,"
                         " scroll_percent, updated_at) VALUES (?, ?, ?, ?, ?, 0, 0, ?)",
                         (f"p_{nid}", owner, nid, f"vol_{nid}", f"{nid}_c2", time.time() - 60))
            conn.commit()
            conn.close()
        data = database.export_backup_data(owner, "nov_ra1")
        self.assertEqual({p["novel_id"] for p in data["progress"]}, {"nov_ra1"})
        # Even an older backup that still carries the other book's position must restore
        data["progress"].append({"novel_id": "nov_missing", "volume_id": "v", "chapter_id": "c", "updated_at": 1})
        data["sync_key"] = None
        fresh = database.get_or_create_user("READER-RESTB", "B")
        database.import_backup_data(data, fresh)
        self.assertEqual(self.count("SELECT COUNT(*) FROM chapters c JOIN novels n ON n.id = c.novel_id"
                                    " WHERE n.user_id = ?", (fresh,)), 2)

    def test_restore_keeps_chapters_added_after_the_backup(self):
        owner = database.get_or_create_user("READER-RESTC", "C")
        vol = self.make_novel(owner, "nov_rc", "Growing Book", 3)
        data = database.export_backup_data(owner)
        data["sync_key"] = None
        conn = database.get_db()
        conn.execute("INSERT INTO chapters (id, novel_id, volume_id, chapter_index, global_index, title, content_html,"
                     " word_count) VALUES ('nov_rc_c4', 'nov_rc', ?, 4, 4, 'Chapter 4', '<p>new</p>', 1)", (vol,))
        conn.commit()
        conn.close()
        database.import_backup_data(data, owner)
        self.assertEqual(self.count("SELECT COUNT(*) FROM chapters WHERE novel_id = 'nov_rc'", ()), 4)

    def test_restoring_into_a_same_titled_book_twice_adds_no_copies(self):
        src = database.get_or_create_user("READER-RESTD", "D")
        self.make_novel(src, "nov_rd_src", "Twin Book", 3)
        data = database.export_backup_data(src)
        data["sync_key"] = None
        dst = database.get_or_create_user("READER-RESTE", "E")
        self.make_novel(dst, "nov_rd_dst", "Twin Book", 3)
        database.import_backup_data(data, dst)
        database.import_backup_data(data, dst)
        self.assertEqual(self.count("SELECT COUNT(*) FROM chapters WHERE novel_id = 'nov_rd_dst'", ()), 3)
        self.assertEqual(self.count("SELECT COUNT(*) FROM volumes WHERE novel_id = 'nov_rd_dst'", ()), 1)


if __name__ == "__main__":
    unittest.main()
