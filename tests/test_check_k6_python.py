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

LINUX = {
    "python-probe": ("== language\n1\n== threads\n2\n== bootdirs\n['pkg', 'top.txt']\n['__init__.py', 'data.txt']\n[True, False]\n[True, True, True, False, False]\n315 ['pkg', 'top.txt']\n== novacore\nCommands:\n  /help\n  /study FILE  load\n0\n== the end\n", "exit=0"),
    "python-error": ("Traceback\nModuleNotFoundError: No module named 'nothing'\n", "exit=1"),
    "ledger-python": ("\nrunning 1 test\ntest result: ok. 1 passed; 0 failed; finished in T\n", "exit=0"),
}


def guest(runs):
    text = "linux gate:  72 checks passed, 0 failed\n"
    for label, (output, code) in runs.items():
        kernel = f"proc: PID 6 (x) exited with code {code[5:]}\n"
        text += f"K6_RUN_BEGIN {label}\n{output}{kernel}K6_RUN_END {label} {code}\n"
    text += "K6_PYTHON_DONE frames_free_before=5 frames_free_after=5\n"
    return text.replace("\n", "\r\n")


LOG = guest(LINUX)


class CompareTests(unittest.TestCase):
    def verdict(self, log, python=True, uid=0, linux=LINUX):
        with tempfile.TemporaryDirectory() as d:
            if python:
                (Path(d) / "PYTHON.ELF").touch()
            by_argv = {tuple(argv): linux[label] for label, argv in tool.RUNS.items()}
            serial = Path(d) / "serial.log"
            serial.write_bytes(log.encode())
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                mock.patch.object(sys, "argv", ["tool", d, str(serial)]),
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(tool.os, "geteuid", lambda: uid, create=True),
                mock.patch.object(tool, "make_root", lambda *_: "/"),
                mock.patch.object(tool, "linux_run", lambda _root, _home, argv: by_argv[tuple(argv)]),
            ):
                return tool.main(), out.getvalue()

    def test_equal_runs_pass(self):
        code, out = self.verdict(LOG)
        self.assertEqual(code, 0, out)
        self.assertIn("3 of 3 Python runs identical", out)

    def test_every_difference_fails(self):
        changes = {
            "output": ("threads\r\n2", "threads\r\n3"),
            "exit code": ("END python-error exit=1", "END python-error exit=0"),
            "killed": ("END python-error exit=1", "END python-error killed: Fault"),
            "missing run": ("K6_RUN_END ledger-python exit=0\r\n", ""),
            "unknown run": ("K6_PYTHON_DONE", "K6_RUN_BEGIN 9\r\nK6_RUN_END 9 exit=0\r\nK6_PYTHON_DONE"),
            "unfinished": ("K6_PYTHON_DONE", "K6_PYTHON_DON"),
            "leak": ("free_after=5", "free_after=4"),
            "A failed gate check": ("72 checks passed, 0 failed", "71 checks passed, 1 failed"),
            "A no gate line": ("linux gate:  72 checks passed, 0 failed\r\n", ""),
            "B text without a newline before END": ("K6_RUN_END python-probe", "GARBAGEK6_RUN_END python-probe"),
            "K6-13 planted fault: the listing returns nothing": ("\r\n['pkg', 'top.txt']\r\n['__init__.py'", "\r\n[]\r\n['__init__.py'"),
            "K6-13 import of pkg fails to show its value": ("315 ['pkg'", "0 ['pkg'"),
            "K6-15 the /help text is missing on Nucleus": ("  /study FILE  load\r\n0\r\n", "1\r\n"),
            "K6-14 os.access of a boot file is false": ("[True, True, True, False, False]", "[False, True, True, False, False]"),
            "C a program's line like the kernel's": (
                "== threads\r\n",
                "== threads\r\nproc: PID 9 (x) exited with code 139\r\n",
            ),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(LOG.count(old), 1)
                self.assertEqual(self.verdict(LOG.replace(old, new))[0], 1)

    def test_the_same_failure_on_both_sides_fails(self):
        plants = {
            "D Python does not start": ("python-probe", ("Fatal Python error: init_fs_encoding\n", "exit=1")),
            "K6-13 both sides list nothing": (
                "python-probe",
                (LINUX["python-probe"][0].replace("['pkg', 'top.txt']\n['__init__.py', 'data.txt']", "[]\n[]"), "exit=0"),
            ),
            "K6-15 NovaCore import fails on both sides": (
                "python-probe",
                (LINUX["python-probe"][0].replace("Commands:\n  /help\n  /study FILE  load\n0", "ModuleNotFoundError: novacore\n1"), "exit=0"),
            ),
            "D the probe stops half way": ("python-probe", ("== language\n1\n", "exit=0")),
            "D another import error": ("python-error", ("Fatal Python error: init_fs_encoding\n", "exit=1")),
            "E the filter matches no test": (
                "ledger-python",
                ("\nrunning 0 tests\ntest result: ok. 0 passed; 0 failed; finished in T\n", "exit=0"),
            ),
        }
        for name, (label, result) in plants.items():
            with self.subTest(name):
                both = LINUX | {label: result}
                code, out = self.verdict(guest(both), linux=both)
                self.assertEqual(code, 1, out)
                self.assertIn(f"run {label} does not do its work", out)

    def test_what_cannot_be_compared_is_a_skip(self):
        for case in ({"python": False}, {"uid": 1000}):
            with self.subTest(case):
                code, out = self.verdict(LOG, **case)
                self.assertEqual(code, 2)
                self.assertIn("SKIP K6-12", out)


if __name__ == "__main__":
    unittest.main()
