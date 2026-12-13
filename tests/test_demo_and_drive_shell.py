#!/usr/bin/env python3
"""Host tests for tools/demo-w2-detection.py and tools/drive-shell.py.

Oracles are independent of the code under test:
- demo-w2-detection GPT header/entry layout is checked directly against
  UEFI Spec 2.10 §5.3.2 offsets and zlib.crc32;
- drive-shell socket framing, response-window extraction (echoes excluded),
  host-UTC bracketing, sendkey char validation, and resource cleanup are
  verified over real loopback TCP sockets with an in-process peer.

Run: python -W error::ResourceWarning tests/test_demo_and_drive_shell.py
"""

from __future__ import annotations

import gc
import hashlib
import importlib.util
import io
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


demo_w2 = _load("demo_w2_detection_mod", "demo-w2-detection.py")
drive_shell = _load("drive_shell_mod", "drive-shell.py")
verify_disk = _load("verify_disk_mod", "verify-disk.py")


def _make_build_inputs(base: Path, custom_conf: bool = False):
    kdir = base / "kernel"
    (kdir / "src").mkdir(parents=True)
    ldir = base / "limine"
    ldir.mkdir()
    elf = base / "nucleus.elf"
    elf_bytes = b"\x7fELF" + b"K" * 128
    elf.write_bytes(elf_bytes)
    (ldir / "BOOTX64.EFI").write_bytes(b"BOOTX64" * 16)
    (ldir / "BOOTIA32.EFI").write_bytes(b"BOOTIA32" * 16)
    (ldir / "limine-bios.sys").write_bytes(b"BIOSSYS" * 16)
    digest = hashlib.blake2b(elf_bytes, digest_size=64).hexdigest()
    default_conf = kdir / "limine.conf"
    default_conf.write_bytes(f"timeout: 0\n/NOVA\npath: boot(1):/NUCLEUS#{digest}\n".encode("ascii"))
    if custom_conf:
        conf = base / "custom.conf"
        conf.write_bytes(f"timeout: 1\n/CUSTOM\npath: boot(1):/NUCLEUS#{digest}\n".encode("ascii"))
    else:
        conf = default_conf
    return kdir, ldir, elf, conf


