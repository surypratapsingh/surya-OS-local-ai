#!/usr/bin/env python3
"""tools/check-k6-novacore.py must fail on every kind of difference.

The Linux side is replaced by made-up results, so this runs anywhere; the real
comparison is scripts/test-k6-novacore.sh.
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check-k6-novacore.py"
spec = importlib.util.spec_from_file_location("check_k6_novacore", TOOL)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

LISTED = [f"RESULT {t} FAIL\n" for t in tool.FAILS_ON_BOTH]
SOCKET = next(iter(tool.NOT_ON_NUCLEUS))
OUTPUT = "".join(LISTED) + "RESULT t.A.one ok\nRESULT t.A.two skip no such thing\n"
LINUX = OUTPUT + f"RESULT {SOCKET} ok\n"
MODULE = "MODULE t ran=9 skipped=1 failed=8 seconds=1\n"
GUEST = (
    "linux gate:  9 checks passed, 0 failed\nlinux: PID 2 (tiny) syscall 57 -> -ENOSYS\nK6_RUN_BEGIN t\n" + OUTPUT + f"RESULT {SOCKET} ERROR\n" + MODULE
    + "K6_RUN_END t exit=0\nK6_LISTED_DONE frames_free_before=5 frames_free_after=5\n"
)


class CompareTests(unittest.TestCase):
    def verdict(self, guest=GUEST, linux=LINUX, uid=0, tree=True):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "RUNS1.TXT").write_text("t\tPYTHON.ELF\t/usr/bin/python3\n", encoding="utf-8")
            if tree:
                (Path(d) / "TREE.BIN").touch()
            serial = Path(d) / "serial.log"
            serial.write_bytes(guest.replace("\n", "\r\n").encode())
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                mock.patch.object(sys, "argv", ["tool", d, str(serial)]),
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(tool.os, "geteuid", lambda: uid, create=True),
                mock.patch.object(tool, "make_root", lambda *_: None),
                mock.patch.object(tool, "linux_run", lambda *_: linux),
            ):
                return tool.main(), out.getvalue()

    def test_the_expected_picture_passes(self):
        code, out = self.verdict()
        self.assertEqual(code, 0, out)
        self.assertIn("15 tests from 1 of 1 files: 1 ok, 1 skipped, 13 not ok; 14 have the same verdict", out)

    def test_every_difference_on_nucleus_fails(self):
        listed = LISTED[0]
        changes = {
            "a test fails": ("t.A.one ok", "t.A.one FAIL"),
            "a subtest fails": ("RESULT t.A.one ok", "RESULT t.A.one FAIL\nRESULT t.A.one ok"),
            "skipped only there": ("t.A.one ok", "t.A.one skip x"),
            "a test is missing": ("RESULT t.A.one ok\n", ""),
            "an extra test": ("RESULT t.A.one ok\n", "RESULT t.A.one ok\nRESULT t.A.new ok\n"),
            "a listed test passes": (listed, listed.replace("FAIL", "ok")),
            "the socket opens": (f"{SOCKET} ERROR", f"{SOCKET} ok"),
            "the file did not end": (MODULE, ""),
            "the image did not end": ("K6_LISTED_DONE", "K6_LISTED_DON"),
            "a misuse check fails": ("passed, 0 failed", "passed, 1 failed"),
            "a leak": ("free_after=5", "free_after=4"),
            "a missing call": ("K6_RUN_END", "linux: PID 6 (python) syscall 99 -> -ENOSYS\nK6_RUN_END"),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(GUEST.count(old), 1)
                self.assertEqual(self.verdict(GUEST.replace(old, new))[0], 1)

    def test_an_unlisted_failure_on_both_sides_fails(self):
        def bad(text):
            return text.replace("t.A.one ok", "t.A.one FAIL")
        self.assertEqual(self.verdict(bad(GUEST), bad(LINUX))[0], 1)

    def test_a_listed_test_that_no_longer_runs_fails(self):
        self.assertEqual(self.verdict(GUEST.replace(LISTED[0], ""), LINUX.replace(LISTED[0], ""))[0], 1)

    def test_what_cannot_be_compared_is_a_skip(self):
        for case in ({"tree": False}, {"uid": 1000}):
            with self.subTest(case):
                code, out = self.verdict(**case)
                self.assertEqual(code, 2)
                self.assertIn("SKIP K6-13", out)


if __name__ == "__main__":
    unittest.main()
