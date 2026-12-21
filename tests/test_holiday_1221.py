"""2026-12-21 holiday review of burn-12-15-review:
1. A refused book delete is not reported as "Deleted" (app.js deleteNovel ignored the server's answer).
2. Book detail and /api/tts/diag take the sync key from the X-Sync-Key header like every other GET gate (the keeper
   sends it there, never in the URL); they only read ?sync_key= before."""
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
import shutil
import subprocess

_NODE = shutil.which("node")
_HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_1215_harness.js")


def run_review_harness(name):
    out = subprocess.run([_NODE, _HARNESS, name], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (name, out.stderr[-1500:]))
    res = json.loads(out.stdout.strip().splitlines()[-1])
    if isinstance(res, dict) and "harnessError" in res:
        raise AssertionError("scenario %s errored: %s" % (name, res["harnessError"][:600]))
    return res


@unittest.skipUnless(_NODE, "node is not installed on this machine")
class DeleteRefusedTests(unittest.TestCase):
    def test_refused_delete_is_not_called_deleted(self):
        r = run_review_harness("delete-refused")
        self.assertEqual(r["ok"]["toasts"], ['Deleted "Book One"'])
        self.assertEqual(r["ok"]["alerts"], [])
        self.assertEqual(r["ok"]["keySent"], "KEY-AAAA-BBBB")
        for mode in ("401", "500"):
            self.assertEqual(r[mode]["toasts"], [], mode)
            self.assertEqual(len(r[mode]["alerts"]), 1, mode)
            self.assertIn("Delete failed", r[mode]["alerts"][0])
        self.assertIn("not linked", r["401"]["alerts"][0])
        self.assertIn("HTTP 500", r["500"]["alerts"][0])


class HeaderSyncKeyGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls._old_db_env = os.environ.get("READER_DB_PATH")
        os.environ["READER_DB_PATH"] = os.path.join(cls.tmp, "holiday1221.db")
        os.environ.pop("BYOB_OPEN_READS", None)
        database.init_db()
        server.RATE_LIMITER = server.RateLimiter()
        cls.httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.NovelReaderHandler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.owner = cls.register("owner")
        cls.other = cls.register("other")
        cls.novel_id = sample_books.seed_demo_novel(cls.owner["user"])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.RATE_LIMITER = server.RateLimiter()
        if cls._old_db_env is None:
            os.environ.pop("READER_DB_PATH", None)
        else:
            os.environ["READER_DB_PATH"] = cls._old_db_env

    @classmethod
    def register(cls, name):
        token = "dev_" + uuid.uuid4().hex
        body = json.dumps({"sync_key": "", "device_token": token, "device_name": name}).encode()
        req = urllib.request.Request(cls.base + "/api/auth/register-device", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=40) as r:
            data = json.loads(r.read())
        assert data["success"], data
        return {"user": data["user_id"], "key": data["sync_key"], "token": token}

    def get(self, path, sync_key=None, **params):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"X-Sync-Key": sync_key} if sync_key else {})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_book_detail_takes_header_key(self):
        path = "/api/novels/" + self.novel_id
        self.assertEqual(self.get(path, self.owner["key"], user_id=self.owner["user"]), 200)
        self.assertEqual(self.get(path, self.other["key"], user_id=self.owner["user"]), 401)
        self.assertEqual(self.get(path, None, user_id=self.owner["user"]), 401)

    def test_tts_diag_takes_header_key(self):
        self.assertEqual(self.get("/api/tts/diag", self.owner["key"], user_id=self.owner["user"]), 200)
        self.assertEqual(self.get("/api/tts/diag", self.other["key"], user_id=self.owner["user"]), 401)
        self.assertEqual(self.get("/api/tts/diag", None, user_id=self.owner["user"]), 401)


if __name__ == "__main__":
    unittest.main()
