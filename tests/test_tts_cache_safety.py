"""The server's voice cache and the PC relay must never hand out bad audio.

Found 2026-12-10:
- The Edge cache was written in place, so a second request for the same line could read half a file,
  and a crash mid-write left a cut-off clip that was served forever.
- The Edge retry renders at the plain rate and pitch but was stored under the asked-for pitch.
- Any 200 answer from the PC was passed on as MP3, so a sign-in or error page could be played (and
  stored on the phone) as the voice.
"""
import asyncio
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402

MP3 = b"ID3" + b"\x00" * 600


class FakeResponse:
    def __init__(self, body, status=200):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class AudioCheck(unittest.TestCase):
    def test_audio_and_not_audio(self):
        self.assertTrue(server.looks_like_audio(MP3))
        self.assertTrue(server.looks_like_audio(b"\xff\xf3" + b"\x00" * 400))
        self.assertTrue(server.looks_like_audio(b"RIFF" + b"\x00" * 400))
        self.assertFalse(server.looks_like_audio(b"<!DOCTYPE html><html>" + b" " * 400))
        self.assertFalse(server.looks_like_audio(b'{"error": "nope"}' + b" " * 400))
        self.assertFalse(server.looks_like_audio(b"ID3"))
        self.assertFalse(server.looks_like_audio(b""))
        self.assertFalse(server.looks_like_audio(None))

    def test_a_page_from_the_pc_is_not_passed_on_as_the_voice(self):
        info = {"url": "https://pc.example/byob-kokoro", "token": "t"}
        page = b"<html><body>Sign in</body></html>" + b" " * 500
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(page)):
            self.assertIsNone(server.fetch_kokoro_audio(info, "Hello.", "am_michael"))
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(MP3)):
            self.assertEqual(server.fetch_kokoro_audio(info, "Hello.", "am_michael"), MP3)


class CacheFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_write_is_whole_and_leaves_no_temp_file(self):
        path = os.path.join(self.dir, "a.mp3")
        server._write_tts_cache(path, MP3)
        self.assertEqual(server._read_tts_cache(path), MP3)
        self.assertEqual(os.listdir(self.dir), ["a.mp3"])

    def test_missing_or_empty_is_a_miss(self):
        self.assertIsNone(server._read_tts_cache(os.path.join(self.dir, "none.mp3")))
        empty = os.path.join(self.dir, "empty.mp3")
        open(empty, "wb").close()
        self.assertIsNone(server._read_tts_cache(empty))

    def test_pruner_skips_a_write_in_progress_and_clears_old_leftovers(self):
        fresh = os.path.join(self.dir, "x.mp3.tmp1")
        old = os.path.join(self.dir, "y.mp3.tmp2")
        for p in (fresh, old):
            with open(p, "wb") as f:
                f.write(b"1" * 10)
        os.utime(old, (1, 1))
        with mock.patch.object(server, "TTS_CACHE_DIR", self.dir):
            server.prune_tts_cache()
        self.assertTrue(os.path.exists(fresh))
        self.assertFalse(os.path.exists(old))


def fake_edge(fail_first):
    calls = {"n": 0, "args": []}

    class Communicate:
        def __init__(self, text, voice, rate="+0%", pitch="+0Hz"):
            calls["args"].append((rate, pitch))

        async def stream(self):
            calls["n"] += 1
            if fail_first and calls["n"] == 1:
                raise RuntimeError("edge hiccup")
            yield {"type": "audio", "data": MP3}

    return types.SimpleNamespace(Communicate=Communicate), calls


class EdgeRetry(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def synth(self, pitch, fail_first=True, text="A plain line for the retry test."):
        mod, calls = fake_edge(fail_first)
        with mock.patch.dict(sys.modules, {"edge_tts": mod}), \
                mock.patch.object(server, "TTS_CACHE_DIR", self.dir), \
                mock.patch.object(server.time, "sleep", lambda s: None):
            data = server.synthesize_speech(text, "en-US-BrianNeural", "+0%", pitch)
        return data, calls

    def test_retry_at_plain_pitch_is_not_stored_under_another_pitch(self):
        data, calls = self.synth("+10Hz")
        self.assertEqual(data, MP3, "the listener still gets audio")
        self.assertEqual(calls["args"][-1], ("+0%", "+0Hz"))
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".mp3")], [],
                         "plain-pitch audio must not be cached under +10Hz")

    def test_retry_is_stored_when_plain_pitch_was_asked_for(self):
        data, _ = self.synth("+0Hz")
        self.assertEqual(data, MP3)
        self.assertEqual(len([n for n in os.listdir(self.dir) if n.endswith(".mp3")]), 1)

    def test_first_try_is_stored_and_served_from_cache(self):
        data, calls = self.synth("+10Hz", fail_first=False)
        self.assertEqual(data, MP3)
        again, calls2 = self.synth("+10Hz", fail_first=False)
        self.assertEqual(again, MP3)
        self.assertEqual(calls2["n"], 0, "the second ask comes from the cache")


if __name__ == "__main__":
    unittest.main()


class StudioLineFitsThePhonesWait(unittest.TestCase):
    """Studio + its retry + the Kokoro stand-in must never outlast the phone's 50 s wait."""

    def setUp(self):
        self.now = [1000.0]
        self.asked = []

        def fake_fetch(info, text, voice, timeout=20):
            self.asked.append((voice, round(timeout, 1)))
            self.now[0] += timeout  # every ask runs to its timeout: a stalled PC
            return None

        p1 = mock.patch.object(server, "fetch_kokoro_audio", side_effect=fake_fetch)
        p2 = mock.patch.object(server.time, "time", side_effect=lambda: self.now[0])
        p3 = mock.patch.object(server.time, "sleep", side_effect=lambda s: None)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def test_no_deadline_keeps_the_old_behaviour(self):
        self.assertIsNone(server.fetch_kokoro_audio_retry({"url": "u"}, "Hi.", "am_michael", timeout=20))
        self.assertEqual(self.asked, [("am_michael", 20)])

    def test_stalled_studio_then_stand_in_stays_inside_the_budget(self):
        start = self.now[0]
        deadline = start + server.STUDIO_LINE_BUDGET_SECONDS
        server.fetch_kokoro_audio_retry({"url": "u"}, "Hi.", "vs_x", timeout=45, deadline=deadline)
        server.fetch_kokoro_audio_retry({"url": "u"}, "Hi.", "am_michael", deadline=deadline)
        self.assertLessEqual(self.now[0] - start, 50 - 3)
        # Studio got its full 45 s; the stand-in was not started with under 3 s left
        self.assertEqual(self.asked, [("vs_x", 45)])

    def test_quick_studio_failure_leaves_time_for_the_stand_in(self):
        def quick_fail(info, text, voice, timeout=20):
            self.asked.append((voice, round(timeout, 1)))
            self.now[0] += 1.0 if voice.startswith("vs_") else 2.0
            return None if voice.startswith("vs_") else MP3
        server.fetch_kokoro_audio.side_effect = quick_fail
        start = self.now[0]
        deadline = start + server.STUDIO_LINE_BUDGET_SECONDS
        self.assertIsNone(server.fetch_kokoro_audio_retry({"url": "u"}, "Hi.", "vs_x", timeout=45, deadline=deadline))
        got = server.fetch_kokoro_audio_retry({"url": "u"}, "Hi.", "am_michael", deadline=deadline)
        self.assertEqual(got, MP3)
        self.assertEqual([v for v, _ in self.asked], ["vs_x", "vs_x", "am_michael"])
        self.assertLessEqual(max(t for _, t in self.asked), 45)
