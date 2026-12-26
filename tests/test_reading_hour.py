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

    def test_changing_the_text_keeps_the_line(self):
        o = run('text')
        for step in ('before', 'bigger', 'redrawn'):
            self.assertEqual(o[step][0], 20, step)
            self.assertAlmostEqual(o[step][1], 31, delta=1, msg=step)
        self.assertEqual((o['gives'], o['top'], o['library']), (7, 0, 5000))

    def test_a_new_chapter_starts_at_its_first_line_after_a_pull(self):
        self.assertEqual(run('glide'), {'glide': 0, 'finger': 200, 'later': 300, 'wheel': 0, 'wheelAgain': 100, 'slowWheel': 0, 'longWheel': 100})

    def test_the_tap_that_opens_the_menu_does_not_close_it(self):
        self.assertEqual(run('tap'), {'opened': 1, 'sameTap': True, 'nextTap': False})

    def test_scrolling_by_itself_keeps_its_speed_on_every_screen(self):
        o = run('autoscroll')
        for hz in ('at60', 'at120', 'at240'):
            self.assertAlmostEqual(o[hz], 350, delta=2, msg=hz)
        self.assertAlmostEqual(o['fast'], 1000, delta=2)
        self.assertLess(o['afterLock'], 20)  # ten minutes with the phone locked must not skip ten minutes of text

    def test_titles_show_words_not_codes(self):
        self.assertEqual(run('titles'), {'tag': 'Vol. 1, Chap. 1: The Harbor & the Bell', 'plain': 'Tom & Jerry', 'none': '', 'same': 'A < B'})


class AddingABook(unittest.TestCase):
    def test_the_window_does_not_wait_for_the_whole_library_to_be_copied(self):
        src = text('public', 'js', 'app.js')
        upload = src[src.index('  async performUpload('):src.index('  switchView(')]
        self.assertNotIn('await this.updateDeviceMirror', upload)
        self.assertIn('loadLibrary()', upload)  # this reload saves the copy on the device


class Looks(unittest.TestCase):
    def test_stop_scrolling_button_can_be_read(self):
        rule = re.search(r'\.quick-autoscroll-stop-btn \{(.*?)\}', text('public', 'css', 'brutalist.css'), re.S).group(1)
        self.assertIn('color: #fff !important', rule)

    def test_no_menu_button_lies_over_the_bar_at_the_end_of_a_chapter(self):
        for f in (('index.html',), ('js', 'app.js'), ('css', 'brutalist.css'), ('css', 'refresh.css')):
            self.assertNotRegex(text('public', *f), 'floatingQuickMenuBtn|floating-quick-menu')

    def test_the_last_chapter_offers_no_next_button(self):
        self.assertIn("setProperty('display', 'none', 'important')", text('public', 'js', 'reader.js'))

    def test_a_note_never_blocks_the_menu_tabs(self):
        note = re.search(r'\n\.toast \{(.*?)\}', text('public', 'css', 'brutalist.css'), re.S).group(1)
        self.assertIn('pointer-events: none', note)
        self.assertIn('.drawer.master-panel.open ~ .toast-container', text('public', 'css', 'refresh.css'))

    def test_page_and_offline_copy_ask_for_the_same_files(self):
        v = re.search(r"ASSET_VERSION = '([^']+)'", text('public', 'sw.js')).group(1)
        self.assertEqual(set(re.findall(r'\.(?:js|css)\?v=([\d.]+)', text('public', 'index.html'))), {v})


if __name__ == '__main__':
    unittest.main()
