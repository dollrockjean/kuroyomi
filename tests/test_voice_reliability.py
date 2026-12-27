"""Four voice faults, each with the line that showed it (2026-12-21): the reader kept falling back
to the backup voice, homographs were misread, speech stopped dead on some lines, and sound-effect
words and cues were read badly."""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import server  # noqa: E402
from tools import pronounce, speechclean  # noqa: E402

NODE = shutil.which("node")


def harness(scenario):
    out = subprocess.run([NODE, os.path.join(HERE, "read_aloud_harness.js"), scenario],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    return json.loads(out.stdout.strip().splitlines()[-1])


def app_text(lines):
    out = subprocess.run([NODE, os.path.join(HERE, "normalize_harness.js")], input=json.dumps(lines),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class FallbackTest(unittest.TestCase):
    def test_one_slow_pc_line_keeps_the_pc_voice_and_says_why(self):
        r = harness("slow-pc-line")
        self.assertEqual(r["defaultMode"], "auto")
        self.assertTrue(r["usableAfterOneSlow"])
        self.assertTrue(any(t.startswith("Backup voice (Edge)") for t in r["toasts"]), r["toasts"])

    def test_the_server_answers_before_the_phone_gives_up(self):
        js = open(os.path.join(HERE, "..", "public", "js", "tts.js"), encoding="utf-8").read()
        phone = int(js.split("KOKORO_RELAY_TIMEOUT_MS:")[1].split(",")[0]) / 1000
        self.assertLess(getattr(server, "KOKORO_LINE_BUDGET_SECONDS", 999), phone)


class HomographTest(unittest.TestCase):
    CASES = [  # line, what the PC voice must be given
        ("She handed him her resume.", "She handed him her r\u00e9sum\u00e9."),
        ("Let us resume the march.", "Let us resume the march."),
        ("Let her resume the search.", "Let her resume the search."),
        ("He began to wind the rope.", "He began to wined the rope."),
        ("The wind howled.", "The wind howled."),
        ("The path winds through the hills.", "The path wines through the hills."),
        ("There was a tear in the fabric.", "There was a tair in the fabric."),
        ("A tear rolled down her cheek.", "A tear rolled down her cheek."),
        ("The dragon is still live on air.", "The dragon is still lyve on air."),
        ("I live in the city.", "I liv in the city."),
        ("The disciples bow.", "The disciples bough."),
        ("The bow of the ship dipped.", "The bough of the ship dipped."),
        ("She drew her bow and nocked an arrow.", "She drew her bow and nocked an arrow."),
        ("They had a terrible row last night.", "They had a terrible rao last night."),
        ("They stood in a row.", "They stood in a row."),
        ("The old sow grunted.", "The old sau grunted."),
        ("The farmers sow seeds.", "The farmers sow seeds."),
        ("It smelled of refuse.", "It smelled of reffuse."),
        ("I refuse.", "I refuse."),
    ]

    def test_both_senses(self):
        for line, want in self.CASES:
            self.assertEqual(pronounce.fix(line), want, line)

    def test_the_cloud_voice_is_told_about_a_cv_too(self):
        # Spelled out, never accented: the cloud voice says "r\u00e9sum\u00e9" as "re-zoom" (measured 2026-12-26).
        self.assertRegex(pronounce.fix_edge("Send your resume."), r"^Send your rez+amay\.$|^Send your rezumay\.$")


class StopDeadTest(unittest.TestCase):
    # Edge returns no audio for these (measured), and the PC voice says "Chinese letter".
    LINES = ["\u7830\uff01", "\u54b3\u54b3\u3002", "\u0411\u0443\u043c!", "\u02b0"]

    def test_unsayable_lines_are_silence_not_a_request(self):
        for line in self.LINES:
            self.assertFalse(speechclean.has_speech(server.normalize_text_for_narration(line)), line)
            self.assertFalse(speechclean.has_speech(speechclean.for_voice(line)), line)
        self.assertEqual(server.normalize_text_for_narration("The sign read \u9f99 loudly."), "The sign read loudly.")

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_refused_line_is_retried_then_skipped(self):
        r = harness("refused-line-skips")
        self.assertGreaterEqual(r["fetched"].count("Refused line here."), 3)
        self.assertEqual(r["index"], 1, r)
        self.assertFalse(r["isPaused"])
        self.assertIn("The line after it.", r["fetched"])


class SoundEffectTest(unittest.TestCase):
    CASES = [
        ("*gasp*", ""), ("[cough]", ""), ("(sighs softly)", ""),
        ("*gasp* What was that?", "What was that?"),
        ("He let out a *sigh* of relief.", "He let out a sigh of relief."),
        ("He let out a *sigh* of relief.", "He let out a sigh of relief."),
        ("[Level Up]", "Level Up"),
        ("Nooooooo!", "No!"), ("Aaaaaaaaaa!", "Ah!"), ("Mmph!", "humph!"), ("Ngh...", "Nguh."),
        ("Bzzzt!", "Buzz!"),
    ]

    def test_server(self):
        for line, want in self.CASES:
            self.assertEqual(server.normalize_text_for_narration(line), want, line)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_app_says_the_same(self):
        lines = [c[0] for c in self.CASES] + StopDeadTest.LINES + ["\u2460 First."]
        self.assertEqual(app_text(lines), [server.normalize_text_for_narration(x) for x in lines])


if __name__ == "__main__":
    unittest.main()
