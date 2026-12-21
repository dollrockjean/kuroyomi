"""Numbers, abbreviations and symbols written the way a person says them, for the PC voices.

Kokoro's espeak reads plain numbers well ("1,000", "3.5", "21st") but trips on the rest. Measured
2026-12-09 by printing what espeak made of each string:
  "$5"          -> "dollar five" (backwards)       "Henry VIII"  -> "Henry roman eight"
  "1847"        -> "one thousand eight hundred forty-seven" (a year is "eighteen forty-seven")
  "1990s"       -> "nineteen ninety z"             "440 Hz"      -> "four forty H Z"
  "Dr. Alder"   -> "doctor. Alder" (the full stop is a hard stop in the middle of a sentence)
  "6:45 a.m."   -> "six: forty-five a. m."         "No. 5"       -> "no. five"
So these are rewritten into plain words before the voice sees them. Edge does its own reading and
never goes through here. Every rule is plain text in, plain text out: tests/test_textexpand.py.
"""
import re

MONTHS = ("january|february|march|april|may|june|july|august|september|october|november|december|"
          "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec")

# Abbreviations that are always the same word. The full stop goes with them: "Dr." is read as one
# word, and a stop left behind is read as the end of a sentence.
_ABBREV = [
    (r"Mr\.", "Mister"), (r"Mrs\.", "Missus"), (r"Ms\.", "Miz"), (r"Dr\.", "Doctor"),
    (r"Prof\.", "Professor"), (r"Capt\.", "Captain"), (r"Col\.", "Colonel"), (r"Gen\.", "General"),
    (r"Lt\.", "Lieutenant"), (r"Sgt\.", "Sergeant"), (r"Cpl\.", "Corporal"), (r"Rev\.", "Reverend"),
    (r"Hon\.", "Honorable"), (r"Gov\.", "Governor"), (r"Sen\.", "Senator"), (r"Rep\.", "Representative"),
    (r"Mt\.", "Mount"), (r"Jr\.", "Junior"), (r"Sr\.", "Senior"), (r"Msgr\.", "Monsignor"),
    (r"vs\.", "versus"), (r"Vs\.", "Versus"), (r"etc\.", "et cetera"), (r"i\.e\.", "that is"), (r"e\.g\.", "for example"),
    (r"cf\.", "compare"), (r"approx\.", "approximately"), (r"Inc\.", "Incorporated"),
    (r"Ltd\.", "Limited"), (r"Co\.", "Company"),
]
_ABBREV_RE = [(re.compile(r"(?<![\w.])" + a + r"(?=\s|$|[,;:)\"'”’])"), b) for a, b in _ABBREV]
# etc. at the end of a sentence keeps its stop ("and so on, etc." is a real end).
_ETC_END = re.compile(r"\bet cetera(?=\s+[A-Z])")

_SAINT = re.compile(r"(?<![\w.])St\.(?=\s+[A-Z])")          # St. Mary's   -> Saint Mary's
_STREET = re.compile(r"(?<=[a-z])\s+St\.")                  # Elm St.      -> Elm Street
_NUMBER_SIGN = re.compile(r"(?<![\w.])No\.\s*(?=\d)")        # No. 5        -> Number 5
_NUMBER_SIGN_PL = re.compile(r"(?<![\w.])Nos\.\s*(?=\d)")


def _money(m):
    sym, num, scale = m.group(1), m.group(2), (m.group(3) or "").lower()
    names = {"$": ("dollar", "dollars"), "\u00a3": ("pound", "pounds"), "\u20ac": ("euro", "euros"),
             "\u00a5": ("yen", "yen")}[sym]
    cents = re.fullmatch(r"(\d[\d,]*)\.(\d{2})", num)
    if cents and not scale:                       # $2.50 -> 2 dollars 50 (espeak says "two point five zero")
        whole, frac = cents.group(1), cents.group(2)
        unit = names[0] if whole == "1" else names[1]
        return "%s %s%s" % (whole, unit, "" if frac == "00" else " and %d %s" % (int(frac), "cent" if int(frac) == 1 else "cents"))
    unit = names[0] if (num == "1" and not scale) else names[1]
    return "%s %s%s" % (num, scale + " " if scale else "", unit)


