#!/usr/bin/env python3
"""K6-8 verdict: programs on Nucleus against the same files on Linux.

The selftest image runs HELLO.ELF, FSPROBE.ELF, THREADS.ELF and SPAWN.ELF once, VECTORS.ELF
twice where the processor has AVX, RIGHTS.ELF where it has NX, each mathd
test binary (*.TST) twice (one test thread, then four), and MATHD.ELF once per line of
CLAIMS.TXT in ring 3, and prints their output between K6_RUN_BEGIN and
K6_RUN_END (kernel/src/linuxselftest.rs). This runs the same files with the
same arguments on this machine and compares every byte of output and every
exit code. (`--skip python`: one ledger test starts python3, which is not on
the image.) Linux is the oracle; nothing here knows what the output should be.

It also checks the verdicts against SymPy (expected.txt): a claim SymPy calls
false must not come out Verified.

Usage: check-k6-run.py <build/k6> <serial.log> [<serial.log> ...]
Exit: 0 all equal, 1 any difference, 2 nothing could be compared (SKIP).
"""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

BEGIN = re.compile(r"K6_RUN_BEGIN (\S+)$")
END = re.compile(r"K6_RUN_END (\S+) (.*)$")
# The one line the kernel itself prints inside a run: the last, before END.
KERNEL = re.compile(r"proc: PID \d+ \(\S+\) exited with code (\d+)\n\Z")
GATE = re.compile(r"^linux gate: +\d+ checks passed, (\d+) failed$", re.M)


# The only text two correct runs may disagree on: libtest's elapsed time.
ELAPSED = re.compile(r"finished in \d+\.\d\ds")
# With four test threads libtest prints its lines in the order tests finish,
# which differs from run to run on Linux too: those runs (label NAME.TST@4) are
# compared as sorted lines. Every other run is compared as it is.
ANY_ORDER = "@4"


def settle(label: str, output: str) -> str:
    return "".join(sorted(output.splitlines(keepends=True))) if label.endswith(ANY_ORDER) else output


NO_AVX = "linux gate:  SKIP vectors: this processor has no AVX"
NO_NX = "linux gate:  SKIP rights: this processor has no NX"


TESTS_OK = re.compile(r"^test result: ok\. (\d+) passed; 0 failed", re.M)


def gate_problems(log: str) -> list[str]:
    """The kernel's own misuse checks must have run, and none failed."""
    gates = GATE.findall(log.replace("\r\n", "\n"))
    if gates and not any(map(int, gates)):
        return []
    return [f"linux gate: {' and '.join(gates)} checks failed" if gates else "no linux gate result"]


def guest_runs(log: str) -> dict[str, tuple[str, str]]:
    runs: dict[str, tuple[str, str]] = {}
    label, lines = None, []
    for line in log.replace("\r\n", "\n").split("\n"):
        begin, end = BEGIN.search(line), END.search(line)
        if begin:
            label, lines = begin.group(1), []
        elif end and end.group(1) == label:
            if label in runs:
                raise ValueError(f"run {label} appears twice")
            # What stands before END on its line is output without a newline.
            output = "".join(f"{text}\n" for text in lines) + line[: end.start()]
            kernel = KERNEL.search(output)
            if kernel and end.group(2) == f"exit={kernel.group(1)}":
                output = output[: kernel.start()]
            output = ELAPSED.sub("finished in T", output)
            runs[label] = (settle(label, output), end.group(2))
            label = None
        elif label is not None:
            lines.append(line)
    return runs


