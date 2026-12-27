"""K6-12 probe: what Python itself needs from the kernel.

It prints what it sees and judges nothing: the same interpreter runs the same
file on Linux and on Nucleus, and tools/check-k6-python.py compares the output.
Times, PIDs and addresses are not printed.
"""

import datetime
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import random
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile

ME = [sys.executable, __file__]


def child(what: str) -> None:
    if what == "talk":
        for line in sys.stdin:
            print("heard", line.strip().upper(), flush=True)
    elif what == "regroup":  # not the leader of its session, unlike the first program on Nucleus
        own = os.getpgid(0)
        try:
            os.setpgid(0, 0x3FFF_FFFF)
        except OSError as error:
            print("no such group", error.errno, os.getpgid(0) == own)
        os.setpgid(0, 0)
        print("own group", os.getpgid(0) == os.getpid(), os.getsid(0) != os.getpid())
        os.setpgid(0, own)
        print("back", os.getpgid(0) == own)
    elif what.startswith("group"):
        group_leader(what == "group-ends-itself")
    elif what == "sleep":
        time.sleep(30)
    elif what == "abort":
        os.abort()
    elif what == "fail":
        raise ValueError("on purpose")
    elif what == "look":
        print(sorted(os.environ.items()), os.getcwd(), sys.argv[2:])
    elif what == "big":
        sys.stdout.write("y" * 300_000)
        sys.stderr.write("z" * 200_000)


