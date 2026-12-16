"""GET reads of one person's library, book detail, last-read spot and settings need that account's device token or
sync key (README "Not yet enforced", the step after the 12-15 write gate). Chapter text stays reachable by its random
chapter id. BYOB_OPEN_READS=1 switches the read check off without a deploy."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid

import database
import sample_books
import server


class ReadGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls._old_db_env = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = os.path.join(cls.tmp, "readgate.db")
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
        cur.execute("SELECT id FROM chapters WHERE novel_id = ? ORDER BY global_index ASC LIMIT 1", (cls.novel_id,))
        cls.chapter_id = cur.fetchone()[0]
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.RATE_LIMITER = server.RateLimiter()
        os.environ.pop("BYOB_OPEN_READS", None)
        if cls._old_db_env is None:
            os.environ.pop("READER_DB_PATH", None)
        else:
            os.environ["READER_DB_PATH"] = cls._old_db_env

    def setUp(self):
        os.environ.pop("BYOB_OPEN_READS", None)

    @classmethod
    def post(cls, path, body, token=None):
        hdrs = {"Content-Type": "application/json"}
        if token:
            hdrs["X-Device-Token"] = token
        req = urllib.request.Request(cls.base + path, data=json.dumps(body).encode(), method="POST", headers=hdrs)
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, json.loads(r.read())

    @classmethod
    def get(cls, path, token=None, **params):
        url = cls.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"X-Device-Token": token} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    @classmethod
    def register(cls, name):
        token = "dev_" + uuid.uuid4().hex
        status, data = cls.post("/api/auth/register-device", {"sync_key": "", "device_token": token, "device_name": name})
        assert status == 200 and data["success"], data
        return {"user": data["user_id"], "key": data["sync_key"], "token": token}

    def routes(self):
        return ["/api/novels", "/api/novels/" + self.novel_id, "/api/last-read", "/api/settings"]

    def test_own_device_can_read_everything(self):
        for path in self.routes():
            status, data = self.get(path, token=self.owner["token"], user_id=self.owner["user"])
            self.assertEqual(status, 200, (path, data))
        status, data = self.get("/api/novels", token=self.owner["token"], user_id=self.owner["user"])
        self.assertIn(self.novel_id, [n["id"] for n in data["novels"]])

    def test_no_token_is_refused(self):
        for path in self.routes():
            status, data = self.get(path, user_id=self.owner["user"])
            self.assertEqual(status, 401, (path, data))
            self.assertNotIn("novels", data)

    def test_someone_elses_token_is_refused(self):
        for path in self.routes():
            status, _ = self.get(path, token=self.other["token"], user_id=self.owner["user"])
            self.assertEqual(status, 401, path)

    def test_sync_key_in_query_is_accepted(self):
        for path in self.routes():
            status, _ = self.get(path, user_id=self.owner["user"], sync_key=self.owner["key"])
            self.assertEqual(status, 200, path)

    def test_account_that_does_not_exist_yet_is_allowed(self):
        for path in ("/api/novels", "/api/last-read", "/api/settings"):
            fresh = "usr_" + uuid.uuid4().hex[:12]  # a read may create the account, so one fresh id per route
            status, _ = self.get(path, user_id=fresh)
            self.assertEqual(status, 200, path)

    def test_guest_and_mirror_ids_stay_open(self):
        for uid in ("guest", "universal_device_mirror"):
            status, _ = self.get("/api/novels", user_id=uid)
            self.assertEqual(status, 200, uid)

    def test_open_switch_lets_a_tokenless_read_through(self):
        os.environ["BYOB_OPEN_READS"] = "1"
        for path in self.routes():
            status, _ = self.get(path, user_id=self.owner["user"])
            self.assertEqual(status, 200, path)

    def test_book_detail_checks_the_books_real_owner(self):
        path = "/api/novels/" + self.novel_id
        # another account's own valid token, with its own user id or none at all
        self.assertEqual(self.get(path, token=self.other["token"], user_id=self.other["user"])[0], 401)
        self.assertEqual(self.get(path, token=self.other["token"])[0], 401)
        self.assertEqual(self.get(path)[0], 401)
        # a made-up user id that has no account yet
        self.assertEqual(self.get(path, user_id="usr_" + uuid.uuid4().hex[:12])[0], 401)
        # the owner's device, even without a user id in the query
        self.assertEqual(self.get(path, token=self.owner["token"])[0], 200)
        self.assertEqual(self.get(path, sync_key=self.owner["key"])[0], 200)

    def test_chapter_text_by_its_random_id_stays_open(self):
        status, data = self.get("/api/chapters/" + self.chapter_id)
        self.assertEqual(status, 200, data)

    def test_already_gated_routes_still_refuse(self):
        for path in ("/api/backup", "/api/devices", "/api/sync/state"):
            status, _ = self.get(path, user_id=self.owner["user"])
            self.assertEqual(status, 401, path)


    # ---- coverage gaps (round 3) ----
    def test_idless_tokenless_reads_answer_200_with_no_personal_data(self):
        status, data = self.get("/api/novels")
        self.assertEqual((status, data.get("novels")), (200, []))
        status, data = self.get("/api/last-read")
        self.assertEqual(status, 200)
        self.assertIsNone(data.get("last_read"))
        status, data = self.get("/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data.get("settings"), {})

    def test_book_owned_by_guest_opens_with_no_token(self):
        database.ensure_user_exists("guest")
        guest_book = sample_books.seed_demo_novel("guest")
        status, data = self.get("/api/novels/" + guest_book)
        self.assertEqual(status, 200, data)

    def test_missing_book_id_is_404_not_401(self):
        self.assertEqual(self.get("/api/novels/does-not-exist-" + uuid.uuid4().hex)[0], 404)
        self.assertEqual(self.get("/api/novels/nope", token=self.other["token"], user_id=self.other["user"])[0], 404)

    def test_open_switch_accepts_true_and_yes_but_not_zero_or_empty(self):
        path = "/api/novels/" + self.novel_id
        for value, expect in (("true", 200), ("yes", 200), ("TRUE", 200), ("0", 401), ("", 401), ("no", 401)):
            os.environ["BYOB_OPEN_READS"] = value
            self.assertEqual(self.get(path)[0], expect, ("detail", value))
            self.assertEqual(self.get("/api/novels", user_id=self.owner["user"])[0], expect, ("list", value))

    def test_open_switch_means_detail_route_needs_no_token(self):
        os.environ["BYOB_OPEN_READS"] = "1"
        path = "/api/novels/" + self.novel_id
        for kwargs in ({}, {"user_id": self.other["user"]}, {"user_id": "usr_" + uuid.uuid4().hex[:12]}):
            status, data = self.get(path, **kwargs)
            self.assertEqual(status, 200, (kwargs, data))
            self.assertIn("novel", data)


if __name__ == "__main__":
    unittest.main()
