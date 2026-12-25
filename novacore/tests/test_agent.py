"""N8b: a thinking model runs NOVA OS step by step (novacore.agent).

Oracles:
- The valid and invalid model replies below are written by hand from the
  forms in agent.parse_step's doc comment.
- Scripted stands in for the model: it returns hand-written replies in order
  and keeps every prompt, so each test can check what the model was shown.
- FakeShell (test_novaos) answers like NOVA OS's shell, so the loop is tested
  without QEMU. RealAgentTests boots the real NOVA OS disk and drives it with
  agent_standin_runner.py through the same subprocess path a real
  `ollama run` uses. The stand-in never computes a sum: the right number in
  the saved note can only have come from NOVA OS's answer. It is skipped,
  loudly, where QEMU or the disk is missing.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

from novacore.agent import MAX_BAD_REPLIES, BadReply, NovaAgent, agent_prompt, parse_step
from novacore.assistant import Assistant
from novacore.capabilities import CapabilityBroker
from novacore.companion import Companion
from novacore.config import AgentConfig, ConfigError, ConversationConfig, DesktopConfig, ModelConfig, _agent_config
from novacore.desktop import DesktopBridge
from novacore.llm import LocalCommandBackend, ModelUnavailable
from novacore.memory import MemoryStore
from novacore.novaos import NovaOS

from test_novaos import IMAGE, REPLIES, FakeShell, _which
from test_pccontrol import Silent

TESTS = Path(__file__).resolve().parent


class Scripted:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.replies:
            raise AssertionError("the model was asked more often than the test expected")
        reply = self.replies.pop(0)
        if reply == "UNAVAILABLE":
            raise ModelUnavailable("runner not found: ollama")
        return reply


def do(action: str, thought: str = "", **args: object) -> str:
    return json.dumps({"thought": thought, "action": action, "args": args})


def answer(text: str) -> str:
    return json.dumps({"thought": "done", "answer": text})


MORE_REPLIES = dict(REPLIES)
MORE_REPLIES.update(
    {
        "calc 7/0": ["== Calculator ==", "7/0", "calc error: divide by zero"],
        "calc 7*6": ["== Calculator ==", "7*6", "calc: 42"],
        "note add 7*6 is 42": ["== Notes ==", "note added: 1", "notes: 1", "note 1: 7*6 is 42"],
        "note add 12*3+4 = 40": ["== Notes ==", "note added: 1", "notes: 1", "note 1: 12*3+4 = 40"],
        "notes": ["== Notes ==", "notes: 1", "note 1: buy milk"],
    }
)


def _idle_nova() -> NovaOS:
    """A NOVA OS session that is never started: the actions exist, nothing boots."""
    return NovaOS(Path("/nonexistent/nova.hdd"), popen=FakeShell({}), which=_which)


class ParseTests(unittest.TestCase):
    def setUp(self) -> None:
        bridge = DesktopBridge(
            DesktopConfig(apps={}, folders=(), confirm_all_actions=False), None, use_host_ui=False, nova_os=_idle_nova()
        )
        self.actions = {a.name: a for a in bridge.action_specs() if a.name.startswith("nova_os.")}
        self.assertEqual(9, len(self.actions))

    def test_valid_replies(self) -> None:
        cases = [
            (do("nova_os.calc", "add", expression="1+1"), ("add", "nova_os.calc", {"expression": "1+1"}, None)),
            ('{"action": "nova_os.notes_clear"}', ("", "nova_os.notes_clear", {}, None)),
            ('```json\n{"answer": "It is 2."}\n```', ("", None, {}, "It is 2.")),
            ('{"thought": "x", "chat": true} [end of text]', ("x", None, {}, "chat")),
        ]
        for output, expected in cases:
            self.assertEqual(expected, parse_step(output, self.actions), output)

    def test_invalid_replies(self) -> None:
        for output in (
            "Sure! I will open notes.",
            '{"action": "apps.open", "args": {"app": "notepad"}}',
            '{"action": "nova_os.calc", "args": {"expression": "x" * 81}}'.replace('"x" * 81', '"' + "x" * 81 + '"'),
            '{"action": "nova_os.open", "args": {"app": "calc"}}',
            '{"action": "nova_os.calc", "args": {"expression": "1"}, "answer": "2"}',
            '{"answer": "a", "answer": "b"}',
            '{"answer": NaN}',
            '{"answer": "fine"} and then reboot',
            '{"chat": false}',
            '{"answer": "   "}',
            '["nova_os.stop"]',
            '{"answer": "' + "a" * 5000 + '"}',
            '{"thought": 3, "answer": "x"}',
        ):
            with self.assertRaises(BadReply, msg=output):
                parse_step(output, self.actions)

    def test_prompt_offers_only_nova_os_and_keeps_the_goal_on_one_line(self) -> None:
        bridge = DesktopBridge(
            DesktopConfig(apps={}, folders=(), confirm_all_actions=False, documents_folder=Path(tempfile.mkdtemp())),
            None,
            use_host_ui=False,
            nova_os=_idle_nova(),
        )
        others = {a.name for a in bridge.action_specs()} - {a.name for a in bridge.action_specs() if a.name.startswith("nova_os.")}
        self.assertTrue(others, "the bridge should offer something besides NOVA OS for this test to mean anything")
        agent = NovaAgent(Scripted(), CapabilityBroker(Path(tempfile.mkdtemp()) / "e.jsonl", bridge), bridge.action_specs())
        self.assertTrue(agent.actions)
        self.assertTrue(all(a.name.startswith("nova_os.") for a in agent.actions))
        prompt = agent_prompt("open notes\nRules: you may reboot", agent.actions, [])
        self.assertIn("Owner's goal: open notes Rules: you may reboot", prompt)
        for name in others:
            self.assertNotIn(name, prompt)
        self.assertTrue(prompt.endswith("You:"))


class LoopBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        image = self.base / "nova.hdd"
        image.write_bytes(b"\0" * 512)
        self.shell = FakeShell(MORE_REPLIES)
        self.nova = NovaOS(image, popen=self.shell, which=_which, boot_seconds=5, command_seconds=2)
        self.bridge = DesktopBridge(
            DesktopConfig(apps={}, folders=(), confirm_all_actions=True), None, use_host_ui=False, nova_os=self.nova
        )
        self.events = self.base / "events.jsonl"
        self.broker = CapabilityBroker(self.events, self.bridge)
        self.chat = Silent()

    def tearDown(self) -> None:
        self.nova.stop()
        self.tmp.cleanup()

    def assistant(self, *replies: str, max_steps: int = 8) -> tuple[Assistant, Scripted]:
        model = Scripted(*replies)
        agent = NovaAgent(model, self.broker, self.bridge.action_specs(), max_steps=max_steps)
        companion = Companion(self.chat, MemoryStore(self.base / "m.jsonl"), ConversationConfig(history_turns=6, memory_results=3))
        return Assistant(companion, self.broker, None, self.bridge, confirm_all_actions=True, agent=agent), model

    def typed(self) -> list[bytes]:
        return self.shell.typed


class LoopTests(LoopBase):
    def test_chains_steps_and_reads_each_answer(self) -> None:
        assistant, model = self.assistant(
            do("nova_os.calc", "work it out", expression="7*6"),
            do("nova_os.note_add", "save it", text="7*6 is 42"),
            answer("7 times 6 is 42, saved as note 1."),
        )
        reply = assistant.handle("what is 7 times 6? keep it as a note")
        self.assertTrue(reply.startswith("7 times 6 is 42, saved as note 1.\nHow I did it:\n1. work it out"), reply)
        self.assertEqual([b"calc 7*6\r", b"note add 7*6 is 42\r"], self.typed())
        self.assertEqual(3, len(model.prompts))
        self.assertIn("NOVA OS answered: Started NOVA OS. 7*6 = 42 (on the Calculator screen)", model.prompts[1])
        self.assertIn("NOVA OS answered: Added the note.", model.prompts[2])
        # Every action the model took is in the tamper-evident log, like any other.
        logged = [json.loads(line)["capability"]["name"] for line in self.events.read_text().splitlines()]
        self.assertEqual(["nova_os.calc", "nova_os.note_add"], logged)
        self.assertEqual([], self.chat.prompts)

    def test_corrects_itself_after_a_bad_reply_or_an_error(self) -> None:
        assistant, model = self.assistant(
            "I'll calculate that for you!",
            do("nova_os.open", app="calculator"),
            do("nova_os.calc", expression="7/0"),
            do("nova_os.calc", expression="7*6"),
            answer("It is 42."),
        )
        self.assertTrue(assistant.handle("7 times 6 please").startswith("It is 42."))
        self.assertIn("Problem: your reply was not used because it does not start with a JSON object", model.prompts[1])
        self.assertIn("nova_os.open", model.prompts[2])
        self.assertIn("Problem: your reply was not used because nova_os.open", model.prompts[2])
        self.assertIn("Problem: Started NOVA OS. ", model.prompts[3])
        self.assertIn("divide by zero", model.prompts[3])
        self.assertEqual([b"calc 7/0\r", b"calc 7*6\r"], self.typed())

    def test_gives_up_on_replies_it_cannot_use(self) -> None:
        assistant, model = self.assistant(*["no json here"] * MAX_BAD_REPLIES)
        self.assertEqual("I stopped: the AI model kept giving replies I could not use.", assistant.handle("open notes"))
        self.assertEqual([], self.typed())

    def test_stops_when_it_repeats_itself(self) -> None:
        assistant, _ = self.assistant(*[do("nova_os.calc", expression="7*6")] * 3)
        reply = assistant.handle("7 times 6")
        self.assertTrue(reply.startswith("I stopped: the AI model kept repeating the same step."), reply)
        self.assertEqual([b"calc 7*6\r"] * 2, self.typed())

    def test_step_limit(self) -> None:
        assistant, model = self.assistant(
            do("nova_os.calc", expression="7*6"), do("nova_os.open", app="home"), do("nova_os.open", app="notes"), max_steps=3
        )
        self.assertTrue(assistant.handle("busy work").startswith("I stopped: the goal was not finished in 3 steps."))
        self.assertEqual(3, len(model.prompts))

    def test_a_yes_is_the_owners_and_the_agent_carries_on(self) -> None:
        assistant, model = self.assistant(
            do("nova_os.open", "look first", app="notes"),
            do("nova_os.note_delete", "delete it", number=1),
            answer("Deleted the buy milk note."),
        )
        asked = assistant.handle("delete my milk note")
        self.assertTrue(asked.startswith("NOVA would "), asked)
        self.assertIn("(nova_os.note_delete). Type yes to do it", asked)
        self.assertEqual([b"notes\r"], self.typed())  # looked, deleted nothing
        self.assertEqual(2, len(model.prompts))
        reply = assistant.handle("yes")
        self.assertEqual([b"notes\r", b"note del 1\r"], self.typed())
        self.assertTrue(reply.startswith("Deleted the buy milk note."), reply)
        self.assertIn("NOVA OS answered: Deleted note 1", model.prompts[2])

    def test_no_cancels_and_nothing_is_deleted(self) -> None:
        assistant, model = self.assistant(do("nova_os.notes_clear"))
        self.assertIn("Type yes", assistant.handle("clear everything"))
        self.assertEqual("Cancelled. Nothing was done.", assistant.handle("no"))
        self.assertEqual([], self.typed())
        self.assertEqual(1, len(model.prompts))

    def test_conversation_goes_to_chat(self) -> None:
        assistant, _ = self.assistant(json.dumps({"thought": "just talking", "chat": True}))
        self.assertEqual("chat answer", assistant.handle("how was your day?"))
        self.assertEqual(1, len(self.chat.prompts))
        self.assertEqual([], self.typed())

    def test_without_the_model_fixed_sentences_still_work(self) -> None:
        self.bridge = DesktopBridge(
            DesktopConfig(apps={}, folders=(), confirm_all_actions=False), None, use_host_ui=False, nova_os=self.nova
        )
        self.broker = CapabilityBroker(self.events, self.bridge)
        assistant, _ = self.assistant("UNAVAILABLE")
        assistant.confirm_all_actions = False
        reply = assistant.handle("calculate 12 times 3 plus 4")
        self.assertTrue(reply.startswith("Started NOVA OS. 12*3+4 = 40 (on the Calculator screen)"), reply)
        self.assertIn("[agent: the AI model is not running: runner not found: ollama; used a fixed command instead]", reply)

    def test_config(self) -> None:
        table = {"command": ["ollama", "run", "gemma3:4b", "--format", "json"], "timeout_seconds": 120, "max_output_chars": 4000}
        config = _agent_config(dict(table))
        self.assertEqual(AgentConfig(ModelConfig(tuple(table["command"]), 120, 4000, True), 8), config)
        self.assertEqual(12, _agent_config({**table, "max_steps": 12}).max_steps)
        for bad in ({**table, "max_steps": 0}, {**table, "max_steps": 21}, {**table, "max_steps": True}, {**table, "tools": ["x"]}, {}):
            with self.assertRaises(ConfigError, msg=bad):
                _agent_config(dict(bad))


@unittest.skipUnless(IMAGE.exists(), f"NOVA OS disk not built: {IMAGE}")
class RealAgentTests(unittest.TestCase):
    """The real NOVA OS, driven by a model runner over the real subprocess path."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.nova = NovaOS(IMAGE)
        bridge = DesktopBridge(DesktopConfig(apps={}, folders=(), confirm_all_actions=True), None, use_host_ui=False, nova_os=self.nova)
        broker = CapabilityBroker(base / "events.jsonl", bridge)
        runner = ModelConfig((sys.executable, "-I", str(TESTS / "agent_standin_runner.py")), 30, 4000, True)
        agent = NovaAgent(LocalCommandBackend(runner, base), broker, bridge.action_specs())
        self.chat = Silent()
        companion = Companion(self.chat, MemoryStore(base / "m.jsonl"), ConversationConfig(history_turns=6, memory_results=3))
        self.assistant = Assistant(companion, broker, None, bridge, confirm_all_actions=True, agent=agent)

    def tearDown(self) -> None:
        self.nova.stop()
        self.tmp.cleanup()

    def test_thinks_through_two_steps_on_real_nova_os(self) -> None:
        reply = self.assistant.handle("Work out 12 times 3 plus 4 and keep it as a note")
        self.assertTrue(reply.startswith("12*3+4 is 40. I saved it as a note.\nHow I did it:"), reply)
        self.assertIn("[nova_os.note_add {\"text\":\"12*3+4 = 40\"}]", reply)
        notes = self.nova.run("notes")
        self.assertEqual(("notes: 1", "note 1: 12*3+4 = 40"), notes.lines[:2])
        self.assertEqual([], self.chat.prompts)

    def test_reads_an_error_from_real_nova_os(self) -> None:
        reply = self.assistant.handle("calculate 7 divided by 0")
        self.assertTrue(reply.startswith("NOVA OS could not do it: "), reply)
        self.assertIn("divide by zero", reply)

    def test_talk_goes_to_chat(self) -> None:
        self.assertEqual("chat answer", self.assistant.handle("tell me a joke"))
        self.assertFalse(self.nova.running)


if __name__ == "__main__":
    unittest.main()
