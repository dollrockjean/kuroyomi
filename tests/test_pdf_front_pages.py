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


    def test_front_pages_count_once_and_chapters_are_bookmarks_plus_one(self):
        pages = [
            ["The Lantern Keeper", "Zorblax frontmatter sentence. " + BODY],
            ["Chapter 1", "First chapter text. " + BODY],
            ["Chapter 2", "Second chapter text. " + BODY],
            ["Chapter 3", "Third chapter text. " + BODY],
        ]
        raw = _make_pdf(pages, [("Chapter 1", 1), ("Chapter 2", 2), ("Chapter 3", 3)])
        chapters = pdf_parser.parse_single_pdf(raw, "book.pdf")["chapters"]
        self.assertEqual(len(chapters), 4)
        all_text = " ".join(_plain(c) for c in chapters)
        self.assertEqual(all_text.count("Zorblax"), 1, "front text lost or repeated")

    def test_front_page_whose_only_title_like_line_is_over_90_chars_is_called_opening(self):
        long_title = "THE EXTRAORDINARY AND UTTERLY UNLIKELY ADVENTURES OF A LANTERN KEEPER IN A SLEEPY HARBOUR TOWN"
        self.assertGreater(len(long_title), 90)
        pages = [
            [long_title, "Zorblax frontmatter sentence. " + BODY],
            ["Chapter 1", "First chapter text. " + BODY],
            ["Chapter 2", "Second chapter text. " + BODY],
        ]
        raw = _make_pdf(pages, [("Chapter 1", 1), ("Chapter 2", 2)])
        chapters = pdf_parser.parse_single_pdf(raw, "book.pdf")["chapters"]
        self.assertEqual(chapters[0]["title"], "Opening")
        self.assertEqual(len(chapters), 3)
        self.assertEqual(" ".join(_plain(c) for c in chapters).count("Zorblax"), 1)

    def test_first_bookmark_past_the_last_page_is_clamped_without_losing_text(self):
        pages = [
            ["The Lantern Keeper", "Zorblax frontmatter sentence. " + BODY],
            ["Prologue", "Long ago a light went out. " + BODY],
            ["Chapter 1", "First chapter text. " + BODY],
        ]
        raw = _make_pdf(pages, [("Chapter 1", 1), ("Chapter 2", 2)])
        # pypdf cannot write a bookmark to a page that does not exist, so feed the parser the out-of-range pages.
        fake = [{"title": "Chapter 1", "page": 7}, {"title": "Chapter 2", "page": 9}]
        real = pdf_parser.extract_outline_bookmarks
        pdf_parser.extract_outline_bookmarks = lambda reader: [dict(b) for b in fake]
        try:
            chapters = pdf_parser.parse_single_pdf(raw, "book.pdf")["chapters"]
        finally:
            pdf_parser.extract_outline_bookmarks = real
        all_text = " ".join(_plain(c) for c in chapters)
        for needle in ("Zorblax", "Long ago a light went out", "First chapter text"):
            self.assertEqual(all_text.count(needle), 1, needle)


if __name__ == "__main__":
    unittest.main()
