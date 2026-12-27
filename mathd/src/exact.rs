//! Evaluation that knows how far off it can be. The verifier's sample points
//! and its tolerance miss false claims (docs/reviews/mathd-claude-2026-12-26.log,
//! B1 and B2); this module gives it three things to refute them with:
//!
//! - [`exact`]: a value as a fraction, with checked `i128` arithmetic;
//! - [`bounded`]: an `f64` value with a bound on its rounding error, for
//!   everything a fraction cannot hold;
//! - [`critical_points`]: the places a random point never hits: 0, whole and
//!   large numbers, and where a denominator or the argument of ln, sqrt or abs
//!   is zero.
//!
//! Domain conventions are those of `evaluator.rs`: 0^0 = 1, and a negative base
//! with a fractional exponent has no value.

use crate::parser::{BinOp, Const, Expr, Function, UnaryOp};
use std::collections::{BTreeMap, HashMap};

/// Half the distance from 1 to the next `f64` (IEEE 754 binary64, p = 53).
const UNIT: f64 = f64::EPSILON / 2.0;
/// What a library function (sin, exp, powf, ...) may be off by, relatively. The
/// Rust documentation promises nothing; glibc and musl stay below 1 UNIT * 2.
const LIBRARY: f64 = 16.0 * UNIT;
/// Added when a result is inexact, for results too small for relative errors.
const TINY: f64 = 1e-300;

// ---------------------------------------------------------------- Fractions

/// A fraction in lowest terms with a positive denominator.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Ratio {
    num: i128,
    den: i128,
}

impl Ratio {
    pub const ZERO: Ratio = Ratio { num: 0, den: 1 };
    pub const ONE: Ratio = Ratio { num: 1, den: 1 };

    pub fn new(num: i128, den: i128) -> Option<Ratio> {
        if den == 0 {
            return None;
        }
        let (mut a, mut b) = (num.checked_abs()?, den.checked_abs()?);
        while b != 0 {
            (a, b) = (b, a % b);
        }
        let sign = if den < 0 { -1 } else { 1 };
        Some(Ratio {
            num: num / a * sign,
            den: den / a * sign,
        })
    }

    pub fn whole(n: i64) -> Ratio {
        Ratio {
            num: i128::from(n),
            den: 1,
        }
    }

    fn neg(self) -> Ratio {
        Ratio {
            num: -self.num,
            den: self.den,
        }
    }

    pub fn plus(self, o: Ratio) -> Option<Ratio> {
        let left = self.num.checked_mul(o.den)?;
        let right = o.num.checked_mul(self.den)?;
        Ratio::new(left.checked_add(right)?, self.den.checked_mul(o.den)?)
    }

    pub fn minus(self, o: Ratio) -> Option<Ratio> {
        self.plus(o.neg())
    }

    pub fn times(self, o: Ratio) -> Option<Ratio> {
        Ratio::new(self.num.checked_mul(o.num)?, self.den.checked_mul(o.den)?)
    }

    /// `None` for a zero divisor too.
    pub fn over(self, o: Ratio) -> Option<Ratio> {
        Ratio::new(self.num.checked_mul(o.den)?, self.den.checked_mul(o.num)?)
    }

    fn powi(self, n: u32) -> Option<Ratio> {
        Ratio::new(self.num.checked_pow(n)?, self.den.checked_pow(n)?)
    }

    /// The square root, if it is a fraction itself.
    fn sqrt(self) -> Option<Ratio> {
        Some(Ratio {
            num: whole_sqrt(self.num)?,
            den: whole_sqrt(self.den)?,
        })
    }

    /// The nearest `f64`, or close to it: see [`Bounded::of`] for how close.
    pub fn to_f64(self) -> f64 {
        self.num as f64 / self.den as f64
    }

    /// The decimal that was written, from the `f64` the parser kept of it.
    /// Rust prints the shortest decimal that gives the same `f64`, and up to 15
    /// digits that is the one written. With more digits: `None`.
    fn from_decimal(v: f64) -> Option<Ratio> {
        let text = format!("{}", v.abs());
        let (int, frac) = text.split_once('.').unwrap_or((&text, ""));
        let digits = format!("{int}{frac}");
        if digits.trim_start_matches('0').trim_end_matches('0').len() > 15 {
            return None;
        }
        let den = 10i128.checked_pow(u32::try_from(frac.len()).ok()?)?;
        let value = Ratio::new(digits.parse().ok()?, den)?;
        Some(if v < 0.0 { value.neg() } else { value })
    }
}

