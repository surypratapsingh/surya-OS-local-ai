//! B5 verifier: numerical verification of mathematical claims over independent domains.
//! Work order B5 (`docs/work-orders.md`, "B5 · The verifier").
//!
//! Signatures:
//! - `verify_integral(integrand, claimed_antiderivative, var) -> Verdict`
//! - `verify_equation_solution(equation, claimed_roots, var)  -> Verdict`
//! - `verify_identity(lhs, rhs, vars)                          -> Verdict`
//! - `verify_factorisation(original, claimed_factors)          -> Verdict`
//!
//! Verdict carries:
//! - `Verified { evidence: Evidence }`
//! - `Failed { counterexample: Point, expected: f64, got: f64 }`
//! - `FailedDomain { counterexample: Point, undefined: Side, defined_value: f64 }`
//! - `Unverifiable { reason: String }`
//!
//! V8 strict domain rule (owner decision, `decisions.md` 2026-10-30): if one
//! side of a claim evaluates to a finite value at a sample point and the other
//! side does not, the claim is Failed at that point. If neither side is
//! defined, the point is skipped as before. The NOVA meaning of "true" is
//! "equal at every real point where either side is defined".
//!
//! What is checked of that: 16 sample points, then the points of
//! `exact::critical_points`. A claim without variables is compared as
//! fractions, or within the rounding error of its own calculation. Not refuted:
//! a side without a value at single points only (`identity_gap` finds those that
//! are fractions), and for a claim with variables a difference below
//! `VERIFIER_TOLERANCE` at every point tried.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use crate::differentiator::differentiate;
use crate::evaluator::eval_at;
use crate::exact::{
    bounded, critical_points, exact, has_long_decimal, Bounded, Exact, NoValue, Ratio,
};
use crate::parser::{BinOp, Expr, Function, UnaryOp};

pub type Ast = Expr;
pub type Point = HashMap<String, f64>;

/// Minimum number of domain-valid test points required to confirm a claim.
pub const MIN_TEST_POINTS: usize = 8;

/// Default target sample points attempted across domains.
pub const TARGET_SAMPLE_POINTS: usize = 16;

/// Relative and absolute numerical tolerance for verification.
pub const VERIFIER_TOLERANCE: f64 = 1e-9;

/// Evidence recorded on successful verification.
#[derive(Debug, Clone, PartialEq)]
pub struct Evidence {
    pub points_tested: usize,
    pub max_relative_error: f64,
}

/// Which side of a claim was undefined at a `FailedDomain` counterexample
/// point (`undefined` names the side that has no value there).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Side {
    Lhs,
    Rhs,
}

/// The verification outcomes specified by work order B5, plus the V8 strict
/// domain verdict approved in `docs/team.md` 2026-10-30 06:40.
#[derive(Debug, Clone, PartialEq)]
pub enum Verdict {
    /// The claim was confirmed numerically at >= 8 points across the domain.
    Verified { evidence: Evidence },
    /// The claim failed at a specific counterexample point.
    Failed {
        counterexample: Point,
        expected: f64,
        got: f64,
    },
    /// The claim failed the strict domain rule: at `counterexample` exactly one
    /// side was a finite value and the other side was undefined (V8).
    FailedDomain {
        counterexample: Point,
        undefined: Side,
        defined_value: f64,
    },
    /// The claim could not be verified with confidence (e.g. empty domain, unsupported form).
    Unverifiable { reason: String },
}

impl Verdict {
    pub fn is_verified(&self) -> bool {
        matches!(self, Verdict::Verified { .. })
    }

    /// A domain mismatch is a failure, not a verification: the CLI prints
    /// `Verdict: Failed` and exits 2 for `FailedDomain` too (V8).
    pub fn is_failed(&self) -> bool {
        matches!(self, Verdict::Failed { .. } | Verdict::FailedDomain { .. })
    }

    pub fn is_unverifiable(&self) -> bool {
        matches!(self, Verdict::Unverifiable { .. })
    }
}

/// Representation of an equation LHS = RHS.
#[derive(Debug, Clone, PartialEq)]
pub struct Equation {
    pub lhs: Ast,
    pub rhs: Ast,
}

impl Equation {
    pub fn new(lhs: Ast, rhs: Ast) -> Self {
        Self { lhs, rhs }
    }

    pub fn equals_zero(lhs: Ast) -> Self {
        Self {
            lhs,
            rhs: Expr::Integer(0),
        }
    }
}

impl From<Ast> for Equation {
    fn from(expr: Ast) -> Self {
        Self::equals_zero(expr)
    }
}

// ---------------------------------------------------------------- Variable extraction

