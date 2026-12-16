"""Work order N7b: clicking and typing inside the owner's apps.

Three capabilities, offered only with `[desktop] pc_control = true`, and only
for applications the owner listed by name under `[desktop.apps]`:

- `ui.read` lists the buttons, fields and menu items NOVA can see in the
  app's open windows.
- `ui.click` presses one of them by its visible name. A click on anything
  whose name sounds like it deletes, sends, pays, confirms or signs out waits
  for the owner's typed yes (`risky_click`), even when the owner turned
  `confirm_all_actions` off.
- `ui.type` types text into a field at its cursor, as keystrokes. It never
  presses Enter or Tab (the argument rules refuse control characters), never
  replaces what the field already holds, and refuses password boxes.

Windows only, through Microsoft UI Automation: a fixed PowerShell script
(below) runs with a fixed argv; what the owner asked for reaches it only as
environment variables, never as part of the script, so no app or control name
and no typed text can be read as PowerShell. On other systems the three
capabilities are not offered.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

MAX_CONTROLS = 300  # the script stops collecting here
MAX_SHOWN = 40  # how many ui.read lists for the owner
TIMEOUT_SECONDS = 20

# Words in a control's name that make a click wait for the owner's typed yes.
# Matched as whole words, case-folded. A list that errs on the side of asking:
# "OK" and "Yes" are here because in a dialog they confirm whatever it asked.
RISKY_WORDS = frozenset(
    """
    delete del remove erase wipe clear discard trash destroy drop purge
    send submit post publish share forward reply upload
    pay buy purchase order checkout subscribe donate transfer withdraw
    confirm ok yes accept agree allow approve continue proceed apply
    install uninstall update upgrade format reset restore overwrite replace
    sign log logout signout save close exit quit
    """.split()
)
_WORD = re.compile(r"[a-z0-9]+")


def risky_click(control: object) -> bool:
    """True when a click on a control with this name should wait for the
    owner's typed yes. Anything that is not plain text counts as risky."""
    if not isinstance(control, str):
        return True
    words = _WORD.findall(control.casefold())
    # "Don't save" is a discard; "sign out", "log off" are covered by sign/log.
    return any(word in RISKY_WORDS for word in words) or "don't" in control.casefold()


class UIError(Exception):
    """The UI back-end could not run or could not answer."""


@dataclass(frozen=True)
class UIControl:
    name: str
    kind: str  # button, field, document, menu, checkbox, option, tab, item, link, list
    password: bool = False


@dataclass(frozen=True)
class UIRead:
    windows: tuple[str, ...]
    controls: tuple[UIControl, ...]
    cut_short: bool = False


@dataclass(frozen=True)
class UIOutcome:
    """What a click or a typing attempt did. `problem` is None on success,
    else one of: no_window, not_found, ambiguous, not_pressable, password,
    focus, failed."""

    problem: str | None
    name: str = ""
    kind: str = ""
    matches: tuple[str, ...] = ()
    detail: str = ""