fn whole_sqrt(n: i128) -> Option<i128> {
    if n < 0 {
        return None;
    }
    let guess = (n as f64).sqrt() as i128;
    (guess.saturating_sub(1)..=guess.saturating_add(1)).find(|r| r.checked_mul(*r) == Some(n))
}

/// What an expression is at a point.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Exact {
    Value(Ratio),
    /// Certainly no real value there.
    Undefined,
    /// Not a fraction, or one too large for `i128`.
    Unknown,
}

impl From<Option<Ratio>> for Exact {
    fn from(v: Option<Ratio>) -> Exact {
        v.map_or(Exact::Unknown, Exact::Value)
    }
}

/// `expr` with fractions for its variables.
pub fn exact(expr: &Expr, at: &BTreeMap<String, Ratio>) -> Exact {
    use Exact::{Undefined, Unknown, Value};
    match expr {
        Expr::Integer(n) => Value(Ratio::whole(*n)),
        Expr::Decimal(v) => Ratio::from_decimal(*v).into(),
        Expr::Constant(Const::Pi | Const::E) => Unknown,
        Expr::Variable(name) => at.get(name).copied().into(),
        Expr::UnaryOp { op, operand } => match (op, exact(operand, at)) {
            (UnaryOp::Neg, Value(v)) => Value(v.neg()),
            (_, other) => other,
        },
        Expr::Call { func, args } => match args.first().map(|a| exact(a, at)) {
            Some(Value(v)) => exact_call(*func, v),
            Some(other) => other,
            None => Unknown,
        },
        Expr::BinOp { op, left, right } => match (exact(left, at), exact(right, at)) {
            (Undefined, _) | (_, Undefined) => Undefined,
            // The numerator does not matter when the divisor is zero.
            (_, Value(r)) if *op == BinOp::Div && r.num == 0 => Undefined,
            (Value(l), Value(r)) => match op {
                BinOp::Add => l.plus(r).into(),
                BinOp::Sub => l.minus(r).into(),
                BinOp::Mul => l.times(r).into(),
                BinOp::Div => l.over(r).into(),
                BinOp::Pow => exact_pow(l, r),
            },
            _ => Unknown,
        },
    }
}

fn exact_call(func: Function, v: Ratio) -> Exact {
    match func {
        Function::Abs => Exact::Value(if v.num < 0 { v.neg() } else { v }),
        Function::Sqrt if v.num < 0 => Exact::Undefined,
        Function::Sqrt => v.sqrt().into(),
        Function::Ln if v.num <= 0 => Exact::Undefined,
        Function::Ln if v == Ratio::ONE => Exact::Value(Ratio::ZERO),
        Function::Sin | Function::Tan if v.num == 0 => Exact::Value(Ratio::ZERO),
        Function::Cos | Function::Exp if v.num == 0 => Exact::Value(Ratio::ONE),
        _ => Exact::Unknown,
    }
}

fn exact_pow(base: Ratio, expo: Ratio) -> Exact {
    if base.num == 0 {
        return match expo.num.signum() {
            0 => Exact::Value(Ratio::ONE),
            1 => Exact::Value(Ratio::ZERO),
            _ => Exact::Undefined,
        };
    }
    if expo.den != 1 && base.num < 0 {
        return Exact::Undefined;
    }
    let root = match expo.den {
        1 => Some(base),
        2 => base.sqrt(),
        _ => None,
    };
    let Some(root) = root else {
        return Exact::Unknown;
    };
    let Ok(n) = u32::try_from(expo.num.unsigned_abs()) else {
        return Exact::Unknown;
    };
    match root.powi(n) {
        Some(v) if expo.num < 0 => Ratio::ONE.over(v).into(),
        v => v.into(),
    }
}

// ---------------------------------------------------------------- f64 with an error bound

/// An `f64` and how far the true value can be from it.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Bounded {
    pub value: f64,
    pub error: f64,
    /// A term that is certainly not zero was added to one so large that it
    /// vanished in the rounding: the value says nothing about that term.
    pub lost_a_term: bool,
}

/// Why there is no [`Bounded`] value.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NoValue {
    /// Certainly no real value.
    Undefined,
    /// Too large for `f64`, or too close to the edge of a domain to tell.
    Unsure,
}

impl Bounded {
    /// `value` as it stands, exact.
    pub fn sure(value: f64) -> Bounded {
        Bounded {
            value,
            error: 0.0,
            lost_a_term: false,
        }
    }

