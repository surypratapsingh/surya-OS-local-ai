#!/usr/bin/env python3
"""K6-13 verdict: NovaCore's own tests on Nucleus against the same on Linux.

Both sides run the same Python and the same files under the same paths, on
Linux in an otherwise empty root directory as an ordinary user, and print one
verdict per test (kernel/user/novacore-probe/run_tests.py). Every test must
have the same verdict. What differs or fails on purpose is listed below with
its reason, and a listed test that no longer does so is a problem too.

Usage: check-k6-novacore.py <build/k6> <serial.log>...   (as root: it uses chroot)
Exit: 0 as expected, 1 not, 2 could not compare (SKIP).
"""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# Not ok on either side.
NO_SHELL = "its stand-in program is a shell script, and there is no /bin/sh"
NO_ZLIB = "Word files need zlib, which this Python was built without"
FAILS_ON_BOTH = {
    "test_desktop.DocumentTests.test_the_broker_checks_the_format": NO_ZLIB,
    "test_documents.FolderTests.test_docx_with_control_characters_is_still_well_formed_xml": NO_ZLIB,
    "test_llm_extra.TestProcessGroup.test_keyboard_interrupt_stops_the_grandchild_too": NO_SHELL,
    "test_llm_extra.TestProcessGroup.test_terminating_an_exited_runner_is_harmless": NO_SHELL,
    "test_llm_extra.TestProcessGroup.test_timeout_stops_the_grandchild_too": NO_SHELL,
    "test_study.TestStudySession.test_missing_points_or_error_marks_unverifiable_without_inventing_values": NO_SHELL,
    "test_study_extra.TestCaseMemoryGate.test_verified_answer_is_remembered": NO_SHELL,
    "test_study_extra.TestSessionApi.test_summary_counts_each_verdict": NO_SHELL,
    "test_study_extra.TestVerdicts.test_failed_verdict": NO_SHELL,
    "test_study_extra.TestVerdicts.test_unverifiable_verdict": NO_SHELL,
    "test_study_extra.TestVerdicts.test_verdict_read_from_stderr_too": NO_SHELL,
    "test_study_extra.TestVerdicts.test_verified_with_evidence_is_parsed": NO_SHELL,
}
# Ok on Linux, not on Nucleus.
NOT_ON_NUCLEUS = {
    "test_no_sockets.NoSocketsTests.test_audit_hook_detects_socket_events_when_recording":
        "it opens a socket to see that the check notices, and Nucleus has no network",
}
RESULT = re.compile(r"^RESULT (\S+) (ok|FAIL|ERROR|skip)", re.M)
MODULE = re.compile(r"^MODULE (\S+) ran=(\d+) skipped=(\d+) failed=(\d+) ", re.M)


def verdicts(text: str) -> dict[str, str]:
    """Test -> verdict. One verdict per test: a failing subtest decides."""
    found: dict[str, str] = {}
    for test, verdict in RESULT.findall(text):
        verdict = "bad" if verdict in ("FAIL", "ERROR") else verdict
        if found.get(test) != "bad":
            found[test] = verdict
    return found


def make_root(root: Path, modules: Path) -> None:
    """The tree Nucleus shows (kernel/src/linuxfs.rs)."""
    for row in (modules / "FILES.TXT").read_text(encoding="utf-8").splitlines()[1:]:
        path, name, *part = row.split("\t")
        data = (modules / name).read_bytes()
        if part:
            data = data[int(part[0]):int(part[0]) + int(part[1])]
        target = root / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o555 if data[:4] == b"\x7fELF" else 0o444)
    for name in ("dev", "tmp"):
        (root / name).mkdir(exist_ok=True)
    root.chmod(0o755)
    (root / "tmp").chmod(0o1777)
    for name, minor in (("null", 3), ("urandom", 9)):
        os.mknod(root / "dev" / name, 0o666 | 0o020000, os.makedev(1, minor))
        (root / "dev" / name).chmod(0o666)


