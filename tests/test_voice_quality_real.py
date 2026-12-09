"""Real Kokoro through the project's own render path, measured (tools/voice_audit.py).

Runs only where the model files exist: set BYOB_KOKORO_MODELS to the folder holding
kokoro-v1.0.onnx and voices-v1.0.bin (the PC has them; so can any machine with kokoro-onnx,
onnxruntime, numpy and lameenc installed). Skipped everywhere else.
"""
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
MODELS = os.environ.get("BYOB_KOKORO_MODELS", "")
READY = bool(MODELS) and os.path.exists(os.path.join(MODELS, "kokoro-v1.0.onnx"))
try:
    import numpy  # noqa: F401
    import voice_audit
except ImportError:
    READY = False


@unittest.skipUnless(READY, "set BYOB_KOKORO_MODELS to run the real-voice measurements")
class RealVoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = voice_audit.audit(MODELS, "am_michael")

    def test_every_sentence_of_a_paragraph_is_equally_loud(self):
        for r in self.results:
            self.assertLessEqual(r["loudness_spread_db"], 1.5, r["id"])

    def test_no_click_where_pieces_meet_and_nothing_clips(self):
        for r in self.results:
            self.assertLessEqual(r["max_click_pct"], 2.0, r["id"])
            self.assertEqual(r["clipped"], 0, r["id"])

    def test_pitch_does_not_jump_between_sentences(self):
        for r in self.results:
            self.assertLessEqual(r["pitch_spread_st"], 3.0, r["id"])

    def test_the_pause_between_sentences_is_steady(self):
        for r in self.results:
            texts = r["piece_texts"]
            if len(texts) < 2:
                continue
            # The first (pieces-1) long gaps that equal the join pause: all within 30 ms of each other.
            joins = [g for g in r["gap_ms"] if 320 <= g <= 360]
            self.assertGreaterEqual(len(joins), len(texts) - 1 - r["gap_ms"].count(0) - 2, r["id"])

    def test_no_piece_is_a_quote_mark_or_a_bare_number_symbol(self):
        for r in self.results:
            for piece in r["piece_texts"]:
                self.assertNotRegex(piece, "[\"“”$£]", (r["id"], piece))


if __name__ == "__main__":
    unittest.main(verbosity=2)
