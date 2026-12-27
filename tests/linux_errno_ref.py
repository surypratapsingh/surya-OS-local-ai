#!/usr/bin/env python3
"""What Linux answers to the K6-12 and K6-13 misuse calls in kernel/src/linuxselftest.rs.

Run on x86-64 Linux; it prints `name errno` lines and judges nothing. The
expected numbers in the kernel's list were read from this output, saved in
docs/logs/k6-12-python.log, docs/logs/k6-13-review-fixes.log and
docs/logs/k6-13-novacore.log. The last rows of
the kernel's list are Nucleus rules and not here.
"""

import ctypes
import os

KERNEL = 0xFFFF_8000_0000_0000
HERE = -100  # AT_FDCWD
NOBODY = 0x3FFF_FFFF  # above the greatest pid_max, proc(5)
TEXT = ctypes.create_string_buffer(b"no-such-name")
NAME = ctypes.addressof(TEXT)
OUT = ctypes.create_string_buffer(144)  # struct stat
EMPTY = ctypes.create_string_buffer(1)
CALLS = [
    ("writev, list in the kernel", 20, (1, KERNEL, 1, 0)),
    ("writev, more than 1024 parts", 20, (1, 0, 1025, 0)),
    ("mremap of the kernel", 25, (KERNEL, 4096, 4096, 0)),
    ("mremap to size 0", 25, (0x50_0000, 4096, 0, 0)),
    ("prlimit, answer into the kernel", 302, (0, 3, 0, KERNEL)),
    ("sysinfo, answer into the kernel", 99, (KERNEL, 0, 0, 0)),
    ("prlimit of limit 16", 302, (0, 16, 0, 0)),
    ("prlimit of another process", 302, (999_999, 3, 0, 0)),
    ("utimensat, path in the kernel", 280, (HERE, KERNEL, 0, 0)),
    ("utimensat of a closed descriptor", 280, (9999, 0, 0, 0)),
    ("chmod, path in the kernel", 90, (KERNEL, 0o600, 0, 0)),
    ("readlink, path in the kernel", 89, (KERNEL, 0, 8, 0)),
    ("symlink, text in the kernel", 88, (KERNEL, NAME, 0, 0)),
    ("symlink, name in the kernel", 88, (NAME, KERNEL, 0, 0)),
    ("mkfifo, name in the kernel", 133, (KERNEL, 0o010600, 0, 0)),
    ("access, path in the kernel", 21, (KERNEL, 0, 0, 0)),
    ("access, mode 8", 21, (NAME, 8, 0, 0)),
    ("readlink into 0 bytes", 89, (NAME, NAME, 0, 0)),
    ("fstatfs, answer into the kernel", 138, (1, KERNEL, 0, 0)),
    ("flock of a closed descriptor", 73, (9999, 2, 0, 0)),
    ("flock, no such operation", 73, (1, 3, 0, 0)),
    ("writev, no parts, closed", 20, (999, 0, 0, 0)),
    ("utimensat of nothing", 280, (HERE, 0, 0, 0)),
    ("prlimit, setting limit 16", 302, (0, 16, ctypes.addressof(OUT), 0)),
    ("getpgid of nobody", 121, (NOBODY, 0, 0, 0)),
    ("getsid of nobody", 124, (NOBODY, 0, 0, 0)),
    ("setpgid of nobody", 109, (NOBODY, 0, 0, 0)),
    ("setpgid to group -1", 109, (0, -1, 0, 0)),
    ("kill of an empty group", 62, (-NOBODY, 9, 0, 0)),
    ("wait4 for an empty group", 61, (-NOBODY, 0, 0, 0)),
    ("wait4 for the own group, no children", 61, (0, 0, 0, 0)),
    ("mremap with an unknown flag", 25, (0x50_0000, 4096, 4096, 0x80)),
    ("mremap FIXED without MAYMOVE", 25, (0x50_0000, 4096, 4096, 2)),
    ("newfstatat with an unknown flag", 262, (HERE, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x4000_0000)),
    ("newfstatat of a closed descriptor itself", 262, (9999, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x1000)),
    ("newfstatat of a descriptor itself", 262, (1, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x1000)),
    ("newfstatat of the working directory itself", 262, (HERE, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0x1000)),
    ("newfstatat of no path, without the flag", 262, (HERE, ctypes.addressof(EMPTY), ctypes.addressof(OUT), 0)),
]

if __name__ == "__main__":
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    for name, nr, args in CALLS:
        got = libc.syscall(ctypes.c_long(nr), *(ctypes.c_ulong(a & (2**64 - 1)) for a in args))
        print(name, "->", f"{ctypes.get_errno()} {os.strerror(ctypes.get_errno())}" if got < 0 else "no error")
