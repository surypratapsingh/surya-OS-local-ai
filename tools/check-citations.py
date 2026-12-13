#!/usr/bin/env python3
"""
check-citations.py — stdlib-only citation path validator

Finds repo paths cited in docs/, README.md, plan.md and source comments
(kernel/src/, mathd/src/), and fails when any cited path does not exist.

Usage:
    python tools/check-citations.py [--root PATH]

Output:
    - Prints summary to stdout
    - Writes full report to docs/logs/aud-citations.log
    - Exits non-zero if any cited path is missing

This script uses only Python stdlib (argparse, datetime, re, sys).
"""

import argparse
import datetime
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
DOCS_DIR = REPO_ROOT / "docs"
README = REPO_ROOT / "README.md"
PLAN = REPO_ROOT / "plan.md"

# Log output file
OUTPUT_LOG = REPO_ROOT / "docs" / "logs" / "aud-citations.log"

_PLANT_LINE_PATTERNS = (
    re.compile(r"^\s*(?:-\s*P\d+|Plant\s+P\d+)\b"),
    re.compile(r"^\s*\$\s*edit:"),
    re.compile(r"^\s*-\s*docs/does-not-exist-"),
    re.compile(r"(?:Running|panicked at)\s+tests[/\\][^\s:]*plant[^\s:]*\.rs\b"),
)


def is_plant_probe_line(line):
    """Return True for review/plant-log lines that describe synthetic plant probes."""
    if "(scratch only" in line:
        return True
    return any(p.search(line) for p in _PLANT_LINE_PATTERNS)


