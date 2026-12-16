"""12-15 fresh-eyes review (burn-12-15-review), server side.

1. While a usr_ account is missing or unclaimed after a restart, anyone who knew its id could point its read-aloud at
   their own machine, delete or rewrite its books, or unlink devices. Those now need the sync key the id is derived
   from; reads, saves and restores stay open so the owner's phones and keeper can heal the account.
2. Sync keys rode in query strings (the keeper's reads) and the access log printed whole request lines. The log drops
   the query now, GET gates take an X-Sync-Key header, and the keeper sends its key there.
3. /api/sync/state says when an account is unclaimed, and the keeper links again then, which claims it."""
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
from unittest import mock

import database
import server

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import byob_keeper  # noqa: E402

EMPTY_BACKUP = {"novels": [], "volumes": [], "chapters": [], "progress": []}


class _Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls._old_db_env = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = os.path.join(cls.tmp, "review1215.db")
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


class UnclaimedAccountStrictActionsTests(_Live):
    ENGINE = {"url": "https://stranger.example/voice", "token": "their-token", "device": "x", "device_name": "Not his PC"}

    def test_a_stranger_cannot_point_an_unclaimed_accounts_voice_at_their_machine(self):
        uid, key = self.unclaimed()
        status, _ = self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid))
        self.assertIn(status, (401, 403), "anyone who knew the id registered a voice for an unclaimed account")
        self.assertFalse((server.kokoro_get(uid) or {}).get("url"), "the stranger's machine was stored as this account's voice")
        # a key nobody holds is no proof either
        _, other_key = self.fresh()
        status, _ = self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid, sync_key=other_key))
        self.assertIn(status, (401, 403))
        # nor is the stranger's own real key: it puts the voice on the stranger's account only, never on this one
        stranger_uid, stranger_key, _ = self.claimed()
        status, _ = self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid, sync_key=stranger_key))
        self.assertEqual(status, 200)
        self.assertFalse((server.kokoro_get(uid) or {}).get("url"), "a stranger's key hung their machine on this account")
        self.assertEqual((server.kokoro_get(stranger_uid) or {}).get("url"), self.ENGINE["url"])
        # the owner's PC (its key derives the id) still checks in
        status, res = self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid, sync_key=key,
                                                        url="https://his-pc.example/voice"))
        self.assertEqual(status, 200, res)
        self.assertEqual((server.kokoro_get(uid) or {}).get("url"), "https://his-pc.example/voice")

    def test_a_missing_account_is_just_as_closed_for_the_voice(self):
        uid, key = self.fresh()  # no row at all: right after a restart, before anyone touched it
        self.assertFalse(database.user_exists(uid))
        self.assertIn(self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid))[0], (401, 403))
        self.assertEqual(self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid, sync_key=key))[0], 200)

    def test_destructive_actions_need_the_owners_key_while_unclaimed(self):
        uid, key = self.unclaimed()
        cases = [
            ("/api/novels/delete", {"novel_id": "nov_x"}),
            ("/api/novels/cover", {"novel_id": "nov_x", "cover_data": "data:image/png;base64,AAAA"}),
            ("/api/novels/clean-text", {"novel_id": "nov_x"}),
            ("/api/novels/rechapter", {"novel_id": "nov_x"}),
            ("/api/devices/unlink", {"device_token": "dev_whatever"}),
        ]
        for path, body in cases:
            with self.subTest(path=path):
                status, _ = self.call(path, dict(body, user_id=uid), token="dev_" + uuid.uuid4().hex)
                self.assertEqual(status, 401, f"{path} was open to anyone while the account was unclaimed")
                status, _ = self.call(path, dict(body, user_id=uid, sync_key=key))
                self.assertNotEqual(status, 401, f"{path} refused the owner's own sync key")
        self.assertTrue(database.is_unclaimed(uid), "none of these should claim the account")

    def test_reads_saves_and_restores_stay_open_so_the_account_can_heal(self):
        uid, _ = self.unclaimed()
        stale = "dev_" + uuid.uuid4().hex
        self.assertEqual(self.call("/api/novels", token=stale, user_id=uid)[0], 200)
        self.assertEqual(self.call("/api/sync/state", token=stale, user_id=uid)[0], 200)
        self.assertEqual(self.call("/api/settings", {"user_id": uid, "font_size": 20}, token=stale)[0], 200)
        self.assertEqual(self.call("/api/restore", {"user_id": uid, "backup_data": EMPTY_BACKUP}, token=stale)[0], 200)

    def test_a_claimed_account_works_as_before(self):
        uid, key, token = self.claimed()
        self.assertEqual(self.call("/api/novels/delete", {"user_id": uid, "novel_id": "nov_x"}, token=token)[0], 200)
        self.assertEqual(self.call("/api/novels/delete", {"user_id": uid, "novel_id": "nov_x"},
                                   token="dev_" + uuid.uuid4().hex)[0], 401)
        self.assertEqual(self.call("/api/tts/engine", dict(self.ENGINE, user_id=uid), token=token)[0], 200)

    def test_ids_not_made_from_a_key_keep_the_old_rule(self):
        # shared and legacy ids were never derived from a key, so no key can prove them; they stay as they were
        status, _ = self.call("/api/novels/delete", {"user_id": "legacy_" + uuid.uuid4().hex[:8], "novel_id": "nov_x"})
        self.assertNotEqual(status, 401)

    def test_key_derives_user_id(self):
        uid, key = self.fresh()
        self.assertTrue(database.key_derives_user_id(key, uid))
        self.assertTrue(database.key_derives_user_id("  " + key.lower() + " ", uid), "keys are matched like the server stores them")
        self.assertFalse(database.key_derives_user_id(self.fresh()[1], uid))
        self.assertFalse(database.key_derives_user_id("", uid))
        self.assertFalse(database.key_derives_user_id(None, uid))
        self.assertFalse(database.key_derives_user_id("UNCLAIMED-ABC", "usr_" + hashlib.sha256(b"UNCLAIMED-ABC").hexdigest()[:12]))