/// Collect all variable names referenced in an expression AST into a sorted set.
pub fn extract_variables(expr: &Ast, vars: &mut BTreeSet<String>) {
    match expr {
        Expr::Integer(_) | Expr::Decimal(_) | Expr::Constant(_) => {}
        Expr::Variable(name) => {
            vars.insert(name.clone());
        }
        Expr::UnaryOp { operand, .. } => {
            extract_variables(operand, vars);
        }
        Expr::BinOp { left, right, .. } => {
            extract_variables(left, vars);
            extract_variables(right, vars);
        }
        Expr::Call { args, .. } => {
            for arg in args {
                extract_variables(arg, vars);
            }
        }
    }
}

// ---------------------------------------------------------------- PRNG for deterministic sampling

/// Minimal std-only XorShift64 PRNG.
#[derive(Debug, Clone)]
pub struct VerifierRng {
    state: u64,
}

impl VerifierRng {
    pub fn new(seed: u64) -> Self {
        Self {
            state: if seed == 0 {
                0x517c_c1b7_2722_0a95
            } else {
                seed
            },
        }
    }

    pub fn next_u64(&mut self) -> u64 {
        let mut x = self.state;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.state = x;
        x
    }

    pub fn next_f64(&mut self, min: f64, max: f64) -> f64 {
        let t = (self.next_u64() >> 11) as f64 / ((1u64 << 53) as f64);
        min + t * (max - min)
    }
}

// ---------------------------------------------------------------- Core verification engine

/// Verify that two expressions `lhs` and `rhs` evaluate to identical values
/// across at least `MIN_TEST_POINTS` random points drawn from sensible domains.
pub fn verify_equivalence(lhs: &Ast, rhs: &Ast, vars: &[&str]) -> Verdict {
    check_equivalence(lhs, rhs, vars, None)
}

