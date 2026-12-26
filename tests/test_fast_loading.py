"""The library, book and page answers that skip what the app already holds (2026-12-25).

Every start and every 30 second refresh used to download each cover again, opening a book sent its whole chapter list
again, and each script was downloaded again on every launch.
"""
import json
import os
import shutil
import subprocess
import threading
import unittest
import urllib.error
import urllib.request

import database
import server
from test_server_audit_2026_12_11 import _DbCase

HERE = os.path.dirname(os.path.abspath(__file__))
NODE = shutil.which("node")


class LiteAnswerTests(_DbCase):
    db_name = "test_fast_loading.db"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.NovelReaderHandler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        database.ensure_user_exists("fast_u")
        cls.make_novel("fast_u", "fast_n", "Fast", 3)
        cls.make_novel("fast_u", "fast_bare", "Bare", 1)
        cls.sql("UPDATE novels SET cover_data = 'data:image/png;base64,AAAA' WHERE id = 'fast_n'")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        super().tearDownClass()

    @staticmethod
    def sql(statement):
        conn = database.get_db()
        conn.execute(statement)
        conn.commit()
        conn.close()

    def get(self, path, headers=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.httpd.server_address[1], path), headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, res.headers, res.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def json(self, path):
        return json.loads(self.get(path)[2])

    def test_library_sends_a_fingerprint_and_the_cover_comes_on_request(self):
        full = {n["id"]: n for n in self.json("/api/novels?user_id=fast_u")["novels"]}
        lite = {n["id"]: n for n in self.json("/api/novels?user_id=fast_u&lite=1")["novels"]}
        self.assertEqual(lite["fast_n"]["total_chapters"], 3)
        self.assertEqual(lite["fast_n"]["volume_count"], 1)
        for nid in full:
            cover, tag = full[nid].pop("cover_data"), lite[nid].pop("cover_tag")
            self.assertEqual(bool(cover), bool(tag))
            self.assertEqual(full[nid], lite[nid])
        covers = self.json("/api/covers?user_id=fast_u&ids=fast_n,fast_bare,nope")["covers"]
        self.assertEqual(covers["fast_n"]["data"], "data:image/png;base64,AAAA")
        self.assertNotIn("nope", covers)

    def test_covers_of_another_account_are_not_handed_out(self):
        self.assertEqual(self.json("/api/covers?user_id=someone_else&ids=fast_n")["covers"], {})
        self.assertEqual(self.json("/api/covers?ids=fast_n")["covers"], {})

    def test_chapter_list_is_sent_only_when_it_changed(self):
        full = self.json("/api/novels/fast_bare?user_id=fast_u")
        first = self.json("/api/novels/fast_bare?user_id=fast_u&lite=1&have=")
        self.assertEqual(first["chapters"], full["chapters"])
        self.assertEqual(first["volumes"], full["volumes"])
        path = "/api/novels/fast_bare?user_id=fast_u&lite=1&have=" + first["list_tag"]
        again = self.json(path)
        self.assertTrue(again["unchanged"])
        self.assertNotIn("chapters", again)
        self.assertIn("progress", again)
        self.sql("UPDATE chapters SET title = 'Renamed' WHERE id = 'fast_bare_c1'")
        changed = self.json(path)
        self.assertNotIn("unchanged", changed)
        self.assertEqual(changed["chapters"][0]["title"], "Renamed")

    def test_unchanged_script_answers_304_and_a_stale_one_is_sent(self):
        status, headers, body = self.get("/js/storage.js")
        self.assertEqual(status, 200)
        tag = headers["ETag"]
        for held in (tag, "W/" + tag):
            status, _, empty = self.get("/js/storage.js", {"If-None-Match": held})
            self.assertEqual((status, empty), (304, b""))
        status, _, fresh = self.get("/js/storage.js", {"If-None-Match": '"old"'})
        self.assertEqual((status, fresh), (200, body))


def run(scenario):
    out = subprocess.run([NODE, os.path.join(HERE, "fast_loading_harness.js"), scenario],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    if out.returncode != 0:
        raise AssertionError("harness failed (%s): %s" % (scenario, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class FastClientTests(unittest.TestCase):
    def test_page_turn_uses_only_a_copy_from_this_version_of_the_book(self):
        res = run("page-turn")
        self.assertEqual(res["current"], {"text": "saved b", "fetches": 0, "loading": 0, "prev": "a", "next": "c"})
        self.assertEqual(res["outdated"], {"text": "server b", "fetches": 1, "loading": 1, "stamp": 200})

    def test_quiet_refresh_does_nothing_until_the_server_changed(self):
        res = run("quiet-refresh")
        self.assertEqual(res, {"same": 0, "movedOnServer": 1, "placePulled": 1, "serverSilent": 1})

    def test_saved_library_is_shown_only_for_this_device_account(self):
        res = run("saved-library")
        self.assertEqual(res["normal"], {"titles": ["Book"], "cover": "PIC", "drawn": 1})
        self.assertEqual(res["pairing"]["drawn"], 0)
        self.assertEqual(res["nothingSaved"]["drawn"], 0)

    def test_early_picture_gives_way_to_what_the_server_says(self):
        res = run("early-picture")
        self.assertEqual(res["serverEmpty"], [])
        self.assertEqual(res["otherAccount"], ["theirs"])
        self.assertEqual(res["serverSilent"], ["mine"])

    def test_missing_book_is_still_restored_from_the_offline_copy(self):
        res = run("restore-missing")
        self.assertEqual(res["missing"], {"restores": 1, "wholeCopyReads": 1})
        self.assertEqual(res["nothingMissing"], {"restores": 0, "wholeCopyReads": 0})

    def test_library_card_shows_the_percent_of_the_book_not_of_the_chapter(self):
        res = run("card-place")
        server = {"readPercent": 76, "lastReadTag": "Last: Chapter 191"}
        self.assertEqual(res["readElsewhere"], server)
        self.assertEqual(res["leftoverZero"], server)
        self.assertEqual(res["readOnHere"], {"readPercent": 80, "lastReadTag": "Last: Chapter 200"})
        self.assertEqual(res["noLocal"], server)
        self.assertEqual(res["neverRead"], {"readPercent": 0, "lastReadTag": "Not started"})

    def test_library_keeps_counts_and_places_while_the_server_is_silent(self):
        res = run("server-silent")
        self.assertEqual(res["asleep"], {"restores": 0, "counts": [4, 250], "resume": "Book / 2 / Chapter 4 / 80",
                                         "card": {"readPercent": 80, "lastReadTag": "Last: Chapter 4"}})
        self.assertEqual(res["noSavedList"], {"restores": 0, "counts": [4, 0], "resume": "Book / 2 / Chapter 2 / 40",
                                              "card": {"readPercent": 40, "lastReadTag": "Last: Chapter 2"}})
        self.assertEqual(res["lostBooks"]["restores"], 1)

    def test_worker_checks_scripts_every_time_and_pictures_rarely(self):
        res = run("worker-assets")
        self.assertEqual(res, {"script": 3, "icon": 1, "mode": "no-cache"})


if __name__ == "__main__":
    unittest.main()
