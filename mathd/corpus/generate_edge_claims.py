"""Writes mathd/corpus/edge_claims.jsonl: claims that random sample points and a
fixed tolerance get wrong (docs/reviews/mathd-claude-2026-12-26.log, B1 and B2),
each next to a true claim that looks like it.

SymPy decides, not mathd. A false claim needs a point at which SymPy finds, in
exact arithmetic, a difference or a side without a real value there and on both
sides of the point. A true claim needs simplify(lhs - rhs) == 0 and no such
point on a grid; `gap` is a single point at which one side has no value.

Usage: python3 mathd/corpus/generate_edge_claims.py   (needs SymPy 1.14)
"""
import itertools
import json
import pathlib

import sympy as sp

X, Y = sp.symbols("x y", real=True)
NAMES = {"x": X, "y": Y, "ln": sp.log, "abs": sp.Abs, "e": sp.E, "pi": sp.pi, "sqrt": sp.sqrt, "sin": sp.sin,
         "cos": sp.cos, "tan": sp.tan, "exp": sp.exp}

# (lhs, rhs, the claim is true)
CLAIMS = [
    # Constants, one calculation: B1.
    ("1000000000 + 1", "1000000000", False), ("1000000000 + 1", "1000000001", True),
    ("1000000 + 0.0005", "1000000", False), ("1000000 + 0.0005", "1000000.0005", True),
    ("9007199254740993", "9007199254740992", False), ("9007199254740992 + 1", "9007199254740993", True),
    ("0.1 + 0.2", "0.3", True), ("0.1 + 0.2", "0.30000000001", False),
    ("1/3", "0.333333333333", False), ("1/3 + 1/6", "1/2", True),
    ("10^18 + 1", "10^18", False), ("10^18 * 10", "10^19", True),
    ("2^200 + 1", "2^200", False), ("2^200 * 2", "2^201", True),
    ("2^0.5 * 2^0.5", "2", True), ("sqrt(2)^2", "2", True), ("sqrt(2)", "1.4142135624", False),
    ("pi", "3.1415926536", False), ("sin(pi)", "0", True), ("sin(pi)", "0.0000000000001", False),
    ("exp(1)", "e", True), ("ln(e^5)", "5", True), ("ln(e^5)", "5.00000000001", False),
    ("sqrt(10^10)", "100000", True), ("(-8)^3", "-512", True), ("2^(-3)", "0.125", True),
    # Large factors hide a term: B1 with variables.
    ("1000000000000000*x + 1", "1000000000000000*x", False),
    ("1000000000000000*x + 1", "1 + 1000000000000000*x", True),
    ("100000000000000000*x + 1", "100000000000000000*x", False),
    ("10000000000*cos(x) + 1", "10000000000*cos(x)", False),
    ("10000000000*cos(x) + 1", "1 + 10000000000*cos(x)", True),
    ("100000000000000000*sin(x) + 1", "100000000000000000*sin(x)", False),
    ("10^40*cos(x) + 1", "10^40*cos(x)", False), ("10^40*cos(x)*2", "2*10^40*cos(x)", True),
    # sin(2*pi*x) is 0 at every whole and half number.
    ("10000000000*exp(x) + sin(2*pi*x)", "10000000000*exp(x)", False),
    ("0.0000000001*x", "0", False), ("0.0000000001*x*10000000000", "x", True),
    ("x*y*1000000000000 + y", "x*y*1000000000000", False),
    ("x^2 + 0.0000001*x", "x^2", False),
    # Off the sampled range: B2.
    ("abs(x - 100)", "100 - x", False), ("abs(x - 100)", "abs(100 - x)", True),
    ("abs(x + 5000)", "x + 5000", False), ("abs(x^2 + 100)", "x^2 + 100", True),
    ("sqrt((x - 30)^2)", "30 - x", False), ("sqrt((x - 30)^2)", "abs(x - 30)", True),
    ("sqrt(x + 50)^2", "x + 50", False), ("sqrt(x^2 + 50)^2", "x^2 + 50", True),
    ("ln((x + 40)^2)", "2*ln(x + 40)", False), ("ln((x + 40)^2)", "ln(abs(x + 40)^2)", True),
    ("sqrt(300 - x)^2", "300 - x", False),
    ("abs(x*y + 200)", "x*y + 200", False), ("abs(3*x - 70)", "70 - 3*x", False),
    ("abs(x - y - 90)", "90 + y - x", False), ("abs(x - y - 90)", "abs(y - x + 90)", True),
    # A side without a value at single points: true for this project, with a note.
    ("(x^2 - 1)/(x - 1)", "x + 1", True), ("x/x", "1", True), ("(x^2 - y^2)/(x - y)", "x + y", True),
    ("(x^2 - 2401)/(x - 49)", "x + 49", True), ("(6*x^2 - 11*x - 7)/(3*x - 7)", "2*x + 1", True),
    ("1/(1/x)", "x", True), ("x^2 - x + x", "x^2", True),
]


def real(expr, at):
    """The value at a point, or None if some part of `expr` is not real there."""
    for part in sp.preorder_traversal(expr):
        v = part.subs(at)
        if v.has(sp.zoo, sp.nan, sp.oo) or v.is_real is False:
            return None
    return v if expr.is_Atom else expr.subs(at)


def parse(text):
    # Decimals become fractions; nothing is evaluated or cancelled.
    return sp.parsing.sympy_parser.parse_expr(text.replace("^", "**"), local_dict=NAMES, evaluate=False,
        transformations=sp.parsing.sympy_parser.standard_transformations + (sp.parsing.sympy_parser.rationalize,))


def compare(lhs, rhs, at):
    a, b = real(lhs, at), real(rhs, at)
    if (a is None) != (b is None):
        return "lhs" if a is None else "rhs"
    if a is not None and sp.simplify(a - b) != 0:
        return "differ"
    return None


GRID = [sp.Rational(n) for n in (0, 1, -1, 7, -7, 49, 400, -400, 6000, -6000)] + [sp.Rational(7, 3), sp.Rational(1, 2)]
STEP = {X: sp.Rational(1, 20), Y: sp.Rational(1, 30)}


def examine(lhs, rhs):
    names = sorted(lhs.free_symbols | rhs.free_symbols, key=str)
    gap = None
    for values in itertools.product(GRID, repeat=len(names)):
        at = dict(zip(names, values))
        kind = compare(lhs, rhs, at)
        if kind == "differ":
            return at, kind, None
        if kind:
            near = [{n: v + sign * STEP[n] for n, v in at.items()} for sign in (1, -1)]
            if any(compare(lhs, rhs, p) == kind for p in near):
                return at, kind, None
            gap = gap or kind
    return None, None, gap


rows = []
for n, (left, right, true) in enumerate(CLAIMS, 1):
    lhs, rhs = parse(left), parse(right)
    point, kind, gap = examine(lhs, rhs)
    zero = sp.simplify(lhs.doit() - rhs.doit()) == 0
    assert (point is None) == true, (left, right, point, kind)
    assert not true or zero, (left, right)
    row = {"id": f"edge-{n:03}", "lhs": left, "rhs": right, "true": true}
    if point is not None:
        row["counterexample"] = {str(k): str(v) for k, v in point.items()}
        row["kind"] = kind
    if gap:
        row["gap"] = gap
    rows.append(row)
out = pathlib.Path(__file__).with_name("edge_claims.jsonl")
out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")
print(f"{len(rows)} claims, {sum(r['true'] for r in rows)} true, {sum('gap' in r for r in rows)} with a gap; SymPy {sp.__version__}")
