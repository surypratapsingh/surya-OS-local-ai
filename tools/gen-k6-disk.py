#!/usr/bin/env python3
"""The files of the K6-17 test: what goes on the boot image and on the pendrive.

`image <build/k6>` writes TREE.BIN, FILES.TXT and RUNS.TXT for the boot image.
`tree <folder>` writes the files of the pendrive; scripts/test-k6-disk.sh has
mtools copy them to a volume that mkfs.fat made. Same files every time. Those in
<folder>/stay are there at the end; the ones in <folder>/gone are copied and
deleted again, to leave holes for the parts of "in pieces.bin".
`break <volume> <broken.bin> <loop> <outside.bin>`, each given by its first
cluster, damages the volume's FAT (Microsoft FAT specification, section 4): after
the first cluster of broken.bin comes none, after that of the folder loop comes
the same again, and after that of outside.bin the last one of the volume and then
the one after the last.

Usage: gen-k6-disk.py image|tree|break ...
"""

import hashlib
import importlib.util
import os
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent
WRITTEN = 1_700_000_000  # 2023-11-14 22:13:20 UTC; FAT keeps even seconds
LATER = 86400 + 7 * 3600 + 37 * 60 + 22  # each file than the one before it


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def noise(name: str, size: int) -> bytes:
    blocks = (hashlib.sha256(f"{name} {i}".encode()).digest() for i in range(size // 32 + 1))
    return b"".join(blocks)[:size]


def files() -> dict[str, bytes]:
    return {
        "models/tiny.gguf": load("gen-tiny-gguf").model(),
        "big.bin": noise("big", 5_000_001),
        "empty.txt": b"",
        "also empty": b"",
        "UPPER.TXT": b"upper\n",
        "lower.txt": b"lower\n",
        "Mixed Case.Name.txt": b"mixed\n",
        # Nothing above U+FFFF: mtools 4.0.43 writes U+F600 for U+1F600.
        "\u00fcn\u00efc\u00f6de \u2211 \u65e5\u672c.txt": b"names\n",
        "n" * 200 + ".txt": b"a long name\n",
        "program": b"\x7fELF" + noise("program", 5000),
        "damaged/broken.bin": noise("broken", 200_000),
        "damaged/outside.bin": noise("outside", 200_000),
        "deep/a/b/c/d.txt": b"deep\n",
        # Around the sizes of a sector, of clusters and of the kernel's buffer.
        **{f"sizes/{n}": noise(str(n), n) for m in (512, 4096, 32768) for n in (m - 1, m, m + 1)},
        **{f"many/file number {n:03} with a name that takes four entries": b"%d\n" % n for n in range(300)},
        # Enough for more than one cluster, whatever their size.
        **{f"damaged/loop/X{n:04}": b"" for n in range(1100)},
        "in pieces.bin": noise("pieces", 1_000_003),
        **{f"holes/{n:02}": noise(f"hole {n}", 30_000) for n in range(0, 80, 2)},
    }


RUNS = {
    "disk-files": ["/usr/bin/python3", "/probe.py", "files"],
    "disk-volume": ["/usr/bin/python3", "/probe.py", "volume"],
    "disk-model": [*load("gen-k6-llama").LLAMA, "/disk/models/tiny.gguf", "--temp", "0", "-t", "1", "-n", "200", "-p", "open the timer"],
}


def image(out: Path) -> None:
    load("gen-k6-novacore").put_tree(out, ROOT / "kernel/user/disk-probe/probe.py", "/probe.py", ["/usr/bin/llama-completion\tLLAMA.ELF\n"])
    lines = ["\t".join([label, "LLAMA.ELF" if "llama" in argv[0] else "PYTHON.ELF", *argv]) + "\n" for label, argv in RUNS.items()]
    (out / "RUNS.TXT").write_text("".join(lines), encoding="utf-8", newline="\n")


def tree(out: Path) -> None:
    gone = {f"{n:02}": bytes(30_000) for n in range(1, 80, 2)}
    all_files = {f"stay/{name}": data for name, data in files().items()} | {f"gone/{name}": data for name, data in gone.items()}
    for n, (name, data) in enumerate(all_files.items()):
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (WRITTEN + LATER * n,) * 2)


def damage(volume: Path, broken: int, loop: int, outside: int) -> None:
    with volume.open("r+b") as f:
        boot = f.read(512)
        reserved, copies, length = struct.unpack_from("<H", boot, 14)[0], boot[16], struct.unpack_from("<I", boot, 36)[0]
        # Section 3.5: the number of clusters; the first one has the number 2.
        last = (struct.unpack_from("<I", boot, 32)[0] - reserved - copies * length) // boot[13] + 1
        for copy in range(copies):
            for cluster, value in ((broken, 0), (loop, loop), (outside, last), (last, last + 1)):
                f.seek((reserved + copy * length) * 512 + cluster * 4)
                here = struct.unpack("<I", f.read(4))[0]
                if here != (0 if cluster == last else cluster + 1):
                    sys.exit(f"gen-k6-disk: entry {cluster} is {here:#x}, not as mtools left it")
                f.seek(-4, os.SEEK_CUR)
                f.write(struct.pack("<I", value))


def main() -> int:
    match sys.argv[1:]:
        case ["image", out]:
            image(Path(out))
        case ["tree", out]:
            tree(Path(out))
        case ["break", volume, *numbers] if len(numbers) == 3:
            damage(Path(volume), *map(int, numbers))
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
