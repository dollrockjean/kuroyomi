import unittest
import io
import json
import os
import sys
from email.message import Message

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import database
import server
import epub_parser
sys.path.append('/Users/rdoll/.gemini/antigravity/brain/c58f8699-3179-46c5-bf49-351707dccd79/scratch')
from test_epub import create_sample_epub

def create_mock_handler(path, method="GET", body=None, headers=None):
    handler = server.NovelReaderHandler.__new__(server.NovelReaderHandler)
    handler.request_version = "HTTP/1.1"
    handler.path = path
    handler.command = method
    
    msg = Message()
    if headers:
        for k, v in headers.items():
            msg[k] = v
    handler.headers = msg
    
    if body:
        handler.rfile = io.BytesIO(body)
        handler.headers["Content-Length"] = str(len(body))
    else:
        handler.rfile = io.BytesIO()
        handler.headers["Content-Length"] = "0"
        
    handler.wfile = io.BytesIO()
    handler.sent_status = None
    handler.sent_headers = {}
    
    def mock_send_response(status, message=None):
        handler.sent_status = status
    def mock_send_header(keyword, value):
        handler.sent_headers[keyword] = value
    def mock_end_headers():
        pass
        
    handler.send_response = mock_send_response
    handler.send_header = mock_send_header
    handler.end_headers = mock_end_headers
    
    return handler

def auth_headers(user_id):
    """Link a test device to the account and return the header the app sends (the server rejects other callers)."""
    token = f"test_device_{user_id}"
    database.register_device(user_id, token, "Test Device", "unittest", True)
    return {"X-Device-Token": token}

