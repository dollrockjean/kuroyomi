"""Round 4 (12-15 night): a server restart wipes the database. The first read or save from a phone that still has the
app open used to create the account on the fly with a random sync key nobody holds, and with the read and write gates
that locked the owner's phones and the PC keeper out (401 on every call, no books restored). Such accounts are now
"unclaimed": open like a missing account until the sync key their id was derived from claims them.
Also the keeper: a 401 on the state read relinks and retries, one bad book copy no longer ends the pass, and a
restore the server refuses is counted, logged as a warning and not re-sent for an hour."""
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid

import database
import server

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import byob_keeper  # noqa: E402


class _LiveServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls._old_db_env = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = os.path.join(cls.tmp, "round4.db")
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

    def call(self, path, body=None, token=None, **params):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        hdrs = {"Content-Type": "application/json"}
        if token:
            hdrs["X-Device-Token"] = token
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET", headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    @staticmethod
    def fresh():
        """A sync key and the account id the server derives from it (usr_ + sha256(key)[:12], as register-device does)."""
        key = "READER-" + uuid.uuid4().hex[:12].upper()
        return "usr_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12], key


class ServerResetLockoutTests(_LiveServer):
    def test_phone_first_after_a_reset_does_not_lock_out_the_keeper_or_the_phone(self):
        uid, key = self.fresh()
        stale = "dev_" + uuid.uuid4().hex  # the phone's token, lost with the wiped database
        # the phone, still open, reads and saves first: this creates the account on the fly
        self.assertEqual(self.call("/api/novels", token=stale, user_id=uid)[0], 200)
        status, _ = self.call("/api/settings", {"user_id": uid, "font_size": 21}, token=stale)
        self.assertEqual(status, 200, "the phone's next save was refused: the on-the-fly account locked it out")
        # the keeper reads the state and restores with the real sync key
        status, st = self.call("/api/sync/state", user_id=uid, sync_key=key)
        self.assertEqual(status, 200, "keeper's state read refused after a phone touched the server first")
        status, res = self.call("/api/restore", {"user_id": uid, "sync_key": key,
                                                 "backup_data": {"novels": [], "volumes": [], "chapters": [], "progress": []}})
        self.assertEqual(status, 200, res)
        # the restore claimed the account with the real key, under the same id
        self.assertTrue(database.sync_key_matches(uid, key))
        self.assertFalse(database.is_unclaimed(uid))
        # and from now on it is protected again: the stale token is refused, the real key is not
        self.assertEqual(self.call("/api/novels", token=stale, user_id=uid)[0], 401)
        self.assertEqual(self.call("/api/novels", user_id=uid, sync_key=key)[0], 200)

    def test_phone_relink_claims_the_on_the_fly_account_and_keeps_its_id(self):
        uid, key = self.fresh()
        self.assertEqual(self.call("/api/novels", token="dev_gone", user_id=uid)[0], 200)
        self.assertTrue(database.is_unclaimed(uid))
        token = "dev_" + uuid.uuid4().hex
        status, res = self.call("/api/auth/register-device", {"sync_key": key, "user_id": uid, "device_token": token})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["user_id"], uid, "relink moved the phone to a new account instead of claiming its own")
        self.assertEqual(self.call("/api/novels", token=token, user_id=uid)[0], 200)
        self.assertEqual(self.call("/api/novels", token="dev_gone", user_id=uid)[0], 401)

    def test_a_claimed_account_cannot_be_claimed_again(self):
        uid, key = self.fresh()
        token = "dev_" + uuid.uuid4().hex
        status, res = self.call("/api/auth/register-device", {"sync_key": key, "device_token": token})
        owner = res["user_id"]
        other_key = "READER-" + uuid.uuid4().hex[:12].upper()
        status, res = self.call("/api/auth/register-device", {"sync_key": other_key, "user_id": owner,
                                                              "device_token": "dev_" + uuid.uuid4().hex})
        self.assertEqual(status, 200)
        self.assertNotEqual(res["user_id"], owner, "someone else's key took over a real account")
        self.assertTrue(database.sync_key_matches(owner, key))
        self.assertEqual(self.call("/api/sync/state", user_id=owner, sync_key=other_key)[0], 401)


