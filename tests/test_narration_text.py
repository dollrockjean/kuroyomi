"""What the voices are actually given to read.

Two things must never happen: a word-for-word reading of punctuation ("comma", "dot dot
dot"), and a language other than English. Both were real complaints, 2026-11-23.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402
from tools import speechclean  # noqa: E402

JS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "public", "js", "tts.js")


class NarrationTextTest(unittest.TestCase):
    def n(self, text):
        return server.normalize_text_for_narration(text)

    def test_ellipsis_becomes_a_pause_attached_to_the_word(self):
        self.assertEqual(self.n("He paused... then left."), "He paused — then left.")
        self.assertEqual(self.n("He paused…then left."), "He paused — then left.")
        self.assertEqual(self.n("Wait .... what?"), "Wait — what?")
        self.assertEqual(self.n("He paused..."), "He paused.")

    def test_no_floating_punctuation_is_left_to_read_out_loud(self):
        for raw in ("... and then it ended.", "…", "...", ". . .", "   ...   really?",
                    "<<...>> he said", "[...]"):
            out = self.n(raw)
            self.assertNotRegex(out, r"(?:^|\s)[,;:]+(?:\s|$)",
                                f"lone punctuation left in {out!r} (from {raw!r})")
            self.assertNotIn("...", out, f"dots left in {out!r} (from {raw!r})")
            self.assertFalse(out.startswith(","), f"leading comma in {out!r}")

    def test_interjections_are_respelled_in_server_and_app(self):
        self.assertEqual(self.n('"Huh?" Hmm. Uh-huh!'), 'Hah? Hum. Uh hah!')
        js = open(JS, encoding="utf-8").read()
        self.assertIn("respellInterjections(clean)", js)
        self.assertIn("[/huh+/i, 'hah']", js)

    def test_an_ellipsis_only_paragraph_says_nothing_or_nothing_odd(self):
        self.assertEqual(self.n("..."), "")
        self.assertEqual(self.n("…"), "")

    def test_ordinary_prose_loses_only_its_quote_marks(self):
        txt = "Kael drew his sword, looked at Varyn, and spoke: \"It ends here.\""
        self.assertEqual(self.n(txt), "Kael drew his sword, looked at Varyn, and spoke: It ends here.")
        self.assertEqual(self.n("Plain prose, no quotes at all."), "Plain prose, no quotes at all.")

    def test_real_sentences_keep_their_words(self):
        out = self.n("Mr. Smith left at 10 a.m... and never came back.")
        self.assertIn("Mr. Smith", out)
        self.assertIn("never came back", out)
        self.assertNotIn("...", out)

    def test_decimals_and_single_dots_survive(self):
        self.assertIn("3.5", self.n("He waited 3.5 seconds."))
        self.assertEqual(self.n("Done."), "Done.")

    def test_narration_never_uses_a_language_guessing_voice(self):
        self.assertTrue(server.FORCE_ENGLISH_NARRATION)
        for multi, twin in server.MULTILINGUAL_TO_ENGLISH.items():
            self.assertEqual(server.english_only_voice(multi), twin)
            self.assertNotIn("Multilingual", server.english_only_voice(multi))
            self.assertIn(twin, server.VALID_VOICES)

    def test_a_saved_multilingual_voice_is_still_accepted(self):
        for multi in server.MULTILINGUAL_TO_ENGLISH:
            if multi.startswith(("en-US-Ava", "en-US-Emma", "en-US-Brian", "en-AU-William")):
                self.assertIn(multi, server.VALID_VOICES)

    def test_the_browser_fallback_voice_is_pinned_to_english(self):
        js = open(JS, encoding="utf-8").read()
        self.assertIn("utterance.lang = 'en-US'", js)

    def _cases(self):
        with open(os.path.join(os.path.dirname(JS), "..", "..", "tests", "narration_cases.json"),
                  encoding="utf-8") as fh:
            return json.load(fh)

    def test_quoted_and_ellipsis_lines_are_cleaned_as_expected(self):
        for raw, want in self._cases():
            self.assertEqual(self.n(raw), want, f"server rule for {raw!r}")

    def test_cleaning_twice_changes_nothing(self):
        for raw, _ in self._cases():
            once = self.n(raw)
            self.assertEqual(self.n(once), once, f"not stable for {raw!r}")
            self.assertEqual(speechclean.for_voice(once), once, f"PC cleaning not stable for {raw!r}")

    def test_the_pc_cleaning_matches_the_server_rule(self):
        for raw, want in self._cases():
            if "Hah" in want:   # interjections are respelled by pronounce.fix on the PC, not here
                continue
            self.assertEqual(speechclean.for_voice(raw), want, f"PC rule for {raw!r}")

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the app's own normalizer")
    def test_the_app_and_the_server_clean_every_line_the_same_way(self):
        cases = self._cases()
        harness = os.path.join(os.path.dirname(os.path.abspath(__file__)), "normalize_harness.js")
        res = subprocess.run(["node", harness], input=json.dumps([c[0] for c in cases]),
                             capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        for (raw, want), got in zip(cases, json.loads(res.stdout)):
            self.assertEqual(got, want, f"app rule for {raw!r}")

    def test_a_quoted_ellipsis_line_never_hands_a_voice_a_bare_quote_or_an_empty_line(self):
        for raw in ('"...Okay."', '"Maybe..."', '"…"', "'...Yes.'", '“…Fine.”'):
            out = self.n(raw)
            self.assertNotRegex(out, "[\"'“”‘’]", f"quote mark left in {out!r}")
            self.assertTrue(out == "" or speechclean.has_speech(out), f"no words in {out!r}")

    def test_the_voice_picker_offers_no_multilingual_voice(self):
        js = open(JS, encoding="utf-8").read()
        block = js[js.index("voices: ["):js.index("ENGLISH_ONLY_VOICE")]
        offered = re.findall(r"id: '([^']+)'", block)
        self.assertTrue(offered)
        for v in offered:
            self.assertNotIn("Multilingual", v)
            self.assertIn(v, server.VALID_VOICES, f"{v} is offered but the server refuses it")


if __name__ == "__main__":
    unittest.main(verbosity=2)
