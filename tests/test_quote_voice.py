"""Quoted lines that ended the chosen voice (Rocco, 2026-12-08).

A line like  "...Okay."  reached the voices as  " Okay."  Studio mumbled on the bare quote mark,
and a line of only quotes or dots gave Kokoro and Edge nothing to say; the empty answer made the app
drop the PC voice for the whole book. These tests pin the PC side: sentences keep their closing
quotes, no piece is ever empty or without words, and a line with nothing to say gets silence.
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import kokoro_server as ks  # noqa: E402
import speechclean  # noqa: E402


class SplitTests(unittest.TestCase):
    def test_closing_quotes_stay_with_their_sentence(self):
        self.assertEqual(ks.split_sentences('"Yes." "No." "Maybe."', max_chars=7),
                         ['"Yes."', '"No."', '"Maybe."'])

    def test_abbreviations_and_initials_do_not_end_a_sentence(self):
        out = ks.split_sentences("Mr. Smith met Dr. J. Jones at 5 p.m. today. It went well.", max_chars=30)
        self.assertEqual(out, ["Mr. Smith met Dr. J. Jones at 5 p.m. today.", "It went well."])

    def test_no_piece_is_empty_or_without_words(self):
        nasty = ['"', '" "', "...", "… …", '"…"', "Yes. ... No.", "Yes. \" No.", "Okay. — Fine.",
                 "A. ! B.", ") Okay.", "Hello. \"", "?!", "Well. . . . Maybe."]
        for text in nasty:
            for limit in (420, 5):
                for piece in ks.split_sentences(text, max_chars=limit):
                    self.assertTrue(piece.strip(), f"empty piece from {text!r}")
                    self.assertTrue(speechclean.has_speech(piece), f"no words in {piece!r} from {text!r}")

    def test_text_with_nothing_to_say_gives_no_pieces(self):
        for text in ('"', "...", "…", '" "', "?!", "— — —"):
            self.assertEqual(ks.split_sentences(text), [], text)

    def test_stray_punctuation_joins_the_sentence_before_it(self):
        self.assertEqual(ks.split_sentences("Yes. ... No."), ["Yes. ... No."])

    def test_a_very_long_sentence_is_still_cut(self):
        text = ", ".join(["word"] * 400) + "."
        pieces = ks.split_sentences(text)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) <= 900 for p in pieces))


class FakeEngine:
    sample_rate = 24000

    def __init__(self):
        self.said = []

    def pcm(self, text, voice):
        self.said.append((voice, text))
        return [1, 2, 3], 24000


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = FakeEngine()
        self.renderer = ks.Renderer(self.engine, ks.Cache(self.tmp.name))
        self.saved = (ks.encode_mp3, ks.shape_paragraph, ks.silence_mp3, ks.vs_pcm, ks._audiojoin, ks.level)
        self.gate, ks.studio_gate = ks.studio_gate, lambda: None  # Studio's engine is open here
        ks.level = lambda pcm: pcm
        ks._audiojoin = lambda: type("J", (), {"join_pieces": staticmethod(lambda pieces, texts, sr: pieces)})
        ks.encode_mp3 = lambda chunks, sr: b"MP3:" + b"|".join(b"c" for _ in chunks)
        ks.shape_paragraph = lambda chunks, sr: chunks
        ks.silence_mp3 = lambda sr, seconds=0.6: b"SILENCE"
        self.studio_said = []

        def fake_vs(text, voice):
            self.studio_said.append(text)
            return [1, 2, 3], 24000
        ks.vs_pcm = fake_vs

    def tearDown(self):
        ks.studio_gate = self.gate
        ks.encode_mp3, ks.shape_paragraph, ks.silence_mp3, ks.vs_pcm, ks._audiojoin, ks.level = self.saved
        self.tmp.cleanup()

    def test_a_line_with_nothing_to_say_is_silence_not_an_error(self):
        for text in ('"…"', '"', "...", '" "', "?!"):
            for voice in ("am_michael", "vs_default"):
                data, cached = self.renderer.render(text, voice)
                self.assertEqual(data, b"SILENCE", f"{text!r} {voice}")
        self.assertEqual(self.engine.said, [])
        self.assertEqual(self.studio_said, [])

    def test_voices_never_get_a_quote_mark(self):
        for voice in ("am_michael", "vs_default"):
            self.renderer.render('"...Okay." "Maybe..."', voice)
        said = [t for _, t in self.engine.said] + self.studio_said
        self.assertTrue(said)
        for t in said:
            self.assertNotRegex(t, "[\"'“”]", t)
            self.assertTrue(speechclean.has_speech(t), t)

    def test_old_and_new_pages_share_one_clip(self):
        first, _ = self.renderer.render('"...Okay."', "am_michael")
        said_before = len(self.engine.said)
        second, cached = self.renderer.render("Okay.", "am_michael")
        self.assertEqual(first, second)
        self.assertTrue(cached)
        self.assertEqual(len(self.engine.said), said_before)

    def test_a_studio_failure_is_an_error_the_server_can_answer_with_kokoro(self):
        def broken(text, voice):
            raise RuntimeError("studio down")
        ks.vs_pcm = broken
        with self.assertRaises(RuntimeError):
            self.renderer.render("Hello there.", "vs_default")


class PrefetchTests(unittest.TestCase):
    def test_prefetch_skips_lines_with_nothing_to_say(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = ks.Renderer(FakeEngine(), ks.Cache(tmp))
            r.prefetch_worker = type("W", (), {"is_alive": lambda self: True})()
            added = r.queue_prefetch(['"…"', "...", '"Real line."'], "am_michael")
            self.assertEqual(added, 1)
            self.assertEqual(r.prefetch_queue, [("Real line.", "am_michael")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
