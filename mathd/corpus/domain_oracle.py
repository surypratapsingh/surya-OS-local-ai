"""Independent oracle for mathd/corpus/domain_claims.jsonl (lead review of e3914d3, 2026-12-18).
Real-number semantics with Python's math module: sqrt of a negative, ln of x <= 0
and division by zero are undefined. A claim is TRUE if at every grid point both
sides are undefined, or both are defined and agree (rel. tol 1e-9)."""
import json, math, sys
def ev(expr, x):
    env = {"sqrt": math.sqrt, "ln": math.log, "abs": abs, "x": x}
    try:
        v = eval(expr.replace("^", "**"), {"__builtins__": {}}, env)
        return None if isinstance(v, complex) else float(v)
    except (ValueError, ZeroDivisionError):
        return None
grid = [i / 4 for i in range(-40, 41)] + [-1e-3, 1e-3, 7.3, -7.3]
bad = 0
for line in open(sys.argv[1]):
    r = json.loads(line)
    witness = None
    for x in grid:
        a, b = ev(r["lhs"], x), ev(r["rhs"], x)
        if (a is None) != (b is None):
            witness = (x, "one-sided", "lhs" if a is None else "rhs"); break
        if a is not None and not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12):
            witness = (x, "values-differ", None); break
    oracle = "reject" if witness else "verify"
    ce = r.get("counterexample")
    ce_ok = "-"
    if ce:  # does the recorded counterexample point itself show the claim false, in the recorded way?
        x = ce["point"]["x"]; a, b = ev(r["lhs"], x), ev(r["rhs"], x)
        kind = "one-sided" if (a is None) != (b is None) else ("values-differ" if a is not None and not math.isclose(a, b) else "none")
        und = ("lhs" if a is None else "rhs") if kind == "one-sided" else None
        ce_ok = "ok" if kind == ce["kind"] and und == ce.get("undefined") else f"MISMATCH({kind},{und})"
    agree = oracle == r["expect"]
    bad += (not agree) or ce_ok.startswith("MISMATCH")
    print(f'{r["id"]} expect={r["expect"]:6} oracle={oracle:6} {"AGREE" if agree else "DISAGREE"} first_witness={witness} recorded_counterexample={ce_ok}')
print(f"rows disagreeing or with a bad counterexample: {bad}")
sys.exit(1 if bad else 0)
# Usage: python3 -I mathd/corpus/domain_oracle.py mathd/corpus/domain_claims.jsonl
