"""The server remembers, for ~45 s, a PC that is registered but does not answer at all.

Without it every paragraph and look-ahead ask waits the full timeout again. A live PC that says
"503 resting/busy", or one slow Studio line, must never be marked down.
"""
import os
import socket
import sys
import time
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402
from test_kokoro_engine import handler_for  # noqa: E402

MP3 = b"ID3" + b"\x00" * 300
USER = "pcdown-user"


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return MP3


def info():
    return {"url": "https://pc.example", "token": "t", "_user": USER}


class PcDownMemory(unittest.TestCase):
    def setUp(self):
        self.reset()

    def tearDown(self):
        self.reset()

    @staticmethod
    def reset():
        server.kokoro_clear_down(USER)
        with server._KOKORO_LOCK:
            server._KOKORO_ALIVE.pop(USER, None)

    def ask(self, exc, voice="am_michael", timeout=20):
        with mock.patch("urllib.request.urlopen", side_effect=exc):
            return server.fetch_kokoro_audio(info(), "hello", voice, timeout=timeout)

    def test_connection_refused_marks_the_pc_down(self):
        self.assertIsNone(self.ask(urllib.error.URLError(ConnectionRefusedError("refused"))))
        self.assertTrue(server.kokoro_down_recently(USER))

    def test_one_plain_kokoro_timeout_alone_does_not_mark_down(self):
        self.assertIsNone(self.ask(socket.timeout("timed out"), timeout=20))
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_two_plain_kokoro_timeouts_in_a_row_mark_down(self):
        self.ask(socket.timeout("timed out"), timeout=20)
        self.ask(socket.timeout("timed out"), timeout=20)
        self.assertTrue(server.kokoro_down_recently(USER))

    def test_timeouts_after_an_http_answer_never_mark_down(self):
        # Quick Studio 503, then the Kokoro stand-in times out (twice, even): the PC did answer.
        err = urllib.error.HTTPError("https://pc.example/tts", 503, "Studio resting", {}, None)
        self.ask(err, voice="vs_x", timeout=38)
        self.ask(socket.timeout("timed out"), timeout=20)
        self.ask(socket.timeout("timed out"), timeout=20)
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_two_timeouts_too_far_apart_do_not_mark_down(self):
        self.ask(socket.timeout("timed out"), timeout=20)
        with server._KOKORO_LOCK:
            server._KOKORO_TIMEOUTS[USER] = time.time() - 120
        self.ask(socket.timeout("timed out"), timeout=20)
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_503_resting_from_a_live_pc_is_not_down(self):
        err = urllib.error.HTTPError("https://pc.example/tts", 503, "Studio resting", {}, None)
        self.assertIsNone(self.ask(err, voice="vs_x", timeout=38))
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_slow_studio_timeout_is_not_down(self):
        self.assertIsNone(self.ask(socket.timeout("timed out"), voice="vs_x", timeout=38))
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_a_short_budget_timeout_is_not_down(self):
        self.assertIsNone(self.ask(socket.timeout("timed out"), timeout=3))
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_any_audio_answer_clears_the_memory(self):
        server.kokoro_mark_down(USER)
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse()):
            self.assertEqual(server.fetch_kokoro_audio(info(), "hello", "am_michael"), MP3)
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_a_fresh_registration_clears_the_memory(self):
        server.kokoro_mark_down(USER)
        server.kokoro_set(USER, {"url": "https://pc.example", "token": "t"})
        try:
            self.assertFalse(server.kokoro_down_recently(USER))
        finally:
            server.kokoro_set(USER, None)

    def test_the_memory_expires(self):
        server.kokoro_mark_down(USER)
        with server._KOKORO_LOCK:
            server._KOKORO_DOWN[USER] = time.time() - 1
        self.assertFalse(server.kokoro_down_recently(USER))

    def test_no_quick_retry_after_a_dead_answer(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=urllib.error.URLError(ConnectionRefusedError("refused"))) as uo:
            out = server.fetch_kokoro_audio_retry(info(), "hello", "am_michael")
        self.assertIsNone(out)
        self.assertEqual(uo.call_count, 1)

    def test_speak_goes_straight_to_edge_while_the_pc_is_down(self):
        server.kokoro_mark_down("u1")
        try:
            fetched = []
            h = handler_for("/api/tts/speak?engine=kokoro&user_id=u1&kvoice=vs_x&text=hello%20there")
            with mock.patch.object(server, "kokoro_get", lambda u: {"url": "http://pc", "_user": u}), \
                    mock.patch.object(server, "kokoro_note", lambda *a, **k: None), \
                    mock.patch.object(server, "fetch_kokoro_audio",
                                      lambda *a, **k: fetched.append(1)), \
                    mock.patch.object(server, "synthesize_speech", lambda *a, **k: MP3):
                h.do_GET()
            self.assertEqual(fetched, [])
            self.assertEqual(h.sent_status, 200)
            self.assertEqual(h.sent_headers.get("X-BYoB-Engine"), "edge")
            self.assertEqual(h.sent_headers.get("X-BYoB-Fallback"), "PC did not answer (recently down)")
        finally:
            server.kokoro_clear_down("u1")


if __name__ == "__main__":
    unittest.main()
