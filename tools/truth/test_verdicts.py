#!/usr/bin/env python3
"""
test_verdicts.py

Tests for verdicts.py. Builds a temp git repo with three review logs in
docs/reviews/, one of them without a VERDICT line (the plant), and runs the
tool as a subprocess from that repo. The commit date is fixed with
GIT_COMMITTER_DATE, so the expected date is known without the tool.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).resolve().parent / "verdicts.py"
COMMIT_DATE = "2026-11-06 10:00:00 +0000"


class VerdictsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test_verdicts_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.git("init", "-q")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.com")

        reviews = self.tmp / "docs" / "reviews"
        reviews.mkdir(parents=True)
        # Two verdict lines in a-claude.log: the last one must be reported.
        (reviews / "a-claude.log").write_text(
            "review of abc\nVERDICT: FAIL (old)\nfix\nVERDICT: PASS (re-check)\n")
        (reviews / "b-freebuff.log").write_text("review of def\nVERDICT: FAIL (F1)\n")
        # Plant: no line starts with VERDICT, so this file must be a finding.
        (reviews / "c-antigravity.log").write_text("review of ghi\nno decision written\n")

        self.git("add", "docs/reviews")
        self.git("commit", "-q", "-m", "Add three review logs", date=COMMIT_DATE)

    def git(self, *args, date=None):
        env = dict(os.environ)
        if date:
            env["GIT_COMMITTER_DATE"] = date
            env["GIT_AUTHOR_DATE"] = date
        return subprocess.run(["git", *args], cwd=self.tmp, check=True,
                              capture_output=True, text=True, env=env)

    def run_tool(self):
        return subprocess.run([sys.executable, str(TOOL)], cwd=self.tmp,
                              capture_output=True, text=True)

    def test_plant_without_verdict_is_the_only_finding(self):
        result = self.run_tool()
        self.assertEqual(result.returncode, 1, result.stderr)

        lines = result.stdout.splitlines()
        findings = [l for l in lines if l.startswith("FINDING ")]
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("c-antigravity.log", findings[0])
        self.assertIn("NO VERDICT LINE", findings[0])
        self.assertEqual(lines[-1], "findings: 1 files: 3")

    def test_last_verdict_and_commit_date_are_printed(self):
        result = self.run_tool()
        lines = result.stdout.splitlines()
        a_line = [l for l in lines if l.startswith("docs/reviews/a-claude.log ")]
        self.assertEqual(len(a_line), 1, lines)
        self.assertIn("last commit 2026-11-06", a_line[0])
        self.assertIn("VERDICT: PASS (re-check)", a_line[0])
        self.assertNotIn("VERDICT: FAIL (old)", a_line[0])

    def test_clean_tree_exits_zero(self):
        (self.tmp / "docs" / "reviews" / "c-antigravity.log").write_text(
            "VERDICT: PASS\n")
        self.git("add", "docs/reviews")
        self.git("commit", "-q", "-m", "Give c a verdict", date=COMMIT_DATE)
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], "findings: 0 files: 3")


if __name__ == "__main__":
    unittest.main()
