"""12-15 mutation-testing gap closers: each test pins a guard that could be deleted with every other test still green."""
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid

import database
import server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import byob_keeper  # noqa: E402

EMPTY_BACKUP = {"novels": [], "volumes": [], "chapters": [], "progress": []}


def http_error(code, body=b'{"error": "nope"}'):
    return urllib.error.HTTPError("http://x.invalid", code, "err", {}, io.BytesIO(body))


class _Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls._old_db_env = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = os.path.join(cls.tmp, "review1215gaps.db")
        database.init_db()
        server.RATE_LIMITER = server.RateLimiter()
        cls.httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.NovelReaderHandler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.RATE_LIMITER = server.RateLimiter()
        if cls._old_db_env is None:
            os.environ.pop("READER_DB_PATH", None)
        else:
            os.environ["READER_DB_PATH"] = cls._old_db_env

    def setUp(self):
        os.environ.pop("BYOB_OPEN_READS", None)
        os.environ.pop("BYOB_OPEN_PROGRESS_WRITES", None)
        server.RATE_LIMITER = server.RateLimiter()
        self._kokoro_key = server.KOKORO_KEY
        server.KOKORO_KEY = ""  # only the account proof may let an announcement in here

    def tearDown(self):
        server.KOKORO_KEY = self._kokoro_key

    def call(self, path, body=None, token=None, headers=None, **params):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        hdrs = {"Content-Type": "application/json"}
        if token:
            hdrs["X-Device-Token"] = token
        hdrs.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET", headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    @staticmethod
    def fresh():
        key = "READER-" + uuid.uuid4().hex[:12].upper()
        return "usr_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12], key

    def unclaimed(self):
        """An account the server made on the fly after a restart (the phone read first with its lost token)."""
        uid, key = self.fresh()
        self.assertEqual(self.call("/api/novels", token="dev_" + uuid.uuid4().hex, user_id=uid)[0], 200)
        self.assertTrue(database.is_unclaimed(uid))
        return uid, key

    def claimed(self):
        uid, key = self.fresh()
        token = "dev_" + uuid.uuid4().hex
        status, res = self.call("/api/auth/register-device", {"sync_key": key, "user_id": uid, "device_token": token})
        self.assertEqual((status, res.get("user_id")), (200, uid))
        return uid, key, token



def placeholder_of(uid):
    conn = database.get_db()
    try:
        return conn.execute("SELECT sync_key FROM users WHERE id = ?", (uid,)).fetchone()["sync_key"]
    finally:
        conn.close()


def count_placeholders():
    conn = database.get_db()
    try:
        return conn.execute("SELECT COUNT(*) AS n FROM users WHERE sync_key LIKE 'UNCLAIMED-%'").fetchone()["n"]
    finally:
        conn.close()


class PlaceholderKeyTests(_Live):
    def test_restore_carrying_a_placeholder_key_does_not_claim_or_spawn_accounts(self):
        uid, _ = self.unclaimed()
        ph = placeholder_of(uid)
        self.assertTrue(ph.startswith("UNCLAIMED-"))
        before = count_placeholders()
        status, res = self.call("/api/restore", {"user_id": uid, "backup_data": dict(EMPTY_BACKUP, sync_key=ph)})
        self.assertEqual(status, 200, res)
        self.assertTrue(database.is_unclaimed(uid))
        self.assertEqual(placeholder_of(uid), ph)
        self.assertEqual(count_placeholders(), before, "the restore made a new account keyed by a placeholder")

    def test_restore_for_another_account_is_not_redirected_by_a_placeholder_key(self):
        uid, _ = self.unclaimed()
        ph = placeholder_of(uid)
        other, _, token = self.claimed()
        backup = {"novels": [{"id": "nov_gap1", "title": "Gap", "author": "A", "description": "", "cover_data": None}],
                  "volumes": [], "chapters": [], "progress": [], "sync_key": ph}
        status, res = self.call("/api/restore", {"user_id": other, "backup_data": backup}, token=token)
        self.assertEqual(status, 200, res)
        conn = database.get_db()
        try:
            owners = [r["user_id"] for r in conn.execute("SELECT user_id FROM novels WHERE id = ?", ("nov_gap1",))]
        finally:
            conn.close()
        self.assertEqual(owners, [other], "a placeholder key pulled the restore into the unclaimed account")

    def test_get_or_create_user_ignores_a_placeholder_key(self):
        uid, _ = self.unclaimed()
        ph = placeholder_of(uid)
        new_id = database.get_or_create_user(ph)
        self.assertNotEqual(new_id, uid)
        self.assertNotEqual(placeholder_of(new_id), ph)
        self.assertFalse(placeholder_of(new_id).startswith("UNCLAIMED-"))

    def test_register_device_with_a_placeholder_does_not_return_that_account(self):
        uid, _ = self.unclaimed()
        ph = placeholder_of(uid)
        status, res = self.call("/api/auth/register-device", {"sync_key": ph, "device_token": "dev_" + uuid.uuid4().hex})
        self.assertNotEqual(res.get("user_id"), uid, res)
        self.assertTrue(database.is_unclaimed(uid))

    def test_account_id_for_sync_key_refuses_the_placeholder_in_any_form(self):
        uid, _ = self.unclaimed()
        ph = placeholder_of(uid)
        for variant in (ph, ph.lower(), "  " + ph + "  "):
            with self.subTest(variant=variant):
                self.assertIsNone(database.account_id_for_sync_key(variant))


