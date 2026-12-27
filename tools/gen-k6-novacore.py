#!/usr/bin/env python3
"""Put NovaCore and its tests on a Nucleus image (K6-13).

Writes into <build/k6>:
  TREE.BIN     the committed files below novacore/, intent/ and tools/, one
               after another, as they are in the working tree
  FILES.TXT    the path of each on Nucleus (the same as here), `TREE.BIN`,
               offset and length (kernel/src/linuxfs.rs)
  RUNS<n>.TXT  for each of <lanes> images, which test files it runs

Every tests/test_*.py of NovaCore is in exactly one lane. SLOW only spreads the
long ones out; it does not choose what runs.

Usage: gen-k6-novacore.py <build/k6> <lanes>
"""

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
TREES = ("novacore", "intent", "tools")
SLOW = ("test_eval", "test_voice", "test_llm_extra", "test_intent", "test_documents", "test_llm_privacy",
        "test_mcp", "test_novaos", "test_teaching", "test_pccontrol")


def put_tree(out: Path, runner: Path, shown_runner: str, more: list[str]) -> list[Path]:
    """Write TREE.BIN and FILES.TXT: the committed files, a Python program
    `runner` under the path `shown_runner`, Python itself, and the rows `more`."""
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", *TREES], check=True, capture_output=True).stdout
    paths = [ROOT / name for name in names.decode("utf-8").split("\0") if name]
    paths = [p for p in paths if p.is_file()]
    rows, data = [], bytearray()
    for path, shown in [(p, str(p)) for p in paths] + [(runner, shown_runner)]:
        content = path.read_bytes()
        rows.append(f"{shown}\tTREE.BIN\t{len(data)}\t{len(content)}\n")
        data += content
    rows += [
        "/usr/bin/python3\tPYTHON.ELF\n",
        "/usr/lib/python313.zip\tPYLIB.ZIP\n",
        "/usr/lib/python3.13/lib-dynload/none\tTREE.BIN\t0\t0\n",
        *more,
    ]
    (out / "TREE.BIN").write_bytes(data)
    (out / "FILES.TXT").write_text(f"{ROOT}\n" + "".join(rows), encoding="utf-8", newline="\n")
    return paths


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    out, lanes = Path(sys.argv[1]), int(sys.argv[2])
    paths = put_tree(out, ROOT / "kernel/user/novacore-probe/run_tests.py", "/run_tests.py",
                     [f"{ROOT}/mathd/target/debug/mathd-cli\tMATHD.ELF\n"])
    tests = ROOT / "novacore/tests"
    modules = sorted(p.stem for p in paths if p.parent == tests and p.match("test_*.py"))
    modules.sort(key=lambda m: SLOW.index(m) if m in SLOW else len(SLOW))
    for lane in range(lanes):
        lines = [f"{m}\tPYTHON.ELF\t/usr/bin/python3\t/run_tests.py\t{tests}\t{m}\n" for m in modules[lane::lanes]]
        (out / f"RUNS{lane + 1}.TXT").write_text("".join(lines), encoding="utf-8", newline="\n")
    print(f"gen-k6-novacore: {len(paths)} files, {(out / 'TREE.BIN').stat().st_size} bytes, {len(modules)} test files in {lanes} lanes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