class TestDemoW2Detection(unittest.TestCase):
    def test_custom_output_path_and_custom_conf_from_other_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            kdir, ldir, elf, conf = _make_build_inputs(t, custom_conf=True)
            out = t / "nested" / "out" / "defective.hdd"
            other_cwd = t / "cwd"
            other_cwd.mkdir()

            res = subprocess.run(
                [
                    sys.executable,
                    str(TOOLS / "demo-w2-detection.py"),
                    str(kdir),
                    str(ldir),
                    str(elf),
                    str(conf),
                    "--output",
                    str(out),
                ],
                cwd=str(other_cwd),
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertNotIn("conf", res.stdout.lower())
            self.assertTrue(out.is_file())
            self.assertFalse((other_cwd / "build" / "nova-old-layout.hdd").exists())

            img = out.read_bytes()
            sector = 512
            last_lba = 81919
            # Independent UEFI 2.10 §5.3.2 verification of backup header & relocated array.
            bh = bytearray(img[last_lba * sector : last_lba * sector + 92])
            self.assertEqual(bh[0:8], b"EFI PART")
            last_usable = struct.unpack_from("<Q", bh, 48)[0]
            part_entry_lba = struct.unpack_from("<Q", bh, 72)[0]
            recorded_hdr_crc = struct.unpack_from("<I", bh, 16)[0]
            bh_zero_crc = bytearray(bh)
            struct.pack_into("<I", bh_zero_crc, 16, 0)
            self.assertEqual(recorded_hdr_crc, zlib.crc32(bytes(bh_zero_crc)) & 0xFFFFFFFF)
            self.assertEqual(last_usable, 81886)
            self.assertEqual(part_entry_lba, 81791)

            primary_entries = img[2 * sector : 2 * sector + 32 * sector]
            relocated_entries = img[81791 * sector : 81791 * sector + 32 * sector]
            cleared_slot = img[81887 * sector : 81887 * sector + 32 * sector]
            self.assertEqual(relocated_entries, primary_entries)
            self.assertEqual(cleared_slot, b"\x00" * (32 * sector))

            # Because custom `conf` is passed to load_expectations too, only layout/GPT
            # checks fail — not a spurious conf mismatch.
            expect = verify_disk.load_expectations(kdir, ldir, kernel_elf=elf, conf=conf)
            failures = verify_disk.verify_image(img, expect)
            self.assertTrue(any("LastUsableLBA" in f or "backup entry array" in f for f in failures), failures)
            self.assertFalse(any("conf" in f.lower() for f in failures), failures)

    def test_missing_elf_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            kdir, ldir, elf, conf = _make_build_inputs(t)
            elf.unlink()
            out = t / "fail.hdd"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = demo_w2.main([str(kdir), str(ldir), str(elf), str(conf), "-o", str(out)])
            self.assertEqual(rc, 1)
            self.assertIn("make-esp.py failed", buf.getvalue())


class _FakeProc:
    def __init__(self, thread: threading.Thread, rc: int = 0):
        self._thread = thread
        self.returncode = rc
        self.killed = False

    def poll(self):
        return None if self._thread.is_alive() else self.returncode

    def wait(self, timeout=None):
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            raise subprocess.TimeoutExpired("fake-qemu", timeout)
        return self.returncode

    def kill(self):
        self.killed = True


def _run_fake_qemu(ser_port: int, mon_port: int, replies: dict[str, bytes],
                   fragment_bytes: bool = False, stop_event: threading.Event | None = None):
    mon = socket.create_connection(("127.0.0.1", mon_port), timeout=5)
    ser = socket.create_connection(("127.0.0.1", ser_port), timeout=5)
    try:
        ser.sendall(b"NOVA/Nucleus\r\nnova> ")
        typed = []
        mon_buf = b""
        mon.settimeout(0.2)
        while not (stop_event and stop_event.is_set()):
            try:
                chunk = mon.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            mon_buf += chunk
            while b"\n" in mon_buf:
                line, mon_buf = mon_buf.split(b"\n", 1)
                cmd = line.decode("ascii", errors="replace").strip()
                if cmd == "quit":
                    return
                if cmd.startswith("sendkey "):
                    key = cmd[len("sendkey "):]
                    if key == "ret":
                        verb = "".join(typed)
                        typed.clear()
                        payload = replies[verb] + b"nova> "
                        if fragment_bytes:
                            for i in range(0, len(payload), 3):
                                ser.sendall(payload[i : i + 3])
                                time.sleep(0.002)
                        else:
                            ser.sendall(payload)
                    else:
                        typed.append(key)
                        ser.sendall(key.encode("ascii"))
    finally:
        ser.close()
        mon.close()


class TestDriveShell(unittest.TestCase):
    def setUp(self):
        drive_shell.FAILURES.clear()

    def tearDown(self):
        drive_shell.FAILURES.clear()

    def test_validate_verbs_and_type_line_rejects_unsendable_chars(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertTrue(drive_shell.validate_verbs(["help", "time", "ver", "mem9"]))
            self.assertEqual(drive_shell.FAILURES, [])
            self.assertFalse(drive_shell.validate_verbs(["time", "bad!"]))
            self.assertEqual(len(drive_shell.FAILURES), 1)

        drive_shell.FAILURES.clear()
        ser_a, ser_b = socket.socketpair()
        mon_a, mon_b = socket.socketpair()
        try:
            ses = drive_shell.ShellSession(ser_a, mon_a)
            mon_b.settimeout(0.2)
            with redirect_stdout(buf):
                res = ses.type_line("bad-verb", 1, "bad-verb")
            self.assertIsNone(res)
            self.assertEqual(len(drive_shell.FAILURES), 1)
            self.assertIn("is not sendable", buf.getvalue())
            with self.assertRaises(socket.timeout):
                mon_b.recv(64)

            # Valid type_line extracts ONLY the post-Enter response window (echo excluded).
            drive_shell.FAILURES.clear()
            mon_b.settimeout(5.0)
            ses.buf.extend(b"nova> ")

            def _echo_and_reply():
                seen = b""
                while True:
                    chunk = mon_b.recv(1024)
                    if not chunk:
                        break
                    seen += chunk
                    while b"\n" in seen:
                        line, seen = seen.split(b"\n", 1)
                        cmd = line.decode("ascii").strip()
                        if cmd == "sendkey ret":
                            ser_b.sendall(b"\r\nnucleus 0.1.0\r\nnova> ")
                            return
                        if cmd.startswith("sendkey "):
                            ser_b.sendall(cmd[len("sendkey "):].encode("ascii"))

            t = threading.Thread(target=_echo_and_reply, daemon=True)
            t.start()
            win = ses.type_line("ver", 3, "ver")
            t.join(timeout=5)
            self.assertEqual(drive_shell.FAILURES, [])
            self.assertEqual(win, b"\r\nnucleus 0.1.0\r\nnova> ")
            self.assertNotIn(b"ver", win)
        finally:
            ser_a.close()
            ser_b.close()
            mon_a.close()
            mon_b.close()

    def test_wait_tail_buffered_fragmented_and_eof(self):
        ser_a, ser_b = socket.socketpair()
        mon_a, mon_b = socket.socketpair()
        try:
            ses = drive_shell.ShellSession(ser_a, mon_a)
            # Already-buffered suffix returns immediately even with tiny timeout.
            ses.buf.extend(b"boot\r\nnova> ")
            self.assertTrue(ses.wait_tail(b"nova> ", 0.01, "already-buffered"))

            # Chunked framing across multiple recv calls.
            ses.buf.clear()

            def _send_chunks():
                for part in (b"echo ", b"no", b"va>", b" "):
                    ser_b.sendall(part)
                    time.sleep(0.02)

            t = threading.Thread(target=_send_chunks, daemon=True)
            t.start()
            self.assertTrue(ses.wait_tail(b"nova> ", 2.0, "chunked prompt"))
            t.join(timeout=2)

            # Premature EOF returns False without hanging.
            ser_b.close()
            ses.buf.clear()
            self.assertFalse(ses.wait_tail(b"nova> ", 1.0, "closed stream"))
        finally:
            ser_a.close()
            mon_a.close()
            mon_b.close()

    def test_cli_skips_and_invalid_verbs_fail_before_qemu(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fake_qemu = t / "qemu.exe"
            fake_qemu.write_bytes(b"")
            fake_img = t / "nova.hdd"
            fake_img.write_bytes(b"")
            slog = t / "serial.log"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_no_qemu = drive_shell.main([
                    "--qemu", str(t / "missing-qemu"),
                    "--image", str(fake_img),
                    "--expect-verbs", "time",
                    "--serial-log", str(slog),
                ])
                rc_no_img = drive_shell.main([
                    "--qemu", str(fake_qemu),
                    "--image", str(t / "missing.hdd"),
                    "--expect-verbs", "time",
                    "--serial-log", str(slog),
                ])
                rc_empty = drive_shell.main([
                    "--qemu", str(fake_qemu),
                    "--image", str(fake_img),
                    "--expect-verbs", ",,,",
                    "--serial-log", str(slog),
                ])
                rc_bad_char = drive_shell.main([
                    "--qemu", str(fake_qemu),
                    "--image", str(fake_img),
                    "--expect-verbs", "time,bad!",
                    "--serial-log", str(slog),
                ])
            self.assertEqual(rc_no_qemu, 2)
            self.assertEqual(rc_no_img, 2)
            self.assertEqual(rc_empty, 2)
            self.assertEqual(rc_bad_char, 1)
            self.assertIn("is not sendable", buf.getvalue())

    def test_run_session_end_to_end_and_oracle_failures(self):
        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always", ResourceWarning)
            self._run_session_end_to_end_and_oracle_failures_body()
            gc.collect()
        res_warnings = [w for w in caught_warnings if issubclass(w.category, ResourceWarning)]
        self.assertEqual(res_warnings, [], msg=str([str(w.message) for w in res_warnings]))

    def _run_session_end_to_end_and_oracle_failures_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Passing session over loopback TCP with fragmented serial output.
            ser_l, ser_port = drive_shell.listen_free()
            mon_l, mon_port = drive_shell.listen_free()
            slog = t / "pass.log"
            slog.with_suffix(".qemu-err.log").write_text("", encoding="utf-8")
            now_utc = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
            replies = {
                "help": b"\r\ncommands: help time ver mem\r\n",
                "time": f"\r\nutc: {now_utc}\r\n".encode("ascii"),
                "ver": b"\r\nnucleus 0.1.0\r\n",
                "mem": b"\r\nentries: 12\r\n",
                "zz": b"\r\nunknown command: zz\r\n",
            }
            stop_ev = threading.Event()
            peer = threading.Thread(
                target=_run_fake_qemu,
                args=(ser_port, mon_port, replies, True, stop_ev),
                daemon=True,
            )
            peer.start()
            proc = _FakeProc(peer, rc=0)
            args = SimpleNamespace(boot_timeout=5, key_timeout=3, bracket=120)
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    rc = drive_shell.run_session(proc, ser_l, mon_l, ["time", "ver", "mem"], args, slog)
            finally:
                stop_ev.set()
                ser_l.close()
                mon_l.close()
                peer.join(timeout=5)
            self.assertEqual(rc, 0, msg=buf.getvalue())
            self.assertEqual(drive_shell.FAILURES, [])
            self.assertIn(b"unknown command: zz", slog.read_bytes())

            # 2. Failing oracle session: stale UTC + wrong zz control reply -> exit 1.
            ser_l2, ser_port2 = drive_shell.listen_free()
            mon_l2, mon_port2 = drive_shell.listen_free()
            slog2 = t / "fail.log"
            slog2.with_suffix(".qemu-err.log").write_text("", encoding="utf-8")
            bad_replies = {
                "help": b"\r\ncommands: help time\r\n",
                "time": b"\r\nutc: 1999-01-01T00:00:00\r\n",
                "zz": b"\r\nignored\r\n",
            }
            stop_ev2 = threading.Event()
            peer2 = threading.Thread(
                target=_run_fake_qemu,
                args=(ser_port2, mon_port2, bad_replies, False, stop_ev2),
                daemon=True,
            )
            peer2.start()
            proc2 = _FakeProc(peer2, rc=0)
            buf2 = io.StringIO()
            try:
                with redirect_stdout(buf2):
                    rc2 = drive_shell.run_session(proc2, ser_l2, mon_l2, ["time"], args, slog2)
            finally:
                stop_ev2.set()
                ser_l2.close()
                mon_l2.close()
                peer2.join(timeout=5)
            self.assertEqual(rc2, 1, msg=buf2.getvalue())
            self.assertIn("guest clock sits in the host-UTC bracket (+/-120s)", drive_shell.FAILURES)
            self.assertIn("control `zz` got `unknown command: zz` (keystrokes round-trip)", drive_shell.FAILURES)


if __name__ == "__main__":
    unittest.main(verbosity=2)
