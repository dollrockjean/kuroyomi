"""looks_like_chapter_title is run on every PDF line, so ordinary prose must not pass it (2026-12-11 audit:
"Child of the forest was", "5-year-old boy", "Extra cheese was added" all counted as chapter starts)."""
import unittest

import chaptering

REAL = ["Chapter 12", "Ch. 12: Title", "Chapter XII", "Chapter XII The Return", "Chapter iv", "chapter xii: the end",
        "12. Title", "1: Awakening", "12:Title", "Prologue", "Side Story 3", "Chapter 1 - The Start", "Ch12",
        "Episode 4", "Part II: Return", "Vol. 2 Chapter 3", "Extra: Beach Episode", "Bonus Chapter", "Extra",
        "Bonus 2", "CHAPTER 7", "Ch.IV"]
PROSE = ["Child of the forest was", "Chill wind blew across", "5-year-old boy glared at him", "3.5 kg of rice were",
         "Extra cheese was added", "Book Did not", "Book mid-way", "Act like you mean it", "Partial truth",
         "Page 4", "42"]


class ChapterTitleTests(unittest.TestCase):
    def test_real_headings_are_found(self):
        self.assertEqual([t for t in REAL if not chaptering.looks_like_chapter_title(t)], [])

    def test_prose_lines_are_not_headings(self):
        self.assertEqual([t for t in PROSE if chaptering.looks_like_chapter_title(t)], [])


if __name__ == "__main__":
    unittest.main()
