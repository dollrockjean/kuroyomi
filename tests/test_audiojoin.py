"""The pieces of a paragraph are levelled, trimmed, faded and separated by steady pauses
(tools/audiojoin.py). Needs numpy, like the voices themselves."""
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
try:
    import numpy as np
    import audiojoin as aj
except ImportError:            # a machine without numpy cannot run the voices either
    np = None

SR = 24000


def tone(seconds, amp, lead=0.0, tail=0.0):
    t = np.arange(int(seconds * SR)) / SR
    body = (np.sin(2 * np.pi * 150 * t) * amp).astype("int16")
    return np.concatenate([np.zeros(int(lead * SR), "int16"), body, np.zeros(int(tail * SR), "int16")])


@unittest.skipIf(np is None, "numpy is not installed")
class JoinTests(unittest.TestCase):
    def test_pieces_come_out_equally_loud(self):
        quiet, loud = tone(1, 4000), tone(1, 9000)
        out = aj.join_pieces([quiet, loud], ["First one.", "Second one."], SR)
        a, b = out[0], out[2]
        db = 20 * np.log10(aj.speech_rms(b) / aj.speech_rms(a))
        self.assertLess(abs(db), 0.5, "pieces are still %.1f dB apart" % db)

    def test_gain_is_limited_and_never_clips(self):
        out = aj.join_pieces([tone(1, 500), tone(1, 20000)], ["a b c d.", "e f g h."], SR)
        for piece in (out[0], out[2]):
            self.assertLess(int(np.abs(piece.astype("int32")).max()), 32000)
        ratio = aj.speech_rms(out[0]) / aj.speech_rms(tone(1, 500))
        self.assertLessEqual(20 * np.log10(ratio), aj.MAX_GAIN_DB + 0.1)

    def test_silence_at_each_end_is_trimmed_to_the_same_amount(self):
        out = aj.join_pieces([tone(1, 6000, lead=0.5, tail=0.9), tone(1, 6000, lead=0.05, tail=0.1)],
                             ["One.", "Two."], SR)
        for piece in (out[0], out[2]):
            lead, tail = aj.trim_edges(piece, SR), None
            loud = np.nonzero(np.abs(piece.astype("int32")) > aj.SPEECH_LEVEL)[0]
            self.assertLess(loud[0] / SR, 0.06)
            self.assertLess((len(piece) - loud[-1]) / SR, 0.06)

    def test_pieces_start_and_end_at_zero_so_a_join_cannot_click(self):
        out = aj.join_pieces([tone(1, 8000), tone(1, 8000)], ["One.", "Two."], SR)
        for piece in (out[0], out[2]):
            self.assertEqual(int(piece[0]), 0)
            self.assertLess(abs(int(piece[-1])), 50)

    def test_pause_depends_on_how_the_sentence_ended(self):
        self.assertEqual(aj.pause_after("It ended."), aj.PAUSE_SENTENCE)
        self.assertEqual(aj.pause_after('He said "go."'), aj.PAUSE_SENTENCE)
        self.assertEqual(aj.pause_after("Why?"), aj.PAUSE_QUESTION)
        self.assertEqual(aj.pause_after("Run!"), aj.PAUSE_QUESTION)
        self.assertEqual(aj.pause_after("Wait…"), aj.PAUSE_ELLIPSIS)
        self.assertEqual(aj.pause_after("Well, then"), aj.PAUSE_CLAUSE)
        out = aj.join_pieces([tone(1, 5000)] * 3, ["One.", "Two?", "Three."], SR)
        self.assertEqual(len(out), 5)
        self.assertEqual(len(out[1]), int(aj.PAUSE_SENTENCE * SR))
        self.assertEqual(len(out[3]), int(aj.PAUSE_QUESTION * SR))

    def test_one_piece_and_empty_input_are_fine(self):
        self.assertEqual(len(aj.join_pieces([tone(1, 5000)], ["Only."], SR)), 1)
        self.assertEqual(aj.join_pieces([], [], SR), [])

    def test_a_silent_piece_is_left_alone(self):
        out = aj.join_pieces([np.zeros(SR, "int16"), tone(1, 5000)], ["...", "Yes."], SR)
        self.assertEqual(len(out), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