/// `verify_equivalence`; for an integral, `lhs` is the derivative and
/// `antiderivative` what it is the derivative of.
fn check_equivalence(lhs: &Ast, rhs: &Ast, vars: &[&str], antiderivative: Option<&Ast>) -> Verdict {
    let mut rng = VerifierRng::new(0x9172_6305_4b5e_1101);
    let mut points_tested = 0;
    let mut max_relative_error: f64 = 0.0;

    // Sensible domain regions:
    // 1. Standard positive [0.2, 4.0] (safe for ln, sqrt, non-integer powers)
    // 2. Small fractions [0.05, 0.95]
    // 3. Moderate positive [1.0, 8.0]
    // 4. Negative domain [-4.0, -0.2] (for expressions without ln/sqrt)
    // 5. General real [-3.0, 3.0]
    let regions: [(f64, f64); 5] = [
        (0.2, 4.0),
        (0.05, 0.95),
        (1.0, 8.0),
        (-4.0, -0.2),
        (-3.0, 3.0),
    ];

    // If there are no variables, verify as constant expressions
    if vars.is_empty() {
        let empty_point = HashMap::new();
        match (eval_at(lhs, &empty_point), eval_at(rhs, &empty_point)) {
            (Ok(g), Ok(e)) => {
                // V8 strict rule: exactly one side a finite value -> FailedDomain.
                if g.is_finite() && !e.is_finite() {
                    return Verdict::FailedDomain {
                        counterexample: empty_point,
                        undefined: Side::Rhs,
                        defined_value: g,
                    };
                }
                if e.is_finite() && !g.is_finite() {
                    return Verdict::FailedDomain {
                        counterexample: empty_point,
                        undefined: Side::Lhs,
                        defined_value: e,
                    };
                }
                if !g.is_finite() || !e.is_finite() {
                    return Verdict::Unverifiable {
                        reason: "constant expressions evaluated to non-finite value".to_string(),
                    };
                }
                let diff = (g - e).abs();
                let scale = e.abs().max(1.0);
                if diff > VERIFIER_TOLERANCE * scale {
                    return Verdict::Failed {
                        counterexample: empty_point,
                        expected: e,
                        got: g,
                    };
                }
                if let Some(refuted) = refute_constant(lhs, rhs) {
                    return refuted;
                }
                return Verdict::Verified {
                    evidence: Evidence {
                        // For claims with no free variables, a single evaluation of
                        // LHS and RHS is exhaustive (honest count per AGENTS.md rule 10; V7).
                        points_tested: 1,
                        max_relative_error: diff / scale,
                    },
                };
            }
            // V8 strict rule: one side a finite value, the other side an
            // error -> the claim is Failed at that point, not Unverifiable.
            (Ok(g), Err(_)) if g.is_finite() => {
                return Verdict::FailedDomain {
                    counterexample: empty_point,
                    undefined: Side::Rhs,
                    defined_value: g,
                };
            }
            (Err(_), Ok(e)) if e.is_finite() => {
                return Verdict::FailedDomain {
                    counterexample: empty_point,
                    undefined: Side::Lhs,
                    defined_value: e,
                };
            }
            (Err(err), _) => {
                // Both sides undefined, or the defined side is non-finite:
                // a constant claim has only this point, so it cannot be verified.
                return Verdict::Unverifiable {
                    reason: format!("failed to evaluate LHS: {:?}", err),
                };
            }
            (_, Err(err)) => {
                return Verdict::Unverifiable {
                    reason: format!("failed to evaluate RHS: {:?}", err),
                };
            }
        }
    }

    let mut candidate_pool: Vec<Point> = Vec::new();

    // 1. Generate diverse random points round-robin across sensible regions.
    // Round-robin ensures negative and mixed domains are sampled immediately
    // alongside positive ones (fixing finding V1).
    for _ in 0..15 {
        for &(min, max) in &regions {
            let mut pt = HashMap::new();
            for &var in vars {
                pt.insert(var.to_string(), rng.next_f64(min, max));
            }
            candidate_pool.push(pt);
        }
    }

    // 2. Add fixed deterministic points spanning positive and negative domains
    let fixed_values = [
        -2.5,
        -1.414,
        -0.73,
        -0.37,
        0.37,
        0.73,
        1.414,
        std::f64::consts::E,
        std::f64::consts::PI,
        2.5,
    ];
    for (i, &val) in fixed_values.iter().enumerate() {
        let mut pt = HashMap::new();
        for (j, &var) in vars.iter().enumerate() {
            let offset = ((i + j) % fixed_values.len()) as f64 * 0.1;
            pt.insert(var.to_string(), val + offset);
        }
        candidate_pool.push(pt);
    }

    // Sample points at which a false claim of this kind would have shown.
    let mut clear_points = 0;

    // Evaluate candidates
    for pt in candidate_pool {
        let eval_l = eval_at(lhs, &pt);
        let eval_r = eval_at(rhs, &pt);

        match (eval_l, eval_r) {
            (Ok(g), Ok(e)) => {
                // V8 strict rule: exactly one side is a finite value here.
                // Both sides non-finite means neither side is defined: skip.
                if g.is_finite() && !e.is_finite() {
                    return Verdict::FailedDomain {
                        counterexample: pt,
                        undefined: Side::Rhs,
                        defined_value: g,
                    };
                }
                if e.is_finite() && !g.is_finite() {
                    return Verdict::FailedDomain {
                        counterexample: pt,
                        undefined: Side::Lhs,
                        defined_value: e,
                    };
                }
                if !g.is_finite() || !e.is_finite() {
                    continue;
                }

                let diff = (g - e).abs();
                let scale = e.abs().max(1.0);
                let rel_err = diff / scale;

                if diff > VERIFIER_TOLERANCE * scale {
                    return Verdict::Failed {
                        counterexample: pt,
                        expected: e,
                        got: g,
                    };
                }

                let at = surely(&pt);
                if let (Ok(l), Ok(r)) = (bounded(lhs, &at), bounded(rhs, &at)) {
                    if certainly_differ(l, r) {
                        return Verdict::Failed {
                            counterexample: pt,
                            expected: e,
                            got: g,
                        };
                    }
                    if is_clear(l, r) {
                        clear_points += 1;
                    }
                }

                points_tested += 1;
                max_relative_error = max_relative_error.max(rel_err);

                if points_tested >= TARGET_SAMPLE_POINTS {
                    break;
                }
            }
            // V8 strict rule: one side a finite value, the other an error
            // (or, below, a side that is not a finite value) -> FailedDomain.
            (Ok(g), Err(_)) if g.is_finite() => {
                return Verdict::FailedDomain {
                    counterexample: pt,
                    undefined: Side::Rhs,
                    defined_value: g,
                };
            }
            (Err(_), Ok(e)) if e.is_finite() => {
                return Verdict::FailedDomain {
                    counterexample: pt,
                    undefined: Side::Lhs,
                    defined_value: e,
                };
            }
            (Err(_), _) | (_, Err(_)) => {
                // Neither side is a finite value at this point: outside the
                // common domain of the expressions, skip it (V8 keeps this).
                continue;
            }
        }
    }

    if points_tested >= MIN_TEST_POINTS {
        match refute(lhs, rhs, vars, antiderivative) {
            Err(refuted) => return refuted,
            Ok(passed) if clear_points + passed.agreeing < MIN_TEST_POINTS => {
                return Verdict::Unverifiable {
                    reason: "a term of the claim is lost in rounding at the points tested"
                        .to_string(),
                }
            }
            Ok(_) => {}
        }
        Verdict::Verified {
            evidence: Evidence {
                points_tested,
                max_relative_error,
            },
        }
    } else {
        Verdict::Unverifiable {
            reason: format!(
                "insufficient domain points tested (tested {} valid points, minimum is {})",
                points_tested, MIN_TEST_POINTS
            ),
        }
    }
}

