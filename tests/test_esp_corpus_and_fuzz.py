#!/usr/bin/env python3
"""Host tests for tools/make-esp.py, tools/gen-fat32-corpus.py, tools/fuzz-disk.py,
tools/fuzz-fat32.py, and tools/fuzz-package.py.

Oracles are independent of the builders:
- GPT layout and header CRCs are checked against UEFI Spec 2.10 §5.2-5.3 and zlib.crc32;
- FAT32 corpus bytes are checked against Microsoft EFISP01 §6.2 rotation checksum,
  tools/fat32-corpus-manifest.json, and tools/verify-fat32.py;
- Generated ESP disk images are checked by tools/verify-disk.py.

Run: python -W error::ResourceWarning tests/test_esp_corpus_and_fuzz.py
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


make_esp = _load("make_esp_mod", "make-esp.py")
verify_disk = _load("verify_disk_mod", "verify-disk.py")
gen_corpus = _load("gen_fat32_corpus_mod", "gen-fat32-corpus.py")
verify_fat32 = _load("verify_fat32_mod", "verify-fat32.py")
fuzz_disk = _load("fuzz_disk_mod", "fuzz-disk.py")
fuzz_fat32 = _load("fuzz_fat32_mod", "fuzz-fat32.py")
fuzz_package = _load("fuzz_package_mod", "fuzz-package.py")


class TestMakeEsp(unittest.TestCase):
    def test_sfn_and_needs_lfn_rules(self):
        self.assertEqual(make_esp.Fat16.sfn("."), b".          ")
        self.assertEqual(make_esp.Fat16.sfn(".."), b"..         ")
        self.assertFalse(make_esp.Fat16._needs_lfn("."))
        self.assertFalse(make_esp.Fat16._needs_lfn(".."))

        self.assertEqual(make_esp.Fat16.sfn("BOOTX64.EFI"), b"BOOTX64 EFI")
        self.assertFalse(make_esp.Fat16._needs_lfn("BOOTX64.EFI"))

        self.assertEqual(make_esp.Fat16.sfn("limine.conf"), b"LIMINE~1CON")
        self.assertTrue(make_esp.Fat16._needs_lfn("limine.conf"))

        # Multi-dot filenames must not embed '.' inside the 8.3 extension.
        sfn_multi = make_esp.Fat16.sfn("foo.bar.txt")
        self.assertEqual(sfn_multi, b"FOOBAR~1TXT")
        self.assertNotIn(b".", sfn_multi)
        self.assertTrue(make_esp.Fat16._needs_lfn("foo.bar.txt"))

        with self.assertRaises(ValueError):
            make_esp.Fat16.sfn(".hidden")

    def test_add_file_empty_and_lfn_collision(self):
        fat = make_esp.Fat16(make_esp.ESP_SECTORS)
        # Empty file still allocates one cluster cleanly without errors.
        fat.add_file(fat.root, 0, "EMPTY.TXT", b"")
        size = struct.unpack_from("<I", fat.root, 28)[0]
        first_cluster = struct.unpack_from("<H", fat.root, 26)[0]
        self.assertEqual(size, 0)
        self.assertEqual(first_cluster, 2)

        # LFN entry for "limine.conf" needs slot 0 when placed at slot 1, colliding with EMPTY.TXT.
        with self.assertRaises(RuntimeError):
            fat.add_file(fat.root, 1, "limine.conf", b"data")

    def test_build_gpt_image_rejects_bad_esp_size(self):
        with self.assertRaises(ValueError):
            make_esp.build_gpt_image(b"\x00" * 512)

    def test_make_esp_end_to_end_and_missing_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            kdir = t / "kernel"
            (kdir / "src").mkdir(parents=True)
            ldir = t / "limine"
            ldir.mkdir()
            elf = t / "nucleus.elf"
            out = t / "nova.hdd"

            elf_bytes = b"\x7fELF" + b"K" * 128
            elf.write_bytes(elf_bytes)
            (ldir / "BOOTX64.EFI").write_bytes(b"BOOTX64" * 16)
            (ldir / "BOOTIA32.EFI").write_bytes(b"BOOTIA32" * 16)
            (ldir / "limine-bios.sys").write_bytes(b"BIOSSYS" * 16)
            digest = hashlib.blake2b(elf_bytes, digest_size=64).hexdigest()
            conf = kdir / "limine.conf"
            conf.write_bytes(f"timeout: 0\n/NOVA\npath: boot(1):/NUCLEUS#{digest}\n".encode("ascii"))

            orig_argv = sys.argv
            try:
                sys.argv = ["make-esp.py", str(kdir), str(ldir), str(out), str(elf), str(conf)]
                rc = make_esp.main()
            finally:
                sys.argv = orig_argv
            self.assertEqual(rc, 0)

            img = out.read_bytes()
            self.assertEqual(len(img), 81920 * 512)
            # Independent UEFI 2.10 §5.2-5.3 checks on MBR & GPT headers.
            self.assertEqual(img[510:512], b"\x55\xaa")
            self.assertEqual(img[446 + 4], 0xEE)
            ph = img[512 : 512 + 92]
            bh = img[81919 * 512 : 81919 * 512 + 92]
            self.assertEqual(ph[0:8], b"EFI PART")
            self.assertEqual(bh[0:8], b"EFI PART")
            self.assertEqual(struct.unpack_from("<Q", ph, 48)[0], 81886)
            ph_zero = bytearray(ph)
            struct.pack_into("<I", ph_zero, 16, 0)
            self.assertEqual(struct.unpack_from("<I", ph, 16)[0], zlib.crc32(ph_zero) & 0xFFFFFFFF)

            # Independent structural verification via verify-disk.py (pre-bios-install).
            expect = verify_disk.load_expectations(kdir, ldir, kernel_elf=elf, conf=conf)
            fails = [f for f in verify_disk.verify_image(img, expect) if "MBR" not in f and "BIOS" not in f]
            self.assertEqual(fails, [], f"unexpected verify-disk failures: {fails}")

            # Config citing module_path without fat32_corpus.img must fail loudly.
            bad_conf = kdir / "limine-selftest.conf"
            bad_conf.write_bytes(b"module_path: boot():/fat32-corpus.img\n")
            try:
                sys.argv = ["make-esp.py", str(kdir), str(ldir), str(out), str(elf), str(bad_conf)]
                with self.assertRaises(SystemExit):
                    make_esp.main()
            finally:
                sys.argv = orig_argv


class TestGenFat32Corpus(unittest.TestCase):
    def test_short_name_checksum_matches_efisp01_formula(self):
        # EFISP01 §6.2: rotate right 8-bit sum and add next byte.
        def spec_chk(short11: bytes) -> int:
            s = 0
            for b in short11:
                s = ((s >> 1) | ((s & 1) << 7)) + b
                s &= 0xFF
            return s

        for sample in (b"SIMPLE  TXT", b"HELLOW~1TXT", b"FAT32-~1IMG"):
            self.assertEqual(gen_corpus.short_name_checksum(sample), spec_chk(sample))

    def test_lfn_entries_layout_and_padding(self):
        short = b"THISF~1 TXT"
        name = "this-filename-requires-three-lfn-directory-slots.txt"
        slots = gen_corpus.lfn_entries(name, short)
        expected_slots = (len(name) + 1 + 12) // 13
        self.assertEqual(len(slots), expected_slots)
        self.assertEqual(slots[0][0], 0x40 | expected_slots)
        self.assertEqual(slots[-1][0], 1)
        chk = gen_corpus.short_name_checksum(short)
        for s in slots:
            self.assertEqual(len(s), 32)
            self.assertEqual(s[11], 0x0F)
            self.assertEqual(s[12], 0)
            self.assertEqual(s[13], chk)

    def test_build_image_determinism_manifest_and_verify_fat32(self):
        img1, cases1 = gen_corpus.build_image()
        img2, cases2 = gen_corpus.build_image()
        self.assertEqual(cases1, cases2)
        self.assertEqual(
            hashlib.sha256(img1).hexdigest(),
            hashlib.sha256(img2).hexdigest(),
        )
        committed_man = json.loads((TOOLS / "fat32-corpus-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(img1), committed_man["bytes"])
        self.assertEqual(len(cases1), len(committed_man["cases"]))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "corpus.img"
            p.write_bytes(img1)
            verify_fat32.findings.clear()
            orig_argv = sys.argv
            try:
                sys.argv = ["verify-fat32.py", str(p)]
                rc = verify_fat32.main()
            finally:
                sys.argv = orig_argv
            self.assertEqual(rc, 0, f"verify-fat32 findings: {verify_fat32.findings}")


class TestFuzzTools(unittest.TestCase):
    def test_fuzz_disk_classify_boundaries(self):
        ranges = [(0, 10, "exact"), (20, 30, "presence")]
        starts = [r[0] for r in ranges]
        self.assertEqual(fuzz_disk.classify(0, starts, ranges), "exact")
        self.assertEqual(fuzz_disk.classify(9, starts, ranges), "exact")
        self.assertEqual(fuzz_disk.classify(10, starts, ranges), "none")
        self.assertEqual(fuzz_disk.classify(19, starts, ranges), "none")
        self.assertEqual(fuzz_disk.classify(20, starts, ranges), "presence")
        self.assertEqual(fuzz_disk.classify(30, starts, ranges), "none")

    def test_fuzz_fat32_init_failure_cleans_handle_and_temp_file(self):
        img_bytes, _ = gen_corpus.build_image()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "corpus.img"
            p.write_bytes(img_bytes)
            before = {f.name for f in Path(tempfile.gettempdir()).glob("d3-fat32-*.img")}
            orig_build = fuzz_fat32.Fuzzer._build_probes

            def boom(self):
                raise RuntimeError("injected init error")

            fuzz_fat32.Fuzzer._build_probes = boom
            try:
                with self.assertRaises(RuntimeError):
                    fuzz_fat32.Fuzzer(verify_fat32, p, iterations=1, seed=1)
            finally:
                fuzz_fat32.Fuzzer._build_probes = orig_build
            after = {f.name for f in Path(tempfile.gettempdir()).glob("d3-fat32-*.img")}
            self.assertEqual(before, after, "failed Fuzzer.__init__ leaked temp file")

    def test_fuzz_fat32_context_manager_and_classify(self):
        img_bytes, _ = gen_corpus.build_image()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "corpus.img"
            p.write_bytes(img_bytes)
            with fuzz_fat32.Fuzzer(verify_fat32, p, iterations=1, seed=1) as fz:
                self.assertTrue(fz.baseline())
                self.assertEqual(fz.classify(510, 0), fuzz_fat32.STRUCTURAL)
                fat2_off = fz.layout.fat_off + fz.layout.fatsz * fz.layout.bps
                self.assertEqual(fz.classify(fat2_off, 0), fuzz_fat32.FAT2)
                self.assertEqual(fz.classify(len(img_bytes) - 1, 0), fuzz_fat32.DATA)
                tmp_path = fz.tmp
                fh = fz.fh
            self.assertTrue(fh.closed)
            self.assertFalse(tmp_path.exists())

    def test_fuzz_package_effective_object_and_main(self):
        nt, _vm = fuzz_package.load_modules()
        fix = json.loads((ROOT / "tests" / "fixtures" / "ed25519-openssl.json").read_text(encoding="ascii"))
        m = json.loads(fix["manifest"]["json"])
        raw_a = nt.dump_manifest(m).encode("utf-8")
        raw_b = json.dumps(m, indent=4).encode("utf-8")
        self.assertEqual(fuzz_package.effective_object(raw_a), fuzz_package.effective_object(raw_b))

        m_tamper = dict(m, manifest_version=99)
        self.assertNotEqual(
            fuzz_package.effective_object(raw_a),
            fuzz_package.effective_object(json.dumps(m_tamper).encode("utf-8")),
        )

        fuzz_package._TOTALS["crash"] = 0
        fuzz_package._TOTALS["false_pass"] = 0
        orig_argv = sys.argv
        try:
            sys.argv = ["fuzz-package.py", "5"]
            rc = fuzz_package.main()
        finally:
            sys.argv = orig_argv
        self.assertEqual(rc, 0)
        self.assertEqual(fuzz_package._TOTALS["crash"], 0)
        self.assertEqual(fuzz_package._TOTALS["false_pass"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
