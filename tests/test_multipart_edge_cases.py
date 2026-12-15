import io
import unittest

from multipart_compat import parse_multipart


def _build(boundary, disposition, body=b"DATA"):
    return (b"--" + boundary + b"\r\nContent-Disposition: " + disposition +
            b"\r\n\r\n" + body + b"\r\n--" + boundary + b"--\r\n")


def _parse(payload, content_type):
    return parse_multipart(io.BytesIO(payload), content_type, len(payload))


class MultipartEdgeCases(unittest.TestCase):
    def test_uppercase_parameter_names(self):
        p = _build(b"xyz", b'form-data; NAME="file"; FILENAME="a.epub"')
        form = _parse(p, "multipart/form-data; boundary=xyz")
        self.assertIn("file", form)
        self.assertEqual(form["file"].filename, "a.epub")
        self.assertEqual(form["file"].file.read(), b"DATA")

    def test_mixed_case_parameter_names(self):
        p = _build(b"xyz", b'Form-Data; Name="file"; FileName="b.epub"')
        form = _parse(p, "multipart/form-data; boundary=xyz")
        self.assertEqual(form["file"].filename, "b.epub")

    def test_rfc5987_filename_star(self):
        p = _build(b"xyz", b"form-data; name=\"file\"; filename*=UTF-8''%E2%80%A6.epub")
        form = _parse(p, "multipart/form-data; boundary=xyz")
        self.assertEqual(form["file"].filename, "\u2026.epub")

    def test_filename_star_preferred_over_plain(self):
        p = _build(b"xyz", b"form-data; name=\"file\"; filename=\"fallback.epub\"; "
                           b"filename*=UTF-8''caf%C3%A9.epub")
        form = _parse(p, "multipart/form-data; boundary=xyz")
        self.assertEqual(form["file"].filename, "caf\u00e9.epub")

    def test_filename_star_before_plain(self):
        p = _build(b"xyz", b"form-data; name=\"file\"; filename*=UTF-8''caf%C3%A9.epub; "
                           b"filename=\"fallback.epub\"")
        form = _parse(p, "multipart/form-data; boundary=xyz")
        self.assertEqual(form["file"].filename, "caf\u00e9.epub")

    def test_quoted_boundary_with_odd_characters(self):
        b = b"----=_Part_1:abc"
        p = _build(b, b'form-data; name="file"; filename="c.epub"')
        form = _parse(p, 'multipart/form-data; boundary="----=_Part_1:abc"')
        self.assertEqual(form["file"].filename, "c.epub")
        self.assertEqual(form["file"].file.read(), b"DATA")

    def test_unquoted_boundary_with_odd_characters_and_trailing_param(self):
        b = b"----=_Part_1.2+3"
        p = _build(b, b'form-data; name="file"; filename="d.epub"')
        form = _parse(p, "multipart/form-data; boundary=----=_Part_1.2+3; charset=utf-8")
        self.assertEqual(form["file"].filename, "d.epub")

    def test_boundary_with_non_ascii_character(self):
        b = "bnd\u00e9".encode("utf-8")
        p = _build(b, b'form-data; name="file"; filename="e.epub"')
        form = _parse(p, "multipart/form-data; boundary=" + b.decode("latin-1"))  # http.server decodes headers as latin-1
        self.assertEqual(form["file"].filename, "e.epub")


    def test_malformed_filename_star_falls_back_to_the_plain_filename(self):
        for bad in ("UTF-8abc.epub",            # no quotes part
                    "nosuchcharset''%41.epub",  # unknown charset (needs a % escape: unquote never opens the codec otherwise)
                    "UTF-8''%FF%FE.epub"):      # bad percent bytes for the charset
            with self.subTest(bad=bad):
                p = _build(b"xyz", ('form-data; name="file"; filename="plain.epub"; filename*=' + bad).encode("latin-1"))
                form = _parse(p, "multipart/form-data; boundary=xyz")
                self.assertEqual(form["file"].filename, "plain.epub")
                self.assertEqual(form["file"].file.read(), b"DATA")


class UnknownCharsetTests(unittest.TestCase):
    def test_unknown_charset_without_escapes_falls_back_to_plain_filename(self):
        import multipart_compat
        self.assertIsNone(multipart_compat._decode_rfc5987("nosuchcharset''a.epub"))
        self.assertEqual(multipart_compat._decode_rfc5987("UTF-8''plain.epub"), "plain.epub")


if __name__ == "__main__":
    unittest.main()
