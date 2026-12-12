"""A Studio line relayed through the server must always be answered inside the phone's 50 s wait.

Studio and its Kokoro stand-in share one budget, and the Edge fallback that runs after both fail used
to sit outside it: Studio timing out at ~45 s left the stand-in under 3 s (skipped), Edge then ran its
own 35 s+, and the phone gave up at 50 s and marked the whole PC voice down.
Time is faked here: every slow call just moves a fake clock forward.
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402
from test_kokoro_engine import handler_for  # noqa: E402

PHONE_WAIT = 50.0
MP3 = b"ID3" + b"\x00" * 300


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s

    def __getattr__(self, name):
        return getattr(__import__("time"), name)


class RelayDeadline(unittest.TestCase):
    def run_line(self, kvoice, kokoro, edge):
        """kokoro(voice, timeout) and edge(deadline) return (seconds_spent, audio_or_None)."""
        clock = FakeClock()
        start = clock.now
        edge_calls = []
        kokoro_calls = []

        def fake_fetch(info, text, voice, timeout=20):
            kokoro_calls.append((voice, timeout))
            spent, data = kokoro(voice, timeout)
            clock.now += spent
            return data

        def fake_edge(text, voice="en-US-BrianNeural", rate="+0%", pitch="+0Hz", deadline=None):
            edge_calls.append(None if deadline is None else deadline - clock.now)
            spent, data = edge(deadline)
            clock.now += spent
            return data

        h = handler_for("/api/tts/speak?engine=kokoro&user_id=u1&kvoice=%s&text=hello%%20there" % kvoice)
        with mock.patch.object(server, "time", clock), \
                mock.patch.object(server, "kokoro_get", lambda u: {"url": "http://pc"}), \
                mock.patch.object(server, "kokoro_note", lambda *a, **k: None), \
                mock.patch.object(server, "fetch_kokoro_audio", fake_fetch), \
                mock.patch.object(server, "synthesize_speech", fake_edge):
            h.do_GET()
        return h, clock.now - start, edge_calls, kokoro_calls

    def test_a_studio_timeout_and_a_slow_edge_still_answer_before_the_phone_gives_up(self):
        def kokoro(voice, timeout):
            return (timeout, None)  # every ask runs to its full timeout and fails

        # Edge would take its own 35 s with no deadline; with one it is cut short.
        h, total, edge_calls, kokoro_calls = self.run_line("vs_x", kokoro, lambda d: (35.0 if d is None else 3.0, None))
        self.assertLess(total, PHONE_WAIT)
        self.assertEqual(h.sent_status, 503)

    def test_studio_cannot_use_the_whole_budget_so_the_stand_in_keeps_a_chance(self):
        h, total, edge_calls, kokoro_calls = self.run_line("vs_x", lambda v, t: (t, None), lambda d: (0.0, None))
        studio_first = kokoro_calls[0]
        self.assertEqual(studio_first[0], "vs_x")
        self.assertLessEqual(studio_first[1], 38)
        self.assertTrue(any(v == "am_michael" for v, _ in kokoro_calls), kokoro_calls)

    def test_edge_gets_at_most_what_is_left_of_the_same_deadline(self):
        # Studio fails after using 40 s of 46 (quick-fail retry not taken), stand-in skipped, ~6 s left.
        def kokoro(voice, timeout):
            return (40.0, None) if voice == "vs_x" else (0.0, None)

        h, total, edge_calls, kokoro_calls = self.run_line("vs_x", kokoro, lambda d: (0.0, MP3))
        self.assertEqual(len(edge_calls), 1, edge_calls)
        self.assertIsNotNone(edge_calls[0], "Edge was not given a deadline")
        self.assertLessEqual(edge_calls[0], server.STUDIO_LINE_BUDGET_SECONDS - 40.0 + 0.01)
        self.assertEqual(h.sent_status, 200)

    def test_with_under_five_seconds_left_edge_is_skipped_and_the_answer_is_a_quick_503(self):
        def kokoro(voice, timeout):
            return (43.0, None) if voice == "vs_x" else (0.0, None)

        h, total, edge_calls, kokoro_calls = self.run_line("vs_x", kokoro, lambda d: (35.0, MP3))
        self.assertEqual(edge_calls, [])
        self.assertEqual(h.sent_status, 503)
        self.assertLess(total, PHONE_WAIT)

    def test_the_normal_fast_path_is_unchanged(self):
        h, total, edge_calls, kokoro_calls = self.run_line("vs_x", lambda v, t: (2.0, MP3), lambda d: (35.0, MP3))
        self.assertEqual(h.sent_status, 200)
        self.assertEqual(h.sent_headers.get("X-BYoB-Engine"), "kokoro")
        self.assertEqual(edge_calls, [])
        self.assertEqual(len(kokoro_calls), 1)

    def test_plain_kokoro_fallback_to_edge_has_no_deadline(self):
        h, total, edge_calls, kokoro_calls = self.run_line("am_michael", lambda v, t: (20.0, None), lambda d: (1.0, MP3))
        self.assertEqual(h.sent_status, 200)
        self.assertEqual(edge_calls, [None])
        self.assertEqual(h.sent_headers.get("X-BYoB-Engine"), "edge")


if __name__ == "__main__":
    unittest.main()