    /// The nearest `f64` of a fraction: two conversions and a division.
    pub fn of(r: Ratio) -> Bounded {
        let value = r.to_f64();
        let small = |n: i128| n.unsigned_abs() <= 1 << 53;
        let is_exact = small(r.num) && small(r.den) && r.den.unsigned_abs().is_power_of_two();
        let error = if is_exact {
            0.0
        } else {
            4.0 * UNIT * value.abs()
        };
        Bounded {
            error,
            ..Bounded::sure(value)
        }
    }

    /// An `f64` that was read from a decimal, so it is the nearest one to it.
    pub fn rounded(value: f64) -> Bounded {
        Bounded {
            error: 2.0 * UNIT * value.abs(),
            ..Bounded::sure(value)
        }
    }

    fn with(self, value: f64, error: f64) -> Result<Bounded, NoValue> {
        // The bounds are computed in f64 as well; this covers their rounding.
        let error = error * (1.0 + 1e-9);
        if value.is_finite() && error.is_finite() {
            Ok(Bounded {
                value,
                error,
                lost_a_term: self.lost_a_term,
            })
        } else {
            Err(NoValue::Unsure)
        }
    }

    fn add(self, o: Bounded) -> Result<Bounded, NoValue> {
        let sum = self.value + o.value;
        // Knuth's TwoSum: the rounding error of the addition, exactly.
        let back = sum - self.value;
        let rounding = ((self.value - (sum - back)) + (o.value - back)).abs();
        let mut out = self.with(sum, self.error + o.error + rounding)?;
        let lost = |t: Bounded| t.value.abs() > t.error && t.value.abs() <= out.error;
        out.lost_a_term = self.lost_a_term || o.lost_a_term || lost(self) || lost(o);
        Ok(out)
    }

    fn neg(self) -> Bounded {
        Bounded {
            value: -self.value,
            ..self
        }
    }

    fn mul(self, o: Bounded) -> Result<Bounded, NoValue> {
        let v = self.value * o.value;
        let carried =
            self.value.abs() * o.error + o.value.abs() * self.error + self.error * o.error;
        let rounding = self.value.mul_add(o.value, -v).abs();
        let both = self.join(o);
        both.with(
            v,
            carried + rounding + tiny(v, self.value != 0.0 && o.value != 0.0),
        )
    }

    fn div(self, o: Bounded) -> Result<Bounded, NoValue> {
        let least = o.value.abs() - o.error;
        if o.value == 0.0 && o.error == 0.0 {
            return Err(NoValue::Undefined);
        }
        if least <= 0.0 {
            return Err(NoValue::Unsure);
        }
        let v = self.value / o.value;
        let carried = (self.error + v.abs() * o.error) / least;
        let rounding = (v.mul_add(-o.value, self.value) / o.value).abs();
        let both = self.join(o);
        both.with(v, carried + rounding + tiny(v, self.value != 0.0))
    }

    fn join(self, o: Bounded) -> Bounded {
        Bounded {
            lost_a_term: self.lost_a_term || o.lost_a_term,
            ..self
        }
    }

    fn pow(self, o: Bounded) -> Result<Bounded, NoValue> {
        let both = self.join(o);
        if o.error == 0.0 && o.value.fract() == 0.0 && o.value.abs() <= 1024.0 {
            let mut out = both.with(1.0, 0.0)?;
            for _ in 0..o.value.abs() as u32 {
                out = out.mul(self)?;
            }
            return if o.value < 0.0 {
                Bounded::sure(1.0).div(out)
            } else {
                Ok(out)
            };
        }
        if self.value + self.error < 0.0 && o.error == 0.0 && o.value.fract() != 0.0 {
            return Err(NoValue::Undefined);
        }
        if self.value == 0.0 && self.error == 0.0 && o.value.abs() > o.error {
            return if o.value < 0.0 {
                Err(NoValue::Undefined)
            } else {
                both.with(0.0, 0.0)
            };
        }
        let least = self.value - self.error;
        if least <= 0.0 {
            return Err(NoValue::Unsure);
        }
        // b^y = exp(y ln b): an error d in the exponent is a factor exp(d).
        let v = self.value.powf(o.value);
        let d = (o.value.abs() + o.error) * self.error / least + o.error * self.value.ln().abs();
        both.with(v, v * d.exp_m1() + v * LIBRARY + TINY)
    }

