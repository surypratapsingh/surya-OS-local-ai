"""K6-17: what a program sees of a pendrive below /disk.

`probe.py files` prints what each step gave. Nothing in it says what is right:
tools/check-k6-disk.py runs it on Linux too, where /disk is a read-only mount
with the files the pendrive was made from, and compares every line.
`probe.py volume` is about what a FAT32 volume does and such a mount does not;
the checker has the answers. What it prints about sizes, fsck.fat says too.
"""

import errno
import hashlib
import os
import random
import shutil
import subprocess
import sys


def attempt(what: str, call) -> None:
    try:
        print(what, "->", call())
    except OSError as error:
        print(what, "->", errno.errorcode[error.errno])


def files() -> None:
    inodes = set()
    count = 0
    for folder, folders, names in os.walk("/disk"):
        if folder == "/disk":
            folders.remove("damaged")  # see volume()
        folders.sort()
        kinds = {ascii(e.name): (e.is_dir(), e.is_file(), e.inode() == e.stat().st_ino) for e in os.scandir(folder)}
        print(folder, oct(os.stat(folder).st_mode), sorted(kinds.items()) if len(kinds) < 40 else len(kinds), set(kinds.values()))
        for name in sorted(names):
            path = os.path.join(folder, name)
            info = os.stat(path)
            with open(path, "rb") as file:
                digest = hashlib.sha256(file.read()).hexdigest()
            print(ascii(path), info.st_size, oct(info.st_mode), int(info.st_mtime), info.st_nlink, info.st_uid, digest[:16])
            inodes.add(info.st_ino)
            count += 1
    print("files", count, "numbers", len(inodes))

    # Pieces of any size from anywhere, from two descriptors in turn, each with
    # its own place; and one place shared by two descriptors.
    dice = random.Random(17)
    for path in ("/disk/big.bin", "/disk/in pieces.bin"):
        size = os.path.getsize(path)
        one, two = os.open(path, os.O_RDONLY), os.open(path, os.O_RDONLY)
        total = hashlib.sha256()
        for _ in range(150):
            fd = dice.choice((one, two))
            if dice.random() < 0.5:
                os.lseek(fd, dice.randrange(size + 2000), os.SEEK_SET)
            total.update(os.read(fd, dice.choice((1, 511, 512, 513, 4096, 40000, 100_000))))
        print(path, total.hexdigest()[:16], os.lseek(one, 0, os.SEEK_CUR), os.lseek(two, -5, os.SEEK_END), os.read(two, 99))
        os.lseek(one, size - 3000, os.SEEK_SET)
        same = os.dup(one)
        print(hashlib.sha256(os.read(one, 1000)).hexdigest()[:16], hashlib.sha256(os.read(same, 1000)).hexdigest()[:16])
        code = "import os, sys; data = os.read(int(sys.argv[1]), 5000); print(len(data), data[-9:])"
        done = subprocess.run([sys.executable, "-c", code, str(one)], pass_fds=[one], stdout=subprocess.PIPE, check=True)
        print(done.stdout, os.read(same, 5))
        for fd in (one, two, same):
            os.close(fd)

    # Relative names, from the working directory and from an open one.
    os.chdir("/disk/deep/a")
    print(os.getcwd(), sorted(os.listdir()), open("b/c/d.txt").read(), open("../../lower.txt").read(), os.path.realpath("../.."))
    folder = os.open("b", os.O_RDONLY | os.O_DIRECTORY)
    fd = os.open("c/d.txt", os.O_RDONLY, dir_fd=folder)
    print(os.read(fd, 99), os.listdir(folder), os.fstat(folder).st_ino == os.stat("b").st_ino)
    attempt("read a folder", lambda: os.read(folder, 1))
    os.close(folder)
    os.close(fd)
    os.chdir("/")

    print("copied", shutil.copytree("/disk/deep", "/tmp/deep"), open("/tmp/deep/a/b/c/d.txt").read())
    open("/tmp/mine", "w").write("mine")
    for mode in ("w", "a", "r+", "x"):
        attempt(f"open {mode}", lambda: open("/disk/lower.txt", mode))
    attempt("open x, new", lambda: open("/disk/new", "x"))
    attempt("open w, new", lambda: open("/disk/deep/new", "w"))
    attempt("open w, no folder", lambda: open("/disk/none/new", "w"))
    attempt("open w, a folder", lambda: os.open("/disk/deep", os.O_WRONLY))
    attempt("truncate", lambda: os.open("/disk/lower.txt", os.O_RDONLY | os.O_TRUNC))
    attempt("open, missing", lambda: open("/disk/none"))
    attempt("open, below a file", lambda: open("/disk/lower.txt/x"))
    attempt("a file as a folder", lambda: os.listdir("/disk/lower.txt"))
    attempt("mkdir", lambda: os.mkdir("/disk/new"))
    attempt("mkdir, there", lambda: os.mkdir("/disk/deep"))
    attempt("mkdir, no folder", lambda: os.mkdir("/disk/none/new"))
    attempt("unlink", lambda: os.unlink("/disk/lower.txt"))
    attempt("unlink, missing", lambda: os.unlink("/disk/none"))
    attempt("unlink, no folder", lambda: os.unlink("/disk/none/none"))
    attempt("rmdir", lambda: os.rmdir("/disk/deep"))
    attempt("rename", lambda: os.rename("/disk/lower.txt", "/disk/other.txt"))
    attempt("rename out", lambda: os.rename("/disk/lower.txt", "/tmp/lower.txt"))
    attempt("rename in", lambda: os.rename("/tmp/mine", "/disk/mine"))
    attempt("symlink", lambda: os.symlink("/tmp/mine", "/disk/link"))
    attempt("mkfifo", lambda: os.mkfifo("/disk/fifo"))
    attempt("chmod", lambda: os.chmod("/disk/lower.txt", 0o600))
    attempt("utime", lambda: os.utime("/disk/lower.txt", (1, 1)))
    attempt("chown", lambda: os.chown("/disk/lower.txt", -1, -1))
    attempt("readlink", lambda: os.readlink("/disk/lower.txt"))
    attempt("run it", lambda: subprocess.run(["/disk/program"]))
    print([os.access("/disk/lower.txt", mode) for mode in (os.F_OK, os.R_OK, os.W_OK, os.X_OK)],
          [os.access("/disk/deep", mode) for mode in (os.F_OK, os.R_OK, os.W_OK, os.X_OK)])
    os.symlink("/disk/deep/a", "/tmp/link")
    print(os.listdir("/tmp/link"), open("/tmp/link/b/c/d.txt").read(), "disk" in os.listdir("/"), open("/tmp/mine").read())


def volume() -> None:
    names = ("/disk/UPPER.TXT", "/disk/upper.txt", "/disk/Upper.Txt")
    print([open(name).read() for name in names], len({os.stat(name).st_ino for name in names}))
    size = os.statvfs("/disk")
    print("clusters", size.f_blocks, "of", size.f_bsize, "free", size.f_bavail)
    for name in ("broken.bin", "outside.bin"):
        fd = os.open("/disk/damaged/" + name, os.O_RDONLY)
        got = 0
        try:
            while part := os.read(fd, 1 << 20):
                got += len(part)
        except OSError as error:
            print(name, got, "bytes, then", errno.errorcode[error.errno])
        os.lseek(fd, 0, os.SEEK_SET)
        print("again:", len(os.read(fd, 100)))
    attempt("in a folder without an end", lambda: open("/disk/damaged/loop/none"))
    attempt("list it", lambda: len(os.listdir("/disk/damaged/loop")))


{"files": files, "volume": volume}[sys.argv[1]]()
