"""The service worker must not delete the last good offline copy when this build's pre-cache failed."""
import json
import os
import shutil
import subprocess
import unittest

NODE = shutil.which("node")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sw_activate_harness.js")


def run(scenario):
    out = subprocess.run([NODE, HARNESS, scenario], capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ServiceWorkerActivate(unittest.TestCase):
    def test_failed_precache_keeps_the_old_cache(self):
        caches = run("precache-fails")["caches"]
        self.assertIn("byob-v1.0", caches)

    def test_good_precache_purges_old_caches(self):
        caches = run("precache-ok")["caches"]
        self.assertNotIn("byob-v1.0", caches)
        self.assertEqual(len(caches), 1)


if __name__ == "__main__":
    unittest.main()