def linux_run(root: Path, argv: list[str]) -> str:
    def enter() -> None:
        os.chroot(root)
        os.chdir("/")
        os.setgroups([])
        os.setgid(1000)
        os.setuid(1000)

    done = subprocess.run(argv, env={}, preexec_fn=enter, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    return done.stdout.decode("utf-8", "replace")


def compare(linux: dict[str, str], guest: dict[str, str]) -> list[str]:
    problems = [f"{t}: only on {'Linux' if t in linux else 'Nucleus'}" for t in sorted(linux.keys() ^ guest.keys())]
    for test in sorted(linux.keys() & guest.keys()):
        want = ("bad", "bad") if test in FAILS_ON_BOTH else ("ok", "bad") if test in NOT_ON_NUCLEUS else None
        got = (linux[test], guest[test])
        if want is None and (got[0] != got[1] or "bad" in got) or want is not None and got != want:
            problems.append(f"{test}: {got[0]} on Linux, {got[1]} on Nucleus")
    problems += [f"{t}: listed here, did not run" for t in sorted(FAILS_ON_BOTH.keys() | NOT_ON_NUCLEUS) if t not in guest]
    return problems


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    modules, logs = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
    if sys.platform != "linux" or os.geteuid() != 0:
        print("SKIP K6-13: the comparison needs root on Linux (chroot)")
        return 2
    if not (modules / "TREE.BIN").exists() or not all(log.exists() for log in logs):
        print("SKIP K6-13: no NovaCore in build/k6 or no serial log")
        return 2
    runs = [line.split("\t") for lane in sorted(modules.glob("RUNS?.TXT"))
            for line in lane.read_text(encoding="utf-8").splitlines()]
    problems, guest, ended = [], {}, set()
    for log in logs:
        text = log.read_text(encoding="utf-8", errors="replace").replace("\r", "")
        guest |= verdicts(text)
        ended |= {m[0] for m in MODULE.findall(text)}
        if not re.search(r"^linux gate: +\d+ checks passed, 0 failed$", text, re.M):
            problems.append(f"{log.name}: the kernel's own misuse checks did not all pass")
        frames = re.search(r"K6_LISTED_DONE frames_free_before=(\d+) frames_free_after=(\d+)", text)
        if not frames:
            problems.append(f"{log.name}: the runs did not finish")
        elif frames.group(1) != frames.group(2):
            problems.append(f"{log.name}: memory leaked: {frames.group(0)}")
        problems += [f"{log.name}: {line}" for line in sorted(set(re.findall(r"syscall \d+ -> -ENOSYS", text.split("K6_RUN_BEGIN", 1)[-1])))]
    problems += [f"test file {r[0]} did not run to its end on Nucleus" for r in runs if r[0] not in ended]
    with tempfile.TemporaryDirectory() as scratch:
        Path(scratch).chmod(0o755)
        make_root(Path(scratch), modules)
        with ThreadPoolExecutor(4) as pool:
            linux = {}
            for text in pool.map(lambda r: linux_run(Path(scratch), r[2:]), runs):
                linux |= verdicts(text)
    problems += compare(linux, guest)
    count = {v: sum(g == v for g in guest.values()) for v in ("ok", "skip", "bad")}
    same = sum(linux.get(t) == v for t, v in guest.items())
    print(f"NovaCore on Nucleus: {len(guest)} tests from {len(ended)} of {len(runs)} files: {count['ok']} ok, "
          f"{count['skip']} skipped, {count['bad']} not ok; {same} have the same verdict on Linux")
    for title, listed in (("not ok on Linux either", FAILS_ON_BOTH), ("not ok on Nucleus only", NOT_ON_NUCLEUS)):
        for reason in sorted(set(listed.values())):
            print(f"  {sum(r == reason for r in listed.values())} {title}: {reason}")
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print("PASS: K6-13")
    return 0


if __name__ == "__main__":
    sys.exit(main())
