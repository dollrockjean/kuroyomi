"""A phone that hangs up mid-answer must not leave a traceback in the log."""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402
from test_kokoro_engine import handler_for  # noqa: E402

GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class ClientGoneQuiet(unittest.TestCase):
    def test_api_route_hangup_prints_no_traceback_and_writes_no_500(self):
        for exc in GONE:
            with self.subTest(exc=exc.__name__):
                h = handler_for("/api/tts/engines?user_id=nobody")
                with mock.patch.object(server.NovelReaderHandler, "handle_api_get",
                                       side_effect=exc("gone")), \
                        mock.patch.object(server.traceback, "print_exc") as tb, \
                        contextlib.redirect_stdout(io.StringIO()):
                    h.do_GET()
                tb.assert_not_called()
                self.assertIsNone(h.sent_status)

    def test_other_errors_still_get_a_traceback_and_a_500(self):
        h = handler_for("/api/tts/engines?user_id=nobody")
        with mock.patch.object(server.NovelReaderHandler, "handle_api_get",
                               side_effect=ValueError("real bug")), \
                mock.patch.object(server.traceback, "print_exc") as tb:
            h.do_GET()
        tb.assert_called_once()
        self.assertEqual(h.sent_status, 500)

    def test_hangup_outside_the_route_is_swallowed_by_handle_one_request(self):
        for exc in GONE:
            with self.subTest(exc=exc.__name__):
                h = handler_for("/health")
                h.protocol_version = "HTTP/1.1"
                h.rfile = io.BytesIO(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
                h.client_address = ("127.0.0.1", 1)
                with mock.patch.object(server.NovelReaderHandler, "do_GET", side_effect=exc("gone")), \
                        contextlib.redirect_stdout(io.StringIO()):
                    h.handle_one_request()  # must not raise
                self.assertTrue(h.close_connection)

    def test_handle_one_request_does_not_hide_other_errors(self):
        h = handler_for("/health")
        h.rfile = io.BytesIO(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
        h.client_address = ("127.0.0.1", 1)
        with mock.patch.object(server.NovelReaderHandler, "do_GET", side_effect=ValueError("real bug")):
            with self.assertRaises(ValueError):
                h.handle_one_request()

    def test_server_handle_error_is_quiet_for_hangups_only(self):
        srv = server.ThreadedHTTPServer.__new__(server.ThreadedHTTPServer)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                raise BrokenPipeError("gone")
            except BrokenPipeError:
                srv.handle_error(object(), ("1.2.3.4", 5))
        self.assertNotIn("Traceback", err.getvalue())

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise ValueError("real bug")
            except ValueError:
                srv.handle_error(object(), ("1.2.3.4", 5))
        self.assertIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
