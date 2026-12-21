"""Regression tests for the 2026-12-11 parser audit (pdf_parser, html_sanitizer, epub_parser)."""
import io
import os
import re
import sys
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import epub_parser
import pdf_parser
from html_sanitizer import sanitize_html


def _plain(html_text):
    return re.sub(r"<[^>]+>", " ", html_text).split()


class PdfHeadingTests(unittest.TestCase):
    def test_heading_regex_has_no_control_bytes(self):
        with open(pdf_parser.__file__, "rb") as fh:
            self.assertNotIn(b"\x08", fh.read())

    def test_chapter_line_stays_separate(self):
        paras = pdf_parser.reconstruct_paragraphs("A b\nChapter 4\nwindow.")
        self.assertIn("Chapter 4", paras)


class SanitizerAmpersandTests(unittest.TestCase):
    def test_bare_ampersands_survive(self):
        self.assertEqual(sanitize_html("AT&T and Q&A and R&D"), "AT&amp;T and Q&amp;A and R&amp;D")

    def test_real_entities_pass_through(self):
        text = "&amp; &nbsp; &#8212; &#x2014;"
        self.assertEqual(sanitize_html(text), text)

    def test_idempotent(self):
        for raw in ("AT&T and Q&A and R&D", "&amp; &nbsp; &#8212;", "<p>a & b &copy; c&d</p>", "x &#xZZ; &;"):
            once = sanitize_html(raw)
            self.assertEqual(sanitize_html(once), once, raw)


class SanitizerUnclosedTests(unittest.TestCase):
    def test_unclosed_button_keeps_rest(self):
        out = sanitize_html("<p>a<button>b</p><p>keep</p>")
        self.assertIn("keep", out)

    def test_unclosed_form_keeps_rest(self):
        out = sanitize_html("<p>a</p><form>stuff<p>more text</p>")
        self.assertIn("more text", out)
        self.assertNotIn("<form", out)

    def test_unwrapped_elements_keep_text(self):
        for tag in ("form", "button", "head", "audio", "video", "canvas"):
            out = sanitize_html(f"<p>x</p><{tag}>inside<p>after</p>")
            self.assertIn("inside", out, tag)
            self.assertIn("after", out, tag)

    def test_unclosed_svg_stops_at_enclosing_block_close(self):
        out = sanitize_html("<p>a<svg>b</p><p>keep</p>")
        self.assertIn("keep", out)
        self.assertNotIn("svg", out)
        out = sanitize_html("<div><p>a<math>x</div><p>k</p>")
        self.assertIn("<p>k</p>", out)

    def test_xss_still_removed(self):
        self.assertNotIn("alert", sanitize_html("<p>a</p><script>alert(1)</script><p>b</p>"))
        out = sanitize_html('<svg onload="alert(1)"><circle/></svg><p>ok</p>')
        self.assertNotIn("onload", out)
        self.assertNotIn("<svg", out)
        self.assertIn("ok", out)
        out = sanitize_html('<iframe src="http://evil/x">fallback</iframe><p>ok</p>')
        self.assertNotIn("iframe", out)
        self.assertNotIn("fallback", out)
        out = sanitize_html('<a href="javascript:alert(1)">x</a><a href="  JaVa\tScript:alert(1)">y</a>')
        self.assertNotIn("javascript", out.lower())
        self.assertNotIn("href", out)


class EpubCleanHtmlTests(unittest.TestCase):
    def _clean(self, raw):
        zf = zipfile.ZipFile(io.BytesIO(self._empty_zip()))
        return epub_parser.clean_html_content(raw, zf, "")[0]

    @staticmethod
    def _empty_zip():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x", "x")
        return buf.getvalue()

    def test_pre_is_not_a_paragraph_tag(self):
        out = self._clean("<p>Intro</p><pre>code here</pre><p>End</p>")
        self.assertEqual(_plain(out), ["Intro", "code", "here", "End"])

    def test_lists_tables_and_divs_survive_in_order(self):
        raw = ("<body><p>Intro</p><ul><li>HP 100</li><li>MP 50</li></ul><table><tr><td>STR 5</td><td>DEX 4</td></tr>"
               "</table><div>loose</div><p>End</p></body>")
        out = self._clean(raw)
        self.assertEqual(" ".join(_plain(out)), "Intro HP 100 MP 50 STR 5 DEX 4 loose End")
        self.assertEqual(out.count("<p "), 6)

    def test_no_duplicate_text_from_nested_blocks(self):
        out = self._clean("<body><div><p>One</p><p>Two</p></div><blockquote><p>Three</p></blockquote></body>")
        self.assertEqual(_plain(out), ["One", "Two", "Three"])


class EpubXmlGuardTests(unittest.TestCase):
    BOMB = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>&b;</rootfiles></container>')

    def test_entity_declaration_rejected(self):
        with self.assertRaises(ValueError):
            epub_parser.safe_fromstring(self.BOMB.encode())
        with self.assertRaises(ValueError):
            epub_parser.safe_fromstring(self.BOMB.replace("ENTITY", "entity").encode("utf-16"))

    def test_plain_doctype_allowed(self):
        root = epub_parser.safe_fromstring(b'<?xml version="1.0"?><!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" '
                                           b'"http://www.daisy.org/z3986/2005/ncx-2005-1.dtd"><ncx><a/></ncx>')
        self.assertEqual(root.tag, "ncx")

    def test_malicious_opf_rejected_by_parser(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                       '<rootfiles><rootfile full-path="c.opf"/></rootfiles></container>')
            z.writestr("c.opf", self.BOMB)
        with self.assertRaises(ValueError) as ctx:
            epub_parser.parse_single_epub(buf.getvalue(), "bomb.epub")
        self.assertIn("Invalid EPUB", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
