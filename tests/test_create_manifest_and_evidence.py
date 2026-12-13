#!/usr/bin/env python3
"""Host tests for tools/create-manifest.py, tools/sign-manifest.py, and
tools/novacore-evidence.py.

Oracles are independent of the code under test:
- Manifest JSON and bootchain fields are checked against docs/manifest-format.md
  and signed/verified end-to-end with tools/verify-manifest.py;
- novacore-evidence.py scan() is checked across 1 MiB chunk boundaries and
  skip paths; mutate() is checked for CRLF/LF preservation; w6() tamper
  detection is run end-to-end against MemoryStore and CapabilityBroker.

Run: python -W error::ResourceWarning tests/test_create_manifest_and_evidence.py
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


create_manifest = _load("create_manifest_mod", "create-manifest.py")
sign_manifest = _load("sign_manifest_mod", "sign-manifest.py")
verify_manifest = _load("verify_manifest_mod", "verify-manifest.py")
keygen = _load("keygen_mod", "keygen.py")
novacore_evidence = _load("novacore_evidence_mod", "novacore-evidence.py")


class TestCreateAndSignManifest(unittest.TestCase):
    def _setup_release(self, t: Path):
        key_dir = t / "keys"
        self.assertEqual(keygen.main(["--out-dir", str(key_dir)]), 0)
        pkg = t / "mathd.bin"
        pkg.write_bytes(b"mathd-binary-bytes")
        return key_dir, pkg

    def test_bootchain_manifest_roundtrip_and_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            key_dir, pkg = self._setup_release(t)
            manifest = t / "boot.manifest"
            limine_bytes = b"limine-stage2-bytes"
            kernel_bytes = b"kernel-elf-bytes"
            (t / "limine.bin").write_bytes(limine_bytes)
            (t / "nova-kernel.bin").write_bytes(kernel_bytes)
            limine_hash = hashlib.sha256(limine_bytes).hexdigest()
            kernel_hash = hashlib.sha256(kernel_bytes).hexdigest()

            rc = create_manifest.main([
                "--version", "0.3.0",
                "--sequence", "7",
                "--package", f"mathd:0.3.0:{pkg}",
                "--capabilities", "mathd:compute:verify",
                "--description", "bootchain test",
                "--limine-version", "12.9.0",
                "--limine-hash", limine_hash,
                "--limine-size", str(len(limine_bytes)),
                "--kernel-id", "nova-kernel",
                "--kernel-version", "0.1.0",
                "--kernel-hash", kernel_hash,
                "--kernel-size", str(len(kernel_bytes)),
                "--public-key", str(key_dir / "root.pub"),
                "--output", str(manifest),
            ])
            self.assertEqual(rc, 0)
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["bootchain"]["limine"]["sha256"], limine_hash)
            self.assertEqual(data["bootchain"]["limine"]["size"], len(limine_bytes))
            self.assertEqual(data["bootchain"]["kernel"]["id"], "nova-kernel")
            self.assertEqual(data["bootchain"]["kernel"]["size"], len(kernel_bytes))

            self.assertEqual(sign_manifest.main([str(manifest), str(key_dir / "root.priv")]), 0)
            state = t / "state.json"
            state.write_text('{"release_sequence": 6}\n', encoding="utf-8")
            self.assertEqual(
                verify_manifest.main([
                    str(manifest),
                    "--public-key", str(key_dir / "root.pub"),
                    "--files", str(t),
                    "--state", str(state),
                    "--accept",
                ]),
                0,
            )
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), {"release_sequence": 7})

    def test_kernel_only_flags_and_zero_sizes_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            key_dir, pkg = self._setup_release(t)
            h = "a" * 64
            base = [
                "--version", "0.3.0",
                "--sequence", "1",
                "--package", f"mathd:0.3.0:{pkg}",
                "--public-key", str(key_dir / "root.pub"),
            ]

            # Kernel bootchain flags without --limine-* must fail, never silently drop bootchain.
            out_kernel_only = t / "kernel-only.manifest"
            rc = create_manifest.main(base + [
                "--kernel-id", "nova-kernel",
                "--kernel-version", "0.1.0",
                "--kernel-hash", h,
                "--kernel-size", "1024",
                "--output", str(out_kernel_only),
            ])
            self.assertEqual(rc, 2)
            self.assertFalse(out_kernel_only.exists())

            # Non-positive sizes (0 or negative) must fail cleanly.
            for bad_size in ("0", "-5"):
                out_bad_sz = t / f"sz-{bad_size}.manifest"
                rc_sz = create_manifest.main(base + [
                    "--limine-version", "12.9.0",
                    "--limine-hash", h,
                    "--limine-size", bad_size,
                    "--kernel-id", "nova-kernel",
                    "--kernel-version", "0.1.0",
                    "--kernel-hash", h,
                    "--kernel-size", "1024",
                    "--output", str(out_bad_sz),
                ])
                self.assertEqual(rc_sz, 2)
                self.assertFalse(out_bad_sz.exists())

            # Bad hashes, unknown capability package id, empty capability tokens, overwrite refusal.
            rc_bad_hash = create_manifest.main(base + [
                "--limine-version", "12.9.0",
                "--limine-hash", "Z" * 64,
                "--limine-size", "100",
                "--kernel-id", "nova-kernel",
                "--kernel-version", "0.1.0",
                "--kernel-hash", h,
                "--kernel-size", "100",
                "--output", str(t / "badhash.manifest"),
            ])
            self.assertEqual(rc_bad_hash, 2)

            rc_empty_cap = create_manifest.main(base + [
                "--capabilities", "ghost:,",
                "--output", str(t / "badcap.manifest"),
            ])
            self.assertEqual(rc_empty_cap, 2)

            existing = t / "exists.manifest"
            existing.write_text("{}", encoding="utf-8")
            self.assertEqual(create_manifest.main(base + ["--output", str(existing)]), 2)

            # sign-manifest rejects missing files and malformed JSON with rc=2.
            self.assertEqual(sign_manifest.main([str(t / "missing.manifest"), str(key_dir / "root.priv")]), 2)
            bad_json = t / "bad.manifest"
            bad_json.write_text("{not json", encoding="utf-8")
            self.assertEqual(sign_manifest.main([str(bad_json), str(key_dir / "root.priv")]), 2)


class TestNovacoreEvidence(unittest.TestCase):
    def test_scan_crosses_1mib_chunk_boundary_and_respects_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            token = b"NOVACANARY_BOUNDARY_TOKEN"
            split_file = t / "split.bin"
            # Place token straddling the exact 1 MiB (1 << 20) read boundary.
            prefix = b"A" * ((1 << 20) - 10)
            split_file.write_bytes(prefix + token + b"B" * 64)

            skip_file = t / "store.jsonl"
            skip_file.write_bytes(token)

            hits, files, total, unreadable = novacore_evidence.scan(
                t, token, {skip_file.resolve()}
            )
            self.assertEqual(hits, [str(split_file)])
            self.assertEqual(files, 1)
            self.assertGreater(total, 0)
            self.assertEqual(unreadable, 0)

    def test_mutate_preserves_crlf_and_rejects_missing_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.py"
            p.write_bytes(b"line1\r\nold_val = 1\r\nline3\r\n")
            orig = novacore_evidence.mutate(p, "old_val = 1\nline3", "new_val = 2\nline3")
            self.assertEqual(p.read_bytes(), b"line1\r\nnew_val = 2\r\nline3\r\n")
            p.write_bytes(orig)
            with self.assertRaises(SystemExit):
                novacore_evidence.mutate(p, "does_not_exist", "x")

    def test_w6_detects_all_seven_memory_mutations_and_both_outbox_probes(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = novacore_evidence.w6()
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("W6 memory log: 7 of 7 mutations detected", out)
        self.assertIn("DETECTED", out)
        self.assertIn("W6 outbox: 2 of 2 probes raised", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