class SyncKeyNeverInTheLogTests(_Live):
    def test_the_access_log_drops_the_query_string(self):
        uid, key, _ = self.claimed()
        buf = io.StringIO()
        with mock.patch.object(sys, "stderr", buf):
            status, _ = self.call("/api/sync/state", user_id=uid, sync_key=key)
        self.assertEqual(status, 200)
        logged = buf.getvalue()
        self.assertIn("/api/sync/state", logged, "the request was not logged at all")
        self.assertNotIn(key, logged, "the sync key was written to the server log")
        self.assertNotIn(uid, logged)

    def test_log_request_keeps_method_path_and_protocol(self):
        out = []
        fake = mock.Mock()
        fake.requestline = "GET /api/auth/device-session?device_token=dev_secret HTTP/1.1"
        fake.log_message = lambda fmt, *a: out.append(fmt % a)
        server.NovelReaderHandler.log_request(fake, 200, 51)
        self.assertEqual(out, ['"GET /api/auth/device-session HTTP/1.1" 200 51'])

    def test_get_gates_take_the_sync_key_from_a_header(self):
        uid, key, _ = self.claimed()
        self.assertEqual(self.call("/api/sync/state", headers={"X-Sync-Key": key}, user_id=uid)[0], 200)
        self.assertEqual(self.call("/api/novels", headers={"X-Sync-Key": key}, user_id=uid)[0], 200)
        self.assertEqual(self.call("/api/sync/state", headers={"X-Sync-Key": self.fresh()[1]}, user_id=uid)[0], 401)
        self.assertEqual(self.call("/api/sync/state", user_id=uid)[0], 401)


class KeeperClaimsAndHidesItsKeyTests(_Live):
    def keeper_dir(self, d, uid, key, token):
        with open(os.path.join(d, "keeper.json"), "w", encoding="utf-8") as f:
            json.dump({"base_url": self.base, "user_id": uid, "sync_key": key, "device_token": token}, f)
        with open(os.path.join(d, "state.json"), "w", encoding="utf-8") as f:
            json.dump({"linked": True}, f)
        os.makedirs(os.path.join(d, "books"), exist_ok=True)

    def test_sync_state_says_when_an_account_is_unclaimed(self):
        uid, key = self.unclaimed()
        status, st = self.call("/api/sync/state", user_id=uid)
        self.assertEqual(status, 200)
        self.assertTrue(st.get("unclaimed"))
        self.call("/api/auth/register-device", {"sync_key": key, "user_id": uid, "device_token": "dev_" + uuid.uuid4().hex})
        self.assertFalse(self.call("/api/sync/state", headers={"X-Sync-Key": key}, user_id=uid)[1].get("unclaimed"))

    def test_a_keeper_pass_claims_an_unclaimed_account_against_the_real_server(self):
        uid, key = self.unclaimed()
        with tempfile.TemporaryDirectory() as d:
            self.keeper_dir(d, uid, key, "dev_keeper_" + uuid.uuid4().hex[:8])
            res = byob_keeper.Keeper(d).run_once()
        self.assertFalse(database.is_unclaimed(uid), "the keeper saw the account unclaimed and did not claim it")
        self.assertTrue(database.sync_key_matches(uid, key))
        self.assertEqual(res.get("failed_copies"), 0)

    def test_the_keeper_sends_its_key_in_a_header_not_the_url(self):
        uid, key = self.fresh()
        seen = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=60):
            seen.append(req)
            return Resp(b'{"exists": true, "novels": [], "progress": [], "settings": {}}')

        with tempfile.TemporaryDirectory() as d:
            self.keeper_dir(d, uid, key, "dev_k")
            keeper = byob_keeper.Keeper(d)
            with mock.patch.object(byob_keeper.urllib.request, "urlopen", fake_urlopen):
                keeper.req("GET", "/api/sync/state?" + keeper.q())
                keeper.req("GET", "/api/backup?" + keeper.q(novel_id="nov_1"))
        self.assertEqual(len(seen), 2)
        for req in seen:
            self.assertNotIn(key, req.full_url, "the sync key was put in the URL")
            self.assertNotIn("sync_key", req.full_url)
            self.assertEqual(req.get_header("X-sync-key"), key)


if __name__ == "__main__":
    unittest.main()
