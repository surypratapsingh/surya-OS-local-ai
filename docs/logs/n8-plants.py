"""N8 plants: each mutation must make tests.test_novaos fail."""
import subprocess, sys, pathlib
ROOT = pathlib.Path(sys.argv[1])
NC = ROOT / "novacore"
PLANTS = [
 ("src/novacore/novaos.py", 'if any(not (0x20 <= ord(ch) <= 0x7E) for ch in line):', 'if False:', "control keys let through"),
 ("src/novacore/novaos.py", 'if not CALC_CHARS.fullmatch(expression):\n            raise', 'if False:\n            raise', "calc text not checked"),
 ("src/novacore/capabilities.py", '"nova_os.note_delete", Risk.LOW, True, True', '"nova_os.note_delete", Risk.LOW, False, True', "note delete without yes"),
 ("src/novacore/novaos.py", 'if TIMER_DONE.match(line):\n            events.append(line)\n            continue', 'if False:\n            continue', "timer event lost"),
 ("src/novacore/novaos.py", '"-nic", "none",\n', '', "network not off"),
 ("src/novacore/novaos.py", 'r"(?:open|show|go to)\\s+(?:the\\s+|my\\s+)?(home|notes|settings)(?:\\s+(?:screen|app))?" + _IN_NOVA', 'r"(?:open|show|go to)\\s+(?:the\\s+|my\\s+)?(home|notes|settings)(?:\\s+(?:screen|app))?" + _IN_NOVA + "?"', "open the notes hijacked"),
 ("src/novacore/novaos.py", 'return next((line for line in reply.lines if ERROR_LINE.match(line)), None)', 'return None', "errors read as success"),
 ("src/novacore/desktop.py", 'names |= set(NOVA_OS_ACTIONS)', 'pass', "actions never available"),
]
base = subprocess.run([sys.executable, "-m", "unittest", "tests.test_novaos"], cwd=NC, env={"PYTHONPATH": "src:tests", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=600)
print("baseline:", base.stderr.strip().splitlines()[-1])
assert base.returncode == 0, base.stderr[-2000:]
caught = 0
for rel, old, new, why in PLANTS:
    path = NC / rel
    text = path.read_text()
    assert text.count(old) == 1, (rel, why)
    path.write_text(text.replace(old, new))
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_novaos"], cwd=NC, env={"PYTHONPATH": "src:tests", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=600)
        ok = r.returncode != 0
    finally:
        path.write_text(text)
    caught += ok
    print(("CAUGHT " if ok else "MISSED ") + why)
print(f"{caught} of {len(PLANTS)} caught")