// ---------------------------------------------------------------- A second look at claims that passed

/// `pt` with every value taken as exact.
fn surely(pt: &Point) -> HashMap<String, Bounded> {
    pt.iter()
        .map(|(name, v)| (name.clone(), Bounded::sure(*v)))
        .collect()
}

/// The two values differ by more than rounding explains. Differences up to
/// `VERIFIER_TOLERANCE` are let through: `tests/mutant_kills.rs` (M09) asks for
/// `x + 1 / 100000000000 == x` to be Verified.
fn certainly_differ(l: Bounded, r: Bounded) -> bool {
    let diff = (l.value - r.value).abs() * (1.0 - 1e-9);
    diff > l.error + r.error && diff > VERIFIER_TOLERANCE
}

/// Agreement here is evidence: no term was lost, and rounding is small.
fn is_clear(l: Bounded, r: Bounded) -> bool {
    let scale = r.value.abs().max(1.0);
    !l.lost_a_term && !r.lost_a_term && l.error + r.error <= VERIFIER_TOLERANCE * scale
}

/// One side of a claim at a point given as fractions.
enum Look {
    Exact(Ratio),
    Rounded(Bounded),
    Undefined,
    Unsure,
}

fn look(expr: &Ast, at: &BTreeMap<String, Ratio>) -> Look {
    match exact(expr, at) {
        Exact::Value(v) => return Look::Exact(v),
        Exact::Undefined => return Look::Undefined,
        Exact::Unknown => {}
    }
    let at = at
        .iter()
        .map(|(name, v)| (name.clone(), Bounded::of(*v)))
        .collect();
    match bounded(expr, &at) {
        Ok(v) => Look::Rounded(v),
        Err(NoValue::Undefined) => Look::Undefined,
        Err(NoValue::Unsure) => Look::Unsure,
    }
}

impl Look {
    fn value(&self) -> Option<Bounded> {
        match self {
            Look::Exact(v) => Some(Bounded::of(*v)),
            Look::Rounded(v) => Some(*v),
            Look::Undefined | Look::Unsure => None,
        }
    }
}

/// What the critical points say about a claim they do not refute.
struct Passed {
    /// Different points at which both sides are the same fraction.
    agreeing: usize,
    /// A single point at which one side has no value and the other has.
    gap: Option<(Point, Side)>,
}

/// The side without a value and the value of the other, if exactly one side
/// certainly has none. An integral claims that F' = f where f is defined, so a
/// point without f does not count, nor one where only the formula for F' has no
/// value although F has one (x*sqrt(x) at 0).
fn one_sided(
    l: &Look,
    r: &Look,
    at: &BTreeMap<String, Ratio>,
    antiderivative: Option<&Ast>,
) -> Option<(Side, Bounded)> {
    match (l, r) {
        (Look::Undefined, _) => {
            let counts = antiderivative.is_none_or(|f| matches!(look(f, at), Look::Undefined));
            r.value().filter(|_| counts).map(|v| (Side::Lhs, v))
        }
        (_, Look::Undefined) => l
            .value()
            .filter(|_| antiderivative.is_none())
            .map(|v| (Side::Rhs, v)),
        _ => None,
    }
}

/// Tries to refute a claim at its critical points; `Err` is the refutation.
///
/// One side without a value refutes a claim if it has none just next to the
/// point either. At a single point, as x = 1 for (x^2 - 1)/(x - 1) == x + 1, it
/// is reported as a gap: `fixtures/generate.py` (`_strict_counterexample`)
/// counts such claims as true.
fn refute(
    lhs: &Ast,
    rhs: &Ast,
    vars: &[&str],
    antiderivative: Option<&Ast>,
) -> Result<Passed, Verdict> {
    let mut agreeing = BTreeSet::new();
    let mut gap = None;
    for at in critical_points(&[lhs, rhs], vars) {
        let (l, r) = (look(lhs, &at), look(rhs, &at));
        let point = || -> Point { at.iter().map(|(n, v)| (n.clone(), v.to_f64())).collect() };
        if let Some((undefined, defined)) = one_sided(&l, &r, &at, antiderivative) {
            let wide = [1, -1].iter().any(|&sign| {
                next_to(&at, sign).is_some_and(|near| {
                    let (l, r) = (look(lhs, &near), look(rhs, &near));
                    one_sided(&l, &r, &near, antiderivative).map(|(side, _)| side)
                        == Some(undefined)
                })
            });
            if wide {
                return Err(Verdict::FailedDomain {
                    counterexample: point(),
                    undefined,
                    defined_value: defined.value,
                });
            }
            gap.get_or_insert((point(), undefined));
            continue;
        }
        let differ = match (&l, &r) {
            (Look::Exact(a), Look::Exact(b)) if a == b => {
                agreeing.insert(at);
                continue;
            }
            (Look::Exact(a), Look::Exact(b)) => match a.minus(*b) {
                Some(d) => d.to_f64().abs() > VERIFIER_TOLERANCE,
                None => certainly_differ(Bounded::of(*a), Bounded::of(*b)),
            },
            _ => match (l.value(), r.value()) {
                (Some(a), Some(b)) => certainly_differ(a, b),
                _ => false,
            },
        };
        if let (true, Some(got), Some(expected)) = (differ, l.value(), r.value()) {
            return Err(Verdict::Failed {
                counterexample: point(),
                expected: expected.value,
                got: got.value,
            });
        }
    }
    Ok(Passed {
        agreeing: agreeing.len(),
        gap,
    })
}