# The script. Windows PowerShell 5.1 (powershell.exe, part of every Windows
# 10 and 11) with the .NET UI Automation client. Inputs: NOVA_UI_OP (read,
# click, type), NOVA_UI_IMAGE (the program's file name, e.g. notepad.exe),
# NOVA_UI_CONTROL (a name, or empty), NOVA_UI_TEXT (type only). Output: one
# JSON object on stdout.
# https://learn.microsoft.com/dotnet/framework/ui-automation/ui-automation-overview
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
function Send-Result($o) { [Console]::Out.Write((ConvertTo-Json -InputObject $o -Compress -Depth 5)); exit 0 }
try {
  Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, UIAutomationClientsideProviders
  # Without the client-side providers, classic Win32 and WinForms controls
  # (Notepad's, most older apps') show up only as nameless "Pane"s.
  try {
    $flags = [Reflection.BindingFlags]'Public, NonPublic, Static'
    foreach ($t in [AppDomain]::CurrentDomain.GetAssemblies() | Where-Object { $_.GetName().Name -eq 'UIAutomationClientsideProviders' } | ForEach-Object { $_.GetTypes() }) {
      $table = $t.GetField('ClientSideProviderDescriptionTable', $flags)
      if ($table) { [System.Windows.Automation.ClientSettings]::RegisterClientSideProviders($table.GetValue($null)) }
    }
  } catch { }
  $AE = [System.Windows.Automation.AutomationElement]
  $op = [string]$env:NOVA_UI_OP
  $image = [string]$env:NOVA_UI_IMAGE
  $want = ([string]$env:NOVA_UI_CONTROL).Trim()
  $text = [string]$env:NOVA_UI_TEXT
  $stem = [IO.Path]::GetFileNameWithoutExtension($image)
  $procs = @(Get-Process | Where-Object { $_.ProcessName -ieq $stem })
  $windows = New-Object System.Collections.ArrayList
  foreach ($p in $procs) {
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, [int]$p.Id)
    foreach ($w in $AE::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)) { [void]$windows.Add($w) }
  }
  if ($windows.Count -eq 0) { Send-Result @{ ok = $false; error = 'no_window' } }
  $kinds = @{
    'ControlType.Button' = 'button'; 'ControlType.SplitButton' = 'button'; 'ControlType.Edit' = 'field';
    'ControlType.Document' = 'document'; 'ControlType.MenuItem' = 'menu'; 'ControlType.CheckBox' = 'checkbox';
    'ControlType.RadioButton' = 'option'; 'ControlType.TabItem' = 'tab'; 'ControlType.ListItem' = 'item';
    'ControlType.TreeItem' = 'item'; 'ControlType.Hyperlink' = 'link'; 'ControlType.ComboBox' = 'list'
  }
  $found = New-Object System.Collections.ArrayList
  $cut = $false
  foreach ($w in $windows) {
    foreach ($e in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)) {
      if ($found.Count -ge 300) { $cut = $true; break }
      $c = $e.Current
      $kind = $kinds[$c.ControlType.ProgrammaticName]
      if (-not $kind -or -not $c.IsEnabled -or $c.IsOffscreen) { continue }
      $name = ([string]$c.Name).Trim()
      if ($name.Length -eq 0) { continue }
      [void]$found.Add(@{ e = $e; name = $name; kind = $kind; password = [bool]$c.IsPassword })
    }
  }
  $titles = @($windows | ForEach-Object { [string]$_.Current.Name })
  if ($op -eq 'read') {
    Send-Result @{ ok = $true; windows = $titles; cut = $cut;
      controls = @($found | ForEach-Object { @{ name = $_.name; kind = $_.kind; password = $_.password } }) }
  }
  if ($op -eq 'type') { $allowed = @('field', 'document', 'list') }
  else { $allowed = @('button', 'menu', 'checkbox', 'option', 'tab', 'item', 'link', 'list') }
  $pool = @($found | Where-Object { $allowed -contains $_.kind })
  if ($want.Length -eq 0) { $hits = $pool }
  else {
    $hits = @($pool | Where-Object { $_.name -ieq $want })
    if ($hits.Count -eq 0) { $hits = @($pool | Where-Object { $_.name.IndexOf($want, [StringComparison]::OrdinalIgnoreCase) -ge 0 }) }
  }
  if ($hits.Count -eq 0) { Send-Result @{ ok = $false; error = 'not_found'; matches = @($pool | Select-Object -First 15 | ForEach-Object { $_.name }) } }
  if ($hits.Count -gt 1) { Send-Result @{ ok = $false; error = 'ambiguous'; matches = @($hits | Select-Object -First 15 | ForEach-Object { $_.name }) } }
  $m = $hits[0]
  $e = $m.e
  if ($op -eq 'click') {
    $pat = $null
    if ($e.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) { $pat.Invoke() }
    elseif ($e.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pat)) { $pat.Toggle() }
    elseif ($e.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pat)) { $pat.Select() }
    elseif ($e.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pat)) { $pat.Expand() }
    else { Send-Result @{ ok = $false; error = 'not_pressable'; name = $m.name; kind = $m.kind } }
    Send-Result @{ ok = $true; name = $m.name; kind = $m.kind }
  }
  if ($op -eq 'type') {
    if ($m.password) { Send-Result @{ ok = $false; error = 'password'; name = $m.name; kind = $m.kind } }
    $e.SetFocus()
    Start-Sleep -Milliseconds 200
    # The keystrokes go to whatever has the keyboard focus, so it must be the
    # chosen field or something inside it, and not a password box.
    $focus = $AE::FocusedElement
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $x = $focus; $inside = $false
    for ($i = 0; $x -ne $null -and $i -lt 50; $i++) {
      if ([System.Windows.Automation.Automation]::Compare($x, $e)) { $inside = $true; break }
      $x = $walker.GetParent($x)
    }
    if (-not $inside) { Send-Result @{ ok = $false; error = 'focus'; name = $m.name; kind = $m.kind } }
    if ($focus.Current.IsPassword) { Send-Result @{ ok = $false; error = 'password'; name = $m.name; kind = $m.kind } }
    Add-Type -AssemblyName System.Windows.Forms
    # SendKeys reads + ^ % ~ ( ) { } [ ] as commands; braces make each literal.
    [System.Windows.Forms.SendKeys]::SendWait([regex]::Replace($text, '[+^%~(){}\[\]]', '{$0}'))
    Send-Result @{ ok = $true; name = $m.name; kind = $m.kind }
  }
  Send-Result @{ ok = $false; error = 'failed'; detail = 'unknown operation' }
} catch {
  Send-Result @{ ok = $false; error = 'failed'; detail = [string]$_.Exception.Message }
}
"""

ENCODED_SCRIPT = base64.b64encode(SCRIPT.encode("utf-16-le")).decode("ascii")


class WindowsUI:
    """Runs SCRIPT through powershell.exe with a fixed argv.

    Verified only by the Windows job in .github/workflows/pc-control-windows.yml,
    which drives a real window; the Linux tests check the argv and the parsing.
    """

    def __init__(
        self,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        which: Callable[[str], str | None] = shutil.which,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._run = run
        self._which = which
        self._environ = environ

    def argv(self) -> list[str]:
        exe = self._which("powershell")
        if not exe:
            raise UIError("Windows PowerShell (powershell.exe) was not found")
        return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", ENCODED_SCRIPT]

    def _call(self, op: str, image: str, control: str = "", text: str = "") -> dict[str, object]:
        env = dict(os.environ if self._environ is None else self._environ)
        env.update(NOVA_UI_OP=op, NOVA_UI_IMAGE=image, NOVA_UI_CONTROL=control, NOVA_UI_TEXT=text)
        try:
            done = self._run(
                self.argv(), env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired as error:
            raise UIError(f"the app did not answer within {TIMEOUT_SECONDS} seconds") from error
        except OSError as error:
            raise UIError(f"could not run PowerShell: {error.strerror or error}") from error
        out = done.stdout.decode("utf-8-sig", "replace").strip()
        try:
            answer = json.loads(out)
        except ValueError:
            detail = (done.stderr.decode("utf-8", "replace").strip() or out)[:200]
            raise UIError("PowerShell gave no answer" + (f": {detail}" if detail else "")) from None
        if not isinstance(answer, dict):
            raise UIError("PowerShell gave an answer NOVA cannot read")
        return answer

    def read(self, image: str) -> UIRead | None:
        """The app's controls, or None when it has no open window."""
        answer = self._call("read", image)
        if not answer.get("ok"):
            if answer.get("error") == "no_window":
                return None
            raise UIError(str(answer.get("detail") or answer.get("error") or "unknown error"))
        controls = []
        for item in _items(answer.get("controls")):
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                controls.append(UIControl(item["name"], str(item.get("kind", "")), bool(item.get("password"))))
        windows = tuple(str(title) for title in _items(answer.get("windows")))
        return UIRead(windows, tuple(controls), bool(answer.get("cut")))

    def click(self, image: str, control: str) -> UIOutcome:
        return _outcome(self._call("click", image, control))

    def type_text(self, image: str, control: str, text: str) -> UIOutcome:
        return _outcome(self._call("type", image, control, text))


