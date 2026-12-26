"""K6-12 probe: what Python itself needs from the kernel.

It prints what it sees and judges nothing: the same interpreter runs the same
file on Linux and on Nucleus, and tools/check-k6-python.py compares the output.
Times, PIDs and addresses are not printed.
"""

import datetime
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


def bootdirs(base: str = "/nc") -> None:
    """K6-13/K6-14: directories that exist only because boot files are below
    them (FILES.TXT). `base` is /nc on both sides; names are printed relative."""
    print(sorted(os.listdir(base)))
    print(sorted(os.listdir(base + "/pkg")))
    print([os.path.isdir(f"{base}/{n}") for n in sorted(os.listdir(base))])
    # os.access (K6-14); W_OK differs from Linux by design (EROFS), so not asked.
    print([os.access(p, m) for p, m in (
        (base + "/pkg/__init__.py", os.R_OK), (base + "/pkg", os.R_OK), (base + "/pkg/__init__.py", os.F_OK),
        (base + "/pkg/missing.py", os.F_OK), (base + "/nope/x", os.R_OK))])
    sys.dont_write_bytecode = True  # Linux would write __pycache__ below base
    sys.path.insert(0, base)
    import pkg

    print(pkg.VALUE, sorted(os.listdir(base)))


def novacore() -> None:
    """NovaCore's own sources, packed in one stored zip (FILES.TXT /nova/novacore.zip),
    answer /help with a model command that is never run. Prints the help text only."""
    sys.dont_write_bytecode = True
    sys.path.insert(0, "/nova/novacore.zip")
    from novacore import cli

    home = Path(tempfile.mkdtemp(prefix="nova-"))
    (home / "c.toml").write_text(
        '[model]\ncommand = ["/no-model"]\ntimeout_seconds = 20\nmax_output_chars = 500\n[conversation]\nhistory_turns = 1\nmemory_results = 1\n'
        '[storage]\nstate_dir = "st"\n', encoding="utf-8")
    print(cli.main(["--config", str(home / "c.toml"), "--message", "/help"]))
    shutil.rmtree(home)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        child(sys.argv[1])
    else:
        for part in (language, files, programs, threads, bootdirs, novacore):
            print(f"== {part.__name__}", flush=True)
            part()
        print("== the end")
