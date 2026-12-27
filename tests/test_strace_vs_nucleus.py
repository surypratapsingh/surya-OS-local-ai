#!/usr/bin/env python3
"""tools/strace-vs-nucleus.py: statuses on made-up inputs (hand-derived), plus
the real x86-64 numbering of two calls (read = 0, write = 1, Linux ABI)."""
import importlib.util
from pathlib import Path
import unittest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "strace-vs-nucleus.py"
spec = importlib.util.spec_from_file_location("sv", TOOL)
sv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sv)

RS = """fn linux_dispatch(num: u64) -> i64 {
    match num {
        59 => sys_execve(a1),
        1 => fs::write(a1),
        0 => fs::read(a1),
        102 | 104 => 1000,
        40 | 291 => ENOSYS,
        188..=190 => EOPNOTSUPP,
        157 if a1 == 15 => 0,
        _ => {
            ENOSYS
        }
    }
}
"""
H = "\n".join(f"#define __NR_{n} {v}" for n, v in
              [("read", 0), ("write", 1), ("sendfile", 40), ("prctl", 157), ("execve", 59), ("sysinfo", 99), ("clone", 56), ("statfs", 137), ("getppid", 110), ("getuid", 102),
               ("lgetxattr", 189), ("inotify_init", 253), ("epoll_create1", 291)])
LOG = """5 read(3, "", 4) = 0
5 write(1, "x", 1) = 1
5 getuid() = 1000
5 sendfile(1, 2, NULL, 9) = -1 ENOSYS
5 lgetxattr("a", "b", NULL, 0) = -1
5 prctl(PR_SET_NAME, "x") = 0
5 inotify_init() = 4
5 inotify_init() = 5
5 mystery() = 0
5 read(3 <unfinished ...>
6 execve("/bin/df", ["df"], 0x1) = 0
6 statfs("/", {}) = 0
7 execve("/bin/x", ["x"], 0x1 <unfinished ...>
7 <... execve resumed>) = 0
7 getppid() = 1
8 execve("/bin/nope", ["x"], 0x1) = -1 ENOENT (No such file or directory)
8 getppid() = 1
6 clone(child_stack=0x1, flags=CLONE_VM|CLONE_THREAD <unfinished ...>
9 sysinfo({}) = 0
6 <... clone resumed>) = 9
"""


class T(unittest.TestCase):
    def test_statuses(self):
        rows = {r[1]: r for r in sv.compare(RS, H, LOG, "5 inotify_init() = 4\n")}
        self.assertEqual({k: v[0] for k, v in rows.items()}, {
            "read": "OK", "write": "OK", "getuid": "OK", "sendfile": "ENOSYS",
            "lgetxattr": "EOPNOTSUPP", "prctl": "PARTIAL", "inotify_init": "MISSING",
            "mystery": "UNKNOWN", "statfs": "MISSING", "getppid": "MISSING", "execve": "OK", "sysinfo": "MISSING", "clone": "MISSING"})
        self.assertEqual(rows["inotify_init"][2], 2)   # counted twice
        self.assertEqual(rows["read"][2], 2)           # the unfinished line counts once
        self.assertTrue(rows["inotify_init"][4])       # also in the baseline
        self.assertFalse(rows["read"][4])
        self.assertEqual(rows["statfs"][5], ["df"])                 # exec'd program, not python
        self.assertEqual(rows["getppid"][5], ["python3", "x"])      # failed execve changes nothing
        self.assertEqual(rows["sysinfo"][5], ["df"])                # a thread of the df process
        self.assertEqual(rows["inotify_init"][5], ["python3"])

    def test_real_header(self):
        h = Path("/usr/include/x86_64-linux-gnu/asm/unistd_64.h")
        if not h.exists():
            self.skipTest("no unistd_64.h")
        n = sv.numbers(h.read_text())
        self.assertEqual((n["read"], n["write"]), (0, 1))


unittest.main() if __name__ == "__main__" else None
