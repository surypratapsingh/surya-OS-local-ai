"""N4: NOVA's own command model, the stdlib-Python runtime.

Oracles:
- FNV-1a: the vectors published with the algorithm
  (http://www.isthe.com/chongo/tech/comp/fnv/), not this file's code.
- The model: intent/model/fixture.json, written by the Rust trainer
  (`intent-train fixture`), a separate implementation of intent/README.md.
  The Python runtime must reproduce its tokens and every probability.
- The gate: intent/data/test.jsonl, written by hand and committed (fb055bf)
  before any generator, training code or model existed. Its numbers come from
  docs/work-orders.md N4, fixed before training.
- Durations, spans and app names: hand-written cases below.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

from novacore import intent
from novacore.config import ModelConfig
from novacore.llm import LocalCommandBackend
from novacore.router import ActionSpec, Router, write_schema_file
from novacore.capabilities import ChoiceArg, IntArg, TextArg

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "intent" / "model" / "nova-intent.bin"
EXAMPLE = ROOT / "novacore" / "config.example.toml"
FIXTURE = ROOT / "intent" / "model" / "fixture.json"
# N4g: the test is test6 (committed in 23a49d6, held by the lead, scored once after the freeze).
# N4f: the test was test5 (committed in e32c8b0 and 1cf155b before any change). N4e: the test was test4 (app names from test2-config, committed in 64f5be3
# before any v4 change). test.jsonl, test2.jsonl and test3.jsonl are seen data now.
TEST_SET = ROOT / "intent" / "data" / "test6.jsonl"
TEST_CONFIG = ROOT / "intent" / "data" / "test2-config.json"

_MODEL: intent.Model | None = None


def model() -> intent.Model:
    global _MODEL
    if _MODEL is None:
        _MODEL = intent.Model(MODEL)
    return _MODEL


class TokenAndFeatureTests(unittest.TestCase):
    def test_fnv1a_matches_the_published_vectors(self) -> None:
        self.assertEqual(0x811C9DC5, intent.fnv1a32(b""))
        self.assertEqual(0xE40C292C, intent.fnv1a32(b"a"))
        self.assertEqual(0xBF9CF968, intent.fnv1a32(b"foobar"))

    def test_tokens_keep_their_place_in_the_text(self) -> None:
        text = "Mom's café, INVOICE-42"
        words = intent.tokens(text)
        self.assertEqual(["mom", "s", "caf", "invoice", "42"], [w.text for w in words])
        self.assertEqual(["Mom", "s", "caf", "INVOICE", "42"], [text[w.start:w.end] for w in words])

    def test_features_are_the_word_then_its_trigrams(self) -> None:
        self.assertEqual(["w:ab", "t:<ab", "t:ab>"], intent.token_features("ab"))
        self.assertEqual(["w:a", "t:<a>"], intent.token_features("a"))


class DecodingTests(unittest.TestCase):
    def test_durations(self) -> None:
        cases = {
            "10 minutes": 10, "ten minutes": 10, "twenty five minutes": 25, "an hour": 60, "a minute": 1,
            "half an hour": 30, "2 hours": 120, "1 hr": 60, "3 min": 3, "90": 90, "five": 5,
            "an hour and a half": 90, "a quarter of an hour": 15, "forty-five mins": 45,
            "0 minutes": None, "1441 minutes": None, "25 hours": None, "banana": None,
            "10 seconds": None, "": None, "5 minutes 3": None,
        }
        for spoken, minutes in cases.items():
            with self.subTest(spoken):
                self.assertEqual(minutes, intent.parse_minutes(spoken))

    def test_first_span_of_each_slot(self) -> None:
        words = intent.tokens("remind me in 10 minutes to check the oven")
        tags = [intent.TAGS.index(t) for t in ("O", "O", "O", "B-num", "I-num", "O", "B-label", "I-label", "I-label")]
        self.assertEqual({"num": (3, 4), "label": (6, 8)}, intent.first_spans(words, tags))
        # An I- tag with no B- before it starts a span; a second span is ignored.
        tags = [intent.TAGS.index(t) for t in ("I-query", "I-query", "O", "B-query", "O", "O", "O", "O", "O")]
        self.assertEqual({"query": (0, 1)}, intent.first_spans(words, tags))

    def test_a_repeated_start_tag_continues_the_span(self) -> None:
        # v4 (N4e): "field trip consent form" tagged B B I I is one span, not "field".
        words = intent.tokens("show me the field trip consent form")
        tags = [intent.TAGS.index(t) for t in ("O", "O", "O", "B-query", "B-query", "I-query", "I-query")]
        self.assertEqual({"query": (3, 6)}, intent.first_spans(words, tags))
        # A start tag of another slot still begins that slot, and an O still ends a span.
        words = intent.tokens("make a note called errands saying pick up milk")
        tags = [intent.TAGS.index(t) for t in ("O", "O", "O", "O", "B-title", "O", "B-text", "B-text", "I-text")]
        self.assertEqual({"title": (4, 4), "text": (6, 8)}, intent.first_spans(words, tags))
        tags = [intent.TAGS.index(t) for t in ("O", "O", "O", "O", "B-title", "B-text", "I-text", "O", "B-title")]
        self.assertEqual({"title": (4, 4), "text": (5, 6)}, intent.first_spans(words, tags))

    def test_tags_are_decoded_as_valid_bio(self) -> None:
        # v5 (N4f): per-token argmax gave O then I-text for "pick up", which cut the
        # first word off the note. The decoder picks the best valid sequence.
        def row(**probs: float) -> list[float]:
            rest = (1.0 - sum(probs.values())) / (len(intent.TAGS) - len(probs))
            return [probs.get(t.replace("-", "_"), rest) for t in intent.TAGS]

        probs = [row(O=0.98), row(O=0.6, B_text=0.3), row(I_text=0.7, B_text=0.25), row(I_text=0.9)]
        names = [intent.TAGS[t] for t in intent.best_tags(probs)]
        self.assertEqual(["O", "B-text", "I-text", "I-text"], names)
        # Clear tags are kept as they are, and an empty line decodes to nothing.
        probs = [row(O=0.9), row(B_query=0.9), row(I_query=0.9), row(O=0.9)]
        self.assertEqual(["O", "B-query", "I-query", "O"], [intent.TAGS[t] for t in intent.best_tags(probs)])
        self.assertEqual([], intent.best_tags([]))
        # An I- tag never follows an O or another slot.
        probs = [row(O=0.9), row(I_label=0.9), row(B_num=0.5, O=0.4), row(I_title=0.9)]
        tags = [intent.TAGS[t] for t in intent.best_tags(probs)]
        for previous, current in zip(["O"] + tags, tags):
            if current.startswith("I-"):
                self.assertEqual(current[2:], previous[2:], tags)

    def test_slot_rule_refuses_tags_the_model_contradicts(self) -> None:
        # v6 (N4g): Viterbi keeps the BIO sequence valid even where the model's own
        # probabilities say otherwise; such a line is chat, not a cut argument.
        def row(**probs: float) -> list[float]:
            rest = (1.0 - sum(probs.values())) / (len(intent.TAGS) - len(probs))
            return [probs.get(t.replace("-", "_"), rest) for t in intent.TAGS]

        def docs_text(rows: list[list[float]]) -> intent.Reading:
            probs = [0.001] * len(intent.INTENTS)
            probs[intent.INTENTS.index("docs.text")] = 1.0 - 0.001 * (len(intent.INTENTS) - 1)
            return intent.Reading(probs, rows)

        text = "create a note called grocery saying rice dal and oil"
        offer = intent.Offer(intent.ALL_CAPABILITIES, ())
        head = [row(O=0.99)] * 4 + [row(B_title=0.99), row(O=0.99)]
        tail = [row(B_text=0.97), row(I_text=0.99), row(I_text=0.99)]
        # "rice" is a title word by the model (0.97), but no valid path can put it
        # there after an O: Viterbi chooses another tag, and the rule answers chat.
        contradicted = docs_text(head + [row(I_title=0.97)] + tail)
        self.assertEqual({"route": "chat"}, intent.answer(contradicted, text, offer))
        self.assertTrue(intent.slots_agree(contradicted.tag_probs, intent.best_tags(contradicted.tag_probs), 0.0))
        self.assertFalse(intent.slots_agree(contradicted.tag_probs, intent.best_tags(contradicted.tag_probs)))
        # The same line with tags the model agrees with is an action.
        agreed = docs_text(head + [row(B_text=0.97)] + [row(I_text=0.99)] * 3)
        self.assertEqual({"route": "action", "capability": "docs.create",
                          "args": {"title": "grocery", "format": "txt", "text": "rice dal and oil"}},
                         intent.answer(agreed, text, offer))
        # Membership adds B- and I- of one slot: 0.3 + 0.3 is even odds and more.
        self.assertAlmostEqual(0.6, intent.membership(row(B_query=0.3, I_query=0.3), intent.TAGS.index("B-query")))
        self.assertTrue(intent.slots_agree([row(B_query=0.3, I_query=0.3)], [intent.TAGS.index("I-query")]))
        self.assertFalse(intent.slots_agree([row(B_query=0.2, I_query=0.2, O=0.6)], [intent.TAGS.index("B-query")]))

    def test_frame_rule_refuses_an_unknown_word_left_outside_the_slots(self) -> None:
        # v6 (N4g): a word outside every slot must be a word of some command frame.
        def row(**probs: float) -> list[float]:
            rest = (1.0 - sum(probs.values())) / (len(intent.TAGS) - len(probs))
            return [probs.get(t.replace("-", "_"), rest) for t in intent.TAGS]

        probs = [0.001] * len(intent.INTENTS)
        probs[intent.INTENTS.index("timer.set")] = 1.0 - 0.001 * (len(intent.INTENTS) - 1)
        text = "in 5 minutes remind me to turn off the heater"
        offer = intent.Offer(intent.ALL_CAPABILITIES, ())
        head = [row(O=0.99), row(B_num=0.99), row(I_num=0.99)] + [row(O=0.99)] * 3
        label = [row(B_label=0.99), row(I_label=0.99), row(I_label=0.99)]
        self.assertNotIn("heater", intent.FRAME_WORDS)
        cut = intent.Reading(probs, head + label + [row(O=0.9)])
        self.assertEqual({"route": "chat"}, intent.answer(cut, text, offer))
        whole = intent.Reading(probs, head + label + [row(I_label=0.9)])
        self.assertEqual({"route": "action", "capability": "timer.set",
                          "args": {"minutes": 5, "label": "turn off the heater"}}, intent.answer(whole, text, offer))
        # Frame words outside the slots are fine ("please" is a suffix of the generator).
        polite = intent.Reading(probs, head + label + [row(I_label=0.9), row(O=0.99)])
        self.assertEqual("action", intent.answer(polite, text + " please", offer)["route"])

    def test_frame_words_are_the_generators(self) -> None:
        # The runtime's list must be the frame vocabulary of intent/data/generate.py,
        # computed there from its templates; a word added to one side only fails here.
        spec = importlib.util.spec_from_file_location("intent_generate", ROOT / "intent" / "data" / "generate.py")
        assert spec is not None and spec.loader is not None
        generate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generate)
        self.assertEqual(sorted(intent.FRAME_WORDS), generate.frame_words())

    def test_app_names(self) -> None:
        offered = ("vscode", "calculator", "spotify")
        self.assertEqual("vscode", intent.match_app(["vs", "code"], offered))
        self.assertEqual("calculator", intent.match_app(["calculator", "app"], offered))
        self.assertIsNone(intent.match_app(["photoshop"], offered))
        self.assertIsNone(intent.match_app([], offered))
        self.assertIsNone(intent.match_app(["code"], ("code", "Code")))  # two offered names match: refuse

    def test_normalising_for_the_gate(self) -> None:
        self.assertEqual("eggs", intent.normalise("the eggs"))
        self.assertEqual("exam is on monday", intent.normalise("My exam is on Monday."))
        self.assertEqual("call mom", intent.normalise("to call mom"))

    def test_the_generator_keeps_punctuation_variants_of_hand_written_lines_out(self) -> None:
        # "launch steam?" in training is "launch steam" in a test set; casefold alone let 154 such lines through
        import random
        import re
        spec = importlib.util.spec_from_file_location("intent_generate", ROOT / "intent" / "data" / "generate.py")
        generate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generate)

        def key(text: str) -> str:
            return " ".join(re.findall(r"[a-z0-9]+", text.lower()))

        hand = {key(json.loads(line)["text"]) for path in (ROOT / "intent" / "data").glob("*.jsonl")
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}
        made = {key(text) for _, text, _ in generate.examples(random.Random(20261031), 30_000)}
        self.assertEqual(set(), hand & made)


class ModelFileTests(unittest.TestCase):
    def test_a_damaged_file_is_refused(self) -> None:
        data = MODEL.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            for name, broken in (("magic", b"NOVAINT2" + data[8:]), ("short", data[:-4]), ("long", data + b"\0\0\0\0")):
                with self.subTest(name):
                    path = Path(directory) / name
                    path.write_bytes(broken)
                    with self.assertRaises(intent.ModelError):
                        intent.Model(path)


class AgreesWithTheRustTrainerTests(unittest.TestCase):
    def test_tokens_and_every_probability_match_the_trainer(self) -> None:
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
        self.assertEqual(14, len(cases))
        worst = 0.0
        for case in cases:
            with self.subTest(case["text"]):
                self.assertEqual(case["tokens"], [w.text for w in intent.tokens(case["text"])])
                reading = intent.read(model(), case["text"])
                assert reading is not None
                self.assertEqual(len(case["tags"]), len(reading.tag_probs))
                pairs = list(zip(case["intent"], reading.intent_probs))
                for rust_row, python_row in zip(case["tags"], reading.tag_probs):
                    pairs += list(zip(rust_row, python_row))
                for rust, python in pairs:
                    worst = max(worst, abs(rust - python))
                    self.assertAlmostEqual(rust, python, delta=1e-9)
        print(f"\n[intent] largest Rust/Python probability difference: {worst:.3e}", file=sys.stderr)


class OfferTests(unittest.TestCase):
    def test_an_action_the_schema_does_not_offer_is_chat(self) -> None:
        everything = intent.Offer(intent.ALL_CAPABILITIES, ("spotify",))
        self.assertEqual({"route": "action", "capability": "apps.open", "args": {"app": "spotify"}},
                         intent.decide(model(), "open spotify", everything))
        without_apps = intent.Offer(intent.ALL_CAPABILITIES - {"apps.open"}, ())
        self.assertEqual({"route": "chat"}, intent.decide(model(), "open spotify", without_apps))
        other_apps = intent.Offer(intent.ALL_CAPABILITIES, ("vlc",))
        self.assertEqual({"route": "chat"}, intent.decide(model(), "open spotify", other_apps))

    def test_a_capability_the_schema_does_not_offer_is_chat_even_without_arguments(self) -> None:
        # Added after plant P5 (runtime ignores the offer) passed the test
        # above: apps.open was refused there by the app list, not by the
        # capability check. time.now has no arguments, so only the capability
        # check can refuse it.
        offered = intent.Offer(intent.ALL_CAPABILITIES, ())
        self.assertEqual({"route": "action", "capability": "time.now", "args": {}},
                         intent.decide(model(), "what time is it", offered))
        not_offered = intent.Offer(intent.ALL_CAPABILITIES - {"time.now"}, ())
        self.assertEqual({"route": "chat"}, intent.decide(model(), "what time is it", not_offered))

    def test_documents_carry_their_format_and_title(self) -> None:
        # Sentences that are not in test2 (N4b).
        offer = intent.Offer(intent.ALL_CAPABILITIES, ())
        got = intent.decide(model(), "make a pdf called lab results", offer)
        self.assertEqual({"route": "action", "capability": "docs.create",
                          "args": {"title": "lab results", "format": "pdf", "text": ""}}, got)
        got = intent.decide(model(), "create a text file named packing list", offer)
        self.assertEqual("txt", got["args"]["format"])
        not_offered = intent.Offer(intent.ALL_CAPABILITIES - {"docs.create"}, ())
        self.assertEqual({"route": "chat"}, intent.decide(model(), "make a pdf called lab results", not_offered))

    def test_a_line_too_long_to_read_is_chat(self) -> None:
        offer = intent.Offer(intent.ALL_CAPABILITIES, ("spotify",))
        self.assertEqual({"route": "chat"}, intent.decide(model(), "open spotify " + "now " * 70, offer))

    def test_a_span_cut_inside_a_non_ascii_word_is_chat(self) -> None:
        # tokens are ASCII only: "café" used to come back as the query "caf", "ÉCOLE notes" as "COLE notes"
        offer = intent.Offer(intent.ALL_CAPABILITIES, ("spotify",))
        for words in ("open the café", "find ÉCOLE notes", "open  my   résumé"):
            with self.subTest(words):
                self.assertEqual({"route": "chat"}, intent.decide(model(), words, offer))
        self.assertEqual("report İstanbul", intent.decide(model(), "open the report İstanbul", offer)["args"]["query"])


class ThresholdRuleTests(unittest.TestCase):
    """N4c: the threshold rule counts hand-written dev chat lines read as an action."""

    def test_only_chat_lines_count_and_a_higher_threshold_never_counts_more(self) -> None:
        rows = [
            {"text": "lock the computer now", "route": "chat"},  # labelled chat: an action here counts
            {"text": "what is photosynthesis", "route": "chat"},
            {"text": "open spotify", "route": "action", "capability": "apps.open", "args": {"app": "spotify"}},
        ]
        counts, chat_lines = intent.hand_false_actions(model(), rows, (0.5, 0.99999))
        self.assertEqual(2, chat_lines)
        self.assertEqual(1, counts[0.5])  # "lock the computer now" is read as system.lock
        self.assertLessEqual(counts[0.99999], counts[0.5])


class RouterRunnerTests(unittest.TestCase):
    """The runner as N1 runs it: a subprocess reading the router prompt on stdin."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.actions = [
            ActionSpec("apps.open", "Open an application.", {"app": ChoiceArg(("spotify", "notepad"))}, "open spotify", {"app": "spotify"}),
            ActionSpec("timer.set", "Set a timer.", {"minutes": IntArg(1, 1440), "label": TextArg(0, 40)},
                       "remind me in 10 minutes to stretch", {"minutes": 10, "label": "stretch"}),
            ActionSpec("time.now", "Tell the time.", {}, "what time is it", {}),
        ]
        self.schema = write_schema_file(self.base / "router", self.actions)

    def _router(self, model_path: Path) -> Router:
        # Exactly as config.example.toml runs it: the module as a script, in
        # isolated mode (-I), under llm.py's scrubbed environment (no PYTHONPATH).
        script = ROOT / "novacore" / "src" / "novacore" / "intent.py"
        command = (sys.executable, "-I", str(script), "--model", str(model_path), str(self.schema))
        config = ModelConfig(command=command, timeout_seconds=60, max_output_chars=2000, use_stdin=True)
        return Router(LocalCommandBackend(config, self.base), self.actions)

    def test_the_runner_answers_through_the_n1_parser(self) -> None:
        router = self._router(MODEL)
        route = router.route("remind me in 10 minutes to stretch")
        self.assertEqual(("action", "timer.set", {"minutes": 10, "label": "stretch"}), (route.kind, route.capability, route.args))
        self.assertEqual(("chat", ""), (router.route("what is the volume of a sphere").kind, ""))

    def test_any_fault_is_chat(self) -> None:
        route = self._router(self.base / "no-such-model.bin").route("open spotify")
        self.assertEqual(("chat", ""), (route.kind, route.note))
        self.assertEqual('{"route": "chat"}', intent.run_router(MODEL, self.schema, "no owner line here"))
        self.assertEqual('{"route": "chat"}', intent.run_router(MODEL, self.base / "missing.json", "Owner: open spotify"))


