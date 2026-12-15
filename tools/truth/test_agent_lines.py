#!/usr/bin/env python3
"""
test_agent_lines.py

Tests agent_lines.py on a temporary git repository built with git init and
git commit. Git is the oracle: the expected hashes come from git rev-parse.

Plant: the commit after the start has no Agent: line and must be the only
finding. The start commit also has no Agent: line; it must NOT be reported,
because the range excludes the start commit.
Control: after the missing commit, a new commit with an Agent: line gives
zero findings and exit 0.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).resolve().parents[2] / "tools" / "truth" / "agent_lines.py"


def git(repo, *args, author="Alice"):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": f"{author.lower()}@example.com",
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": f"{author.lower()}@example.com",
    }
    result = subprocess.run(["git", *args], cwd=repo, env=env,
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit(repo, n, message, author):
    (repo / "file.txt").write_text(f"change {n}\n", encoding="utf-8")
    git(repo, "add", "file.txt", author=author)
    git(repo, "commit", "-q", "-m", message, author=author)
    return git(repo, "rev-parse", "HEAD", author=author)


def run_tool(repo, start):
    return subprocess.run(
        [sys.executable, str(TOOL), start],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


class AgentLinesTest(unittest.TestCase):

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="test_agent_lines_"))
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        git(self.repo, "init", "-q")
        # Start commit: no Agent line. Must be excluded from the report.
        self.start = commit(self.repo, 1, "Start commit without agent line", "Alice")
        # Second commit: has the Agent line.
        commit(self.repo, 2, "Second commit\n\nAgent: claude-haiku", "Bob")
        # Third commit: no Agent line. This is the plant.
        self.missing = commit(self.repo, 3, "Third commit without agent line", "Alice")

    def test_plant_commit_without_agent_line_is_the_only_finding(self):
        result = run_tool(self.repo, self.start)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        findings = [l for l in lines if " -> " in l]
        self.assertEqual(findings, [f"{self.missing[:7]} Alice -> Third commit without agent line"])
        self.assertIn("author: Alice count: 1", lines)
        self.assertNotIn("author: Bob count: 1", lines)
        self.assertIn("findings: 1 commits_checked: 2", lines)

    def test_control_all_commits_with_agent_line_exit_zero(self):
        # Control: a later commit with an Agent line, range starts after the plant.
        commit(self.repo, 4, "Fourth commit\n\nAgent: claude-haiku", "Bob")
        result = run_tool(self.repo, self.missing)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("findings: 0 commits_checked: 1", result.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
