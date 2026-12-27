#!/usr/bin/env python3
"""Unit tests for tools/atomic-pointer-swap.py.

Test vectors are constructed independently from the PointerBlock layout in
docs/atomic-install-design.md (64-byte block: 4B magic, 1B active_slot,
3B reserved, 4B sequence, 4B timestamp, 32B manifest_path, 4B crc32 at
offset 48, 12B zero padding) and the ISO 3309 / IEEE 802.3 CRC-32 check value.
"""

import contextlib
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "atomic-pointer-swap.py"

_spec = importlib.util.spec_from_file_location("atomic_pointer_swap", TOOL)
aps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(aps)

MAGIC = 0x4E4F5641  # "NOVA"


def build_spec_block(
    *,
    magic: int = MAGIC,
    active_slot: int = 0,
    sequence: int = 1,
    timestamp: int = 1700000000,
    manifest_path: str = "old.manifest",
    crc: int | None = None,
    crc_offset: int = 48,
) -> bytes:
    """Build a 64-byte pointer block independently of struct_pack_pointer."""
    manifest_raw = manifest_path.encode("ascii")[:32].ljust(32, b"\x00")
    header = struct.pack(
        "<IB3sII32s",
        magic,
        active_slot,
        b"\x00\x00\x00",
        sequence,
        timestamp,
        manifest_raw,
    )
    assert len(header) == 48
    if crc is None:
        crc = zlib.crc32(header) & 0xFFFFFFFF
    buf = bytearray(64)
    buf[:48] = header
    buf[crc_offset:crc_offset + 4] = struct.pack("<I", crc)
    return bytes(buf)


class PointerLayoutTests(unittest.TestCase):
    def test_crc32_matches_iso_3309_check_value(self):
        self.assertEqual(aps.crc32(b"123456789"), 0xCBF43926)

    def test_constants_match_64_byte_layout(self):
        self.assertEqual(aps.POINTER_SIZE, 64)
        self.assertEqual(aps.CRC_OFFSET, 48)

    def test_struct_pack_matches_spec_bytes(self):
        packed = aps.struct_pack_pointer(MAGIC, 1, 5, 1700000000, "nova.b")
        expected = build_spec_block(
            active_slot=1, sequence=5, timestamp=1700000000, manifest_path="nova.b"
        )[:48]
        self.assertEqual(len(packed), 48)
        self.assertEqual(packed, expected)


class ReadAndValidateTests(unittest.TestCase):
    def test_read_and_validate_spec_64_byte_block(self):
        block = build_spec_block(
            active_slot=1, sequence=7, timestamp=1700000123, manifest_path="rel-7.json"
        )
        with tempfile.TemporaryDirectory(prefix="aps-read-") as tmpdir:
            ptr = Path(tmpdir) / "pointer.bin"
            ptr.write_bytes(block)
            pb = aps.read_pointer_block(ptr)
        self.assertEqual(pb["magic"], MAGIC)
        self.assertEqual(pb["active_slot"], 1)
        self.assertEqual(pb["sequence"], 7)
        self.assertEqual(pb["timestamp"], 1700000123)
        self.assertEqual(pb["manifest_path"], "rel-7.json")
        self.assertTrue(aps.validate_pointer_block(pb))

    def test_read_pointer_block_rejects_short_file(self):
        with tempfile.TemporaryDirectory(prefix="aps-short-") as tmpdir:
            ptr = Path(tmpdir) / "pointer.bin"
            ptr.write_bytes(b"\x00" * 63)
            with self.assertRaises(ValueError):
                aps.read_pointer_block(ptr)

    def test_validate_rejects_bad_crc_slot_and_magic(self):
        with tempfile.TemporaryDirectory(prefix="aps-bad-") as tmpdir:
            ptr = Path(tmpdir) / "pointer.bin"

            ptr.write_bytes(build_spec_block(crc=0xDEADBEEF))
            self.assertFalse(aps.validate_pointer_block(aps.read_pointer_block(ptr)))

            ptr.write_bytes(build_spec_block(active_slot=2))
            self.assertFalse(aps.validate_pointer_block(aps.read_pointer_block(ptr)))

            ptr.write_bytes(build_spec_block(magic=0xDEADBEEF))
            self.assertFalse(aps.validate_pointer_block(aps.read_pointer_block(ptr)))