def _items(value: object) -> list[object]:
    # ConvertTo-Json writes a one-element array as the element itself.
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _outcome(answer: dict[str, object]) -> UIOutcome:
    matches = tuple(str(name) for name in _items(answer.get("matches")))
    if answer.get("ok"):
        return UIOutcome(None, str(answer.get("name", "")), str(answer.get("kind", "")))
    problem = str(answer.get("error") or "failed")
    if problem not in {"no_window", "not_found", "ambiguous", "not_pressable", "password", "focus"}:
        problem = "failed"
    return UIOutcome(
        problem, str(answer.get("name", "")), str(answer.get("kind", "")), matches, str(answer.get("detail", ""))[:200]
    )


def image_name(program: str) -> str:
    """The program's file name, whichever slash the owner's path uses
    ("C:\\Windows\\notepad.exe" -> "notepad.exe")."""
    return re.split(r"[\\/]", program)[-1]


def host_ui() -> WindowsUI | None:
    """The UI back-end for this computer, or None (then ui.* is not offered)."""
    return WindowsUI() if sys.platform == "win32" else None


# --- the owner's sentences ------------------------------------------------------
# Matched without changing case: the text to type is typed as the owner wrote it.

_I = re.IGNORECASE
_LEAD = re.compile(r"^(?:(?:hey|ok|okay)\s+)?(?:nova[\s,]+)?(?:please\s+|can you\s+|could you\s+)?", _I)
_TAIL = re.compile(r"(?:\s+(?:please|for me|now))*(?:\s+nova)?$", _I)
_CLICK = re.compile(r"(?:click|press|tap|hit)(?:\s+on)?\s+(?:the\s+)?(.+?)(?:\s+(?:button|tab|menu|option|link|box))?", _I)
_TYPE = re.compile(r"(?:type|write|enter)\s+(.+?)", _I)
_READ = re.compile(
    r"(?:read|scan|look at|what can i (?:click|press) in|what(?:'s| is) on|show (?:me )?the buttons in|"
    r"list the buttons in)\s+(?:the\s+)?(.+?)(?:'s)?(?:\s+(?:app|window|screen))?",
    _I,
)
_QUOTED = re.compile(r"\"(.+)\"(?:\s+(?:in|into)\s+(?:the\s+)?(.+?)\s+(?:box|field))?", _I)
_FIELD = re.compile(r"(.+?)\s+(?:in|into)\s+(?:the\s+)?(.+?)\s+(?:box|field)", _I)


