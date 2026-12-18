#!/usr/bin/env python3
"""
test_queue_counts.py

Tests for queue_counts.py. Builds a temp docs/ with three queue files.
queue-right.md and queue-off.md each have three item bullets and one
"- **Add to ..." line, which is not an item. queue-right.md states 3 (correct).
queue-off.md states 4 (the plant, off by one).
queue-range.md has a range bullet "- **A2.9 to A2.13 ..." (5 items), one plain
item, and a mixed-prefix range "- **A2.20 to B2.22 ..." (counts 1): 7 in total.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).resolve().parent / "queue_counts.py"

BODY = (
    "- **A1.1 first item.** text\n"
    "- **A1.2 second item.** text\n"
    "- **F2.3 third item.** text\n"
    "- **Add to A1.1 a note that is not an item.** text\n"
)

FILES = {
    "queue-right.md": "# Queue test\n\nThe lead wrote this queue. It holds 3 items.\n\n" + BODY,
    "queue-off.md": "# Queue test\n\nThe lead wrote this queue. It holds 4 items.\n\n" + BODY,
    "queue-range.md": (
        "# Queue test\n\nThe lead wrote this queue. It holds 7 items.\n\n"
        "- **A2.9 to A2.13 W1 items 4 to 8.** text\n"
        "- **A2.14 plain item.** text\n"
        "- **A2.20 to B2.22 mixed prefixes count as one.** text\n"
    ),
}


class QueueCountsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test_queue_counts_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        docs = self.tmp / "docs"
        docs.mkdir()
        for name, text in FILES.items():
            (docs / name).write_text(text)

    def run_tool(self):
        return subprocess.run([sys.executable, str(TOOL)], cwd=self.tmp,
                              capture_output=True, text=True)

    def test_off_by_one_is_the_only_finding(self):
        result = self.run_tool()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

        lines = result.stdout.splitlines()
        findings = [l for l in lines if l.startswith("FINDING ")]
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("docs/queue-off.md", findings[0])
        self.assertIn("states 4 items, counted 3", findings[0])

        self.assertIn("docs/queue-right.md: states 3, counted 3, ok", lines)
        self.assertIn("docs/queue-range.md: states 7, counted 7, ok", lines)
        self.assertEqual(lines[-1], "findings: 1 not_checkable: 0 files: 3")


if __name__ == "__main__":
    unittest.main()