/// A point close to `at`, every variable moved by a different amount, so that
/// it leaves any line or curve that `at` is on.
fn next_to(at: &BTreeMap<String, Ratio>, sign: i128) -> Option<BTreeMap<String, Ratio>> {
    at.iter()
        .zip(0i128..)
        .map(|((name, v), i)| Some((name.clone(), v.plus(Ratio::new(sign, 61 + 7 * i)?)?)))
        .collect()
}

/// A single point at which one side of an identity has no value and the other
/// has, for a claim that is Verified all the same.
pub fn identity_gap(lhs: &Ast, rhs: &Ast) -> Option<(Point, Side)> {
    let mut vars = BTreeSet::new();
    extract_variables(lhs, &mut vars);
    extract_variables(rhs, &mut vars);
    let vars: Vec<&str> = vars.iter().map(|s| s.as_str()).collect();
    refute(lhs, rhs, &vars, None).ok()?.gap
}

/// A claim without variables is one calculation, so nothing but its own
/// rounding error excuses a difference. `None`: the claim stands.
fn refute_constant(lhs: &Ast, rhs: &Ast) -> Option<Verdict> {
    let nowhere = BTreeMap::new();
    let (l, r) = (look(lhs, &nowhere), look(rhs, &nowhere));
    let same = match (&l, &r) {
        (Look::Exact(a), Look::Exact(b)) => Some(a == b),
        _ => None,
    };
    if same == Some(true) {
        return None;
    }
    let unverifiable = |reason: &str| {
        Some(Verdict::Unverifiable {
            reason: reason.to_string(),
        })
    };
    let (Some(got), Some(expected)) = (l.value(), r.value()) else {
        return unverifiable("the calculation is too close to the edge of a domain");
    };
    let diff = (got.value - expected.value).abs() * (1.0 - 1e-9);
    if same == Some(false) || diff > got.error + expected.error {
        return Some(Verdict::Failed {
            counterexample: Point::new(),
            expected: expected.value,
            got: got.value,
        });
    }
    if has_long_decimal(lhs) || has_long_decimal(rhs) {
        return unverifiable("a decimal in the claim has more digits than can be kept");
    }
    if !is_clear(got, expected) {
        return unverifiable("a term of the claim is lost in rounding");
    }
    None
}

// ---------------------------------------------------------------- The 4 verifiers

/// Verify that `claimed_antiderivative` is an antiderivative of `integrand` with respect to `var`.
///
/// Method: differentiate `claimed_antiderivative` with respect to `var`, then confirm
/// that the derivative numerically equals `integrand` at at least 8 random points in domain.
pub fn verify_integral(integrand: &Ast, claimed_antiderivative: &Ast, var: &str) -> Verdict {
    let deriv = differentiate(claimed_antiderivative, var);

    let mut vars_set = BTreeSet::new();
    extract_variables(integrand, &mut vars_set);
    extract_variables(&deriv, &mut vars_set);
    vars_set.insert(var.to_string());

    let vars_vec: Vec<&str> = vars_set.iter().map(|s| s.as_str()).collect();
    // LHS: derivative of claimed antiderivative, RHS: integrand
    check_equivalence(&deriv, integrand, &vars_vec, Some(claimed_antiderivative))
}

/// Verify that `lhs` and `rhs` are algebraically equivalent across all named `vars`.
pub fn verify_identity(lhs: &Ast, rhs: &Ast, vars: &[&str]) -> Verdict {
    let mut vars_vec: Vec<&str> = vars.to_vec();
    let mut vars_set = BTreeSet::new();
    if vars_vec.is_empty() {
        extract_variables(lhs, &mut vars_set);
        extract_variables(rhs, &mut vars_set);
        vars_vec = vars_set.iter().map(|s| s.as_str()).collect();
    }
    verify_equivalence(lhs, rhs, &vars_vec)
}

