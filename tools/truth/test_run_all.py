#!/usr/bin/env python3
"""
test_run_all.py

Tests for run_all.py. Builds one temp git repo with a plant for each of the
five tools: a queue file whose count is off by one (queue_counts), a review
log with no VERDICT line (verdicts), a PASS with a MISSED plant and a FAIL with
every plant caught (plant_lines), a team message stamped months off its commit
(team_times), and a commit after the start with no Agent: line (agent_lines).

The fixtures are reused by importing the other test modules, not copied:
test_agent_lines.git/commit build the repo, test_queue_counts.FILES and
test_plant_lines.LOGS hold the plant files. The expected commit is read from git.
"""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
TOOL = HERE / "run_all.py"


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_test = load_module("test_agent_lines", "test_agent_lines.py")
queue_test = load_module("test_queue_counts", "test_queue_counts.py")
plant_test = load_module("test_plant_lines", "test_plant_lines.py")


class RunAllTest(unittest.TestCase):

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="test_run_all_"))
        self.addCleanup(shutil.rmtree, self.repo, True)
        agent_test.git(self.repo, "init", "-q")

        docs = self.repo / "docs"
        reviews = docs / "reviews"
        reviews.mkdir(parents=True)
        for name, text in queue_test.FILES.items():
            (docs / name).write_text(text)
        for name, text in plant_test.LOGS.items():
            (reviews / name).write_text(text)
        # Plant for verdicts: a review log with no VERDICT line.
        (reviews / "c-antigravity.log").write_text("review of ghi\nno decision written\n")
        # Plant for team_times: stated 2026-11-06, committed now, far more than 30 minutes off.
        (docs / "team.md").write_text(
            "# Team board\n\n- 2026-11-06 10:00 UTC agent1 to agent2: stamped months off\n")
        agent_test.git(self.repo, "add", "-A")
        agent_test.git(self.repo, "commit", "-q", "-m", "Start: fixtures for run_all")
        self.start = agent_test.git(self.repo, "rev-parse", "HEAD")

        # Plant for agent_lines: a commit after the start with no Agent: line.
        agent_test.commit(self.repo, 1, "Plain commit with no agent line", "Alice")

    def run_tool(self):
        return subprocess.run(
            [sys.executable, str(TOOL), "--root", str(self.repo), "--agent-start", self.start],
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_each_plant_is_reported_and_exit_is_1(self):
        result = self.run_tool()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        out = result.stdout

        self.assertIn("FINDING docs/queue-off.md: states 4 items, counted 3", out)
        self.assertIn("FINDING docs/reviews/c-antigravity.log", out)
        self.assertIn("docs/team.md:3: stated 2026-11-06 10:00 UTC", out)
        self.assertIn("Plain commit with no agent line", out)
        self.assertIn("VERDICT PASS but 1 plant line(s) MISSED", out)
        self.assertIn("tools: 5 clean: 0 with_findings: 5 errors: 0", out)

    def test_log_is_written_with_the_real_commit(self):
        self.run_tool()
        logs = sorted((self.repo / "docs" / "logs").glob("autorun-truth-*.log"))
        self.assertEqual(len(logs), 1)
        text = logs[0].read_text(encoding="utf-8")

        head = agent_test.git(self.repo, "rev-parse", "--short", "HEAD")
        self.assertIn(f"# Commit: {head}", text)
        for name in ("team_times", "verdicts", "plant_lines", "queue_counts", "agent_lines"):
            self.assertIn(f"== {name} (exit 1) ==", text)
        self.assertIn("# Exit code: 1", text)


if __name__ == "__main__":
    unittest.main()
