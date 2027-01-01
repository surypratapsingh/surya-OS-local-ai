"""Work order N8: NOVA AI runs NOVA OS itself.

NOVA OS (the Nucleus kernel in `kernel/`) boots in QEMU with its shell on
COM1. Since N8 the shell reads typed lines from COM1 as well as from the
keyboard, so NOVA AI drives NOVA OS the same way the owner does: it types one
shell command and reads what the shell prints back, up to the next `nova> `
prompt. Nothing else crosses: no shell on the host, no files, no network.

NOVA OS's own apps (kernel/src/apps.rs) each have a screen and a command:
notes, a calculator, settings and a background timer. This module turns the
owner's words into those commands (`nova_command`), runs them (`NovaOS`), and
reads their fixed-format answers (`parse_reply`).

Every line NOVA AI types is built here from checked arguments, never from the
owner's sentence directly, and must be plain printable ASCII shorter than the
shell's line (LINE_MAX 96). The QEMU command line is fixed and gets no shell.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

PROMPT = b"nova> "
LINE_MAX = 95  # the kernel keeps 96 bytes, and CR ends the line
BOOT_SECONDS = 90.0
COMMAND_SECONDS = 15.0
TIMER_DONE = re.compile(r"^timer: done \((\d+) s\)$")

# The apps a screen can be opened for, and the facts NOVA OS can report.
SCREENS = ("home", "notes", "settings")
FACTS = ("time", "memory", "version", "tasks", "apps")
_FACT_COMMAND = {"time": "time", "memory": "mem", "version": "ver", "tasks": "tasks", "apps": "apps"}
SETTINGS = ("name", "tz")
CALC_CHARS = re.compile(r"[0-9+\-*/%() ]{1,80}")
TZ_VALUE = re.compile(r"[+-]\d\d:\d\d")


class NovaOSError(RuntimeError):
    """NOVA OS could not be started, or stopped answering."""


@dataclass(frozen=True)
class Reply:
    """What NOVA OS printed for one command."""

    screen: str | None  # the `== title ==` of the screen it opened, if any
    lines: tuple[str, ...]  # its other output lines, in order
    events: tuple[str, ...]  # background announcements, e.g. "timer: done (5 s)"


def _text_lines(raw: bytes) -> list[str]:
    text = raw.decode("ascii", errors="replace").replace("\r", "")
    return text.split("\n")


def parse_reply(raw: bytes, sent: str) -> Reply:
    """Split what the shell printed after `sent` into screen, lines and events.

    `raw` runs from just before the echo of `sent` up to (not including) the
    next prompt. The echo is the first line; a background line such as
    `timer: done (5 s)` can arrive anywhere and is reported as an event."""
    lines = _text_lines(raw)
    if lines and lines[0].strip() == sent.strip():
        lines = lines[1:]
    screen = None
    out: list[str] = []
    events: list[str] = []
    for line in lines:
        line = line.rstrip()
        if not line:
            continue
        if TIMER_DONE.match(line):
            events.append(line)
            continue
        title = re.fullmatch(r"== (.+) ==", line)
        if title and screen is None and not out:
            screen = title.group(1)
            continue
        if line.endswith(PROMPT.decode().rstrip()) and line.startswith("nova>"):
            continue
        out.append(line)
    return Reply(screen, tuple(out), tuple(events))


def check_line(line: str) -> str | None:
    """Why `line` may not be typed into NOVA OS, or None."""
    if not line or len(line) > LINE_MAX:
        return f"a NOVA OS command is 1 to {LINE_MAX} characters"
    if any(not (0x20 <= ord(ch) <= 0x7E) for ch in line):
        return "a NOVA OS command is plain printable text (no Enter, Tab or control keys)"
    return None


def qemu_argv(qemu: str, image: Path) -> tuple[str, ...]:
    """The fixed QEMU command line: NOVA OS's disk, its COM1 on our pipes, no
    screen window, no monitor, no network, and no reboot loop."""
    return (
        qemu,
        "-drive", f"format=raw,file={image},if=ide",
        "-serial", "stdio",
        "-display", "none",
        "-monitor", "none",
        "-nic", "none",
        "-no-reboot",
        "-rtc", "base=utc",
        "-m", "256M",
    )


class NovaOS:
    """One running NOVA OS, started on first use."""

    def __init__(
        self,
        image: Path,
        qemu: str | None = None,
        *,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        which: Callable[[str], str | None] = shutil.which,
        boot_seconds: float = BOOT_SECONDS,
        command_seconds: float = COMMAND_SECONDS,
        extra_argv: Sequence[str] = (),
    ) -> None:
        self.image = Path(image)
        self._qemu = qemu
        self._popen = popen
        self._which = which
        self._boot_seconds = boot_seconds
        self._command_seconds = command_seconds
        self._extra = tuple(extra_argv)
        self._proc: subprocess.Popen | None = None
        self._buf = bytearray()
        self._seen = 0  # bytes already handed out
        self._cond = threading.Condition()
        self._lock = threading.Lock()  # one command at a time
        self.events: list[str] = []

    # --- life cycle --------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _qemu_path(self) -> str:
        found = self._qemu or self._which("qemu-system-x86_64")
        if not found:
            raise NovaOSError("QEMU (qemu-system-x86_64) is not installed, so NOVA OS cannot start")
        return found

    def start(self) -> bool:
        """Boot NOVA OS if it is not running. True when this call booted it."""
        if self.running:
            return False
        if not self.image.is_file():
            raise NovaOSError(f"the NOVA OS disk {self.image} does not exist; build it with scripts/build-disk.sh")
        argv = qemu_argv(self._qemu_path(), self.image) + self._extra
        try:
            proc = self._popen(
                list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except OSError as error:
            raise NovaOSError(f"QEMU did not start: {error}") from error
        with self._cond:
            self._buf.clear()
            self._seen = 0
        self._proc = proc
        threading.Thread(target=self._read, args=(proc,), daemon=True).start()
        if self._wait_for(PROMPT, 0, self._boot_seconds) < 0:
            self.stop()
            raise NovaOSError(f"NOVA OS did not show its prompt within {self._boot_seconds:.0f} s")
        with self._cond:
            self._seen = len(self._buf)
        return True

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(b"halt\r")
                proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.kill()
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass

    def _read(self, proc: subprocess.Popen) -> None:
        stream = proc.stdout
        while stream is not None:
            try:
                chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(1)
            except (OSError, ValueError):
                chunk = b""
            with self._cond:
                if chunk:
                    self._buf.extend(chunk)
                self._cond.notify_all()
            if not chunk:
                return

    def _wait_for(self, token: bytes, start: int, seconds: float) -> int:
        end = time.monotonic() + seconds
        with self._cond:
            while True:
                found = self._buf.find(token, start)
                if found >= 0:
                    return found
                left = end - time.monotonic()
                if left <= 0 or (self._proc is not None and self._proc.poll() is not None):
                    return -1
                self._cond.wait(min(left, 0.2))

    # --- one command -------------------------------------------------------

    def run(self, line: str) -> Reply:
        """Type `line` at the `nova>` prompt and return what NOVA OS answered."""
        problem = check_line(line)
        if problem:
            raise ValueError(problem)
        with self._lock:
            self.start()
            proc = self._proc
            assert proc is not None and proc.stdin is not None
            with self._cond:
                # Anything that arrived since the last command (a timer going
                # off between commands) is an event.
                stray = bytes(self._buf[self._seen :])
                mark = len(self._buf)
            self._note_events(stray)
            try:
                proc.stdin.write(line.encode("ascii") + b"\r")
                proc.stdin.flush()
            except OSError as error:
                self.stop()
                raise NovaOSError(f"NOVA OS stopped taking commands: {error}") from error
            # The echo ends with CR LF; the answer ends at the next prompt.
            echo_end = self._wait_for(b"\n", mark, self._command_seconds)
            end = self._wait_for(PROMPT, echo_end + 1, self._command_seconds) if echo_end >= 0 else -1
            if end < 0:
                self.stop()
                raise NovaOSError(f"NOVA OS did not answer {line!r} within {self._command_seconds:.0f} s")
            with self._cond:
                raw = bytes(self._buf[mark:end])
                self._seen = end + len(PROMPT)
            reply = parse_reply(raw, line)
            self.events.extend(reply.events)
            return reply

    def _note_events(self, raw: bytes) -> None:
        for text in _text_lines(raw):
            if TIMER_DONE.match(text.strip()):
                self.events.append(text.strip())

    def take_events(self) -> list[str]:
        out, self.events = self.events, []
        return out


# --- the owner's words -> one NOVA OS action ----------------------------------

_LEAD = r"^(?:please\s+|can you\s+|could you\s+|nova,?\s+)*"
_TAIL = r"[\s.!?]*$"
_IN_NOVA = r"(?:\s+(?:in|on|inside)\s+nova(?:\s*os)?)"


def _m(pattern: str, text: str) -> re.Match[str] | None:
    return re.match(_LEAD + pattern + _TAIL, text.strip(), re.IGNORECASE)


_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45,
    "fifty": 50, "sixty": 60, "ninety": 90, "a": 1, "an": 1,
}
_UNIT_SECONDS = {"second": 1, "seconds": 1, "sec": 1, "secs": 1, "minute": 60, "minutes": 60, "min": 60, "mins": 60}
_SPOKEN_OPS = (
    (r"\bmultiplied by\b|\btimes\b|\bx\b|×", "*"),
    (r"\bdivided by\b|\bover\b|÷", "/"),
    (r"\bplus\b|\band\b", "+"),
    (r"\bminus\b|\btake away\b", "-"),
    (r"\bmod(?:ulo)?\b", "%"),
)


def _count(word: str) -> int | None:
    word = word.lower()
    if word.isdecimal():  # not isdigit: int() refuses "²"
        return int(word)
    return _NUMBER_WORDS.get(word)


def spoken_sum(words: str) -> str | None:
    """`12 times 3 plus 4` -> `12*3+4`; None when it is not a plain sum."""
    text = words.lower().strip().rstrip("?.!")
    for pattern, symbol in _SPOKEN_OPS:
        text = re.sub(pattern, f" {symbol} ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not CALC_CHARS.fullmatch(text) or not re.search(r"\d", text):
        return None
    return text.replace(" ", "")


def nova_command(text: str) -> tuple[str, dict[str, object]] | None:
    """The NOVA OS action the owner's words name, or None.

    Only sentences that clearly mean NOVA OS's own apps match, so every other
    sentence goes on to the PC-control commands, the router and chat."""
    t = text.strip()
    if m := _m(r"(?:open|show|go to)\s+(?:the\s+|my\s+)?(home|notes|settings)(?:\s+(?:screen|app))?" + _IN_NOVA, t):
        return "nova_os.open", {"app": m.group(1).lower()}
    if m := _m(r"(?:open|show|go to)\s+(?:the\s+)?(?:nova\s*os\s+)?(home|notes|settings)\s+(?:screen|app)", t):
        return "nova_os.open", {"app": m.group(1).lower()}
    if _m(r"(?:start|boot|open)\s+nova\s*os", t):
        return "nova_os.open", {"app": "home"}
    if _m(r"(?:stop|shut down|shutdown|turn off|close)\s+nova\s*os", t):
        return "nova_os.stop", {}
    if m := _m(r"(?:add|make|write|save)\s+(?:a\s+)?note(?:\s+in\s+nova(?:\s*os)?)?\s*(?::|saying|that says|that)?\s+(.+?)", t):
        return "nova_os.note_add", {"text": m.group(1).strip()}
    if m := _m(r"(?:note|jot)\s+down\s+(.+?)", t):
        return "nova_os.note_add", {"text": m.group(1).strip()}
    if m := _m(r"(?:delete|remove)\s+note\s+(?:number\s+)?(\w+)", t):
        n = _count(m.group(1))
        if n is not None:
            return "nova_os.note_delete", {"number": n}
    if _m(r"(?:clear|delete|remove)\s+(?:all\s+)?(?:my\s+|the\s+)?notes" + _IN_NOVA + "?", t):
        return "nova_os.notes_clear", {}
    if _m(r"(?:what are|read|list|show)\s+(?:me\s+)?(?:my\s+|the\s+)?notes" + _IN_NOVA + "?", t):
        return "nova_os.open", {"app": "notes"}
    if m := _m(r"(?:calculate|calc|compute|work out|what(?:'s| is))\s+(.+?)", t):
        expression = spoken_sum(m.group(1))
        if expression is not None:
            return "nova_os.calc", {"expression": expression}
    if m := _m(r"(?:set|change)\s+(?:my\s+|the\s+)?name(?:\s+in\s+nova(?:\s*os)?)?\s+to\s+(.+?)", t):
        return "nova_os.set", {"setting": "name", "value": m.group(1).strip()}
    if m := _m(r"call me\s+(.+?)", t):
        return "nova_os.set", {"setting": "name", "value": m.group(1).strip()}
    if m := _m(r"(?:set|change)\s+(?:the\s+)?(?:time ?zone|tz)(?:\s+in\s+nova(?:\s*os)?)?\s+to\s+(?:utc\s*)?([+-]\d{1,2}(?::\d\d)?)", t):
        return "nova_os.set", {"setting": "tz", "value": _tz(m.group(1))}
    if m := _m(r"(?:set|start)\s+(?:a\s+)?(?:nova\s*os\s+)?timer\s+(?:for\s+)?(\w+)\s+(seconds?|secs?|minutes?|mins?)", t):
        n = _count(m.group(1))
        if n is not None:
            return "nova_os.timer", {"seconds": n * _UNIT_SECONDS[m.group(2).lower()]}
    if _m(r"(?:stop|cancel)\s+(?:the\s+)?timer", t):
        return "nova_os.timer", {"seconds": 0}
    if m := _m(r"what(?:'s| is)\s+(?:the\s+)?(time|memory|version)\s+(?:in|on)\s+nova(?:\s*os)?", t):
        return "nova_os.info", {"what": m.group(1).lower()}
    if _m(r"what(?:'s| is)\s+running(?:\s+(?:in|on)\s+nova(?:\s*os)?)?", t):
        return "nova_os.info", {"what": "tasks"}
    if _m(r"what apps (?:are|does)\s+(?:there\s+)?(?:in\s+)?nova(?:\s*os)?(?:\s+have)?", t):
        return "nova_os.info", {"what": "apps"}
    return None


def _tz(raw: str) -> str:
    sign, rest = raw[0], raw[1:]
    hours, _, minutes = rest.partition(":")
    return f"{sign}{int(hours):02d}:{minutes or '00'}"


# --- arguments -> the one line typed, and the reply -> owner's words ------------


def command_line(name: str, arguments: Mapping[str, object]) -> str:
    """The shell line for a checked action. Raises ValueError on bad input."""
    if name == "nova_os.open":
        return str(arguments["app"])
    if name == "nova_os.info":
        return _FACT_COMMAND[str(arguments["what"])]
    if name == "nova_os.note_add":
        return f"note add {arguments['text']}"
    if name == "nova_os.note_delete":
        return f"note del {int(arguments['number'])}"  # type: ignore[call-overload]
    if name == "nova_os.notes_clear":
        return "note clear"
    if name == "nova_os.calc":
        expression = str(arguments["expression"])
        if not CALC_CHARS.fullmatch(expression):
            raise ValueError("the calculator takes digits, + - * / % and brackets only")
        return f"calc {expression}"
    if name == "nova_os.set":
        setting, value = str(arguments["setting"]), str(arguments["value"])
        if setting == "tz" and not TZ_VALUE.fullmatch(value):
            raise ValueError("a time zone is written +HH:MM or -HH:MM, for example +05:30")
        return f"set {setting} {value}"
    if name == "nova_os.timer":
        seconds = int(arguments["seconds"])  # type: ignore[call-overload]
        return "timer stop" if seconds == 0 else f"timer {seconds}"
    raise KeyError(name)


ERROR_LINE = re.compile(
    r"^(note: |set: (?!\w+ saved)|calc error: |calc: nothing|timer: (give|the clock|none)|time: |unknown command: )"
)


def problem_line(reply: Reply) -> str | None:
    """NOVA OS's own error line, if its answer was one."""
    return next((line for line in reply.lines if ERROR_LINE.match(line)), None)


