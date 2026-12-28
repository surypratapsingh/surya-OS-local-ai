#!/usr/bin/env python3
"""K6-17 verdict: a pendrive on Nucleus against the same files on Linux.

The volume was written by mkfs.fat and mtools, so its FAT32 is not this
repository's idea of it. On Linux the same programs run in an otherwise empty
root directory where /disk is a mount, read-only and noexec, with the files the
pendrive was filled with, owned by who runs the program, as a desktop mounts a
pendrive. Every byte of output and every exit code must be
equal; each file read gives a line with its SHA-256.

What a FAT32 volume does and that mount cannot show is in volume_says(): names
without regard to case, its size as fsck.fat reported it, and what comes of a
damaged FAT, which must be an error and never wrong data.

Usage: check-k6-disk.py <build/k6> <build/k6-disk> <which volume> <serial.log>
       (as root: it uses mount and chroot)
Exit: 0 as expected, 1 not, 2 could not compare (SKIP).
"""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), Path(__file__).resolve().parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


k6, novacore, llama = load("check-k6-run"), load("check-k6-novacore"), load("check-k6-llama")
START = {"mbr": 2048, "gpt": 4096, "plain": 0}  # sectors, scripts/make-k6-disks.sh
# Two equal failures prove nothing, so each run must also have done its work.
WORKED = {
    "disk-files": r"/disk (?s:.*)\nfiles \d{3} numbers \d{3}\n(?s:.*)\nrun it -> EACCES\n(?s:.*) True mine\n",
    "disk-model": r" open the timer(?s:.{200,})\n\n",
}
ENTER = """mount -t tmpfs none "$2/disk" && cp -r --preserve=timestamps "$1/." "$2/disk" || exit 99
chown -R 1000:1000 "$2/disk" && chmod -R u=rwX,go=rX "$2/disk" && mount -o remount,ro,noexec,nosuid "$2/disk" || exit 99
root=$2; shift 2
exec env -i "$(command -v chroot)" --userspec=1000:1000 --groups= "$root" "$@"
"""


def linux_run(modules: Path, tree: Path, argv: list[str]) -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        novacore.make_root(root, modules)
        (root / "disk").mkdir()
        done = subprocess.run(["unshare", "--mount", "sh", "-c", ENTER, "sh", tree, root, *argv], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
    return llama.settle(done.stdout), f"exit={done.returncode}"


def volume_says(fsck: str) -> str:
    size, clusters = re.search(r"(\d+) bytes per cluster", fsck)[1], re.search(r"\d+/(\d+) clusters", fsck)[1]
    return ("['upper\\n', 'upper\\n', 'upper\\n'] 1\n"
            f"clusters {clusters} of {size} free 0\n"
            f"broken.bin {size} bytes, then EIO\nagain: 100\n"
            f"outside.bin {2 * int(size)} bytes, then EIO\nagain: 100\n"
            "in a folder without an end -> EIO\n"
            "list it -> EIO\n")


def main() -> int:
    if len(sys.argv) != 5:
        print(__doc__)
        return 2
    modules, disks, which, log = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
    if sys.platform != "linux" or os.geteuid() != 0:
        print("SKIP K6-17: the comparison needs root on Linux (mount, chroot)")
        return 2
    if not (modules / "LLAMA.ELF").exists() or not log.exists():
        print("SKIP K6-17: no llama.cpp in build/k6 or no serial log")
        return 2
    runs = {r[0]: r[2:] for r in (line.split("\t") for line in (modules / "RUNS.TXT").read_text(encoding="utf-8").splitlines())}
    text = llama.settle(log.read_bytes())
    guest = k6.guest_runs(text)
    problems = k6.gate_problems(text) + [f"unexpected run {label}" for label in guest if label not in runs]
    found = re.findall(r"^disk: .*", text, re.M)
    if found != [f"disk:        FAT32 volume at sector {START[which]}, read-only as /disk"]:
        problems.append(f"the volume starts at sector {START[which]}, Nucleus says {found}")
    want = {"disk-volume": (volume_says((disks / f"{which}.fsck").read_text(encoding="utf-8")), "exit=0")}
    with ThreadPoolExecutor(2) as pool:
        on_linux = {label: pool.submit(linux_run, modules, disks / "tree/stay", argv) for label, argv in runs.items() if label not in want}
        want |= {label: result.result() for label, result in on_linux.items()}
    same = 0
    for label, (output, code) in want.items():
        got = guest.get(label)
        if got is None:
            problems.append(f"run {label} missing on Nucleus")
            continue
        if not re.fullmatch(WORKED.get(label, "(?s:.*)"), output) or code != "exit=0":
            problems.append(f"run {label} does not do its work on Linux: {output[-300:]!r} {code}")
        if got == (output, code):
            same += 1
            continue
        a, b = output + code, got[0] + got[1]
        at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        at = a.rfind("\n", 0, at) + 1
        problems.append(f"run {label} differs from character {at} on\n  Linux:   {a[at:at + 300]!r}\n  Nucleus: {b[at:at + 300]!r}")
    problems += [f"Nucleus does not know a call: {line}" for line in sorted(set(re.findall(r"syscall \d+ -> -ENOSYS", text.split("K6_RUN_BEGIN", 1)[-1])))]
    frames = re.search(r"K6_LISTED_DONE frames_free_before=(\d+) frames_free_after=(\d+)", text)
    if not frames:
        problems.append("the runs did not finish (no K6_LISTED_DONE)")
    elif frames.group(1) != frames.group(2):
        problems.append(f"memory leaked: {frames.group(0)}")
    lines = sum(output.count("\n") for output, _ in want.values())
    print(f"{log.name}: {same} of {len(want)} runs as expected ({lines} lines)")
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print(f"PASS: K6-17 {which}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
