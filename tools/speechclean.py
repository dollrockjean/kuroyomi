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
import unicodedata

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


# A stage direction standing on its own (*gasp*, [cough], (sighs softly)): a narrator does not say
# "gasp", so it becomes a pause. Inside a sentence ("a long *sigh* escaped") the word is kept.
_CUE_WORD = (r"(?:gasp|sigh|cough|sniffle|sniff|sob|groan|moan|grunt|chuckle|giggle|snort|gulp|yawn|"
             r"pant|wheeze|whimper|sneeze|hiccup|inhale|exhale|clears? throat|pause|silence)"
             r"(?:s|es|ed|ing|ps|ping|bing|bed)?")
_CUE_HOW = r"(?:\s+(?:softly|quietly|loudly|heavily|deeply|sharply|weakly|nervously))?"
_CUE = re.compile(
    r"(^|[.!?…\"”]\s*)"
    r"(?:\*+|_|~|\[|\(|\{|【)\s*" + _CUE_WORD + _CUE_HOW + r"\s*[.!…]*\s*(?:\*+|_|~|\]|\)|\}|】)[.!…]*"
    r"(?=\s*(?:$|[A-Z\"“*\[\(【]))", re.I)


def sound_cues(text):
    before = None
    while before != text:
        before, text = text, _CUE.sub(r"\1 … ", text)
    return text


# Writing an English voice cannot say. Kokoro reads each such character out as "Chinese letter" or
# spells it; Edge returns no audio at all for a line made of it, and read aloud stopped dead there.
# Chinese-novel brackets (3008-3015) are left for the bracket rule.
_UNSAYABLE = re.compile(
    "[\u02b0-\u02ff\u0400-\u052f\u0590-\u0fff\u1100-\u11ff\u2e80-\u2fff\u3040-\u9fff"
    "\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff66-\uffdc\U00020000-\U0003ffff]+")


def drop_unsayable(text):
    # Circled numbers and full-width forms have a plain twin; keep those as their twin.
    text = re.sub("[\u2460-\u24ff\uff01-\uff5e]+",
                  lambda m: unicodedata.normalize("NFKC", m.group(0)), text)
    text = text.replace("\u3002", ". ").replace("\u3001", ", ")
    return _UNSAYABLE.sub(" ", text)


# Stretched and vowel-less sounds the voices spell out letter by letter or misread ("Noo" is "new").
_STRETCH_RULES = [
    (re.compile(r"\b(n|s|g)o{3,}\b", re.I), r"\1o"),
    (re.compile(r"\b(a)a{2,}(h*)\b", re.I), r"\1h"),
    (re.compile(r"\bmm+ph\b", re.I), "humph"),
    (re.compile(r"\b(n)gh+\b", re.I), r"\1guh"),
    (re.compile(r"\b(k)gh+\b", re.I), r"\1uh"),
    (re.compile(r"\b(b)zz+t*\b", re.I), r"\1uzz"),
    (re.compile(r"\b(z)zz+\b", re.I), r"\1uh"),
]


def unstretch(text):
    for pat, repl in _STRETCH_RULES:
        text = pat.sub(repl, text)
    return text


# "resume" meaning a CV is said "REZ-oo-may"; written with both accents every voice says it so. Only
# the noun: after an article or owner and not followed by what a verb would take.
_RESUME_ACCENT = re.compile(r"\b([Rr])(?:esum\u00e9|\u00e9sume)(s?)(?!\w)")
_RESUME_NOUN = re.compile(
    r"\b((?:a|an|my|your|his|her|their|our|the|this|that|each|every|no|new|impressive|[A-Za-z]+['’]s)\s+)"
    r"([Rr])esume(s?)\b(?!\s+(?:the|a|an|his|her|their|my|your|our|its|it|this|that|from|at|after|"
    r"once|when|their|where|to|in a)\b)")
_RESUME_HELPER = re.compile(r"\b(?:let|lets|letting|made|make|makes|saw|watched|helped|help|had|bid)\s+$", re.I)


def cv_accents(text):
    """A half-accented "resumé" gets both accents. Which plain "resume" is a CV is decided in pronounce.py."""
    return _RESUME_ACCENT.sub(lambda m: m.group(1) + "\u00e9sum\u00e9" + m.group(2), text)


def cv_resume(text):
    text = _RESUME_ACCENT.sub(lambda m: m.group(1) + "\u00e9sum\u00e9" + m.group(2), text)

    def noun(m):
        if m.group(1).strip().lower() in ("her", "his", "their") and _RESUME_HELPER.search(m.string[:m.start()]):
            return m.group(0)
        return m.group(1) + m.group(2) + "\u00e9sum\u00e9" + m.group(3)
    return _RESUME_NOUN.sub(noun, text)


def has_speech(text):
    """True when the text has at least one letter or digit: otherwise there is nothing to say."""
    return bool(re.search(r"[^\W_]", text or ""))


def for_voice(text):
    """What the PC voices (Kokoro, Studio) are given: quotes gone, ellipses as pauses, tidy.
    The app already sends cleaned text; this repeats it so old cached pages and any other caller
    get the same result. Running it twice changes nothing."""
    text = drop_unsayable(sound_cues(html.unescape(text or "")))
    text = re.sub(r"[*_~^|]+", " ", text)   # "*sigh*" is otherwise read "asterisk sigh asterisk"
    return tidy(pause_marks(unstretch(strip_quotes(text))))
