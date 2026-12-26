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

Windows only, through Microsoft Active Accessibility (the accessibility API
screen readers use): a fixed PowerShell script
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
import unicodedata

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
    owner's typed yes. Anything that is not plain text counts as risky, and so
    does any name with a character outside ASCII: the list is English, so a
    Hindi, Russian or accented word (or a curly apostrophe) is never matched."""
    if not isinstance(control, str) or not control.isascii():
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
    focus, risky (only a partial match, with a risky word the request did not
    say), failed."""

    problem: str | None
    name: str = ""
    kind: str = ""
    matches: tuple[str, ...] = ()
    detail: str = ""


# The script. Windows PowerShell 5.1 (powershell.exe, part of every Windows
# 10 and 11) with oleacc.dll through a small C# class it compiles. Inputs: NOVA_UI_OP (read,
# click, type), NOVA_UI_IMAGE (the program's file name, e.g. notepad.exe),
# NOVA_UI_CONTROL (a name, or empty), NOVA_UI_TEXT (type only). Output: one
# JSON object on stdout.
# https://learn.microsoft.com/dotnet/framework/ui-automation/ui-automation-overview
_SOURCE = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
function Send-Result($o) { [Console]::Out.Write((ConvertTo-Json -InputObject $o -Compress -Depth 5)); exit 0 }
# Microsoft Active Accessibility (oleacc.dll): unlike the managed UI Automation
# client, it sees classic Win32 and WinForms controls, and Windows bridges it
# to apps that implement UI Automation. https://learn.microsoft.com/windows/win32/winauto/microsoft-active-accessibility
$csharp = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Accessibility;

public static class NovaMsaa {
  const uint OBJID_WINDOW = 0x00000000;
  const uint OBJID_CLIENT = 0xFFFFFFFC;
  const int UNAVAILABLE = 0x1, FOCUSED = 0x4, INVISIBLE = 0x8000, OFFSCREEN = 0x10000, PROTECTED = 0x20000000;
  static Guid IID = new Guid("618736E0-3C3D-11CF-810C-00AA00389B71");

