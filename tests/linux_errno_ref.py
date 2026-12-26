#!/usr/bin/env python3
"""What Linux answers to the K6-12 misuse calls in kernel/src/linuxselftest.rs.

Run on x86-64 Linux; it prints `name errno` lines and judges nothing. The
expected numbers in the kernel's list were read from this output, saved in
docs/logs/k6-12-python.log and docs/logs/k6-12-fixes.log. The rows of the
kernel's list after the comment "rules of Nucleus", and the access rows that
succeed or name a boot file, are Nucleus rules and not here.
"""

import ctypes
import os

KERNEL = 0xFFFF_8000_0000_0000
HERE = -100  # AT_FDCWD
OUT = ctypes.create_string_buffer(144)  # struct stat
EMPTY = ctypes.create_string_buffer(1)
# The ELF header at 0x400000 in the kernel's test program: a name no file has.
NOPATH = ctypes.create_string_buffer(b"\x7fELF\x02\x01\x01")
BELOW_FILE = ctypes.create_string_buffer(b"/dev/null/x")
CALLS = [
    ("writev, list in the kernel", 20, (1, KERNEL, 1, 0)),
    ("writev, more than 1024 parts", 20, (1, 0, 1025, 0)),
    ("mremap of the kernel", 25, (KERNEL, 4096, 4096, 0)),
    ("mremap to size 0", 25, (0x50_0000, 4096, 0, 0)),
    ("prlimit, answer into the kernel", 302, (0, 3, 0, KERNEL)),
    ("prlimit of limit 16", 302, (0, 16, 0, 0)),
    ("prlimit of another process", 302, (999_999, 3, 0, 0)),
    ("utimensat, path in the kernel", 280, (HERE, KERNEL, 0, 0)),
    ("utimensat of a closed descriptor", 280, (9999, 0, 0, 0)),
    ("chmod, path in the kernel", 90, (KERNEL, 0o600, 0, 0)),
    ("readlink, path in the kernel", 89, (KERNEL, 0, 8, 0)),
    ("mremap with an unknown flag", 25, (0x50_0000, 4096, 4096, 0x80)),
    ("mremap FIXED without MAYMOVE", 25, (0x50_0000, 4096, 4096, 2)),
    ("newfstatat with an unknown flag", 262, (HERE, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x4000_0000)),
    ("newfstatat of a closed descriptor itself", 262, (9999, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x1000)),
    ("newfstatat of a descriptor itself", 262, (1, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x1000)),
    ("newfstatat of the working directory itself", 262, (HERE, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x1000)),
    ("newfstatat of no path, without the flag", 262, (HERE, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0)),
    ("open of a directory that is not there", 2, (ctypes.addressof(NOPATH), 0x1_0000, 0, 0)),
    ("access, path in the kernel", 21, (KERNEL, 0, 0, 0)),
    ("access of a path that is not there", 21, (ctypes.addressof(NOPATH), 0, 0, 0)),
    ("access with an unknown mode bit", 21, (ctypes.addressof(NOPATH), 8, 0, 0)),
    ("faccessat of a path that is not there", 269, (HERE, ctypes.addressof(NOPATH), 0, 0)),
    ("faccessat2 with an unknown flag", 439, (HERE, ctypes.addressof(NOPATH), 0, 0x4000_0000)),
    ("access below /dev/null", 21, (ctypes.addressof(BELOW_FILE), 0, 0, 0)),
]

if __name__ == "__main__":
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    for name, nr, args in CALLS:
        got = libc.syscall(ctypes.c_long(nr), *(ctypes.c_ulong(a & (2**64 - 1)) for a in args))
        print(name, "->", f"{ctypes.get_errno()} {os.strerror(ctypes.get_errno())}" if got < 0 else "no error")
