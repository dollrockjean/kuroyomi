import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import pronounce


class Homographs(unittest.TestCase):
    def test_cases(self):
        f = pronounce.fix
        self.assertIn("led", f("The pipe was made of lead."))
        self.assertIn("lead the way", f("She will lead the way."))
        self.assertIn("red", f("She read it yesterday."))
        self.assertNotIn("red", f("I read books every day."))
        self.assertIn("mynute details", f("The minute details."))
        self.assertIn("a minute", f("Wait a minute."))
        self.assertIn("bas fish", f("A bass fish."))

    def test_studio_lab_line(self):
        # Rocco's Studio Voice Lab line: every homograph spelled one way only, decided per sentence.
        line = ("The pipe was made of lead. She will lead the way. Wait a minute, those minute cracks "
                "matter. He had to wind the clock while the wind howled. She read it yesterday, but I "
                "read every day. He caught a bass fish and played bass.")
        log = []
        out = pronounce.fix(line, mode="studio", log=log)
        self.assertEqual(out, "The pipe was made of led. She will leed the way. Wait a minute, those "
                              "my-noot cracks matter. He had to wined the clock while the wind howled. "
                              "She red it yesterday, but I reed every day. He caught a bass fish and "
                              "played base.")
        self.assertEqual(log, [("lead", "led"), ("lead", "leed"), ("minute", "my-noot"), ("wind", "wined"),
                               ("read", "red"), ("read", "reed"), ("bass", "bass"), ("bass", "base")])

    def test_studio_keeps_kokoro_unchanged(self):
        # Kokoro still only gets the unusual reading respelled.
        self.assertEqual(pronounce.fix("She will lead the way."), "She will lead the way.")
        self.assertEqual(pronounce.fix("She will lead the way.", mode="studio"), "She will leed the way.")


if __name__ == "__main__":
    unittest.main()