def describe_reply(name: str, arguments: Mapping[str, object], reply: Reply) -> tuple[bool, str]:
    """(it worked, what to tell the owner) for one NOVA OS answer."""
    problem = problem_line(reply)
    if problem is not None:
        return False, f"NOVA OS said: {problem}"
    lines = list(reply.lines)
    screen = f" (on the {reply.screen} screen)" if reply.screen else ""
    if name == "nova_os.calc":
        value = next((line[len("calc: "):] for line in lines if line.startswith("calc: ")), None)
        if value is None:
            return False, "NOVA OS's calculator gave no answer"
        return True, f"{arguments['expression']} = {value}{screen}"
    if name in ("nova_os.note_add", "nova_os.note_delete", "nova_os.notes_clear") or (
        name == "nova_os.open" and arguments.get("app") == "notes"
    ):
        notes = [line.split(": ", 1)[1] for line in lines if re.match(r"^note \d+: ", line)]
        head = {
            "nova_os.note_add": "Added the note.",
            "nova_os.note_delete": f"Deleted note {arguments.get('number')}.",
            "nova_os.notes_clear": "Cleared every note.",
        }.get(name, "")
        listing = "; ".join(f"{i}. {text}" for i, text in enumerate(notes, 1)) if notes else "no notes"
        return True, f"{head} NOVA OS notes: {listing}{screen}".strip()
    if name == "nova_os.set":
        shown = [line for line in lines if line.startswith(("name:", "tz:"))]
        return True, f"Saved {arguments['setting']} in NOVA OS settings: " + ", ".join(shown) + screen
    shown = [line for line in lines if not line.startswith("  ")]
    return True, "NOVA OS: " + (" | ".join(shown) if shown else "done") + screen