class ApiDirectTests(unittest.TestCase):
    def setUp(self):
        self.test_db = os.path.join(os.path.dirname(__file__), "api_test.db")
        if os.path.exists(self.test_db):
            os.remove(self.test_db)
        database.DB_PATH = self.test_db
        database.init_db()

    def tearDown(self):
        if os.path.exists(self.test_db):
            try:
                os.remove(self.test_db)
            except Exception:
                pass

    def test_01_auth_and_device_session(self):
        reg_body = json.dumps({
            "sync_key": "READER-ALPHA-1",
            "device_token": "token_apple_iphone",
            "device_name": "iPhone 16",
            "remember": True
        }).encode('utf-8')

        h = create_mock_handler("/api/auth/register-device", "POST", reg_body)
        h.do_POST()
        res = json.loads(h.wfile.getvalue().decode('utf-8'))
        self.assertTrue(res["success"])
        self.assertEqual(res["sync_key"], "READER-ALPHA-1")
        self.assertEqual(res["device_token"], "token_apple_iphone")
        user_id = res["user_id"]

        h2 = create_mock_handler("/api/auth/device-session?device_token=token_apple_iphone", "GET")
        h2.do_GET()
        res2 = json.loads(h2.wfile.getvalue().decode('utf-8'))
        self.assertTrue(res2["authenticated"])
        self.assertEqual(res2["user_id"], user_id)
        self.assertEqual(res2["device_name"], "iPhone 16")

        h3 = create_mock_handler(f"/api/devices?user_id={user_id}", "GET", headers={"X-Device-Token": "token_apple_iphone"})
        h3.do_GET()
        res3 = json.loads(h3.wfile.getvalue().decode('utf-8'))
        self.assertEqual(len(res3["devices"]), 1)
        self.assertEqual(res3["devices"][0]["device_name"], "iPhone 16")

    def test_02_progress_and_last_read(self):
        user_id = database.get_or_create_user("PROGRESS_USER")
        import sample_books
        sample_books.seed_demo_novel(user_id)

        h_novels = create_mock_handler(f"/api/novels?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_novels.do_GET()
        novels = json.loads(h_novels.wfile.getvalue().decode('utf-8'))["novels"]
        novel_id = novels[0]["id"]

        h_detail = create_mock_handler(f"/api/novels/{novel_id}?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_detail.do_GET()
        detail = json.loads(h_detail.wfile.getvalue().decode('utf-8'))
        vol_id = detail["volumes"][0]["id"]
        ch = detail["chapters"][1]

        # Post reading progress
        prog_body = json.dumps({
            "user_id": user_id,
            "sync_key": "PROGRESS_USER",  # progress writes need the account's key or device token
            "novel_id": novel_id,
            "volume_id": vol_id,
            "chapter_id": ch["id"],
            "paragraph_index": 3,
            "scroll_percent": 33.5
        }).encode('utf-8')

        h_prog = create_mock_handler("/api/progress", "POST", prog_body)
        h_prog.do_POST()
        self.assertTrue(json.loads(h_prog.wfile.getvalue().decode('utf-8'))["success"])

        # Fetch last read
        h_last = create_mock_handler(f"/api/last-read?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_last.do_GET()
        last_read = json.loads(h_last.wfile.getvalue().decode('utf-8'))["last_read"]
        self.assertEqual(last_read["novel_id"], novel_id)
        self.assertEqual(last_read["chapter_id"], ch["id"])
        self.assertEqual(last_read["paragraph_index"], 3)
        self.assertEqual(last_read["scroll_percent"], 33.5)

    def test_03_chapter_detail_and_navigation(self):
        user_id = database.get_or_create_user("CHAPTER_NAV_USER")
        import sample_books
        sample_books.seed_demo_novel(user_id)

        # Get novel details
        h_novels = create_mock_handler(f"/api/novels?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_novels.do_GET()
        novel_id = json.loads(h_novels.wfile.getvalue().decode('utf-8'))["novels"][0]["id"]

        h_detail = create_mock_handler(f"/api/novels/{novel_id}?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_detail.do_GET()
        chapters = json.loads(h_detail.wfile.getvalue().decode('utf-8'))["chapters"]

        # Request Chapter 2 (should have prev=Chapter 1, next=Chapter 3)
        ch2_id = chapters[1]["id"]
        h_ch2 = create_mock_handler(f"/api/chapters/{ch2_id}", "GET")
        h_ch2.do_GET()
        ch2_data = json.loads(h_ch2.wfile.getvalue().decode('utf-8'))

        self.assertEqual(ch2_data["id"], ch2_id)
        self.assertEqual(ch2_data["global_index"], 2)
        self.assertIsNotNone(ch2_data["prev_chapter"])
        self.assertEqual(ch2_data["prev_chapter"]["id"], chapters[0]["id"])
        self.assertIsNotNone(ch2_data["next_chapter"])
        self.assertEqual(ch2_data["next_chapter"]["id"], chapters[2]["id"])

    def test_04_user_settings_api(self):
        user_id = database.get_or_create_user("SETTINGS_API_USER")
        payload = json.dumps({
            "user_id": user_id,
            "sync_key": "SETTINGS_API_USER",  # settings writes need the account's key or device token
            "theme": "sepia-parchment",
            "font_family": "serif",
            "font_size": 24,
            "line_height": 2.1,
            "content_width": "narrow",
            "auto_scroll_speed": 42,
            "tts_voice": "Karen",
            "tts_rate": 1.15,
            "tts_pitch": 0.95,
            "library_view_mode": "list",
            "library_sort_by": "length"
        }).encode('utf-8')

        h_set = create_mock_handler("/api/settings", "POST", payload)
        h_set.do_POST()
        self.assertTrue(json.loads(h_set.wfile.getvalue().decode('utf-8'))["success"])

        h_get = create_mock_handler(f"/api/settings?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_get.do_GET()
        saved = json.loads(h_get.wfile.getvalue().decode('utf-8'))["settings"]
        self.assertEqual(saved["theme"], "sepia-parchment")
        self.assertEqual(saved["font_family"], "serif")
        self.assertEqual(saved["font_size"], 24)
        self.assertEqual(saved["auto_scroll_speed"], 42)
        self.assertEqual(saved["tts_voice"], "Karen")
        self.assertEqual(saved["library_view_mode"], "list")
        self.assertEqual(saved["library_sort_by"], "length")

    def test_05_multipart_upload_and_add_volume(self):
        user_id = database.get_or_create_user("UPLOAD_USER")
        epub1 = create_sample_epub(
            "Nebula Sovereign Vol 1",
            "Azure Dragon",
            [("Chapter 1: Stardust", "<p>Stardust fell upon the ruins.</p>")]
        )
        epub2 = create_sample_epub(
            "Nebula Sovereign Vol 2",
            "Azure Dragon",
            [("Chapter 2: Celestial Star", "<p>A celestial star awakened.</p>")]
        )

        boundary = "---------------------------974767299852498929531610575"
        body = bytearray()

        def add_field(name, val):
            body.extend(f"--{boundary}\r\n".encode('utf-8'))
            body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
            body.extend(f"{val}\r\n".encode('utf-8'))

        def add_file(name, fname, data):
            body.extend(f"--{boundary}\r\n".encode('utf-8'))
            body.extend(f'Content-Disposition: form-data; name="{name}"; filename="{fname}"\r\n'.encode('utf-8'))
            body.extend(b"Content-Type: application/epub+zip\r\n\r\n")
            body.extend(data)
            body.extend(b"\r\n")

        add_field("user_id", user_id)
        add_field("series_title", "Nebula Sovereign")
        add_file("files", "Nebula_Vol1.epub", epub1)
        add_file("files", "Nebula_Vol2.epub", epub2)
        body.extend(f"--{boundary}--\r\n".encode('utf-8'))

        headers = {
            **auth_headers(user_id), "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body))
        }

        h_up = create_mock_handler("/api/upload", "POST", bytes(body), headers)
        h_up.do_POST()
        res = json.loads(h_up.wfile.getvalue().decode('utf-8'))
        self.assertTrue(res.get("success"))
        self.assertEqual(res["novel_title"], "Nebula Sovereign")
        self.assertEqual(res["volumes_added"], 2)
        self.assertEqual(res["chapters_added"], 2)
        novel_id = res["novel_id"]

        # Now test adding Volume 3 to this existing novel series
        epub3 = create_sample_epub(
            "Nebula Sovereign Vol 3",
            "Azure Dragon",
            [("Chapter 3: The Void God", "<p>The void god opened his eyes.</p>")]
        )
        body3 = bytearray()
        body3.extend(f"--{boundary}\r\n".encode('utf-8'))
        body3.extend(f'Content-Disposition: form-data; name="user_id"\r\n\r\n'.encode('utf-8'))
        body3.extend(f"{user_id}\r\n".encode('utf-8'))
        body3.extend(f"--{boundary}\r\n".encode('utf-8'))
        body3.extend(f'Content-Disposition: form-data; name="novel_id"\r\n\r\n'.encode('utf-8'))
        body3.extend(f"{novel_id}\r\n".encode('utf-8'))
        body3.extend(f"--{boundary}\r\n".encode('utf-8'))
        body3.extend(f'Content-Disposition: form-data; name="files"; filename="Nebula_Vol3.epub"\r\n'.encode('utf-8'))
        body3.extend(b"Content-Type: application/epub+zip\r\n\r\n")
        body3.extend(epub3)
        body3.extend(b"\r\n")
        body3.extend(f"--{boundary}--\r\n".encode('utf-8'))

        h_up3 = create_mock_handler("/api/upload", "POST", bytes(body3), {
            **auth_headers(user_id), "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body3))
        })
        h_up3.do_POST()
        res3 = json.loads(h_up3.wfile.getvalue().decode('utf-8'))
        self.assertTrue(res3.get("success"))
        self.assertEqual(res3["volumes_added"], 1)

        # Verify novel has 3 volumes and 3 chapters (global indices 1, 2, 3)
        h_verify = create_mock_handler(f"/api/novels/{novel_id}?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_verify.do_GET()
        final_data = json.loads(h_verify.wfile.getvalue().decode('utf-8'))
        self.assertEqual(len(final_data["volumes"]), 3)
        self.assertEqual(len(final_data["chapters"]), 3)
        self.assertEqual(final_data["chapters"][2]["global_index"], 3)
        self.assertEqual(final_data["chapters"][2]["title"], "Chapter 3: The Void God")

    def test_05b_duplicate_chapter_deduplication(self):
        user_id = database.get_or_create_user("DEDUP_USER")
        # Vol 1 has chapters 1, 2, 3
        v1 = create_sample_epub(
            "Star Chronicles Vol 1",
            "Astral Author",
            [
                ("Chapter 1: The Departure", "<p>We left the station behind.</p>"),
                ("Chapter 2: Deep Void", "<p>Silence in the deep void.</p>"),
                ("Chapter 3: Encounter", "<p>A strange signal appeared.</p>")
            ]
        )
        boundary = "---------------------------12345678901234567890"
        body1 = bytearray()
        def add_f(b, name, val):
            b.extend(f"--{boundary}\r\n".encode('utf-8'))
            b.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
            b.extend(f"{val}\r\n".encode('utf-8'))
        def add_fl(b, name, fname, data):
            b.extend(f"--{boundary}\r\n".encode('utf-8'))
            b.extend(f'Content-Disposition: form-data; name="{name}"; filename="{fname}"\r\n'.encode('utf-8'))
            b.extend(b"Content-Type: application/epub+zip\r\n\r\n")
            b.extend(data)
            b.extend(b"\r\n")

        add_f(body1, "user_id", user_id)
        add_f(body1, "series_title", "Star Chronicles")
        add_fl(body1, "files", "Star_Vol1.epub", v1)
        body1.extend(f"--{boundary}--\r\n".encode('utf-8'))

        h1 = create_mock_handler("/api/upload", "POST", bytes(body1), {
            **auth_headers(user_id), "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body1))
        })
        h1.do_POST()
        r1 = json.loads(h1.wfile.getvalue().decode('utf-8'))
        self.assertTrue(r1["success"])
        self.assertEqual(r1["chapters_added"], 3)
        novel_id = r1["novel_id"]

        # Vol 2 has chapters 2, 3 (duplicates!), and 4, 5 (new!)
        v2 = create_sample_epub(
            "Star Chronicles Vol 2",
            "Astral Author",
            [
                ("Chapter 2: Deep Void", "<p>Silence in the deep void.</p>"),
                ("Chapter 3: Encounter", "<p>A strange signal appeared.</p>"),
                ("Chapter 4: The Artifact", "<p>The artifact began glowing.</p>"),
                ("Chapter 5: Breakthrough", "<p>Hyperjump successful.</p>")
            ]
        )
        body2 = bytearray()
        add_f(body2, "user_id", user_id)
        add_f(body2, "target_novel_id", novel_id)
        add_fl(body2, "files", "Star_Vol2.epub", v2)
        body2.extend(f"--{boundary}--\r\n".encode('utf-8'))

        h2 = create_mock_handler("/api/upload", "POST", bytes(body2), {
            **auth_headers(user_id), "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body2))
        })
        h2.do_POST()
        r2 = json.loads(h2.wfile.getvalue().decode('utf-8'))
        self.assertTrue(r2["success"])
        self.assertEqual(r2["duplicates_skipped"], 2)
        self.assertEqual(r2["chapters_added"], 2)
        self.assertEqual(r2["total_chapters"], 5)

        # Verify database chapters are exactly 5, numbered 1 through 5
        h_chk = create_mock_handler(f"/api/novels/{novel_id}?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_chk.do_GET()
        chk_data = json.loads(h_chk.wfile.getvalue().decode('utf-8'))
        self.assertEqual(len(chk_data["chapters"]), 5)
        for expected_idx, ch in enumerate(chk_data["chapters"], start=1):
            self.assertEqual(ch["global_index"], expected_idx)
            self.assertTrue(ch["title"].startswith(f"Chapter {expected_idx}"))

    def test_06_delete_novel_endpoint(self):
        user_id = database.get_or_create_user("DELETE_USER")
        import sample_books
        sample_books.seed_demo_novel(user_id)

        h_novels = create_mock_handler(f"/api/novels?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_novels.do_GET()
        novel_id = json.loads(h_novels.wfile.getvalue().decode('utf-8'))["novels"][0]["id"]

        del_body = json.dumps({"user_id": user_id, "novel_id": novel_id}).encode('utf-8')
        h_del = create_mock_handler("/api/novels/delete", "POST", del_body, auth_headers(user_id))
        h_del.do_POST()
        self.assertTrue(json.loads(h_del.wfile.getvalue().decode('utf-8'))["success"])

        # Check novel no longer exists
        h_novels2 = create_mock_handler(f"/api/novels?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_novels2.do_GET()
        novels2 = json.loads(h_novels2.wfile.getvalue().decode('utf-8'))["novels"]
        self.assertEqual(len(novels2), 0)

    def test_07_tts_endpoints(self):
        # 1. Test Voices List
        h_voices = create_mock_handler("/api/tts/voices", "GET")
        h_voices.do_GET()
        voices_data = json.loads(h_voices.wfile.getvalue().decode('utf-8'))
        self.assertIn("voices", voices_data)
        self.assertTrue(len(voices_data["voices"]) >= 5)
        self.assertEqual(voices_data["voices"][0]["id"], "en-US-BrianNeural")

        # 2. Test Realistic Speech Synthesis Endpoint
        h_speak = create_mock_handler("/api/tts/speak?text=Hello+world&voice=en-US-BrianNeural", "GET")
        h_speak.do_GET()
        raw_val = h_speak.wfile.getvalue()
        # Should return HTTP 200 and audio/mpeg
        self.assertTrue(b"200 OK" in raw_val or len(raw_val) > 100)

    def test_08_health_and_cloud_backup_restore(self):
        # 1. Health check for cloud hosts
        h_health = create_mock_handler("/health", "GET")
        h_health.do_GET()
        health_data = json.loads(h_health.wfile.getvalue().decode('utf-8'))
        self.assertEqual(health_data["status"], "healthy")

        # 2. Backup export
        user_id = database.get_or_create_user("CLOUD_SAFEGUARD_USER")
        import sample_books
        sample_books.seed_demo_novel(user_id)

        h_backup = create_mock_handler(f"/api/backup?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_backup.do_GET()
        backup_data = json.loads(h_backup.wfile.getvalue().decode('utf-8'))
        self.assertEqual(backup_data["user_id"], user_id)
        self.assertTrue(len(backup_data["novels"]) > 0)

        # 3. Restore to new user
        new_user = database.get_or_create_user("RESTORED_TARGET_USER")
        restore_body = json.dumps({
            "user_id": new_user,
            "backup_data": backup_data
        }).encode('utf-8')

        h_restore = create_mock_handler("/api/restore", "POST", restore_body, auth_headers(new_user))
        h_restore.do_POST()
        restore_res = json.loads(h_restore.wfile.getvalue().decode('utf-8'))
        self.assertTrue(restore_res["success"])
        self.assertTrue(restore_res["novels_restored"] > 0)

    def test_09_cover_update(self):
        user_id = database.get_or_create_user("COVER_TEST_USER")
        import sample_books
        novel_id = sample_books.seed_demo_novel(user_id)

        custom_cover = "data:image/jpeg;base64,mockcoverdata123"
        cover_body = json.dumps({
            "novel_id": novel_id,
            "user_id": user_id,
            "cover_data": custom_cover
        }).encode('utf-8')

        h_cover = create_mock_handler("/api/novels/cover", "POST", cover_body, auth_headers(user_id))
        h_cover.do_POST()
        cover_res = json.loads(h_cover.wfile.getvalue().decode('utf-8'))
        self.assertTrue(cover_res["success"])

        # Verify cover updated in novel query
        h_novels = create_mock_handler(f"/api/novels?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_novels.do_GET()
        novels = json.loads(h_novels.wfile.getvalue().decode('utf-8'))["novels"]
        matched = [n for n in novels if n["id"] == novel_id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["cover_data"], custom_cover)

    def test_10_multi_file_ordered_upload_and_cross_volume_continuity(self):
        user_id = database.get_or_create_user("ORDERED_MULTI_UPLOAD_USER")
        
        # Create Part A (Vol 1) and Part B (Vol 2)
        # Note: both volumes have chapters starting at 1
        part_a_data = create_sample_epub(
            "Apex Legend Part A",
            "Scribe Author",
            [
                ("Chapter 1: Awakening", "<p>Part A: The ancient power awakens.</p>"),
                ("Chapter 2: The First Steps", "<p>Part A: Taking first steps out of the sanctuary.</p>")
            ]
        )
        part_b_data = create_sample_epub(
            "Apex Legend Part B",
            "Scribe Author",
            [
                ("Chapter 1: The New Horizon", "<p>Part B: A brand new horizon greets the party.</p>"),
                ("Chapter 2: The Trial Continues", "<p>Part B: Continuing the deadly trials.</p>")
            ]
        )

        boundary = "---------------------------OrderedTestBoundary98765"
        body = bytearray()
        def add_f(b, name, val):
            b.extend(f"--{boundary}\r\n".encode('utf-8'))
            b.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
            b.extend(f"{val}\r\n".encode('utf-8'))
        def add_fl(b, name, fname, data):
            b.extend(f"--{boundary}\r\n".encode('utf-8'))
            b.extend(f'Content-Disposition: form-data; name="{name}"; filename="{fname}"\r\n'.encode('utf-8'))
            b.extend(b"Content-Type: application/epub+zip\r\n\r\n")
            b.extend(data)
            b.extend(b"\r\n")

        add_f(body, "user_id", user_id)
        add_f(body, "series_title", "Apex Legend Series")
        # Intentionally provide file_order specifying PartA first, then PartB
        add_f(body, "file_order", json.dumps(["Apex_PartA.epub", "Apex_PartB.epub"]))
        
        # But add files in reverse order in multipart body to test file_order prioritization
        add_fl(body, "files", "Apex_PartB.epub", part_b_data)
        add_fl(body, "files", "Apex_PartA.epub", part_a_data)
        body.extend(f"--{boundary}--\r\n".encode('utf-8'))

        handler = create_mock_handler("/api/upload", "POST", bytes(body), {
            **auth_headers(user_id), "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body))
        })
        handler.do_POST()
        res = json.loads(handler.wfile.getvalue().decode('utf-8'))
        self.assertTrue(res["success"])
        self.assertEqual(res["volumes_added"], 2)
        self.assertEqual(res["chapters_added"], 4)
        self.assertEqual(res["duplicates_skipped"], 0)
        novel_id = res["novel_id"]

        # Fetch novel detail and verify volume and chapter sequencing
        h_novel = create_mock_handler(f"/api/novels/{novel_id}?user_id={user_id}", "GET", headers=auth_headers(user_id))
        h_novel.do_GET()
        novel_detail = json.loads(h_novel.wfile.getvalue().decode('utf-8'))
        
        # Volumes should be PartA as Vol 1, PartB as Vol 2
        vols = novel_detail["volumes"]
        self.assertEqual(len(vols), 2)
        self.assertEqual(vols[0]["volume_number"], 1)
        self.assertIn("PartA", vols[0]["file_name"])
        self.assertEqual(vols[1]["volume_number"], 2)
        self.assertIn("PartB", vols[1]["file_name"])

        # Chapters must be ordered PartA Ch 1, PartA Ch 2, PartB Ch 1, PartB Ch 2
        chs = novel_detail["chapters"]
        self.assertEqual(len(chs), 4)
        self.assertEqual(chs[0]["global_index"], 1)
        self.assertEqual(chs[0]["title"], "Chapter 1: Awakening")
        self.assertEqual(chs[1]["global_index"], 2)
        self.assertEqual(chs[1]["title"], "Chapter 2: The First Steps")
        self.assertEqual(chs[2]["global_index"], 3)
        self.assertEqual(chs[2]["title"], "Chapter 1: The New Horizon")
        self.assertEqual(chs[3]["global_index"], 4)
        self.assertEqual(chs[3]["title"], "Chapter 2: The Trial Continues")

if __name__ == "__main__":
    unittest.main()

