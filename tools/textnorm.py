"""Numbers and short forms spelled out for the PC voices (Kokoro and Studio).

Edge (cloud) expands "$5", "7:30", "1847", "vs." on its own; the PC voices do not, or do it
differently per voice. Measured 2026-12-09 with a speech recognizer on real renders: am_michael read
"$5" as "one oh five", every Kokoro voice and Studio read "vs." as the letters "V S", and fantasy
names with an inner apostrophe ("Vyr'neth") came out garbled. Spelling them out here gives every PC
voice the same words. Off with BYOB_TEXTNORM=0.
"""
import os
import re

ENABLED = os.environ.get("BYOB_TEXTNORM", "1") != "0"

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
        "nine": "ninth", "twelve": "twelfth"}


def words(n):
    """Cardinal words for 0 <= n < 10**12."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])
    if n < 1000:
        return _ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + words(n % 100))
    for size, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= size:
            return words(n // size) + " " + name + ("" if n % size == 0 else " " + words(n % size))
    return str(n)


def ordinal(n):
    w = words(n)
    head, sep, last = w.rpartition(" ") if "-" not in w.rsplit(" ", 1)[-1] else w.rpartition("-")
    if last in _ORD:
        last = _ORD[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return head + sep + last


def year(n):
    """1847 -> eighteen forty-seven, 1900 -> nineteen hundred, 2005 -> two thousand five, 2024 -> twenty twenty-four."""
    if 2000 <= n <= 2009:
        return words(n)
    hi, lo = divmod(n, 100)
    if lo == 0:
        return words(hi) + " hundred"
    return words(hi) + " " + ("oh " + _ONES[lo] if lo < 10 else words(lo))


def _plural(w):
    return w[:-1] + "ies" if w.endswith("y") else w + "s"


_CONTRACTION_TAIL = re.compile(r"^(s|t|d|m|ll|re|ve)$", re.I)


def _name_apostrophe(m):
    head, tail = m.group(1), m.group(2)
    if _CONTRACTION_TAIL.match(tail):
        return m.group(0)
    return head + tail


def _money(m):
    d = int(m.group(1).replace(",", ""))
    c = int((m.group(2) or "0").ljust(2, "0")[:2])
    out = words(d) + (" dollar" if d == 1 else " dollars")
    if c:
        out += " and " + words(c) + (" cent" if c == 1 else " cents")
    return out


def _time(m):
    h, mi = int(m.group(1)), int(m.group(2))
    if mi == 0:
        return words(h) + " o'clock" if not m.group(3) else words(h)
    return words(h) + " " + ("oh " + _ONES[mi] if mi < 10 else words(mi))


def _plain(m):
    s = m.group(0)
    n = int(s.replace(",", ""))
    if "," not in s and len(s) == 4 and 1100 <= n <= 2099:
        return year(n)
    return words(n) if n < 10 ** 12 else s


def expand(text):
    if not ENABLED or not text:
        return text
    t = text
    t = re.sub(r"\bvs?\.(?=\s)|\bvs\b", "versus", t)
    # "a.m." at a sentence end also ends the sentence: keep that period.
    t = re.sub(r"\b([ap])\.\s?m\.", lambda m: m.group(1).upper() + " M" + (
        "." if re.match(r"\s*$|\s+[A-Z]", m.string[m.end():]) else ""), t, flags=re.I)
    t = re.sub(r"\b([ap])m\b(?=[\s.,;!?]|$)", lambda m: m.group(1).upper() + " M", t)
    # St. before a capitalized name is Saint; after one it is Street.
    t = re.sub(r"\bSt\.(?=\s+[A-Z])", "Saint", t)
    t = re.sub(r"(?<=[A-Za-z] )St\.", "Street", t)
    t = re.sub(r"\$(\d[\d,]*)(?:\.(\d{1,2}))?\b", _money, t)
    t = re.sub(r"\b(\d{1,2}):(\d\d)\b(\s+[AP] M)?", lambda m: _time(m) + (m.group(3) or ""), t)
    t = re.sub(r"\b(\d{3,4})'?s\b", lambda m: _plural(year(int(m.group(1))) if len(m.group(1)) == 4 else words(int(m.group(1)))), t)
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: ordinal(int(m.group(1))), t, flags=re.I)
    t = re.sub(r"\b(\d+)\.(\d+)\b", lambda m: words(int(m.group(1))) + " point " + " ".join(_ONES[int(c)] for c in m.group(2)), t)
    t = re.sub(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?![\d,])|(?<![\w.,])\d+(?!\w|[.,]\d)", _plain, t)
    t = re.sub(r"\b([A-Z][a-z]+)['’]([a-z]+)\b", _name_apostrophe, t)
    return t
