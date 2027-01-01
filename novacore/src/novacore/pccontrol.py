"""Work order N7: PC control, the parts that read and change this computer.

The owner asked on 2026-12-15 for an assistant that "can physically open app,
change things", after seeing OpenUltron (github.com/codeWithNitish01/OpenUltron,
Apache-2.0, itself built on Stanford's OpenJarvis). The ideas taken from it, in
NOVA's own code (no OpenUltron code is copied here):

- a fast path of fixed commands that never waits for a model (`quick_command`,
  like OpenUltron's instant commands), and
- system status, closing an app, opening a website and cleaning temp files,
  each behind a typed yes where it deletes or closes something.

NOVA's rules stay: the model never writes a path, a URL or a process name. It
picks a name the owner listed (`[desktop.apps]`, `[desktop.sites]`), or a
number in a checked range. Nothing here runs a shell. Everything is stdlib.

The Windows parts are written from Microsoft's documentation and are not run
by this work order's tests (they run on Linux). They are marked UNVERIFIED.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import sys
import tempfile
import time


# --- system.info ------------------------------------------------------------


@dataclass(frozen=True)
class SystemInfo:
    cores: int | None
    load_1min: float | None
    memory_total: int | None  # bytes
    memory_available: int | None  # bytes
    disk_total: int | None  # bytes, the drive that holds the owner's home folder
    disk_free: int | None
    battery_percent: int | None
    battery_state: str | None  # "charging", "discharging", "full", "not charging"
    uptime_seconds: float | None


def _gb(count: int) -> str:
    return f"{count / 1e9:.1f} GB"


def format_info(info: SystemInfo) -> str:
    """One short paragraph the owner reads or hears. Unknown parts are said to be unknown."""
    parts = []
    if info.cores is not None:
        load = f", load {info.load_1min:.2f} over the last minute" if info.load_1min is not None else ""
        parts.append(f"CPU: {info.cores} cores{load}.")
    if info.memory_total and info.memory_available is not None:
        used = info.memory_total - info.memory_available
        parts.append(
            f"Memory: {_gb(used)} of {_gb(info.memory_total)} in use ({round(100 * used / info.memory_total)}%)."
        )
    elif info.memory_total:
        parts.append(f"Memory: {_gb(info.memory_total)} total, in use not known.")
    else:
        parts.append("Memory: not known.")
    if info.disk_total:
        parts.append(f"Disk: {_gb(info.disk_free or 0)} free of {_gb(info.disk_total)}.")
    if info.battery_percent is not None:
        state = f", {info.battery_state}" if info.battery_state else ""
        parts.append(f"Battery: {info.battery_percent}%{state}.")
    else:
        parts.append("Battery: none found (a desktop, or not readable).")
    if info.uptime_seconds is not None:
        hours, rest = divmod(int(info.uptime_seconds), 3600)
        parts.append(f"Up for {hours} h {rest // 60} min.")
    return " ".join(parts)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None


def read_linux_info(proc: Path = Path("/proc"), sys_root: Path = Path("/sys"), home: Path | None = None) -> SystemInfo:
    """Linux: /proc/meminfo, /proc/loadavg, /proc/uptime, /sys/class/power_supply
    (proc(5), the kernel's power_supply ABI document) and statvfs of the home folder."""
    memory_total = memory_available = None
    meminfo = _read(proc / "meminfo") or ""
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        fields = rest.split()
        if not fields or not fields[0].isdigit():
            continue
        kib = int(fields[0]) * 1024  # proc(5): the values are in kibibytes
        if name == "MemTotal":
            memory_total = kib
        elif name == "MemAvailable":
            memory_available = kib
    load = None
    loadavg = (_read(proc / "loadavg") or "").split()
    if loadavg:
        try:
            load = float(loadavg[0])
        except ValueError:
            load = None
    uptime = None
    uptime_text = (_read(proc / "uptime") or "").split()
    if uptime_text:
        try:
            uptime = float(uptime_text[0])
        except ValueError:
            uptime = None
    percent = state = None
    supplies = sys_root / "class" / "power_supply"
    try:
        names = sorted(os.listdir(supplies))
    except OSError:
        names = []
    for name in names:
        folder = supplies / name
        if (_read(folder / "type") or "").strip() != "Battery":
            continue
        if (_read(folder / "scope") or "").strip() == "Device":
            continue  # a wireless mouse's or keyboard's own battery
        capacity = (_read(folder / "capacity") or "").strip()
        if capacity.isdigit():
            percent = min(int(capacity), 100)
            status = (_read(folder / "status") or "").strip().casefold()
            state = status if status in {"charging", "discharging", "full", "not charging"} else None
            break
    disk_total = disk_free = None
    try:
        usage = shutil.disk_usage(home if home is not None else Path.home())
        disk_total, disk_free = usage.total, usage.free
    except OSError:
        pass
    return SystemInfo(os.cpu_count(), load, memory_total, memory_available, disk_total, disk_free, percent, state, uptime)


def read_windows_info() -> SystemInfo:  # pragma: no cover - UNVERIFIED, written from Microsoft's documentation
    """Windows: GlobalMemoryStatusEx, GetSystemPowerStatus and GetTickCount64 (kernel32)."""
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    memory = MEMORYSTATUSEX()
    memory.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    total = available = None
    if kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        total, available = int(memory.ullTotalPhys), int(memory.ullAvailPhys)
    power = SYSTEM_POWER_STATUS()
    percent = state = None
    # BatteryFlag 128: no system battery; 255: unknown. BatteryLifePercent 255: unknown.
    if kernel32.GetSystemPowerStatus(ctypes.byref(power)) and power.BatteryFlag not in (128, 255):
        if power.BatteryLifePercent <= 100:
            percent = int(power.BatteryLifePercent)
            if power.BatteryFlag & 8:
                state = "charging"
            elif power.ACLineStatus == 0:
                state = "discharging"
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    uptime = kernel32.GetTickCount64() / 1000.0
    disk_total = disk_free = None
    try:
        usage = shutil.disk_usage(Path.home())
        disk_total, disk_free = usage.total, usage.free
    except OSError:
        pass
    return SystemInfo(os.cpu_count(), None, total, available, disk_total, disk_free, percent, state, uptime)


def host_info_reader() -> Callable[[], SystemInfo] | None:
    if sys.platform.startswith("linux"):
        return read_linux_info
    if sys.platform == "win32":
        return read_windows_info
    return None


# --- apps.close (Linux) --------------------------------------------------------


def linux_processes(program: str, proc: Path = Path("/proc"), uid: int | None = None) -> list[int]:
    """Process ids of the owner's own processes running `program`.

    A process counts when its executable (/proc/PID/exe) resolves to the same
    file as `program`, or, for programs that a launcher script starts, when its
    name (/proc/PID/comm, cut to 15 bytes by the kernel) equals the program's
    file name. Only processes of the same user id count, never NOVA itself,
    and never a zombie (a process that has already exited).
    """
    owner = os.getuid() if uid is None else uid
    wanted_exe = os.path.realpath(program)
    wanted_name = Path(program).name[:15]
    found = []
    try:
        entries = os.listdir(proc)
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        folder = proc / entry
        try:
            if os.stat(folder).st_uid != owner:
                continue
        except OSError:
            continue
        # proc(5): the state is the field after the ")" that ends the name.
        # A zombie has already exited; it only waits for its parent to read it.
        state = (_read(folder / "stat") or "").rpartition(")")[2].split()[:1]
        if state == ["Z"]:
            continue
        try:
            exe = os.path.realpath(os.readlink(folder / "exe"))
        except OSError:
            exe = None
        name = (_read(folder / "comm") or "").strip()
        if exe == wanted_exe or name == wanted_name:
            found.append(int(entry))
    return sorted(found)


def linux_close(pids: list[int], kill: Callable[[int, int], None] = os.kill) -> int:
    """Ask each process to quit (SIGTERM, which lets it save and exit). Returns how many were asked."""
    asked = 0
    for pid in pids:
        try:
            kill(pid, signal.SIGTERM)
            asked += 1
        except ProcessLookupError:  # it exited already
            continue
        except PermissionError:
            continue
    return asked


# --- temp.clean ------------------------------------------------------------------

TEMP_MIN_AGE_SECONDS = 24 * 3600
MAX_TEMP_FILES = 20_000


@dataclass(frozen=True)
class TempScan:
    files: tuple[str, ...]
    total_bytes: int
    cut_short: bool


def temp_folder() -> Path:
    return Path(os.path.realpath(tempfile.gettempdir()))


def scan_temp(
    root: Path,
    now: float | None = None,
    min_age: float = TEMP_MIN_AGE_SECONDS,
    uid: int | None = None,
) -> TempScan:
    """Files that temp.clean would delete: regular files (never links) inside
    `root`, not changed for `min_age` seconds, and (where the system has
    owners) owned by this user. Folders that are links are not entered."""
    moment = time.time() if now is None else now
    owner = (os.getuid() if hasattr(os, "getuid") else None) if uid is None else uid
    base = os.path.realpath(root)
    files: list[str] = []
    total = 0
    for directory, folders, names in os.walk(base, followlinks=False):
        folders.sort()
        for name in sorted(names):
            path = os.path.join(directory, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if owner is not None and info.st_uid != owner:
                continue
            if moment - info.st_mtime < min_age:
                continue
            files.append(path)
            total += info.st_size
            if len(files) >= MAX_TEMP_FILES:
                return TempScan(tuple(files), total, True)
    return TempScan(tuple(files), total, False)


def clean_temp(root: Path, scan: TempScan, now: float | None = None,
               min_age: float = TEMP_MIN_AGE_SECONDS, uid: int | None = None) -> tuple[int, int, int]:
    """Delete the files of `scan` that still meet the rule. Returns (deleted, bytes freed, skipped).

    Each file is checked again just before it is deleted (still a regular file,
    still old enough, still ours, still inside `root`), so a file replaced since
    the scan is skipped, not deleted.
    """
    moment = time.time() if now is None else now
    owner = (os.getuid() if hasattr(os, "getuid") else None) if uid is None else uid
    base = os.path.realpath(root)
    deleted = freed = skipped = 0
    for path in scan.files:
        try:
            if os.path.commonpath([os.path.realpath(os.path.dirname(path)), base]) != base:
                skipped += 1
                continue
            info = os.lstat(path)
            if (
                not stat.S_ISREG(info.st_mode)
                or (owner is not None and info.st_uid != owner)
                or moment - info.st_mtime < min_age
            ):
                skipped += 1
                continue
            os.unlink(path)
        except (OSError, ValueError):  # in use, gone, or on another drive
            skipped += 1
            continue
        deleted += 1
        freed += info.st_size
    return deleted, freed, skipped


def megabytes(count: int) -> str:
    return f"{count / 1e6:.1f} MB"


# --- quick commands ----------------------------------------------------------------
# Fixed sentences that go straight to an action, before (and without) the
# command model, like OpenUltron's instant commands. Each must match the whole
# line. They propose actions through the same broker and confirmation rules.

_LEAD = re.compile(r"^(?:(?:hey|ok|okay)\s+)?(?:nova[\s,]+)?(?:please\s+|can you\s+|could you\s+)?")
_TAIL = re.compile(r"(?:\s+(?:please|for me|now))*(?:\s+nova)?$")

_VOLUME = re.compile(r"(?:set|put|change|turn)?\s*(?:the\s+)?volume\s+(?:to\s+|at\s+)?(\d{1,3})\s*(?:%|percent)?")
_INFO = re.compile(
    r"(?:(?:system|pc|computer|laptop)\s+(?:status|info|information|health|report))"
    r"|(?:how(?:'s|\s+is)\s+my\s+(?:pc|computer|laptop|system)(?:\s+doing)?)"
    r"|(?:(?:battery|ram|memory|cpu|disk)\s+(?:status|level|usage|left))"
    r"|(?:how much\s+(?:battery|ram|memory|disk space)(?:\s+(?:is\s+left|do i have|is free|is used))?)"
)
_OPEN_SITE = re.compile(r"(?:open|go to|launch|show me)\s+(?:the\s+)?(?:website\s+)?([a-z0-9][a-z0-9 _-]{0,31}?)(?:\s+(?:website|site|page))?")
_CLOSE_APP = re.compile(r"(?:close|quit|exit)\s+(?:the\s+)?([a-z0-9][a-z0-9 _-]{0,31}?)(?:\s+(?:app|application|program|window))?")
_CLEAN = re.compile(
    r"(?:(?:clean|clear|delete|empty|remove)\s+(?:up\s+)?(?:my\s+|the\s+|all\s+)?(?:temp|temporary|junk)\s+files?(?:\s+folder)?)"
    r"|(?:free\s+up\s+(?:some\s+)?(?:disk\s+)?space)"
)


def _normal(text: str) -> str:
    line = text.casefold().strip()
    line = re.sub(r"[.!?]+$", "", line).strip()
    line = re.sub(r"\s+", " ", line)
    line = _LEAD.sub("", line, count=1)
    return _TAIL.sub("", line, count=1).strip()


def _name(words: str) -> str:
    return re.sub(r"[ -]+", "-", words.strip())


def quick_command(
    text: str,
    available: frozenset[str],
    apps: Mapping[str, object],
    sites: Mapping[str, str],
) -> tuple[str, dict[str, object]] | None:
    """The (capability, arguments) a fixed sentence asks for, or None.

    Only actions that are available now and names the owner listed can come
    out, so a quick command can never ask for anything the broker would refuse.
    """
    line = _normal(text)
    if not line:
        return None
    match = _VOLUME.fullmatch(line)
    if match and "volume.set" in available:
        level = int(match.group(1))
        return ("volume.set", {"level": level}) if level <= 100 else None
    if _INFO.fullmatch(line) and "system.info" in available:
        return "system.info", {}
    if _CLEAN.fullmatch(line) and "temp.clean" in available:
        return "temp.clean", {}
    match = _CLOSE_APP.fullmatch(line)
    if match and "apps.close" in available:
        name = _name(match.group(1))
        if name in apps:
            return "apps.close", {"app": name}
    match = _OPEN_SITE.fullmatch(line)
    if match and "web.open" in available:
        name = _name(match.group(1))
        # An app with the same name wins: "open spotify" is the app, as before.
        if name in sites and name not in apps:
            return "web.open", {"site": name}
    return None
