#!/usr/bin/env python3
"""
queue_counts.py

Each docs/queue-*.md file states its item count in its first lines, for
example "It holds 44 items". This tool counts its item bullets (lines that
start with "- **", then a chat letter and an item number, such as "- **A2.19")
and reports a file whose stated count is not the counted one.
A file with no stated count in its first 5 lines is not checkable.
Exit 0 when there are no findings, 1 when there are.
"""

import re
import sys
from pathlib import Path


QUEUE_DIR = Path("docs")
STATED_RE = re.compile(r"\bholds (\d+) items\b")
ITEM_RE = re.compile(r"^- \*\*[A-Z]\d+\.\d+")
# A range bullet such as "- **A2.9 to A2.13 W1 items 4 to 8**" covers 13-9+1 items.
RANGE_RE = re.compile(r"^- \*\*([A-Z]\d+)\.(\d+) to ([A-Z]\d+)\.(\d+)")
HEADER_LINES = 5


def ascii_only(text):
    """Escape anything outside ASCII so the Windows console can print it."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def items_in_line(line):
    """Return how many items a bullet holds: 0 if not an item, a range's size, else 1."""
    if not ITEM_RE.match(line):
        return 0
    m = RANGE_RE.match(line)
    # Same letter+chat prefix on both sides, and end not before start. Anything else is 1.
    if m and m.group(1) == m.group(3) and int(m.group(4)) >= int(m.group(2)):
        return int(m.group(4)) - int(m.group(2)) + 1
    return 1


def main():
    if not QUEUE_DIR.is_dir():
        print(f"Error: {QUEUE_DIR} not found", file=sys.stderr)
        sys.exit(1)

    findings = 0
    not_checkable = 0
    files = sorted(QUEUE_DIR.glob("queue-*.md"))
    for path in files:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        counted = sum(items_in_line(line) for line in lines)
        stated = None
        for line in lines[:HEADER_LINES]:
            m = STATED_RE.search(line)
            if m:
                stated = int(m.group(1))
                break

        name = ascii_only(str(path))
        if stated is None:
            not_checkable += 1
            print(f"NOT_CHECKABLE {name}: no stated count in first {HEADER_LINES} lines "
                  f"(counted {counted})")
        elif stated != counted:
            findings += 1
            print(f"FINDING {name}: states {stated} items, counted {counted}")
        else:
            print(f"{name}: states {stated}, counted {counted}, ok")

    print(f"findings: {findings} not_checkable: {not_checkable} files: {len(files)}")
    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
