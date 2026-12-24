#!/usr/bin/env python3
"""Write the claims the K6-8 gate runs through mathd-cli, one per line.

Every problem in mathd/corpus/ground_truth.jsonl gives one claim with SymPy's
right answer; every entry of wrong_answers.jsonl gives one with a wrong answer.
The strings follow `CorpusProblem::claim_string_for_answer` in
mathd/src/bin/mathd-cli.rs. A second file says what SymPy decided for each
line ("true" or "false"), which is where the expected verdict comes from.

Usage: gen-k6-claims.py <claims.txt> <expected.txt> [step]
With a step, every step-th claim is kept (the corpus is ordered by topic, so
this still touches every topic).
"""

import json
from pathlib import Path
import sys

CORPUS = Path(__file__).resolve().parent.parent / "mathd" / "corpus"


def claim(problem: dict, answer: dict) -> str:
    kind = problem["kind"]
    if kind == "integral":
        return f"integral ({problem['var']}): {problem['integrand']} -> {answer['claimed_antiderivative']}"
    if kind == "identity":
        return f"identity: {problem['lhs']} == {answer['rhs']}"
    if kind == "equation":
        roots = ", ".join(repr(float(r)).removesuffix(".0") for r in answer["claimed_roots"])
        return f"equation ({problem['var']}): {problem['lhs']} == {problem['rhs']} [roots: {roots}]"
    if kind == "factorisation":
        return f"factorisation: {problem['original']} == " + " * ".join(f"({f})" for f in answer["claimed_factors"])
    raise SystemExit(f"gen-k6-claims: unknown kind {kind!r} in {problem['id']}")


def rows(name: str) -> list[dict]:
    return [json.loads(line) for line in (CORPUS / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> int:
    if len(sys.argv) not in (3, 4):
        print(__doc__)
        return 2
    problems = {row["id"]: row for row in rows("ground_truth.jsonl")}
    out = [(claim(p, p), p["sympy_verification"]["verified"]) for p in problems.values()]
    for row in rows("wrong_answers.jsonl"):
        for wrong in row["wrong_answers"]:
            out.append((claim(problems[row["id"]], wrong), wrong["sympy_verification"]["verified"]))
    total = len(out)
    out = out[:: int(sys.argv[3]) if len(sys.argv) == 4 else 1]
    for text, _ in out:
        if "\n" in text or not text.isascii():
            raise SystemExit(f"gen-k6-claims: cannot carry {text!r}")
    Path(sys.argv[1]).write_text("".join(f"{t}\n" for t, _ in out), encoding="ascii", newline="\n")
    Path(sys.argv[2]).write_text("".join(f"{str(v).lower()}\n" for _, v in out), encoding="ascii", newline="\n")
    print(f"gen-k6-claims: {len(out)} of {total} claims, {sum(v for _, v in out)} true by SymPy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
