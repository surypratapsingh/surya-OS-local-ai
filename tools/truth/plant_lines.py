#!/usr/bin/env python3
"""
plant_lines.py

Checks rule 15 of docs/queue-2026-11-06b.md on the review logs in docs/reviews/.
A plant line looks like "P<n> <change> -> CAUGHT by <test>" or
"P<n> <change> -> MISSED". Rule 15 says a review ends VERDICT: FAIL only if a
plant is missed, a claim is false, or an AGENTS.md invariant breaks.

Findings:
  - last VERDICT is FAIL, the log has plant lines, none of them is MISSED, and
    the verdict line does not name a false claim or an invariant;
  - last VERDICT is PASS and the log has at least one MISSED plant line.
Only logs with at least one plant line are checked; the others are skipped and
counted. A log whose last VERDICT is neither PASS nor FAIL is not checkable.
Exit 0 when there are no findings, 1 when there are.
"""

import re
import sys
from pathlib import Path


REVIEWS_DIR = Path("docs/reviews")

# Optional one-token prefix (e.g. "E4-", "Metamorph", "A3.13"), then P<n>.
PLANT_RE = re.compile(r"^\s*(?:\S+\s+)?\S*P\d+\s.*->\s*(CAUGHT|MISSED)\b")
VERDICT_RE = re.compile(r"^VERDICT:\s*(PASS|FAIL)\b")
EXEMPT_RE = re.compile(r"false claim|claim.*\bfalse\b|invariant", re.IGNORECASE)


def ascii_only(text):
    """Escape anything outside ASCII so the Windows console can print it."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def analyse(path):
    """Return (plants, verdict_no, verdict_line, verdict_word) for one log."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    plants = []
    last_verdict_line = None
    for number, line in enumerate(lines, 1):
        m = PLANT_RE.match(line)
        if m:
            plants.append((number, m.group(1)))
        if line.startswith("VERDICT"):
            last_verdict_line = (number, line)
    if last_verdict_line is None:
        return plants, None, None, None
    number, line = last_verdict_line
    m = VERDICT_RE.match(line)
    word = m.group(1) if m else None
    return plants, number, line, word


def main():
    if not REVIEWS_DIR.is_dir():
        print(f"Error: {REVIEWS_DIR} not found", file=sys.stderr)
        sys.exit(1)

    findings = []
    not_checkable = []
    skipped = 0
    checked = 0

    for path in sorted(REVIEWS_DIR.glob("*.log")):
        plants, vno, vline, word = analyse(path)
        if not plants:
            skipped += 1
            continue
        if word is None:
            not_checkable.append(f"NOT_CHECKABLE {ascii_only(str(path))}: no PASS or FAIL VERDICT line")
            continue
        checked += 1
        missed = [n for n, result in plants if result == "MISSED"]
        name = ascii_only(str(path))
        shown = ascii_only(vline)

        if word == "FAIL" and not missed and not EXEMPT_RE.search(vline):
            findings.append(
                f"FINDING {name}:{vno}: VERDICT FAIL but none of the "
                f"{len(plants)} plant lines is MISSED and the line names no false "
                f"claim or invariant -> {shown}")
        if word == "PASS" and missed:
            findings.append(
                f"FINDING {name}:{vno}: VERDICT PASS but {len(missed)} plant line(s) "
                f"MISSED, first at line {missed[0]} -> {shown}")

    for line in not_checkable:
        print(line)
    for line in findings:
        print(line)
    print(f"skipped (no rule-15 plant line): {skipped}")
    print(f"checked: {checked} not_checkable: {len(not_checkable)} findings: {len(findings)}")
    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
