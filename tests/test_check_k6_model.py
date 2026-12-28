#!/usr/bin/env python3
"""tools/check-k6-model.py must fail on every kind of difference.

The "Linux" side here is made up, so this runs anywhere; the real comparison is
scripts/test-k6-model.sh.
"""

import importlib.util
from pathlib import Path
import unittest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check-k6-model.py"
spec = importlib.util.spec_from_file_location("check_k6_model", TOOL)
model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model)

TEXT = "The capital of France is Paris. Paris is a city that is known for its art museums."
JSON = '{"city":"Tokyo","country":"Japan"} [end of text]\n\n\n'
LINUX = {"model-text": (TEXT + "\n\n", "exit=0"), "model-json": (JSON, "exit=0")}
LOG = (
    "linux gate:  90 checks passed, 0 failed\n"
    f"K6_RUN_BEGIN model-text\n{TEXT}\n\nK6_RUN_END model-text exit=0\n"
    f"K6_RUN_BEGIN model-json\n{JSON}K6_RUN_END model-json exit=0\n"
    "K6_LISTED_DONE frames_free_before=5 frames_free_after=5\n"
)


class CompareTests(unittest.TestCase):
    def test_equal_answers_pass(self):
        self.assertEqual(model.compare(LOG, LINUX), [])

    def test_every_difference_is_a_problem(self):
        changes = {
            "a word": ("art museums", "arts museums"),
            "exit code": ("model-text exit=0", "model-text exit=1"),
            "missing run": ("K6_RUN_END model-json exit=0\n", ""),
            "unknown run": ("K6_LISTED_DONE", "K6_RUN_BEGIN x\nK6_RUN_END x exit=0\nK6_LISTED_DONE"),
            "unknown call": ("K6_LISTED_DONE", "linux: PID 6 (x) syscall 99 -> -ENOSYS\nK6_LISTED_DONE"),
            "unfinished": ("K6_LISTED_DONE", "K6_LISTED_DON"),
            "leak": ("free_after=5", "free_after=4"),
            "gate": ("90 checks passed, 0 failed", "89 checks passed, 1 failed"),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(LOG.count(old), 1)
                self.assertNotEqual(model.compare(LOG.replace(old, new), LINUX), [])

    def test_two_equal_wrong_answers_are_a_problem(self):
        for label, old, new in (("model-text", "Paris. Paris", "Rome. Rome"), ("model-json", "Tokyo", "Kyoto"),
                                ("model-json", '"Japan"}', '"Japan"')):
            with self.subTest(new):
                self.assertIn(old, LOG)
                linux = {name: (text.replace(old, new), code) for name, (text, code) in LINUX.items()}
                self.assertEqual(len(model.compare(LOG.replace(old, new), linux)), 1)


if __name__ == "__main__":
    unittest.main()