def find_citations_in_file(filepath, patterns, skip_plant_lines=False):
    """Find all path citations in a file matching the given patterns."""
    citations = []
    try:
        with open(filepath, "r", encoding="utf8", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return citations

    if skip_plant_lines:
        content = "\n".join(line for line in lines if not is_plant_probe_line(line))
    else:
        content = "\n".join(lines)

    for pattern in patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            # Normalize the match - strip whitespace, remove surrounding quotes/backticks
            cleaned = match.strip().strip('`').strip('"').strip("'").strip()
            if cleaned:
                citations.append(cleaned)
    return citations


def is_valid_path_citation(text):
    """Check if the text looks like a valid repo path citation (has directory prefix)."""
    # Must contain a directory separator or be a known short path
    # Reject bare extensions or single identifiers
    if re.match(r'^[A-Za-z0-9]+$', text):
        # Single word - could be an extension or identifier, reject unless it's a known short path
        # Known single-word paths that are valid: tools, kernel, docs, mathd (as prefixes)
        # But bare "md", "py", "rs", "log" as standalone should be rejected
        return text not in {"md", "py", "rs", "log", "sh", "cfg", "toml"}
    if "/" in text or "\\" in text or text.startswith((".", "/")):
        return True
    return False


def extract_paths_from_docs():
    """Extract all file paths cited in docs/ markdown and log files."""
    paths = set()
    # Pattern: docs/<path> or tests/<path> (not prefixed by mathd/ or novacore/)
    docs_patterns = [
        re.compile(r"(?<![A-Za-z0-9_./\\-])(?:docs|tests)[/\\][a-zA-Z0-9_./-]+/(?:\w+\.(?:log|md|py|rs|jsonl|json|sh))\b"),
        re.compile(r"(?<![A-Za-z0-9_./\\-])(?:docs|tests)[/\\][a-zA-Z0-9_./-]+\.(?:log|md|py|rs|jsonl|json|sh)\b"),
    ]

    for item in DOCS_DIR.rglob("*.md"):
        skip_plants = "reviews" in item.parts or item.name == "team.md"
        citations = find_citations_in_file(item, docs_patterns, skip_plant_lines=skip_plants)
        for c in citations:
            norm = c.replace("\\", "/")
            if is_valid_path_citation(norm):
                paths.add(norm)

    # Also check .log files in docs/ (excluding our own generated output log)
    output_resolved = OUTPUT_LOG.resolve()
    for item in DOCS_DIR.rglob("*.log"):
        if item.resolve() == output_resolved:
            continue
        skip_plants = "reviews" in item.parts or "plant" in item.name.lower()
        citations = find_citations_in_file(item, docs_patterns, skip_plant_lines=skip_plants)
        for c in citations:
            norm = c.replace("\\", "/")
            if is_valid_path_citation(norm):
                paths.add(norm)

    return paths


def extract_paths_from_readme():
    """Extract file paths cited in README.md."""
    paths = set()
    readme_patterns = [
        re.compile(r"(?<![A-Za-z0-9_./\\-])(?:docs|tools|kernel|mathd|tests|build)/[a-zA-Z0-9_./-]+\.(?:log|md|py|rs|jsonl|json|sh|cfg|toml|hdd)\b"),
        re.compile(r"`(?:docs|tools|kernel|mathd|tests|build)/[a-zA-Z0-9_./-]+\.(?:log|md|py|rs|jsonl|json|sh)`"),
    ]

    citations = find_citations_in_file(README, readme_patterns)
    for c in citations:
        if is_valid_path_citation(c):
            paths.add(c)

    return paths


def extract_paths_from_plan():
    """Extract file paths cited in plan.md."""
    paths = set()
    plan_patterns = [
        re.compile(r"(?<![A-Za-z0-9_./\\-])(?:docs|tools|kernel|mathd|tests|build)/[a-zA-Z0-9_./-]+\.(?:log|md|py|rs|jsonl|json|sh|cfg|toml|hdd)\b"),
        re.compile(r"`(?:docs|tools|kernel|mathd|tests|build)/[a-zA-Z0-9_./-]+\.(?:log|md|py|rs|jsonl|json|sh)`"),
    ]

    citations = find_citations_in_file(PLAN, plan_patterns)
    for c in citations:
        if is_valid_path_citation(c):
            paths.add(c)

    return paths


def extract_paths_from_source():
    """Extract path citations from source code comments in kernel/src/ and mathd/src/."""
    paths = set()
    source_dirs = [
        REPO_ROOT / "kernel" / "src",
        REPO_ROOT / "mathd" / "src",
    ]

    source_patterns = [
        re.compile(r"(?<![A-Za-z0-9_./\\-])(?:kernel|mathd|tools|docs|tests)/[a-zA-Z0-9_./-]+\.(?:rs|py|md|log|jsonl|json)\b"),
        re.compile(r"`(?:kernel|mathd|tools|docs|tests)/[a-zA-Z0-9_./-]+\.(?:rs|py|md|log|jsonl|json)`"),
    ]

    for src_dir in source_dirs:
        if not src_dir.exists():
            continue
        for ext in ("*.rs", "*.py"):
            for item in src_dir.rglob(ext):
                citations = find_citations_in_file(item, source_patterns)
                for c in citations:
                    cleaned = c.strip("` ").strip()
                    if cleaned and is_valid_path_citation(cleaned):
                        paths.add(cleaned)

    return paths


def _format_resolved(resolved_path):
    try:
        return resolved_path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return str(resolved_path)


def check_path_exists(path_str):
    """Check if a given path exists relative to the repo root."""
    norm = path_str.replace("\\", "/")
    p = REPO_ROOT / norm
    if p.exists():
        return True, _format_resolved(p)

    # Rust integration test paths in Cargo logs and mathd/src resolve under mathd/
    if norm.startswith("tests/") and norm.endswith(".rs"):
        mp = REPO_ROOT / "mathd" / norm
        if mp.exists():
            return True, _format_resolved(mp)

    return False, None


def _set_root(root):
    global REPO_ROOT, DOCS_DIR, README, PLAN, OUTPUT_LOG
    REPO_ROOT = Path(root)
    DOCS_DIR = REPO_ROOT / "docs"
    README = REPO_ROOT / "README.md"
    PLAN = REPO_ROOT / "plan.md"
    OUTPUT_LOG = REPO_ROOT / "docs" / "logs" / "aud-citations.log"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate cited repo paths.")
    parser.add_argument("--root", type=Path, default=None, help="Repository root to check")
    args = parser.parse_args(argv)
    if args.root is not None:
        _set_root(args.root)

    all_paths = set()

    print("Checking citations in docs/ ...")
    docs_paths = extract_paths_from_docs()
    print(f"  Found {len(docs_paths)} doc citations")
    all_paths.update(docs_paths)

    print("Checking citations in README.md ...")
    readme_paths = extract_paths_from_readme()
    print(f"  Found {len(readme_paths)} README citations")
    all_paths.update(readme_paths)

    print("Checking citations in plan.md ...")
    plan_paths = extract_paths_from_plan()
    print(f"  Found {len(plan_paths)} plan citations")
    all_paths.update(plan_paths)

    print("Checking citations in source comments ...")
    source_paths = extract_paths_from_source()
    print(f"  Found {len(source_paths)} source citations")
    all_paths.update(source_paths)

    missing = []
    existing = []
    for path_str in sorted(all_paths):
        exists, resolved = check_path_exists(path_str)
        if exists:
            existing.append((path_str, resolved))
        else:
            missing.append((path_str, resolved))

    log_lines = [
        "# Citation path audit report",
        f"# Generated: {datetime.datetime.now().isoformat()}",
        f"# Total cited paths: {len(all_paths)}",
        f"# Existing: {len(existing)}",
        f"# Missing: {len(missing)}",
        "",
        "# Existing paths",
    ]
    for path_str, resolved in existing:
        log_lines.append(f"  [OK]   {path_str} -> {resolved}")
    log_lines.extend(["", "# Missing paths"])
    if missing:
        for path_str, _resolved in missing:
            log_lines.append(f"  [FAIL] {path_str} -> resolves to None")
    else:
        log_lines.append("  None")
    log_lines.extend([
        "",
        "# Summary",
        f"Total cited paths: {len(all_paths)}",
        f"Existing: {len(existing)}",
        f"Missing: {len(missing)}",
    ])

    OUTPUT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_LOG, "w", encoding="utf8") as f:
        f.write("\n".join(log_lines))

    print(f"\nReport written to {_format_resolved(OUTPUT_LOG)}")
    print(f"Total cited paths: {len(all_paths)}")
    print(f"Existing: {len(existing)}")
    print(f"Missing: {len(missing)}")

    if missing:
        print("\nMISSING PATHS (will cause non-zero exit):")
        for path_str, _resolved in missing:
            print(f"  - {path_str}")
        sys.exit(1)
    else:
        print("\nAll cited paths exist!")
        sys.exit(0)


if __name__ == "__main__":
    main()
