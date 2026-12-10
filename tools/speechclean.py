"""Quote marks and ellipses, cleaned the same way for every voice.

Why this exists (Rocco, 2026-12-08): a line like  "...Okay."  (quote, dots, word, period, quote)
ruined the read-aloud. The ellipsis rule turned it into  " Okay."  and the quote marks were still
sent to the voice. Studio (OmniVoice) mumbles on a bare quote mark, Kokoro and Edge return nothing
for a line with no letters, and one empty answer made the app give up on the chosen voice and move
the whole book to the cloud voice.

Voices never need the quote marks: they cannot say them, and the pause between speaker and tale is
already in the commas and full stops. So quotes are removed first, then the ellipsis becomes a
pause the voices read well.

public/js/tts.js (normalizeForSpeech) has the same rules. tests/test_narration_text.py runs both
over one table of nasty lines and fails if they ever disagree.
"""
import html
import re

# Straight and curly double quotes, low and high reversed, full-width, and the fancy ornaments.
# The double prime (U+2033, as in 5″) is left alone: it is a measurement, not a quote.
_DOUBLE_QUOTES = re.compile("[\"“”„‟❝❞＂]")

# A single quote that OPENS a quotation: not inside a word (don't), followed by a letter or the
# start of an ellipsis. Contractions that begin with an apostrophe are kept as they are.
_SINGLE_OPEN = re.compile(
    r"(?<![\w'‘’])['‘](?!(?:em|til|till|cause|cos|bout|round|tis|twas|twere|kay|n|nuff)\b)"
    r"(?=[a-z]|\.{2,}|…)", re.I)
# A single quote that CLOSES one right after sentence punctuation: Yes.'   Maybe...'
_SINGLE_CLOSE_AFTER_PUNCT = re.compile(r"(?<=[.,!?…])['’](?=\s|$)")
# ...and after a letter ('Yes' he said) but only when this paragraph opened one with a quote mark.
_SINGLE_CLOSE_AFTER_WORD = re.compile(r"(?<=\w)['’](?=\s|$|[.,;:!?)])")

# One ellipsis: three or more dots (spaced or not), or the ellipsis characters.
# Each run of dots is taken whole (the lookahead), so a long run can only be split one way. Without
# it, "a" + 40 dots + "x" took seconds and 60+ dots froze the server (table-of-contents dot leaders).
_ELL = r"(?:\.(?:[ \t]*\.){2,}(?![ \t]*\.)|[…⋯‥])+"
_ELL_END = re.compile(r"(\w)\s*" + _ELL + r"(?=[\s)]*$)")
_ELL_BEFORE_SENTENCE = re.compile(r"(\w)\s*" + _ELL + r"\s*(?=[A-Z])")
_ELL_MID = re.compile(r"(\w)\s*" + _ELL + r"\s*")
_ELL_ORPHAN = re.compile(r"\s*" + _ELL + r"\s*")


def strip_quotes(text):
    """Remove quotation marks (straight and curly, double and single) and keep every apostrophe in
    a word. "...Okay." becomes ...Okay."""
    text = _DOUBLE_QUOTES.sub(" ", text)
    text, opened = _SINGLE_OPEN.subn(" ", text)
    text = _SINGLE_CLOSE_AFTER_PUNCT.sub(" ", text)
    if opened:
        text = _SINGLE_CLOSE_AFTER_WORD.sub(" ", text)
    return text


def pause_marks(text):
    """Turn ellipses into one pause the voices read well, the same everywhere:
    at the end of a line a full stop, before a new sentence a full stop, trailing off mid
    sentence a dash (a comma was too quick to be heard, 2026-11-25). An ellipsis with no word
    before it is dropped: a lone comma or run of dots is read out loud as a word."""
    text = _ELL_END.sub(r"\1.", text)
    text = _ELL_BEFORE_SENTENCE.sub(r"\1. ", text)
    text = _ELL_MID.sub(r"\1 — ", text)
    text = _ELL_ORPHAN.sub(" ", text)
    return text


def tidy(text):
    """Spacing and stray punctuation left behind by the steps above."""
    text = re.sub(r"[–—]+|--+", " — ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,!?;:]|\.(?!\.))", r"\1", text)
    text = re.sub(r"(?:(?<=\s)|^)[,;:]+(?=\s|$)", " ", text)
    text = re.sub(r"^[\s,;:.]+", "", text)
    text = re.sub(r"[,;:]+$", ".", text)
    return re.sub(r"\s+", " ", text).strip()


def has_speech(text):
    """True when the text has at least one letter or digit: otherwise there is nothing to say."""
    return bool(re.search(r"[^\W_]", text or ""))


def for_voice(text):
    """What the PC voices (Kokoro, Studio) are given: quotes gone, ellipses as pauses, tidy.
    The app already sends cleaned text; this repeats it so old cached pages and any other caller
    get the same result. Running it twice changes nothing."""
    return tidy(pause_marks(strip_quotes(html.unescape(text or ""))))
