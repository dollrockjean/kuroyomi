"""The PC voice server can stay open and answer nobody (Dec 25 2026: out of memory). The supervisor must restart it then,
and must leave a healthy, a young and an already closed one alone."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import kokoro_supervisor as ks  # noqa: E402


class Proc:
    pid = 4242

    def __init__(self, closed=False):
        self.closed = closed

    def poll(self):
        return 1 if self.closed else None


class HungServer(unittest.TestCase):
    def run_heal(self, answers, age=3600, closed=False):
        s = ks.Supervisor.__new__(ks.Supervisor)
        s.dir, s.HUNG_WAIT, s.server_proc, s.server_started = tempfile.mkdtemp(), 0, Proc(closed), time.time() - age
        left, killed = list(answers), []
        s.server_health = lambda timeout=4: left.pop(0) if left else None
        s._kill_tree = lambda pid: killed.append(pid) or True
        s.heal()
        return killed, s.server_proc

    def test_a_server_that_never_answers_is_restarted(self):
        self.assertEqual(self.run_heal([]), ([4242], None))

    def test_one_missed_answer_is_not_enough(self):
        self.assertEqual(self.run_heal([None, None, {'ok': True}])[0], [])

    def test_a_server_still_loading_is_left_alone(self):
        self.assertEqual(self.run_heal([], age=60)[0], [])

    def test_a_closed_server_is_left_to_the_normal_start(self):
        self.assertEqual(self.run_heal([], closed=True)[0], [])

    def test_a_healthy_server_is_left_alone(self):
        self.assertEqual(self.run_heal([{'ok': True}])[0], [])


if __name__ == '__main__':
    unittest.main()
