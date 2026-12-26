"""Work order N1: the desktop bridge, one narrow executor per capability.

The bridge acts on the owner's computer only through `Platform`, and only
with arguments the broker has already checked against `arg_specs()`:

- `apps.open` starts a program the owner listed by name in the configuration,
  with the fixed argv written there. The model picks a name, never a path.
- `files.find` and `files.open` search by words inside owner-listed folders.
  The model never writes a path. Every hit is resolved (symlinks and
  junctions included) and must still lie inside a listed folder, and
  `files.open` hands only document and media types to the system's default
  application.
- No executor uses a shell. Helper programs are found by name on PATH and run
  with a fixed argv (Linux), or reached through documented Windows API calls.

- N7 (`pc_control = true` only): `system.info` reads the computer's state;
  `volume.set` sets a level 0-100; `web.open` opens a site the owner listed
  by name; `apps.close` asks a listed app to quit and `temp.clean` deletes the
  owner's old temp files, both only after the owner's typed yes. The parts
  that read and change the computer live in `pccontrol.py`.
- N7b (`pc_control = true`, Windows): `ui.read`, `ui.click` and `ui.type` act
  inside a listed app's window through `uiauto.py`; a risky-sounding click
  waits for the owner's typed yes (`needs_confirmation`).

The Windows back-end is written from Microsoft's documentation and has not
been run by this work order's tests (they run on Linux).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from typing import Protocol

from urllib.parse import quote

from . import documents, novaos, pccontrol, uiauto
from .capabilities import ActionResult, ArgSpec, ChoiceArg, IntArg, TextArg
from .config import DesktopConfig
from .memory import MemoryStore
from .router import ActionSpec


# Types `files.open` may hand to the default application. An allow-list:
# programs, scripts, shortcuts, installers, web pages and SVG (both can run
# script in a browser) are refused because they are not listed.
OPENABLE_SUFFIXES = frozenset(
    {
        ".pdf", ".txt", ".md", ".rtf", ".odt", ".ods", ".odp", ".csv", ".epub",
        ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
        ".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".m4a", ".aac",
        ".mp4", ".mkv", ".webm", ".avi", ".mov",
    }
)
AUDIO_SUFFIXES = frozenset({".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".m4a", ".aac"})
MEDIA_ACTIONS = ("play_pause", "next", "previous")
VOLUME_ACTIONS = ("up", "down", "mute")
MAX_SCANNED_FILES = 50_000
MAX_MATCHES = 200
MAX_LISTED = 10
MAX_TIMERS = 10

# The order the router offers actions in.
ACTION_ORDER = (
    "apps.open",
    "music.play",
    "files.open",
    "files.find",
    "media.control",
    "volume.control",
    "system.lock",
    "time.now",
    "timer.set",
    "memory.save",
    "docs.create",
    "system.info",
    "volume.set",
    "web.open",
    "apps.close",
    "temp.clean",
    "ui.read",
    "ui.click",
    "ui.type",
    "nova_os.open",
    "nova_os.info",
    "nova_os.note_add",
    "nova_os.note_delete",
    "nova_os.notes_clear",
    "nova_os.calc",
    "nova_os.set",
    "nova_os.timer",
    "nova_os.stop",
)


NOVA_OS_ACTIONS = (
    "nova_os.open",
    "nova_os.info",
    "nova_os.note_add",
    "nova_os.note_delete",
    "nova_os.notes_clear",
    "nova_os.calc",
    "nova_os.set",
    "nova_os.timer",
    "nova_os.stop",
)


class PlatformError(RuntimeError):
    """A desktop helper failed. The message says what happened, truthfully."""


# Programs NOVA started, for the life of the NOVA process (not of one bridge):
# finished ones are reaped on the next launch, so no zombie processes pile up,
# and a program still running when a bridge is dropped is not orphaned early.
_LAUNCHED: list[subprocess.Popen] = []
_LAUNCHED_LOCK = threading.Lock()


def _keep(child: object) -> None:
    with _LAUNCHED_LOCK:
        _LAUNCHED[:] = [running for running in _LAUNCHED if running.poll() is None]
        if isinstance(child, subprocess.Popen):
            _LAUNCHED.append(child)


class Platform(Protocol):
    name: str

    def launch(self, argv: tuple[str, ...]) -> None: ...

    def open_file(self, path: Path) -> None: ...

    def open_uri(self, uri: str) -> None: ...

    def media(self, action: str) -> None: ...

    def volume(self, action: str) -> None: ...

    def lock(self) -> None: ...

    # N7. Only called with pc_control = true.
    def set_volume(self, level: int) -> None: ...

    def running(self, program: str) -> int: ...

    def close(self, program: str) -> int: ...


class LinuxPlatform:
    """Linux back-end: xdg-open, playerctl, pactl and loginctl, each with a fixed argv."""

    name = "linux"
    _PLAYERCTL = {"play_pause": "play-pause", "next": "next", "previous": "previous"}

    def __init__(
        self,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        popen: Callable[..., object] = subprocess.Popen,
    ) -> None:
        self._which = which
        self._run = run
        self._popen = popen

    def _tool(self, program: str) -> str:
        found = self._which(program)
        if not found:
            raise PlatformError(f"{program} is not installed on this computer")
        return found

    def _detach(self, argv: tuple[str, ...]) -> None:
        # The owner's desktop session needs its own environment (DISPLAY,
        # DBUS_SESSION_BUS_ADDRESS), so it is inherited here, unlike the
        # model runner's, which llm.py scrubs.
        try:
            child = self._popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as error:
            raise PlatformError(f"could not start {Path(argv[0]).name}: {error.strerror or error}") from error
        _keep(child)

    def _call(self, argv: tuple[str, ...]) -> None:
        program = Path(argv[0]).name
        try:
            done = self._run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        except subprocess.TimeoutExpired as error:
            raise PlatformError(f"{program} did not finish within 10 seconds") from error
        except OSError as error:
            raise PlatformError(f"could not run {program}: {error.strerror or error}") from error
        if done.returncode != 0:
            detail = done.stderr.decode("utf-8", "replace").strip()[:200]
            raise PlatformError(
                f"{program} exited with status {done.returncode}" + (f": {detail}" if detail else "")
            )

    def launch(self, argv: tuple[str, ...]) -> None:
        self._detach(argv)

    def open_file(self, path: Path) -> None:
        # `path` is absolute, so it cannot be read as an xdg-open option.
        self._detach((self._tool("xdg-open"), str(path)))

    def open_uri(self, uri: str) -> None:
        # Only "spotify:search:" + percent-encoded words (_play_music) and an
        # owner-listed "https://" address (web.open, checked by config.SITE_URL)
        # reach here: neither can start with "-", so neither is read as an option.
        self._detach((self._tool("xdg-open"), uri))

    def media(self, action: str) -> None:
        self._call((self._tool("playerctl"), self._PLAYERCTL[action]))

    def volume(self, action: str) -> None:
        pactl = self._tool("pactl")
        argv = {
            "up": (pactl, "set-sink-volume", "@DEFAULT_SINK@", "+5%"),
            "down": (pactl, "set-sink-volume", "@DEFAULT_SINK@", "-5%"),
            "mute": (pactl, "set-sink-mute", "@DEFAULT_SINK@", "toggle"),
        }[action]
        self._call(argv)

    def lock(self) -> None:
        self._call((self._tool("loginctl"), "lock-session"))

    # --- N7 ---

    def set_volume(self, level: int) -> None:
        # pactl(1): set-sink-volume SINK VOLUME, where "40%" is a level, not a step.
        self._call((self._tool("pactl"), "set-sink-volume", "@DEFAULT_SINK@", f"{int(level)}%"))

    def running(self, program: str) -> int:
        return len(pccontrol.linux_processes(program))

    def close(self, program: str) -> int:
        return pccontrol.linux_close(pccontrol.linux_processes(program))


class WindowsPlatform:
    """Windows back-end through user32 and the shell's "open" verb.

    UNVERIFIED: written from Microsoft's documentation; no test in this
    repository runs it (CI and this work order's tests run on Linux).
    Virtual-key codes: https://learn.microsoft.com/windows/win32/inputdev/virtual-key-codes
    """

    name = "windows"
    _VK = {
        "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
        "next": 0xB0,  # VK_MEDIA_NEXT_TRACK
        "previous": 0xB1,  # VK_MEDIA_PREV_TRACK
        "mute": 0xAD,  # VK_VOLUME_MUTE
        "down": 0xAE,  # VK_VOLUME_DOWN
        "up": 0xAF,  # VK_VOLUME_UP
    }
    _KEYEVENTF_KEYUP = 0x0002
    _VOLUME_STEPS = 3  # key presses per "up" or "down" request

    def __init__(self) -> None:
        import ctypes

        self._ctypes = ctypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)

    def launch(self, argv: tuple[str, ...]) -> None:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            child = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=flags,
            )
        except OSError as error:
            raise PlatformError(f"could not start {Path(argv[0]).name}: {error.strerror or error}") from error
        _keep(child)

    def open_file(self, path: Path) -> None:
        try:
            os.startfile(str(path))  # the file type's registered "open" verb
        except OSError as error:
            raise PlatformError(f"could not open {path.name}: {error.strerror or error}") from error

    def open_uri(self, uri: str) -> None:
        try:
            os.startfile(uri)  # the scheme's registered handler (the Spotify app)
        except OSError as error:
            raise PlatformError(f"could not open {uri.split(':')[0]}: {error.strerror or error}") from error

    def _press(self, key: int, times: int = 1) -> None:
        for _ in range(times):
            self._user32.keybd_event(key, 0, 0, 0)
            self._user32.keybd_event(key, 0, self._KEYEVENTF_KEYUP, 0)

    def media(self, action: str) -> None:
        self._press(self._VK[action])

    def volume(self, action: str) -> None:
        self._press(self._VK[action], 1 if action == "mute" else self._VOLUME_STEPS)

    def lock(self) -> None:
        if not self._user32.LockWorkStation():
            raise PlatformError(f"LockWorkStation failed (Windows error {self._ctypes.get_last_error()})")

    # --- N7 (UNVERIFIED) ---

    def set_volume(self, level: int) -> None:
        # No stdlib call sets an exact level, so: 50 steps down to 0, then up.
        # Each volume key press moves the Windows mixer by 2 points.
        self._press(self._VK["down"], 50)
        self._press(self._VK["up"], round(int(level) / 2))

    @staticmethod
    def _tool_run(argv: list[str]) -> subprocess.CompletedProcess:
        # A hang or a failure to start is the owner's answer, not an exception out of the bridge.
        try:
            return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        except subprocess.TimeoutExpired as error:
            raise PlatformError(f"{Path(argv[0]).name} did not finish within 10 seconds") from error
        except OSError as error:
            raise PlatformError(f"could not run {Path(argv[0]).name}: {error.strerror or error}") from error

    def _tasklist(self, image: str) -> int:
        tool = shutil.which("tasklist")
        if not tool:
            raise PlatformError("tasklist is not available on this computer")
        done = self._tool_run([tool, "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"])
        rows = done.stdout.decode("utf-8", "replace").splitlines()
        return sum(1 for row in rows if row.casefold().startswith(f'"{image.casefold()}"'))

    def running(self, program: str) -> int:
        return self._tasklist(Path(program).name)

    def close(self, program: str) -> int:
        image = Path(program).name
        count = self._tasklist(image)
        if count:
            tool = shutil.which("taskkill")
            if not tool:
                raise PlatformError("taskkill is not available on this computer")
            # Without /F, taskkill asks each window to close, as its own X button would.
            self._tool_run([tool, "/IM", image])
        return count


def host_platform() -> Platform | None:
    """The back-end for this computer, or None where none exists (then the
    platform actions are simply not offered)."""
    if sys.platform.startswith("linux"):
        return LinuxPlatform()
    if sys.platform == "win32":
        return WindowsPlatform()
    return None


def _canonical(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _folded(text: str) -> str:
    """Composed and case-folded, so "é" typed as one character finds a name stored as e plus accent."""
    return unicodedata.normalize("NFC", text).casefold()


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _start_timer(seconds: float, callback: Callable[[], None]) -> None:
    timer = threading.Timer(seconds, callback)
    timer.daemon = True
    timer.start()


def print_notice(message: str) -> None:
    print(f"\n[NOVA] {message}", flush=True)


class DesktopBridge:
    """The executor the broker calls for "desktop" capabilities."""

    def __init__(
        self,
        config: DesktopConfig,
        platform: Platform | None,
        *,
        memory: MemoryStore | None = None,
        notify: Callable[[str], None] = print_notice,
        clock: Callable[[], datetime] = _local_now,
        start_timer: Callable[[float, Callable[[], None]], None] = _start_timer,
        info_reader: Callable[[], pccontrol.SystemInfo] | None = None,
        temp_root: Path | None = None,
        wall_clock: Callable[[], float] = time.time,
        ui: uiauto.WindowsUI | None = None,
        use_host_ui: bool = True,
        nova_os: novaos.NovaOS | None = None,
    ) -> None:
        self.config = config
        self.platform = platform
        self.memory = memory
        self._notify = notify
        self._clock = clock
        self._start_timer = start_timer
        self._roots = tuple(_canonical(folder) for folder in config.folders)
        self._documents = Path(_canonical(config.documents_folder)) if config.documents_folder else None
        self._lock = threading.Lock()
        self._active_timers = 0
        # N7
        self._info_reader = info_reader if info_reader is not None else pccontrol.host_info_reader()
        self._temp_root = Path(os.path.realpath(temp_root)) if temp_root is not None else pccontrol.temp_folder()
        self._wall_clock = wall_clock
        # N7b
        self._ui = ui if ui is not None else (uiauto.host_ui() if use_host_ui else None)
        # N8
        if nova_os is None and config.nova_os_image is not None:
            nova_os = novaos.NovaOS(config.nova_os_image, config.nova_os_qemu)
        self._nova_os = nova_os

    # --- what the broker and the router ask -------------------------------

    def available(self) -> frozenset[str]:
        names = {"time.now", "timer.set"}
        if self.memory is not None:
            names.add("memory.save")
        if self._roots:
            names.add("files.find")
        if self.platform is not None:
            names |= {"media.control", "volume.control", "system.lock"}
            if self.config.apps:
                names.add("apps.open")
            if self._roots:
                names.add("files.open")
            if self._roots or self.config.spotify_search:
                names.add("music.play")
        if self._documents is not None:
            names.add("docs.create")
        if self.config.pc_control:
            if self._info_reader is not None:
                names.add("system.info")
            if self._temp_root.parent != self._temp_root:  # never a whole drive
                names.add("temp.clean")
            if self.platform is not None:
                names.add("volume.set")
                if self.config.apps:
                    names.add("apps.close")
                if self.config.sites:
                    names.add("web.open")
            if self._ui is not None and self.config.apps:
                names |= {"ui.read", "ui.click", "ui.type"}
        if self._nova_os is not None:
            names |= set(NOVA_OS_ACTIONS)
        return frozenset(names)

    def needs_confirmation(self, name: str, arguments: Mapping[str, object]) -> bool:
        """N7b: a click on a risky-sounding control waits for the owner's typed yes."""
        if name == "ui.click":
            return uiauto.risky_click(arguments.get("control"))
        return False

    def arg_specs(self, name: str) -> Mapping[str, ArgSpec]:
        specs: dict[str, Mapping[str, ArgSpec]] = {
            "apps.open": {"app": ChoiceArg(tuple(self.config.apps))},
            "files.find": {"query": TextArg(1, 64)},
            "files.open": {"query": TextArg(1, 64)},
            "media.control": {"action": ChoiceArg(MEDIA_ACTIONS)},
            "volume.control": {"action": ChoiceArg(VOLUME_ACTIONS)},
            "system.lock": {},
            "time.now": {},
            "timer.set": {"minutes": IntArg(1, 1440), "label": TextArg(0, 40)},
            "memory.save": {"text": TextArg(1, 300)},
            "music.play": {"query": TextArg(1, 80)},
            "docs.create": {
                "title": TextArg(1, 80),
                "format": ChoiceArg(documents.FORMATS),
                "text": TextArg(0, 2000),
            },
            "system.info": {},
            "volume.set": {"level": IntArg(0, 100)},
            "web.open": {"site": ChoiceArg(tuple(self.config.sites))},
            "apps.close": {"app": ChoiceArg(tuple(self.config.apps))},
            "temp.clean": {},
            "ui.read": {"app": ChoiceArg(tuple(self.config.apps))},
            "ui.click": {"app": ChoiceArg(tuple(self.config.apps)), "control": TextArg(1, 60)},
            "ui.type": {"app": ChoiceArg(tuple(self.config.apps)), "control": TextArg(0, 60), "text": TextArg(1, 500)},
            "nova_os.open": {"app": ChoiceArg(novaos.SCREENS)},
            "nova_os.info": {"what": ChoiceArg(novaos.FACTS)},
            "nova_os.note_add": {"text": TextArg(1, 60)},
            "nova_os.note_delete": {"number": IntArg(1, 20)},
            "nova_os.notes_clear": {},
            "nova_os.calc": {"expression": TextArg(1, 80)},
            "nova_os.set": {"setting": ChoiceArg(novaos.SETTINGS), "value": TextArg(1, 24)},
            "nova_os.timer": {"seconds": IntArg(0, 3600)},
            "nova_os.stop": {},
        }
        return specs[name]

    def action_specs(self) -> list[ActionSpec]:
        """The actions the router may offer, in a fixed order."""
        first_app = next(iter(self.config.apps), "music")
        texts: dict[str, tuple[str, str, dict[str, object]]] = {
            "apps.open": ("Open an application by its name.", f"open {first_app}", {"app": first_app}),
            "files.open": (
                "Open one document or media file found by words from its name or folder.",
                "open the file budget 2026",
                {"query": "budget 2026"},
            ),
            "files.find": (
                "List files whose name or folder contains the words.",
                "find my physics notes",
                {"query": "physics notes"},
            ),
            "media.control": ("Play or pause media, or skip a track.", "pause the music", {"action": "play_pause"}),
            "volume.control": ("Change the speaker volume.", "turn the volume up", {"action": "up"}),
            "system.lock": ("Lock the screen.", "lock my computer", {}),
            "time.now": ("Tell the current date and time.", "what time is it", {}),
            "timer.set": (
                "Announce a reminder after some minutes.",
                "remind me in 10 minutes to stretch",
                {"minutes": 10, "label": "stretch"},
            ),
            "memory.save": (
                "Save a note the owner dictates, after the owner confirms it.",
                "remember that my exam is on Monday",
                {"text": "my exam is on Monday"},
            ),
            "music.play": ("Play a song, artist or playlist by name.", "play shape of you", {"query": "shape of you"}),
            "docs.create": (
                "Create a new PDF, Word (docx) or text document with a title and optional text.",
                "make a pdf called physics notes",
                {"title": "physics notes", "format": "pdf", "text": ""},
            ),
            "system.info": ("Tell the computer's CPU, memory, disk, battery and uptime.", "how is my pc doing", {}),
            "volume.set": ("Set the speaker volume to a level from 0 to 100.", "set the volume to 40", {"level": 40}),
            "web.open": (
                "Open a website the owner listed, by its name.",
                f"open {next(iter(self.config.sites), 'youtube')}",
                {"site": next(iter(self.config.sites), "youtube")},
            ),
            "apps.close": ("Close a running application by its name.", f"close {first_app}", {"app": first_app}),
            "temp.clean": ("Delete old temporary files to free disk space.", "clean my temp files", {}),
            "ui.read": (
                "List the buttons and fields NOVA can press or type into in an open application.",
                f"what can I click in {first_app}",
                {"app": first_app},
            ),
            "ui.click": (
                "Press a button, tab or menu item by its name in an open application.",
                f"click save in {first_app}",
                {"app": first_app, "control": "save"},
            ),
            "ui.type": (
                "Type text into a field of an open application (control empty for its only field).",
                f"type hello into {first_app}",
                {"app": first_app, "control": "", "text": "hello"},
            ),
            "nova_os.open": ("Show a NOVA OS screen: home, notes or settings.", "open notes in nova os", {"app": "notes"}),
            "nova_os.info": (
                "Ask NOVA OS for its time, memory, version, running tasks or apps.",
                "what's the time in nova os",
                {"what": "time"},
            ),
            "nova_os.note_add": ("Add a note in NOVA OS.", "add a note buy milk", {"text": "buy milk"}),
            "nova_os.note_delete": ("Delete a NOVA OS note by its number.", "delete note 2", {"number": 2}),
            "nova_os.notes_clear": ("Delete every NOVA OS note.", "clear my notes in nova os", {}),
            "nova_os.calc": (
                "Work out a whole-number sum on NOVA OS's calculator (digits, + - * / % and brackets).",
                "calculate 12 times 3 plus 4",
                {"expression": "12*3+4"},
            ),
            "nova_os.set": (
                "Change a NOVA OS setting: name, or tz as +HH:MM.",
                "set my name to Hulk",
                {"setting": "name", "value": "Hulk"},
            ),
            "nova_os.timer": (
                "Start a NOVA OS background timer in seconds, or 0 to stop it.",
                "set a timer for 2 minutes",
                {"seconds": 120},
            ),
            "nova_os.stop": ("Shut NOVA OS down.", "stop nova os", {}),
        }
        available = self.available()
        result = []
        for name in ACTION_ORDER:
            if name in available:
                description, words, example = texts[name]
                result.append(ActionSpec(name, description, self.arg_specs(name), words, example))
        return result

    def describe(self, name: str, arguments: Mapping[str, object]) -> str:
        """One line the owner reads before confirming."""
        if name == "apps.open":
            return f'open the application "{arguments["app"]}"'
        if name == "files.find":
            return f'list files matching "{arguments["query"]}"'
        if name == "files.open":
            return f'open the file matching "{arguments["query"]}"'
        if name == "media.control":
            return {
                "play_pause": "play or pause media",
                "next": "skip to the next track",
                "previous": "go back to the previous track",
            }[str(arguments["action"])]
        if name == "volume.control":
            return {
                "up": "turn the volume up",
                "down": "turn the volume down",
                "mute": "mute or unmute the speakers",
            }[str(arguments["action"])]
        if name == "system.lock":
            return "lock the screen"
        if name == "time.now":
            return "tell the time"
        if name == "timer.set":
            label = f' labelled "{arguments["label"]}"' if arguments["label"] else ""
            return f"set a {arguments['minutes']}-minute timer{label}"
        if name == "memory.save":
            return f'save this note: "{arguments["text"]}"'
        if name == "music.play":
            return f'play "{arguments["query"]}"'
        if name == "docs.create":
            body = f' with the text "{arguments["text"]}"' if arguments["text"] else ""
            return f'create a {arguments["format"]} document "{arguments["title"]}"{body}'
        if name == "system.info":
            return "tell you how this computer is doing (CPU, memory, disk, battery)"
        if name == "volume.set":
            return f"set the volume to {arguments['level']}%"
        if name == "web.open":
            site = str(arguments["site"])
            return f'open the website "{site}" ({self.config.sites.get(site, "not listed")})'
        if name == "apps.close":
            return self._describe_close(str(arguments["app"]))
        if name == "ui.read":
            return f'list the buttons and fields in the "{arguments["app"]}" window'
        if name == "ui.click":
            line = f'click "{arguments["control"]}" in "{arguments["app"]}"'
            if uiauto.risky_click(arguments.get("control")):
                line += " (it may delete, send, pay, save over or confirm something)"
            return line
        if name == "ui.type":
            field = f'the "{arguments["control"]}" field' if arguments["control"] else "its text field"
            return f'type "{arguments["text"]}" into {field} in "{arguments["app"]}" (without pressing Enter)'
        if name.startswith("nova_os."):
            return _describe_nova_os(name, arguments)
        if name == "temp.clean":
            scan = pccontrol.scan_temp(self._temp_root, now=self._wall_clock())
            more = "+" if scan.cut_short else ""
            return (
                f"delete {len(scan.files)}{more} of your files ({pccontrol.megabytes(scan.total_bytes)}) "
                f"older than a day from {self._temp_root}"
            )
        raise KeyError(name)

    def _describe_close(self, app: str) -> str:
        line = f'close the application "{app}"'
        if self.platform is None or app not in self.config.apps:
            return line
        try:
            count = self.platform.running(self.config.apps[app][0])
        except PlatformError:
            return line + " (could not check whether it is running)"
        if count == 0:
            return line + " (it does not seem to be running)"
        return line + f" ({count} running; unsaved work in it may be lost)"

    def run(self, name: str, arguments: dict[str, object]) -> ActionResult:
        handlers: dict[str, Callable[[dict[str, object]], ActionResult]] = {
            "apps.open": self._open_app,
            "files.find": self._find_files,
            "files.open": self._open_file,
            "media.control": self._media,
            "volume.control": self._volume,
            "system.lock": self._lock_screen,
            "time.now": self._time_now,
            "timer.set": self._set_timer,
            "memory.save": self._save_note,
            "music.play": self._play_music,
            "docs.create": self._create_document,
            "system.info": self._system_info,
            "volume.set": self._set_volume,
            "web.open": self._open_site,
            "apps.close": self._close_app,
            "temp.clean": self._clean_temp,
            "ui.read": self._ui_read,
            "ui.click": self._ui_click,
            "ui.type": self._ui_type,
        }
        for action in NOVA_OS_ACTIONS:
            handlers[action] = lambda arguments, action=action: self._nova_os_run(action, arguments)
        try:
            return handlers[name](arguments)
        except (PlatformError, uiauto.UIError, novaos.NovaOSError) as error:
            return ActionResult(False, f"{name} failed: {error}")

    # --- files: confinement first -----------------------------------------

    def _confined(self, path: str | Path) -> str | None:
        """The resolved path if it lies inside a listed folder, else None."""
        real = _canonical(path)
        for root in self._roots:
            try:
                if os.path.commonpath([real, root]) == root:
                    return real
            except ValueError:  # different drives on Windows
                continue
        return None

    def _search(self, query: str) -> tuple[list[tuple[str, str]], bool]:
        """Files whose folder-and-name text holds every query word.

        Returns (resolved path, display name) pairs and whether the scan was
        cut short. Hidden files and folders are skipped; symlinked folders
        are not entered; every hit must resolve inside a listed folder.
        """
        words = _folded(query).split()
        if not words:
            return [], False
        found: list[tuple[str, str]] = []
        scanned = 0
        for root in self._roots:
            for directory, folders, files in os.walk(root, followlinks=False):
                folders[:] = sorted(folder for folder in folders if not folder.startswith("."))
                for filename in sorted(files):
                    if filename.startswith("."):
                        continue
                    scanned += 1
                    if scanned > MAX_SCANNED_FILES:
                        return found, True
                    full = os.path.join(directory, filename)
                    relative = os.path.relpath(full, root)
                    haystack = _folded(relative.replace(os.sep, " "))
                    if all(word in haystack for word in words):
                        real = self._confined(full)
                        if real is None:
                            continue
                        found.append((real, f"{Path(root).name}/{relative.replace(os.sep, '/')}"))
                        if len(found) >= MAX_MATCHES:
                            return found, True
        return found, False

    @staticmethod
    def _listing(matches: list[tuple[str, str]]) -> str:
        shown = [f"{number}) {display}" for number, (_, display) in enumerate(matches[:MAX_LISTED], start=1)]
        more = len(matches) - MAX_LISTED
        return " ".join(shown) + (f" ...and {more} more" if more > 0 else "")

    def _find_files(self, arguments: dict[str, object]) -> ActionResult:
        query = str(arguments["query"])
        matches, cut_short = self._search(query)
        if not matches:
            note = " (the search stopped early: too many files)" if cut_short else ""
            return ActionResult(True, f'No file in your folders matches "{query}"{note}.')
        count = f"{len(matches)}+" if cut_short else str(len(matches))
        return ActionResult(True, f"Found {count}: {self._listing(matches)}")

    def _open_file(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None  # files.open is offered only with a platform
        query = str(arguments["query"])
        matches, _ = self._search(query)
        openable = [item for item in matches if Path(item[0]).suffix.casefold() in OPENABLE_SUFFIXES]
        if not openable:
            if matches:
                return ActionResult(
                    False, f'Files match "{query}", but none is a document or media type NOVA may open.'
                )
            return ActionResult(False, f'No document or media file in your folders matches "{query}".')
        if len(openable) > 1:
            exact = [item for item in openable if _folded(Path(item[0]).stem) == _folded(query)]
            if len(exact) != 1:
                return ActionResult(
                    False, f"Several files match: {self._listing(openable)}. Say more of the name or its folder."
                )
            openable = exact
        real, display = openable[0]
        # Check again just before opening: the file may have been replaced by
        # a link since the search. (A swap after this line is not caught.)
        if self._confined(real) != real or not os.path.isfile(real):
            return ActionResult(False, f"{display} changed since the search; nothing was opened.")
        self.platform.open_file(Path(real))
        return ActionResult(True, f"Opened {display}.")

    # --- the rest ----------------------------------------------------------

    def _open_app(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        name = str(arguments["app"])
        argv = self.config.apps[name]
        if not os.path.isfile(argv[0]):
            return ActionResult(False, f'The program for "{name}" was not found at {argv[0]}.')
        self.platform.launch(argv)
        return ActionResult(True, f'Started "{name}".')

    def _media(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        action = str(arguments["action"])
        self.platform.media(action)
        return ActionResult(True, f"Sent {action.replace('_', '/')} to the media player.")

    def _volume(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        action = str(arguments["action"])
        self.platform.volume(action)
        return ActionResult(True, {"up": "Volume up.", "down": "Volume down.", "mute": "Mute toggled."}[action])

    def _lock_screen(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        self.platform.lock()
        return ActionResult(True, "Screen locked.")

    def _time_now(self, arguments: dict[str, object]) -> ActionResult:
        now = self._clock()
        zone = now.tzname() or "local time"
        return ActionResult(True, now.strftime("It is %H:%M on %A %d %B %Y") + f" ({zone}).")

    def _set_timer(self, arguments: dict[str, object]) -> ActionResult:
        minutes = int(arguments["minutes"])  # type: ignore[call-overload]
        label = str(arguments["label"])
        with self._lock:
            if self._active_timers >= MAX_TIMERS:
                return ActionResult(False, f"{MAX_TIMERS} timers are already running.")
            self._active_timers += 1
        message = f"Timer: {label}" if label else f"Timer: {minutes} minute(s) are up."

        def fire() -> None:
            with self._lock:
                self._active_timers -= 1
            self._notify(message)

        self._start_timer(minutes * 60.0, fire)
        named = f' "{label}"' if label else ""
        return ActionResult(True, f"Timer{named} set for {minutes} minute(s). It rings only while NOVA is running.")

    def _save_note(self, arguments: dict[str, object]) -> ActionResult:
        assert self.memory is not None
        memory = self.memory.add(str(arguments["text"]))
        return ActionResult(True, f"Saved note {memory.memory_id}.")

    # --- N5 skills -------------------------------------------------------------

    def _play_music(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None  # music.play is offered only with a platform
        query = str(arguments["query"])
        matches = [m for m in self._search(query)[0] if Path(m[0]).suffix.casefold() in AUDIO_SUFFIXES]
        if len(matches) > 1:
            exact = [m for m in matches if _folded(Path(m[0]).stem) == _folded(query)]
            if len(exact) != 1:
                return ActionResult(False, f"Several songs match: {self._listing(matches)}. Say more of the name.")
            matches = exact
        if matches:
            real, display = matches[0]
            if self._confined(real) != real or not os.path.isfile(real):
                return ActionResult(False, f"{display} changed since the search; nothing was played.")
            self.platform.open_file(Path(real))
            return ActionResult(True, f"Playing {display}.")
        if self.config.spotify_search:
            self.platform.open_uri("spotify:search:" + quote(query, safe=""))
            return ActionResult(True, f'Opened Spotify\'s search for "{query}". Spotify, not NOVA, goes online for it.')
        return ActionResult(False, f'No song in your folders matches "{query}".')

    def _create_document(self, arguments: dict[str, object]) -> ActionResult:
        assert self._documents is not None  # docs.create is offered only with a documents folder
        try:
            path = documents.create(self._documents, str(arguments["title"]), str(arguments["format"]), str(arguments["text"]))
        except OSError as error:
            return ActionResult(False, f"docs.create failed: {error}")
        if self.platform is None:
            return ActionResult(True, f"Created {path.name} in your documents folder.")
        try:
            self.platform.open_file(path)
        except PlatformError as error:
            # The file exists either way: say so, and say what did not happen.
            return ActionResult(True, f"Created {path.name} in your documents folder, but could not open it: {error}")
        return ActionResult(True, f"Created {path.name} in your documents folder and opened it.")

    # --- N7 PC control ---------------------------------------------------------------

    def _system_info(self, arguments: dict[str, object]) -> ActionResult:
        assert self._info_reader is not None
        return ActionResult(True, pccontrol.format_info(self._info_reader()))

    def _set_volume(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        level = int(arguments["level"])  # type: ignore[call-overload]
        self.platform.set_volume(level)
        return ActionResult(True, f"Volume set to {level}%.")

    def _open_site(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        site = str(arguments["site"])
        url = self.config.sites[site]
        self.platform.open_uri(url)
        return ActionResult(True, f'Opened "{site}" in your browser. The browser, not NOVA, goes online.')

    def _close_app(self, arguments: dict[str, object]) -> ActionResult:
        assert self.platform is not None
        name = str(arguments["app"])
        closed = self.platform.close(self.config.apps[name][0])
        if closed == 0:
            return ActionResult(True, f'"{name}" is not running; nothing was closed.')
        return ActionResult(True, f'Asked "{name}" to quit ({closed} process{"es" if closed != 1 else ""}).')

    def _clean_temp(self, arguments: dict[str, object]) -> ActionResult:
        now = self._wall_clock()
        scan = pccontrol.scan_temp(self._temp_root, now=now)
        if not scan.files:
            return ActionResult(True, "No old temp files of yours to delete.")
        deleted, freed, skipped = pccontrol.clean_temp(self._temp_root, scan, now=now)
        note = f" {skipped} could not be deleted (in use, or changed) and were left." if skipped else ""
        more = " There were more; say it again to continue." if scan.cut_short else ""
        return ActionResult(True, f"Deleted {deleted} old temp files, {pccontrol.megabytes(freed)} freed.{note}{more}")

    # --- N7b clicking and typing -----------------------------------------------------

    def _nova_os_run(self, name: str, arguments: dict[str, object]) -> ActionResult:
        session = self._nova_os
        if session is None:
            return ActionResult(False, "NOVA OS is not set up (desktop.nova_os_image)")
        if name == "nova_os.stop":
            if not session.running:
                return ActionResult(True, "NOVA OS was not running.")
            session.stop()
            return ActionResult(True, "NOVA OS is shut down.")
        try:
            line = novaos.command_line(name, arguments)
        except ValueError as error:
            return ActionResult(False, f"{name}: {error}")
        booted = not session.running
        reply = session.run(line)
        ok, message = novaos.describe_reply(name, arguments, reply)
        events = session.take_events()
        if events:
            message += " " + " ".join(f"[{event}]" for event in events)
        if booted:
            message = "Started NOVA OS. " + message
        return ActionResult(ok, message)

    def _image(self, app: str) -> str:
        return uiauto.image_name(self.config.apps[app][0])

    def _ui_read(self, arguments: dict[str, object]) -> ActionResult:
        assert self._ui is not None
        app = str(arguments["app"])
        seen = self._ui.read(self._image(app))
        if seen is None:
            return ActionResult(False, f'"{app}" has no open window. Open it first.')
        if not seen.controls:
            return ActionResult(True, f'"{app}" is open, but NOVA can see nothing in it to press or type into.')
        shown = seen.controls[: uiauto.MAX_SHOWN]
        lines = [
            f"- {control.name} ({control.kind}{', password: NOVA will not type here' if control.password else ''})"
            for control in shown
        ]
        more = len(seen.controls) - len(shown)
        tail = f"\n...and {more} more." if more > 0 or seen.cut_short else ""
        return ActionResult(True, f'In "{app}" NOVA can see:\n' + "\n".join(lines) + tail)

    def _ui_click(self, arguments: dict[str, object]) -> ActionResult:
        assert self._ui is not None
        app, control = str(arguments["app"]), str(arguments["control"])
        outcome = self._ui.click(self._image(app), control)
        if outcome.problem is None:
            return ActionResult(True, f'Clicked "{outcome.name}" in "{app}".')
        return ActionResult(False, _ui_problem(app, control, outcome, "click"))

    def _ui_type(self, arguments: dict[str, object]) -> ActionResult:
        assert self._ui is not None
        app, control, text = str(arguments["app"]), str(arguments["control"]), str(arguments["text"])
        outcome = self._ui.type_text(self._image(app), control, text)
        if outcome.problem is None:
            return ActionResult(True, f'Typed {len(text)} characters into "{outcome.name}" in "{app}".')
        return ActionResult(False, _ui_problem(app, control, outcome, "type into"))


def _describe_nova_os(name: str, arguments: Mapping[str, object]) -> str:
    if name == "nova_os.open":
        return f"show NOVA OS's {arguments['app']} screen"
    if name == "nova_os.info":
        return f"ask NOVA OS for its {arguments['what']}"
    if name == "nova_os.note_add":
        return f'add the note "{arguments["text"]}" in NOVA OS'
    if name == "nova_os.note_delete":
        return f"delete note {arguments['number']} in NOVA OS"
    if name == "nova_os.notes_clear":
        return "delete every note in NOVA OS"
    if name == "nova_os.calc":
        return f"work out {arguments['expression']} on NOVA OS's calculator"
    if name == "nova_os.set":
        return f'set NOVA OS\'s {arguments["setting"]} to "{arguments["value"]}"'
    if name == "nova_os.timer":
        seconds = int(arguments["seconds"])  # type: ignore[call-overload]
        return "stop NOVA OS's timer" if seconds == 0 else f"start a {seconds}-second timer in NOVA OS"
    if name == "nova_os.stop":
        return "shut NOVA OS down (its notes and settings are lost)"
    raise KeyError(name)


def _ui_problem(app: str, control: str, outcome: uiauto.UIOutcome, verb: str) -> str:
    """What went wrong, in the owner's words. Nothing was clicked or typed."""
    what = f'"{control}"' if control else "a text field"
    names = ", ".join(f'"{name}"' for name in outcome.matches[:8])
    if outcome.problem == "no_window":
        return f'"{app}" has no open window. Open it first.'
    if outcome.problem == "not_found":
        return f'NOVA found nothing called {what} to {verb} in "{app}".' + (f" It can see {names}." if names else "")
    if outcome.problem == "ambiguous":
        return f'More than one thing matches {what} in "{app}": {names}. Say which one.'
    if outcome.problem == "not_pressable":
        return f'"{outcome.name}" in "{app}" cannot be pressed this way.'
    if outcome.problem == "password":
        return f'"{outcome.name or control}" in "{app}" is a password box. NOVA never types passwords.'
    if outcome.problem == "risky":
        return (
            f'The only thing matching {what} in "{app}" is "{outcome.name}", which may delete, send, pay, save over '
            f"or confirm something. NOVA did not press it. Say its full name to be asked about it."
        )
    if outcome.problem == "focus":
        why = f" ({outcome.detail})" if outcome.detail else ""
        return f'NOVA could not put the cursor in "{outcome.name}" in "{app}"{why}, so it typed nothing.'
    return f"NOVA could not {verb} {what} in \"{app}\"" + (f": {outcome.detail}" if outcome.detail else ".")
