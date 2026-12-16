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


DUMP = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, UIAutomationClientsideProviders
$flags = [Reflection.BindingFlags]'Public, NonPublic, Static'
foreach ($t in [AppDomain]::CurrentDomain.GetAssemblies() | Where-Object { $_.GetName().Name -eq 'UIAutomationClientsideProviders' } | ForEach-Object { $_.GetTypes() }) {
  $table = $t.GetField('ClientSideProviderDescriptionTable', $flags)
  if ($table) {
    "provider table in $($t.FullName): $(@($table.GetValue($null)).Count) entries"
    try { [System.Windows.Automation.ClientSettings]::RegisterClientSideProviders($table.GetValue($null)); "registered" }
    catch { "register failed: $($_.Exception.Message)" }
  }
}
$AE = [System.Windows.Automation.AutomationElement]
foreach ($p in @(Get-Process | Where-Object { $_.ProcessName -ieq 'powershell' -or $_.ProcessName -ieq 'notepad' })) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, [int]$p.Id)
  foreach ($w in $AE::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)) {
    $c = $w.Current
    "WINDOW pid=$($p.Id) name='$($c.Name)' class='$($c.ClassName)' offscreen=$($c.IsOffscreen) rect=$($c.BoundingRectangle)"
    foreach ($e in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)) {
      $d = $e.Current
      "  $($d.ControlType.ProgrammaticName) name='$($d.Name)' class='$($d.ClassName)' enabled=$($d.IsEnabled) pw=$([int]$d.IsPassword)"
    }
  }
}
"""


def dump(powershell: str) -> None:
    """Diagnostics: what UI Automation shows for every powershell.exe window."""
    done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", DUMP],
                          capture_output=True, text=True, timeout=60)
    print("--- UI Automation tree\n" + done.stdout + done.stderr, flush=True)
    raw = uiauto.WindowsUI()._call("read", "powershell.exe")
    print("--- raw read answer\n" + repr(raw)[:3000], flush=True)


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
            pad = subprocess.Popen([shutil.which("notepad") or "notepad"])
            time.sleep(3)
            dump(powershell)
            pad.kill()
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
        print("SKIP apps.close: notepad.exe is not on this machine")
    else:
        platform = WindowsPlatform()
        before = platform.running(notepad)
        pad = subprocess.Popen([notepad])
        try:
            check("tasklist counts a started Notepad", wait_for(lambda: platform.running(notepad) == before + 1),
                  platform.running(notepad))
            closer = DesktopBridge(DesktopConfig(apps={"notepad": (notepad,)}, folders=(), confirm_all_actions=False,
                                                 pc_control=True), platform, memory=None)
            done = CapabilityBroker(work / "events2.jsonl", closer).request(
                "apps.close", {"app": "notepad"}, owner_confirmed=True)
            check("apps.close reports done", done.state == "done", done.message)
            check("Notepad really closed", wait_for(lambda: pad.poll() is not None, 15), pad.poll())
        finally:
            if pad.poll() is None:
                pad.kill()

    print(f"\n{len(failures)} failed" + (": " + "; ".join(failures) if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
