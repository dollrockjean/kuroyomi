"""Studio's engine held about 7 GB for days while nobody listened with it. It now opens when a Studio line is
asked for (Kokoro reads meanwhile) and closes after a quiet while. A small stand-in plays the engine."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import HTTPServer
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.dirname(__file__))
import kokoro_server as ks
import kokoro_supervisor as sup
from test_voicestudio_voice import FakeVS


class OpensWhenAsked(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.srv = HTTPServer(("127.0.0.1", 0), FakeVS)      # holds the port; answers once served
        self.port = self.srv.server_port
        self.srv.server_close()                              # the engine is closed to begin with
        self.srv = None
        self.patches = [
            mock.patch.object(ks, "VS_URL", "http://127.0.0.1:%d" % self.port),
            mock.patch.object(ks, "VS_WANTED_FILE", os.path.join(self.dir, "studio-wanted")),
            mock.patch.object(ks, "VS_WARM_WAIT", 0.05),
            mock.patch.object(ks, "vs_profile", return_value=""),
            mock.patch.dict(os.environ, {"OMNIVOICE_API_KEY": "test-key"}),
        ]
        for p in self.patches:
            p.start()
        ks.VS_STATE.update(fails=0, cool_until=0.0, warm=False)

    def tearDown(self):
        if not self.srv:
            self.open_engine()                               # lets a waiting warm-up finish
        self.wait_warm()
        self.srv.shutdown()
        self.srv.server_close()
        for p in self.patches:
            p.stop()
        ks.VS_STATE.update(fails=0, cool_until=0.0, warm=False)

    def open_engine(self):
        self.srv = HTTPServer(("127.0.0.1", self.port), FakeVS)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def wait_warm(self):
        end = time.time() + 20
        while time.time() < end and (ks.VS_WARMING.locked() or not ks.VS_STATE["warm"]):
            time.sleep(0.05)
        return ks.VS_STATE["warm"]

    def test_first_line_goes_to_kokoro_at_once_then_studio_reads(self):
        t0 = time.time()
        with self.assertRaises(ks.StudioResting):
            ks.studio_gate()
        self.assertLess(time.time() - t0, 3)
        self.assertTrue(os.path.exists(ks.VS_WANTED_FILE))
        self.assertEqual(ks.VS_STATE["fails"], 0)            # starting is not failing: no restart, no rest
        self.assertEqual(ks.VS_STATE["cool_until"], 0.0)
        self.open_engine()
        self.assertTrue(self.wait_warm())
        ks.studio_gate()                                     # ready: does not raise

    def test_engine_closed_again_is_noticed_and_asked_for(self):
        ks.VS_STATE["warm"] = True
        with self.assertRaises(ks.StudioResting):
            ks.studio_gate()
        self.assertFalse(ks.VS_STATE["warm"])

    def test_a_prefetched_line_dropped_while_starting_can_be_asked_for_again(self):
        r = ks.Renderer(mock.Mock(sample_rate=24000), ks.Cache(os.path.join(self.dir, "cache")))
        r.queue_prefetch(["The lantern was lit."], "vs_default")
        end = time.time() + 10
        while time.time() < end and (r.pending() or r.prefetch_worker.is_alive()):
            time.sleep(0.02)
        self.assertEqual(len(r.prefetch_seen), 0)


class SupervisorTendsStudio(unittest.TestCase):
    def setUp(self):
        self.s = sup.Supervisor.__new__(sup.Supervisor)
        self.s.dir = tempfile.mkdtemp()
        self.s.vs_proc = None
        self.flag = os.path.join(self.s.dir, "studio-wanted")

    def want(self, age=0):
        open(self.flag, "w").close()
        os.utime(self.flag, (time.time() - age,) * 2)

    def test_not_started_until_asked_for(self):
        with mock.patch.object(self.s, "ensure_voicestudio") as start:
            self.s.tend_studio()
            self.want(age=self.s.STUDIO_IDLE + 60)
            self.s.tend_studio()
            start.assert_not_called()
            self.want()
            self.s.tend_studio()
            start.assert_called_once()

    def test_started_between_rounds(self):
        with mock.patch.object(self.s, "ensure_voicestudio") as start:
            threading.Timer(0.3, self.want).start()
            self.s.rest(1.2, step=0.1)
            start.assert_called()

    def test_closed_after_a_quiet_while_and_only_our_own(self):
        with mock.patch.object(self.s, "_kill_tree") as kill:
            self.s.tend_studio()                             # opened by hand: not ours, left alone
            kill.assert_not_called()
        self.s.vs_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        proc = self.s.vs_proc
        self.want()
        with mock.patch.object(self.s, "ensure_voicestudio"):
            self.s.tend_studio()
        self.assertIsNone(proc.poll())                       # in use: stays open
        self.want(age=self.s.STUDIO_IDLE + 60)
        self.s.tend_studio()
        proc.wait(timeout=20)
        self.assertIsNone(self.s.vs_proc)


if __name__ == "__main__":
    unittest.main()
