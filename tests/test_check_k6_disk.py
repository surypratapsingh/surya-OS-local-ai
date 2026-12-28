#!/usr/bin/env python3
"""tools/check-k6-disk.py must fail on every kind of difference.

The Linux side is replaced by made-up results, so this runs anywhere; the real
comparison is scripts/test-k6-disk.sh. Also: tools/gen-k6-disk.py damages only
the four FAT entries it is asked to, in both copies of the table.
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool, gen = load("check-k6-disk"), load("gen-k6-disk")
LINUX = {
    "disk-files": ("/disk 0o40755\n'/disk/x' 6\nfiles 361 numbers 361\nmkdir -> EROFS\nrun it -> EACCES\n[True] True mine\n", "exit=0"),
    "disk-model": (" open the timer" + "noise\n" * 40 + "\n\n", "exit=0"),
}
# The lines of `fsck.fat -v` (dosfstools 4.2) the checker reads.
FSCK = "       512 bytes per cluster\nmbr.vol: 1473 files, 15931/96760 clusters\n"
VOLUME = ("['upper\\n', 'upper\\n', 'upper\\n'] 1\nclusters 96760 of 512 free 0\nbroken.bin 512 bytes, then EIO\nagain: 100\n"
          "outside.bin 1024 bytes, then EIO\nagain: 100\n"
          "in a folder without an end -> EIO\nlist it -> EIO\n")


def guest(results):
    text = "linux gate:  72 checks passed, 0 failed\ndisk:        FAT32 volume at sector 2048, read-only as /disk\n"
    for label, (output, code) in results.items():
        text += f"K6_RUN_BEGIN {label}\n{output}proc: PID 6 (x) exited with code {code[5:]}\nK6_RUN_END {label} {code}\n"
    text += "K6_LISTED_DONE frames_free_before=5 frames_free_after=5\n"
    return text.replace("\n", "\r\n")


GUEST = LINUX | {"disk-volume": (VOLUME, "exit=0")}


class CompareTests(unittest.TestCase):
    def verdict(self, log, llama=True, uid=0, linux=LINUX, which="mbr"):
        with tempfile.TemporaryDirectory() as d:
            if llama:
                (Path(d) / "LLAMA.ELF").touch()
            (Path(d) / "RUNS.TXT").write_text("".join(f"{label}\tX\t{label}\n" for label in gen.RUNS), encoding="utf-8")
            (Path(d) / f"{which}.fsck").write_text(FSCK, encoding="utf-8")
            serial = Path(d) / "serial.log"
            serial.write_bytes(log.encode("utf-8"))
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                mock.patch.object(sys, "argv", ["tool", d, d, which, str(serial)]),
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(tool.os, "geteuid", lambda: uid, create=True),
                mock.patch.object(tool, "linux_run", lambda _modules, _tree, argv: linux[argv[0]]),
            ):
                return tool.main(), out.getvalue()

    def test_equal_runs_pass(self):
        code, out = self.verdict(guest(GUEST))
        self.assertEqual(code, 0, out)
        self.assertIn("3 of 3 runs as expected", out)

    def test_every_difference_fails(self):
        log = guest(GUEST)
        changes = {
            "a size": ("/disk/x' 6", "/disk/x' 7"),
            "an error": ("mkdir -> EROFS", "mkdir -> None"),
            "a character of llama.cpp's text": ("timernoise", "timernoisE"),
            "exit code": ("END disk-model exit=0", "END disk-model exit=1"),
            "size of the volume": ("clusters 96760", "clusters 96759"),
            "wrong data from a damaged file": ("broken.bin 512", "broken.bin 1024"),
            "missing run": ("K6_RUN_END disk-volume exit=0\r\n", ""),
            "unknown run": ("K6_LISTED_DONE", "K6_RUN_BEGIN 9\r\nK6_RUN_END 9 exit=0\r\nK6_LISTED_DONE"),
            "another partition": ("at sector 2048", "at sector 2049"),
            "no volume": ("FAT32 volume at", "no FAT32 volume"),
            "unfinished": ("K6_LISTED_DONE", "K6_LISTED_DON"),
            "leak": ("free_after=5", "free_after=4"),
            "an unknown call": ("broken.bin 512", "linux: PID 6 (x) syscall 99 -> -ENOSYS\r\nbroken.bin 512"),
            "a failed gate check": ("72 checks passed, 0 failed", "71 checks passed, 1 failed"),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(log.count(old), 1)
                self.assertEqual(self.verdict(log.replace(old, new))[0], 1)

    def test_the_same_failure_on_both_sides_fails(self):
        plants = {
            "Python does not start": ("disk-files", ("Fatal Python error\n", "exit=1")),
            "stopped half way": ("disk-files", ("/disk 0o40755\nfiles 361 numbers 361\n", "exit=0")),
            "llama.cpp finds no model": ("disk-model", ("failed to open GGUF file\n", "exit=1")),
        }
        for name, (label, result) in plants.items():
            with self.subTest(name):
                self.assertEqual(self.verdict(guest(GUEST | {label: result}), linux=LINUX | {label: result})[0], 1)

    def test_skips_say_so(self):
        for name, args in {"not root": {"uid": 1000}, "no llama.cpp": {"llama": False}}.items():
            with self.subTest(name):
                code, out = self.verdict(guest(GUEST), **args)
                self.assertEqual(code, 2)
                self.assertIn("SKIP K6-17", out)


class DamageTests(unittest.TestCase):
    """Offsets from the Microsoft FAT specification, sections 3 and 4."""

    def volume(self, path):
        table = [0x0FFF_FFF8, 0x0FFF_FFFF, 0x0FFF_FFFF, 4, 5, 0x0FFF_FFFF, 7, 0x0FFF_FFFF, 9, 0x0FFF_FFFF, 0, 0]
        fat = struct.pack("<12I", *table).ljust(512, b"\0")
        boot = bytearray(512)
        boot[13] = 8  # BPB_SecPerClus
        struct.pack_into("<I", boot, 32, 4 + 10 * 8 + 5)  # BPB_TotSec32: 10 clusters, numbers 2 to 11, and 5 sectors
        struct.pack_into("<H", boot, 14, 2)  # BPB_RsvdSecCnt
        boot[16] = 2  # BPB_NumFATs
        struct.pack_into("<I", boot, 36, 1)  # BPB_FATSz32
        path.write_bytes(bytes(boot) + bytes(512) + fat + fat)
        return table

    def test_four_entries_of_both_copies_change(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "volume"
            table = self.volume(path)
            gen.damage(path, 3, 6, 8)
            table[3], table[6], table[8], table[11] = 0, 6, 11, 12
            for copy in (1024, 1536):
                self.assertEqual(struct.unpack_from("<12I", path.read_bytes(), copy), tuple(table))

    def test_an_entry_that_is_not_as_expected_is_refused(self):
        for name, numbers in {"the chain ends there": (3, 7, 8), "in no chain": (10, 6, 8)}.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                path = Path(d) / "volume"
                self.volume(path)
                with self.assertRaises(SystemExit):
                    gen.damage(path, *numbers)


if __name__ == "__main__":
    unittest.main()