    fn call(self, func: Function) -> Result<Bounded, NoValue> {
        let (x, dx) = (self.value, self.error);
        let off = |v: f64, carried: f64| {
            let at_zero = x == 0.0 && dx == 0.0; // sin 0, cos 0, exp 0: exact
            let own = if at_zero {
                0.0
            } else {
                v.abs() * LIBRARY + TINY
            };
            self.with(v, carried + own)
        };
        match func {
            Function::Sin => off(x.sin(), dx),
            Function::Cos => off(x.cos(), dx),
            Function::Tan => {
                // The slope of tan is 1 + tan^2; near a pole nothing is sure.
                let v = x.tan();
                let slope = 1.0 + v * v;
                if dx * slope > 1e-3 {
                    return Err(NoValue::Unsure);
                }
                off(v, 2.0 * dx * slope)
            }
            Function::Exp => off(x.exp(), x.exp() * dx.exp_m1()),
            Function::Ln if x + dx < 0.0 || (x == 0.0 && dx == 0.0) => Err(NoValue::Undefined),
            Function::Ln if x - dx <= 0.0 => Err(NoValue::Unsure),
            Function::Ln if x == 1.0 && dx == 0.0 => self.with(0.0, 0.0),
            Function::Ln => off(x.ln(), dx / (x - dx)),
            Function::Sqrt if x + dx < 0.0 => Err(NoValue::Undefined),
            Function::Sqrt if x - dx < 0.0 => Err(NoValue::Unsure),
            Function::Sqrt => {
                let v = x.sqrt();
                let exact = dx == 0.0 && v.mul_add(v, -x) == 0.0;
                let own = if exact { 0.0 } else { v * 2.0 * UNIT + TINY };
                let carried = if dx == 0.0 { 0.0 } else { dx / v };
                self.with(v, carried + own)
            }
            Function::Abs => self.with(x.abs(), dx),
        }
    }
}

/// Products and quotients of nonzero numbers that come out this small may have
/// lost digits that the error formulas do not see.
fn tiny(v: f64, nonzero: bool) -> f64 {
    if nonzero && v.abs() < 1e-250 {
        1e-250
    } else {
        0.0
    }
}

/// `expr` with `f64` values for its variables, and how far off it can be.
pub fn bounded(expr: &Expr, at: &HashMap<String, Bounded>) -> Result<Bounded, NoValue> {
    match expr {
        Expr::Integer(n) => Ok(Bounded::of(Ratio::whole(*n))),
        Expr::Decimal(v) => Ok(match Ratio::from_decimal(*v) {
            Some(r) if r.den == 1 => Bounded::of(r),
            _ => Bounded::rounded(*v),
        }),
        Expr::Constant(Const::Pi) => Ok(Bounded::rounded(std::f64::consts::PI)),
        Expr::Constant(Const::E) => Ok(Bounded::rounded(std::f64::consts::E)),
        Expr::Variable(name) => at.get(name).copied().ok_or(NoValue::Unsure),
        Expr::UnaryOp { op, operand } => {
            let v = bounded(operand, at)?;
            Ok(if *op == UnaryOp::Neg { v.neg() } else { v })
        }
        Expr::Call { func, args } => match args.first() {
            Some(a) => bounded(a, at)?.call(*func),
            None => Err(NoValue::Unsure),
        },
        Expr::BinOp { op, left, right } => {
            let (l, r) = match (bounded(left, at), bounded(right, at)) {
                (Ok(l), Ok(r)) => (l, r),
                (Err(NoValue::Undefined), _) | (_, Err(NoValue::Undefined)) => {
                    return Err(NoValue::Undefined)
                }
                _ => return Err(NoValue::Unsure),
            };
            match op {
                BinOp::Add => l.add(r),
                BinOp::Sub => l.add(r.neg()),
                BinOp::Mul => l.mul(r),
                BinOp::Div => l.div(r),
                BinOp::Pow => l.pow(r),
            }
        }
    }
}

/// Whether a decimal in `expr` has more digits than an `f64` keeps, so that
/// what was written is not known any more.
pub fn has_long_decimal(expr: &Expr) -> bool {
    match expr {
        Expr::Decimal(v) => Ratio::from_decimal(*v).is_none(),
        Expr::Integer(_) | Expr::Constant(_) | Expr::Variable(_) => false,
        Expr::UnaryOp { operand, .. } => has_long_decimal(operand),
        Expr::Call { args, .. } => args.iter().any(has_long_decimal),
        Expr::BinOp { left, right, .. } => has_long_decimal(left) || has_long_decimal(right),
    }
}

// ---------------------------------------------------------------- Points worth trying

