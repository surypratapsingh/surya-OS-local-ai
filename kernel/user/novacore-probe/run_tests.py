"""K6-13: run NovaCore's own test files and print one line per test.

The same interpreter runs this on Linux and on Nucleus, and
tools/check-k6-novacore.py compares the two. The tests are not changed or
selected here: the arguments are module names, `all` of them on the image.
"""

import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(sys.argv[1])

# A program on Nucleus starts with an empty environment. LC_CTYPE is what
# Python adds by itself when there is no locale.
os.environ.pop("LC_CTYPE", None)
os.environ.update(HOME="/tmp", LANG="C.UTF-8", PATH="/usr/bin", PYTHONDONTWRITEBYTECODE="1")
sys.dont_write_bytecode = True
sys.path[:0] = [str(TESTS), str(TESTS.parent / "src")]


class OneLine(unittest.TestResult):
    """`RESULT <test> <verdict>`, and the traceback of what is not ok."""

    def say(self, test, verdict: str, more: str = "") -> None:
        print(f"RESULT {test.id()} {verdict}", flush=True)
        if more:
            print(more, flush=True)

    def addSuccess(self, test):
        self.say(test, "ok")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.say(test, "FAIL", self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err)
        self.say(test, "ERROR", self.errors[-1][1])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.say(test, "skip " + reason.replace("\n", " "))

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self.say(test, "FAIL", self._exc_info_to_string(err, test))


for name in sys.argv[2:]:
    result = OneLine()
    began = time.monotonic()
    unittest.defaultTestLoader.loadTestsFromName(name).run(result)
    print(f"MODULE {name} ran={result.testsRun} skipped={len(result.skipped)}"
          f" failed={len(result.failures) + len(result.errors)}"
          f" seconds={time.monotonic() - began:.0f}", flush=True)