_MONEY = re.compile(r"([$£€¥])\s?(\d[\d,]*(?:\.\d+)?)(?:\s*(million|billion|trillion|thousand|hundred))?\b",
                    re.I)

# 6:45 / 6:05 a.m. / 12:00 pm
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?!\d)(?:\s*([ap])\.?m\b\.?)?", re.I)


def _time(m):
    hour, minute, ap = m.group(1), int(m.group(2)), m.group(3)
    if minute > 59 or int(hour) > 24:
        return m.group(0)
    if minute == 0:
        words = hour + (" o'clock" if not ap else "")
    elif minute < 10:
        words = "%s oh %d" % (hour, minute)
    else:
        words = "%s %d" % (hour, minute)
    if ap:
        words += " " + ("A M" if ap.lower() == "a" else "pee em")
    return words


_UNITS = [(r"Hz", "hertz"), (r"kHz", "kilohertz"), (r"MHz", "megahertz"), (r"GHz", "gigahertz"),
          (r"km", "kilometers"), (r"cm", "centimeters"), (r"mm", "millimeters"), (r"kg", "kilograms"),
          (r"mg", "milligrams"), (r"lbs?", "pounds"), (r"oz", "ounces"), (r"ft", "feet"),
          (r"mph", "miles per hour"), (r"km/h", "kilometers per hour"), (r"ml", "milliliters"),
          (r"MB", "megabytes"), (r"GB", "gigabytes"), (r"KB", "kilobytes")]
_UNIT_RE = [(re.compile(r"(?<=\d)\s?" + a + r"\b"), " " + b) for a, b in _UNITS]

_TENS = {"00": "hundreds", "10": "tens", "20": "twenties", "30": "thirties", "40": "forties",
         "50": "fifties", "60": "sixties", "70": "seventies", "80": "eighties", "90": "nineties"}
_TEEN = {"10": "ten", "11": "eleven", "12": "twelve", "13": "thirteen", "14": "fourteen",
         "15": "fifteen", "16": "sixteen", "17": "seventeen", "18": "eighteen", "19": "nineteen",
         "20": "twenty"}
_DECADE = re.compile(r"(?<![\w,.])(1[0-9]|20)(\d)0s\b")
_APOS_DECADE = re.compile(r"(?<![\w])['’](\d)0s\b")
_DECADE_NAME = {"2": "twenties", "3": "thirties", "4": "forties", "5": "fifties", "6": "sixties",
                "7": "seventies", "8": "eighties", "9": "nineties", "0": "hundreds", "1": "tens"}

# A year is only a year after a month or a word that introduces one ("in 1847", "since 1920").
_YEAR_AFTER = re.compile(
    r"\b((?:" + MONTHS + r")\.?(?:\s+\d{1,2}(?:st|nd|rd|th)?,?)?|in|of|since|until|till|by|from|during|"
    r"year|circa|before|after|around|c\.|AD|BC|early|late|mid|through|to)\s+(\d{4})(?!\d|,\d|\.\d|%|\s*(?:gold|men|"
    r"soldiers|coins|years|people|pieces|miles|feet|dollars))", re.I)


def _year_words(y):
    """'1847' -> '18 47', '1905' -> '19 oh 5', '1900' -> '19 hundred', '2024' -> '20 24'. 2000-2009
    and 1000-1099 are read as plain numbers ("two thousand five") and left alone."""
    n = int(y)
    if 1100 <= n <= 1999 or 2010 <= n <= 2099:
        hi, lo = y[:2], y[2:]
        if lo == "00":
            return hi + " hundred"
        if lo[0] == "0":
            return "%s oh %s" % (hi, lo[1])
        return "%s %s" % (hi, lo)
    return y


def _year(m):
    return "%s %s" % (m.group(1), _year_words(m.group(2)))


def _decade(m):
    century, d = m.group(1), m.group(2)
    return "%s %s" % (_TEEN.get(century, century), _DECADE_NAME[d])


