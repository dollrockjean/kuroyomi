"""The PC voices have to heal themselves after the graphics card fails.

Found 2026-12-03: the card ran out of memory, and from then on Kokoro answered every paragraph with
CUBLAS_STATUS_NOT_INITIALIZED and Studio with 503 until someone restarted them, so the app fell back
to Edge for hours. Now Kokoro moves itself to the processor at once, and the supervisor restarts each
one onto the card. Also: the PC is reached on a fixed address (hive.roccodoll.com/byob-kokoro), and
the app and the BYoB server wait long enough for Studio.
"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import kokoro_server as kserv
import kokoro_supervisor as ks

try:
    import numpy as np
except ImportError:  # the voice runs on the PC; a Mac without numpy skips these
    np = None


class FakeKokoro:
    def __init__(self, fail_with=None):
        self.fail_with = fail_with
        self.calls = 0

    def create(self, text, voice, speed, lang):
        self.calls += 1
        if self.fail_with:
            raise RuntimeError(self.fail_with)
        return [0.0, 0.1, -0.1] * 100, 24000


def engine_on(kokoro, device):
    e = kserv.Engine.__new__(kserv.Engine)
    import threading
    e.lock = threading.Lock()
    e.device = device
    e.kokoro = kokoro
    e.sample_rate = 24000
    e.renders = 0
    e.audio_seconds = 0.0
    e.compute_seconds = 0.0
    e.gpu_lost = 0.0
    return e


@unittest.skipIf(np is None, "numpy is not installed")
class KokoroGpuLoss(unittest.TestCase):
    def test_cublas_failure_moves_to_the_processor_and_still_returns_audio(self):
        e = engine_on(FakeKokoro("CUBLAS failure 1: CUBLAS_STATUS_NOT_INITIALIZED"), "cuda")
        cpu = FakeKokoro()

        def to_cpu():
            e.kokoro = cpu
            e.device = "cpu"
        e._load_cpu = to_cpu
        pcm, sr = e.pcm("Hello there.", "am_michael")
        self.assertEqual(e.device, "cpu")
        self.assertTrue(e.gpu_lost)
        self.assertEqual(cpu.calls, 1)
        self.assertEqual(sr, 24000)
        self.assertGreater(len(pcm), 0)

    def test_other_errors_are_not_mistaken_for_a_gpu_loss(self):
        e = engine_on(FakeKokoro("voice not found"), "cuda")
        e._load_cpu = lambda: self.fail("should not reload")
        with self.assertRaises(RuntimeError):
            e.pcm("Hello.", "am_michael")
        self.assertFalse(e.gpu_lost)


class FixedAddress(unittest.TestCase):
    def test_prefix_is_dropped(self):
        self.assertEqual(kserv.strip_prefix("/byob-kokoro/tts"), "/tts")
        self.assertEqual(kserv.strip_prefix("/byob-kokoro/health"), "/health")
        self.assertEqual(kserv.strip_prefix("/byob-kokoro"), "/")
        self.assertEqual(kserv.strip_prefix("/tts"), "/tts")
        self.assertEqual(kserv.strip_prefix("/byob-kokoroX"), "/byob-kokoroX")


class SupervisorHeal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = mock.patch.object(ks, "HOME", self.tmp)
        self.home.start()
        self.sup = ks.Supervisor(os.path.join(self.tmp, "data"), want_tunnel=False)
        self.killed = []
        self.sup._kill_tree = lambda pid: self.killed.append(str(pid)) or True
        self.sup._pid_on_port = lambda port: "4242"

    def tearDown(self):
        self.home.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_kokoro_restarted_once_after_gpu_loss(self):
        self.sup.server_health = lambda timeout=4: {"pid": 777, "gpu_lost": True}
        self.sup.heal()
        self.sup.heal()  # within HEAL_EVERY: no second restart
        self.assertEqual(self.killed, ["777"])

    def test_studio_restarted_after_three_recent_failures(self):
        import time
        self.sup.server_health = lambda timeout=4: {"pid": 1, "studio_fails": 3,
                                                    "studio_last_fail": time.time(),
                                                    "studio_last_error": "HTTPError 503"}
        self.sup.heal()
        self.assertEqual(self.killed, ["4242"])

    def test_healthy_voices_are_left_alone(self):
        self.sup.server_health = lambda timeout=4: {"pid": 1, "gpu_lost": False, "studio_fails": 1,
                                                    "studio_last_fail": 0}
        self.sup.heal()
        self.assertEqual(self.killed, [])


class StudioRests(unittest.TestCase):
    def setUp(self):
        kserv.VS_STATE.update(fails=0, cool_until=0.0)

    def test_failure_makes_studio_rest_and_answer_at_once(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(TimeoutError):
                kserv.vs_pcm("Hello.", "vs_default")
        self.assertGreater(kserv.VS_STATE["cool_until"], 0)
        with mock.patch("urllib.request.urlopen") as never:
            with self.assertRaises(kserv.StudioResting):
                kserv.vs_pcm("Hello.", "vs_default")
            never.assert_not_called()

    def _slow_ok(self, seconds):
        import io, wave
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

    def test_slow_first_line_after_start_does_not_rest_studio(self):
        kserv.VS_STATE.update(warm=False, cool_until=0.0)
        clock, resp = self._slow_ok(25)
        with mock.patch.object(kserv.time, "time", side_effect=lambda: clock[0]), \
                mock.patch("urllib.request.urlopen", return_value=resp), \
                mock.patch.object(kserv, "vs_profile", return_value=""):
            kserv.vs_pcm("Hello.", "vs_default")
        self.assertEqual(kserv.VS_STATE["cool_until"], 0.0)
        self.assertTrue(kserv.VS_STATE["warm"])

    def test_slow_line_once_warm_still_rests_studio(self):
        kserv.VS_STATE.update(warm=True, cool_until=0.0)
        clock, resp = self._slow_ok(25)
        with mock.patch.object(kserv.time, "time", side_effect=lambda: clock[0]), \
                mock.patch("urllib.request.urlopen", return_value=resp), \
                mock.patch.object(kserv, "vs_profile", return_value=""):
            kserv.vs_pcm("Hello.", "vs_default")
        self.assertGreater(kserv.VS_STATE["cool_until"], clock[0])

    def test_kokoro_defaults_to_the_processor(self):
        src = open(os.path.join(ROOT, "tools", "kokoro_server.py"), encoding="utf-8").read()
        self.assertIn('use_gpu = (args.gpu or os.environ.get("BYOB_KOKORO_GPU") == "1") and not args.cpu', src)


class StudioWaits(unittest.TestCase):
    def test_app_waits_longer_for_studio(self):
        js = open(os.path.join(ROOT, "public", "js", "tts.js"), encoding="utf-8").read()
        m = re.search(r"STUDIO_RELAY_TIMEOUT_MS:\s*(\d+)", js)
        self.assertTrue(m and int(m.group(1)) >= 40000)
        self.assertIn("startsWith('vs_') ? this.STUDIO_RELAY_TIMEOUT_MS", js)

    def test_server_waits_longer_for_studio(self):
        src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
        # Studio still waits longer than Kokoro (20 s), but its first ask leaves the stand-in room
        self.assertIn('timeout=STUDIO_FIRST_ASK_SECONDS if studio else 20', src)
        m = re.search(r"STUDIO_FIRST_ASK_SECONDS = (\d+)", src)
        self.assertTrue(m and 30 <= int(m.group(1)) < 46)
        self.assertIn('studio = kvoice.startswith("vs_")', src)


if __name__ == "__main__":
    unittest.main()