class OpenDefaultUserTests(_Live):
    def test_default_user_needs_no_token(self):
        self.assertEqual(self.call("/api/novels", user_id="default_user")[0], 200)
        status, res = self.call("/api/progress", {"user_id": "default_user", "novel_id": "n", "chapter_id": "c"})
        self.assertNotEqual(status, 401, res)


class SyncBadgeIdsTests(unittest.TestCase):
    def test_the_page_and_the_script_agree_on_the_badge_ids(self):
        with open(os.path.join(ROOT, "public", "index.html"), encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(ROOT, "public", "js", "sync.js"), encoding="utf-8") as f:
            js = f.read()
        i = js.index("  updateStatus(")
        body = js[i:i + 1500]
        for eid in ("syncStatusBadge", "syncStatusText", "syncDot"):
            with self.subTest(id=eid):
                self.assertIn(f'id="{eid}"', html)
                self.assertIn(f"getElementById('{eid}')", body)


class KeeperGapTests(unittest.TestCase):
    def make(self, d, state=None, books=()):
        def put(name, obj):
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                json.dump(obj, f)
        put("keeper.json", {"base_url": "http://x.invalid", "user_id": "u1", "sync_key": "KEY-AAAA-BBBB", "device_token": "dev_t"})
        put("state.json", state if state is not None else {"linked": True})
        os.makedirs(os.path.join(d, "books"), exist_ok=True)
        for nid in books:
            put(os.path.join("books", f"{nid}.json"), {"novels": [{"id": nid, "title": f"Book {nid}", "updated_at": 1}],
                                                       "volumes": [], "chapters": [{"id": "c"}]})
        return byob_keeper.Keeper(d)

    def test_a_500_on_the_state_read_is_raised_without_relinking(self):
        with tempfile.TemporaryDirectory() as d:
            keeper = self.make(d)
            calls = []

            def fake_req(method, path, body=None, timeout=60):
                calls.append(path)
                if path.startswith("/health"):
                    return {"boot_id": "b1"}
                if path.startswith("/api/sync/state"):
                    raise http_error(500)
                return {}

            keeper.req = fake_req
            with self.assertRaises(urllib.error.HTTPError) as cm:
                keeper.run_once()
            self.assertEqual(cm.exception.code, 500)
            self.assertNotIn("/api/auth/register-device", calls)

    def test_a_401_that_survives_the_relink_stops_after_two_reads(self):
        with tempfile.TemporaryDirectory() as d:
            keeper = self.make(d)
            calls = []

            def fake_req(method, path, body=None, timeout=60):
                calls.append(path)
                if path.startswith("/health"):
                    return {"boot_id": "b1"}
                if path.startswith("/api/sync/state"):
                    raise http_error(401)
                if path == "/api/auth/register-device":
                    return {"success": True, "user_id": "u1"}
                return {}

            keeper.req = fake_req
            with self.assertRaises(urllib.error.HTTPError) as cm:
                keeper.run_once()
            self.assertEqual(cm.exception.code, 401)
            self.assertEqual(sum(1 for p in calls if p.startswith("/api/sync/state")), 2)

    def test_a_book_the_server_now_lists_clears_its_refusal_backoff(self):
        with tempfile.TemporaryDirectory() as d:
            keeper = self.make(d, state={"linked": True, "refused_until": {"lost": time.time() + 3600}}, books=["lost"])
            listed = [{"id": "lost", "title": "Book lost", "chapter_count": 1, "updated_at": 1}]
            posts = []
            boot = ["b1"]

            def fake_req(method, path, body=None, timeout=60):
                if path.startswith("/health"):
                    return {"boot_id": boot[0]}
                if path.startswith("/api/sync/state"):
                    return {"exists": True, "novels": list(listed), "progress": [], "settings": {}}
                if method == "POST" and path == "/api/restore":
                    posts.append(path)
                    return {"success": True, "applied": {"novels": 1}}
                return {}

            keeper.req = fake_req
            keeper.run_once()
            self.assertNotIn("lost", keeper.state["refused_until"])
            self.assertEqual(posts, [])
            boot[0] = "b2"  # server restarted
            listed.clear()  # and lost it: it is restored at once: it is restored at once, not after the old hour
            keeper.run_once()
            self.assertEqual(posts, ["/api/restore"])


class OldTokenAfterClaimTests(_Live):
    def test_old_token_is_refused_everywhere_after_a_claim(self):
        uid, key = self.fresh()
        stale = "dev_" + uuid.uuid4().hex
        self.assertEqual(self.call("/api/novels", token=stale, user_id=uid)[0], 200)
        self.assertTrue(database.is_unclaimed(uid))
        new = "dev_" + uuid.uuid4().hex
        status, res = self.call("/api/auth/register-device", {"sync_key": key, "user_id": uid, "device_token": new})
        self.assertEqual((status, res.get("user_id")), (200, uid))
        gets = [("/api/novels/nov_any", {}), ("/api/last-read", {}), ("/api/backup", {}), ("/api/devices", {})]
        for path, extra in gets:
            with self.subTest(path=path):
                self.assertEqual(self.call(path, token=stale, user_id=uid, **extra)[0], 401, path)
                self.assertNotEqual(self.call(path, token=new, user_id=uid, **extra)[0], 401, path)
        body = {"user_id": uid, "novel_id": "n", "chapter_id": "c"}
        self.assertEqual(self.call("/api/progress", body, token=stale)[0], 401)
        self.assertNotEqual(self.call("/api/progress", body, token=new)[0], 401)


if __name__ == "__main__":
    unittest.main()
