#!/usr/bin/env python3
"""K6-15 verdict: llama.cpp on Nucleus against the same program on Linux.

Both sides run the same program files under the same paths with the same
arguments and an empty environment, Linux in an otherwise empty root directory,
and every byte of output and every exit code must be equal. Linux is the
oracle. Two equal failures prove nothing, so every run must also have done its
work: what that means is in WORKED. An answer that a JSON schema limits is read
by Python's json module and compared with the schema by hand, here.

Not compared: the times at the start of an error line. The two runs whose random
numbers come from /dev/urandom must differ instead, from each other too.

Usage: check-k6-llama.py <build/k6> <serial.log>     (as root: it uses chroot)
Exit: 0 as expected, 1 not, 2 could not compare (SKIP).
"""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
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


k6, novacore = load("check-k6-run"), load("check-k6-novacore")
TIME = re.compile(r"^\d+\.\d\d\.\d\d\d\.\d\d\d ", re.M)
END = r" \[end of text\]\n\n\n"
WORKED = {
    "llama-greedy": (r" open the timer(?s:.{200,})\n\n", "exit=0"),
    "llama-threads": (r" open the timer(?s:.{8,})\n\n", "exit=0"),
    "llama-drawn": (r" what time is it(?s:.{200,})\n\n", "exit=0"),
    "llama-urandom": (r" what time is it(?s:.{40,})\n\n", "exit=0"),
    "llama-schema": (r"(?s:.*)" + END, "exit=0"),
    "llama-no-model": (r"(?s:.*)failed to open GGUF file '/models/none\.gguf' \(No such file or directory\)\n(?s:.*)", "exit=1"),
    "llama-not-a-model": (r"(?s:.*)invalid magic characters(?s:.*)", "exit=1"),
    "brain": (r"memory: ok\ntime passes: True\n== NovaCore exit=0\n(?s:.*)\(timer\.set\)\. Type yes to do it, or no to cancel\.\n"
              r"nova> Timer (?s:.*) set for \d+ minute\(s\)\.(?s:.*)\n== the end\n", "exit=0"),
}


def linux_run(root: Path, argv: list[str]) -> tuple[str, str]:
    def enter() -> None:
        os.chroot(root)
        os.chdir("/")

    done = subprocess.run(argv, env={}, preexec_fn=enter, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=120)
    return settle(done.stdout), f"exit={done.returncode}"


def settle(output: bytes) -> str:
    """The serial driver writes \\r\\n for \\n. A model writes bytes that are not
    UTF-8 too; "surrogateescape" keeps each of them, as U+DC80 to U+DCFF."""
    return TIME.sub("T ", output.replace(b"\r", b"").decode("utf-8", "surrogateescape"))


def fits_schema(text: str) -> bool:
    """SCHEMA of tools/gen-k6-llama.py, written out."""
    try:
        value = json.loads(re.sub(END + r"\Z", "", text))
    except ValueError:
        return False
    if set(value) == {"say"}:
        # llama.cpp counts a lead byte and its continuation bytes (80 to BF) as one
        # character, even where that is no character of Unicode.
        return isinstance(value["say"], str) and 1 <= sum(not "\udc80" <= c <= "\udcbf" for c in value["say"]) <= 20
    return set(value) == {"color", "count"} and value["color"] in ("red", "green") and value["count"] in range(1, 100)


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    modules, log = Path(sys.argv[1]), Path(sys.argv[2])
    if sys.platform != "linux" or os.geteuid() != 0:
        print("SKIP K6-15: the comparison needs root on Linux (chroot)")
        return 2
    if not (modules / "LLAMA.ELF").exists() or not log.exists():
        print("SKIP K6-15: no llama.cpp in build/k6 or no serial log")
        return 2
    runs = {r[0]: r[2:] for r in (line.split("\t") for line in (modules / "RUNS.TXT").read_text(encoding="utf-8").splitlines())}
    text = settle(log.read_bytes())
    guest = k6.guest_runs(text)
    problems = k6.gate_problems(text) + [f"unexpected run {label}" for label in guest if label not in runs]
    # One root for each run: they write below /tmp.
    def on_linux(argv: list[str]) -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as scratch:
            novacore.make_root(Path(scratch), modules)
            return linux_run(Path(scratch), argv)

    with ThreadPoolExecutor(4) as pool:
        linux = dict(zip(runs, pool.map(on_linux, runs.values())))
    same = chars = 0
    drawn: list[str] = []
    for label, want in linux.items():
        got = guest.get(label)
        if got is None:
            problems.append(f"run {label} missing on Nucleus")
            continue
        pattern, code = WORKED[re.sub(r"-\d+$", "", label)]
        for where, (output, ended) in (("Linux", want), ("Nucleus", got)):
            if not re.fullmatch(pattern, output) or ended != code:
                problems.append(f"run {label} does not do its work on {where}: {output[-300:]!r} {ended}")
            elif label.startswith("llama-schema") and not fits_schema(output):
                problems.append(f"run {label} on {where}: not what the schema allows: {output!r}")
        if label.startswith("llama-urandom"):
            drawn += [want[0], got[0]]
            continue
        chars += len(want[0])
        if got == want:
            same += 1
            continue
        a, b = (want[0] + want[1]), (got[0] + got[1])
        at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        problems.append(f"run {label} differs at character {at}\n  Linux:   {a[at:at + 200]!r}\n  Nucleus: {b[at:at + 200]!r}")
    if len(set(drawn)) != 4:
        problems.append(f"{len(set(drawn))} different texts from /dev/urandom, not 4: {drawn!r}")
    unknown = sorted(set(re.findall(r"syscall \d+ -> -ENOSYS", text.split("K6_RUN_BEGIN", 1)[-1])))
    problems += [f"Nucleus does not know a call: {line}" for line in unknown]
    frames = re.search(r"K6_LISTED_DONE frames_free_before=(\d+) frames_free_after=(\d+)", text)
    if not frames:
        problems.append("the runs did not finish (no K6_LISTED_DONE)")
    elif frames.group(1) != frames.group(2):
        problems.append(f"memory leaked: {frames.group(0)}")
    answers = {re.sub(END + r"\Z", "", guest[r][0]) for r in runs if r.startswith("llama-schema") and r in guest}
    print(f"{log.name}: {same} of {len(runs) - 2} llama.cpp runs identical to Linux ({chars} characters); "
          f"{len(set(drawn))} different texts from 4 runs with /dev/urandom; {len(answers)} different answers to a JSON schema")
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print("PASS: K6-15")
    return 0


if __name__ == "__main__":
    sys.exit(main())