  [DllImport("oleacc.dll")] static extern int AccessibleObjectFromWindow(IntPtr hwnd, uint id, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out object acc);
  [DllImport("oleacc.dll")] static extern int AccessibleChildren(IAccessible parent, int start, int count, [Out] object[] children, out int obtained);
  [DllImport("oleacc.dll")] static extern int WindowFromAccessibleObject(IAccessible acc, out IntPtr hwnd);
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint flags);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] static extern bool AttachThreadInput(uint from, uint to, bool attach);
  [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] static extern IntPtr SetFocus(IntPtr h);
  [StructLayout(LayoutKind.Sequential)] struct RECT { public int l, t, r, b; }
  [StructLayout(LayoutKind.Sequential)] struct GUITHREADINFO {
    public int cbSize; public int flags; public IntPtr hwndActive, hwndFocus, hwndCapture, hwndMenuOwner, hwndMoveSize, hwndCaret; public RECT rcCaret;
  }
  [DllImport("user32.dll")] static extern bool GetGUIThreadInfo(uint tid, ref GUITHREADINFO info);

  public class Item { public IAccessible Acc; public int Child; public string Name; public string Kind; public bool Password; }

  public static List<IntPtr> Windows(int[] pids) {
    var wanted = new HashSet<uint>();
    foreach (var p in pids) wanted.Add((uint)p);
    var list = new List<IntPtr>();
    EnumWindows((h, l) => { uint pid; GetWindowThreadProcessId(h, out pid); if (wanted.Contains(pid) && IsWindowVisible(h)) list.Add(h); return true; }, IntPtr.Zero);
    return list;
  }

  public static string Title(IntPtr h) { var sb = new StringBuilder(512); GetWindowText(h, sb, 512); return sb.ToString(); }

  static string KindOf(int role) {
    switch (role) {
      case 0x2B: case 0x38: case 0x3E: return "button";
      case 0x2A: return "field";
      case 0x0F: return "document";
      case 0x0C: return "menu";
      case 0x2C: return "checkbox";
      case 0x2D: return "option";
      case 0x25: return "tab";
      case 0x22: case 0x24: return "item";
      case 0x1E: return "link";
      case 0x2E: return "list";
      default: return null;
    }
  }

  static int Int(object o) { return o is int ? (int)o : 0; }

  public static List<Item> Collect(List<IntPtr> windows, int max, out bool cut) {
    var items = new List<Item>(); var seen = new HashSet<string>(); cut = false; int visited = 0;
    foreach (var h in windows) {
      object o; var iid = IID;
      if (AccessibleObjectFromWindow(h, OBJID_WINDOW, ref iid, out o) != 0 || o == null) continue;
      Walk((IAccessible)o, 0, items, seen, max, ref visited, ref cut);
      if (cut) break;
    }
    return items;
  }

  static void Walk(IAccessible acc, int depth, List<Item> items, HashSet<string> seen, int max, ref int visited, ref bool cut) {
    if (depth > 30 || cut) return;
    int count;
    try { count = acc.accChildCount; } catch { return; }
    if (count <= 0) return;
    var kids = new object[Math.Min(count, 1000)];
    int got;
    try { if (AccessibleChildren(acc, 0, kids.Length, kids, out got) < 0) return; } catch { return; }
    for (int i = 0; i < got; i++) {
      if (++visited > 5000 || items.Count >= max) { cut = true; return; }
      var child = kids[i] as IAccessible;
      if (child != null) { Consider(child, 0, items, seen); Walk(child, depth + 1, items, seen, max, ref visited, ref cut); }
      else if (kids[i] is int) Consider(acc, (int)kids[i], items, seen);
    }
  }

  static void Consider(IAccessible acc, int id, List<Item> items, HashSet<string> seen) {
    try {
      string kind = KindOf(Int(acc.get_accRole(id)));
      if (kind == null) return;
      int state = Int(acc.get_accState(id));
      if ((state & (UNAVAILABLE | INVISIBLE | OFFSCREEN)) != 0) return;
      string name = acc.get_accName(id);
      if (name == null || name.Trim().Length == 0) return;
      IntPtr hwnd; WindowFromAccessibleObject(acc, out hwnd);
      if (!seen.Add(hwnd.ToInt64() + "/" + id + "/" + kind + "/" + name)) return;
      items.Add(new Item { Acc = acc, Child = id, Name = name.Trim(), Kind = kind, Password = (state & PROTECTED) != 0 });
    } catch { }
  }

  public static string Press(Item it) {
    try {
      string action = it.Acc.get_accDefaultAction(it.Child);
      if (string.IsNullOrEmpty(action)) return "not_pressable";
      it.Acc.accDoDefaultAction(it.Child);
      return "";
    } catch { return "not_pressable"; }
  }

  // Windows lets only the foreground app move the foreground; sharing its
  // input state for a moment (AttachThreadInput) is the documented way round.
  static void Raise(IntPtr top) {
    uint pid;
    uint theirs = GetWindowThreadProcessId(GetForegroundWindow(), out pid);
    uint mine = GetCurrentThreadId();
    bool attached = theirs != 0 && theirs != mine && AttachThreadInput(mine, theirs, true);
    BringWindowToTop(top);
    SetForegroundWindow(top);
    if (attached) AttachThreadInput(mine, theirs, false);
  }

  // Puts the keyboard focus on the item; "" when it is there and is not a
  // password box, else "focus|why" or "password".
  public static string Focus(Item it) {
    IntPtr hwnd;
    WindowFromAccessibleObject(it.Acc, out hwnd);
    IntPtr top = GetAncestor(hwnd, 2);
    string why = "";
    var info = new GUITHREADINFO();
    for (int attempt = 0; attempt < 3; attempt++) {
      Raise(top);
      try { it.Acc.accSelect(1, it.Child); } catch { }
      Thread.Sleep(200);
      info = new GUITHREADINFO(); info.cbSize = Marshal.SizeOf(info);
      if (GetGUIThreadInfo(0, ref info) && info.hwndFocus != hwnd && hwnd != top) {
        // A control with its own window: SetFocus works from the app's own
        // input state, which AttachThreadInput lends for a moment.
        uint pid;
        uint target = GetWindowThreadProcessId(hwnd, out pid);
        uint mine = GetCurrentThreadId();
        if (target != 0 && AttachThreadInput(mine, target, true)) { SetFocus(hwnd); AttachThreadInput(mine, target, false); }
        Thread.Sleep(200);
      }
      info = new GUITHREADINFO(); info.cbSize = Marshal.SizeOf(info);
      if (!GetGUIThreadInfo(0, ref info)) { why = "no foreground window"; continue; }
      if (GetAncestor(info.hwndActive, 2) != top && info.hwndActive != top) { why = "the app's window could not be brought to the front"; continue; }
      if (info.hwndFocus != hwnd) { why = "the cursor went to another control"; continue; }
      why = "";
      break;
    }
    if (why != "") return "focus|" + why;
    int state = Int(it.Acc.get_accState(it.Child));
    if ((state & PROTECTED) != 0) return "password";
    if ((state & FOCUSED) == 0) return "focus|the field does not report the focus";
    object focused; var iid = IID;
    if (AccessibleObjectFromWindow(info.hwndFocus, OBJID_CLIENT, ref iid, out focused) == 0 && focused != null) {
      if ((Int(((IAccessible)focused).get_accState(0)) & PROTECTED) != 0) return "password";
    }
    return "";
  }
}
'@
try {
  $accessibility = [Reflection.Assembly]::LoadWithPartialName('Accessibility')
  Add-Type -TypeDefinition $csharp -ReferencedAssemblies $accessibility.Location
  $op = [string]$env:NOVA_UI_OP
  $image = [string]$env:NOVA_UI_IMAGE
  $want = ([string]$env:NOVA_UI_CONTROL).Trim()
  $text = [string]$env:NOVA_UI_TEXT
  $stem = [IO.Path]::GetFileNameWithoutExtension($image)
  $ids = [int[]]@(Get-Process | Where-Object { $_.ProcessName -ieq $stem } | ForEach-Object { $_.Id })
  $windows = [NovaMsaa]::Windows($ids)
  if ($windows.Count -eq 0) { Send-Result @{ ok = $false; error = 'no_window' } }
  $cut = $false
  $found = @([NovaMsaa]::Collect($windows, 300, [ref]$cut))
  $titles = @($windows | ForEach-Object { [NovaMsaa]::Title($_) })
  if ($op -eq 'read') {
    Send-Result @{ ok = $true; windows = $titles; cut = $cut;
      controls = @($found | ForEach-Object { @{ name = $_.Name; kind = $_.Kind; password = $_.Password } }) }
  }
  if ($op -eq 'type') { $allowed = @('field', 'document', 'list') }
  else { $allowed = @('button', 'menu', 'checkbox', 'option', 'tab', 'item', 'link', 'list') }
  $pool = @($found | Where-Object { $allowed -contains $_.Kind })
  if ($want.Length -eq 0) { $hits = $pool }
  else {
    $hits = @($pool | Where-Object { $_.Name -ieq $want })
    if ($hits.Count -eq 0) { $hits = @($pool | Where-Object { $_.Name.IndexOf($want, [StringComparison]::OrdinalIgnoreCase) -ge 0 }) }
  }
  if ($hits.Count -eq 0) { Send-Result @{ ok = $false; error = 'not_found'; matches = @($pool | Select-Object -First 15 | ForEach-Object { $_.Name }) } }
  if ($hits.Count -gt 1) { Send-Result @{ ok = $false; error = 'ambiguous'; matches = @($hits | Select-Object -First 15 | ForEach-Object { $_.Name }) } }
  $m = $hits[0]
  if ($op -eq 'click') {
    # The owner was asked about the name in the request. When the match is only
    # partial, a risky word the request did not say ("account" -> "Delete
    # account", "save" -> "Don't save") was never asked about: do not press.
    $risky = '@RISKY_WORDS@'.Split(' ')
    $asked = @([regex]::Matches($want.ToLowerInvariant(), '[a-z0-9]+') | ForEach-Object { $_.Value })
    $unasked = @([regex]::Matches($m.Name.ToLowerInvariant(), '[a-z0-9]+') | ForEach-Object { $_.Value } |
      Where-Object { ($risky -contains $_) -and ($asked -notcontains $_) })
    $dont = "don['\u2019]t"
    if ($unasked.Count -gt 0 -or ($m.Name -imatch $dont -and $want -inotmatch $dont)) {
      Send-Result @{ ok = $false; error = 'risky'; name = $m.Name; kind = $m.Kind }
    }
    $problem = [NovaMsaa]::Press($m)
    if ($problem) { Send-Result @{ ok = $false; error = $problem; name = $m.Name; kind = $m.Kind } }
    Send-Result @{ ok = $true; name = $m.Name; kind = $m.Kind }
  }
  if ($op -eq 'type') {
    if ($m.Password) { Send-Result @{ ok = $false; error = 'password'; name = $m.Name; kind = $m.Kind } }
    # The keystrokes go to whatever has the keyboard focus, so it must be the
    # chosen field, and not a password box.
    $problem = [NovaMsaa]::Focus($m)
    if ($problem) {
      $parts = $problem.Split('|')
      Send-Result @{ ok = $false; error = $parts[0]; detail = ($parts[1..9] -join ' '); name = $m.Name; kind = $m.Kind }
    }
    Add-Type -AssemblyName System.Windows.Forms
    # SendKeys reads + ^ % ~ ( ) { } [ ] as commands; braces make each literal.
    [System.Windows.Forms.SendKeys]::SendWait([regex]::Replace($text, '[+^%~(){}\[\]]', '{$0}'))
    Send-Result @{ ok = $true; name = $m.Name; kind = $m.Kind }
  }
  Send-Result @{ ok = $false; error = 'failed'; detail = 'unknown operation' }
} catch {
  Send-Result @{ ok = $false; error = 'failed'; detail = [string]$_.Exception.Message }
}
"""


def _compact_script(source: str) -> str:
    """The script without indentation, blank lines and whole-line comments: a
    Windows command line holds at most 32,767 characters, and base64 of UTF-16
    takes almost three for each one here."""
    lines = (line.strip() for line in source.splitlines())
    return "\n".join(line for line in lines if line and not line.startswith(("#", "//"))) + "\n"


SCRIPT = _compact_script(_SOURCE.replace("@RISKY_WORDS@", " ".join(sorted(RISKY_WORDS))))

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
                controls.append(UIControl(_plain(item["name"]), str(item.get("kind", "")), bool(item.get("password"))))
        windows = tuple(str(title) for title in _items(answer.get("windows")))
        return UIRead(windows, tuple(controls), bool(answer.get("cut")))

    def click(self, image: str, control: str) -> UIOutcome:
        return _outcome(self._call("click", image, control))

    def type_text(self, image: str, control: str, text: str) -> UIOutcome:
        return _outcome(self._call("type", image, control, text))


def _plain(name: str) -> str:
    """A name as one line: menus write "Close<TAB>Alt+F4"."""
    return " ".join("".join(" " if unicodedata.category(c)[0] == "C" else c for c in name).split())[:120]


def _items(value: object) -> list[object]:
    # ConvertTo-Json writes a one-element array as the element itself.
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _outcome(answer: dict[str, object]) -> UIOutcome:
    matches = tuple(_plain(str(name)) for name in _items(answer.get("matches")))
    if answer.get("ok"):
        return UIOutcome(None, str(answer.get("name", "")), str(answer.get("kind", "")))
    problem = str(answer.get("error") or "failed")
    if problem not in {"no_window", "not_found", "ambiguous", "not_pressable", "password", "focus", "risky"}:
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