/// Values tried for every variable: 0, small, whole, large.
const VALUES: [(i128, i128); 22] = [
    (0, 1),
    (1, 1),
    (-1, 1),
    (2, 1),
    (-2, 1),
    (3, 1),
    (-3, 1),
    (4, 1),
    (-4, 1),
    (5, 1),
    (-5, 1),
    (1, 2),
    (-1, 2),
    (10, 1),
    (-10, 1),
    (100, 1),
    (-100, 1),
    (1000, 1),
    (-1000, 1),
    (1 << 20, 1),
    (-(1 << 20), 1),
    (1, 1 << 20),
];
/// Values for the other variables while one is varied; no two alike.
const OTHERS: [(i128, i128); 6] = [(3, 1), (5, 1), (-7, 1), (11, 2), (-13, 1), (17, 1)];
/// At most this many zeros of subexpressions are looked at.
const MAX_ZEROS: usize = 40;

/// Points at which false claims show that random points agree with.
pub fn critical_points(exprs: &[&Expr], vars: &[&str]) -> Vec<BTreeMap<String, Ratio>> {
    let value = |(n, d): (i128, i128)| Ratio::new(n, d).unwrap_or(Ratio::ZERO);
    let point = |f: &dyn Fn(usize) -> Ratio| -> BTreeMap<String, Ratio> {
        vars.iter()
            .enumerate()
            .map(|(i, v)| (v.to_string(), f(i)))
            .collect()
    };
    let mut points: Vec<BTreeMap<String, Ratio>> = Vec::new();
    // All variables alike, then one of them varied.
    for v in VALUES {
        points.push(point(&|_| value(v)));
    }
    let around = |i: usize| value(OTHERS[i % OTHERS.len()]);
    if vars.len() > 1 {
        for one in 0..vars.len() {
            for v in VALUES {
                points.push(point(&|i| if i == one { value(v) } else { around(i) }));
            }
        }
    }
    let mut parts = Vec::new();
    for e in exprs {
        critical_parts(e, &mut parts);
    }
    let mut zeros = 0;
    for part in parts {
        for (one, var) in vars.iter().enumerate() {
            for root in zeros_of(part, var, &point(&around)) {
                if zeros == MAX_ZEROS {
                    return points;
                }
                zeros += 1;
                let shifts = [Some(root), root.plus(Ratio::ONE), root.minus(Ratio::ONE)];
                for r in shifts.into_iter().flatten() {
                    points.push(point(&|i| if i == one { r } else { around(i) }));
                }
            }
        }
    }
    points
}

/// The subexpressions whose zeros matter: divisors, bases of powers, arguments
/// of ln, sqrt and abs.
fn critical_parts<'a>(expr: &'a Expr, out: &mut Vec<&'a Expr>) {
    match expr {
        Expr::Integer(_) | Expr::Decimal(_) | Expr::Constant(_) | Expr::Variable(_) => {}
        Expr::UnaryOp { operand, .. } => critical_parts(operand, out),
        Expr::Call { func, args } => {
            for a in args {
                if matches!(func, Function::Ln | Function::Sqrt | Function::Abs) {
                    out.push(a);
                }
                critical_parts(a, out);
            }
        }
        Expr::BinOp { op, left, right } => {
            match op {
                BinOp::Div => out.push(right),
                BinOp::Pow => out.push(left),
                _ => {}
            }
            critical_parts(left, out);
            critical_parts(right, out);
        }
    }
}

/// Fractions at which `part` is zero, found as if it were a quadratic in `var`
/// (through its values at 0, 1 and -1) and then checked, so none is wrong.
fn zeros_of(part: &Expr, var: &str, around: &BTreeMap<String, Ratio>) -> Vec<Ratio> {
    let f = |x: Ratio| {
        let mut at = around.clone();
        at.insert(var.to_string(), x);
        match exact(part, &at) {
            Exact::Value(v) => Some(v),
            _ => None,
        }
    };
    let candidates = || -> Option<Vec<Ratio>> {
        let (c, up, down) = (f(Ratio::ZERO)?, f(Ratio::ONE)?, f(Ratio::ONE.neg())?);
        let two = Ratio::whole(2);
        let a = up.plus(down)?.over(two)?.minus(c)?;
        let b = up.minus(down)?.over(two)?;
        if a == Ratio::ZERO {
            return Some(vec![c.neg().over(b)?]);
        }
        let square = b.times(b)?.minus(Ratio::whole(4).times(a)?.times(c)?)?;
        let (root, below) = (square.sqrt()?, two.times(a)?);
        Some(vec![
            root.minus(b)?.over(below)?,
            root.neg().minus(b)?.over(below)?,
        ])
    };
    let mut found = candidates().unwrap_or_default();
    found.dedup();
    found.retain(|r| f(*r) == Some(Ratio::ZERO));
    found
}
