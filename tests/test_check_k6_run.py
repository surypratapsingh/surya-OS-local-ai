#!/usr/bin/env python3
"""tools/check-k6-run.py must fail on every kind of difference.

The "Linux" side here is a made-up pair of results, so this runs anywhere; the
real comparison is check stage 8b.
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import unittest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check-k6-run.py"
spec = importlib.util.spec_from_file_location("check_k6_run", TOOL)
k6 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k6)

LINUX = {"1": ("Verdict: Verified\n", "exit=0"), "2": ("Verdict: Failed\n", "exit=2")}
EXPECTED = [True, False]
LOG = (
    "boot noise\r\n"
    "K6_RUN_BEGIN 1\r\nVerdict: Verified\r\nproc: PID 2 (mathd-cli) exited with code 0\r\nK6_RUN_END 1 exit=0\r\n"
    "K6_RUN_BEGIN 2\r\nVerdict: Failed\r\nproc: PID 2 (mathd-cli) exited with code 2\r\nK6_RUN_END 2 exit=2\r\n"
    "linux gate:  72 checks passed, 0 failed\r\n"
    "K6_RUN_DONE claims=2 frames_free_before=5 frames_free_after=5\r\n"
)


class CompareTests(unittest.TestCase):
    def problems(self, log, linux=LINUX, expected=EXPECTED):
        with contextlib.redirect_stdout(io.StringIO()):
            return k6.compare("log", log, linux, expected)

    def test_equal_runs_pass(self):
        self.assertEqual(self.problems(LOG), [])

    def test_every_difference_is_a_problem(self):
        changes = {
            "output": ("Verdict: Failed\r\n", "Verdict: Fai1ed\r\n"),
            "extra line": ("Verdict: Failed\r\n", "Verdict: Failed\r\nlinux: PID 2 syscall 3\r\n"),
            "exit code": ("END 2 exit=2", "END 2 exit=3"),
            "killed": ("END 2 exit=2", "END 2 killed: Fault"),
            "missing run": ("K6_RUN_END 2 exit=2\r\n", ""),
            "unknown run": ("K6_RUN_DONE", "K6_RUN_BEGIN 9\r\nK6_RUN_END 9 exit=0\r\nK6_RUN_DONE"),
            "unfinished": ("K6_RUN_DONE", "K6_RUN_DON"),
            "leak": ("free_after=5", "free_after=4"),
            "A failed gate check": ("72 checks passed, 0 failed", "71 checks passed, 1 failed"),
            "A no gate line": ("linux gate:  72 checks passed, 0 failed\r\n", ""),
            "B text without a newline before END": ("K6_RUN_END 2", "GARBAGEK6_RUN_END 2"),
            "C a program's line like the kernel's": (
                "Verdict: Failed\r\n",
                "Verdict: Failed\r\nproc: PID 9 (x) exited with code 139\r\n",
            ),
            "C the same line as the kernel's, twice": (
                "Verdict: Failed\r\n",
                "Verdict: Failed\r\nproc: PID 2 (mathd-cli) exited with code 2\r\n",
            ),
            "kernel's line with another code": ("(mathd-cli) exited with code 2", "(mathd-cli) exited with code 3"),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(LOG.count(old), 1)
                self.assertNotEqual(self.problems(LOG.replace(old, new)), [])

    def test_output_without_a_last_newline_is_compared_as_it_is(self):
        log = LOG.replace("Verdict: Failed\r\n", "Verdict: Failed")
        self.assertEqual(self.problems(log, LINUX | {"2": ("Verdict: Failed", "exit=2")}), [])
        self.assertEqual(len(self.problems(log)), 1)

    def test_only_four_thread_runs_may_change_line_order(self):
        for label, problems in (("A.TST@4", 0), ("A.TST", 1)):
            with self.subTest(label):
                log = LOG.replace("K6_RUN_DONE", f"K6_RUN_BEGIN {label}\r\nb\r\na\r\nK6_RUN_END {label} exit=0\r\nK6_RUN_DONE")
                same = self.problems(log, LINUX | {label: ("a\nb\n", "exit=0")})
                self.assertEqual(len(same), problems)
                self.assertEqual(len(self.problems(log, LINUX | {label: ("a\nc\n", "exit=0")})), 1)

    def test_the_avx_runs_may_be_missing_only_where_the_kernel_says_why(self):
        run = "K6_RUN_BEGIN vectors\r\nkept\r\nK6_RUN_END vectors exit=0\r\n"
        linux = LINUX | {"vectors": ("kept\n", "exit=0")}
        with_run, no_avx = LOG.replace("K6_RUN_DONE", run + "K6_RUN_DONE"), LOG.replace("K6_RUN_DONE", k6.NO_AVX + "\r\nK6_RUN_DONE")
        self.assertEqual(self.problems(with_run, linux), [])
        self.assertEqual(self.problems(no_avx, linux), [])
        self.assertEqual(len(self.problems(LOG, linux)), 1)
        self.assertEqual(len(self.problems(with_run.replace("kept", "lost"), linux)), 1)
        self.assertEqual(len(self.problems(no_avx.replace("K6_RUN_DONE", run + "K6_RUN_DONE"), linux)), 1)

    def test_the_rights_run_may_be_missing_only_where_the_kernel_says_why(self):
        run = "K6_RUN_BEGIN rights\r\nstack: signal 11\r\nK6_RUN_END rights exit=0\r\n"
        linux = LINUX | {"rights": ("stack: signal 11\n", "exit=0")}
        with_run = LOG.replace("K6_RUN_DONE", run + "K6_RUN_DONE")
        no_nx = LOG.replace("K6_RUN_DONE", "linux gate:  SKIP rights: this processor has no NX\r\nK6_RUN_DONE")
        self.assertEqual(self.problems(with_run, linux), [])
        self.assertEqual(self.problems(no_nx, linux), [])
        self.assertEqual(len(self.problems(LOG, linux)), 1)
        self.assertEqual(len(self.problems(with_run.replace("signal 11", "result 42"), linux)), 1)
        self.assertEqual(len(self.problems(no_nx.replace("SKIP rights", "SKIP vectors"), linux)), 1)

    def test_a_false_claim_verified_on_both_sides_is_still_a_problem(self):
        self.assertNotEqual(self.problems(LOG, expected=[False, False]), [])


if __name__ == "__main__":
    unittest.main()
