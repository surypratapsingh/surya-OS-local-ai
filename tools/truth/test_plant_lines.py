#!/usr/bin/env python3
"""
test_plant_lines.py

Tests for plant_lines.py. Builds a temp docs/reviews/ with four logs covering
a correct PASS, a correct FAIL, a FAIL with every plant caught (the plant) and
a PASS with a missed plant (the plant), plus a log with no plant line and a
FAIL whose verdict names a false claim. Runs the tool from that directory.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).resolve().parent / "plant_lines.py"

LOGS = {
    # 1. correct PASS: every plant caught
    "ok_pass.log": "P1 drop the guard -> CAUGHT by test_guard\n"
                   "P2 widen the check -> CAUGHT by test_check\n"
                   "VERDICT: PASS\n",
    # 2. correct FAIL: one plant missed
    "ok_fail.log": "P1 drop the guard -> CAUGHT by test_guard\n"
                   "P2 skip the compare -> MISSED\n"
                   "VERDICT: FAIL (F1: P2 missed)\n",
    # 3. plant: FAIL although every plant is caught, and no false claim named
    "bad_fail.log": "P1 drop the guard -> CAUGHT by test_guard\n"
                    "P2 widen the check -> CAUGHT by test_check\n"
                    "VERDICT: FAIL (F1)\n",
    # 4. plant: PASS although a plant is missed
    "bad_pass.log": "P1 drop the guard -> CAUGHT by test_guard\n"
                    "P2 skip the compare -> MISSED\n"
                    "VERDICT: PASS\n",
    # exempt: FAIL with every plant caught, because the verdict names a false claim
    "exempt_fail.log": "P1 drop the guard -> CAUGHT by test_guard\n"
                       "VERDICT: FAIL (F1: the Verified claim in the README is false)\n",
    # no rule-15 plant line: skipped, not checked
    "no_plants.log": "A plain review with no plant lines.\nVERDICT: PASS\n",
}


class PlantLinesTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test_plant_lines_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        reviews = self.tmp / "docs" / "reviews"
        reviews.mkdir(parents=True)
        for name, text in LOGS.items():
            (reviews / name).write_text(text)

    def run_tool(self):
        return subprocess.run([sys.executable, str(TOOL)], cwd=self.tmp,
                              capture_output=True, text=True)

    def test_only_the_two_plants_are_findings(self):
        result = self.run_tool()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

        findings = [l for l in result.stdout.splitlines() if l.startswith("FINDING ")]
        self.assertEqual(len(findings), 2, findings)
        self.assertTrue(any("bad_fail.log" in f for f in findings), findings)
        self.assertTrue(any("bad_pass.log" in f for f in findings), findings)
        self.assertFalse(any("ok_" in f or "exempt_" in f for f in findings), findings)

        self.assertIn("skipped (no rule-15 plant line): 1", result.stdout)
        self.assertIn("checked: 5 not_checkable: 0 findings: 2", result.stdout)


if __name__ == "__main__":
    unittest.main()