def linux_run(image: Path, argv: list[str], cwd: str | None = None) -> tuple[str, str]:
    done = subprocess.run(argv, executable=str(image.resolve()), env={}, cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    return ELAPSED.sub("finished in T", done.stdout.decode("utf-8")), f"exit={done.returncode}"


def compare(name: str, log: str, linux: dict[str, tuple[str, str]], expected: list[bool]) -> list[str]:
    guest = guest_runs(log)
    for runs, said, what in (("vectors", NO_AVX, "AVX"), ("rights", NO_NX, "NX")):
        if said in log.replace("\r\n", "\n").split("\n"):
            linux = {label: run for label, run in linux.items() if not label.startswith(runs)}
            print(f"{name}: SKIP {runs}: a processor without {what}")
    problems = [f"{name}: run {label} missing on Nucleus" for label in linux if label not in guest]
    problems += [f"{name}: unexpected run {label}" for label in guest if label not in linux]
    for label, want in linux.items():
        if label in guest and guest[label] != want:
            problems.append(f"{name}: run {label} differs\n  Linux:   {want!r}\n  Nucleus: {guest[label]!r}")
    problems += [f"{name}: {problem}" for problem in gate_problems(log)]
    if "K6_RUN_DONE" not in log:
        problems.append(f"{name}: the gate did not finish (no K6_RUN_DONE)")
    frames = re.search(r"frames_free_before=(\d+) frames_free_after=(\d+)", log)
    if frames and frames.group(1) != frames.group(2):
        problems.append(f"{name}: memory leaked: {frames.group(0)}")
    verified = [guest.get(str(i), ("", ""))[0].startswith("Verdict: Verified") for i in range(1, len(expected) + 1)]
    for i, (got, true) in enumerate(zip(verified, expected), start=1):
        if got and not true:
            problems.append(f"{name}: claim {i} came out Verified, SymPy calls it false")
    for end, how in ((".TST", "one test thread"), (ANY_ORDER, "four test threads")):
        passed = [TESTS_OK.search(guest.get(label, ("", ""))[0]) for label in linux if label.endswith(end)]
        if passed:
            print(f"{name}: {sum(m is not None for m in passed)} of {len(passed)} mathd test binaries pass on Nucleus, "
                  f"{sum(int(m.group(1)) for m in passed if m)} tests, {how}")
    same = sum(guest.get(label) == want for label, want in linux.items())
    print(f"{name}: {same} of {len(linux)} runs identical to Linux; "
          f"{sum(v and e for v, e in zip(verified, expected))} of {sum(expected)} true claims Verified, "
          f"{sum(v and not e for v, e in zip(verified, expected))} of {len(expected) - sum(expected)} false claims Verified")
    return problems


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    k6, logs = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
    if sys.platform != "linux" or platform.machine() != "x86_64":
        print("SKIP K6-8: the oracle is x86-64 Linux, and this host is not")
        return 2
    logs = [p for p in logs if p.exists()]
    if not (k6 / "MATHD.ELF").exists() or not logs:
        print("SKIP K6-8: no programs in build/k6 or no selftest serial log")
        return 2
    claims = (k6 / "CLAIMS.TXT").read_text(encoding="ascii").splitlines()
    expected = [line == "true" for line in (k6 / "expected.txt").read_text(encoding="ascii").splitlines()]
    if not claims or len(claims) != len(expected):
        print(f"FAIL: K6-8: {len(claims)} claims but {len(expected)} expected verdicts")
        return 1
    with ThreadPoolExecutor(os.cpu_count() or 1) as pool:
        results = pool.map(lambda c: linux_run(k6 / "MATHD.ELF", ["mathd-cli", "--claim", c]), claims)
        linux = {str(i): result for i, result in enumerate(results, start=1)}
    cwd = (k6 / "FILES.TXT").read_text(encoding="utf-8").splitlines()[0]
    for binary in sorted(k6.glob("*.TST")):
        linux[binary.name] = linux_run(binary, [binary.name, "--test-threads=1", "--skip", "python"], cwd)
        output, code = linux_run(binary, [binary.name, "--test-threads=4", "--skip", "python"], cwd)
        linux[binary.name + ANY_ORDER] = (settle(ANY_ORDER, output), code)
        if not TESTS_OK.search(linux[binary.name][0]):
            print(f"FAIL: {binary.name} does not pass on Linux either: {linux[binary.name]!r}")
            return 1
    with tempfile.TemporaryDirectory() as scratch:
        linux["fsprobe"] = linux_run(k6 / "FSPROBE.ELF", ["fs-probe"], scratch)
    with tempfile.TemporaryDirectory() as scratch:
        linux["spawn"] = linux_run(k6 / "SPAWN.ELF", ["spawn-probe"], scratch)
    linux["threads"] = linux_run(k6 / "THREADS.ELF", ["thread-probe"])
    linux["vectors"] = linux_run(k6 / "VECTORS.ELF", ["vector-probe"])
    linux["vectors-next"] = linux_run(k6 / "VECTORS.ELF", ["vector-probe", "after a program"])
    linux["rights"] = linux_run(k6 / "RIGHTS.ELF", ["rights-probe"])
    if linux["vectors"][0] == "no AVX\n":
        print("FAIL: K6-18 needs a Linux host whose processor has AVX")
        return 1
    linux["hello"] = linux_run(k6 / "HELLO.ELF", ["hello-musl", "one", "two words"])
    problems: list[str] = []
    for log in logs:
        problems += compare(log.name, log.read_text(encoding="utf-8", errors="replace"), linux, expected)
    for problem in problems[:20]:
        print(f"FAIL: {problem}")
    if problems:
        print(f"FAIL: K6-8: {len(problems)} problems")
        return 1
    print("PASS: K6-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
