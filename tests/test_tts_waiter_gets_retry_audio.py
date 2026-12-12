"""Two requests for the same pitched line: Edge fails at the custom pitch, the first one retries at the
plain pitch and gets audio. The second one, which waited on the first, must get that audio too, and the
plain audio must not be cached under the pitched key."""
import hashlib
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import server

PLAIN_AUDIO = b"PLAIN" * 100


class FakeCommunicate:
    started = threading.Event()
    release = threading.Event()

    def __init__(self, txt, v, rate="+0%", pitch="+0Hz"):
        self.pitch = pitch

    async def stream(self):
        if self.pitch != "+0Hz":
            FakeCommunicate.started.set()
            # hold the first attempt until the second request is waiting on it
            while not FakeCommunicate.release.is_set():
                import asyncio
                await asyncio.sleep(0.01)
            raise RuntimeError("no audio at this pitch")
        yield {"type": "audio", "data": PLAIN_AUDIO}


class WaiterGetsRetryAudio(unittest.TestCase):
    def test_waiter_gets_plain_pitch_retry_audio_and_cache_stays_clean(self):
        text = "A unique line for the waiter test %f." % time.time()
        voice, pitch = "en-US-BrianNeural", "+5Hz"
        FakeCommunicate.started.clear()
        FakeCommunicate.release.clear()
        fake = types.SimpleNamespace(Communicate=FakeCommunicate)
        results = {}

        def ask(name):
            results[name] = server.synthesize_speech(text, voice=voice, pitch=pitch)

        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            t1 = threading.Thread(target=ask, args=("first",))
            t1.start()
            self.assertTrue(FakeCommunicate.started.wait(5))
            t2 = threading.Thread(target=ask, args=("second",))
            t2.start()
            time.sleep(0.4)  # let the second request reach the wait
            FakeCommunicate.release.set()
            t1.join(20)
            t2.join(20)

        self.assertEqual(results.get("first"), PLAIN_AUDIO)
        self.assertEqual(results.get("second"), PLAIN_AUDIO)
        clean = server.normalize_text_for_narration(text)
        key = hashlib.sha256(
            f"{voice}_{server.normalize_rate('+0%')}_{server.normalize_pitch(pitch)}_{clean}".encode("utf-8")).hexdigest()
        self.assertFalse(os.path.exists(os.path.join(server.TTS_CACHE_DIR, key + ".mp3")))
        self.assertEqual(server._IN_FLIGHT_TTS, {})


if __name__ == "__main__":
    unittest.main()
