#!/usr/bin/env python3
"""W2 mutation test: the verifier must catch the defect this work order was
created for.

The pre-W2 builder placed the backup GPT entry array at
    IMAGE_SECTORS - 1 - 128 = 81791
while declaring LastUsableLBA = IMAGE_SECTORS - 34 = 81886 — the declared
usable range covered the backup array itself, and the old verifier never
checked the field.

This script:
  1. builds a correct image with tools/make-esp.py (as check.sh does),
  2. patches ONLY the GPT bookkeeping: moves the 16 KiB backup entry array
     back to LBA 81791, points both the backup header at it, recomputes the
     two header CRC32s, and leaves LastUsableLBA = 81886,
  3. runs verify-disk.py and REQUIRES failure, printing which checks fired.

Exit 0 iff the verifier reported the defect; any other outcome exits 1.

Usage: py tools/demo-w2-detection.py [kernel_dir] [limine_bin_dir] [elf] [conf] [--output PATH]
"""

from __future__ import annotations

import argparse
import importlib.util
import struct
import subprocess
import sys
import zlib
from pathlib import Path

SECTOR = 512
IMAGE_SECTORS = 81920
LAST_LBA = IMAGE_SECTORS - 1
GOOD_BAK_ENTRIES = IMAGE_SECTORS - 1 - 32   # 81887 (correct, post-W2)
OLD_BAK_ENTRIES = IMAGE_SECTORS - 1 - 128   # 81791 (the pre-W2 defect)
LAST_USABLE = IMAGE_SECTORS - 34            # 81886
TOOLS_DIR = Path(__file__).resolve().parent


def crc32(data) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _resealed(h: bytearray) -> bytes:
    struct.pack_into("<I", h, 16, 0)
    struct.pack_into("<I", h, 16, crc32(bytes(h)))
    return bytes(h)


def inject_w2_defect(img_bytes: bytes) -> bytes:
    """Relocate the backup GPT entry array back to LBA 81791 while leaving LastUsableLBA=81886."""
    img = bytearray(img_bytes)
    entries = bytes(img[GOOD_BAK_ENTRIES * SECTOR:(GOOD_BAK_ENTRIES + 32) * SECTOR])
    img[OLD_BAK_ENTRIES * SECTOR:OLD_BAK_ENTRIES * SECTOR + len(entries)] = entries
    img[GOOD_BAK_ENTRIES * SECTOR:(GOOD_BAK_ENTRIES + 32) * SECTOR] = b"\x00" * len(entries)

    ent_crc = crc32(img[2 * SECTOR:2 * SECTOR + 128 * 128])

    # backup header: point PartitionEntryLBA at the defective array
    bh = bytearray(img[LAST_LBA * SECTOR:LAST_LBA * SECTOR + 92])
    struct.pack_into("<Q", bh, 72, OLD_BAK_ENTRIES)
    struct.pack_into("<I", bh, 88, ent_crc)
    # LastUsableLBA (offset 48) is deliberately left at 81886 — that overlap
    # is the defect.
    assert struct.unpack_from("<Q", bh, 48)[0] == LAST_USABLE
    img[LAST_LBA * SECTOR:LAST_LBA * SECTOR + 92] = _resealed(bh)

    # primary header: entry array unchanged at LBA 2, but its CRC covers the
    # entries (unchanged) — recompute anyway so ONLY the layout defect can fail
    ph = bytearray(img[SECTOR:SECTOR + 92])
    struct.pack_into("<I", ph, 88, ent_crc)
    img[SECTOR:SECTOR + 92] = _resealed(ph)
    return bytes(img)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("kernel_dir", nargs="?", default="kernel")
    ap.add_argument("limine_bin_dir", nargs="?", default=".freebuff/ref/limine/limine-binary")
    ap.add_argument("elf", nargs="?", default=None)
    ap.add_argument("conf", nargs="?", default=None)
    ap.add_argument("-o", "--output", default="build/nova-old-layout.hdd",
                    help="output disk image path (default: build/nova-old-layout.hdd)")
    args = ap.parse_args(argv)

    kernel_dir = Path(args.kernel_dir)
    limine_bin = Path(args.limine_bin_dir)
    elf = (Path(args.elf) if args.elf is not None else
           kernel_dir / "target/x86_64-unknown-none/release/nucleus")
    conf = Path(args.conf) if args.conf is not None else kernel_dir / "limine.conf"

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)

    # 1. correct image, straight from the builder
    r = subprocess.run([sys.executable, str(TOOLS_DIR / "make-esp.py"),
                        str(kernel_dir), str(limine_bin), str(out),
                        str(elf), str(conf)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout + r.stderr)
        print("demo-w2: make-esp.py failed")
        return 1

    defective = inject_w2_defect(out.read_bytes())
    out.write_bytes(defective)
    print(f"demo-w2: wrote {out} with backup entry array at LBA {OLD_BAK_ENTRIES} "
          f"and LastUsableLBA {LAST_USABLE}")

    # 3. the rewritten verifier must report it
    spec = importlib.util.spec_from_file_location("verify_disk", str(TOOLS_DIR / "verify-disk.py"))
    vd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vd)
    expect = vd.load_expectations(kernel_dir, limine_bin, kernel_elf=elf, conf=conf)
    failures = vd.verify_image(defective, expect)

    layout_fails = [f for f in failures
                    if "backup entry array" in f or "LastUsableLBA" in f
                    or "usable" in f]
    print(f"demo-w2: verifier reported {len(failures)} failure(s) on the defective image:")
    for f in failures:
        print(f"    - {f}")

    if not layout_fails:
        print("demo-w2: FAIL — no layout check caught the backup-array/LastUsableLBA overlap")
        return 1
    print(f"demo-w2: PASS — {len(layout_fails)} layout check(s) caught the W2 defect")
    return 0


if __name__ == "__main__":
    sys.exit(main())
