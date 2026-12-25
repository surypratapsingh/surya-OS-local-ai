import subprocess, sys, shutil, pathlib
root = pathlib.Path("/home/claude/nseries/novacore")
plants = [
 ("src/novacore/capabilities.py", "        if not owner_confirmed and call_needs_confirmation(self.executor, capability, arguments):", "        if False and call_needs_confirmation(self.executor, capability, arguments):"),
 ("src/novacore/uiauto.py", "    return any(word in RISKY_WORDS for word in words) or \"don't\" in control.casefold()", "    return False"),
 ("src/novacore/uiauto.py", '"-EncodedCommand", ENCODED_SCRIPT]', '"-EncodedCommand", ENCODED_SCRIPT, control]'),
 ("src/novacore/assistant.py", "        if call_needs_confirmation(self.bridge, CATALOGUE[capability], dict(arguments or {})):", "        if CATALOGUE[capability].requires_confirmation:"),
 ("src/novacore/uiauto.py", '    return re.split(r"[\\\\/]", program)[-1]', '    return program'),
 ("src/novacore/uiauto.py", "        return match.group(1), match.group(2)\n    return words, \"\"", "        return match.group(1), match.group(2)\n    return words.lower(), \"\""),
 ("src/novacore/uiauto.py", '            return ("ui.read", {"app": name}) if "ui.read" in available else None', '            return ("ui.read", {"app": name})'),
 ("src/novacore/desktop.py", '"control": TextArg(1, 60)}', '"control": TextArg(0, 600)}'),
 ("src/novacore/desktop.py", "            if self._ui is not None and self.config.apps:", "            if self._ui is not None:"),
 ("src/novacore/uiauto.py", 'NOVA_UI_CONTROL=control, NOVA_UI_TEXT=text)', 'NOVA_UI_CONTROL=control, NOVA_UI_TEXT=text.strip("}"))'),
 ("src/novacore/config.py", '    "ui.click": "it presses buttons', '    "ui.clickx": "it presses buttons'),
]
for i,(f,old,new) in enumerate(plants,1):
    p=root/f; s=p.read_text(); assert old in s, (i, old)
    p.write_text(s.replace(old,new,1))
    r=subprocess.run([sys.executable,"-m","unittest","tests.test_uiauto"],cwd=root,env={"PYTHONPATH":"src:tests","PATH":"/usr/bin:/bin"},capture_output=True,text=True)
    p.write_text(s)
    caught = r.returncode!=0
    print(f"plant {i}: {'caught' if caught else 'MISSED'}  {f}: {new.strip()[:60]}")