class UnclaimedTakeoverTests(_LiveServer):
    """Final-hour cold review: in round 4 anyone who knew an unclaimed account's id could claim it with their own key
    (register-device with user_id) and lock the owner out. Only the key the id was derived from may claim it now."""

    def unclaimed(self):
        uid, key = self.fresh()
        self.assertEqual(self.call("/api/novels", token="dev_" + uuid.uuid4().hex, user_id=uid)[0], 200)
        self.assertTrue(database.is_unclaimed(uid))
        return uid, key

    def test_someone_elses_key_cannot_claim_an_unclaimed_account_by_its_id(self):
        uid, key = self.unclaimed()
        _, stranger_key = self.fresh()
        status, res = self.call("/api/auth/register-device", {"sync_key": stranger_key, "user_id": uid,
                                                              "device_token": "dev_" + uuid.uuid4().hex})
        self.assertEqual(status, 200)
        self.assertNotEqual(res["user_id"], uid, "a stranger's key claimed the account by naming its id")
        self.assertTrue(database.is_unclaimed(uid))
        # the owner still gets it back
        status, res = self.call("/api/auth/register-device", {"sync_key": key, "user_id": uid,
                                                              "device_token": "dev_" + uuid.uuid4().hex})
        self.assertEqual(res["user_id"], uid)
        self.assertTrue(database.sync_key_matches(uid, key))

    def test_a_restore_with_someone_elses_key_does_not_claim_it(self):
        uid, key = self.unclaimed()
        _, stranger_key = self.fresh()
        status, res = self.call("/api/restore", {"user_id": uid, "sync_key": stranger_key,
                                                 "backup_data": {"novels": [], "volumes": [], "chapters": [], "progress": []}})
        self.assertEqual(status, 200, res)
        self.assertTrue(database.is_unclaimed(uid), "a stranger's restore claimed the account")
        self.assertNotEqual(database.account_id_for_sync_key(stranger_key), uid)

    # Gemini cold read (final hour): the placeholder key leaked through /api/backup, and register-device with it bound
    # a stranger's device to the account, which then survived the owner's claim.
    def placeholder(self, uid):
        conn = database.get_db()
        try:
            return conn.execute("SELECT sync_key FROM users WHERE id = ?", (uid,)).fetchone()["sync_key"]
        finally:
            conn.close()

    def test_the_backup_download_never_hands_out_the_placeholder_key(self):
        uid, _ = self.unclaimed()
        status, res = self.call("/api/backup", user_id=uid)
        self.assertEqual(status, 200)
        self.assertFalse(str(res.get("sync_key") or "").startswith("UNCLAIMED-"), "placeholder key leaked")

    def test_the_placeholder_key_does_not_link_a_device(self):
        uid, _ = self.unclaimed()
        token = "dev_" + uuid.uuid4().hex
        status, res = self.call("/api/auth/register-device", {"sync_key": self.placeholder(uid), "device_token": token})
        self.assertEqual(status, 200)
        self.assertNotEqual(res["user_id"], uid, "the placeholder key linked a stranger's device to the account")
        self.assertFalse(database.device_belongs_to_user(token, uid))
        self.assertFalse(database.sync_key_matches(uid, self.placeholder(uid)))

    def test_devices_linked_before_the_claim_are_dropped_when_the_owner_claims(self):
        for via in ("relink", "restore"):
            with self.subTest(via=via):
                uid, key = self.unclaimed()
                database.register_device(uid, "dev_early_" + via, "Early", "test")
                if via == "relink":
                    self.call("/api/auth/register-device", {"sync_key": key, "user_id": uid,
                                                            "device_token": "dev_" + uuid.uuid4().hex})
                else:
                    self.call("/api/restore", {"user_id": uid, "sync_key": key,
                                               "backup_data": {"novels": [], "volumes": [], "chapters": [], "progress": []}})
                self.assertTrue(database.sync_key_matches(uid, key))
                self.assertFalse(database.device_belongs_to_user("dev_early_" + via, uid),
                                 "a device linked while the account was unclaimed kept access after the claim")

    def test_shared_ids_still_get_the_key_account(self):
        uid, key = self.fresh()
        status, res = self.call("/api/auth/register-device", {"sync_key": key, "user_id": "universal_device_mirror",
                                                              "device_token": "dev_" + uuid.uuid4().hex})
        self.assertEqual(status, 200)
        self.assertEqual(res["user_id"], uid)


