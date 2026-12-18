"""/study, /answer and /score in the CLI, checked against the real mathd-cli and the shipped pack."""

from __future__ import annotations

import os
from pathlib import Path
import unittest

from novacore import cli
from novacore.study import find_mathd_cli

from test_cli_extra import CliBase

PACK = Path(__file__).resolve().parent.parent / "packs" / "calculus-starter.jsonl"
MATHD = find_mathd_cli()
if MATHD is None and os.environ.get("NOVA_REQUIRE_MATHD") == "1":
    raise RuntimeError("NOVA_REQUIRE_MATHD=1 but mathd-cli was not found")

RIGHT = {
    "d1": "x^2",
    "d2": "x^3 + x + C",
    "d3": "sin(x)",
    "a1": "x^2 + 2*x + 1",
    "a2": "1",
    "e1": "2, 3",
    "e2": "4",
    "f1": "(x - 3) * (x + 3)",
    "f2": "(x + 2) * (x + 3)",
}
WRONG = {
    "d1": "x^3",
    "d2": "x^3",
    "d3": "-sin(x)",
    "a1": "x^2 + 1",
    "a2": "0",
    "e1": "2, 4",
    "e2": "5",
    "f1": "(x - 3) * (x - 3)",
    "f2": "(x + 1) * (x + 6)",
}


class StudyWithoutPack(CliBase):
    def test_answer_and_score_need_a_pack(self) -> None:
        for line in ["/answer d1 x^2", "/score"]:
            rc, _, err = self.msg(line)
            self.assertEqual(rc, 2)
            self.assertIn("use /study FILE first", err)

    def test_study_usage_and_missing_file(self) -> None:
        rc, _, err = self.msg("/study")
        self.assertEqual((rc, "usage: /study FILE" in err), (2, True))
        rc, _, err = self.msg(f"/study {self.tmp / 'nope.jsonl'}")
        self.assertEqual(rc, 2)
        self.assertIn("not found", err)

    def test_help_lists_study_commands(self) -> None:
        _, out, _ = self.msg("/help")
        for name in ["/study FILE", "/answer ID ANSWER", "/score"]:
            self.assertIn(name, out)


@unittest.skipIf(MATHD is None, "mathd-cli is not built; scripts/check.sh builds it first")
class StudyWithMathd(CliBase):
    def session(self, answers: dict[str, str]) -> str:
        lines = [f"/study {PACK}"] + [f"/answer {k} {v}" for k, v in answers.items()] + ["/score", "/quit"]
        rc, out, _ = self.run_cli(stdin_lines=lines)
        self.assertEqual(rc, 0)
        return out

    def test_every_right_answer_in_the_pack_verifies(self) -> None:
        out = self.session(RIGHT)
        self.assertIn("Loaded 9 questions", out)
        for qid in RIGHT:
            self.assertIn(f"{qid}: Verified (points_tested", out)
        self.assertIn("9 of 9 questions verified correct", out)

    def test_every_wrong_answer_in_the_pack_fails(self) -> None:
        # Plant: each wrong answer must come back Failed, never Verified.
        out = self.session(WRONG)
        for qid in WRONG:
            self.assertIn(f"{qid}: Failed", out)
            self.assertNotIn(f"{qid}: Verified", out)
        self.assertIn("0 of 9 questions verified correct", out)

    def test_retry_after_a_wrong_answer_counts_once(self) -> None:
        out = self.session({"d1": "x^3"} | {"d1 ": "x^2"})
        self.assertIn("d1: Failed", out)
        self.assertIn("d1: Verified", out)
        self.assertIn("1 of 9 questions verified correct (1 answered, 2 attempts", out)

    def test_unknown_id_and_bad_usage_keep_the_session_alive(self) -> None:
        rc, out, _ = self.run_cli(
            stdin_lines=[f"/study {PACK}", "/answer zz 1", "/answer d1", "/answer d1 x^2", "/quit"]
        )
        self.assertEqual(rc, 0)
        self.assertIn("unknown question id: zz", out)
        self.assertIn("usage: /answer ID ANSWER", out)
        self.assertIn("d1: Verified", out)


class StudyWithoutMathd(CliBase):
    def test_missing_mathd_logs_a_demand_and_guesses_nothing(self) -> None:
        demands = cli.DemandStore(self.tmp / "d.jsonl")
        desk = cli.StudyDesk(demands, mathd_cli=self.tmp / "no-such-mathd")
        self.assertIn("will be logged as demands", desk.open(str(PACK)))
        reply = desk.answer("d1 x^2")
        self.assertIn("not marked", reply)
        self.assertNotIn("Verified", reply)
        self.assertEqual(len(demands.list()), 1)


if __name__ == "__main__":
    unittest.main()
