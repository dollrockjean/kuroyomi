"""Joining the pieces of one paragraph into steady audio.

A paragraph is read as several model calls (one per sentence group). Left alone, every call comes
back a little different: another loudness, a different amount of silence at each end, and a hard
edge where it starts and stops. That is what "switching its tone and sound between sentences"
sounded like (Rocco, 2026-12-09). So each piece is:
  - trimmed of its own leading and trailing silence (every model leaves a different amount),
  - brought to the loudness of the paragraph's middle piece (within a limit, never into clipping),
  - faded in and out over a few milliseconds so the join cannot click,
and the pieces are then joined with a deliberate pause that depends on how the sentence ended.
Pure numpy: tests/test_audiojoin.py checks it without any voice model.
"""
import numpy as np

SPEECH_LEVEL = 330           # int16 amplitude below which it counts as silence (about -40 dB)
EDGE_KEEP_SECONDS = 0.02     # silence left at each edge after trimming (a hard cut sounds clipped)
FADE_SECONDS = 0.006         # fade in and out of every piece
MAX_GAIN_DB = 4.0            # a piece is never moved more than this to match the others
PEAK_LIMIT = 31000           # int16: gain never pushes a piece past this
MIN_MEASURE_SAMPLES = 2400   # a piece with less speech than 0.1 s is not measured, only left alone

# Pause after a piece, by how its text ends (seconds, at 1x speed: the app's speed shortens them).
PAUSE_SENTENCE = 0.30        # . and closing quotes after it
PAUSE_QUESTION = 0.34        # ? and !
PAUSE_ELLIPSIS = 0.40        # a voice trailing off
PAUSE_CLAUSE = 0.16          # a piece that stops at a comma, dash or colon, or mid-sentence


def pause_after(text):
    t = (text or "").rstrip().rstrip("\"'”’)]")
    if t.endswith(("…", "...")):
        return PAUSE_ELLIPSIS
    if t.endswith(("?", "!")):
        return PAUSE_QUESTION
    if t.endswith("."):
        return PAUSE_SENTENCE
    return PAUSE_CLAUSE


def speech_rms(x):
    """RMS of the samples that are speech (above the silence level), as a float; 0 when too few."""
    x = np.asarray(x).astype("float64")
    loud = x[np.abs(x) > SPEECH_LEVEL]
    if loud.size < MIN_MEASURE_SAMPLES:
        return 0.0
    return float(np.sqrt(np.mean(loud ** 2)))


def trim_edges(x, sr, keep=EDGE_KEEP_SECONDS):
    """Cut the silence at the start and end, leaving `keep` seconds. All-silent input stays as is."""
    x = np.asarray(x)
    loud = np.nonzero(np.abs(x.astype("int32")) > SPEECH_LEVEL)[0]
    if not loud.size:
        return x
    k = int(keep * sr)
    return x[max(0, int(loud[0]) - k): int(loud[-1]) + 1 + k]


def fade(x, sr, seconds=FADE_SECONDS):
    """Ramp the first and last few milliseconds to zero so two pieces cannot click where they meet."""
    n = min(int(seconds * sr), len(x) // 2)
    if n < 2:
        return x
    y = x.astype("float64")
    ramp = np.linspace(0.0, 1.0, n)
    y[:n] *= ramp
    y[-n:] *= ramp[::-1]
    return y


def match_loudness(pieces):
    """Gain for each piece so every one speaks at the median loudness, within MAX_GAIN_DB and
    without clipping. Pieces too short to measure are left alone."""
    levels = [speech_rms(p) for p in pieces]
    measured = [v for v in levels if v > 0]
    if len(measured) < 2:
        return [1.0] * len(pieces)
    target = float(np.median(measured))
    limit = 10 ** (MAX_GAIN_DB / 20.0)
    gains = []
    for p, lv in zip(pieces, levels):
        if lv <= 0:
            gains.append(1.0)
            continue
        g = min(max(target / lv, 1.0 / limit), limit)
        peak = float(np.max(np.abs(np.asarray(p).astype("int32")))) if len(p) else 0.0
        if peak * g > PEAK_LIMIT:
            g = PEAK_LIMIT / peak
        gains.append(g)
    return gains


def join_pieces(pieces, texts, sr):
    """The pieces of one paragraph as a list of int16 arrays: trimmed, level, faded and separated by
    silences that fit how each sentence ended. The paragraph's own trailing gap is added later."""
    trimmed = [trim_edges(p, sr) for p in pieces]
    gains = match_loudness(trimmed)
    out = []
    for i, (p, g) in enumerate(zip(trimmed, gains)):
        y = fade(p, sr)
        y = np.clip(np.asarray(y, dtype="float64") * g, -32768, 32767).astype("int16")
        out.append(y)
        if i < len(trimmed) - 1:
            out.append(np.zeros(int(pause_after(texts[i]) * sr), dtype="int16"))
    return out