class SwapAndCliTests(unittest.TestCase):
    def test_invalid_arguments_raise_before_io(self):
        with self.assertRaisesRegex(ValueError, "Invalid slot: 2"):
            aps.atomic_pointer_swap(Path("nonexistent"), 0, 2, 2, "m")
        with self.assertRaisesRegex(ValueError, "Invalid sequence: 0"):
            aps.atomic_pointer_swap(Path("nonexistent"), 0, 1, 0, "m")

    def test_atomic_pointer_swap_updates_fields_and_crc_at_offset_48(self):
        initial = build_spec_block(active_slot=0, sequence=3, manifest_path="v3.json")
        with tempfile.TemporaryDirectory(prefix="aps-swap-") as tmpdir:
            ptr = Path(tmpdir) / "pointer.bin"
            ptr.write_bytes(initial)
            with contextlib.redirect_stdout(io.StringIO()):
                aps.atomic_pointer_swap(ptr, 0, 1, 4, "v4.json")
            raw = ptr.read_bytes()
            pb = aps.read_pointer_block(ptr)
        self.assertEqual(len(raw), 64)
        self.assertEqual(pb["active_slot"], 1)
        self.assertEqual(pb["sequence"], 4)
        self.assertEqual(pb["manifest_path"], "v4.json")
        self.assertEqual(struct.unpack("<I", raw[48:52])[0], zlib.crc32(raw[:48]) & 0xFFFFFFFF)
        self.assertTrue(aps.validate_pointer_block(pb))

    def test_atomic_pointer_swap_refuses_sequence_rollback(self):
        initial = build_spec_block(active_slot=0, sequence=5, manifest_path="v5.json")
        with tempfile.TemporaryDirectory(prefix="aps-rb-") as tmpdir:
            ptr = Path(tmpdir) / "pointer.bin"
            ptr.write_bytes(initial)
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                aps.atomic_pointer_swap(ptr, 0, 1, 5, "v5-dup.json")
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(ptr.read_bytes(), initial)

    def test_refuses_to_swap_onto_the_slot_already_active(self):
        initial = build_spec_block(active_slot=1, sequence=3, manifest_path="v3.json")
        with tempfile.TemporaryDirectory(prefix="aps-same-") as tmpdir:
            ptr = Path(tmpdir) / "pointer.bin"
            ptr.write_bytes(initial)
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                aps.atomic_pointer_swap(ptr, 0, 1, 4, "v4.json")
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(ptr.read_bytes(), initial)

    def test_cli_succeeds_under_cp1252_stdout(self):
        initial = build_spec_block(active_slot=0, sequence=1, manifest_path="r1.manifest")
        with tempfile.TemporaryDirectory(prefix="aps-cli-") as tmpdir:
            tmp = Path(tmpdir)
            ptr = tmp / "pointer.bin"
            ptr.write_bytes(initial)
            manifest = tmp / "r2.manifest"
            manifest.write_text(
                json.dumps({"release": {"version": "2.0.0", "release_sequence": 2}}),
                encoding="utf-8",
            )
            env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
            res = subprocess.run(
                [sys.executable, str(TOOL), str(manifest), "--pointer-block", str(ptr), "--current-slot", "0"],
                capture_output=True,
                text=True,
                encoding="cp1252",
                env=env,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            raw = ptr.read_bytes()
            pb = aps.read_pointer_block(ptr)
        self.assertIn("ATOMIC SWAP SUCCESSFUL", res.stdout)
        self.assertEqual(pb["active_slot"], 1)
        self.assertEqual(pb["sequence"], 2)
        self.assertEqual(pb["manifest_path"], "r2.manifest")
        self.assertEqual(struct.unpack("<I", raw[48:52])[0], zlib.crc32(raw[:48]) & 0xFFFFFFFF)


if __name__ == "__main__":
    unittest.main()