/// Verify that the product of `claimed_factors` identically equals `original`.
pub fn verify_factorisation(original: &Ast, claimed_factors: &[Ast]) -> Verdict {
    if claimed_factors.is_empty() {
        return Verdict::Unverifiable {
            reason: "claimed factors list is empty".to_string(),
        };
    }

    let mut factor_product = claimed_factors[0].clone();
    for factor in &claimed_factors[1..] {
        factor_product = Expr::BinOp {
            op: BinOp::Mul,
            left: Box::new(factor_product),
            right: Box::new(factor.clone()),
        };
    }

    let mut vars_set = BTreeSet::new();
    extract_variables(original, &mut vars_set);
    extract_variables(&factor_product, &mut vars_set);
    let vars_vec: Vec<&str> = vars_set.iter().map(|s| s.as_str()).collect();

    verify_equivalence(original, &factor_product, &vars_vec)
}

/// Verify that every root in `claimed_roots` is a solution of `equation` (LHS = RHS).
pub fn verify_equation_solution(equation: &Equation, claimed_roots: &[f64], var: &str) -> Verdict {
    if claimed_roots.is_empty() {
        return Verdict::Unverifiable {
            reason: "cannot verify completeness of empty root set numerically".to_string(),
        };
    }

    let mut other_vars = BTreeSet::new();
    extract_variables(&equation.lhs, &mut other_vars);
    extract_variables(&equation.rhs, &mut other_vars);
    other_vars.remove(var);

    let other_vars_vec: Vec<&str> = other_vars.iter().map(|s| s.as_str()).collect();
    let mut rng = VerifierRng::new(0x3847_1129_5a2b_c81f);
    let mut total_points_tested = 0;
    let mut max_relative_error: f64 = 0.0;

    for &root in claimed_roots {
        if !root.is_finite() {
            let mut pt = HashMap::new();
            pt.insert(var.to_string(), root);
            return Verdict::Failed {
                counterexample: pt,
                expected: 0.0,
                got: root,
            };
        }

        if other_vars_vec.is_empty() {
            let mut pt = HashMap::new();
            pt.insert(var.to_string(), root);

            match (eval_at(&equation.lhs, &pt), eval_at(&equation.rhs, &pt)) {
                (Ok(lhs_val), Ok(rhs_val)) => {
                    // V8 strict rule: exactly one side is a finite value at the
                    // claimed root. Both sides non-finite means neither side is
                    // a real value there, so "r is a root" is still false.
                    if !lhs_val.is_finite() && !rhs_val.is_finite() {
                        return Verdict::Failed {
                            counterexample: pt,
                            expected: rhs_val,
                            got: lhs_val,
                        };
                    }
                    if !lhs_val.is_finite() {
                        return Verdict::FailedDomain {
                            counterexample: pt,
                            undefined: Side::Lhs,
                            defined_value: rhs_val,
                        };
                    }
                    if !rhs_val.is_finite() {
                        return Verdict::FailedDomain {
                            counterexample: pt,
                            undefined: Side::Rhs,
                            defined_value: lhs_val,
                        };
                    }

                    let diff = (lhs_val - rhs_val).abs();
                    let scale = rhs_val.abs().max(1.0);
                    let rel_err = diff / scale;

                    if diff > VERIFIER_TOLERANCE * scale {
                        return Verdict::Failed {
                            counterexample: pt,
                            expected: rhs_val,
                            got: lhs_val,
                        };
                    }

                    if root_certainly_wrong(equation, &pt) {
                        return Verdict::Failed {
                            counterexample: pt,
                            expected: rhs_val,
                            got: lhs_val,
                        };
                    }

                    total_points_tested += 1;
                    max_relative_error = max_relative_error.max(rel_err);
                }
                // V8: one side a finite value, the other an error -> FailedDomain,
                // which carries the real value instead of a fabricated NaN.
                (Ok(lhs_val), Err(_)) if lhs_val.is_finite() => {
                    return Verdict::FailedDomain {
                        counterexample: pt,
                        undefined: Side::Rhs,
                        defined_value: lhs_val,
                    };
                }
                (Err(_), Ok(rhs_val)) if rhs_val.is_finite() => {
                    return Verdict::FailedDomain {
                        counterexample: pt,
                        undefined: Side::Lhs,
                        defined_value: rhs_val,
                    };
                }
                // Neither side yields a finite value: the claimed root is not
                // a root (pre-V8 verdict kept; there is no defined value for
                // FailedDomain to carry here).
                (Err(_), _) | (_, Err(_)) => {
                    return Verdict::Failed {
                        counterexample: pt,
                        expected: 0.0,
                        got: f64::NAN,
                    };
                }
            }
        } else {
            // Test parameter variations with var = root
            // Sample across diverse regions including negative parameter domains
            let param_regions: [(f64, f64); 4] =
                [(0.5, 4.0), (-4.0, -0.5), (0.1, 1.0), (-2.0, 2.0)];
            let mut root_points_tested = 0;
            for round in 0..20 {
                let (p_min, p_max) = param_regions[round % param_regions.len()];
                let mut pt = HashMap::new();
                pt.insert(var.to_string(), root);
                for &p_var in &other_vars_vec {
                    pt.insert(p_var.to_string(), rng.next_f64(p_min, p_max));
                }

                match (eval_at(&equation.lhs, &pt), eval_at(&equation.rhs, &pt)) {
                    (Ok(lhs_val), Ok(rhs_val)) => {
                        // V8 strict rule on parameter environments: exactly one
                        // side a finite value -> FailedDomain; neither -> skip.
                        if !lhs_val.is_finite() && !rhs_val.is_finite() {
                            continue;
                        }
                        if !lhs_val.is_finite() {
                            return Verdict::FailedDomain {
                                counterexample: pt,
                                undefined: Side::Lhs,
                                defined_value: rhs_val,
                            };
                        }
                        if !rhs_val.is_finite() {
                            return Verdict::FailedDomain {
                                counterexample: pt,
                                undefined: Side::Rhs,
                                defined_value: lhs_val,
                            };
                        }

                        let diff = (lhs_val - rhs_val).abs();
                        let scale = rhs_val.abs().max(1.0);
                        let rel_err = diff / scale;

                        if diff > VERIFIER_TOLERANCE * scale {
                            return Verdict::Failed {
                                counterexample: pt,
                                expected: rhs_val,
                                got: lhs_val,
                            };
                        }

                        if root_certainly_wrong(equation, &pt) {
                            return Verdict::Failed {
                                counterexample: pt,
                                expected: rhs_val,
                                got: lhs_val,
                            };
                        }

                        root_points_tested += 1;
                        max_relative_error = max_relative_error.max(rel_err);
                        if root_points_tested >= MIN_TEST_POINTS {
                            break;
                        }
                    }
                    (Ok(lhs_val), Err(_)) if lhs_val.is_finite() => {
                        return Verdict::FailedDomain {
                            counterexample: pt,
                            undefined: Side::Rhs,
                            defined_value: lhs_val,
                        };
                    }
                    (Err(_), Ok(rhs_val)) if rhs_val.is_finite() => {
                        return Verdict::FailedDomain {
                            counterexample: pt,
                            undefined: Side::Lhs,
                            defined_value: rhs_val,
                        };
                    }
                    _ => continue,
                }
            }

            if root_points_tested < MIN_TEST_POINTS {
                return Verdict::Unverifiable {
                    reason: format!(
                        "insufficient parameter points tested for root {} (tested {})",
                        root, root_points_tested
                    ),
                };
            }
            total_points_tested += root_points_tested;
        }
    }

    Verdict::Verified {
        evidence: Evidence {
            points_tested: total_points_tested,
            max_relative_error,
        },
    }
}

