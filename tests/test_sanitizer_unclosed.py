import unittest

from html_sanitizer import sanitize_html


class UnclosedDropElementTests(unittest.TestCase):
    def test_unclosed_keeps_following_text(self):
        for tag in ("iframe", "select", "title", "textarea"):
            with self.subTest(tag=tag):
                out = sanitize_html(f"<p>Before</p><{tag}><p>Real text</p>")
                self.assertIn("Before", out)
                self.assertIn("Real text", out)
                self.assertNotIn(tag, out)

    def test_closed_still_dropped(self):
        for tag in ("iframe", "select", "title", "textarea"):
            with self.subTest(tag=tag):
                out = sanitize_html(f"<{tag}>hidden</{tag}><p>Real text</p>")
                self.assertNotIn("hidden", out)
                self.assertIn("Real text", out)

    def test_script_style_unchanged(self):
        for tag in ("script", "style"):
            with self.subTest(tag=tag):
                out = sanitize_html(f"<p>a</p><{tag}>secret()<p>Real text</p>")
                self.assertNotIn("secret", out)
                self.assertNotIn("Real text", out)

    def test_no_tag_injection(self):
        out = sanitize_html("<textarea><script>alert(1)</script><p>ok</p>")
        self.assertNotIn("<script", out)
        self.assertNotIn("<textarea", out)
        self.assertNotIn("(1)</script", out)  # only escaped text may remain
        out = sanitize_html("<iframe>&lt;b&gt;<img src=x onerror=alert(1)>")
        self.assertNotIn("<img", out)
        self.assertNotIn("<iframe", out)
    def test_recovered_text_is_real_html(self):
        for tag in ("iframe", "select", "title", "textarea"):
            with self.subTest(tag=tag):
                out = sanitize_html(f"<{tag}>x<p>Real &amp; text</p><p>Two</p>")
                self.assertIn("<p>Real &amp; text</p>", out)
                self.assertIn("<p>Two</p>", out)
                self.assertNotIn("&lt;p&gt;", out)
                self.assertNotIn("&amp;amp;", out)
                self.assertNotIn(tag, out)

    def test_recovered_multiline_start_tag(self):
        out = sanitize_html("<p>a</p>\n<textarea\nname=x>\nhi<p>Two</p>")
        self.assertEqual(out, "<p>a</p>\n\nhi<p>Two</p>")

    def test_deeply_nested_unclosed(self):
        import time
        start = time.time()
        out = sanitize_html("<textarea>" * 200 + "deep text<p>end</p>")
        self.assertLess(time.time() - start, 5)
        self.assertNotIn("<textarea", out)
        self.assertIn("deep text", out)
        self.assertNotIn("<script", sanitize_html("<textarea>" * 200 + "<script>x</script>"))

    def test_recovered_event_handlers_removed(self):
        out = sanitize_html("<textarea><img src=x onerror=alert(1)>")
        self.assertNotIn("onerror", out)
        out = sanitize_html("<title><img src='https://a/b.png' onerror=alert(1)><p>ok</p>")
        self.assertNotIn("onerror", out)
        self.assertIn("<p>ok</p>", out)


class RecoveryCapAndCost(unittest.TestCase):
    def test_cap_remainder_is_not_double_escaped(self):
        out = sanitize_html("<title>" * 80 + "AT&T &mdash; done")
        self.assertNotIn("&amp;amp;", out)
        self.assertNotIn("&amp;mdash;", out)
        self.assertNotIn("<title", out.lower())
        self.assertIn("AT&amp;T", out)

    def test_many_unclosed_tags_before_a_big_chapter_stay_cheap(self):
        import time
        big = "<title>" * 60 + ("<p>word word word</p>\n" * 40000)
        t0 = time.time()
        out = sanitize_html(big)
        self.assertLess(time.time() - t0, 20)
        self.assertNotIn("<title", out.lower())
        self.assertIn("word word word", out)


if __name__ == "__main__":
    unittest.main()
