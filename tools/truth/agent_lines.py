#!/usr/bin/env python3
"""
agent_lines.py

List every non-merge commit reachable from HEAD but not from a start commit
whose message has no line starting with "Agent:", then count them per author
name. The start commit itself is excluded.

Usage:
    python tools/truth/agent_lines.py <start-commit>

Output: one line per commit without an Agent: line, one count line per author,
then a final count line. Exit 0 when there are no findings, 1 otherwise.
"""

import subprocess
import sys
from collections import Counter


FIELD = "\x1f"
RECORD = "\x1e"


def ascii_text(text):
    return text.encode("ascii", "backslashreplace").decode("ascii")


def git(args):
    result = subprocess.run(
        ["git"] + args,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        print(ascii_text(f"git {' '.join(args)} failed: {result.stderr.strip()}"), file=sys.stderr)
        sys.exit(1)
    return result.stdout


def commits_since(start):
    """Return (checked, findings): non-merge commits since start, and those with no Agent: line."""
    out = git([
        "log", "--no-merges",
        f"--format=%H{FIELD}%an{FIELD}%s{FIELD}%B{RECORD}",
        f"{start}..HEAD",
    ])
    checked = 0
    findings = []
    for record in out.split(RECORD):
        if not record.strip():
            continue
        commit, author, subject, body = record.strip("\n").split(FIELD, 3)
        checked += 1
        if not any(line.startswith("Agent:") for line in body.splitlines()):
            findings.append((commit, author, subject))
    return checked, findings


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python tools/truth/agent_lines.py <start-commit>", file=sys.stderr)
        sys.exit(1)
    start = argv[0]
    git(["rev-parse", "--verify", "--quiet", f"{start}^{{commit}}"])

    checked, findings = commits_since(start)

    for commit, author, subject in findings:
        print(ascii_text(f"{commit[:7]} {author} -> {subject}"))

    counts = Counter(author for _, author, _ in findings)
    for author in sorted(counts, key=lambda a: (-counts[a], a)):
        print(ascii_text(f"author: {author} count: {counts[author]}"))

    print(f"findings: {len(findings)} commits_checked: {checked}")
    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
