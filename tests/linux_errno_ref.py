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
TMP = ctypes.create_string_buffer(b"/tmp")
LIMIT = ctypes.create_string_buffer(16)  # a struct rlimit to set
STATFS = ctypes.create_string_buffer(120)  # struct statfs
# A descriptor that may only be read, one that may only be written, a pipe.
RDONLY = os.open("/dev/null", os.O_RDONLY)
WRONLY = os.open("/dev/null", os.O_WRONLY)
PIPE_R, PIPE_W = os.pipe()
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
    ("writev with no parts, closed descriptor", 20, (9999, 0, 0, 0)),
    ("readv with no parts, closed descriptor", 19, (9999, 0, 0, 0)),
    ("readv with no parts, write-only descriptor", 19, (WRONLY, 0, 0, 0)),
    ("writev with no parts, read-only descriptor", 20, (RDONLY, 0, 0, 0)),
    ("readv with no parts, readable descriptor", 19, (RDONLY, 0, 0, 0)),
    ("readlink with size 0", 89, (KERNEL, 0, 0, 0)),
    ("readlink of a path that is not there, size 0", 89, (ctypes.addressof(NOPATH), 0, 0, 0)),
    ("fchmod of a pipe", 91, (PIPE_R, 0o600, 0, 0)),
    ("utimensat of no path at the working directory", 280, (HERE, 0, 0, 0)),
    ("prlimit of limit 16 with a new value", 302, (0, 16, ctypes.addressof(LIMIT), 0)),
    ("prlimit of limit 16, another process", 302, (999_999, 16, 0, 0)),
    ("statfs, path in the kernel", 137, (KERNEL, ctypes.addressof(STATFS), 0, 0)),
    ("statfs of a path that is not there", 137, (ctypes.addressof(NOPATH), ctypes.addressof(STATFS), 0, 0)),
    ("statfs of /tmp", 137, (ctypes.addressof(TMP), ctypes.addressof(STATFS), 0, 0)),
    ("statfs of /tmp, answer into the kernel", 137, (ctypes.addressof(TMP), KERNEL, 0, 0)),
    ("flock of a closed descriptor", 73, (9999, 2, 0, 0)),
    ("flock with no operation", 73, (RDONLY, 0, 0, 0)),
    ("flock with shared and exclusive", 73, (RDONLY, 3, 0, 0)),
]


def flock_rows(libc):
    """Two opens of one file, as the kernel's flock rows do (flock(2))."""
    import tempfile

    def flock(fd, op):
        return libc.syscall(ctypes.c_long(73), ctypes.c_ulong(fd), ctypes.c_ulong(op))

    for name, first, close_first, second in [
        ("flock, a second open asks for exclusive", 2, False, 6),
        ("flock, a second open asks for exclusive after the first closed", 2, True, 6),
        ("flock, two opens ask for shared", 1, False, 5),
        ("flock, shared then exclusive", 1, False, 6),
    ]:
        with tempfile.TemporaryDirectory() as d:
            a = os.open(d + "/f", os.O_RDWR | os.O_CREAT, 0o600)
            b = os.open(d + "/f", os.O_RDWR)
            flock(a, first)
            if close_first:
                os.close(a)
            got = flock(b, second)
            print(name, "->", f"{ctypes.get_errno()} {os.strerror(ctypes.get_errno())}" if got < 0 else "no error")


def mkdir_bits():
    """The mode bits above rwx that mkdir(2) keeps."""
    import tempfile

    os.umask(0o022)
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(d + "/m", 0o7777)
        print("mkdir with 07777 keeps", oct(os.stat(d + "/m").st_mode & 0o7777))


if __name__ == "__main__":
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    for name, nr, args in CALLS:
        got = libc.syscall(ctypes.c_long(nr), *(ctypes.c_ulong(a & (2**64 - 1)) for a in args))
        print(name, "->", f"{ctypes.get_errno()} {os.strerror(ctypes.get_errno())}" if got < 0 else "no error")
    flock_rows(libc)
    mkdir_bits()
