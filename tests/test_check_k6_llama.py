#!/usr/bin/env python3
"""tools/check-k6-llama.py must fail on every kind of difference.

The Linux side is replaced by made-up results, so this runs anywhere; the real
comparison is scripts/test-k6-llama.sh. Also: tools/gen-tiny-gguf.py writes a
file whose parts lie where the GGUF specification says.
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


tool, runs = load("check-k6-llama"), load("gen-k6-llama").RUNS
END = " [end of text]\n\n\n"
LINUX = {
    "llama-greedy": (" open the timer" + "noise\n" * 40 + "\n\n", "exit=0"),
    "llama-threads": (" open the timer eight ch\n\n", "exit=0"),
    "llama-drawn": (" what time is it" + "sound " * 40 + "\n\n", "exit=0"),
    "llama-urandom-1": (" what time is it" + "a" * 40 + "\n\n", "exit=0"),
    "llama-urandom-2": (" what time is it" + "b" * 40 + "\n\n", "exit=0"),
    **{f"llama-schema-{n}": (f'{{"color": "red", "count": {n}}}' + END, "exit=0") for n in range(1, 7)},
    "llama-no-model": ("T E x: failed to open GGUF file '/models/none.gguf' (No such file or directory)\n", "exit=1"),
    "llama-not-a-model": ("T E x: invalid magic characters: 'abc'\n", "exit=1"),
    "brain": ("memory: ok\ntime passes: True\n== NovaCore exit=0\nnova> X (timer.set). Type yes to do it, or no to cancel.\n"
              'nova> Timer "a" set for 5 minute(s). It rings\n== files left: []\n== the end\n', "exit=0"),
}
# The random texts are others on Nucleus, and an error line starts with a time.
GUEST = LINUX | {"llama-urandom-1": (" what time is it" + "c" * 40 + "\n\n", "exit=0"),
                 "llama-urandom-2": (" what time is it" + "d" * 40 + "\n\n", "exit=0"),
                 "llama-no-model": (LINUX["llama-no-model"][0].replace("T E", "0.00.012.345 E"), "exit=1")}


def guest(results):
    text = "linux gate:  72 checks passed, 0 failed\n"
    for label, (output, code) in results.items():
        kernel = f"proc: PID 6 (x) exited with code {code[5:]}\n"
        text += f"K6_RUN_BEGIN {label}\n{output}{kernel}K6_RUN_END {label} {code}\n"
    text += "K6_LISTED_DONE frames_free_before=5 frames_free_after=5\n"
    return text.replace("\n", "\r\n")


class CompareTests(unittest.TestCase):
    def verdict(self, log, llama=True, uid=0, linux=LINUX):
        with tempfile.TemporaryDirectory() as d:
            if llama:
                (Path(d) / "LLAMA.ELF").touch()
            (Path(d) / "RUNS.TXT").write_text("".join(f"{label}\tX\t{label}\n" for label in runs), encoding="utf-8")
            serial = Path(d) / "serial.log"
            serial.write_bytes(log.encode("utf-8", "surrogateescape"))
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                mock.patch.object(sys, "argv", ["tool", d, str(serial)]),
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(tool.os, "geteuid", lambda: uid, create=True),
                mock.patch.object(tool.novacore, "make_root", lambda *_: None),
                mock.patch.object(tool, "linux_run", lambda _root, argv: linux[argv[0]]),
            ):
                return tool.main(), out.getvalue()

    def test_equal_runs_pass(self):
        self.assertEqual(LINUX.keys(), runs.keys())
        code, out = self.verdict(guest(GUEST))
        self.assertEqual(code, 0, out)
        self.assertIn("12 of 12 llama.cpp runs identical", out)

    def test_every_difference_fails(self):
        log = guest(GUEST)
        changes = {
            "one letter of a text": ("eight ch", "eight cH"),
            "exit code": ("END llama-no-model exit=1", "END llama-no-model exit=0"),
            "missing run": ("K6_RUN_END llama-drawn exit=0\r\n", ""),
            "unknown run": ("K6_LISTED_DONE", "K6_RUN_BEGIN 9\r\nK6_RUN_END 9 exit=0\r\nK6_LISTED_DONE"),
            "unfinished": ("K6_LISTED_DONE", "K6_LISTED_DON"),
            "leak": ("free_after=5", "free_after=4"),
            "an unknown call": ("== files left", "linux: PID 6 (x) syscall 99 -> -ENOSYS\r\n== files left"),
            "a failed gate check": ("72 checks passed, 0 failed", "71 checks passed, 1 failed"),
            "the random text of the other run": ("d" * 40, "c" * 40),
            "the random text of Linux": ("d" * 40, "a" * 40),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(log.count(old), 1)
                self.assertEqual(self.verdict(log.replace(old, new))[0], 1)

    def test_the_same_failure_on_both_sides_fails(self):
        plants = {
            "half a text": ("llama-greedy", (" open the timer noi", "exit=0")),
            "llama.cpp does not start": ("llama-threads", ("terminating due to uncaught exception\n", "killed")),
            "not what the schema allows": ("llama-schema-3", ('{"color": "blue", "count": 3}' + END, "exit=0")),
            "an answer cut off": ("llama-schema-4", ('{"color": "red", "cou' + END, "exit=0")),
            "NovaCore answers as chat": ("brain", (LINUX["brain"][0].replace("Timer", "Sorry"), "exit=0")),
        }
        for name, (label, result) in plants.items():
            with self.subTest(name):
                self.assertEqual(self.verdict(guest(GUEST | {label: result}), linux=LINUX | {label: result})[0], 1)

    def test_a_character_is_a_lead_byte_and_what_follows_it(self):
        def say(data):
            return tool.fits_schema(tool.settle(b'{"say": "' + data + b'"}' + END.encode()))

        self.assertTrue(say(b"x" * 20))
        self.assertFalse(say(b"x" * 21))
        self.assertFalse(say(b""))
        # f9 leads no character of UTF-8; with its continuation bytes it is one.
        self.assertTrue(say(b"x" * 19 + b"\xf9\x8c\xa4\x92"))
        self.assertFalse(say(b"x" * 20 + b"\xf9\x8c\xa4\x92"))

    def test_skips_say_so(self):
        for name, args in {"not root": {"uid": 1000}, "no llama.cpp": {"llama": False}}.items():
            with self.subTest(name):
                code, out = self.verdict(guest(GUEST), **args)
                self.assertEqual(code, 2)
                self.assertIn("SKIP K6-15", out)


class ModelTests(unittest.TestCase):
    def test_the_file_is_laid_out_as_gguf(self):
        """docs/gguf.md in the ggml repository: magic, version 3, counts; the
        tensor data starts at a multiple of 32 and fills the rest of the file."""
        blob = load("gen-tiny-gguf").model()
        magic, version, tensors, pairs = struct.unpack_from("<4sIQQ", blob)
        self.assertEqual((magic, version), (b"GGUF", 3))
        at = 24
        sizes = {4: 4, 5: 4, 6: 4}  # uint32, int32, float32

        def text():
            nonlocal at
            n = struct.unpack_from("<Q", blob, at)[0]
            at += 8 + n
            return blob[at - n:at].decode()

        meta = {}
        for _ in range(pairs):
            key, kind = text(), struct.unpack_from("<I", blob, at)[0]
            at += 4
            if kind == 9:
                inner, count = struct.unpack_from("<IQ", blob, at)
                at += 12
                meta[key] = [text() for _ in range(count)] if inner == 8 else count
                at += 0 if inner == 8 else count * sizes[inner]
            elif kind == 8:
                meta[key] = text()
            else:
                meta[key] = struct.unpack_from("<I", blob, at)[0]
                at += sizes[kind]
        end = 0
        for _ in range(tensors):
            name, dims = text(), struct.unpack_from("<I", blob, at)[0]
            *shape, kind, offset = struct.unpack_from(f"<{dims}QIQ", blob, at + 4)
            at += 4 + 8 * dims + 12
            count = 1
            for d in shape:
                count *= d
            self.assertEqual(offset, end, name)
            # float32 is 4 bytes; Q4_0 is 18 bytes for 32 weights.
            size = {0: count * 4, 2: count // 32 * 18}[kind]
            end = offset + (size + 31) // 32 * 32
        self.assertEqual((at + 31) // 32 * 32 + end, len(blob))
        self.assertEqual(meta["general.architecture"], "llama")
        words = meta["tokenizer.ggml.tokens"]
        self.assertEqual(len(words), meta["llama.vocab_size"])
        self.assertEqual(len(words), len(set(words)))
        self.assertEqual(meta["tokenizer.ggml.scores"], len(words))


if __name__ == "__main__":
    unittest.main()
