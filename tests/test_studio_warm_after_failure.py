"""A failure (a game holding the card) must not make Studio "cold" again: the model is still loaded, so its
next slow line has to earn the 2-minute rest. Only the run of failures that gets VoiceStudio restarted
by the supervisor (3 in a row) means the first line after will load the model again."""
import io
import os
import sys
import unittest
import wave
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import kokoro_server as kserv


def slow_ok(seconds):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(b"\x01\x00" * 2400)
    clock = [5000.0]

    class Resp:
        def read(self_inner):
            clock[0] += seconds
            return buf.getvalue()
        def __enter__(self_inner): return self_inner
        def __exit__(self_inner, *a): return False
    return clock, Resp()


class WarmSurvivesFailure(unittest.TestCase):
    def setUp(self):
        kserv.VS_STATE.update(fails=0, cool_until=0.0, warm=False)

    def _ok(self, clock, resp):
        with mock.patch.object(kserv.time, "time", side_effect=lambda: clock[0]), \
                mock.patch("urllib.request.urlopen", return_value=resp), \
                mock.patch.object(kserv, "vs_profile", return_value=""):
            kserv.vs_pcm("Hello.", "vs_default")

    def test_slow_line_after_a_single_failure_still_rests(self):
        clock, resp = slow_ok(25)
        self._ok(clock, resp)  # first line after start: model loading, no rest
        self.assertEqual(kserv.VS_STATE["cool_until"], 0.0)
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("busy")):
            with self.assertRaises(TimeoutError):
                kserv.vs_pcm("Hello.", "vs_default")
        self.assertTrue(kserv.VS_STATE["warm"])
        kserv.VS_STATE["cool_until"] = 0.0  # the rest is over
        clock, resp = slow_ok(25)
        self._ok(clock, resp)
        self.assertGreater(kserv.VS_STATE["cool_until"], clock[0])

    def test_run_of_failures_that_restarts_studio_makes_it_cold_again(self):
        kserv.VS_STATE["warm"] = True
        for _ in range(3):
            kserv.VS_STATE["cool_until"] = 0.0
            with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("down")):
                with self.assertRaises(TimeoutError):
                    kserv.vs_pcm("Hello.", "vs_default")
        self.assertFalse(kserv.VS_STATE["warm"])


if __name__ == "__main__":
    unittest.main()
