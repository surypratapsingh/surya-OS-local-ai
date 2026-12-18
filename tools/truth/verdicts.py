#!/usr/bin/env python3
"""
verdicts.py

For every file in docs/reviews/, print its name, its last line that starts
with VERDICT, and the UTC date of its last commit (from git log).
A file with no VERDICT line is a finding. Exit 0 when there are no findings,
1 when there are.
"""

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


REVIEWS_DIR = Path("docs/reviews")


def ascii_only(text):
    """Escape anything outside ASCII so the Windows console can print it."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def last_verdict(path):
    """Return the last line of the file that starts with VERDICT, or None."""
    found = None
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("VERDICT"):
                found = line.rstrip("\r\n")
    return found


def last_commit_date(path):
    """UTC date (YYYY-MM-DD) of the last commit that touched path, via git."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%ct", "--", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    ts = result.stdout.strip()
    if not ts:
        return "uncommitted"
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def main():
    if not REVIEWS_DIR.is_dir():
        print(f"Error: {REVIEWS_DIR} not found", file=sys.stderr)
        sys.exit(1)

    findings = 0
    files = sorted(p for p in REVIEWS_DIR.iterdir() if p.is_file())
    for path in files:
        verdict = last_verdict(path)
        date = last_commit_date(path)
        if verdict is None:
            findings += 1
            print(f"FINDING {ascii_only(str(path))} | last commit {date} | NO VERDICT LINE")
        else:
            print(f"{ascii_only(str(path))} | last commit {date} | {ascii_only(verdict)}")

    print(f"findings: {findings} files: {len(files)}")
    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
