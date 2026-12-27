#!/usr/bin/env python3
"""Which syscalls in an strace log does Nucleus's linux_dispatch not handle?

usage: strace-vs-nucleus.py LINUX_RS UNISTD_64_H STRACE_LOG [BASELINE_LOG]
  LINUX_RS     kernel/src/linux.rs (any commit; read as text)
  UNISTD_64_H  x86-64 syscall numbers, e.g. /usr/include/x86_64-linux-gnu/asm/unistd_64.h
  STRACE_LOG   output of `strace -f -o LOG ...`
  BASELINE_LOG optional: calls also in it are labelled "startup" (the same
               interpreter running `pass`), not caused by the program.
Prints per syscall: status, name, count, the programs that made it (python3 =
the traced interpreter and its forks; others by execve target), first line seen.
Status: OK handled, PARTIAL (arm has an `if` guard), ENOSYS/EOPNOTSUPP (arm
refuses), MISSING (falls to the `_ =>` arm, which returns ENOSYS).
"""
import re
import sys


def numbers(header):
    return {m[1]: int(m[2]) for m in re.finditer(r"#define __NR_(\w+)\s+(\d+)", header)}


def arms(rs):
    """number -> status, from the match inside linux_dispatch only."""
    body = rs.split("fn linux_dispatch", 1)[1].split("match num {", 1)[1]
    out = {}
    for line in body.split("\n        _ =>", 1)[0].splitlines():
        m = re.match(r"^        ([\d\s|.=]+?)( if .+?)? =>\s*(.*)$", line)
        if not m:
            continue
        status = "PARTIAL" if m[2] else "OK"
        if m[3].startswith("ENOSYS"):
            status = "ENOSYS"
        elif m[3].startswith("EOPNOTSUPP"):
            status = "EOPNOTSUPP"
        for part in m[1].split("|"):
            lo, _, hi = part.strip().replace("=", "").partition("..")
            for n in range(int(lo), int(hi or lo) + 1):
                # a guarded arm never beats an unguarded one for the same number
                if out.get(n, "PARTIAL") == "PARTIAL":
                    out[n] = status
    return out


def calls(log):
    """name -> (count, first line, {programs}); only lines that start a call.
    A process is "python3" (its real name is unknown) until an execve of it
    succeeds; after that it is the basename of the program it ran. A thread
    (a CLONE_THREAD clone) counts as its parent's program."""
    lines = log.splitlines()
    parent, opened = {}, {}                           # tid -> creating tid
    for line in lines:
        m = re.match(r"^(\d+)\s+clone\(.*CLONE_THREAD.*", line)
        if m:
            done = re.search(r"= (\d+)\s*$", line)
            if done:
                parent[done[1]] = m[1]
            else:
                opened[m[1]] = 1
        r = re.match(r"^(\d+)\s+<\.\.\. clone resumed>.*= (\d+)\s*$", line)
        if r and r[1] in opened:
            parent[r[2]] = r[1]
    seen, exe, pending = {}, {}, {}

    def program(pid):
        return exe.get(pid) or (program(parent[pid]) if pid in parent else "python3")

    for line in lines:
        m = re.match(r"^(?:(\d+)\s+)?(\w+)\(", line)
        r = re.match(r"^(?:(\d+)\s+)?<\.\.\. execve resumed>.*= (-?\d+)", line)
        if r and r[2] == "0" and r[1] in pending:
            exe[r[1]] = pending.pop(r[1])
        if not m:
            continue
        pid = m[1]
        if m[2] == "execve":
            base = re.match(r'[^"]*"([^"]*)"', line[line.index("execve"):])[1].rsplit("/", 1)[-1]
            if re.search(r"= 0\s*$", line):
                exe[pid] = base
            elif "<unfinished" in line:
                pending[pid] = base
        n, first, progs = seen.get(m[2], (0, line.strip(), set()))
        progs.add(program(pid))
        seen[m[2]] = (n + 1, first, progs)
    return seen


def compare(rs, header, log, baseline=""):
    nums, table, base = numbers(header), arms(rs), calls(baseline)
    rows = []
    for name, (count, first, progs) in sorted(calls(log).items()):
        status = table.get(nums[name], "MISSING") if name in nums else "UNKNOWN"
        rows.append((status, name, count, first, name in base, sorted(progs)))
    return rows


if __name__ == "__main__":
    a = [open(p, encoding="utf-8", errors="replace").read() for p in sys.argv[1:5]]
    for status, name, count, first, startup, progs in compare(*a):
        if status != "OK":
            print(f"{status:10} {name:16} x{count:<5} {'startup ' if startup else ''}by {','.join(progs)[:60]}\n{'':11}{first[:120]}")
