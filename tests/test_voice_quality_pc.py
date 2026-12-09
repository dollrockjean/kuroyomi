"""PC voice quality (Rocco, 2026-12-09: "switching its tone and sound between sentences", mispronouncing).

(Numbers and short forms are tested in test_textexpand.py.)
Measured on real renders: Studio's pitch moved 9.1 semitones and its loudness 9.8 dB from one
paragraph to the next; every PC voice read "vs." as letters and one read "$5" as "one oh five".
These tests pin the fixes: numbers and short forms are spelled out, every piece is brought to the
same level, and Studio uses one saved voice (with the design settings as the fallback).
"""
import os
import sys
import unittest

try:
    import numpy as np
except ImportError:      # the voices need numpy; a machine without it cannot run these
    np = None

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import kokoro_server as ks  # noqa: E402


@unittest.skipIf(np is None, "numpy is not installed")
class LevelTests(unittest.TestCase):
    def tone(self, amp, sr=24000, sec=1.0):
        t = np.arange(int(sr * sec)) / sr
        return (amp * np.sin(2 * np.pi * 150 * t) * 32767).astype("int16")

    def voiced_db(self, a):
        x = a.astype("float32") / 32768
        fr = x[: len(x) // 480 * 480].reshape(-1, 480)
        return 20 * np.log10(np.median(np.sqrt((fr ** 2).mean(1))))

    def test_quiet_and_loud_pieces_end_at_same_level(self):
        quiet, loud = ks.level(self.tone(0.08)), ks.level(self.tone(0.5))
        self.assertLess(abs(self.voiced_db(quiet) - self.voiced_db(loud)), 0.5)

    def test_never_clips_and_never_boosts_past_limit(self):
        self.assertLessEqual(int(np.abs(ks.level(self.tone(0.99)).astype("int32")).max()), int(0.95 * 32767) + 1)
        whisper = self.tone(0.02)
        gain = self.voiced_db(ks.level(whisper)) - self.voiced_db(whisper)
        self.assertLessEqual(gain, ks.LEVEL_MAX_GAIN_DB + 0.1)

    def test_silence_and_tiny_pieces_pass_through(self):
        z = np.zeros(10000, dtype="int16")
        self.assertTrue(np.array_equal(ks.level(z), z))
        self.assertEqual(len(ks.level(np.ones(100, dtype="int16"))), 100)


class StudioVoiceTests(unittest.TestCase):
    def test_no_profile_name_means_design_settings(self):
        old = ks.VS_VOICE
        ks.VS_VOICE = ""
        try:
            self.assertEqual(ks.vs_profile(), "")
        finally:
            ks.VS_VOICE = old

    def test_cache_key_changes_with_studio_voice(self):
        cache = ks.Cache.__new__(ks.Cache)
        old = dict(ks.VS_PROFILE)
        try:
            ks.VS_PROFILE.update(checked=1e18, id="")
            a = ks.Cache.key(cache, "Hello.", "vs_default")
            ks.VS_PROFILE.update(id="c781a484")
            b = ks.Cache.key(cache, "Hello.", "vs_default")
            self.assertNotEqual(a, b)
        finally:
            ks.VS_PROFILE.clear()
            ks.VS_PROFILE.update(old)


if __name__ == "__main__":
    unittest.main()
