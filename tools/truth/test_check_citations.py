#!/usr/bin/env python3
"""
test_check_citations.py

Runs tools/check-citations.py as a subprocess against a temporary tree using
its --root option. The tool is not edited and the real repo's
docs/logs/aud-citations.log is never written.

Plant: docs/guide.md cites docs/missing-target.md, which does not exist.
The tool must exit 1 and name exactly that path.
Control: the same tree with the target created must exit 0.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).resolve().parents[2] / "tools" / "check-citations.py"


def run_tool(root):
    result = subprocess.run(
        [sys.executable, str(TOOL), "--root", str(root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=root,
    )
    return result


def missing_paths(stdout):
    """Return the paths listed after 'MISSING PATHS' as '  - <path>' lines."""
    paths = []
    in_missing = False
    for line in stdout.splitlines():
        if line.startswith("MISSING PATHS"):
            in_missing = True
            continue
        if in_missing and line.startswith("  - "):
            paths.append(line[4:].strip())
    return paths


class CheckCitationsTest(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="test_check_citations_"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "guide.md").write_text(
            "# Guide\n\n"
            "Background is in docs/present-target.md.\n"
            "The build step is described in docs/missing-target.md.\n",
            encoding="utf-8",
        )
        (docs / "present-target.md").write_text("# Present\n", encoding="utf-8")

    def test_missing_cited_path_fails_and_is_named(self):
        # Plant: docs/missing-target.md is cited by guide.md but does not exist.
        result = run_tool(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(missing_paths(result.stdout), ["docs/missing-target.md"])
        self.assertIn("Missing: 1", result.stdout)
        report = (self.root / "docs" / "logs" / "aud-citations.log").read_text(encoding="utf-8")
        self.assertIn("[FAIL] docs/missing-target.md", report)
        self.assertNotIn("[FAIL] docs/present-target.md", report)

    def test_control_all_paths_present_exits_zero(self):
        # Control: create the cited target; the same tree must now pass.
        (self.root / "docs" / "missing-target.md").write_text("# Now here\n", encoding="utf-8")
        result = run_tool(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("All cited paths exist!", result.stdout)
        self.assertIn("Missing: 0", result.stdout)


if __name__ == "__main__":
    unittest.main()