class RestoredSettingsTests(_LiveServer):
    """Last 30 minutes: a restore wrote its settings snapshot stamped "now" and over newer settings the server had,
    so a phone's auto-restore after a reset rolled settings back on every device."""

    def settings_row(self, uid):
        conn = database.get_db()
        try:
            return dict(conn.execute("SELECT font_size, updated_at FROM user_settings WHERE user_id = ?", (uid,)).fetchone())
        finally:
            conn.close()

    def account_with_settings(self, font_size, updated_at):
        uid, _ = self.fresh()
        database.ensure_user_exists(uid)
        conn = database.get_db()
        conn.execute("UPDATE user_settings SET font_size = ?, updated_at = ? WHERE user_id = ?", (font_size, updated_at, uid))
        conn.commit()
        conn.close()
        return uid

    @staticmethod
    def backup(font_size, updated_at):
        return {"novels": [], "volumes": [], "chapters": [], "progress": [],
                "settings": {"font_size": font_size, "updated_at": updated_at}}

    def test_an_older_snapshot_does_not_replace_newer_settings(self):
        uid = self.account_with_settings(25, 2_000_000_000 - 100)
        database.import_backup_data(self.backup(12, 1_000_000_000), uid)
        self.assertEqual(self.settings_row(uid)["font_size"], 25, "an older restored snapshot replaced newer settings")

    def test_a_restored_snapshot_keeps_its_own_time(self):
        uid = self.account_with_settings(19, 0)  # a fresh account: settings never set
        database.import_backup_data(self.backup(12, 1_000_000_000), uid)
        row = self.settings_row(uid)
        self.assertEqual(row["font_size"], 12)
        self.assertEqual(row["updated_at"], 1_000_000_000, "the restored snapshot was stamped as if saved just now")

    def test_a_snapshot_with_no_time_never_replaces_real_settings(self):
        # Gemini cold read: a never-set snapshot (updated_at 0) was stamped now and replaced real settings.
        for stamp in (0, None, "nan", "junk"):
            with self.subTest(stamp=stamp):
                uid = self.account_with_settings(25, 1_000_000_000)
                database.import_backup_data(self.backup(12, stamp), uid)
                self.assertEqual(self.settings_row(uid)["font_size"], 25)

    def test_a_snapshot_with_no_time_still_fills_a_fresh_account(self):
        uid = self.account_with_settings(19, 0)
        database.import_backup_data(self.backup(12, 0), uid)
        self.assertEqual(self.settings_row(uid)["font_size"], 12)

    def test_a_malformed_settings_value_does_not_abort_the_restore(self):
        uid = self.account_with_settings(19, 0)
        for bad in ([1, 2], "x", True):
            with self.subTest(bad=bad):
                data = self.backup(12, 1)
                data["settings"] = bad
                database.import_backup_data(data, uid)
                self.assertEqual(self.settings_row(uid)["font_size"], 19)

    def test_a_newer_snapshot_still_wins_and_a_future_stamp_is_capped(self):
        uid = self.account_with_settings(19, 1_000_000_000)
        database.import_backup_data(self.backup(14, 1_500_000_000), uid)
        self.assertEqual(self.settings_row(uid)["font_size"], 14)
        uid = self.account_with_settings(19, 0)
        database.import_backup_data(self.backup(16, 9_999_999_999), uid)
        row = self.settings_row(uid)
        self.assertEqual(row["font_size"], 16)
        self.assertLess(row["updated_at"], 9_999_999_999)


def http_error(code, body=b'{"error": "nope"}'):
    return urllib.error.HTTPError("http://x.invalid", code, "err", {}, io.BytesIO(body))


