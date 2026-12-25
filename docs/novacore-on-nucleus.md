# NovaCore on Nucleus: what stands in the way

Evidence: `docs/logs/novacore-on-nucleus.log` (section letters below). Kernel side read from commit
a0d7367 (PR 36, `linux.rs`, `linuxfs.rs`); nothing was run on Nucleus. The traces are from dynamic
glibc Python 3.13.5 on Linux; the K6-12 Python is static musl 3.13.1, so startup calls differ (A, F).
Tool: `tools/strace-vs-nucleus.py` (test: `tests/test_strace_vs_nucleus.py`).

## What was measured
- strace (ptrace works here) of: `import novacore.cli`, `--message "/remember ..."` and `--message "/help"`
  with a config whose model command is never called, and the 537 unit tests
  (`python3 -m unittest discover -s tests`: OK, 18 skipped, plain and under strace).
- Import adds one call over an empty interpreter (`epoll_create1`, from `import subprocess` -> `selectors`).
  The request adds `mkdir`, `rename`, `write`. Neither run needs a call outside what Nucleus dispatches
  except the ones below. The tests add the rest of the list in F.

## Gaps, in the order they bite
1. **Listing a directory of boot files is `-EACCES`** (`linuxfs.rs` openat, "Listing one would have to mix
   modules and RAM files"). Python's import finder lists a directory before it looks for a module; when
   the listing fails it finds nothing. Linux stand-in (I): `import top` -> "No module named" with a
   mode-0111 directory, fine once listing is allowed. So `import novacore` from loose files cannot work,
   and neither can `unittest discover`, `Path.iterdir` or `glob` over boot files. Stdlib works only
   because it sits in PYLIB.ZIP (zipimport does not list). Unverified: that shipping NovaCore as a zip
   gets `python -m novacore --message /help` through; it needs a Nucleus run.
2. **`access` / `faccessat` / `faccessat2` (21, 269, 439) are missing.** `os.access` then returns False.
   Hit: `shutil.which` (desktop, novaos, uiauto) and `study.find_mathd_cli` (`os.access(p, X_OK)` and
   `which("mathd-cli")`): NovaCore would report mathd missing, so claims cannot be verified. The program
   survives; the verifier feature does not. (H: the tests make 14+ such calls.) Which of the three musl
   issues is unverified; all are absent.
3. **`flock` (73)** is used by `mcp_server._lock`; an `OSError` makes it return None, which the server
   reads as "another copy holds the lock", so `--mcp` would refuse to start. Survives elsewhere.
4. **`setsid` (112)**, via `subprocess(start_new_session=True)` in `desktop.py` (launching an app):
   the child fails, NovaCore prints "could not start ..." (it catches `OSError`). Survives.
5. **`statfs` (137)**, via `shutil.disk_usage` in `pccontrol.py`: caught, disk fields stay empty. Survives.
6. **Files do not persist.** Everything NovaCore writes (memories, outbox, chain log) goes to RAM, at most
   64 files of 512 KiB, 256-byte paths, 32 descriptors per process, gone when the program ends (`linuxfs.rs`
   header, J). Not a missing call, but the owner's memory store would not survive a boot. Needs a disk
   decision before NovaCore is more than a demo there.
7. **No model runner.** Chat needs an external `llama.cpp`-style program; none exists for Nucleus. Only
   commands that need no model (`/help`, `/remember`, quick commands) can run.
8. Tests only, not NovaCore: `symlink` (88, 127 calls; `test_desktop` sets up links, and the kernel says "no
   links" by design) and `mknodat` (133, a FIFO test) raise OSError; `socket` (41, one call, `test_no_sockets`
   probing that none can be made). These would be test failures, not skips.
9. Survive an ENOSYS by design: `epoll_create1` (stdlib probes and falls back to poll), `sendfile`
   (`shutil` falls back to a read loop), `listxattr` -> EOPNOTSUPP (`shutil.copystat` ignores it).
10. Not NovaCore's (made by programs the tests start: pandoc, df, free, bash): `epoll_ctl`, `epoll_pwait`,
    `eventfd2`, `timerfd_*`, `getrusage`, `sysinfo`, `uname`, `getppid`, `prctl(PR_CAPBSET_READ)`. Those
    programs are not in a Nucleus image, so the tests meet `execve` failure first.
11. Dynamic-glibc startup only (in the empty-interpreter baseline): `access("/etc/ld.so.preload")`,
    `pread64`, `readlinkat("/proc/self/exe")`, `rseq`, `set_robust_list`. Whether static musl makes any
    of them is unverified (no static build here).

Argument shapes seen (G) that Nucleus handles: `F_DUPFD_CLOEXEC`, `F_GETFD/SETFD/GETFL`, ioctl
`TCGETS`/`TIOCGWINSZ` (answered `-ENOTTY`, as for a pipe), `O_NOFOLLOW`/`O_EXCL`/`O_APPEND`/`O_DIRECTORY`
opens, thread clones. `MAP_SHARED` file maps (261) came from other programs; file mappings are `-ENODEV`.

## Standard library (K)
NovaCore (`src`) imports 39 stdlib modules; the tests 30. The K6-12 build drops `zlib _bz2 _lzma _ctypes
_curses _dbm _gdbm _sqlite3 _ssl _hashlib _tkinter _uuid readline` and the library parts `ctypes tkinter
sqlite3 curses dbm venv test tests`. Used and dropped: `ctypes` (src: `desktop.py`, `pccontrol.py`, in
Windows-only code) and `tkinter` (`shellgui.py`, imported lazily; its test expects the missing case).
`hashlib` falls back to the built-in SHA code without `_hashlib`; `uuid` without `_uuid` is pure Python.
No sqlite3, ssl, zlib or lzma use. The rest (`json re os subprocess threading fcntl unicodedata tomllib
zipfile ...`) are built in or in PYLIB.ZIP. Unverified: no static Python was built here, so "built in"
is read from the build script, not from the binary.

## Test image needs
Loose files the unit tests open (traced): `novacore/src` and `novacore/tests`, `novacore/eval`,
`novacore/packs`, `novacore/voice`, `novacore/config.example.toml`, `intent/model/nova-intent.bin` and
`fixture.json`, `intent/data/*.jsonl`, `tools/nova_trust.py`, `tools/pack-shuttle.py`. `kernel/limine-python.conf`
lists one Limine module per file, so about 100 modules unless the sources travel as zips; `build-disk.sh`
and `FILES.TXT` must map them. Also needs `RDRAND` (`-cpu qemu64,+rdrand`).

## Smallest next kernel step: K6-13, list boot-module directories
Work order: make `getdents64` work on a directory that exists only because `FILES.TXT` names files below
it (`Target::ModuleDir`): open it without `-EACCES`, return `.`, `..`, each distinct next path component
below it, plus any RAM entries with that parent (`linuxfs.rs`). No other change.
Pass condition (all three, with the commands and output in a new `docs/logs/k6-13-*.log`):
1. A probe in the Python image creates `/nc/pkg/__init__.py`-style boot files via `FILES.TXT`, then
   `os.listdir()` of the directory and of its parent print the same lines as the same files on Linux
   (`tools/check-k6-python.py`).
2. The probe does `sys.path.insert(0, "/nc"); import pkg` and prints a value from it; same on Linux.
3. A planted fault (listing returns nothing) makes check 1 fail; the log shows it caught.
Then K6-14: `access`/`faccessat`/`faccessat2`.
