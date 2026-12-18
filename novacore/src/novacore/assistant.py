"""Work order N1: one owner line in, one answer out; actions only by the rules.

Order of decisions for a line that is not a slash command:

1. If an action is waiting for confirmation, this line answers it. Only the
   owner's `yes` (or `y`) runs it; `no` cancels it. The whole line must be
   that one word; case and punctuation do not count, so "Yes." is yes
   (`answer_word`, N2b). Any other line cancels it and is then handled as a
   new line. Model output never reaches this step, so no model can confirm
   anything. (By voice, a line without the wake word reaches this step only
   if it is such an answer: voice.py, N2b.)
2. (N4d, only with `[learning] enabled = true`) A lesson for exactly these
   words (teaching.py) comes before the router. A "do" lesson proposes or
   runs its action without asking the router; a "chat" lesson sends the words
   to chat; a "not" lesson lets the router answer, but not with the capability
   the owner refused for these words.
2b. (N8b, only with [agent] and NOVA OS configured) The agent model gets the
   words. It thinks, runs NOVA OS app actions one at a time through the
   broker, reads each answer and decides the next step (agent.py). It answers
   the owner, hands the words to chat, or stops at an action that needs the
   owner's yes; after that yes the action runs and the agent carries on. If
   the agent model is not running, the fixed sentences below are used.
3. (N7, only with `[desktop] pc_control = true`) A quick command, a fixed
   sentence such as "set the volume to 40" or "close spotify" that names an
   available action and, where it takes one, a name the owner listed
   (pccontrol.quick_command), proposes that action without the router. A
   "not" lesson for those words and that capability still stops it.
4. Otherwise the router (if configured) sees the owner's words and the
   offered actions, and nothing else (router.py).
5. A chat route goes to the companion, which does see recalled notes and
   history, and has no way to act.
6. An action is shown to the owner for confirmation when the capability
   requires it, or when the owner turned on `confirm_all_actions` and the
   action is not a "do" lesson the owner trusts (`trust_learned`, on by
   default). Otherwise the broker runs it at once. The broker checks every
   action again either way (capabilities.py).

With learning on, the owner's `yes` to a proposal that then ran records a
"do" lesson, and the owner's `no` records a "not" lesson. Nothing else
records one: not a cancel by another line, not a failed run, not a proposal
that came from a lesson, and never `memory.save`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import re

from .agent import AgentResult, NovaAgent, describe_steps
from .capabilities import CATALOGUE, CapabilityBroker, DispatchResult, argument_problem, call_needs_confirmation
from .companion import Companion
from .desktop import DesktopBridge
from .pccontrol import quick_command
from .novaos import nova_command
from .uiauto import ui_command
from .router import CHAT_ROUTE, Router
from .teaching import NEVER_LEARNED, TeachingStore, key


YES = frozenset({"yes", "y"})
NO = frozenset({"no", "n", "cancel"})
_ANSWER_WORD = re.compile(r"[^\W_]+")


def answer_word(text: str) -> str | None:
    """"yes" or "no" when the whole line is one confirmation word ("Yes.", "no!",
    "  CANCEL "), else None ("yes please", "yes, but later")."""
    words = _ANSWER_WORD.findall(text.casefold())
    if len(words) != 1:
        return None
    if words[0] in YES:
        return "yes"
    if words[0] in NO:
        return "no"
    return None
LEARNED = "[learned]"
LEARNING_OFF = "Learning is off ([learning] enabled = false in your configuration); nothing was saved."


@dataclass(frozen=True)
class Pending:
    capability: str
    arguments: Mapping[str, object]
    text: str = ""  # N4d: the owner's words that led to this proposal
    learned: bool = False  # N4d: proposed from a lesson, not by the router
    agent_run: AgentResult | None = None  # N8b: the agent waits on this yes


def format_result(result: DispatchResult) -> str:
    if result.state in {"done", "failed"}:
        return result.message
    return f"{result.state}: {result.message}"


class Assistant:
    def __init__(
        self,
        companion: Companion,
        broker: CapabilityBroker,
        router: Router | None = None,
        bridge: DesktopBridge | None = None,
        *,
        confirm_all_actions: bool = True,
        teaching: TeachingStore | None = None,
        trust_learned: bool = True,
        agent: NovaAgent | None = None,
    ) -> None:
        self.companion = companion
        self.broker = broker
        self.router = router
        self.bridge = bridge
        self.confirm_all_actions = confirm_all_actions
        self.teaching = teaching
        self.trust_learned = trust_learned
        self.agent = agent
        self.pending: Pending | None = None

    def handle(self, line: str) -> str:
        text = line.strip()
        if self.pending is not None:
            pending, self.pending = self.pending, None
            answer = answer_word(text)
            if answer == "yes":
                result = self.broker.request(pending.capability, dict(pending.arguments), owner_confirmed=True)
                if pending.agent_run is not None and self.agent is not None:
                    resumed = self.agent.resume(pending.agent_run, result.message, result.state == "done")
                    return self._agent_reply(pending.text, resumed)
                reply = format_result(result)
                if result.state == "done" and not pending.learned:
                    reply += self._learn(pending, "do", "confirmed")
                return reply
            if answer == "no":
                return "Cancelled. Nothing was done." + self._learn(pending, "not", "cancelled")
            return "Cancelled the waiting action; nothing was done.\n" + self.handle(text)

        # Raises on a lesson log that does not verify: nothing runs from it.
        lesson = self.teaching.lookup(text) if self.teaching is not None else None
        note = ""
        if lesson is not None and lesson.verdict == "chat":
            return self.companion.reply(text)
        if lesson is not None and lesson.verdict == "do":
            assert lesson.capability is not None and lesson.arguments is not None
            stale = self._unusable(lesson.capability, lesson.arguments)
            if stale is None:
                return self._propose_or_run(text, lesson.capability, lesson.arguments, learned=True)
            note = f"\n[learned: the lesson for these words no longer fits ({stale}); it was not used]"

        if self.agent is not None and self.agent.ready():
            run = self.agent.run(text)
            if run.kind != "unavailable":
                return self._agent_reply(text, run) + note
            note += f"\n[agent: {run.text}; used a fixed command instead]"

        quick = self._quick(text)
        if quick is not None and not (lesson is not None and lesson.verdict == "not" and quick[0] == lesson.capability):
            return self._propose_or_run(text, quick[0], quick[1], learned=False) + note

        if self.router is None:
            return self.companion.reply(text) + note
        route = self.router.route(text)
        if route.kind == CHAT_ROUTE or route.capability is None or route.args is None:
            reply = self.companion.reply(text)
            return (reply if not route.note else f"{reply}\n[router: {route.note}; answered as chat]") + note
        if lesson is not None and lesson.verdict == "not" and route.capability == lesson.capability:
            reply = self.companion.reply(text)
            return f"{reply}\n[learned: you said no to {route.capability} for these words; answered as chat]"
        return self._propose_or_run(text, route.capability, route.args, learned=False) + note

    # --- actions ------------------------------------------------------------------

    def _runs_at_once(self, capability: str, learned: bool, arguments: Mapping[str, object] | None = None) -> bool:
        if call_needs_confirmation(self.bridge, CATALOGUE[capability], dict(arguments or {})):
            return False
        return not self.confirm_all_actions or (learned and self.trust_learned)

    def _propose_or_run(self, text: str, capability: str, arguments: Mapping[str, object], learned: bool) -> str:
        mark = f" {LEARNED}" if learned else ""
        if self._runs_at_once(capability, learned, arguments):
            return format_result(self.broker.request(capability, dict(arguments))) + mark
        self.pending = Pending(capability, dict(arguments), text, learned)
        what = self.bridge.describe(capability, arguments) if self.bridge else capability
        return f"NOVA would {what} ({capability}). Type yes to do it, or no to cancel.{mark}"

    def _quick(self, text: str) -> tuple[str, dict[str, object]] | None:
        """N7: the action a quick command names, if it may be offered now."""
        if self.bridge is None:
            return None
        available = self.bridge.available()
        # N8: NOVA OS's own apps come first: their sentences name NOVA OS.
        if "nova_os.open" in available:
            found = nova_command(text)
            if found is not None and self.broker.runnable(found[0]) and self._unusable(*found) is None:
                return found
        if not self.bridge.config.pc_control:
            return None
        found = ui_command(text, available, self.bridge.config.apps) or quick_command(
            text, available, self.bridge.config.apps, self.bridge.config.sites
        )
        if found is None or not self.broker.runnable(found[0]) or self._unusable(*found) is not None:
            return None
        return found

    def _unusable(self, capability: str, arguments: Mapping[str, object]) -> str | None:
        """Why a learned action cannot be offered now (configuration changed), or None."""
        if self.bridge is None or not self.broker.runnable(capability):
            return f"{capability} does not run here"
        return argument_problem(self.bridge.arg_specs(capability), dict(arguments))

    # --- the agent (N8b) ------------------------------------------------------------

    def _agent_reply(self, text: str, run: AgentResult) -> str:
        how = describe_steps(run.steps)
        steps = f"\nHow I did it:\n{how}" if how else ""
        if run.kind == "answer":
            return run.text + steps
        if run.kind == "chat" and not how:
            return self.companion.reply(text)
        if run.kind == "confirm" and run.pending is not None:
            name, args = run.pending
            self.pending = Pending(name, dict(args), text, False, run)
            what = self.bridge.describe(name, args) if self.bridge else name
            done = f"\nSo far:\n{how}" if how else ""
            return f"NOVA would {what} ({name}). Type yes to do it, or no to cancel.{done}"
        if run.kind == "chat":
            return self.companion.reply(text) + f"\n[agent: these steps ran before it handed your words to chat]\n{how}"
        return f"I stopped: {run.text}." + steps

    # --- lessons (N4d) --------------------------------------------------------------

    def _learn(self, pending: Pending, verdict: str, source: str) -> str:
        """Record the owner's decision. Returns a note for the owner; never raises,
        because the action already ran or was already cancelled."""
        if self.teaching is None or pending.capability in NEVER_LEARNED or not key(pending.text):
            return ""
        try:
            self.teaching.add(pending.text, verdict, pending.capability, pending.arguments, source=source)
        except ValueError as error:
            return f"\n[learning: {error}]"
        if verdict == "not":
            return f"\n[learned: NOVA will not offer {pending.capability} for these words again]"
        if self._runs_at_once(pending.capability, learned=True, arguments=pending.arguments):
            return "\n[learned: next time these words run at once]"
        return "\n[learned: next time these words skip the router and ask you first]"

    def teach(self, words: str, capability: str | None, arguments: Mapping[str, object] | None) -> str:
        """/teach: the owner states what words mean. Raises ValueError when refused."""
        if self.teaching is None:
            return LEARNING_OFF
        if capability is None:
            lesson = self.teaching.add(words, "chat", source="taught")
            return f'Learned: "{lesson.text}" is conversation; NOVA will answer it as chat.'
        if capability not in CATALOGUE:
            raise ValueError(f"unknown capability {capability!r}; see /capabilities")
        if capability in NEVER_LEARNED:
            raise ValueError(f"{capability} is never learned; it always asks for your yes")
        arguments = dict(arguments or {})
        problem = self._unusable(capability, arguments)
        if problem is not None:
            raise ValueError(f"cannot teach {capability}: {problem}")
        lesson = self.teaching.add(words, "do", capability, arguments, source="taught")
        how = "does it at once" if self._runs_at_once(capability, learned=True) else "asks you first"
        shown = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        return f'Learned: "{lesson.text}" => {capability} {shown}. Next time NOVA {how}.'

    def lessons_report(self) -> str:
        """/lessons: every lesson, oldest first, in the owner's words."""
        if self.teaching is None:
            return LEARNING_OFF.replace("nothing was saved", "there are no lessons to show")
        lessons = self.teaching.all()
        if not lessons:
            return "No lessons yet."
        last_for_key = {key(lesson.text): index for index, lesson in enumerate(lessons)}
        rows = [f"{len(lessons)} lesson{'s' if len(lessons) != 1 else ''}; for the same words, the latest counts:"]
        for index, lesson in enumerate(lessons):
            if lesson.verdict == "chat":
                what = "chat"
            elif lesson.verdict == "do":
                what = f"{lesson.capability} {json.dumps(lesson.arguments, ensure_ascii=False, sort_keys=True)}"
            else:
                what = f"not {lesson.capability}"
            replaced = "" if last_for_key[key(lesson.text)] == index else " (replaced by a later lesson)"
            rows.append(f'{index + 1}. {lesson.created_at[:10]} {lesson.source}: "{lesson.text}" => {what}{replaced}')
        return "\n".join(rows)