class KeeperRound4Tests(unittest.TestCase):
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

    def log_text(self, d):
        p = os.path.join(d, "keeper.log")
        return open(p, encoding="utf-8").read() if os.path.exists(p) else ""

    def test_state_401_relinks_with_the_user_id_and_retries(self):
        with tempfile.TemporaryDirectory() as d:
            keeper = self.make(d)
            calls = []

            def fake_req(method, path, body=None, timeout=60):
                calls.append((method, path, body))
                if path.startswith("/health"):
                    return {"boot_id": "b1"}
                if path.startswith("/api/sync/state"):
                    if not any(p == "/api/auth/register-device" for _, p, _ in calls):
                        raise http_error(401)
                    return {"exists": True, "novels": [], "progress": [], "settings": {}}
                if path == "/api/auth/register-device":
                    return {"success": True, "user_id": "u1"}
                return {}

            keeper.req = fake_req
            keeper.run_once()
            reg = [b for _, p, b in calls if p == "/api/auth/register-device"]
            self.assertEqual(len(reg), 1, "a 401 on the state read did not relink")
            self.assertEqual(reg[0].get("user_id"), "u1", "relink did not say which account to claim")
            self.assertEqual(sum(1 for _, p, _ in calls if p.startswith("/api/sync/state")), 2)

    def test_one_refused_book_copy_does_not_stop_the_restores(self):
        with tempfile.TemporaryDirectory() as d:
            keeper = self.make(d, books=["lost"])
            posts = []

            def fake_req(method, path, body=None, timeout=60):
                if path.startswith("/health"):
                    return {"boot_id": "b1"}
                if path.startswith("/api/sync/state"):
                    return {"exists": True, "novels": [{"id": "bad", "title": "Bad", "chapter_count": 3, "updated_at": 5}],
                            "progress": [], "settings": {}}
                if path.startswith("/api/backup"):
                    raise http_error(500)
                if method == "POST":
                    posts.append(path)
                    return {"success": True, "applied": {"novels": 1}}
                return {}

            keeper.req = fake_req
            res = keeper.run_once()
            self.assertIn("/api/restore", posts, "one bad book copy ended the pass before the lost book was restored")
            self.assertEqual(res["restored"], 1)
            self.assertIn("server refused copy of Bad", self.log_text(d))

    def test_refused_restore_is_counted_warned_and_not_resent_for_an_hour(self):
        with tempfile.TemporaryDirectory() as d:
            keeper = self.make(d, books=["lost"])
            posts = []

            def fake_req(method, path, body=None, timeout=60):
                if path.startswith("/health"):
                    return {"boot_id": "b1"}
                if path.startswith("/api/sync/state"):
                    return {"exists": True, "novels": [], "progress": [], "settings": {}}
                if method == "POST" and path == "/api/restore":
                    posts.append(path)
                    raise http_error(413, b'{"error": "too big"}')
                return {}

            keeper.req = fake_req
            res = keeper.run_once()
            self.assertEqual(res["refused"], 1)
            self.assertEqual(len(posts), 1)
            res = keeper.run_once()
            self.assertEqual(len(posts), 1, "a refused book was uploaded again on the next pass")
            self.assertEqual(res["refused"], 1)
            # past the hour it is tried again
            keeper.state["refused_until"]["lost"] = 0
            keeper.run_once()
            self.assertEqual(len(posts), 2)

    def test_once_exits_non_zero_and_logs_warn_when_a_restore_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d, books=["lost"])
            orig_run, orig_argv = byob_keeper.Keeper.run_once, sys.argv
            byob_keeper.Keeper.run_once = lambda self: {"books_on_server": 0, "books_kept": 1, "restored": 0, "refused": 1}
            sys.argv = ["byob_keeper.py", "--data", d, "--once"]
            try:
                self.assertEqual(byob_keeper.main(), 1)
                self.assertIn("warn {", self.log_text(d))
                byob_keeper.Keeper.run_once = lambda self: {"books_on_server": 1, "books_kept": 1, "restored": 0, "refused": 0}
                self.assertEqual(byob_keeper.main(), 0)
            finally:
                byob_keeper.Keeper.run_once, sys.argv = orig_run, orig_argv


if __name__ == "__main__":
    unittest.main()
