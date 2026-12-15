#!/usr/bin/env python3
"""
run_all.py

Runs every truth tool in this folder (team_times, verdicts, plant_lines,
queue_counts, agent_lines) from the repo root, one after another, and writes
one combined report to docs/logs/autorun-truth-<YYYY-MM-DD>.log.

Exit 1 if any tool reported a finding (its exit 1), or if a tool failed to run
(any other nonzero exit). Exit 0 only when every tool is clean.

Usage: python tools/truth/run_all.py [--root DIR] [--agent-start COMMIT]
  --root         repo to check and to write the log into (default: current directory)
  --agent-start  start commit for agent_lines.py (default: c7e63e3, as in AR.11)
"""

import datetime
import subprocess
import sys
from pathlib import Path


TOOLS_DIR = Path(__file__).resolve().parent
TOOLS = ["team_times", "verdicts", "plant_lines", "queue_counts", "agent_lines"]
DEFAULT_AGENT_START = "c7e63e3"


def ascii_only(text):
    """Escape anything outside ASCII so the Windows console can print it."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def parse_args(argv):
    root = Path.cwd()
    agent_start = DEFAULT_AGENT_START
    i = 0
    while i < len(argv):
        if argv[i] == "--root" and i + 1 < len(argv):
            root = Path(argv[i + 1])
            i += 2
        elif argv[i] == "--agent-start" and i + 1 < len(argv):
            agent_start = argv[i + 1]
            i += 2
        else:
            print(f"usage: {sys.argv[0]} [--root DIR] [--agent-start COMMIT]", file=sys.stderr)
            sys.exit(2)
    return root.resolve(), agent_start


def run_tool(name, root, agent_start):
    cmd = [sys.executable, str(TOOLS_DIR / f"{name}.py")]
    if name == "agent_lines":
        cmd.append(agent_start)
    return subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def main(argv=None):
    root, agent_start = parse_args(sys.argv[1:] if argv is None else argv)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root,
                          capture_output=True, text=True).stdout.strip()
    today = datetime.date.today().isoformat()

    lines = [
        "# Command: python3 tools/truth/run_all.py (from repo root)",
        f"# Commit: {head}",
        f"# agent_lines start commit: {agent_start}",
        "# Real output:",
    ]
    summary = []
    clean = with_findings = errors = 0

    for name in TOOLS:
        result = run_tool(name, root, agent_start)
        lines.append(f"== {name} (exit {result.returncode}) ==")
        body = (result.stdout + result.stderr).rstrip("\n")
        if body:
            lines.append(ascii_only(body))
        if result.returncode == 0:
            clean += 1
            summary.append(f"{name}: exit 0 clean")
        elif result.returncode == 1:
            with_findings += 1
            summary.append(f"{name}: exit 1 findings")
        else:
            errors += 1
            summary.append(f"{name}: exit {result.returncode} ERROR")

    lines.append("== summary ==")
    lines.extend(summary)
    lines.append(f"tools: {len(TOOLS)} clean: {clean} with_findings: {with_findings} errors: {errors}")
    exit_code = 1 if (with_findings or errors) else 0
    lines.append(f"# Exit code: {exit_code}")

    report = "\n".join(lines) + "\n"
    log = root / "docs" / "logs" / f"autorun-truth-{today}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(report, encoding="utf-8")
    print(report, end="")
    print(f"wrote {log}")
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
