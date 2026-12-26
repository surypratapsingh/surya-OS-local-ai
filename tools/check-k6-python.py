#!/usr/bin/env python3
"""K6-12 verdict: Python on Nucleus against the same Python on Linux.

The Python image runs the programs of RUNS (kernel/src/linuxselftest.rs,
run_python). This gives the same program files, under the same paths
(FILES.TXT), to Linux in an otherwise empty root directory, with the same
arguments and an empty environment, and compares every byte of output and the
exit codes. Linux is the oracle. Of the output itself this knows only that each
program did its work on Linux (WORKED): two equal failures prove nothing. The
kernel's own checks (the `linux gate` line) must have passed too.

Usage: check-k6-python.py <build/k6> <serial.log>     (as root: it uses chroot)
Exit: 0 all equal, 1 any difference, 2 could not compare (SKIP).
"""

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location("check_k6_run", Path(__file__).resolve().parent / "check-k6-run.py")
k6 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k6)

PYTHON = "/usr/bin/python3"
RUNS = {
    "python-probe": [PYTHON, "/probe.py"],
    "python-error": [PYTHON, "-c", "import nothing"],
    "ledger-python": ["/ledger.test", "--test-threads=1", "python"],
}
# What a run that did its work looks like: its output and its exit code.
WORKED = {
    "python-probe": (
        r"== language\n(?s:.*)\n== bootdirs\n\['pkg', 'top\.txt'\]\n\['__init__\.py', 'data\.txt'\]\n"
        r"\[True, False\]\n\[True, True, True, False, False\]\n315 \['pkg', 'top\.txt'\]\n"
        r"== novacore\nCommands:\n  /help\n(?s:.*)  /study FILE(?s:.*)\n0\n== the end\n",
        "exit=0",
    ),
    "python-error": (r"(?s:.*)\nModuleNotFoundError: No module named 'nothing'\n", "exit=1"),
    "ledger-python": (r"(?s:.*)\ntest result: ok\. 1 passed; 0 failed;(?s:.*)", "exit=0"),
}


def make_root(root: Path, modules: Path) -> str:
    """The tree Nucleus shows (kernel/src/linuxfs.rs). Returns the home."""
    home, *rows = (modules / "FILES.TXT").read_text(encoding="utf-8").splitlines()
    for row in rows:
        path, name = row.split("\t")
        if not (modules / name).exists():
            continue  # a file of the other image
        target = root / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(modules / name, target)
        target.chmod(0o555 if target.read_bytes()[:4] == b"\x7fELF" else 0o444)
    for name in ("dev", "tmp"):
        (root / name).mkdir(exist_ok=True)
    os.mknod(root / "dev/null", 0o666 | 0o020000, os.makedev(1, 3))
    return home


def linux_run(root: Path, home: str, argv: list[str]) -> tuple[str, str]:
    def enter() -> None:
        os.chroot(root)
        os.chdir(home)

    done = subprocess.run(argv, env={}, preexec_fn=enter, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=120)
    return k6.ELAPSED.sub("finished in T", done.stdout.decode("utf-8")), f"exit={done.returncode}"


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    modules, log = Path(sys.argv[1]), Path(sys.argv[2])
    if sys.platform != "linux" or os.geteuid() != 0:
        print("SKIP K6-12: the comparison needs root on Linux (chroot)")
        return 2
    if not (modules / "PYTHON.ELF").exists() or not log.exists():
        print("SKIP K6-12: no Python in build/k6 or no serial log")
        return 2
    text = log.read_text(encoding="utf-8", errors="replace")
    guest = k6.guest_runs(text)
    problems = k6.gate_problems(text) + [f"unexpected run {label}" for label in guest if label not in RUNS]
    lines = 0
    for label, argv in RUNS.items():
        with tempfile.TemporaryDirectory() as scratch:
            want = linux_run(Path(scratch), make_root(Path(scratch), modules), argv)
        lines += want[0].count("\n")
        output, code = WORKED[label]
        if not k6.re.fullmatch(output, want[0]) or want[1] != code:
            problems.append(f"run {label} does not do its work on Linux either: {want[0][-300:]!r} {want[1]}")
        got = guest.get(label)
        if got == want:
            continue
        if got is None:
            problems.append(f"run {label} missing on Nucleus")
            continue
        a, b = (want[0] + want[1]).split("\n"), (got[0] + got[1]).split("\n")
        at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        problems.append(f"run {label} differs at line {at + 1}\n  Linux:   {a[at:at + 3]!r}\n  Nucleus: {b[at:at + 3]!r}")
    frames = k6.re.search(r"K6_PYTHON_DONE frames_free_before=(\d+) frames_free_after=(\d+)", text)
    if not frames:
        problems.append("the gate did not finish (no K6_PYTHON_DONE)")
    elif frames.group(1) != frames.group(2):
        problems.append(f"memory leaked: {frames.group(0)}")
    same = sum(label in guest for label in RUNS) - sum("differs" in p for p in problems)
    print(f"{log.name}: {same} of {len(RUNS)} Python runs identical to Linux ({lines} lines of output)")
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print("PASS: K6-12")
    return 0


if __name__ == "__main__":
    sys.exit(main())
