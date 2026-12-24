"""N7b on a real Windows desktop: drive a real window through NOVA's broker.

Run by .github/workflows/pc-control-windows.yml (windows-latest), or by hand
on Windows:  cd novacore && set PYTHONPATH=src && python tests\\windows_ui_check.py

The window is a small WinForms form this script writes and starts. Its buttons
and its timer write files, and those files, not NOVA's own report, are the
oracle: a click happened only if the button's file exists, and the typed text
is what the form itself read out of its text box.

It also runs the N7 Windows pieces that had never been run: system.info
(read_windows_info) and apps.close on Notepad (tasklist and taskkill).

Prints one PASS or FAIL line per check and exits 1 if any check failed.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from novacore.capabilities import CapabilityBroker
from novacore.config import DesktopConfig
from novacore.desktop import DesktopBridge, WindowsPlatform
from novacore import pccontrol, uiauto

FORM = r"""
Add-Type -AssemblyName System.Windows.Forms
$out = $args[0]
$f = New-Object System.Windows.Forms.Form
$f.Text = 'NOVA test form'; $f.Width = 420; $f.Height = 220; $f.TopMost = $true
$hi = New-Object System.Windows.Forms.Button
$hi.Text = 'Say hi'; $hi.Left = 10; $hi.Top = 10; $hi.Width = 120
$hi.Add_Click({ [IO.File]::WriteAllText((Join-Path $out 'clicked.txt'), 'hi') })
$del = New-Object System.Windows.Forms.Button
$del.Text = 'Delete all'; $del.Left = 150; $del.Top = 10; $del.Width = 120
$del.Add_Click({ [IO.File]::WriteAllText((Join-Path $out 'deleted.txt'), 'gone') })
$name = New-Object System.Windows.Forms.TextBox
$name.AccessibleName = 'Your name'; $name.Left = 10; $name.Top = 60; $name.Width = 380
$pin = New-Object System.Windows.Forms.TextBox
$pin.AccessibleName = 'PIN'; $pin.UseSystemPasswordChar = $true; $pin.Left = 10; $pin.Top = 100; $pin.Width = 120
$t = New-Object System.Windows.Forms.Timer
$t.Interval = 200
$t.Add_Tick({
  [IO.File]::WriteAllText((Join-Path $out 'name.txt'), $name.Text)
  [IO.File]::WriteAllText((Join-Path $out 'pin.txt'), $pin.Text)
})
$t.Start()
$f.Controls.AddRange(@($hi, $del, $name, $pin))
[void]$f.ShowDialog()
"""

TYPED = "Surya (Hulk) +1 {x} 50% ~ok^ [done]"
failures: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if detail != "" else ""), flush=True)
    if not ok:
        failures.append(label)


def wait_for(test, seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.2)
    return bool(test())


def text_of(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return None


def dump() -> None:
    """Diagnostics: NOVA's raw answer for every powershell.exe window."""
    print("--- raw read answer\n" + repr(uiauto.WindowsUI()._call("read", "powershell.exe"))[:3000], flush=True)


def notepad_text() -> str | None:
    """Notepad's text, read with WM_GETTEXT, independently of NOVA."""
    import ctypes

    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = user32.FindWindowExW.restype = ctypes.c_void_p
    user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
    top = user32.FindWindowW("Notepad", None)
    edit = user32.FindWindowExW(top, None, "Edit", None) if top else None
    if not edit:
        return None
    buffer = ctypes.create_unicode_buffer(4096)
    user32.SendMessageW(edit, 0x000D, 4096, ctypes.cast(buffer, ctypes.c_void_p))  # WM_GETTEXT
    return buffer.value


