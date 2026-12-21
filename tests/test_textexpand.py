"""Numbers, abbreviations and symbols are spelled the way they are said before a PC voice sees them
(tools/textexpand.py). Each case was a measured misreading by espeak, 2026-12-09."""
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from tools import pronounce, textexpand  # noqa: E402

CASES = [
    ('He paid $5 for the map.', 'He paid five dollars for the map.'),
    ('It cost $1, then $2.50, then $3 million.', 'It cost one dollar, then two dollars and fifty cents, then three million dollars.'),
    ('£20 and €7', 'twenty pounds and seven euros'),
    ('Henry VIII and Louis XVI', 'Henry the eighth and Louis the sixteenth'),
    ('World War II ended', 'World War two ended'),
    ('Chapter XIV: Part III', 'Chapter fourteen: Part three'),
    ('March 3rd, 1847', 'March third, eighteen forty seven'),
    ('in 1905, since 1900, in 2024.', 'in nineteen oh five, since nineteen hundred, in twenty twenty four.'),
    ("the 1990s and the '90s", 'the nineteen nineties and the nineties'),
    ('at 6:45 a.m. or 6:05 p.m.', 'at six forty five A M or six oh five pee em'),
    ('a 440 Hz hum, 5 km, 20 lbs', 'a four hundred forty hertz hum, five kilometers, twenty pounds'),
    ('Dr. Alder met Mr. Smith and Mrs. Hale', 'Doctor Alder met Mister Smith and Missus Hale'),
    ("at St. Mary's on Elm St. today", "at Saint Mary's on Elm Street today"),
    ('"Vs. the odds," Kael vs. Varyn', '"Versus the odds," Kael versus Varyn'),
    ('vs. the odds, etc., i.e. e.g.', 'versus the odds, et cetera, that is for example'),
    ('No. 5 and Nos. 6', 'Number five and Numbers six'),
    ('a ten-year-old well-known tale, 5-10 men', 'a ten year old well known tale, five to ten men'),
    ('It started at 7:30. At 9:00 sharp.', "It started at seven thirty. At nine o'clock sharp."),
    ('In 2005. Since the 1990s.', 'In two thousand five. Since the nineteen nineties.'),
    ('He spent 1,000 days. It was 3.5 coins. Room 101.', 'He spent one thousand days. It was three point five coins. Room one hundred one.'),
    ('On the 2nd, the 21st and the 4th-floor.', 'On the second, the twenty first and the fourth floor.'),
    ('At 4 p.m. The bell rang. We left at 9 a.m.', 'At four pee em. The bell rang. We left at nine A M.'),
    ("They rode toward Vyr'neth. Don't. O'Brien's cat. I'll go.", "They rode toward Vyrneth. Don't. O'Brien's cat. I'll go."),
    ('I am here, am I? Pm and am are words.', 'I am here, am I? Pm and am are words.'),
    ('It cost $1.50 and 1 cent.', 'It cost one dollar and fifty cents and one cent.'),
    ('St. Clement lived on Baker St. now.', 'Saint Clement lived on Baker Street now.'),
]
UNTOUCHED = ['I like V. He said so.', 'The Rank C Level X.', 'Plain sentence, nothing to change.', 'Chapter and verse.', "Don't. O'Brien's cat. I'll go.", 'He read the letter twice, then folded it.']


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

    def test_a_stutter_and_short_forms_keep_their_hyphen(self):
        self.assertEqual(textexpand.expand("W-what? I-I can't. S-so... e-mail, T-shirt, x-ray, Wh-what."),
                         "W-what? I-I can't. S-so... e-mail, T-shirt, x-ray, Wh-what.")
        self.assertEqual(textexpand.expand("well-known, ten-year-old"), "well known, ten year old")

    def test_words_and_ordinals(self):
        for n, w in ((0, "zero"), (13, "thirteen"), (40, "forty"), (101, "one hundred one"), (1000, "one thousand"),
                     (2500, "two thousand five hundred"), (1000000, "one million")):
            self.assertEqual(textexpand.words(n), w)
        for n, w in ((1, "first"), (2, "second"), (8, "eighth"), (12, "twelfth"), (20, "twentieth"),
                     (21, "twenty-first"), (100, "one hundredth")):
            self.assertEqual(textexpand.ordinal_words(n), w)

    def test_am_and_pm_the_words_are_never_touched(self):
        self.assertEqual(textexpand.expand("I am here. Am I?"), "I am here. Am I?")

    def test_pc_voices_get_the_expansion_but_cmu_exactness_does_not(self):
        self.assertIn("five dollars", pronounce.fix("He paid $5.", mode="kokoro"))
        self.assertIn("five dollars", pronounce.fix("He paid $5.", mode="studio"))
        self.assertIn("$5", pronounce.fix("He paid $5.", mode="cmu"))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class HugeNumbers(unittest.TestCase):
    """A run of digits too long to say is left as digits, never spelled into a wall of words and never
    passed whole to int() (Python 3.11+ raises on more than 4300 digits)."""

    def test_long_runs_stay_digits(self):
        from tools import textexpand as te
        self.assertEqual(te.expand("9" * 20 + ".5 units"), "9" * 20 + ".5 units")
        self.assertEqual(te.expand("1" * 5000), "1" * 5000)
        self.assertEqual(te.expand("1" * 5000 + "th"), "1" * 5000 + "th")
        self.assertIn("point five", te.expand("12.5 units"))

    def test_int_is_never_given_a_huge_run(self):
        from unittest import mock
        from tools import textexpand as te
        real_int = int

        def guarded(x, *a):
            if isinstance(x, str) and len(x) > 4300:
                raise ValueError("Exceeds the limit (4300 digits) for integer string conversion")
            return real_int(x, *a)
        with mock.patch.object(te, "int", guarded, create=True):
            te.expand("pi " + "3" * 5000 + " and " + "7" * 5000 + ".25 and " + "4" * 5000 + "th")

