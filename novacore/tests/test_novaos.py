"""N8: NOVA AI runs NOVA OS itself (novacore.novaos, kernel/src/apps.rs).

Oracles:
- The sentence table, the expected shell lines and the expected QEMU command
  line below are written by hand.
- The fake shell (FakeShell) answers like the kernel's shell, from
  hand-written replies, so the session code is tested without QEMU.
- RealNovaOSTests boots the real NOVA OS disk in QEMU (build/nova.hdd, or
  NOVA_OS_IMAGE) and drives every app over its serial line. Its calculator
  answers are checked against `oracle_eval` below, an evaluator written here
  from the rules in apps.rs's doc comment, not from its code; its local time
  is checked against this computer's clock. It is skipped, loudly, where QEMU
  or the disk is missing; CI builds the disk first and runs it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import random
import re
import shutil
import tempfile
import time
import unittest

from novacore import novaos
from novacore.assistant import Assistant
from novacore.capabilities import CATALOGUE, CapabilityBroker
from novacore.companion import Companion
from novacore.config import ConfigError, ConversationConfig, DesktopConfig, NOT_FOR_MCP, _desktop_config
from novacore.desktop import NOVA_OS_ACTIONS, DesktopBridge
from novacore.memory import MemoryStore
from novacore.novaos import NovaOS, Reply, check_line, command_line, nova_command, parse_reply, spoken_sum

from test_pccontrol import Silent

REPO = Path(__file__).resolve().parents[2]
IMAGE = Path(os.environ.get("NOVA_OS_IMAGE", REPO / "build" / "nova.hdd"))


# --- a fake NOVA OS shell -----------------------------------------------------------


class _Stdin:
    def __init__(self, shell: "FakeShell") -> None:
        self.shell = shell
        self.pending = b""

    def write(self, data: bytes) -> int:
        self.shell.typed.append(data)
        self.pending += data
        while b"\r" in self.pending:
            line, self.pending = self.pending.split(b"\r", 1)
            self.shell.answer(line.decode("ascii"))
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


class FakeShell:
    """Stands in for subprocess.Popen(qemu ...): prints a boot banner and a
    prompt, then answers each typed line from `replies` like the kernel does
    (echo, CR CR LF line ends, then `nova> `)."""

    def __init__(self, replies: dict[str, list[str]], boot: bool = True) -> None:
        self.replies = replies
        self.typed: list[bytes] = []
        self.argv: list[str] = []
        self.stdout = None
        self.stdin = _Stdin(self)
        self._dead = False
        self.boot = boot

    def __call__(self, argv, **kwargs):  # the popen stand-in
        self.argv = list(argv)
        self.kwargs = kwargs
        # The pipe exists once the shell is started: a shell that never is leaves nothing open.
        read_fd, self._write_fd = os.pipe()
        self.stdout = os.fdopen(read_fd, "rb")
        if self.boot:
            self._out(b"NOVA_BOOT_OK\r\nNOVA Nucleus K3 console. Type `help`.\r\r\nnova> ")
        return self

    def _out(self, data: bytes) -> None:
        os.write(self._write_fd, data)

    def answer(self, line: str) -> None:
        body = "".join(f"{text}\r\r\n" for text in self.replies.get(line, [f"unknown command: {line} (try help)"]))
        self._out(f"{line}\r\r\n".encode() + body.encode() + b"nova> ")

    def announce(self, text: str) -> None:
        self._out(f"\r\r\n{text}\r\r\nnova> ".encode())

    def poll(self):
        return 0 if self._dead else None

    def kill(self) -> None:
        if not self._dead:
            self._dead = True
            os.close(self._write_fd)

    def wait(self, timeout=None):
        return 0


def _which(name: str) -> str:
    return "/usr/bin/" + name


# --- sentences -------------------------------------------------------------------------


class SentenceTests(unittest.TestCase):
    def test_sentence_table(self) -> None:
        table = {
            "open notes in nova os": ("nova_os.open", {"app": "notes"}),
            "Show the settings screen": ("nova_os.open", {"app": "settings"}),
            "start NOVA OS": ("nova_os.open", {"app": "home"}),
            "Nova, add a note buy milk": ("nova_os.note_add", {"text": "buy milk"}),
            "note down call Jyoti at 6": ("nova_os.note_add", {"text": "call Jyoti at 6"}),
            "delete note 2": ("nova_os.note_delete", {"number": 2}),
            "remove note three": ("nova_os.note_delete", {"number": 3}),
            "clear my notes in nova": ("nova_os.notes_clear", {}),
            "what are my notes?": ("nova_os.open", {"app": "notes"}),
            "calculate 12 times 3 plus 4": ("nova_os.calc", {"expression": "12*3+4"}),
            "what is 100 divided by 7": ("nova_os.calc", {"expression": "100/7"}),
            "what's (2+3)*4": ("nova_os.calc", {"expression": "(2+3)*4"}),
            "set my name to Hulk": ("nova_os.set", {"setting": "name", "value": "Hulk"}),
            "call me Surya": ("nova_os.set", {"setting": "name", "value": "Surya"}),
            "set the time zone to +5:30": ("nova_os.set", {"setting": "tz", "value": "+05:30"}),
            "set timezone to -8": ("nova_os.set", {"setting": "tz", "value": "-08:00"}),
            "set a timer for 2 minutes": ("nova_os.timer", {"seconds": 120}),
            "start a timer for ninety seconds": ("nova_os.timer", {"seconds": 90}),
            "stop the timer": ("nova_os.timer", {"seconds": 0}),
            "what's the time in nova os": ("nova_os.info", {"what": "time"}),
            "what is the memory on nova": ("nova_os.info", {"what": "memory"}),
            "what's running in nova": ("nova_os.info", {"what": "tasks"}),
            "what apps does nova os have": ("nova_os.info", {"what": "apps"}),
            "shut down nova os": ("nova_os.stop", {}),
        }
        for sentence, expected in table.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, nova_command(sentence))

    def test_other_sentences_are_left_alone(self) -> None:
        for sentence in (
            "what's the weather",
            "open spotify",
            "open notepad",
            "what is love",
            "what time is it",
            "how is my pc doing",
            "calculate my taxes",
            "remind me in 10 minutes to stretch",
            "delete note ²",  # isdigit, but not a number int() takes
            "open the notes",  # no NOVA OS in it: could be any notes app
        ):
            with self.subTest(sentence=sentence):
                self.assertIsNone(nova_command(sentence))

    def test_spoken_sums(self) -> None:
        self.assertEqual("7*6", spoken_sum("7 times 6"))
        self.assertEqual("10-4/2", spoken_sum("10 minus 4 divided by 2"))
        self.assertEqual("9%4", spoken_sum("9 mod 4"))
        self.assertIsNone(spoken_sum("the meaning of life"))
        self.assertIsNone(spoken_sum("2; halt"))


# --- the typed line --------------------------------------------------------------------


class LineTests(unittest.TestCase):
    def test_lines_built_from_arguments(self) -> None:
        self.assertEqual("notes", command_line("nova_os.open", {"app": "notes"}))
        self.assertEqual("mem", command_line("nova_os.info", {"what": "memory"}))
        self.assertEqual("ver", command_line("nova_os.info", {"what": "version"}))
        self.assertEqual("note add buy milk", command_line("nova_os.note_add", {"text": "buy milk"}))
        self.assertEqual("note del 3", command_line("nova_os.note_delete", {"number": 3}))
        self.assertEqual("note clear", command_line("nova_os.notes_clear", {}))
        self.assertEqual("calc (1+2)*3", command_line("nova_os.calc", {"expression": "(1+2)*3"}))
        self.assertEqual("set tz +05:30", command_line("nova_os.set", {"setting": "tz", "value": "+05:30"}))
        self.assertEqual("timer 90", command_line("nova_os.timer", {"seconds": 90}))
        self.assertEqual("timer stop", command_line("nova_os.timer", {"seconds": 0}))

    def test_hostile_input_never_becomes_a_second_command(self) -> None:
        with self.assertRaises(ValueError):
            command_line("nova_os.calc", {"expression": "1+1\rhalt"})
        with self.assertRaises(ValueError):
            command_line("nova_os.calc", {"expression": "1; reboot"})
        with self.assertRaises(ValueError):
            command_line("nova_os.set", {"setting": "tz", "value": "5:30 reboot"})
        self.assertIsNotNone(check_line("note add x\rhalt"))
        self.assertIsNotNone(check_line("note add x\nreboot"))
        self.assertIsNotNone(check_line("x" * 96))
        self.assertIsNotNone(check_line(""))
        self.assertIsNone(check_line("x" * 95))

    def test_qemu_command_line_is_fixed(self) -> None:
        self.assertEqual(
            (
                "/usr/bin/qemu-system-x86_64",
                "-drive", "format=raw,file=/disk/nova.hdd,if=ide",
                "-serial", "stdio",
                "-display", "none",
                "-monitor", "none",
                "-nic", "none",
                "-no-reboot",
                "-rtc", "base=utc",
                "-m", "256M",
            ),
            novaos.qemu_argv("/usr/bin/qemu-system-x86_64", Path("/disk/nova.hdd")),
        )


class ReplyTests(unittest.TestCase):
    def test_echo_screen_and_lines(self) -> None:
        raw = b"note add milk\r\r\n== Notes ==\r\nnote added: 1\r\r\nnotes: 1\r\r\nnote 1: milk\r\r\n"
        self.assertEqual(
            Reply("Notes", ("note added: 1", "notes: 1", "note 1: milk"), ()), parse_reply(raw, "note add milk")
        )

    def test_background_line_is_an_event(self) -> None:
        raw = b"calc 1+1\r\r\ntimer: done (5 s)\r\r\n== Calculator ==\r\n1+1\r\r\ncalc: 2\r\r\n"
        reply = parse_reply(raw, "calc 1+1")
        self.assertEqual(("timer: done (5 s)",), reply.events)
        self.assertEqual("Calculator", reply.screen)
        self.assertEqual(("1+1", "calc: 2"), reply.lines)

    def test_errors_are_failures(self) -> None:
        for line in (
            "calc error: divide by zero",
            "calc: nothing to work out (calc 12*(3+4))",
            "note: notes are full (20); delete one first",
            "set: a name is 1 to 24 plain characters",
            "timer: give whole seconds from 1 to 3600 (timer 90)",
            "unknown command: frob (try help)",
        ):
            ok, message = novaos.describe_reply("nova_os.calc", {"expression": "1"}, Reply(None, (line,), ()))
            self.assertFalse(ok, line)
            self.assertIn(line, message)
        for line in ("note added: 2", "set: tz saved", "timer: started 5 s", "calc: -3", "note 1: set: x"):
            self.assertIsNone(novaos.problem_line(Reply(None, (line,), ())), line)


# --- the session, against the fake shell ----------------------------------------------


class SessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.image = Path(self.tmp.name) / "nova.hdd"
        self.image.write_bytes(b"\0" * 512)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def session(self, shell: FakeShell) -> NovaOS:
        return NovaOS(self.image, popen=shell, which=_which, boot_seconds=5, command_seconds=2)

    def test_boots_once_then_types_one_line_per_command(self) -> None:
        shell = FakeShell({"calc 6*7": ["== Calculator ==", "6*7", "calc: 42"]})
        nova = self.session(shell)
        self.assertEqual(Reply("Calculator", ("6*7", "calc: 42"), ()), nova.run("calc 6*7"))
        self.assertEqual(Reply("Calculator", ("6*7", "calc: 42"), ()), nova.run("calc 6*7"))
        self.assertEqual([b"calc 6*7\r", b"calc 6*7\r"], shell.typed)
        self.assertEqual("/usr/bin/qemu-system-x86_64", shell.argv[0])
        self.assertNotIn("shell", shell.kwargs)
        nova.stop()

    def test_a_timer_between_commands_is_reported(self) -> None:
        shell = FakeShell({"apps": ["apps: notes calc settings timer"]})
        nova = self.session(shell)
        nova.run("apps")
        shell.announce("timer: done (3 s)")
        time.sleep(0.2)
        nova.run("apps")
        self.assertEqual(["timer: done (3 s)"], nova.take_events())
        nova.stop()

    def test_no_prompt_is_an_error_not_a_hang(self) -> None:
        nova = NovaOS(self.image, popen=FakeShell({}, boot=False), which=_which, boot_seconds=0.5)
        with self.assertRaises(novaos.NovaOSError):
            nova.run("apps")
        self.assertFalse(nova.running)

    def test_missing_disk_or_qemu(self) -> None:
        with self.assertRaisesRegex(novaos.NovaOSError, "does not exist"):
            NovaOS(Path(self.tmp.name) / "missing.hdd", popen=FakeShell({}), which=_which).run("apps")
        with self.assertRaisesRegex(novaos.NovaOSError, "QEMU"):
            NovaOS(self.image, popen=FakeShell({}), which=lambda name: None).run("apps")

    def test_bad_line_is_refused_before_booting(self) -> None:
        shell = FakeShell({})
        with self.assertRaises(ValueError):
            self.session(shell).run("calc 1\rhalt")
        self.assertEqual([], shell.argv)


# --- the bridge, the broker and the assistant ------------------------------------------


REPLIES = {
    "note add buy milk": ["== Notes ==", "note added: 1", "notes: 1", "note 1: buy milk"],
    "note del 1": ["== Notes ==", "note deleted: 1", "notes: 0"],
    "calc 12*3+4": ["== Calculator ==", "12*3+4", "calc: 40"],
    "set name Hulk": ["== Settings ==", "set: name saved", "name: Hulk", "tz: (not set)"],
    "home": ["== NOVA OS - Home ==", "Hello, Hulk.", "apps: notes calc settings timer"],
}


class BridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.image = self.base / "nova.hdd"
        self.image.write_bytes(b"\0" * 512)
        self.shell = FakeShell(REPLIES)
        self.nova = NovaOS(self.image, popen=self.shell, which=_which, boot_seconds=5, command_seconds=2)
        config = DesktopConfig(apps={}, folders=(), confirm_all_actions=False)
        self.bridge = DesktopBridge(config, None, memory=None, use_host_ui=False, nova_os=self.nova)
        self.broker = CapabilityBroker(self.base / "events.jsonl", self.bridge)

    def tearDown(self) -> None:
        self.nova.stop()
        self.tmp.cleanup()

    def test_actions_exist_only_with_nova_os(self) -> None:
        self.assertTrue(set(NOVA_OS_ACTIONS) <= self.bridge.available())
        plain = DesktopBridge(DesktopConfig(apps={}, folders=(), confirm_all_actions=False), None, use_host_ui=False)
        self.assertFalse(set(NOVA_OS_ACTIONS) & plain.available())
        for name in NOVA_OS_ACTIONS:
            self.assertEqual("desktop", CATALOGUE[name].bridge)
            self.assertIn(name, {spec.name for spec in self.bridge.action_specs()})

    def test_deleting_and_stopping_wait_for_a_yes(self) -> None:
        for name, arguments in (("nova_os.note_delete", {"number": 1}), ("nova_os.notes_clear", {}), ("nova_os.stop", {})):
            self.assertEqual("confirmation_required", self.broker.request(name, arguments).state, name)
            self.assertIn(name, NOT_FOR_MCP)
        self.assertEqual([], self.shell.typed)
        self.assertEqual("done", self.broker.request("nova_os.note_delete", {"number": 1}, owner_confirmed=True).state)
        self.assertEqual([b"note del 1\r"], self.shell.typed)

    def test_results_in_plain_words(self) -> None:
        first = self.broker.request("nova_os.note_add", {"text": "buy milk"})
        self.assertEqual("done", first.state)
        self.assertEqual("Started NOVA OS. Added the note. NOVA OS notes: 1. buy milk (on the Notes screen)", first.message)
        calc = self.broker.request("nova_os.calc", {"expression": "12*3+4"})
        self.assertEqual("12*3+4 = 40 (on the Calculator screen)", calc.message)

    def test_arguments_are_checked_before_typing(self) -> None:
        for name, arguments in (
            ("nova_os.note_add", {"text": "x" * 61}),
            ("nova_os.note_add", {"text": "a\rhalt"}),
            ("nova_os.timer", {"seconds": 3601}),
            ("nova_os.set", {"setting": "colour", "value": "red"}),
            ("nova_os.open", {"app": "calc"}),
        ):
            self.assertNotEqual("done", self.broker.request(name, arguments).state, (name, arguments))
        self.assertEqual("failed", self.broker.request("nova_os.calc", {"expression": "1; reboot"}).state)
        self.assertEqual([], self.shell.typed)

    def test_assistant_runs_nova_os_by_sentence_without_a_model(self) -> None:
        chat = Silent()
        companion = Companion(chat, MemoryStore(self.base / "memories.jsonl"), ConversationConfig(history_turns=6, memory_results=3))
        assistant = Assistant(companion, self.broker, None, self.bridge, confirm_all_actions=False)
        self.assertIn("buy milk", assistant.handle("Nova, add a note buy milk"))
        self.assertIn("12*3+4 = 40", assistant.handle("calculate 12 times 3 plus 4"))
        asked = assistant.handle("delete note 1")
        self.assertIn("Type yes", asked)
        self.assertEqual([b"note add buy milk\r", b"calc 12*3+4\r"], self.shell.typed)
        self.assertIn("Deleted note 1", assistant.handle("yes"))
        self.assertEqual([], chat.prompts)

    def test_config_keys(self) -> None:
        config = _desktop_config({"nova_os_image": str(self.image), "nova_os_qemu": "/usr/bin/qemu-system-x86_64"})
        self.assertEqual(self.image, config.nova_os_image)
        for bad in ({"nova_os_image": "build/nova.hdd"}, {"nova_os_qemu": "qemu"}, {"nova_os_image": 3}):
            with self.assertRaises(ConfigError):
                _desktop_config(bad)


# --- the real NOVA OS -------------------------------------------------------------------


I64 = (-(2**63), 2**63 - 1)


def oracle_eval(expr: str) -> int | str:
    """The calculator's rules, written from apps.rs's doc comment: whole numbers,
    + - * / % and brackets, * / % before + -, left to right, unary minus,
    division toward zero, remainder with the left side's sign, and any value
    outside i64 is an error. Returns an int or an error word."""
    tokens = re.findall(r"\d+|[-+*/%()]", expr.replace(" ", ""))
    if "".join(tokens) != expr.replace(" ", ""):
        return "syntax"
    pos = 0

    def fits(v: int) -> int:
        if not I64[0] <= v <= I64[1]:
            raise OverflowError
        return v

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    def atom() -> int:
        t = peek()
        if t == "(":
            take()
            v = total()
            if peek() != ")":
                raise SyntaxError
            take()
            return v
        if t is not None and t.isdigit():
            return fits(int(take()))
        raise SyntaxError

    def unary() -> int:
        if peek() == "-":
            take()
            return fits(-unary())
        return atom()

    def product() -> int:
        v = unary()
        while peek() in ("*", "/", "%"):
            op = take()
            r = unary()
            if op == "*":
                v = fits(v * r)
            elif r == 0:
                raise ZeroDivisionError
            else:
                q = abs(v) // abs(r)
                q = q if (v >= 0) == (r > 0) else -q
                v = fits(q) if op == "/" else fits(v - q * r)
        return v

    def total() -> int:
        v = product()
        while peek() in ("+", "-"):
            op = take()
            r = product()
            v = fits(v + r if op == "+" else v - r)
        return v

    try:
        value = total()
        if pos != len(tokens):
            return "syntax"
        return value
    except ZeroDivisionError:
        return "divide by zero"
    except OverflowError:
        return "number too big"
    except SyntaxError:
        return "syntax"


_ERROR_WORDS = {
    "divide by zero": "divide by zero",
    "number too big": "number too big",
    "syntax": "not a sum I can read",
}


@unittest.skipUnless(IMAGE.is_file() and shutil.which("qemu-system-x86_64"), f"SKIP: needs QEMU and {IMAGE}")
class RealNovaOSTests(unittest.TestCase):
    """Boots the real NOVA OS once and drives every app over its serial line."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.nova = NovaOS(IMAGE)
        cls.nova.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.nova.stop()

    def run_line(self, line: str) -> Reply:
        return self.nova.run(line)

    def test_1_calculator_matches_the_oracle(self) -> None:
        fixed = [
            "12*(3+4)-5", "7/2", "-7/2", "7/-2", "-7%3", "7%-3", "2+3*4", "(2+3)*4", "10-4-3", "100/10/5",
            "-(-5)", "--5", "1/0", "5%0", "9223372036854775807+1", "9223372036854775807",
            "-9223372036854775807-1", "9223372036854775808", "3000000000*4000000000", "2*(3", "2+", "()",
            "((((((1))))))", " 6 * 7 ",
        ]
        rng = random.Random(16)
        made = []
        for _ in range(40):
            parts = [str(rng.randint(0, 999))]
            for _ in range(rng.randint(1, 5)):
                parts.append(rng.choice("+-*/%"))
                parts.append(("-" if rng.random() < 0.2 else "") + str(rng.randint(0, 999)))
            expr = "".join(parts)
            if rng.random() < 0.4:
                expr = f"({expr})*{rng.randint(1, 9)}"
            made.append(expr)
        for expr in fixed + made:
            with self.subTest(expr=expr):
                reply = self.run_line(f"calc {expr}")
                self.assertEqual("Calculator", reply.screen)
                want = oracle_eval(expr)
                got = reply.lines[-1]
                if isinstance(want, int):
                    self.assertEqual(f"calc: {want}", got)
                else:
                    self.assertEqual(f"calc error: {_ERROR_WORDS[want]}", got)

    def test_2_notes_app(self) -> None:
        self.run_line("note clear")
        self.assertEqual(("notes cleared", "notes: 0"), self.run_line("note clear").lines)
        self.assertEqual("Notes", self.run_line("note add buy milk").screen)
        self.run_line("note add call Jyoti at 6")
        self.assertEqual(
            ("notes: 2", "note 1: buy milk", "note 2: call Jyoti at 6", "  note add TEXT | note del N | note clear | home"),
            self.run_line("notes").lines,
        )
        self.assertEqual(("note deleted: 1", "notes: 1", "note 1: call Jyoti at 6"), self.run_line("note del 1").lines)
        self.assertIn("no note with that number", self.run_line("note del 5").lines[0])
        self.assertIn("too long", self.run_line("note add " + "x" * 61).lines[0])
        self.assertEqual("note added: 2", self.run_line("note add " + "y" * 60).lines[0])
        self.run_line("note clear")
        for i in range(20):
            self.assertEqual(f"note added: {i + 1}", self.run_line(f"note add n{i + 1}").lines[0])
        self.assertIn("full", self.run_line("note add one more").lines[0])
        self.assertEqual("notes: 20", self.run_line("notes").lines[0])
        self.run_line("note clear")

    def test_3_settings_and_local_time(self) -> None:
        reply = self.run_line("set name Hulk")
        self.assertEqual("Settings", reply.screen)
        self.assertEqual(("set: name saved", "name: Hulk"), reply.lines[:2])
        self.assertIn("1 to 24", self.run_line("set name " + "z" * 25).lines[0])
        for bad in ("+5:30", "+05:20", "+15:00", "-12:15", "05:30"):
            self.assertTrue(self.run_line(f"set tz {bad}").lines[0].startswith("set: tz is"), bad)
        self.assertEqual("tz: +05:30", self.run_line("set tz +05:30").lines[-1])
        before = datetime.now(timezone.utc)
        lines = self.run_line("time").lines
        after = datetime.now(timezone.utc)
        utc = datetime.strptime(lines[0], "utc: %Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        self.assertLessEqual(before - timedelta(seconds=5), utc)
        self.assertLessEqual(utc, after + timedelta(seconds=5))
        local = utc + timedelta(hours=5, minutes=30)
        expected = f"local: {local:%H:%M:%S} (+05:30)" + (" next day" if local.date() > utc.date() else "")
        self.assertEqual(expected, lines[1])
        home = self.run_line("home")
        self.assertEqual("NOVA OS - Home", home.screen)
        self.assertEqual("Hello, Hulk.", home.lines[0])

    def test_4_timer_runs_while_other_apps_are_used(self) -> None:
        self.nova.take_events()
        self.assertEqual(("timer: started 3 s",), self.run_line("timer 3").lines)
        self.assertTrue(self.run_line("tasks").lines[0].startswith("tasks: shell, timer ("))
        start = time.monotonic()
        while time.monotonic() - start < 15 and not self.nova.events:
            self.run_line("calc 2+2")
            time.sleep(0.5)
        self.assertEqual(["timer: done (3 s)"], self.nova.take_events())
        self.assertLess(time.monotonic() - start, 6)
        self.assertEqual(("tasks: shell",), self.run_line("tasks").lines)
        self.assertIn("1 to 3600", self.run_line("timer 0").lines[0])
        self.assertEqual(("timer: none running",), self.run_line("timer stop").lines)

    def test_5_unknown_and_apps(self) -> None:
        self.assertEqual(("apps: notes calc settings timer",), self.run_line("apps").lines)
        self.assertEqual(("unknown command: frob (try help)",), self.run_line("frob").lines)

    def test_6_assistant_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            config = DesktopConfig(apps={}, folders=(), confirm_all_actions=False)
            bridge = DesktopBridge(config, None, use_host_ui=False, nova_os=self.nova)
            broker = CapabilityBroker(base / "events.jsonl", bridge)
            chat = Silent()
            companion = Companion(chat, MemoryStore(base / "m.jsonl"), ConversationConfig(history_turns=6, memory_results=3))
            assistant = Assistant(companion, broker, None, bridge, confirm_all_actions=False)
            self.assertEqual("12*3+4 = 40 (on the Calculator screen)", assistant.handle("calculate 12 times 3 plus 4"))
            self.assertIn("1. buy bread", assistant.handle("Nova, add a note buy bread"))
            self.assertIn("Type yes", assistant.handle("clear my notes in nova os"))
            self.assertIn("Cleared every note", assistant.handle("yes"))
            self.assertIn("name: Hulk", assistant.handle("call me Hulk"))
            self.assertEqual([], chat.prompts)


if __name__ == "__main__":
    unittest.main()