/// The sides differ at `pt` by more than rounding explains, the rounding of the
/// root itself included. Differences up to `VERIFIER_TOLERANCE` are let through,
/// because roots are often given as decimals.
fn root_certainly_wrong(equation: &Equation, pt: &Point) -> bool {
    let at = pt
        .iter()
        .map(|(name, v)| (name.clone(), Bounded::rounded(*v)))
        .collect();
    match (bounded(&equation.lhs, &at), bounded(&equation.rhs, &at)) {
        (Ok(l), Ok(r)) => certainly_differ(l, r),
        _ => false,
    }
}

// ---------------------------------------------------------------- Mutation operators for verification testing

/// Mutation operator applied to an expression.
#[derive(Debug, Clone, PartialEq)]
pub enum MutationKind {
    FlipSign,
    ChangeCoefficient,
    SwapNonCommutative,
    DropTerm,
    SubstituteSiblingFunction,
}

/// Generate non-trivial mutations of an expression.
pub fn generate_expression_mutations(expr: &Ast) -> Vec<(Ast, MutationKind)> {
    let mut mutants = Vec::new();

    match expr {
        Expr::Integer(n) => {
            // Change coefficient by 1 (checked: i64::MAX + 1 would panic)
            if let Some(m) = n.checked_add(1) {
                mutants.push((Expr::Integer(m), MutationKind::ChangeCoefficient));
            }
            if let Some(m) = n.checked_sub(1) {
                mutants.push((Expr::Integer(m), MutationKind::ChangeCoefficient));
            }
            // Flip sign if non-zero (-i64::MIN does not fit)
            if let Some(m) = n.checked_neg().filter(|m| m != n) {
                mutants.push((Expr::Integer(m), MutationKind::FlipSign));
            }
        }
        Expr::Decimal(f) => {
            mutants.push((Expr::Decimal(f + 1.0), MutationKind::ChangeCoefficient));
            if *f >= 1.0 {
                mutants.push((Expr::Decimal(f - 1.0), MutationKind::ChangeCoefficient));
            }
        }
        Expr::Constant(_) | Expr::Variable(_) => {}
        Expr::UnaryOp { op, operand } => {
            match op {
                UnaryOp::Neg => {
                    // Flip sign: remove negation
                    mutants.push(((**operand).clone(), MutationKind::FlipSign));
                }
                UnaryOp::Pos => {
                    // Flip sign: turn positive into negative
                    mutants.push((
                        Expr::UnaryOp {
                            op: UnaryOp::Neg,
                            operand: operand.clone(),
                        },
                        MutationKind::FlipSign,
                    ));
                }
            }
            for (sub_m, kind) in generate_expression_mutations(operand) {
                mutants.push((
                    Expr::UnaryOp {
                        op: *op,
                        operand: Box::new(sub_m),
                    },
                    kind,
                ));
            }
        }
        Expr::BinOp { op, left, right } => {
            match op {
                BinOp::Add => {
                    // Flip sign: + -> -
                    mutants.push((
                        Expr::BinOp {
                            op: BinOp::Sub,
                            left: left.clone(),
                            right: right.clone(),
                        },
                        MutationKind::FlipSign,
                    ));
                    // Drop term: keep left only, keep right only
                    mutants.push(((**left).clone(), MutationKind::DropTerm));
                    mutants.push(((**right).clone(), MutationKind::DropTerm));
                }
                BinOp::Sub => {
                    // Flip sign: - -> +
                    mutants.push((
                        Expr::BinOp {
                            op: BinOp::Add,
                            left: left.clone(),
                            right: right.clone(),
                        },
                        MutationKind::FlipSign,
                    ));
                    // Swap non-commutative: a - b -> b - a
                    mutants.push((
                        Expr::BinOp {
                            op: BinOp::Sub,
                            left: right.clone(),
                            right: left.clone(),
                        },
                        MutationKind::SwapNonCommutative,
                    ));
                    // Drop term: keep left
                    mutants.push(((**left).clone(), MutationKind::DropTerm));
                }
                BinOp::Mul => {
                    // Drop term in product
                    mutants.push(((**left).clone(), MutationKind::DropTerm));
                    mutants.push(((**right).clone(), MutationKind::DropTerm));
                }
                BinOp::Div => {
                    // Swap non-commutative: a / b -> b / a
                    mutants.push((
                        Expr::BinOp {
                            op: BinOp::Div,
                            left: right.clone(),
                            right: left.clone(),
                        },
                        MutationKind::SwapNonCommutative,
                    ));
                    mutants.push(((**left).clone(), MutationKind::DropTerm));
                }
                BinOp::Pow => {
                    // Swap non-commutative: a ^ b -> b ^ a
                    mutants.push((
                        Expr::BinOp {
                            op: BinOp::Pow,
                            left: right.clone(),
                            right: left.clone(),
                        },
                        MutationKind::SwapNonCommutative,
                    ));
                    mutants.push(((**left).clone(), MutationKind::DropTerm));
                }
            }

            for (sub_m, kind) in generate_expression_mutations(left) {
                mutants.push((
                    Expr::BinOp {
                        op: *op,
                        left: Box::new(sub_m),
                        right: right.clone(),
                    },
                    kind,
                ));
            }

            for (sub_m, kind) in generate_expression_mutations(right) {
                mutants.push((
                    Expr::BinOp {
                        op: *op,
                        left: left.clone(),
                        right: Box::new(sub_m),
                    },
                    kind,
                ));
            }
        }
        Expr::Call { func, args } => {
            // Sibling function substitution
            let sibling = match func {
                Function::Sin => Some(Function::Cos),
                Function::Cos => Some(Function::Sin),
                Function::Tan => Some(Function::Sin),
                Function::Exp => Some(Function::Ln),
                Function::Ln => Some(Function::Exp),
                Function::Sqrt => Some(Function::Abs),
                Function::Abs => Some(Function::Sqrt),
            };

            if let Some(sib) = sibling {
                mutants.push((
                    Expr::Call {
                        func: sib,
                        args: args.clone(),
                    },
                    MutationKind::SubstituteSiblingFunction,
                ));
            }

            for (i, arg) in args.iter().enumerate() {
                for (sub_m, kind) in generate_expression_mutations(arg) {
                    let mut new_args = args.clone();
                    new_args[i] = sub_m;
                    mutants.push((
                        Expr::Call {
                            func: *func,
                            args: new_args,
                        },
                        kind,
                    ));
                }
            }
        }
    }

    mutants
}