def ui_command(text: str, available: frozenset[str], apps: Mapping[str, object]) -> tuple[str, dict[str, object]] | None:
    """The ui.* action a sentence names in a listed app, or None."""
    line = re.sub(r"\s+", " ", text.strip())
    line = re.sub(r"[.!?]+$", "", line).strip()
    line = _TAIL.sub("", _LEAD.sub("", line, count=1), count=1).strip()
    if not line:
        return None
    match = _READ.fullmatch(line)
    if match:
        name = re.sub(r"[ -]+", "-", match.group(1).strip().casefold())
        if name in apps:
            return ("ui.read", {"app": name}) if "ui.read" in available else None
    app, rest = _split_app(line, apps)
    if app is None:
        return None
    match = _TYPE.fullmatch(rest)
    if match:
        if "ui.type" not in available:
            return None
        words, control = _text_and_field(match.group(1))
        if words and len(words) <= 500 and len(control) <= 60:
            return "ui.type", {"app": app, "control": control, "text": words}
        return None
    match = _CLICK.fullmatch(rest)
    if match and "ui.click" in available:
        control = match.group(1).strip().strip("\"'").strip()
        if control and len(control) <= 60:
            return "ui.click", {"app": app, "control": control}
    return None


def _split_app(line: str, apps: Mapping[str, object]) -> tuple[str | None, str]:
    """('notepad', 'click Save') from 'click Save in Notepad'."""
    folded = line.casefold()
    for app in sorted(apps, key=len, reverse=True):
        spoken = app.replace("-", " ").casefold()
        for joint in (" in ", " into ", " on "):
            for tail in (spoken, f"the {spoken}", f"{spoken} app", f"the {spoken} app"):
                ending = joint + tail
                if folded.endswith(ending) and len(folded) == len(line):
                    return app, line[: -len(ending)].strip()
    return None, line


def _text_and_field(words: str) -> tuple[str, str]:
    """'Hello into the name box' -> ('Hello', 'name'); 'Hello' -> ('Hello', '')."""
    quoted = _QUOTED.fullmatch(words)
    if quoted:
        return quoted.group(1), (quoted.group(2) or "")
    match = _FIELD.fullmatch(words)
    if match:
        return match.group(1), match.group(2)
    return words, ""
