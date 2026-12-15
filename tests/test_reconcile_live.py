"""Progress reconcile and the offline queue, proven against the REAL server.

tests/reconcile_live_harness.js runs the real public/js/storage.js + sync.js in Node (one vm context per device, each
with its own localStorage and device token) and talks over real HTTP to server.py started here on a free port with a
temporary database. Only the phone's clock is faked, inside its own vm context.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

import database
import server

HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reconcile_live_harness.js")
NODE = shutil.which("node")


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ReconcileLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="reconcile_live_")
        cls._old_db = getattr(database, "DB_PATH", None)
        cls._old_env = os.environ.get("READER_DB_PATH")
        cls.db = os.path.join(cls._tmp, "live.db")
        database.DB_PATH = cls.db
        os.environ["READER_DB_PATH"] = cls.db
        database.init_db()
        cls.httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.NovelReaderHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        if cls._old_db is None:
            del database.DB_PATH
        else:
            database.DB_PATH = cls._old_db
        if cls._old_env is None:
            os.environ.pop("READER_DB_PATH", None)
        else:
            os.environ["READER_DB_PATH"] = cls._old_env
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def seed(self, tag):
        """One account with one novel of four chapters, as the server would hold it after an upload."""
        key = "READER-LIVE-%s" % tag.upper()
        uid = "usr_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        database.ensure_user_exists(uid, key)
        novel, vol = "nov_live_" + tag, "vol_live_" + tag
        chapters = {k: "ch_live_%s_%s" % (tag, k) for k in "ABCD"}
        conn = database.get_db()
        cur = conn.cursor()
        now = time.time()
        cur.execute("INSERT INTO novels (id, title, author, description, user_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                    (novel, "Live " + tag, "Test", "t", uid, now, now))
        cur.execute("INSERT INTO volumes (id, novel_id, volume_number, title, file_name, total_chapters, created_at) VALUES (?,?,?,?,?,?,?)",
                    (vol, novel, 1, "Volume 1", "t.epub", 4, now))
        for i, (k, cid) in enumerate(chapters.items(), 1):
            cur.execute("INSERT INTO chapters (id, novel_id, volume_id, chapter_index, global_index, title, content_html, word_count) VALUES (?,?,?,?,?,?,?,?)",
                        (cid, novel, vol, i, i, "Chapter " + k, "<p>One</p><p>Two</p>", 2))
        conn.commit()
        conn.close()
        return {"key": key, "uid": uid, "novel": novel, "vol": vol, "chapters": chapters}

    def run_scenario(self, scenario, tag):
        cfg = self.seed(tag)
        t0 = time.time()
        out = subprocess.run([NODE, HARNESS, scenario, str(self.port), json.dumps(cfg)],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise AssertionError("harness failed (%s): %s" % (scenario, out.stderr[-1500:]))
        res = json.loads(out.stdout.strip().splitlines()[-1])
        res["_cfg"] = cfg
        res["_secs"] = time.time() - t0
        return res

    def db_row(self, cfg):
        conn = database.get_db()
        try:
            return conn.execute("SELECT chapter_id, updated_at FROM reading_progress WHERE user_id = ? AND novel_id = ?",
                                (cfg["uid"], cfg["novel"])).fetchone()
        finally:
            conn.close()

    def test_fast_phone_clock_queued_save_does_not_overwrite_a_later_pc_save(self):
        r = self.run_scenario("fast-clock", "fast")
        ch = r["_cfg"]["chapters"]
        self.assertEqual(r["queuedAfterSave"], 1, "the offline save was not queued")
        # the server (and the database) keep the PC's later spot B
        self.assertEqual(r["server"]["chapter"], ch["B"], "a fast-clock phone's older save overwrote the PC's newer one")
        self.assertEqual(self.db_row(r["_cfg"])[0], ch["B"])
        # and the phone ends on B too
        self.assertEqual(r["local"]["chapterId"], ch["B"], "the phone did not adopt the PC's newer spot")
        self.assertEqual(r["queueLeft"], 0)
        # nothing left to push or pull on the next library open
        self.assertEqual((r["second"]["pushed"], r["second"]["pulled"]), (0, 0))

    def test_truly_newer_phone_save_wins_on_both_sides(self):
        r = self.run_scenario("newer-phone", "newer")
        ch = r["_cfg"]["chapters"]
        self.assertEqual(r["queuedAfterSave"], 1)
        self.assertEqual(r["server"]["chapter"], ch["C"], "the phone's genuinely newer save was lost")
        self.assertEqual(self.db_row(r["_cfg"])[0], ch["C"])
        self.assertEqual(r["local"]["chapterId"], ch["C"])
        self.assertEqual(r["queueLeft"], 0)
        self.assertEqual((r["second"]["pushed"], r["second"]["pulled"]), (0, 0))

    def test_refused_reconcile_push_adopts_the_server_spot_and_is_not_repeated(self):
        r = self.run_scenario("refused-adopts", "refused")
        ch = r["_cfg"]["chapters"]
        self.assertEqual(r["postsFirst"], 1, "reconcile should have tried exactly one push")
        self.assertEqual(r["server"]["chapter"], ch["A"], "the refused push changed the server")
        self.assertEqual(r["local"]["chapterId"], ch["A"], "the phone did not adopt the server's spot after the refusal")
        self.assertAlmostEqual(r["local"]["savedAt"], r["server"]["updatedAt"] * 1000, delta=1500)
        self.assertEqual((r["first"]["pushed"], r["first"]["pulled"]), (0, 1))
        self.assertEqual((r["second"]["pushed"], r["second"]["pulled"]), (0, 0))
        self.assertEqual(r["postsSecond"], 0, "the same refused push was sent again")

    def test_empty_queue_newer_server_spot_is_pulled_without_a_post(self):
        r = self.run_scenario("pull-only", "pull")
        ch = r["_cfg"]["chapters"]
        self.assertEqual(r["queueBefore"], 0)
        self.assertEqual((r["first"]["pushed"], r["first"]["pulled"]), (0, 1))
        self.assertEqual(r["newPosts"], 0, "a pure pull must not POST progress")
        self.assertEqual(r["local"]["chapterId"], ch["B"])
        self.assertEqual(r["server"]["chapter"], ch["B"])
        self.assertEqual((r["second"]["pushed"], r["second"]["pulled"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