def main() -> int:
    if sys.platform != "win32":
        print("This check runs on Windows only.")
        return 2
    powershell = shutil.which("powershell")
    assert powershell, "powershell.exe not found"
    work = Path(tempfile.mkdtemp(prefix="nova-ui-"))
    form = work / "form.ps1"
    form.write_text(FORM, encoding="utf-8")
    config = DesktopConfig(apps={"form": (powershell,)}, folders=(), confirm_all_actions=False, pc_control=True)
    bridge = DesktopBridge(config, WindowsPlatform(), memory=None)
    broker = CapabilityBroker(work / "events.jsonl", bridge)
    check("ui.* offered on Windows with pc_control", {"ui.read", "ui.click", "ui.type"} <= bridge.available(),
          sorted(bridge.available()))

    child = subprocess.Popen([powershell, "-NoProfile", "-STA", "-File", str(form), str(work)])
    try:
        seen = {}

        def form_is_up() -> bool:
            result = broker.request("ui.read", {"app": "form"})
            seen["result"] = result
            return result.state == "done" and "Say hi" in result.message

        up = wait_for(form_is_up, 40)
        check("ui.read sees the form", up, seen.get("result"))
        if not up:
            dump()
        message = seen["result"].message
        print(message)
        for name in ("Say hi (button)", "Delete all (button)", "Your name (field)",
                     "PIN (field, password: NOVA will not type here)"):
            check(f"ui.read lists {name}", f"- {name}" in message)

        done = broker.request("ui.click", {"app": "form", "control": "Say hi"})
        check("ui.click Say hi reports done", done.state == "done", done.message)
        check("the form's Say hi button really ran", wait_for(lambda: (work / "clicked.txt").exists()))

        refused = broker.request("ui.click", {"app": "form", "control": "Delete all"})
        check("ui.click Delete all waits for a yes", refused.state == "confirmation_required", refused.message)
        time.sleep(1.0)
        check("Delete all did not run without the yes", not (work / "deleted.txt").exists())
        # "all" is part of "Delete all" only, and does not sound risky by itself.
        partial = broker.request("ui.click", {"app": "form", "control": "all"})
        check("ui.click all does not press Delete all", partial.state == "failed" and "did not press" in partial.message,
              partial.message)
        time.sleep(1.0)
        check("Delete all did not run from a partial name", not (work / "deleted.txt").exists())
        done = broker.request("ui.click", {"app": "form", "control": "hi"})
        check("a harmless partial name still works", done.state == "done", done.message)
        done = broker.request("ui.click", {"app": "form", "control": "Delete all"}, owner_confirmed=True)
        check("ui.click Delete all runs after the yes", done.state == "done", done.message)
        check("the form's Delete all button really ran", wait_for(lambda: (work / "deleted.txt").exists()))

        done = broker.request("ui.type", {"app": "form", "control": "Your name", "text": TYPED})
        check("ui.type into Your name reports done", done.state == "done", done.message)
        check("the text box holds exactly the typed text",
              wait_for(lambda: text_of(work / "name.txt") == TYPED), text_of(work / "name.txt"))

        refused = broker.request("ui.type", {"app": "form", "control": "PIN", "text": "1234"})
        check("ui.type into the PIN box is refused", refused.state == "failed" and "password" in refused.message,
              refused.message)
        time.sleep(0.6)
        check("nothing was typed into the PIN box", text_of(work / "pin.txt") == "", text_of(work / "pin.txt"))

        missing = broker.request("ui.click", {"app": "form", "control": "Launch rockets"})
        check("a missing control is a failure", missing.state == "failed" and "found nothing" in missing.message,
              missing.message)
    finally:
        child.kill()
        child.wait(10)

    gone = broker.request("ui.read", {"app": "form"})
    # Other powershell.exe processes have no window, so none is left to read.
    check("ui.read after the form closed says no window", gone.state == "failed" and "no open window" in gone.message,
          gone.message)

    # N7 pieces that had never run on Windows.
    info = pccontrol.read_windows_info()
    check("system.info reads memory and disk", (info.memory_total or 0) > 0 and (info.disk_total or 0) > 0, info)
    print(pccontrol.format_info(info))

    notepad = shutil.which("notepad")
    if notepad is None:
        print("SKIP Notepad checks: notepad.exe is not on this machine")
    else:
        platform = WindowsPlatform()
        pad_bridge = DesktopBridge(
            DesktopConfig(apps={"notepad": (notepad,)}, folders=(), confirm_all_actions=False, pc_control=True),
            platform, memory=None,
        )
        pad_broker = CapabilityBroker(work / "events2.jsonl", pad_bridge)
        before = platform.running(notepad)

        # 1. An empty Notepad closes when asked.
        pad = subprocess.Popen([notepad])
        try:
            check("tasklist counts a started Notepad", wait_for(lambda: platform.running(notepad) == before + 1),
                  platform.running(notepad))
            done = pad_broker.request("apps.close", {"app": "notepad"}, owner_confirmed=True)
            check("apps.close reports done", done.state == "done", done.message)
            check("the empty Notepad really closed", wait_for(lambda: pad.poll() is not None, 15), pad.poll())
        finally:
            if pad.poll() is None:
                pad.kill()

        # 2. Typing into Notepad, read back with WM_GETTEXT.
        pad = subprocess.Popen([notepad])
        try:
            wait_for(lambda: pad_broker.request("ui.read", {"app": "notepad"}).state == "done", 20)
            words = "Hello from NOVA (typed, not pasted) 100% {ok}"
            done = pad_broker.request("ui.type", {"app": "notepad", "control": "", "text": words})
            check("ui.type into Notepad reports done", done.state == "done", done.message)
            check("Notepad holds exactly the typed text", wait_for(lambda: notepad_text() == words), notepad_text())

            # 3. With unsaved text, apps.close only asks: Notepad stays open and
            #    asks to save, as its own X button would (no forced kill).
            done = pad_broker.request("apps.close", {"app": "notepad"}, owner_confirmed=True)
            check("apps.close on unsaved Notepad reports done", done.state == "done", done.message)
            time.sleep(3)
            check("Notepad with unsaved text was not forced shut", pad.poll() is None, pad.poll())
        finally:
            if pad.poll() is None:
                pad.kill()

    print(f"\n{len(failures)} failed" + (": " + "; ".join(failures) if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
