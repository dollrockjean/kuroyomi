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


if __name__ == "__main__":
    unittest.main()