def meets_the_gate(result: dict) -> bool:
    """docs/work-orders.md N4c gate, unchanged: 0 actions on chat lines, at most 2
    wrong actions, at least 85% of the action lines (84 of 98) exactly right."""
    return result["false_actions"] == 0 and result["wrong_actions"] <= 2 and result["right_actions"] >= 84


def on_by_default(example: str) -> bool:
    """Whether a copy of config.example.toml runs NOVA's own model as the router."""
    return "nova-intent.bin" in json.dumps(tomllib.loads(example).get("router", {}))


class GateTests(unittest.TestCase):
    """Owner's decision, 2026-12-25 (decisions.md): the model may ship while it
    fails the gate, but only switched off. It may be on by default only if it
    meets the gate on the unseen set (test6; earlier results: docs/logs/n4-evidence.log,
    n4b-, n4c-, n4e-, n4f-, n4g-evidence.log)."""

    def test_the_model_is_on_by_default_only_if_it_meets_the_gate(self) -> None:
        rows = [json.loads(line) for line in TEST_SET.read_text(encoding="utf-8").splitlines() if line.strip()]
        apps = json.loads(TEST_CONFIG.read_text(encoding="utf-8"))["apps"]
        result = intent.evaluate(model(), rows, apps)
        failures = result.pop("failures")
        report = json.dumps(result) + "\n" + "\n".join(f"{k}: {t!r} -> {g}" for k, t, g in failures)
        self.assertEqual((153, 98, 55), (result["lines"], result["action_lines"], result["chat_lines"]))
        met, on = meets_the_gate(result), on_by_default(EXAMPLE.read_text(encoding="utf-8"))
        print(f"\n[intent] GATE {'MET' if met else 'NOT MET'}, model {'ON' if on else 'OFF'} by default: {json.dumps(result)}")
        self.assertTrue(met or not on, "the model is on by default but does not meet the gate\n" + report)

    def test_each_limit_of_the_gate_counts(self) -> None:
        good = {"right_actions": 84, "wrong_actions": 2, "false_actions": 0}
        self.assertTrue(meets_the_gate(good))
        for change in ({"right_actions": 83}, {"wrong_actions": 3}, {"false_actions": 1}):
            self.assertFalse(meets_the_gate(good | change), change)

    def test_a_switched_on_example_is_noticed(self) -> None:
        # The owner switches the model on by removing "# " from these lines.
        text = EXAMPLE.read_text(encoding="utf-8")
        if on_by_default(text):
            return  # on already, and noticed
        start = text.index("# [router]\n")
        block = "".join(text[start:].splitlines(keepends=True)[:5])
        self.assertTrue(on_by_default(text.replace(block, block.replace("# ", ""))))


if __name__ == "__main__":
    unittest.main()
