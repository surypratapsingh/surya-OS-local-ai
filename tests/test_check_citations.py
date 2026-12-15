#!/usr/bin/env python3
"""Unit tests for tools/check-citations.py and docs/k6-design.md citation fix.

Tests run against temporary repo trees via --root (and module inspection
only on temp dirs), never writing to the real docs/logs/aud-citations.log.
"""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "check-citations.py"

_spec = importlib.util.spec_from_file_location("check_citations", TOOL)
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


def write_file(root: Path, rel: str, text: str = "") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf8")
    return p


def run_tool(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOL), "--root", str(root)],
        capture_output=True,
        text=True,
        encoding="utf8",
    )


class K6DesignCitationTests(unittest.TestCase):
    def test_k6_design_cites_existing_decisions_md_not_docs_decisions(self):
        k6 = (REPO / "docs" / "k6-design.md").read_text(encoding="utf8")
        self.assertNotIn("docs/decisions.md", k6)
        self.assertIn("`decisions.md`", k6)
        self.assertTrue((REPO / "decisions.md").is_file())
        self.assertTrue((REPO / "docs" / "team.md").is_file())


class PathValidationTests(unittest.TestCase):
    def test_valid_and_bare_extension_classification(self):
        self.assertTrue(cc.is_valid_path_citation("docs/logs/a.log"))
        self.assertTrue(cc.is_valid_path_citation("tests/test_font_ref.py"))
        for bare in ("md", "py", "rs", "log", "sh", "cfg", "toml"):
            self.assertFalse(cc.is_valid_path_citation(bare), bare)
        self.assertFalse(cc.is_valid_path_citation("two words"))


class TestsDirectoryCitationTests(unittest.TestCase):
    """Regression tests for F2.7-F5: tests/ citations must be checked."""

    def test_missing_tests_path_in_doc_or_log_fails(self):
        with tempfile.TemporaryDirectory(prefix="cc-tests-miss-") as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "ok\n")
            write_file(root, "plan.md", "ok\n")
            write_file(root, "docs/logs/k5b.log", "oracle: tests/font_ref_test.py\n")
            res = run_tool(root)
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("tests/font_ref_test.py", res.stdout)

    def test_missing_tests_path_in_readme_plan_and_kernel_src_fails(self):
        for rel, body in (
            ("README.md", "run tests/missing_readme.py\n"),
            ("plan.md", "see `tests/missing_plan.py`\n"),
            ("kernel/src/font.rs", "// oracle: tests/missing_kernel.py\n"),
        ):
            with self.subTest(source=rel), tempfile.TemporaryDirectory(prefix="cc-src-") as tmp:
                root = Path(tmp)
                write_file(root, "README.md", "")
                write_file(root, "plan.md", "")
                (root / "docs" / "logs").mkdir(parents=True)
                write_file(root, rel, body)
                res = run_tool(root)
                self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
                self.assertIn("tests/missing_", res.stdout)

    def test_existing_tests_paths_and_mathd_rs_tests_pass(self):
        with tempfile.TemporaryDirectory(prefix="cc-tests-ok-") as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "run tests/test_ok.py\n")
            write_file(root, "plan.md", "verified by `tests/test_ok.py` and tests/canonical.rs\n")
            write_file(root, "tests/test_ok.py", "")
            write_file(root, "mathd/tests/canonical.rs", "")
            write_file(root, "mathd/src/canonicalizer.rs", "//! property tests in `tests/canonical.rs`\n")
            write_file(root, "kernel/src/font.rs", "// tests/test_ok.py\n")
            write_file(root, "docs/notes.md", "see tests/test_ok.py\n")
            res = run_tool(root)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            log = (root / "docs" / "logs" / "aud-citations.log").read_text(encoding="utf8")
            self.assertIn("[OK]   tests/test_ok.py -> tests/test_ok.py", log)
            self.assertIn("[OK]   tests/canonical.rs -> mathd/tests/canonical.rs", log)
            self.assertNotIn(str(root), log)


class PlantLineAndOutputLogTests(unittest.TestCase):
    def test_fictional_plant_paths_in_review_logs_are_ignored(self):
        with tempfile.TemporaryDirectory(prefix="cc-plant-") as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "")
            write_file(root, "plan.md", "")
            write_file(
                root,
                "docs/reviews/r1-freebuff.log",
                "\n".join([
                    "Real citation: docs/notes.md",
                    "- P1 cite nonexistent path: `docs/does-not-exist-f215-plant.md` -> CAUGHT",
                    "    $ edit: \"tests/test_real.py\" -> \"tests/font_ref_test.py\"",
                    "    $ edit: \"tests/font_ref_test.py\" -> \"docs/does-not-exist-f2probe.md\"",
                    "      - docs/does-not-exist-f2probe.md          [line 19 of the report]",
                    "tests/fb_probe.rs (scratch only, no helper decides):",
                    "Plant P3 (tests/test_real.py -> docs/does-not-exist-f2probe.md): noted",
                    "thread 'plant_fails' panicked at tests\\windows_only_plant.rs:11:9:",
                ]) + "\n",
            )
            write_file(root, "docs/notes.md", "ok\n")
            write_file(root, "tests/test_real.py", "")
            res = run_tool(root)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_real_missing_citation_in_review_log_still_fails(self):
        with tempfile.TemporaryDirectory(prefix="cc-rev-miss-") as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "")
            write_file(root, "plan.md", "")
            write_file(
                root,
                "docs/reviews/r1-freebuff.log",
                "- P1 cite nonexistent path: `docs/does-not-exist-f215-plant.md`\n"
                "Subject evidence: docs/logs/missing-real-evidence.log\n",
            )
            res = run_tool(root)
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("docs/logs/missing-real-evidence.log", res.stdout)
            self.assertNotIn("docs/does-not-exist-f215-plant.md", res.stdout)

    def test_stale_aud_citations_log_does_not_self_flag_on_rerun(self):
        with tempfile.TemporaryDirectory(prefix="cc-self-") as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "")
            write_file(root, "plan.md", "")
            write_file(root, "docs/notes.md", "ok\n")
            write_file(
                root,
                "docs/logs/aud-citations.log",
                "  [FAIL] docs/stale-from-previous-run.md -> resolves to None\n",
            )
            res = run_tool(root)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
