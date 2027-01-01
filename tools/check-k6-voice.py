#!/usr/bin/env python3
"""K6-21 verdict: speech to text on Nucleus against the same on Linux.

Both sides run the same programs with the same arguments and read the speech
model and the sound from the same pendrive image (Linux from a copy of its
files), Linux in an otherwise empty root directory. Linux is the oracle: every byte of output and every exit code
must be equal. Two equal failures prove nothing, so each run must also have done
its work (WORKED): the words President Kennedy is known to have said, and a
timer that NovaCore set because it was told to.

Usage: check-k6-voice.py <build/k6> <pendrive.img> <serial.log> [<serial.log> ...]
       (as root: it uses chroot; needs mtools)
Exit: 0 as expected, 1 not, 2 could not compare (SKIP).
"""

import importlib.util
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


k6, novacore, llama = load("check-k6-run"), load("check-k6-novacore"), load("check-k6-llama")

KENNEDY = "and so my fellow americans ask not what your country can do for you ask what you can do for your country"
NOVACORE = (
    "== NovaCore exit=0\n"
    '[voice] listening. Say "Nova" and a command.\n'
    "nova> NOVA would set a 5-minute timer (timer.set). Type yes to do it, or no to cancel.\n"
    "nova> Timer set for 5 minute(s). It rings only while NOVA is running.\n"
    "[voice] the listener stopped (status 0).\n"
    "\n== the end\n"
)
WORKED = {
    "voice-person": lambda text, code: " ".join(re.findall(r"[a-z]+", text.lower())) == KENNEDY and code == "exit=0",
    "voice-no-model": lambda text, code: text.startswith("tinyasr-listen: /none/en-ru-uk.tzf: No such file") and code == "exit=1",
    "voice-no-sound": lambda text, code: text.startswith("tinyasr-listen: /disk/none.raw: No such file") and code == "exit=1",
    # The sentence that was not for NOVA has left no trace.
    "voice-novacore": lambda text, code: text == NOVACORE and code == "exit=0",
}


def linux_run(modules: Path, pendrive: Path, argv: list[str]) -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        novacore.make_root(root, modules)
        (root / "disk").mkdir()
        # mtools reads the image where the kernel cannot mount FAT.
        subprocess.run(["mcopy", "-s", "-i", str(pendrive), "::/*", str(root / "disk")], check=True)
        return llama.linux_run(root, argv)


def compare(text: str, runs: dict[str, tuple[str, str]]) -> list[str]:
    """What is wrong with one machine's serial output, given what Linux said."""
    guest = k6.guest_runs(text)
    problems = k6.gate_problems(text) + [f"unexpected run {label}" for label in guest if label not in runs]
    for label, want in runs.items():
        if not WORKED[label](*want):
            problems.append(f"run {label} does not do its work on Linux: {want}")
        if label not in guest:
            problems.append(f"run {label} missing on Nucleus")
        elif guest[label] != want:
            problems.append(f"run {label} differs\n  Linux:   {want}\n  Nucleus: {guest[label]}")
    problems += [f"Nucleus does not know a call: {line}" for line in sorted(set(re.findall(r"syscall \d+ -> -ENOSYS", text.split("K6_RUN_BEGIN", 1)[-1])))]
    frames = re.search(r"K6_LISTED_DONE frames_free_before=(\d+) frames_free_after=(\d+)", text)
    if not frames:
        problems.append("the runs did not finish (no K6_LISTED_DONE)")
    elif frames.group(1) != frames.group(2):
        problems.append(f"memory leaked: {frames.group(0)}")
    return problems


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    modules, pendrive, logs = Path(sys.argv[1]), Path(sys.argv[2]).resolve(), [Path(p) for p in sys.argv[3:]]
    if sys.platform != "linux" or os.geteuid() != 0:
        print("SKIP K6-21: the comparison needs root on Linux (chroot)")
        return 2
    problems, seen = [], set()
    for number, log in enumerate(logs, start=1):
        rows = [line.split("\t") for line in (modules / f"RUNS{number}.TXT").read_text(encoding="utf-8").splitlines()]
        runs = {label: linux_run(modules, pendrive, argv) for label, _, *argv in rows}
        seen |= set(runs)
        text = llama.settle(log.read_bytes())
        problems += [f"{log.name}: {problem}" for problem in compare(text, runs)]
        guest = k6.guest_runs(text)
        for label, (output, code) in guest.items():
            print(f"{log.name}: {label}: {output.strip()!r} {code}")
        print(f"{log.name}: {sum(guest.get(label) == want for label, want in runs.items())} of {len(runs)} runs identical to Linux")
    if seen != set(WORKED):
        problems.append(f"runs not compared: {sorted(set(WORKED) - seen)}")
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print("PASS: K6-21")
    return 0


if __name__ == "__main__":
    sys.exit(main())
