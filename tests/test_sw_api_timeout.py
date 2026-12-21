"""The service worker must not call a slow-waking host "offline" before a cold start can finish."""
import json
import os
import shutil
import subprocess
import unittest

NODE = shutil.which("node")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sw_api_timeout_harness.js")


def run(scenario):
    out = subprocess.run([NODE, HARNESS, scenario], capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ServiceWorkerApiTimeout(unittest.TestCase):
    def test_cold_start_of_60_seconds_still_gets_the_real_answer(self):
        self.assertEqual(run("cold-start")["status"], 200)

    def test_a_host_that_never_answers_ends_as_offline(self):
        self.assertEqual(run("dead-host")["status"], 503)


if __name__ == "__main__":
    unittest.main()