def language() -> None:
    print(sys.version_info[:3], sys.executable, sys.path, sys.flags.optimize)
    print([0.1 + 0.2, 1e300 * 10, -0.0, 2**0.5, math.pi, math.sin(1e22), 7 // -2, round(2.5)])
    print(3**200, math.factorial(40), math.gcd(2**70, 6**30), hash("a") == hash("a"), hash(12.5))
    print(json.dumps({"k\u00e9y": [1, 2.5e-9, None, True, "\u2603\n"]}), json.loads('[1e3, "\\u00e9"]'))
    data = bytes(range(256)) * 41
    print([hashlib.new(n, data).hexdigest()[:16] for n in ("sha256", "sha512", "sha1", "md5", "sha3_256", "blake2b")])
    print(re.findall(r"(\w+)=(\d+)", "a=1, bb=22, c=x"), unicodedata.name("\u03c0"), "\u0130".lower().encode())
    print(struct.pack("<dHb", 1.5, 65535, -1), datetime.date(2026, 12, 25).strftime("%A %d %B %Y"))
    print(random.Random(7).sample(range(1000), 5), random.Random("seed").random())
    print(sum(i * i for i in range(200_000)), sorted("banana", reverse=True))

    def deep(n: int) -> int:
        return deep(n + 1)

    try:
        deep(0)
    except RecursionError as error:
        print("RecursionError", error)
    try:
        {}["missing"]
    except KeyError as error:
        print(repr(error))


def files() -> None:
    home = Path(tempfile.mkdtemp(prefix="probe-"))
    print(home.parent, oct(home.stat().st_mode & 0o777))
    (home / "a" / "b").mkdir(parents=True)
    text = home / "a" / "text.txt"
    text.write_text("one\ntwo \u2713\n", encoding="utf-8")
    with text.open("a", encoding="utf-8") as f:
        f.write("three\n")
    print(text.read_text(encoding="utf-8").splitlines(), text.stat().st_size, text.exists(), text.is_dir())
    with (home / "raw").open("wb+") as f:
        f.write(b"x" * 100_000)
        f.seek(5000)
        f.write(b"HERE")
        f.seek(4998)
        print(f.read(8), f.tell(), f.seek(0, 2))
    text.chmod(0o640)
    old = os.umask(0o077)
    (home / "secret").touch()
    (home / "own").mkdir()
    print(oct(old), oct(os.umask(old)), [oct((home / n).stat().st_mode) for n in ("a/text.txt", "secret", "own", "a")])
    now = time.time()
    print([abs((home / n).stat().st_mtime - now) < 5 for n in ("raw", "secret", "own")])
    os.utime(home / "raw", (1e9, 1.5e9))
    shutil.copy2(home / "raw", home / "own" / "copy")
    print([(home / n).stat().st_mtime for n in ("raw", "own/copy")])
    os.replace(text, home / "a" / "moved")
    print(sorted(str(p.relative_to(home)) for p in home.rglob("*")))
    for action in (
        lambda: open(home / "none"),
        lambda: (home / "a").rmdir(),
        lambda: (home / "raw" / "x").read_text(),
        lambda: (home / "a").mkdir(),
        lambda: open(home / "a"),
        lambda: open(home / "raw", "x"),
    ):
        try:
            action()
        except OSError as error:
            print(type(error).__name__, error.errno, error.strerror)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.write(home / "a" / "moved", "moved")
    print(zipfile.ZipFile(packed).read("moved"))
    with tempfile.TemporaryFile("w+") as f:
        f.write("temporary")
        f.seek(0)
        print(f.read())
    with open(home / "raw", "rb+") as f, open(home / "raw", "rb") as other:
        os.remove(home / "raw")
        f.write(b"still here")
        f.flush()
        print((home / "raw").exists(), other.read(10), os.fstat(f.fileno()).st_size, os.fstat(f.fileno()).st_nlink)
        (home / "raw").write_text("new")
        os.replace(home / "raw", home / "secret")
        print(other.read(3), (home / "secret").read_text())
    for n in range(150):
        with tempfile.TemporaryFile() as f:
            f.write(bytes([n]) * 5000)
    print("150 temporary files")
    out, into = os.pipe()
    print(os.writev(into, [b"ab", b"", b"cde"]))
    parts = [bytearray(1), bytearray(3), bytearray(9)]
    print(os.readv(out, parts), parts)
    os.write(into, b"exact")
    parts = [bytearray(5), bytearray(1)]
    print(os.readv(out, parts), parts)
    os.close(out)
    os.close(into)
    with open(home / "large", "wb+") as f:
        f.seek(3_000_000)
        f.write(b"end")
        f.seek(2_097_150)
        f.write(b"across")
        print(f.seek(0, 2), hashlib.sha256((home / "large").read_bytes()).hexdigest()[:16])
    links(home)
    print("directory times", abs(home.parent.stat().st_mtime - time.time()) < 5)
    one, two = home / "one", home / "two"
    one.mkdir()
    two.mkdir()
    for what, action in (
        ("create", lambda: (one / "f").touch()),
        ("write", lambda: (one / "f").write_text("same entry")),
        ("mkdir", lambda: (one / "d").mkdir()),
        ("rename", lambda: (one / "f").rename(one / "g")),
        ("rename away", lambda: (one / "g").rename(two / "g")),
        ("rmdir", lambda: (one / "d").rmdir()),
        ("unlink", lambda: (two / "g").unlink()),
    ):
        for d in (one, two):
            os.utime(d, (1, 1))
        action()
        print(what, [d.stat().st_mtime != 1 for d in (one, two)])
    shutil.rmtree(home)
    print("left", home.exists())


def links(home: Path) -> None:
    os.chdir(home)
    Path("d/e").mkdir(parents=True)
    Path("d/e/file").write_text("text")
    for target, name in (("d/e", "dir"), ("dir/file", "twice"), ("../e/file", "d/e/up"), ("nowhere", "broken"),
                         (home / "d", "full"), ("loop2", "loop1"), ("loop1", "loop2")):
        os.symlink(target, name)
    for name in ("dir", "dir/", "dir/file", "twice", "d/e/up", "dir/../e/file", "full/e/up", "broken", "loop1", "twice/x"):
        try:
            print(name, os.path.islink(name), os.path.realpath(name)[len(str(home)):],
                  os.stat(name).st_mode, Path(name).is_dir() or Path(name).read_text())
        except OSError as error:
            print(name, type(error).__name__, error.errno)
    print(os.readlink("twice"), os.lstat("twice").st_size, oct(os.lstat("twice").st_mode), sorted(os.listdir("dir")))
    print(sorted((e.name, e.is_symlink(), e.is_dir(), e.is_file()) for e in os.scandir(".")
                 if "loop" not in e.name))
    Path("broken").write_text("made through the link")
    print(Path("nowhere").read_text())
    os.symlink("nothing", "dangling")
    for action in (
        lambda: os.open("dangling", os.O_CREAT | os.O_EXCL | os.O_WRONLY),
        lambda: os.symlink("x", "broken"),
        lambda: os.mkdir("dir"),
        lambda: os.open("broken", os.O_CREAT | os.O_EXCL | os.O_WRONLY),
        lambda: os.open("broken", os.O_RDONLY | os.O_NOFOLLOW),
        lambda: os.readlink("nowhere"),
        lambda: os.rmdir("dir"),
        lambda: os.symlink("", "empty"),
    ):
        try:
            print(action())
        except OSError as error:
            print(type(error).__name__, error.errno)
    os.rename("twice", "moved")
    os.remove("dir")
    print(os.readlink("moved"), Path("d/e/file").read_text(), os.path.lexists("moved"), os.path.exists("moved"))
    os.mkfifo("pipe", 0o600)
    print(stat.S_ISFIFO(os.stat("pipe").st_mode), [e.name for e in os.scandir(".") if e.name == "pipe" and e.is_file()])
    print([os.access("nowhere", how) for how in (os.F_OK, os.R_OK, os.W_OK, os.X_OK)], os.access("none", os.F_OK))
    print(shutil.disk_usage(".").free > 0)
    with open("lock", "w") as one, open("lock", "w") as two:
        fcntl.flock(one, fcntl.LOCK_SH)
        fcntl.flock(two, fcntl.LOCK_SH | fcntl.LOCK_NB)
        for how in (fcntl.LOCK_EX, fcntl.LOCK_SH):
            try:
                print(fcntl.flock(two, how | fcntl.LOCK_NB))
            except OSError as error:
                print(type(error).__name__, error.errno)
        fcntl.flock(two, fcntl.LOCK_UN)
        fcntl.flock(one, fcntl.LOCK_EX)
        timer = threading.Timer(0.1, one.close)
        timer.start()
        before = time.monotonic()
        fcntl.flock(two, fcntl.LOCK_EX)
        print("waited for the lock", time.monotonic() - before > 0.05)
        timer.join()
    # Directories of the image, and one with files of both kinds.
    print(sorted(os.listdir("/usr")), sorted((e.name, e.is_dir()) for e in os.scandir("/usr/lib")))
    print([p.name for p in Path("/tmp").iterdir()] == [home.name], os.path.samefile("/usr/lib", "/usr/bin/../lib"),
          os.path.samefile("/usr/bin/python3", "/usr/lib/python313.zip"))
    os.chdir("/")


def devices() -> None:
    """/dev/null and /dev/urandom (K6-15): the numbers differ, not how they come."""
    print(sorted(os.listdir("/dev")), [stat.S_ISCHR(os.stat(f"/dev/{n}").st_mode) for n in ("null", "urandom")])
    fd = os.open("/dev/urandom", os.O_RDWR)
    parts = [os.read(fd, 4096) for _ in range(4)]
    print([len(p) for p in parts], len(set(parts)), [len(set(p)) > 250 for p in parts])
    # Of 131072 fair bits, fewer than one count in a million is 900 off the half.
    ones = sum(b.bit_count() for b in b"".join(parts))
    print(abs(ones - 65536) < 900)
    print(os.read(fd, 0), len(os.read(fd, 5)), os.write(fd, b"seed"), stat.S_ISCHR(os.fstat(fd).st_mode))
    room = bytearray(40)
    print(os.readv(fd, [memoryview(room)[:31]]), any(room[24:31]), any(room[31:]))
    print([os.lseek(fd, 100, whence) for whence in range(3)])
    print(struct.unpack("i", fcntl.ioctl(fd, 0x80045200, bytes(4))))  # RNDGETENTCNT, linux/random.h
    null = os.open("/dev/null", os.O_RDWR)
    print(os.read(null, 9), os.write(null, b"gone"), [os.lseek(null, 100, whence) for whence in range(3)])
    for call in (lambda: fcntl.ioctl(null, 0x80045200, bytes(4)), lambda: os.lseek(null, 0, 9), lambda: os.lseek(fd, 0, 9),
                 lambda: os.mkdir("/dev/urandom")):
        try:
            print(call())
        except OSError as error:
            print(error)
    os.close(fd)
    os.close(null)


def pipes() -> None:
    """The parts of a writev of at most PIPE_BUF bytes stay together (K6-16)."""
    r, w = os.pipe()
    print(oct(os.fstat(r).st_mode), os.fchmod(w, 0o640), oct(os.fstat(r).st_mode), oct(os.fstat(w).st_mode))
    size, each = 3000, 60

    def writer(letter: bytes) -> None:
        for _ in range(each):
            if os.writev(w, [letter * 1000] * 3) != size:
                print("short")
            time.sleep(0.001)  # so that it comes back while another one waits for room

    writers = [threading.Thread(target=writer, args=(letter,)) for letter in (b"A", b"B", b"C", b"D")]
    for t in writers:
        t.start()
    data = bytearray()
    while len(data) < 4 * each * size:
        data += os.read(r, 3500)
        time.sleep(0.0005)  # slower than the writers, so that the pipe is full
    for t in writers:
        t.join()
    whole = [data[i:i + size] for i in range(0, len(data), size)]
    print(len(data), sum(len(set(part)) == 1 for part in whole), sorted(map(bytes(data).count, (b"A", b"D"))))
    os.set_blocking(w, False)
    full = 0
    try:
        while True:
            full += os.write(w, bytes(4096))
    except BlockingIOError as error:
        print(full, error)
    for _ in range(3):  # no room, room for one, no room for the next
        try:
            print(os.writev(w, [b"x" * 1000] * 3))
        except BlockingIOError as error:
            print(error)
            print(len(os.read(r, 4096)))
    os.close(r)
    os.close(w)


def programs() -> None:
    done = subprocess.run([*ME, "look", "two words", ""], env={"B": "2", "A": "\u00e9"}, cwd="/", capture_output=True)
    print(done.returncode, done.stdout.decode(), done.stderr)
    for what in ("fail", "abort"):
        done = subprocess.run([*ME, what], capture_output=True, text=True)
        print(what, done.returncode, done.stdout, done.stderr.splitlines()[-1:] if what == "fail" else "")
    done = subprocess.run([*ME, "big"], capture_output=True, text=True)
    print(done.returncode, len(done.stdout), len(done.stderr), set(done.stdout), set(done.stderr))
    talk = subprocess.Popen([*ME, "talk"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    for word in ("hello", "nucleus"):
        talk.stdin.write(word + "\n")
        print(talk.stdout.readline().strip())
    talk.stdin.close()
    print("ended", talk.wait(), repr(talk.stdout.read()))
    talk.stdout.close()
    print(subprocess.run([*ME, "talk"], input="a\nb\n", stdout=subprocess.PIPE, text=True))
    try:
        subprocess.run([*ME, "sleep"], timeout=0.5, stdout=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        print("timeout", 0.4 < error.timeout <= 0.5)
    sleeper = subprocess.Popen([*ME, "sleep"], stdin=subprocess.DEVNULL)
    print(sleeper.poll())
    sleeper.terminate()
    print(sleeper.wait() == -signal.SIGTERM)
    for name in ("no-such-program", "/", __file__):
        try:
            subprocess.run([name])
        except OSError as error:
            print(name if name != __file__ else "probe", type(error).__name__, error.errno)


def groups() -> None:
    own = os.getpgid(0)
    print(own == os.getpgrp(), os.getsid(0) == os.getsid(os.getpid()))
    # A program and one it started, both in a new session. The end of the
    # output says that both have ended: each holds the pipe.
    for what in ("group", "group-ends-itself"):
        leader = subprocess.Popen([*ME, what], stdout=subprocess.PIPE, stdin=subprocess.PIPE, start_new_session=True)
        print(leader.stdout.readline().decode().strip(), os.getpgid(leader.pid) == leader.pid == os.getsid(leader.pid))
        os.killpg(leader.pid, 0)
        if what == "group":
            os.killpg(leader.pid, signal.SIGKILL)
        else:
            leader.stdin.write(b"go\n")
            leader.stdin.flush()
        print(repr(leader.stdout.read()), leader.wait(), own == os.getpgid(0))
        leader.stdout.close()
        leader.stdin.close()
    # A group outlives its leader, and nobody else gets the leader's PID meanwhile.
    leader = subprocess.Popen([*ME, "group"], stdout=subprocess.PIPE, stdin=subprocess.PIPE, start_new_session=True)
    leader.stdout.readline()
    leader.kill()
    print(leader.wait(), os.killpg(leader.pid, 0))
    other = subprocess.Popen([*ME, "sleep"], start_new_session=True)
    print(other.pid != leader.pid, os.getpgid(other.pid) == other.pid)
    os.killpg(leader.pid, signal.SIGKILL)
    print(repr(leader.stdout.read()), other.poll())
    leader.stdout.close()
    leader.stdin.close()
    other.kill()
    print(other.wait())
    # Two children in one group of this session, and one in this group.
    first = subprocess.Popen([*ME, "sleep"], process_group=0)
    second = subprocess.Popen([*ME, "sleep"], process_group=first.pid)
    third = subprocess.Popen([*ME, "sleep"])
    print([os.getpgid(p.pid) == first.pid for p in (first, second)], os.getpgid(third.pid) == own,
          os.getsid(first.pid) == os.getsid(0), os.waitpid(-first.pid, os.WNOHANG), os.waitpid(0, os.WNOHANG))
    third.kill()
    time.sleep(0.2)
    print("not of that group", os.waitpid(-first.pid, os.WNOHANG))
    print(os.waitpid(0, 0) == (third.pid, 9))
    os.killpg(first.pid, signal.SIGTERM)
    ended = dict(os.waitpid(-first.pid, 0) for _ in range(2))
    print([ended[p.pid] for p in (first, second)])
    print(subprocess.run([*ME, "regroup"], stdout=subprocess.PIPE, text=True).stdout.splitlines())
    for p in (first, second, third):
        p.returncode = 0  # waited for above
    for what, call in (
        ("kill an ended group", lambda: os.killpg(first.pid, 9)),
        ("wait for an ended group", lambda: os.waitpid(-first.pid, 0)),
        ("join an ended group", lambda: os.setpgid(0, first.pid)),
    ):
        try:
            print(what, call())
        except OSError as error:
            print(what, error.errno)
    child = subprocess.Popen([*ME, "sleep"])
    try:
        os.setpgid(child.pid, 0)
    except OSError as error:
        print("move a child after execve", error.errno)
    child.kill()
    child.wait()


def group_leader(ends_itself: bool) -> None:
    inner = subprocess.Popen([*ME, "sleep"])
    errors = []
    for call in (os.setsid, lambda: os.setpgid(0, 0)):
        try:
            call()
        except OSError as error:
            errors.append(error.errno)
    print("leader", os.getpgid(inner.pid) == os.getpid() == os.getsid(inner.pid), errors, flush=True)
    sys.stdin.readline()
    if ends_itself:
        os.kill(0, signal.SIGTERM)
    time.sleep(60)


def threads() -> None:
    todo: queue.Queue = queue.Queue()
    found: list[int] = []
    lock = threading.Lock()

    def work() -> None:
        while (n := todo.get()) is not None:
            value = sum(i % n for i in range(5000))
            with lock:
                found.append(value)

    workers = [threading.Thread(target=work) for _ in range(4)]
    for t in workers:
        t.start()
    for n in range(1, 41):
        todo.put(n)
    for _ in workers:
        todo.put(None)
    for t in workers:
        t.join()
    print(len(found), sum(found), threading.active_count())
    event = threading.Event()
    before = time.monotonic()
    print(event.wait(0.05), 0.04 < time.monotonic() - before < 5)
    timer = threading.Timer(0.02, event.set)
    timer.start()
    print(event.wait(5))
    timer.join()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        child(sys.argv[1])
    else:
        for part in (language, files, devices, pipes, programs, groups, threads):
            print(f"== {part.__name__}", flush=True)
            part()
        print("== the end")
