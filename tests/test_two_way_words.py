"""Words said two ways: bow, resume, lead, read, wind, tear, live, wound, row, close.

two_way_words.json holds 400 sentences and what each voice is given for them. On 2026-12-26 both voices spoke
them and the sounds were checked: PC voice 0 of 400 wrong, cloud voice 0 of 60 and 1 of 100 (the two sets tried).
A rule change that alters a line here must be listened to again, and needs a new pronounce.VERSION.
"""
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools import pronounce  # noqa: E402


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class TwoWayWords(unittest.TestCase):
    def test_every_sentence_is_still_said_the_checked_way(self):
        for _w, _r, text, kokoro, edge in json.loads(read("tests", "two_way_words.json")):
            with self.subTest(text=text):
                self.assertEqual(pronounce.fix(text), kokoro)
                self.assertEqual(pronounce.fix_edge(text), edge)

    def test_the_cloud_voice_never_gets_the_accented_word(self):
        # Edge reads "résumé" as "re-zoom"; that was our own earlier fix.
        self.assertNotIn("\u00e9", pronounce.fix_edge("He slid his r\u00e9sum\u00e9 across the desk."))

    def test_the_phone_forgets_clips_made_by_older_rules(self):
        js = read("public", "js", "tts.js")
        self.assertIn("SPEECH_RULES: '%s'" % pronounce.VERSION, js)
        pattern = re.search(r"TWO_WAY_WORDS: /(.+)/i,", js).group(1)
        rx = re.compile(pattern, re.I)
        for word in pronounce.WORDS | {"r\u00e9sum\u00e9", "Bow"}:
            self.assertTrue(rx.search("The %s." % word), word)
        self.assertFalse(rx.search("She crossed the elbow room in silence."))


class PhoneShell(unittest.TestCase):
    def test_no_script_changes_the_status_bar_style(self):
        # black-translucent makes iOS 26 and newer blur the top of the app whatever the page does
        html = read("public", "index.html")
        self.assertIn('name="apple-mobile-web-app-status-bar-style" content="default"', html)
        self.assertEqual(html.count("apple-mobile-web-app-status-bar-style"), 1)

    def test_the_strip_under_the_clock_cannot_collapse(self):
        css = read("public", "css", "brutalist.css")
        # over 10px on a new icon, and past the blur (105px) on an icon added with the old style
        self.assertIn("--safe-top: max(12px, calc(env(safe-area-inset-top) + clamp(0px, env(safe-area-inset-top) * 100, 44px)))", css)
        self.assertIn(":root.ios-app.ios-full { --safe-top: max(106px,", css)
        self.assertIn("if (navigator.standalone) document.documentElement.classList.add('ios-app')", read("public", "index.html"))
        bar = css.split(".reader-top-bar {", 1)[1].split("}", 1)[0]
        self.assertNotIn("backdrop-filter", bar)

    def test_the_whole_build_number_is_shown(self):
        js = read("public", "js", "app.js")
        self.assertIn("`Version ${build}`", js)
        self.assertIn("data-app-version", read("public", "index.html"))

    def test_the_app_looks_for_a_new_build_on_every_way_back(self):
        js = read("public", "js", "app.js")
        self.assertIn("updateViaCache: 'none'", js)
        for event in ("pageshow", "online"):
            self.assertIn("window.addEventListener('%s'" % event, js)
        self.assertNotIn("getItem('byob_rescued')", js)


if __name__ == "__main__":
    unittest.main()
