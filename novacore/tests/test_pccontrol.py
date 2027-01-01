"""N7: PC control (system.info, volume.set, web.open, apps.close, temp.clean)
and the quick commands.

Oracles:
- Memory and disk read from this computer are compared with procps `free -b`
  and coreutils `df -B1`, programs that share no code with pccontrol.py.
- The /proc and /sys readers are fed a hand-written tree; the expected
  sentence is written here by hand from the numbers (8,000,000 kB is
  8,192,000,000 bytes, 8.2 GB; 7384 seconds is 2 h 3 min).
- apps.close is run against real processes: a copy of /bin/sleep listed as an
  app must end by SIGTERM (return code -15, as subprocess documents), while
  a plain /bin/sleep and a copy run by another user keep running.
- temp.clean runs on a real folder tree with old and new files, links that
  point outside, a linked folder, a pipe and a file owned by another user.
- The pactl argv is written from pactl(1): `set-sink-volume @DEFAULT_SINK@ 40%`.
- The quick-command table below is written by hand, not taken from the code.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from novacore.assistant import Assistant
from novacore.capabilities import CATALOGUE, CapabilityBroker, Risk
from novacore.companion import Companion
from novacore.config import ConfigError, ConversationConfig, DesktopConfig, _desktop_config, _mcp_config
from novacore.desktop import DesktopBridge, LinuxPlatform
from novacore.memory import MemoryStore
from novacore import pccontrol
from novacore.pccontrol import SystemInfo, format_info, quick_command

from test_desktop import FakePlatform, _events


class PcFake(FakePlatform):
    def __init__(self, fail: str | None = None, running: int = 1) -> None:
        super().__init__(fail)
        self.running_count = running

    def set_volume(self, level: int) -> None:
        self._record("set_volume", level)

    def running(self, program: str) -> int:
        return self.running_count

    def close(self, program: str) -> int:
        self._record("close", program)
        return self.running_count


INFO = SystemInfo(4, 0.52, 8_192_000_000, 2_048_000_000, 476_000_000_000, 120_000_000_000, 81, "charging", 7384.5)
INFO_TEXT = (
    "CPU: 4 cores, load 0.52 over the last minute. Memory: 6.1 GB of 8.2 GB in use (75%). "
    "Disk: 120.0 GB free of 476.0 GB. Battery: 81%, charging. Up for 2 h 3 min."
)

APPS = {"notepad": ("/usr/bin/notepad",), "spotify": ("/usr/bin/spotify",)}
SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "spotify": "https://open.spotify.com"}
ALL = frozenset({"system.info", "volume.set", "web.open", "apps.close", "temp.clean"})

# Written by hand: the words, and what they must ask for (None: not a quick command).
QUICK = [
    ("set the volume to 40", ("volume.set", {"level": 40})),
    ("Nova, volume 75%", ("volume.set", {"level": 75})),
    ("hey nova set volume to 0 please", ("volume.set", {"level": 0})),
    ("change the volume to 100 percent.", ("volume.set", {"level": 100})),
    ("set the volume to 150", None),
    ("how is my pc doing", ("system.info", {})),
    ("How's my laptop?", ("system.info", {})),
    ("system status", ("system.info", {})),
    ("battery level", ("system.info", {})),
    ("how much battery is left", ("system.info", {})),
    ("clean my temp files", ("temp.clean", {})),
    ("can you clear the junk files", ("temp.clean", {})),
    ("free up some disk space", ("temp.clean", {})),
    ("close notepad", ("apps.close", {"app": "notepad"})),
    ("quit the spotify app", ("apps.close", {"app": "spotify"})),
    ("close chrome", None),  # not a listed app
    ("open youtube", ("web.open", {"site": "youtube"})),
    ("go to gmail for me", ("web.open", {"site": "gmail"})),
    ("open the youtube website", ("web.open", {"site": "youtube"})),
    ("open spotify", None),  # an app of that name exists: left to apps.open
    ("open facebook", None),  # not a listed site
    # Conversation that must stay conversation.
    ("i want to close my eyes for a bit", None),
    ("the volume of a sphere is four thirds pi r cubed", None),
    ("how is my mom doing", None),
    ("my battery died yesterday", None),
    ("what is a temp file", None),
    ("close the door", None),
    ("", None),
]


class QuickCommandTests(unittest.TestCase):
    def test_the_hand_written_table(self) -> None:
        for words, expected in QUICK:
            with self.subTest(words=words):
                self.assertEqual(expected, quick_command(words, ALL, APPS, SITES))

    def test_nothing_comes_out_for_an_action_that_is_not_available(self) -> None:
        for words, expected in QUICK:
            if expected is None:
                continue
            with self.subTest(words=words):
                available = ALL - {expected[0]}
                self.assertIsNone(quick_command(words, available, APPS, SITES))


class InfoTests(unittest.TestCase):
    def test_the_sentence_from_hand_written_numbers(self) -> None:
        self.assertEqual(INFO_TEXT, format_info(INFO))

    def test_unknown_parts_are_said_to_be_unknown(self) -> None:
        text = format_info(SystemInfo(None, None, None, None, None, None, None, None, None))
        self.assertEqual("Memory: not known. Battery: none found (a desktop, or not readable).", text)

    def test_a_known_total_is_said_even_when_the_free_amount_is_not(self) -> None:
        # Kernels before 3.14 have MemTotal but no MemAvailable in /proc/meminfo.
        text = format_info(SystemInfo(None, None, 8_000_000_000, None, None, None, None, None, None))
        self.assertEqual("Memory: 8.0 GB total, in use not known. Battery: none found (a desktop, or not readable).", text)

    def test_the_linux_reader_on_a_hand_written_tree(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            base = Path(name)
            proc, sysfs = base / "proc", base / "sys" / "class" / "power_supply"
            proc.mkdir()
            (proc / "meminfo").write_text("MemTotal:        8000000 kB\nMemFree:  100 kB\nMemAvailable:    2000000 kB\n")
            (proc / "loadavg").write_text("0.52 0.40 0.30 1/200 999\n")
            (proc / "uptime").write_text("7384.50 12000.00\n")
            for supply, kind in (("AC", "Mains"), ("A-mouse", "Battery"), ("BAT0", "Battery")):
                (sysfs / supply).mkdir(parents=True)
                (sysfs / supply / "type").write_text(kind + "\n")
            (sysfs / "A-mouse" / "scope").write_text("Device\n")
            (sysfs / "A-mouse" / "capacity").write_text("7\n")
            (sysfs / "BAT0" / "capacity").write_text("81\n")
            (sysfs / "BAT0" / "status").write_text("Charging\n")
            info = pccontrol.read_linux_info(proc, base / "sys", home=base)
        self.assertEqual(8_192_000_000, info.memory_total)
        self.assertEqual(2_048_000_000, info.memory_available)
        self.assertEqual(0.52, info.load_1min)
        self.assertEqual(7384.5, info.uptime_seconds)
        self.assertEqual((81, "charging"), (info.battery_percent, info.battery_state))

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("free") and shutil.which("df"), "needs Linux, free and df")
    def test_this_computer_agrees_with_free_and_df(self) -> None:
        info = pccontrol.read_linux_info()
        free = subprocess.run(["free", "-b"], capture_output=True, text=True, check=True).stdout.splitlines()
        memory_row = next(row for row in free if row.startswith("Mem:"))
        self.assertEqual(int(memory_row.split()[1]), info.memory_total)
        df = subprocess.run(["df", "-B1", "--output=size", str(Path.home())], capture_output=True, text=True, check=True)
        self.assertEqual(int(df.stdout.split()[-1]), info.disk_total)


class BridgeBase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.temp = self.base / "tmp"
        self.temp.mkdir()
        self.events = self.base / "events.jsonl"
        self.platform = PcFake()

    def bridge(self, pc_control: bool = True, sites: dict | None = None, apps: dict | None = None,
               platform: object | None = None) -> DesktopBridge:
        config = DesktopConfig(
            apps=APPS if apps is None else apps, folders=(), confirm_all_actions=False,
            pc_control=pc_control, sites=SITES if sites is None else sites,
        )
        return DesktopBridge(
            config, platform if platform is not None else self.platform,  # type: ignore[arg-type]
            memory=None, info_reader=lambda: INFO, temp_root=self.temp,
        )


class BridgeTests(BridgeBase):
    def test_off_unless_the_owner_turns_it_on(self) -> None:
        self.assertEqual(set(), ALL & self.bridge(pc_control=False).available())
        self.assertEqual(ALL, ALL & self.bridge().available())

    def test_closing_and_cleaning_always_wait_for_a_yes(self) -> None:
        for name in ("apps.close", "temp.clean"):
            self.assertTrue(CATALOGUE[name].requires_confirmation, name)
            self.assertEqual(Risk.HIGH, CATALOGUE[name].risk)
        broker = CapabilityBroker(self.events, self.bridge())
        self.assertEqual("confirmation_required", broker.request("apps.close", {"app": "notepad"}).state)
        self.assertEqual([], self.platform.calls)
        done = broker.request("apps.close", {"app": "notepad"}, owner_confirmed=True)
        self.assertEqual("done", done.state, done.message)
        self.assertEqual([("close", "/usr/bin/notepad")], self.platform.calls)

    def test_system_info_and_volume(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        self.assertEqual(INFO_TEXT, broker.request("system.info", {}).message)
        self.assertEqual("done", broker.request("volume.set", {"level": 40}).state)
        self.assertEqual([("set_volume", 40)], self.platform.calls)
        for level in (101, -1, "40", True):
            self.assertNotEqual("done", broker.request("volume.set", {"level": level}).state, level)
        self.assertEqual([("set_volume", 40)], self.platform.calls)
        # The broker records what ran; a refused argument is denied before that.
        self.assertEqual(["system.info", "volume.set"], [event["capability"]["name"] for event in _events(self.events)])

    def test_web_open_opens_only_listed_sites(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        self.assertEqual("done", broker.request("web.open", {"site": "youtube"}).state)
        self.assertNotEqual("done", broker.request("web.open", {"site": "https://evil.example"}).state)
        self.assertEqual([("open_uri", "https://www.youtube.com")], self.platform.calls)

    def test_the_close_line_says_how_many_are_running(self) -> None:
        self.platform.running_count = 2
        line = self.bridge().describe("apps.close", {"app": "notepad"})
        self.assertEqual('close the application "notepad" (2 running; unsaved work in it may be lost)', line)
        self.platform.running_count = 0
        self.assertIn("does not seem to be running", self.bridge().describe("apps.close", {"app": "notepad"}))

    def test_linux_volume_argv(self) -> None:
        calls = []

        def run(argv, **_):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        LinuxPlatform(which=lambda name: f"/usr/bin/{name}", run=run).set_volume(40)
        self.assertEqual([["/usr/bin/pactl", "set-sink-volume", "@DEFAULT_SINK@", "40%"]], calls)


def _age(path: Path, days: float) -> None:
    moment = time.time() - days * 86400
    os.utime(path, (moment, moment), follow_symlinks=False)


@unittest.skipUnless(sys.platform.startswith("linux"), "the tree uses links, a pipe and file owners")
class TempCleanTests(BridgeBase):
    def setUp(self) -> None:
        super().setUp()
        outside = self.base / "outside"
        outside.mkdir()
        self.outside_old = outside / "keep.bin"
        self.outside_old.write_bytes(b"x" * 1000)
        _age(self.outside_old, 5)
        self.old = self.temp / "old.log"
        self.old.write_bytes(b"x" * 1_500_000)
        _age(self.old, 2)
        (self.temp / "sub").mkdir()
        self.old_sub = self.temp / "sub" / "cache.dat"
        self.old_sub.write_bytes(b"x" * 500_000)
        _age(self.old_sub, 3)
        self.new = self.temp / "new.log"
        self.new.write_bytes(b"x" * 10)
        self.link = self.temp / "link.bin"
        os.symlink(self.outside_old, self.link)
        _age(self.link, 5)
        os.symlink(outside, self.temp / "linked_dir")
        self.pipe = self.temp / "pipe"
        os.mkfifo(self.pipe)
        _age(self.pipe, 5)
        # Only root can give a file to another user; elsewhere the file is left out.
        self.others = self.temp / "someone_else.tmp"
        self.other_owner = os.getuid() == 0
        if self.other_owner:
            self.others.write_bytes(b"x")
            _age(self.others, 5)
            os.chown(self.others, 65534, 65534)

    def test_the_offer_shows_count_and_size_and_deletes_nothing(self) -> None:
        line = self.bridge().describe("temp.clean", {})
        self.assertEqual(f"delete 2 of your files (2.0 MB) older than a day from {self.temp}", line)
        broker = CapabilityBroker(self.events, self.bridge())
        self.assertEqual("confirmation_required", broker.request("temp.clean", {}).state)
        self.assertTrue(self.old.exists() and self.old_sub.exists())

    def test_only_the_owners_old_regular_files_inside_go(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        result = broker.request("temp.clean", {}, owner_confirmed=True)
        self.assertEqual("done", result.state, result.message)
        self.assertEqual("Deleted 2 old temp files, 2.0 MB freed.", result.message)
        self.assertFalse(self.old.exists())
        self.assertFalse(self.old_sub.exists())
        for kept in (self.new, self.outside_old, self.pipe, self.temp / "linked_dir", self.temp / "sub"):
            self.assertTrue(os.path.lexists(kept), kept)
        self.assertTrue(os.path.islink(self.link))
        if self.other_owner:
            self.assertTrue(self.others.exists())

    def test_a_file_swapped_for_a_link_after_the_scan_is_skipped(self) -> None:
        scan = pccontrol.scan_temp(self.temp)
        self.assertIn(str(self.old), scan.files)
        self.old.unlink()
        os.symlink(self.outside_old, self.old)
        _age(self.old, 5)
        deleted, _, skipped = pccontrol.clean_temp(self.temp, scan)
        self.assertEqual((1, 1), (deleted, skipped))
        self.assertTrue(self.outside_old.exists())

    def test_a_folder_swapped_for_a_link_after_the_scan_is_skipped(self) -> None:
        # Same file name, old, regular and ours, but now outside the temp folder.
        scan = pccontrol.scan_temp(self.temp)
        self.assertIn(str(self.old_sub), scan.files)
        victim = self.outside_old.parent / "cache.dat"
        victim.write_bytes(b"x")
        _age(victim, 5)
        self.old_sub.unlink()
        (self.temp / "sub").rmdir()
        os.symlink(self.outside_old.parent, self.temp / "sub")
        deleted, _, skipped = pccontrol.clean_temp(self.temp, scan)
        self.assertEqual((1, 1), (deleted, skipped))
        self.assertTrue(victim.exists())

    def test_a_whole_drive_is_never_the_temp_folder(self) -> None:
        bridge = DesktopBridge(
            DesktopConfig(apps={}, folders=(), confirm_all_actions=False, pc_control=True),
            self.platform, memory=None, info_reader=lambda: INFO, temp_root=Path("/"),
        )
        self.assertNotIn("temp.clean", bridge.available())


SLEEP = shutil.which("sleep")
# A listed "app" that is a script: the kernel names its process after the
# script file (/proc/PID/comm), while its executable is the Python interpreter.
# (A copy of /bin/sleep is not used: on some systems sleep is a multi-call
# program that refuses to run under another name.)
SLEEPER = "#!" + os.path.realpath(sys.executable) + "\nimport time\ntime.sleep(300)\n"
QUITTER = "#!" + os.path.realpath(sys.executable) + "\nraise SystemExit(0)\n"


@unittest.skipUnless(sys.platform.startswith("linux") and SLEEP, "needs Linux /proc and sleep")
class CloseRealProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        os.chmod(base, 0o755)
        self.program = base / "novasleeper"
        self.program.write_text(SLEEPER)
        os.chmod(self.program, 0o755)
        self.events = base / "events.jsonl"
        self.children: list[subprocess.Popen] = []

    def start(self, argv: list[str], **options: object) -> subprocess.Popen:
        child = subprocess.Popen(argv, **options)
        self.children.append(child)
        self.addCleanup(self._stop, child)
        return child

    @staticmethod
    def _stop(child: subprocess.Popen) -> None:
        if child.poll() is None:
            child.kill()
        child.wait()

    def test_only_the_listed_program_of_this_user_is_asked_to_quit(self) -> None:
        listed = self.start([str(self.program), "300"])
        plain = self.start([SLEEP, "300"])
        foreign = None
        if os.getuid() == 0:
            foreign = self.start([str(self.program), "300"], user=65534)
        time.sleep(0.3)
        config = DesktopConfig(apps={"sleeper": (str(self.program), "300")}, folders=(),
                               confirm_all_actions=False, pc_control=True)
        bridge = DesktopBridge(config, LinuxPlatform(), memory=None, info_reader=lambda: INFO)
        self.assertIn("(1 running;", bridge.describe("apps.close", {"app": "sleeper"}))
        broker = CapabilityBroker(self.events, bridge)
        result = broker.request("apps.close", {"app": "sleeper"}, owner_confirmed=True)
        self.assertEqual("done", result.state, result.message)
        self.assertEqual(-signal.SIGTERM, listed.wait(timeout=5))
        self.assertIsNone(plain.poll())
        if foreign is not None:
            self.assertIsNone(foreign.poll())
        again = broker.request("apps.close", {"app": "sleeper"}, owner_confirmed=True)
        self.assertEqual('"sleeper" is not running; nothing was closed.', again.message)

    def test_a_program_that_already_exited_is_not_running(self) -> None:
        program = self.program.with_name("novaquitter")
        program.write_text(QUITTER)
        os.chmod(program, 0o755)
        child = subprocess.Popen([str(program)])
        self.addCleanup(child.wait)
        for _ in range(100):  # until it has exited, unread by us: a zombie
            if Path(f"/proc/{child.pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z":
                break
            time.sleep(0.05)
        else:
            self.fail("the quitting program did not exit")
        config = DesktopConfig(apps={"quitter": (str(program),)}, folders=(),
                               confirm_all_actions=False, pc_control=True)
        bridge = DesktopBridge(config, LinuxPlatform(), memory=None, info_reader=lambda: INFO)
        self.assertIn("does not seem to be running", bridge.describe("apps.close", {"app": "quitter"}))


class Silent:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return "chat answer"


class AssistantQuickTests(BridgeBase):
    def assistant(self, pc_control: bool = True, confirm_all: bool = False) -> tuple[Assistant, Silent]:
        chat = Silent()
        memory = MemoryStore(self.base / "memories.jsonl")
        companion = Companion(chat, memory, ConversationConfig(history_turns=6, memory_results=3))
        bridge = self.bridge(pc_control=pc_control)
        broker = CapabilityBroker(self.events, bridge)
        return Assistant(companion, broker, None, bridge, confirm_all_actions=confirm_all), chat

    def test_a_quick_command_runs_without_any_model(self) -> None:
        assistant, chat = self.assistant()
        self.assertEqual("Volume set to 40%.", assistant.handle("set the volume to 40"))
        self.assertEqual([("set_volume", 40)], self.platform.calls)
        self.assertEqual([], chat.prompts)

    def test_closing_asks_first_and_no_cancels(self) -> None:
        assistant, _ = self.assistant()
        offer = assistant.handle("close notepad")
        self.assertTrue(offer.startswith('NOVA would close the application "notepad"'), offer)
        self.assertIn("(apps.close). Type yes to do it", offer)
        self.assertEqual("Cancelled. Nothing was done.", assistant.handle("no"))
        self.assertEqual([], self.platform.calls)
        assistant.handle("close notepad")
        assistant.handle("Yes.")
        self.assertEqual([("close", "/usr/bin/notepad")], self.platform.calls)

    def test_with_pc_control_off_the_words_are_chat(self) -> None:
        assistant, chat = self.assistant(pc_control=False)
        self.assertEqual("chat answer", assistant.handle("set the volume to 40"))
        self.assertEqual([], self.platform.calls)
        self.assertEqual(1, len(chat.prompts))


class ConfigTests(unittest.TestCase):
    def test_sites_must_be_https_addresses(self) -> None:
        config = _desktop_config({"pc_control": True, "sites": {"youtube": "https://www.youtube.com"}})
        self.assertTrue(config.pc_control)
        self.assertEqual({"youtube": "https://www.youtube.com"}, dict(config.sites))
        for url in ("http://www.youtube.com", "https://a.com/ x", "javascript:alert(1)", "file:///etc/passwd",
                    "https://a.com/\"x", "https://" + "a" * 300, 7):
            with self.subTest(url=url), self.assertRaises(ConfigError):
                _desktop_config({"sites": {"bad": url}})
        with self.assertRaises(ConfigError):
            _desktop_config({"sites": {"Bad Name": "https://a.com"}})
        with self.assertRaises(ConfigError):
            _desktop_config({"pc_control": "yes"})

    def test_mcp_may_not_close_apps_or_delete_files(self) -> None:
        for name in ("apps.close", "temp.clean"):
            with self.subTest(name=name), self.assertRaises(ConfigError):
                _mcp_config({"tools": [name]})
        self.assertEqual(("system.info", "volume.set"), _mcp_config({"tools": ["system.info", "volume.set"]}).tools)


if __name__ == "__main__":
    unittest.main()
