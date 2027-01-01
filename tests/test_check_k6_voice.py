#!/usr/bin/env python3
"""tools/check-k6-voice.py must fail on every kind of difference.

The "Linux" side here is made up, so this runs anywhere; the real comparison is
scripts/test-k6-voice.sh.
"""

import importlib.util
from pathlib import Path
import unittest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check-k6-voice.py"
spec = importlib.util.spec_from_file_location("check_k6_voice", TOOL)
voice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(voice)

PERSON = "And so, my fellow Americans,\nask not what your country can do for you.\nAsk what you can do for your country.\n"
NOVACORE = """== NovaCore exit=0
[voice] listening. Say "Nova" and a command.
nova> NOVA would set a 5-minute timer (timer.set). Type yes to do it, or no to cancel.
nova> Timer set for 5 minute(s). It rings only while NOVA is running.
[voice] the listener stopped (status 0).

== the end
"""
LINUX = {"voice-person": (PERSON, "exit=0"), "voice-novacore": (NOVACORE, "exit=0")}
LOG = (
    "linux gate:  120 checks passed, 0 failed\n"
    f"K6_RUN_BEGIN voice-person\n{PERSON}K6_RUN_END voice-person exit=0\n"
    f"K6_RUN_BEGIN voice-novacore\n{NOVACORE}K6_RUN_END voice-novacore exit=0\n"
    "K6_LISTED_DONE frames_free_before=5 frames_free_after=5\n"
)


class CompareTests(unittest.TestCase):
    def test_equal_runs_pass(self):
        self.assertEqual(voice.compare(LOG, LINUX), [])

    def test_every_difference_is_a_problem(self):
        changes = {
            "a word": ("fellow Americans", "fellow American"),
            "a comma": ("And so, my", "And so my"),
            "exit code": ("voice-person exit=0", "voice-person exit=1"),
            "missing run": ("K6_RUN_END voice-novacore exit=0\n", ""),
            "unknown run": ("K6_LISTED_DONE", "K6_RUN_BEGIN x\nK6_RUN_END x exit=0\nK6_LISTED_DONE"),
            "unknown call": ("K6_LISTED_DONE", "linux: PID 6 (x) syscall 99 -> -ENOSYS\nK6_LISTED_DONE"),
            "unfinished": ("K6_LISTED_DONE", "K6_LISTED_DON"),
            "leak": ("free_after=5", "free_after=4"),
            "gate": ("120 checks passed, 0 failed", "119 checks passed, 1 failed"),
        }
        for name, (old, new) in changes.items():
            with self.subTest(name):
                self.assertEqual(LOG.count(old), 1)
                self.assertNotEqual(voice.compare(LOG.replace(old, new), LINUX), [])

    def test_two_equal_wrong_runs_are_a_problem(self):
        for old, new in (
            ("Ask what you can do", "Ask what we can do"),  # misheard
            (PERSON, ""),  # heard nothing
            ("nova> Timer set for 5 minute(s). It rings only while NOVA is running.\n", ""),  # the yes was not heard
            ("5-minute", "9-minute"),
            # The sentence that was not for NOVA got an answer.
            ("[voice] the listener", "nova> The market is closed.\n[voice] the listener"),
        ):
            with self.subTest(new):
                self.assertIn(old, LOG)
                linux = {name: (text.replace(old, new), code) for name, (text, code) in LINUX.items()}
                self.assertEqual(len(voice.compare(LOG.replace(old, new), linux)), 1)


if __name__ == "__main__":
    unittest.main()
