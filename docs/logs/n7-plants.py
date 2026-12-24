import subprocess, sys, pathlib
# Run from the repository: python3 docs/logs/n7-plants.py
root = pathlib.Path(__file__).resolve().parents[2] / "novacore"
P = "src/novacore/pccontrol.py"; C = "src/novacore/capabilities.py"; D = "src/novacore/desktop.py"
A = "src/novacore/assistant.py"; G = "src/novacore/config.py"
plants = [
 ("temp.clean no longer needs a yes", C, '"temp.clean", Risk.HIGH, True, True', '"temp.clean", Risk.HIGH, False, True'),
 ("apps.close no longer needs a yes", C, '"apps.close", Risk.HIGH, True, True', '"apps.close", Risk.HIGH, False, True'),
 ("scan counts links and pipes", P, "            if not stat.S_ISREG(info.st_mode):\n                continue\n            if owner", "            if owner"),
 ("scan ignores the file owner", P, "            if owner is not None and info.st_uid != owner:\n                continue\n            if moment", "            if moment"),
 ("clean does not check again before deleting", P, "            if (\n                not stat.S_ISREG", "            if False and (\n                not stat.S_ISREG"),
 ("clean re-check removed (regular file)", P, "                not stat.S_ISREG(info.st_mode)\n                or", "                False\n                or"),
 ("closing ignores the process owner", P, "            if os.stat(folder).st_uid != owner:\n                continue", "            pass"),
 ("closing kills with SIGKILL", P, "kill(pid, signal.SIGTERM)", "kill(pid, signal.SIGKILL)"),
 ("closing matches a name inside the program's name", P, "name == wanted_name", "bool(name) and name in wanted_name"),
 ("quick command ignores availability", P, 'if match and "volume.set" in available:', "if match:"),
 ("quick command allows over 100", P, 'return ("volume.set", {"level": level}) if level <= 100 else None', 'return ("volume.set", {"level": level})'),
 ("site wins over an app of the same name", P, "if name in sites and name not in apps:", "if name in sites:"),
 ("quick command skips the yes", A, "return self._propose_or_run(text, quick[0], quick[1], learned=False) + note", "return format_result(self.broker.request(quick[0], dict(quick[1]), owner_confirmed=True)) + note"),
 ("pc_control gate removed", D, "        if self.config.pc_control:\n            if self._info_reader", "        if True:\n            if self._info_reader"),
 ("http sites allowed", G, 'https://[A-Za-z0-9.-]+', 'https?://[A-Za-z0-9.-]+'),
 ("pactl gets a step, not a level", D, 'f"{int(level)}%"', 'f"+{int(level)}%"'),
 ("whole drive allowed as temp folder", D, "if self._temp_root.parent != self._temp_root:", "if True:"),
 ("MCP may delete files", G, '    "temp.clean": "it deletes files and needs your typed yes, which MCP cannot carry",\n', ""),
]
ok = True
for name, rel, old, new in plants:
    path = root / rel
    original = path.read_text()
    assert original.count(old) == 1, (name, original.count(old))
    path.write_text(original.replace(old, new))
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_pccontrol"], cwd=root,
                           env={"PYTHONPATH": "src:tests", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=120)
    finally:
        path.write_text(original)
    last = [l for l in r.stderr.splitlines() if l.startswith(("OK", "FAILED"))]
    caught = r.returncode != 0
    ok &= caught
    print(f"{'CAUGHT' if caught else 'MISSED'}  {name}: {last[-1] if last else r.stderr[-200:]}")
print("ALL PLANTS CAUGHT" if ok else "SOME PLANTS MISSED")