# Roman numerals: only where a number is clearly meant.
_ROMAN = r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
_ROMAN_RE = re.compile(r"^" + _ROMAN + r"$")
_RULERS = ("Louis|Henry|Charles|George|Edward|Richard|William|Elizabeth|James|John|Philip|Frederick|"
           "Napoleon|Alexander|Peter|Leo|Pius|Benedict|Gregory|Innocent|Clement|Ivan|Nicholas|Catherine|"
           "Victoria|Mary|Anne|Stephen|Harold|Canute|Alfonso|Ferdinand|Charlemagne|Darius|Xerxes|"
           "Ramesses|Ramses|Rameses|Ptolemy|Constantine|Justinian|Basil|Michael|Paul|Francis|Sigismund|"
           "Wilhelm|Otto|Henri|Louie|Kael|Theodoric|Aldric|Maximilian|Rudolf|Albert|Arthur|Robert|David")
_RULER_RE = re.compile(r"\b(" + _RULERS + r")\s+(?:the\s+)?([IVXLCDM]+)\b(?![\w'])")
_CARDINAL_RE = re.compile(
    r"\b(Chapter|Part|Volume|Vol\.|Book|Act|Scene|Section|Phase|Stage|Level|War|Season|Episode|Class|Tier|"
    r"Type|Grade|Article|Appendix|Act|Rank|Round|Wave)\s+([IVXLCDM]+)\b(?![\w'])")


def roman_to_int(s):
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total, prev = 0, 0
    for ch in reversed(s):
        v = vals[ch]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total


def ordinal(n):
    if 10 <= n % 100 <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "%d%s" % (n, suf)


def _ruler(m):
    num = m.group(2)
    if not _ROMAN_RE.match(num):
        return m.group(0)
    return "%s the %s" % (m.group(1), ordinal(roman_to_int(num)))


def _cardinal(m):
    num = m.group(2)
    if not _ROMAN_RE.match(num) or (len(num) == 1 and num in "CDMLX" and m.group(1) not in ("Chapter", "Part", "Volume", "Book", "Act", "War")):
        return m.group(0)
    return "%s %d" % (m.group(1), roman_to_int(num))


# Sounds people write that espeak spells out letter by letter ("pfft" = "P F F T"), and stretched
# words ("nooooo"): a run of four or more of one letter is cut to two.
_SOUNDS = [(r"p+f+t+|pff+|psh+", "pah"), (r"sh{2,}", "shush"), (r"tch", "tisk"), (r"hmph", "humph"),
           (r"gr{2,}", "gruh"), (r"br{2,}", "burr"), (r"hnn+", "hun"), (r"ew{2,}", "ew")]
_SOUNDS_RE = re.compile(r"(?<![A-Za-z'\-])(" + "|".join("(?:%s)" % a for a, _ in _SOUNDS) + r")(?![A-Za-z'])", re.I)
_STRETCHED = re.compile(r"(?<![A-Za-z])([A-Za-z]*?)([A-Za-z])\2{3,}([A-Za-z]*)(?![A-Za-z])")


def _sound(m):
    word = m.group(1)
    for pat, repl in _SOUNDS:
        if re.fullmatch(pat, word, re.I):
            if word.isupper() and len(word) > 1:
                return repl.upper()
            return repl[0].upper() + repl[1:] if word[0].isupper() else repl
    return word


def _squeeze(m):
    return m.group(1) + m.group(2) * 2 + m.group(3)


# Only between two real words (3+ letters each): a stutter ("W-what", "I-I", "Wh-what") and short
# forms ("e-mail", "T-shirt", "x-ray") keep their hyphen so they are still read as one.
_HYPHEN = re.compile(r"(?<=[A-Za-z]{3})-(?=[A-Za-z]{3})")
_SPACED_RANGE = re.compile(r"(?<=\d)\s?[–-]\s?(?=\d)")   # 5-10 -> 5 to 10


# ---- digits as words (so every PC voice reads a number the same way) ----------------------------
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS_W = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
        "nine": "ninth", "twelve": "twelfth"}


