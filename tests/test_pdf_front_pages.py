import io
import re
import unittest

from pypdf import PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject,
                           NameObject)

import pdf_parser


def _make_pdf(page_texts, bookmarks):
    """page_texts: one list of text lines per page ([] = blank page).
    bookmarks: list of (title, page_index)."""
    w = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = w._add_object(font)
    for lines in page_texts:
        page = w.add_blank_page(width=400, height=600)
        if not lines:
            continue
        ops = ["BT", "/F1 12 Tf", "14 TL", "30 560 Td"]
        for ln in lines:
            esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append("(%s) Tj T*" % esc)
        ops.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1"))
        page[NameObject("/Contents")] = w._add_object(stream)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})})
    for title, idx in bookmarks:
        w.add_outline_item(title, idx)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _plain(ch):
    return re.sub(r"<[^>]+>", " ", ch["content_html"])


BODY = "The rain kept falling over the quiet harbour town."


class PdfFrontPagesTests(unittest.TestCase):
    def test_pages_before_first_bookmark_are_kept(self):
        pages = [
            ["The Lantern Keeper", "A novel by Someone"],
            ["Prologue", "Long ago a light went out. " + BODY],
            ["Chapter 1", "First chapter text. " + BODY],
            ["Chapter 2", "Second chapter text. " + BODY],
        ]
        raw = _make_pdf(pages, [("Chapter 1", 2), ("Chapter 2", 3)])
        chapters = pdf_parser.parse_single_pdf(raw, "book.pdf")["chapters"]
        self.assertGreaterEqual(len(chapters), 3)
        first = _plain(chapters[0])
        self.assertIn("The Lantern Keeper", first)
        self.assertIn("Long ago a light went out", first)
        all_text = " ".join(_plain(c) for c in chapters)
        self.assertIn("First chapter text", all_text)
        self.assertIn("Second chapter text", all_text)
        idxs = [c["chapter_index"] for c in chapters]
        self.assertEqual(idxs, sorted(set(idxs)))

    def test_bookmark_on_page_one_is_unchanged(self):
        pages = [
            ["Chapter 1", "First chapter text. " + BODY],
            ["Chapter 2", "Second chapter text. " + BODY],
        ]
        raw = _make_pdf(pages, [("Chapter 1", 0), ("Chapter 2", 1)])
        chapters = pdf_parser.parse_single_pdf(raw, "book.pdf")["chapters"]
        self.assertEqual([c["title"] for c in chapters], ["Chapter 1", "Chapter 2"])
        self.assertEqual([c["chapter_index"] for c in chapters], [1, 2])

    def test_blank_pages_before_first_bookmark_make_no_chapter(self):
        pages = [
            [],
            [],
            ["Chapter 1", "First chapter text. " + BODY],
            ["Chapter 2", "Second chapter text. " + BODY],
        ]
        raw = _make_pdf(pages, [("Chapter 1", 2), ("Chapter 2", 3)])
        chapters = pdf_parser.parse_single_pdf(raw, "book.pdf")["chapters"]
        self.assertEqual([c["title"] for c in chapters], ["Chapter 1", "Chapter 2"])
        self.assertEqual([c["chapter_index"] for c in chapters], [1, 2])
        for c in chapters:
            self.assertGreater(c["word_count"], 0)


if __name__ == "__main__":
    unittest.main()
