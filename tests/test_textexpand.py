"""Numbers, abbreviations and symbols are spelled the way they are said before a PC voice sees them
(tools/textexpand.py). Each case was a measured misreading by espeak, 2026-12-09."""
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from tools import pronounce, textexpand  # noqa: E402

CASES = [
    ("He paid $5 for the map.", "He paid 5 dollars for the map."),
    ("It cost $1, then $2.50, then $3 million.", "It cost 1 dollar, then 2 dollars 50, then 3 million dollars."),
    ("£20 and €7", "20 pounds and 7 euros"),
    ("Henry VIII and Louis XVI", "Henry the 8th and Louis the 16th"),
    ("World War II ended", "World War 2 ended"),
    ("Chapter XIV: Part III", "Chapter 14: Part 3"),
    ("March 3rd, 1847", "March 3rd, 18 47"),
    ("in 1905, since 1900, in 2024.", "in 19 oh 5, since 19 hundred, in 20 24."),
    ("the 1990s and the '90s", "the nineteen nineties and the nineties"),
    ("at 6:45 a.m. or 6:05 p.m.", "at 6 45 ay em or 6 oh 5 pee em"),
    ("a 440 Hz hum, 5 km, 20 lbs", "a 440 hertz hum, 5 kilometers, 20 pounds"),
    ("Dr. Alder met Mr. Smith and Mrs. Hale", "Doctor Alder met Mister Smith and Missus Hale"),
    ("at St. Mary's on Elm St. today", "at Saint Mary's on Elm Street today"),
    ("vs. the odds, etc., i.e. e.g.", "versus the odds, et cetera, that is for example"),
    ("No. 5 and Nos. 6", "Number 5 and Numbers 6"),
    ("a ten-year-old well-known tale, 5-10 men", "a ten year old well known tale, 5 to 10 men"),
]
UNTOUCHED = [
    "I like V. He said so.", "The Rank C Level X.", "He had 1,000 sacks and 3.5 tons.",
    "In 1,000 years, 1500 men marched.", "It was the 21st and the 2nd.", "Plain sentence, nothing to change.",
    "He paid in 1999 men", "Chapter and verse.",
]


class TextExpandTests(unittest.TestCase):
    def test_each_misread_is_rewritten(self):
        for raw, want in CASES:
            self.assertEqual(textexpand.expand(raw), want, raw)

    def test_ordinary_text_is_left_alone(self):
        for raw in UNTOUCHED:
            self.assertEqual(textexpand.expand(raw), raw, raw)

    def test_studio_keeps_its_hyphens(self):
        self.assertEqual(textexpand.expand("a well-known tale", "studio"), "a well-known tale")
        self.assertEqual(textexpand.expand("a well-known tale", "kokoro"), "a well known tale")

    def test_expanding_twice_changes_nothing(self):
        for raw, _ in CASES:
            once = textexpand.expand(raw)
            self.assertEqual(textexpand.expand(once), once, raw)

    def test_roman_numerals_convert_correctly(self):
        for roman, n in (("I", 1), ("IV", 4), ("IX", 9), ("XIV", 14), ("XVI", 16), ("XIX", 19),
                         ("XL", 40), ("XC", 90), ("MCMXC", 1990), ("MMXXIV", 2024)):
            self.assertEqual(textexpand.roman_to_int(roman), n, roman)

    def test_ordinal_suffixes(self):
        self.assertEqual([textexpand.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th"])

    def test_pc_voices_get_the_expansion_but_cmu_exactness_does_not(self):
        self.assertIn("5 dollars", pronounce.fix("He paid $5.", mode="kokoro"))
        self.assertIn("5 dollars", pronounce.fix("He paid $5.", mode="studio"))
        self.assertIn("$5", pronounce.fix("He paid $5.", mode="cmu"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
