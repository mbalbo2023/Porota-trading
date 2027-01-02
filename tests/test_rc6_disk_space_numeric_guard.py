"""Disk admission must not treat malformed or partial observations as green."""
import math
from pathlib import Path
import subprocess
import sys
import unittest

from scripts.rc6_disk_space_guard import evaluate, load_policy, required_pretransfer_free

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / 'ops/policy/rc6-disk-housekeeping-v1.json'

class DiskNumericGuard(unittest.TestCase):
    def test_invalid_artifact_sizes(self):
        policy = load_policy(POLICY_PATH)
        for invalid in (-1, 1.9, True, '5'):
            for slot in range(3):
                with self.subTest(invalid=invalid, slot=slot):
                    sizes = [20, 30, 40]
                    sizes[slot] = invalid
                    with self.assertRaises(ValueError):
                        required_pretransfer_free(*sizes, policy)
        self.assertEqual(required_pretransfer_free(414838735, 1174520298, 1490200, policy),
                         4914343379)

    def test_invalid_observations(self):
        policy = load_policy(POLICY_PATH)
        for values in [(10,-1,10),(10,math.inf,10),(10,101,10),(10,math.nan,10),
                       (True,99,1),(1.9,99,1),(10,99,-1),(10,99,True)]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                evaluate(*values, policy)
        self.assertTrue(evaluate(2147483648,10.0,2147483648,policy)[0])
        self.assertFalse(evaluate(2147483647,89.56,2147483648,policy)[0])

    def test_cli_partial_is_red_and_no_metrics_retains_calculator(self):
        args = [sys.executable,str(ROOT/'scripts/rc6_disk_space_guard.py'),
                '--policy',str(POLICY_PATH),'--image-tar-bytes','1',
                '--image-unpacked-bytes','1','--bundle-bytes','1','--json']
        for metrics in (['--available-bytes','99999999999'],
                        ['--inode-free-percent','80'],
                        ['--available-bytes','99999999999','--inode-free-percent','inf']):
            with self.subTest(metrics=metrics):
                result=subprocess.run(args+metrics,capture_output=True,text=True,timeout=10)
                self.assertEqual(result.returncode,42,result.stdout+result.stderr)
                self.assertIn('"status": "RED"',result.stdout)
        result=subprocess.run(args,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0)
        self.assertIn('RC6_DISK_REQUIRED_PRETRANSFER_FREE=',result.stdout)
        self.assertNotIn('GREEN',result.stdout)

if __name__ == '__main__':
    unittest.main()
