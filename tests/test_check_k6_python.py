#!/usr/bin/env python3
"""tools/check-k6-python.py must fail on every kind of difference.

The Linux side is replaced by made-up results, so this runs anywhere; the real
comparison is scripts/test-k6-python.sh.
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check-k6-python.py"
spec = importlib.util.spec_from_file_location("check_k6_python", TOOL)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

LOG = "".join(f"K6_RUN_BEGIN {label}\r\nout {label}\r\nK6_RUN_END {label} exit=0\r\n" for label in tool.RUNS)
LOG += "K6_PYTHON_DONE frames_free_before=5 frames_free_after=5\r\n"


def linux(_root, _home, argv):
    return next((f"out {label}\n", "exit=0") for label, a in tool.RUNS.items() if a == argv)


class CompareTests(unittest.TestCase):
    def verdict(self, log, python=True, uid=0):
        with tempfile.TemporaryDirectory() as d:
            if python:
                (Path(d) / "PYTHON.ELF").touch()
            serial = Path(d) / "serial.log"
            serial.write_bytes(log.encode())
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                mock.patch.object(sys, "argv", ["tool", d, str(serial)]),
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(tool.os, "geteuid", lambda: uid, create=True),
                mock.patch.object(tool, "make_root", lambda *_: "/"),
                mock.patch.object(tool, "linux_run", linux),
            ):
                return tool.main(), out.getvalue()

    def test_equal_runs_pass(self):
        code, out = self.verdict(LOG)
        self.assertEqual(code, 0, out)
        self.assertIn("3 of 3 Python runs identical", out)

    def test_every_difference_fails(self):
        changes = {
            "output": ("out python-probe", "0ut python-probe"),
            "exit code": ("END python-error exit=0", "END python-error exit=1"),
            "killed": ("END python-error exit=0", "END python-error killed: Fault"),
            "missing run": ("K6_RUN_END ledger-python exit=0\r\n", ""),
            "unknown run": ("K6_PYTHON_DONE", "K6_RUN_BEGIN 9\r\nK6_RUN_END 9 exit=0\r\nK6_PYTHON_DONE"),
            "unfinished": ("K6_PYTHON_DONE", "K6_PYTHON_DON"),
            "leak": ("free_after=5", "free_after=4"),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(LOG.count(old), 1)
                self.assertEqual(self.verdict(LOG.replace(old, new))[0], 1)

    def test_what_cannot_be_compared_is_a_skip(self):
        for case in ({"python": False}, {"uid": 1000}):
            with self.subTest(case):
                code, out = self.verdict(LOG, **case)
                self.assertEqual(code, 2)
                self.assertIn("SKIP K6-12", out)


if __name__ == "__main__":
    unittest.main()