def words(n):
    """Cardinal words for 0 <= n < 10**12: 1847 -> one thousand eight hundred forty-seven."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS_W[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])
    if n < 1000:
        return _ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + words(n % 100))
    for size, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= size:
            return words(n // size) + " " + name + ("" if n % size == 0 else " " + words(n % size))
    return str(n)


def ordinal_words(n):
    """8 -> eighth, 21 -> twenty-first, 40 -> fortieth."""
    w = words(n)
    head, sep, last = w.rpartition("-") if "-" in w.rsplit(" ", 1)[-1] else w.rpartition(" ")
    if last in _ORD:
        last = _ORD[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return head + sep + last


_ORDINAL_NUM = re.compile(r"\b(\d+)(?:st|nd|rd|th)\b", re.I)
_DECIMAL = re.compile(r"(?<![\w.])(\d+)\.(\d+)\b")
_PLAIN_NUM = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?![\d,])|(?<![\w.,])\d+(?![\w]|[.,]\d)")


# Numbers of 13 digits or more are left as digits. The length is checked before int(): Python 3.11+
# refuses int() on a run of more than 4300 digits, which failed the whole paragraph, and a long
# decimal's whole part used to be spelled into a wall of "billion".
def _small(digits):
    return len(digits) <= 12


def _plain_number(m):
    digits = m.group(0).replace(",", "")
    return words(int(digits)) if _small(digits) else m.group(0)


def spell_numbers(t):
    t = _ORDINAL_NUM.sub(lambda m: ordinal_words(int(m.group(1))) if _small(m.group(1)) else m.group(0), t)
    t = _DECIMAL.sub(lambda m: (words(int(m.group(1))) + " point " + " ".join(_ONES[int(c)] for c in m.group(2)))
                     if _small(m.group(1)) else m.group(0), t)
    return _PLAIN_NUM.sub(_plain_number, t)


# "3 p.m." / "9am" after a number. The full stop stays when the sentence ends there.
_AMPM = re.compile(r"(?<=\d)\s?([ap])\.?m\b(\.?)", re.I)


def _ampm(m):
    word = " " + ("A M" if m.group(1).lower() == "a" else "pee em")
    ends = re.match(r"\s*$|\s+[A-Z]", m.string[m.end():]) is not None
    return word + ("." if (m.group(2) or ends) and ends else "")


# Fantasy names with an inner apostrophe ("Vyr'neth"): Kokoro garbles the stop. Contractions stay.
_NAME_APOS = re.compile(r"\b([A-Z][a-z]+)['\u2019]([a-z]+)\b")
_CONTRACTION_TAIL = re.compile(r"^(s|t|d|m|ll|re|ve)$", re.I)


def _name_apostrophe(m):
    return m.group(0) if _CONTRACTION_TAIL.match(m.group(2)) else m.group(1) + m.group(2)


def expand(text, mode="kokoro"):
    """The text with numbers, abbreviations and symbols spelled the way they are said.
    mode "kokoro" also splits hyphenated words (espeak runs them together); Studio keeps hyphens."""
    if not text:
        return text
    t = text
    t = _SAINT.sub("Saint", t)
    t = _STREET.sub(" Street", t)
    t = _NUMBER_SIGN.sub("Number ", t)
    t = _NUMBER_SIGN_PL.sub("Numbers ", t)
    for rx, repl in _ABBREV_RE:
        t = rx.sub(repl, t)
    t = _ETC_END.sub(lambda m: m.group(0) + ".", t)
    t = _MONEY.sub(_money, t)
    t = _TIME.sub(_time, t)
    t = _AMPM.sub(_ampm, t)
    for rx, repl in _UNIT_RE:
        t = rx.sub(repl, t)
    t = _DECADE.sub(_decade, t)
    t = _APOS_DECADE.sub(lambda m: _DECADE_NAME[m.group(1)], t)
    t = _YEAR_AFTER.sub(_year, t)
    t = _RULER_RE.sub(_ruler, t)
    t = _CARDINAL_RE.sub(_cardinal, t)
    t = _SPACED_RANGE.sub(" to ", t)
    t = _NAME_APOS.sub(_name_apostrophe, t)
    t = spell_numbers(t)
    if mode != "studio":
        t = _HYPHEN.sub(" ", t)
        t = _SOUNDS_RE.sub(_sound, t)
        t = _STRETCHED.sub(_squeeze, t)
    return re.sub(r"[ \t]{2,}", " ", t)
