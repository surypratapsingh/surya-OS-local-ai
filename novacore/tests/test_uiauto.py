"""N7b: clicking and typing inside listed apps (ui.read, ui.click, ui.type).

Oracles:
- The risky-word table and the sentence table below are written by hand.
- WindowsUI is fed hand-written PowerShell answers through a fake runner; the
  argv and the environment it passes are compared with what this file expects,
  and a hostile control name and text must appear only in the environment.
- The encoded script is decoded here with base64 and UTF-16LE independently
  and must equal uiauto.SCRIPT.
- The real Windows run is tests/windows_ui_check.py, driven by
  .github/workflows/pc-control-windows.yml against a real window.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from novacore.assistant import Assistant
from novacore.capabilities import CATALOGUE, CapabilityBroker, Risk
from novacore.companion import Companion
from novacore.config import ConfigError, ConversationConfig, DesktopConfig, _mcp_config
from novacore.desktop import DesktopBridge
from novacore.memory import MemoryStore
from novacore import uiauto
from novacore.uiauto import UIControl, UIOutcome, UIRead, risky_click, ui_command

from test_desktop import _events
from test_pccontrol import INFO, PcFake, Silent

UI = frozenset({"ui.read", "ui.click", "ui.type"})
APPS = {"notepad": ("C:\\Windows\\notepad.exe",), "my-form": ("C:\\Tools\\myform.exe",)}


class FakeUI:
    def __init__(self, seen: UIRead | None = None, outcome: UIOutcome | None = None) -> None:
        self.calls: list[tuple] = []
        self.seen = seen
        self.outcome = outcome if outcome is not None else UIOutcome(None, "Bold", "button")

    def read(self, image: str) -> UIRead | None:
        self.calls.append(("read", image))
        return self.seen

    def click(self, image: str, control: str) -> UIOutcome:
        self.calls.append(("click", image, control))
        return self.outcome

    def type_text(self, image: str, control: str, text: str) -> UIOutcome:
        self.calls.append(("type", image, control, text))
        return self.outcome


class RiskyWordTests(unittest.TestCase):
    def test_risky_controls_need_a_yes(self) -> None:
        for name in (
            "Delete", "Delete all", "Send", "Pay now", "Buy", "OK", "Yes", "Don't Save", "Don't save",
            "Sign out", "Log off", "Save", "Submit order", "Uninstall", "Confirm payment", "Move to Trash",
            "REMOVE", "Accept all", "Continue", "Format", "Close", "Exit", "Quit",
        ):
            self.assertTrue(risky_click(name), name)

    def test_ordinary_controls_do_not(self) -> None:
        for name in ("Bold", "Say hi", "File", "Edit", "Help", "Zoom in", "Next page", "Tab 2", "Search", "Settings"):
            self.assertFalse(risky_click(name), name)

    def test_anything_odd_counts_as_risky(self) -> None:
        for value in (None, 3, ["Bold"], b"Bold"):
            self.assertTrue(risky_click(value), value)

    def test_names_outside_ascii_ask_because_the_list_cannot_read_them(self) -> None:
        # The list is English. A Hindi, Russian or accented name has no English
        # word to match, so it must ask; a curly apostrophe is no plain "don't".
        for name in ("\u0939\u091f\u093e\u090f\u0902", "\u0423\u0434\u0430\u043b\u0438\u0442\u044c", "Don\u2019t", "Enregistrer\u00e9"):
            self.assertTrue(risky_click(name), name)


class SentenceTests(unittest.TestCase):
    def test_hand_written_table(self) -> None:
        table = {
            "click Save in Notepad": ("ui.click", {"app": "notepad", "control": "Save"}),
            "press the Bold button in notepad": ("ui.click", {"app": "notepad", "control": "Bold"}),
            "Nova, please tap on Say hi in the my form app.": ("ui.click", {"app": "my-form", "control": "Say hi"}),
            "type Hello World in Notepad": ("ui.type", {"app": "notepad", "control": "", "text": "Hello World"}),
            'type "Dear Sir, thanks!" into notepad': (
                "ui.type", {"app": "notepad", "control": "", "text": "Dear Sir, thanks!"},
            ),
            "type Surya into the name box in my form": ("ui.type", {"app": "my-form", "control": "name", "text": "Surya"}),
            'write "a in b" into the Subject field in notepad': (
                "ui.type", {"app": "notepad", "control": "Subject", "text": "a in b"},
            ),
            "what can I click in notepad": ("ui.read", {"app": "notepad"}),
            "read my form": ("ui.read", {"app": "my-form"}),
            "what's on notepad's screen": ("ui.read", {"app": "notepad"}),
        }
        for sentence, expected in table.items():
            self.assertEqual(expected, ui_command(sentence, UI, APPS), sentence)

    def test_unlisted_apps_and_other_sentences_are_not_ui_commands(self) -> None:
        for sentence in (
            "click Save in Word", "type hello in chrome", "read my notes", "close notepad",
            "open notepad", "set the volume to 40", "click in notepad", "", "type  in notepad",
        ):
            self.assertIsNone(ui_command(sentence, UI, APPS), sentence)

    def test_only_available_actions_come_out(self) -> None:
        self.assertIsNone(ui_command("click Save in notepad", frozenset({"ui.read", "ui.type"}), APPS))
        self.assertIsNone(ui_command("type hi in notepad", frozenset({"ui.click"}), APPS))
        self.assertIsNone(ui_command("read notepad", frozenset({"ui.click"}), APPS))


def _answer(payload: object, returncode: int = 0, stderr: bytes = b"") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, json.dumps(payload).encode("utf-8"), stderr)


class Runner:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv: list[str], **options: object) -> subprocess.CompletedProcess:
        self.calls.append((argv, options))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result  # type: ignore[return-value]


def _ui(result: object) -> tuple[uiauto.WindowsUI, Runner]:
    runner = Runner(result)
    return uiauto.WindowsUI(run=runner, which=lambda name: f"C:\\PS\\{name}.exe", environ={"PATH": "C:\\x"}), runner


class WindowsUITests(unittest.TestCase):
    def test_the_script_is_sent_whole_and_fixed(self) -> None:
        self.assertEqual(uiauto.SCRIPT, base64.b64decode(uiauto.ENCODED_SCRIPT).decode("utf-16-le"))
        ui, runner = _ui(_answer({"ok": True, "name": "Bold", "kind": "button"}))
        ui.click("notepad.exe", "Bold")
        argv, options = runner.calls[0]
        self.assertEqual(
            ["C:\\PS\\powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", uiauto.ENCODED_SCRIPT],
            argv,
        )
        self.assertEqual(
            {"PATH": "C:\\x", "NOVA_UI_OP": "click", "NOVA_UI_IMAGE": "notepad.exe", "NOVA_UI_CONTROL": "Bold", "NOVA_UI_TEXT": ""},
            options["env"],
        )
        self.assertEqual(subprocess.DEVNULL, options["stdin"])
        self.assertEqual(uiauto.TIMEOUT_SECONDS, options["timeout"])

    def test_hostile_names_and_text_reach_only_the_environment(self) -> None:
        hostile = '"; Remove-Item -Recurse C:\\ #$(calc)'
        ui, runner = _ui(_answer({"ok": True, "name": "x", "kind": "field"}))
        ui.type_text("notepad.exe", hostile, hostile + " {ENTER}")
        argv, options = runner.calls[0]
        self.assertFalse(any("Remove-Item" in part for part in argv))
        self.assertEqual(hostile, options["env"]["NOVA_UI_CONTROL"])
        self.assertEqual(hostile + " {ENTER}", options["env"]["NOVA_UI_TEXT"])
        # The script reads its inputs only from these four variables.
        self.assertEqual(
            {"NOVA_UI_OP", "NOVA_UI_IMAGE", "NOVA_UI_CONTROL", "NOVA_UI_TEXT"},
            set(__import__("re").findall(r"\$env:(\w+)", uiauto.SCRIPT)),
        )

    def test_the_script_knows_every_risky_word(self) -> None:
        # The script cannot be run here; windows_ui_check.py runs it.
        self.assertNotIn("@RISKY_WORDS@", uiauto.SCRIPT)
        listed = uiauto.SCRIPT.split("$risky = '", 1)[1].split("'", 1)[0].split(" ")
        for word in ("delete", "send", "pay", "discard", "ok", "yes", "save", "uninstall"):
            self.assertIn(word, listed)
        self.assertEqual(uiauto.RISKY_WORDS, set(listed))

    def test_the_command_line_fits_windows_limit(self) -> None:
        # CreateProcessW: lpCommandLine is at most 32,767 characters.
        ui, _ = _ui(None)
        self.assertLess(len(subprocess.list2cmdline(ui.argv())), 32767)

    def test_read_parses_lists_and_single_items(self) -> None:
        ui, _ = _ui(_answer({
            "ok": True, "windows": "Untitled - Notepad", "cut": False,
            "controls": [{"name": "Text\tEditor", "kind": "document", "password": False},
                         {"name": "PIN", "kind": "field", "password": True}],
        }))
        seen = ui.read("notepad.exe")
        self.assertEqual(
            UIRead(("Untitled - Notepad",), (UIControl("Text Editor", "document"), UIControl("PIN", "field", True))),
            seen,
        )
        ui, _ = _ui(_answer({"ok": True, "windows": ["A"], "controls": {"name": "OK", "kind": "button", "password": False}}))
        self.assertEqual((UIControl("OK", "button"),), ui.read("x.exe").controls)  # type: ignore[union-attr]

    def test_no_window_and_problems(self) -> None:
        ui, _ = _ui(_answer({"ok": False, "error": "no_window"}))
        self.assertIsNone(ui.read("notepad.exe"))
        ui, _ = _ui(_answer({"ok": False, "error": "ambiguous", "matches": ["Save", "Save as"]}))
        self.assertEqual(UIOutcome("ambiguous", matches=("Save", "Save as")), ui.click("n.exe", "save"))
        ui, _ = _ui(_answer({"ok": False, "error": "password", "name": "PIN", "kind": "field"}))
        self.assertEqual("password", ui.type_text("n.exe", "PIN", "1234").problem)
        ui, _ = _ui(_answer({"ok": False, "error": "risky", "name": "Delete account", "kind": "button"}))
        self.assertEqual(UIOutcome("risky", "Delete account", "button"), ui.click("n.exe", "account"))
        ui, _ = _ui(_answer({"ok": False, "error": "something new", "detail": "x" * 500}))
        outcome = ui.click("n.exe", "Bold")
        self.assertEqual(("failed", 200), (outcome.problem, len(outcome.detail)))

    def test_failures_to_run_are_errors_not_successes(self) -> None:
        for result in (
            subprocess.CompletedProcess([], 1, b"", b"Add-Type: boom"),
            subprocess.CompletedProcess([], 0, b"[1, 2]", b""),
            subprocess.TimeoutExpired("powershell", 20),
            FileNotFoundError(2, "No such file"),
        ):
            ui, _ = _ui(result)
            with self.assertRaises(uiauto.UIError, msg=repr(result)):
                ui.click("n.exe", "Bold")
        ui = uiauto.WindowsUI(run=Runner(None), which=lambda name: None)
        with self.assertRaises(uiauto.UIError):
            ui.read("n.exe")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.events = self.base / "events.jsonl"
        self.ui = FakeUI(UIRead(("Untitled - Notepad",), (UIControl("Bold", "button"), UIControl("PIN", "field", True))))

    def bridge(self, pc_control: bool = True, ui: object | None = None, apps: dict | None = None) -> DesktopBridge:
        config = DesktopConfig(apps=APPS if apps is None else apps, folders=(), confirm_all_actions=False, pc_control=pc_control)
        return DesktopBridge(
            config, PcFake(), memory=None, info_reader=lambda: INFO, temp_root=self.base,
            ui=ui if ui is not None else self.ui,  # type: ignore[arg-type]
        )


class BridgeTests(Base):
    def test_offered_only_with_pc_control_a_back_end_and_listed_apps(self) -> None:
        self.assertEqual(UI, UI & self.bridge().available())
        self.assertEqual(set(), UI & self.bridge(pc_control=False).available())
        self.assertEqual(set(), UI & self.bridge(apps={}).available())
        config = DesktopConfig(apps=APPS, folders=(), confirm_all_actions=False, pc_control=True)
        no_ui = DesktopBridge(config, PcFake(), memory=None, info_reader=lambda: INFO, temp_root=self.base, use_host_ui=False)
        self.assertEqual(set(), UI & no_ui.available())

    def test_catalogue(self) -> None:
        self.assertEqual(Risk.OBSERVE, CATALOGUE["ui.read"].risk)
        for name in ("ui.click", "ui.type"):
            self.assertEqual(Risk.LOW, CATALOGUE[name].risk)
            self.assertFalse(CATALOGUE[name].requires_confirmation)

    def test_an_ordinary_click_runs_and_is_recorded(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        done = broker.request("ui.click", {"app": "notepad", "control": "Bold"})
        self.assertEqual(("done", 'Clicked "Bold" in "notepad".'), (done.state, done.message))
        self.assertEqual([("click", "notepad.exe", "Bold")], self.ui.calls)
        event = _events(self.events)[-1]
        self.assertEqual(("ui.click", {"app": "notepad", "control": "Bold"}, False),
                         (event["capability"]["name"], event["arguments"], event["owner_confirmed"]))

    def test_a_risky_click_waits_for_a_yes_at_the_broker(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        for control in ("Delete", "Send", "Don't Save", "OK"):
            refused = broker.request("ui.click", {"app": "notepad", "control": control})
            self.assertEqual("confirmation_required", refused.state, control)
        self.assertEqual([], self.ui.calls)
        self.assertFalse(self.events.exists())
        done = broker.request("ui.click", {"app": "notepad", "control": "Delete"}, owner_confirmed=True)
        self.assertEqual("done", done.state)
        self.assertEqual([("click", "notepad.exe", "Delete")], self.ui.calls)
        self.assertTrue(_events(self.events)[-1]["owner_confirmed"])

    def test_a_failing_risk_check_asks(self) -> None:
        class Broken(DesktopBridge):
            def needs_confirmation(self, name: str, arguments: object) -> bool:
                raise RuntimeError("boom")

        config = DesktopConfig(apps=APPS, folders=(), confirm_all_actions=False, pc_control=True)
        bridge = Broken(config, PcFake(), memory=None, info_reader=lambda: INFO, temp_root=self.base,
                        ui=self.ui)  # type: ignore[arg-type]
        asked = CapabilityBroker(self.events, bridge).request("ui.click", {"app": "notepad", "control": "Bold"})
        self.assertEqual("confirmation_required", asked.state)
        self.assertEqual([], self.ui.calls)

    def test_a_bad_control_argument_never_reaches_the_app(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        for arguments in (
            {"app": "notepad", "control": 7},
            {"app": "notepad", "control": ""},
            {"app": "word", "control": "Bold"},
            {"app": "notepad", "control": "Bold\nDelete"},
            {"app": "notepad", "control": "x" * 61},
            {"app": "notepad", "control": "Bold", "extra": 1},
        ):
            self.assertNotEqual("done", broker.request("ui.click", arguments, owner_confirmed=True).state, arguments)
        self.assertEqual([], self.ui.calls)

    def test_typing_never_carries_enter_or_tab(self) -> None:
        broker = CapabilityBroker(self.events, self.bridge())
        for text in ("hello\n", "hello\r", "a\tb", "x\u202ey", ""):
            state = broker.request("ui.type", {"app": "notepad", "control": "", "text": text}).state
            self.assertEqual("denied", state, repr(text))
        self.assertEqual([], self.ui.calls)
        done = broker.request("ui.type", {"app": "notepad", "control": "", "text": "Hello, World! {ENTER}"})
        self.assertEqual("done", done.state)
        self.assertEqual([("type", "notepad.exe", "", "Hello, World! {ENTER}")], self.ui.calls)

    def test_read_lists_what_it_sees_and_marks_password_boxes(self) -> None:
        done = CapabilityBroker(self.events, self.bridge()).request("ui.read", {"app": "notepad"})
        self.assertEqual(
            'In "notepad" NOVA can see:\n- Bold (button)\n- PIN (field, password: NOVA will not type here)', done.message
        )
        closed = CapabilityBroker(self.events, self.bridge(ui=FakeUI(None))).request("ui.read", {"app": "notepad"})
        self.assertEqual(("failed", '"notepad" has no open window. Open it first.'), (closed.state, closed.message))

    def test_problems_are_told_plainly_and_are_failures(self) -> None:
        cases = {
            UIOutcome("password", "PIN", "field"): '"PIN" in "notepad" is a password box. NOVA never types passwords.',
            UIOutcome("not_found", matches=("Bold", "Italic")):
                'NOVA found nothing called "Undo" to click in "notepad". It can see "Bold", "Italic".',
            UIOutcome("ambiguous", matches=("Save", "Save as")):
                'More than one thing matches "Undo" in "notepad": "Save", "Save as". Say which one.',
            UIOutcome("not_pressable", "Undo", "item"): '"Undo" in "notepad" cannot be pressed this way.',
            UIOutcome("risky", "Undo and delete", "button"):
                'The only thing matching "Undo" in "notepad" is "Undo and delete", which may delete, send, pay, '
                "save over or confirm something. NOVA did not press it. Say its full name to be asked about it.",
        }
        for outcome, message in cases.items():
            result = CapabilityBroker(self.events, self.bridge(ui=FakeUI(outcome=outcome))).request(
                "ui.click", {"app": "notepad", "control": "Undo"}
            )
            self.assertEqual(("failed", message), (result.state, result.message))
        focus = CapabilityBroker(self.events, self.bridge(ui=FakeUI(outcome=UIOutcome("focus", "Body", "field")))).request(
            "ui.type", {"app": "notepad", "control": "Body", "text": "hi"}
        )
        self.assertEqual('NOVA could not put the cursor in "Body" in "notepad", so it typed nothing.', focus.message)

    def test_a_back_end_error_is_a_recorded_failure(self) -> None:
        class Broken(FakeUI):
            def click(self, image: str, control: str) -> UIOutcome:
                raise uiauto.UIError("the app did not answer within 20 seconds")

        result = CapabilityBroker(self.events, self.bridge(ui=Broken())).request("ui.click", {"app": "notepad", "control": "Bold"})
        self.assertEqual(("failed", "ui.click failed: the app did not answer within 20 seconds"), (result.state, result.message))
        self.assertFalse(_events(self.events)[-1]["applied"])

    def test_describe_warns_about_risky_clicks(self) -> None:
        bridge = self.bridge()
        self.assertEqual('click "Bold" in "notepad"', bridge.describe("ui.click", {"app": "notepad", "control": "Bold"}))
        self.assertEqual(
            'click "Delete" in "notepad" (it may delete, send, pay, save over or confirm something)',
            bridge.describe("ui.click", {"app": "notepad", "control": "Delete"}),
        )
        self.assertEqual(
            'type "hi" into its text field in "notepad" (without pressing Enter)',
            bridge.describe("ui.type", {"app": "notepad", "control": "", "text": "hi"}),
        )


class AssistantTests(Base):
    def assistant(self, confirm_all: bool = False) -> tuple[Assistant, Silent]:
        chat = Silent()
        memory = MemoryStore(self.base / "memories.jsonl")
        companion = Companion(chat, memory, ConversationConfig(history_turns=6, memory_results=3))
        bridge = self.bridge()
        return Assistant(companion, CapabilityBroker(self.events, bridge), None, bridge, confirm_all_actions=confirm_all), chat

    def test_ordinary_clicks_and_typing_run_at_once_without_a_model(self) -> None:
        assistant, chat = self.assistant()
        self.assertEqual('Clicked "Bold" in "notepad".', assistant.handle("click Bold in notepad"))
        assistant.handle("type Hello World in Notepad")
        self.assertEqual([("click", "notepad.exe", "Bold"), ("type", "notepad.exe", "", "Hello World")], self.ui.calls)
        self.assertEqual([], chat.prompts)

    def test_a_risky_click_asks_even_with_confirm_all_off(self) -> None:
        assistant, _ = self.assistant()
        offer = assistant.handle("click Delete in notepad")
        self.assertEqual(
            'NOVA would click "Delete" in "notepad" (it may delete, send, pay, save over or confirm something) '
            "(ui.click). Type yes to do it, or no to cancel.",
            offer,
        )
        self.assertEqual([], self.ui.calls)
        self.assertEqual("Cancelled. Nothing was done.", assistant.handle("no"))
        self.assertEqual([], self.ui.calls)
        assistant.handle("click Delete in notepad")
        assistant.handle("yes")
        self.assertEqual([("click", "notepad.exe", "Delete")], self.ui.calls)

    def test_confirm_all_on_asks_for_every_click(self) -> None:
        assistant, _ = self.assistant(confirm_all=True)
        self.assertIn("Type yes to do it", assistant.handle("click Bold in notepad"))
        self.assertEqual([], self.ui.calls)


class McpTests(unittest.TestCase):
    def test_mcp_may_not_click_or_type(self) -> None:
        for name in ("ui.click", "ui.type"):
            with self.assertRaises(ConfigError):
                _mcp_config({"tools": [name]})
        self.assertEqual(("ui.read",), _mcp_config({"tools": ["ui.read"]}).tools)


if __name__ == "__main__":
    unittest.main()
