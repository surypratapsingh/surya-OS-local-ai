"""Tests for tools/check_intent_test_set.py on a temporary intent/data tree.

Expected results are written by hand from the checker's documented rules (its
docstring): a test line that also appears in another file of the data folder,
ignoring case, spacing and end punctuation, is an overlap and the exit is 1.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check_intent_test_set.py"
APPS = ["notepad", "chrome"]


def row(text, cap=None, args=None):
    if cap is None:
        return {"text": text, "route": "chat"}
    return {"text": text, "route": "action", "capability": cap, "args": args}


class CheckIntentTestSet(unittest.TestCase):
    def run_tool(self, test_rows, train_lines=(), other_rows=()):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            (data / "test2-config.json").write_text(json.dumps({"apps": APPS}))
            (data / "train.tsv").write_text("".join(f"chat\t{t}\tO\n" for t in train_lines), encoding="utf-8")
            (data / "test5.jsonl").write_text("".join(json.dumps(r) + "\n" for r in other_rows), encoding="utf-8")
            test = data / "test6.jsonl"
            test.write_text("".join(json.dumps(r) + "\n" for r in test_rows), encoding="utf-8")
            done = subprocess.run([sys.executable, "-I", str(TOOL), str(test), str(data)],
                                  capture_output=True, text=True)
            return done.returncode, done.stdout

    def test_clean_set_exits_0(self):
        rc, out = self.run_tool([row("open notepad", "apps.open", {"app": "notepad"}), row("hello there")],
                                train_lines=["launch chrome"], other_rows=[row("good day")])
        self.assertEqual(rc, 0, out)
        self.assertIn("overlap with existing data: {}", out)

    def test_overlap_with_training_text_column_is_caught(self):
        # Text sits in column 2 of train.tsv; case and end punctuation are ignored.
        rc, out = self.run_tool([row("Hello There!")], train_lines=["hello there"])
        self.assertEqual(rc, 1, out)
        self.assertIn("'hello there': 'train.tsv'", out)

    def test_overlap_with_another_test_set_is_caught(self):
        rc, out = self.run_tool([row("good  day")], other_rows=[row("good day")])
        self.assertEqual(rc, 1, out)
        self.assertIn("test5.jsonl", out)

    def test_app_outside_config_and_wrong_keys_are_caught(self):
        rc, out = self.run_tool([row("open steam", "apps.open", {"app": "steam"})])
        self.assertEqual(rc, 1, out)
        self.assertIn("apps not in config: ['steam']", out)
        rc, out = self.run_tool([row("open notepad", "apps.open", {"name": "notepad"})])
        self.assertEqual(rc, 1, out)
        self.assertIn("bad arg keys: ['open notepad']", out)

    def test_duplicate_inside_the_set_is_caught(self):
        rc, out = self.run_tool([row("hi nova"), row("Hi nova.")])
        self.assertEqual(rc, 1, out)
        self.assertIn("duplicates inside: ['hi nova']", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
