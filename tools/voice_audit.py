"""Measure how steady a PC voice reads a set of novel paragraphs (Kokoro runs on any machine).

Usage (Kokoro models folder = the one holding kokoro-v1.0.onnx and voices-v1.0.bin):

  python tools/voice_audit.py --models <folder> [--voice am_michael] [--only id,id] [--wav out_dir] [--json report.json]

It renders every paragraph of tests/voice_paragraphs.json through the project's own Renderer, and
records what each model call produced (a "piece") and what finally went into the MP3. Per paragraph:
  loudness spread  (finished audio) loudest piece minus quietest piece, in dB of speech-only RMS (steady = under ~2 dB)
  pitch spread     highest piece median pitch minus lowest, in semitones (steady = under ~3 st)
  gap at joins     silence between one piece and the next, ms
  click at joins   biggest sample jump across a join, as % of full scale (a click is over ~10%)
  clipped          samples at or near full scale
It exists because "Kokoro sounds worse than Edge" has to be measured, not guessed (2026-12-09).
"""
import argparse
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import numpy as np  # noqa: E402

import kokoro_server as ks  # noqa: E402

SPEECH_LEVEL = 330  # int16 amplitude of "not silence" (same as the server's)


def rms_db(x):
    x = x.astype("float64")
    loud = x[np.abs(x) > SPEECH_LEVEL]
    if loud.size < 100:
        return -99.0
    return float(20 * np.log10(np.sqrt(np.mean(loud ** 2)) / 32768.0))


def f0_median(x, sr):
    """Median pitch of the voiced frames, by autocorrelation (good enough to compare pieces)."""
    x = x.astype("float64")
    n, hop = 1024, 512
    lo, hi = int(sr / 400), int(sr / 60)
    pitches = []
    for i in range(0, len(x) - n, hop):
        frame = x[i:i + n]
        if np.sqrt(np.mean(frame ** 2)) < SPEECH_LEVEL * 2:
            continue
        frame = frame - frame.mean()
        ac = np.correlate(frame, frame, "full")[n - 1:]
        if ac[0] <= 0:
            continue
        seg = ac[lo:hi]
        k = int(np.argmax(seg))
        if seg[k] / ac[0] > 0.45:
            pitches.append(sr / (lo + k))
    return float(np.median(pitches)) if len(pitches) >= 3 else 0.0


def edge_silence_ms(x, sr):
    loud = np.nonzero(np.abs(x.astype("int32")) > SPEECH_LEVEL)[0]
    if not loud.size:
        return len(x) * 1000.0 / sr, 0.0
    return loud[0] * 1000.0 / sr, (len(x) - 1 - loud[-1]) * 1000.0 / sr


def audit(models, voice, only=None, wav_dir=None, paragraphs=None):
    engine = ks.Engine(models, prefer_gpu=False)
    sr = engine.sample_rate
    path = os.path.join(os.path.dirname(HERE), "tests", "voice_paragraphs.json")
    items = paragraphs or json.load(open(path, encoding="utf-8"))
    if only:
        items = [i for i in items if i["id"] in only]
    results = []
    real_pcm, real_encode = engine.pcm, ks.encode_mp3
    for item in items:
        pieces, final = [], {}

        def spy_pcm(text, v, _real=real_pcm, _p=pieces):
            arr, rate = _real(text, v)
            _p.append((text, np.asarray(arr)))
            return arr, rate

        def spy_encode(chunks, rate, _f=final):
            _f["chunks"] = [np.asarray(c) for c in chunks]
            _f["sr"] = rate
            return real_encode(chunks, rate)

        engine.pcm = spy_pcm
        ks.encode_mp3 = spy_encode
        with tempfile.TemporaryDirectory() as tmp:
            renderer = ks.Renderer(engine, ks.Cache(tmp))
            mp3, _ = renderer.render(item["text"], voice)
        engine.pcm, ks.encode_mp3 = real_pcm, real_encode
        chunks = final.get("chunks", [])
        audio = np.concatenate(chunks) if chunks else np.zeros(1, dtype="int16")
        levels = [rms_db(a) for _, a in pieces]
        # What the listener hears: the loudness of each stretch of speech in the finished audio.
        final_levels = [l for l in (rms_db(c) for c in chunks) if l > -90]
        pitch = [f0_median(a, sr) for _, a in pieces]
        voiced_pitch = [p for p in pitch if p > 0]
        gaps, clicks = [], []
        # Silences between speech in the final audio (long ones only: those are the joins and the
        # sentence pauses), and the jump between neighbouring chunks, which is where a click would be.
        loud = np.abs(audio.astype("int32")) > SPEECH_LEVEL
        idx = np.nonzero(loud)[0]
        if idx.size:
            runs = np.diff(idx)
            for pos in np.nonzero(runs > int(0.12 * sr))[0]:
                gaps.append(int(runs[pos] * 1000 / sr))
        for a, b in zip(chunks, chunks[1:]):
            if len(a) and len(b):
                clicks.append(abs(int(a[-1]) - int(b[0])) / 32768.0 * 100)
        spread_st = 12 * np.log2(max(voiced_pitch) / min(voiced_pitch)) if len(voiced_pitch) > 1 else 0.0
        res = {
            "id": item["id"], "pieces": len(pieces), "seconds": round(len(audio) / sr, 2),
            "piece_texts": [t for t, _ in pieces],
            "loudness_db": [round(l, 1) for l in levels],
            "loudness_spread_db": round(max(final_levels) - min(final_levels), 1) if len(final_levels) > 1 else 0.0,
            "raw_loudness_spread_db": round(max(levels) - min(levels), 1) if len(levels) > 1 else 0.0,
            "pitch_hz": [round(p) for p in pitch],
            "pitch_spread_st": round(float(spread_st), 1),
            "gap_ms": gaps,
            "max_click_pct": round(max(clicks), 1) if clicks else 0.0,
            "clipped": int(np.sum(np.abs(audio.astype("int32")) >= 32000)),
            "mp3_kb": len(mp3) // 1024,
        }
        results.append(res)
        if wav_dir:
            import wave
            os.makedirs(wav_dir, exist_ok=True)
            with wave.open(os.path.join(wav_dir, "%s_%s.wav" % (voice, item["id"])), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sr)
                w.writeframes(audio.astype("<i2").tobytes())
    return results


def summarize(results):
    def worst(key):
        return max((r[key] for r in results), default=0)
    return {
        "paragraphs": len(results),
        "worst_loudness_spread_db": worst("loudness_spread_db"),
        "worst_pitch_spread_st": worst("pitch_spread_st"),
        "worst_click_pct": worst("max_click_pct"),
        "total_clipped": sum(r["clipped"] for r in results),
        "paragraphs_over_2db": sum(1 for r in results if r["loudness_spread_db"] > 2),
        "paragraphs_over_3st": sum(1 for r in results if r["pitch_spread_st"] > 3),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--voice", default="am_michael")
    ap.add_argument("--only", default="")
    ap.add_argument("--wav", default="")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    res = audit(a.models, a.voice, set(filter(None, a.only.split(","))) or None, a.wav or None)
    for r in res:
        print("%-14s pieces=%d %5.1fs  loud spread %4.1f dB  pitch spread %4.1f st  gaps %s  click %4.1f%%  clipped %d"
              % (r["id"], r["pieces"], r["seconds"], r["loudness_spread_db"], r["pitch_spread_st"],
                 r["gap_ms"], r["max_click_pct"], r["clipped"]))
    print(json.dumps(summarize(res)))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"voice": a.voice, "summary": summarize(res), "paragraphs": res}, fh, indent=1)


if __name__ == "__main__":
    main()
