"""Dec 25 2026: one thread died of a full memory before it had started, and the PC voice answered nobody for hours."""
import os
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import kokoro_server as ks  # noqa: E402


class Hello(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b'ok')

    def log_message(self, *a):
        pass


def answers_after_a_lost_thread(kind):
    srv = kind(('127.0.0.1', 0), Hello)
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = 'http://127.0.0.1:%d/' % srv.server_address[1]

    def ask():
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return r.read() == b'ok'
        except OSError:
            return False

    assert ask()

    def died(*a):
        raise MemoryError

    # the next request's thread dies before its first line, as it did that day
    with mock.patch.object(threading.Thread, '_bootstrap', died), mock.patch.object(sys, 'unraisablehook', lambda *a: None):
        if kind is ks.VoiceServer:
            with mock.patch.object(kind, 'process_request_thread', died):
                ask()
        else:
            ask()
    return ask()


class OutOfMemory(unittest.TestCase):
    def test_pythons_own_server_goes_silent(self):
        if sys.version_info >= (3, 14):
            self.skipTest('newer Python may have mended this')
        self.assertFalse(answers_after_a_lost_thread(ThreadingHTTPServer))

    def test_the_voice_server_carries_on(self):
        self.assertTrue(answers_after_a_lost_thread(ks.VoiceServer))


if __name__ == '__main__':
    unittest.main()
