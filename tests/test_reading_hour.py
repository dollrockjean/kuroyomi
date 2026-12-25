"""What an hour of reading on a phone and a PC at once found broken (2026-12-25)."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def run(scenario):
    r = subprocess.run(['node', os.path.join(ROOT, 'tests', 'reading_hour_harness.js'), scenario], capture_output=True, text=True, encoding='utf-8', timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


def text(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


class TwoDevicesAtOnce(unittest.TestCase):
    def test_server_keeps_a_long_waiting_line(self):
        # Python's own default of 5 turned scripts away when a phone and a PC opened the app together
        import server
        self.assertGreaterEqual(server.ThreadedHTTPServer.request_queue_size, 64)


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class Reading(unittest.TestCase):
    def test_turning_the_phone_keeps_the_paragraph(self):
        o = run('turn')
        self.assertNotEqual(o['wrapped'], o['before'])  # without help the page would be elsewhere
        self.assertEqual((o['before'], o['sideways'], o['back']), (20, 20, 20))
        self.assertAlmostEqual(o['y'], 6090, delta=6)
        self.assertEqual(o['barSlide'], 3000)  # the address bar sliding away must not move the page

    def test_the_tap_that_opens_the_menu_does_not_close_it(self):
        self.assertEqual(run('tap'), {'opened': 1, 'sameTap': True, 'nextTap': False})

    def test_titles_show_words_not_codes(self):
        self.assertEqual(run('titles'), {'tag': 'Vol. 1, Chap. 1: The Harbor & the Bell', 'plain': 'Tom & Jerry', 'none': '', 'same': 'A < B'})


class Looks(unittest.TestCase):
    def test_stop_scrolling_button_can_be_read(self):
        rule = re.search(r'\.quick-autoscroll-stop-btn \{(.*?)\}', text('public', 'css', 'brutalist.css'), re.S).group(1)
        self.assertIn('color: #fff !important', rule)

    def test_page_and_offline_copy_ask_for_the_same_files(self):
        v = re.search(r"ASSET_VERSION = '([^']+)'", text('public', 'sw.js')).group(1)
        self.assertEqual(set(re.findall(r'\.(?:js|css)\?v=([\d.]+)', text('public', 'index.html'))), {v})


if __name__ == '__main__':
    unittest.main()
