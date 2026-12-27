//! B6 corpus integration tests. Every expected claim was independently checked
//! and recorded by the committed SymPy generator at `mathd/corpus/generate_corpus.py`.
//! This harness parses those fixtures using std only, then scores claims through
//! the B5 numerical verifier; it never trusts a self-reported boolean as proof.

use mathd::verifier::{
    identity_gap, verify_equation_solution, verify_factorisation, verify_identity, verify_integral,
    Equation, Side, Verdict,
};
use mathd::{parse, Ast};
use std::collections::BTreeMap;
use std::fs;

#[derive(Debug, Clone, PartialEq)]
enum Json {
    Bool(bool),
    Number(String),
    String(String),
    Array(Vec<Json>),
    Object(Vec<(String, Json)>),
}

impl Json {
    fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Object(pairs) => pairs.iter().find(|(name, _)| name == key).map(|(_, v)| v),
            _ => None,
        }
    }

    fn as_str(&self) -> Option<&str> {
        match self {
            Json::String(value) => Some(value),
            _ => None,
        }
    }

    fn as_array(&self) -> Option<&[Json]> {
        match self {
            Json::Array(values) => Some(values),
            _ => None,
        }
    }

    fn as_number(&self) -> Option<f64> {
        match self {
            Json::Number(value) => value.parse().ok(),
            _ => None,
        }
    }
}

struct Parser<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> Parser<'a> {
    fn new(bytes: &'a [u8]) -> Self {
        Self { bytes, pos: 0 }
    }

    fn whitespace(&mut self) {
        while self
            .bytes
            .get(self.pos)
            .is_some_and(u8::is_ascii_whitespace)
        {
            self.pos += 1;
        }
    }

    fn consume(&mut self, byte: u8) -> bool {
        self.whitespace();
        if self.bytes.get(self.pos) == Some(&byte) {
            self.pos += 1;
            true
        } else {
            false
        }
    }

    fn value(&mut self) -> Result<Json, String> {
        self.whitespace();
        match self.bytes.get(self.pos).copied() {
            Some(b'"') => self.string().map(Json::String),
            Some(b'{') => self.object(),
            Some(b'[') => self.array(),
            Some(b't') => self.literal(b"true", Json::Bool(true)),
            Some(b'f') => self.literal(b"false", Json::Bool(false)),
            Some(b'-' | b'0'..=b'9') => self.number(),
            Some(byte) => Err(format!(
                "unexpected byte {:?} at {}",
                byte as char, self.pos
            )),
            None => Err("unexpected end of JSON".to_string()),
        }
    }

    fn literal(&mut self, literal: &[u8], value: Json) -> Result<Json, String> {
        if self.bytes[self.pos..].starts_with(literal) {
            self.pos += literal.len();
            Ok(value)
        } else {
            Err(format!("invalid literal at {}", self.pos))
        }
    }

    fn string(&mut self) -> Result<String, String> {
        if !self.consume(b'"') {
            return Err(format!("expected string at {}", self.pos));
        }
        let mut output = String::new();
        while let Some(byte) = self.bytes.get(self.pos).copied() {
            self.pos += 1;
            match byte {
                b'"' => return Ok(output),
                b'\\' => {
                    let escaped = *self
                        .bytes
                        .get(self.pos)
                        .ok_or_else(|| "trailing string escape".to_string())?;
                    self.pos += 1;
                    match escaped {
                        b'"' => output.push('"'),
                        b'\\' => output.push('\\'),
                        b'/' => output.push('/'),
                        b'b' => output.push('\u{0008}'),
                        b'f' => output.push('\u{000c}'),
                        b'n' => output.push('\n'),
                        b'r' => output.push('\r'),
                        b't' => output.push('\t'),
                        b'u' => {
                            let end = self.pos + 4;
                            let hex = std::str::from_utf8(
                                self.bytes
                                    .get(self.pos..end)
                                    .ok_or_else(|| "truncated unicode escape".to_string())?,
                            )
                            .map_err(|error| error.to_string())?;
                            self.pos = end;
                            let value =
                                u16::from_str_radix(hex, 16).map_err(|error| error.to_string())?;
                            let character = char::from_u32(u32::from(value))
                                .ok_or_else(|| "invalid unicode escape".to_string())?;
                            output.push(character);
                        }
                        other => return Err(format!("invalid escape {:?}", other as char)),
                    }
                }
                other if other < 0x20 => return Err("control byte in JSON string".to_string()),
                other if other.is_ascii() => output.push(other as char),
                _ => {
                    self.pos -= 1;
                    let tail = std::str::from_utf8(&self.bytes[self.pos..])
                        .map_err(|error| error.to_string())?;
                    let character = tail
                        .chars()
                        .next()
                        .ok_or_else(|| "invalid UTF-8 in string".to_string())?;
                    output.push(character);
                    self.pos += character.len_utf8();
                }
            }
        }
        Err("unterminated JSON string".to_string())
    }

    fn number(&mut self) -> Result<Json, String> {
        let start = self.pos;
        if self.bytes.get(self.pos) == Some(&b'-') {
            self.pos += 1;
        }
        match self.bytes.get(self.pos) {
            Some(b'0') => self.pos += 1,
            Some(b'1'..=b'9') => {
                self.pos += 1;
                while self.bytes.get(self.pos).is_some_and(u8::is_ascii_digit) {
                    self.pos += 1;
                }
            }
            _ => return Err(format!("invalid number at {start}")),
        }
        if self.bytes.get(self.pos) == Some(&b'.') {
            self.pos += 1;
            let fraction_start = self.pos;
            while self.bytes.get(self.pos).is_some_and(u8::is_ascii_digit) {
                self.pos += 1;
            }
            if self.pos == fraction_start {
                return Err(format!("empty fraction at {start}"));
            }
        }
        if matches!(self.bytes.get(self.pos), Some(b'e' | b'E')) {
            self.pos += 1;
            if matches!(self.bytes.get(self.pos), Some(b'+' | b'-')) {
                self.pos += 1;
            }
            let exponent_start = self.pos;
            while self.bytes.get(self.pos).is_some_and(u8::is_ascii_digit) {
                self.pos += 1;
            }
            if self.pos == exponent_start {
                return Err(format!("empty exponent at {start}"));
            }
        }
        let text =
            std::str::from_utf8(&self.bytes[start..self.pos]).map_err(|error| error.to_string())?;
        Ok(Json::Number(text.to_string()))
    }

    fn array(&mut self) -> Result<Json, String> {
        if !self.consume(b'[') {
            return Err(format!("expected array at {}", self.pos));
        }
        let mut values = Vec::new();
        if self.consume(b']') {
            return Ok(Json::Array(values));
        }
        loop {
            values.push(self.value()?);
            if self.consume(b']') {
                return Ok(Json::Array(values));
            }
            if !self.consume(b',') {
                return Err(format!("expected comma or ] at {}", self.pos));
            }
        }
    }

    fn object(&mut self) -> Result<Json, String> {
        if !self.consume(b'{') {
            return Err(format!("expected object at {}", self.pos));
        }
        let mut pairs = Vec::new();
        if self.consume(b'}') {
            return Ok(Json::Object(pairs));
        }
        loop {
            let key = self.string()?;
            if !self.consume(b':') {
                return Err(format!("expected colon after {key:?}"));
            }
            pairs.push((key, self.value()?));
            if self.consume(b'}') {
                return Ok(Json::Object(pairs));
            }
            if !self.consume(b',') {
                return Err(format!("expected comma or }} at {}", self.pos));
            }
        }
    }
}

fn parse_json_line(line: &str) -> Result<Json, String> {
    let mut parser = Parser::new(line.as_bytes());
    let value = parser.value()?;
    parser.whitespace();
    if parser.pos != parser.bytes.len() {
        return Err(format!("trailing JSON bytes at {}", parser.pos));
    }
    Ok(value)
}

fn fixture_rows(path: &str) -> Vec<Json> {
    let content = fs::read_to_string(path).unwrap_or_else(|error| panic!("{path}: {error}"));
    content
        .lines()
        .enumerate()
        .map(|(line, text)| {
            parse_json_line(text).unwrap_or_else(|error| panic!("{path}:{}: {error}", line + 1))
        })
        .collect()
}

fn field_str<'a>(row: &'a Json, key: &str) -> &'a str {
    row.get(key)
        .and_then(Json::as_str)
        .unwrap_or_else(|| panic!("missing string field {key:?}"))
}

fn parse_expr(text: &str, case_id: &str, field: &str) -> Ast {
    parse(text)
        .unwrap_or_else(|error| panic!("{case_id}: cannot parse {field} {text:?}: {error:?}"))
}

fn must_verify(verdict: Verdict, case_id: &str, claim: &str) {
    match verdict {
        Verdict::Verified { .. } => {}
        Verdict::Failed { counterexample, expected, got } => panic!(
            "{case_id}: SymPy-verified {claim} failed at {counterexample:?}: expected {expected}, got {got}"
        ),
        // V8: a must-accept claim also panics on the strict domain rejection.
        Verdict::FailedDomain {
            counterexample,
            undefined,
            defined_value,
        } => panic!(
            "{case_id}: SymPy-verified {claim} rejected by the strict domain rule: side {undefined:?} undefined at {counterexample:?}, other side = {defined_value}"
        ),
        Verdict::Unverifiable { reason } => panic!("{case_id}: {claim} unverifiable: {reason}"),
    }
}

fn must_reject(verdict: Verdict, case_id: &str, description: &str) {
    match verdict {
        Verdict::Failed {
            counterexample,
            expected,
            got,
        } => {
            assert!(
                (expected - got).abs() > 1e-9,
                "{case_id}: rejection lacks a numeric counterexample"
            );
            assert!(
                !counterexample.is_empty(),
                "{case_id}: rejection lacks a counterexample point"
            );
        }
        // V8 strict rule: the counterexample is a point where one side is a
        // finite value and the other side is not. The verdict alone cannot
        // prove that (AGENTS.md rule 1: the verifier is not its own oracle),
        // so every caller checks the row's recorded SymPy facts first; for the
        // domain rows that is the `is_real` pair recorded by
        // `mathd/corpus/generate_corpus.py` and re-run by
        // `mathd/corpus/replay_calls.py`.
        Verdict::FailedDomain {
            counterexample,
            undefined: _,
            defined_value,
        } => {
            assert!(
                defined_value.is_finite(),
                "{case_id}: FailedDomain counterexample has no finite defined side"
            );
            assert!(
                !counterexample.is_empty(),
                "{case_id}: FailedDomain rejection lacks a counterexample point"
            );
        }
        Verdict::Verified { .. } => panic!("{case_id}: accepted SymPy-disproved {description}"),
        Verdict::Unverifiable { reason } => {
            panic!("{case_id}: could not reject {description}: {reason}")
        }
    }
}

#[test]
fn sympy_ground_truth_corpus_is_accepted_and_mutants_rejected() {
    let cases = fixture_rows("corpus/ground_truth.jsonl");
    assert!(
        cases.len() >= 500,
        "B6 requires at least 500 problems, corpus has {}",
        cases.len()
    );
    let wrong_rows = fixture_rows("corpus/wrong_answers.jsonl");
    assert_eq!(
        wrong_rows.len(),
        cases.len(),
        "wrong-answer coverage differs from ground truth"
    );

    let mut integrals = 0;
    let mut equations = 0;
    let mut identities = 0;
    let mut factorisations = 0;
    let mut mutant_count = 0;
    let mut topics: BTreeMap<String, usize> = BTreeMap::new();
    let mut error_kinds: BTreeMap<String, usize> = BTreeMap::new();

    for (case, wrong_row) in cases.iter().zip(&wrong_rows) {
        let case_id = field_str(case, "id");
        assert_eq!(
            field_str(case, "source"),
            "generated",
            "{case_id}: source is not marked generated"
        );
        assert_eq!(
            field_str(wrong_row, "id"),
            case_id,
            "wrong-answer ID mismatch"
        );
        let kind = field_str(case, "kind");
        *topics
            .entry(field_str(case, "topic").to_string())
            .or_insert(0) += 1;
        let proof = case.get("sympy_verification").expect("missing SymPy proof");
        assert_eq!(
            proof.get("verified"),
            Some(&Json::Bool(true)),
            "{case_id}: missing positive SymPy result"
        );
        let proof_call = proof
            .get("call")
            .and_then(Json::as_str)
            .unwrap_or_else(|| panic!("{case_id}: missing recorded SymPy call"));
        let proof_result = field_str(proof, "result");

        match kind {
            "integral" => {
                let integrand = parse_expr(field_str(case, "integrand"), case_id, "integrand");
                let answer = parse_expr(
                    field_str(case, "claimed_antiderivative"),
                    case_id,
                    "claimed_antiderivative",
                );
                assert!(
                    proof_call.starts_with("simplify(diff("),
                    "{case_id}: unexpected SymPy integral check: {proof_call}"
                );
                assert!(
                    proof_call
                        .contains(&field_str(case, "claimed_antiderivative").replace('^', "**")),
                    "{case_id}: SymPy call does not contain the claimed antiderivative"
                );
                assert_eq!(
                    proof_result, "0",
                    "{case_id}: SymPy reported nonzero integral residual"
                );
                must_verify(
                    verify_integral(&integrand, &answer, field_str(case, "var")),
                    case_id,
                    "integral",
                );
                integrals += 1;
            }
            "equation" => {
                let lhs = parse_expr(field_str(case, "lhs"), case_id, "lhs");
                let rhs = parse_expr(field_str(case, "rhs"), case_id, "rhs");
                let roots = case
                    .get("claimed_roots")
                    .and_then(Json::as_array)
                    .expect("missing roots");
                let roots: Vec<f64> = roots
                    .iter()
                    .map(|root| root.as_number().expect("root is not numeric"))
                    .collect();
                must_verify(
                    verify_equation_solution(
                        &Equation::new(lhs.clone(), rhs.clone()),
                        &roots,
                        field_str(case, "var"),
                    ),
                    case_id,
                    "equation",
                );
                assert!(
                    proof_call.starts_with("solve(Eq("),
                    "{case_id}: unexpected SymPy equation check: {proof_call}"
                );
                assert!(
                    proof_call.contains(&field_str(case, "lhs").replace('^', "**")),
                    "{case_id}: SymPy call does not contain the equation"
                );
                let recorded_roots = proof_result
                    .trim_matches(['[', ']'])
                    .split(',')
                    .map(str::trim)
                    .collect::<Vec<_>>();
                let claimed_roots = roots
                    .iter()
                    .map(|root| format!("{}", *root as i64))
                    .collect::<Vec<_>>();
                assert_eq!(
                    recorded_roots, claimed_roots,
                    "{case_id}: recorded SymPy roots differ from claimed roots"
                );
                equations += 1;
            }
            "identity" => {
                assert!(
                    proof_call.starts_with("simplify("),
                    "{case_id}: unexpected SymPy identity check: {proof_call}"
                );
                assert!(
                    proof_call.contains(&field_str(case, "lhs").replace('^', "**")),
                    "{case_id}: SymPy call does not contain identity LHS"
                );
                assert_eq!(
                    proof_result, "0",
                    "{case_id}: SymPy reported nonzero identity residual"
                );
                let lhs = parse_expr(field_str(case, "lhs"), case_id, "lhs");
                let rhs = parse_expr(field_str(case, "rhs"), case_id, "rhs");
                let vars = case
                    .get("vars")
                    .and_then(Json::as_array)
                    .expect("missing variables");
                let vars: Vec<&str> = vars
                    .iter()
                    .map(|v| v.as_str().expect("variable is not a string"))
                    .collect();
                must_verify(verify_identity(&lhs, &rhs, &vars), case_id, "identity");
                identities += 1;
            }
            "factorisation" => {
                assert!(
                    proof_call.starts_with("simplify("),
                    "{case_id}: unexpected SymPy factorisation check: {proof_call}"
                );
                assert!(
                    proof_call.contains(&field_str(case, "original").replace('^', "**")),
                    "{case_id}: SymPy call does not contain original polynomial"
                );
                assert_eq!(
                    proof_result, "0",
                    "{case_id}: SymPy reported nonzero factorisation residual"
                );
                let original = parse_expr(field_str(case, "original"), case_id, "original");
                let factors = case
                    .get("claimed_factors")
                    .and_then(Json::as_array)
                    .expect("missing factors");
                let factors: Vec<Ast> = factors
                    .iter()
                    .map(|factor| {
                        parse_expr(
                            factor.as_str().expect("factor is not a string"),
                            case_id,
                            "factor",
                        )
                    })
                    .collect();
                must_verify(
                    verify_factorisation(&original, &factors),
                    case_id,
                    "factorisation",
                );
                factorisations += 1;
            }
            other => panic!("{case_id}: unsupported case kind {other:?}"),
        }

        let wrong_answers = wrong_row
            .get("wrong_answers")
            .and_then(Json::as_array)
            .expect("missing wrong answers");
        for wrong in wrong_answers {
            let wrong_proof = wrong
                .get("sympy_verification")
                .expect("missing wrong-answer SymPy proof");
            assert_eq!(
                wrong_proof.get("verified"),
                Some(&Json::Bool(false)),
                "{case_id}: wrong answer lacks negative SymPy result"
            );
            let wrong_call = wrong_proof
                .get("call")
                .and_then(Json::as_str)
                .unwrap_or_else(|| panic!("{case_id}: wrong answer missing recorded SymPy call"));
            let wrong_result = field_str(wrong_proof, "result");
            assert_ne!(
                wrong_result, "0",
                "{case_id}: wrong claim has zero SymPy residual"
            );
            let wrong_value = match kind {
                "integral" => field_str(wrong, "claimed_antiderivative"),
                "identity" => field_str(wrong, "rhs"),
                _ => "",
            };
            if !wrong_value.is_empty() {
                assert!(
                    wrong_call.contains(&wrong_value.replace('^', "**")),
                    "{case_id}: SymPy wrong-answer call omits the mutant"
                );
            }
            assert!(!wrong_call.is_empty());
            assert!(wrong_proof.get("verified") == Some(&Json::Bool(false)));
            match kind {
                "integral" => {
                    let integrand = parse_expr(field_str(case, "integrand"), case_id, "integrand");
                    let mutant = parse_expr(
                        field_str(wrong, "claimed_antiderivative"),
                        case_id,
                        "wrong antiderivative",
                    );
                    must_reject(
                        verify_integral(&integrand, &mutant, field_str(case, "var")),
                        case_id,
                        "integral mutant",
                    );
                }
                "equation" => {
                    let lhs = parse_expr(field_str(case, "lhs"), case_id, "lhs");
                    let rhs = parse_expr(field_str(case, "rhs"), case_id, "rhs");
                    let roots = wrong
                        .get("claimed_roots")
                        .and_then(Json::as_array)
                        .expect("missing mutant roots");
                    let roots: Vec<f64> = roots
                        .iter()
                        .map(|root| root.as_number().expect("root is not numeric"))
                        .collect();
                    must_reject(
                        verify_equation_solution(
                            &Equation::new(lhs, rhs),
                            &roots,
                            field_str(case, "var"),
                        ),
                        case_id,
                        "equation mutant",
                    );
                }
                "identity" => {
                    let lhs = parse_expr(field_str(case, "lhs"), case_id, "lhs");
                    let rhs = parse_expr(field_str(wrong, "rhs"), case_id, "wrong rhs");
                    let vars = case
                        .get("vars")
                        .and_then(Json::as_array)
                        .expect("missing variables");
                    let vars: Vec<&str> = vars
                        .iter()
                        .map(|v| v.as_str().expect("variable is not a string"))
                        .collect();
                    must_reject(
                        verify_identity(&lhs, &rhs, &vars),
                        case_id,
                        "identity mutant",
                    );
                }
                "factorisation" => {
                    let original = parse_expr(field_str(case, "original"), case_id, "original");
                    let factors = wrong
                        .get("claimed_factors")
                        .and_then(Json::as_array)
                        .expect("missing mutant factors");
                    let factors: Vec<Ast> = factors
                        .iter()
                        .map(|factor| {
                            parse_expr(
                                factor.as_str().expect("factor is not a string"),
                                case_id,
                                "mutant factor",
                            )
                        })
                        .collect();
                    must_reject(
                        verify_factorisation(&original, &factors),
                        case_id,
                        "factorisation mutant",
                    );
                }
                _ => unreachable!(),
            }
            *error_kinds
                .entry(field_str(wrong, "error_kind").to_string())
                .or_insert(0) += 1;
            let _recorded_independent_result = wrong_result;
            mutant_count += 1;
        }
    }

    // F1: the topic spread is pinned, so a generator change that quietly drops
    // a topic fails here instead of shrinking the corpus unnoticed.
    let expected_topics: BTreeMap<String, usize> = [
        ("integration_by_parts", 90),
        ("logarithms", 62),
        ("polynomial_equations", 129),
        ("rational_equations", 60),
        ("substitution", 120),
        ("trig_identities", 90),
    ]
    .into_iter()
    .map(|(topic, count)| (topic.to_string(), count))
    .collect();
    assert_eq!(topics, expected_topics, "per-topic corpus counts changed");

    // F2: every wrong answer names its student-error kind, and the required
    // kinds that the B5 claim language cannot express are absent at 0 rather
    // than filled with something else.
    let expected_kinds: BTreeMap<String, usize> = [
        ("an extraneous root (squaring introduced it)", 9),
        ("dropped multiplicative constant", 71),
        ("misremembered trig identity", 90),
        ("omitted chain rule factor", 126),
        ("sign error after integration by parts", 90),
        ("wrong factor (quadratic split)", 120),
        ("wrong root: exponent slip", 120),
        ("wrong root: sign error", 120),
    ]
    .into_iter()
    .map(|(kind, count)| (kind.to_string(), count))
    .collect();
    assert_eq!(
        error_kinds, expected_kinds,
        "per-kind wrong-answer counts changed"
    );

    assert_eq!(
        (integrals, equations, identities, factorisations),
        (272, 129, 90, 60)
    );
    assert_eq!(mutant_count, 746);

    println!("B6 corpus: {} SymPy-confirmed claims accepted", cases.len());
    println!("B6 adversarial arm: {mutant_count} SymPy-disproved claims rejected with numeric counterexamples");
    println!("B6 claim kinds: {integrals} integrals, {equations} equations, {identities} identities, {factorisations} factorisations");
    println!("B6 problems per topic:");
    for (topic, count) in &topics {
        println!("  {topic}: {count}");
    }
    println!("B6 wrong answers per error kind:");
    for (kind, count) in &error_kinds {
        println!("  {kind}: {count}");
    }
}

/// V8 strict rule (owner decision `decisions.md` 2026-10-30; lead order in
/// `docs/team.md`): at a point where exactly one side is finite the verdict is
/// `FailedDomain`; a point where both sides are undefined is skipped. Each
/// `expect: reject` row must carry a real counterexample -- one side real and
/// the other not, or both real with different values -- recorded by the
/// committed SymPy generator `mathd/corpus/generate_corpus.py` and re-run by
/// `mathd/corpus/replay_calls.py`, so the counterexample is checked by
/// something other than the verifier. `expect: verify` is the control,
/// domain-015 `ln(x^3) = 3*ln(x)`: a true claim that looks like the trap, so
/// the strict rule must not over-reject it.
#[test]
fn domain_claims_strict_rule_rejects_16_and_verifies_the_control() {
    let rows = fixture_rows("corpus/domain_claims.jsonl");
    assert_eq!(rows.len(), 17, "domain claim count changed");
    let mut rejected = 0;
    let mut controls = 0;

    for row in &rows {
        let case_id = field_str(row, "id");
        let lhs = parse_expr(field_str(row, "lhs"), case_id, "lhs");
        let rhs = parse_expr(field_str(row, "rhs"), case_id, "rhs");
        let proof = row
            .get("sympy_verification")
            .unwrap_or_else(|| panic!("{case_id}: missing SymPy evidence"));
        let call = proof
            .get("call")
            .and_then(Json::as_str)
            .unwrap_or_else(|| panic!("{case_id}: missing recorded SymPy call"));
        let result = field_str(proof, "result");
        assert!(
            call.contains(".subs(x, "),
            "{case_id}: recorded SymPy evidence is not anchored at a point: {call}"
        );

        let verdict = verify_identity(&lhs, &rhs, &["x"]);
        match field_str(row, "expect") {
            "reject" => {
                // Independent half (not the verifier): the row's recorded
                // SymPy facts must show a real counterexample at a point.
                assert_eq!(
                    proof.get("verified"),
                    Some(&Json::Bool(false)),
                    "{case_id}: a must-reject row must record SymPy disagreement"
                );
                let counterexample = row
                    .get("counterexample")
                    .unwrap_or_else(|| panic!("{case_id}: reject row has no counterexample"));
                let kind = field_str(counterexample, "kind");
                let point = counterexample
                    .get("point")
                    .unwrap_or_else(|| panic!("{case_id}: counterexample has no point"));
                let x = point
                    .get("x")
                    .and_then(Json::as_number)
                    .unwrap_or_else(|| panic!("{case_id}: counterexample point has no x"));
                assert!(
                    x.is_finite(),
                    "{case_id}: counterexample point x is not finite: {x}"
                );
                match kind {
                    "values-differ" => {
                        let residual: f64 = result.parse().unwrap_or_else(|_| {
                            panic!("{case_id}: values-differ residual {result:?} is not a number")
                        });
                        assert!(
                            residual.is_finite() && residual != 0.0,
                            "{case_id}: recorded values-differ residual is {residual}"
                        );
                        must_reject(verdict, case_id, "domain claim");
                    }
                    "one-sided" => {
                        let undefined = field_str(counterexample, "undefined");
                        let expected_pair = if undefined == "rhs" {
                            "(True, False)"
                        } else {
                            "(False, True)"
                        };
                        assert_eq!(
                            result, expected_pair,
                            "{case_id}: SymPy is_real facts do not show {undefined} undefined"
                        );
                        // The verifier's side must agree with SymPy's side:
                        // that cross-check is why this row is accepted.
                        match &verdict {
                            Verdict::FailedDomain {
                                undefined: side,
                                defined_value,
                                ..
                            } => {
                                let side = match side {
                                    Side::Lhs => "lhs",
                                    Side::Rhs => "rhs",
                                };
                                assert_eq!(
                                    side, undefined,
                                    "{case_id}: verifier and SymPy disagree about which side is undefined"
                                );
                                assert!(
                                    defined_value.is_finite(),
                                    "{case_id}: defined side is not a finite value"
                                );
                            }
                            other => panic!(
                                "{case_id}: one-sided counterexample must yield FailedDomain, got {other:?}"
                            ),
                        }
                        must_reject(verdict, case_id, "domain claim");
                    }
                    other => panic!("{case_id}: unknown counterexample kind {other:?}"),
                }
                rejected += 1;
            }
            "verify" => {
                assert_eq!(
                    proof.get("verified"),
                    Some(&Json::Bool(true)),
                    "{case_id}: the control row must record SymPy agreement"
                );
                assert_eq!(
                    case_id, "domain-015",
                    "the control row is expected to be domain-015"
                );
                must_verify(verdict, case_id, "domain control claim");
                controls += 1;
            }
            other => panic!("{case_id}: unknown expect {other:?}"),
        }
    }

    assert_eq!(rejected, 16, "strict rule must reject 16 domain claims");
    assert_eq!(controls, 1, "strict rule must verify exactly 1 control row");
    assert_eq!(rows.len(), rejected + controls);
    println!(
        "V8 domain arm: {rejected}/17 domain claims rejected with recorded counterexample points"
    );
    println!("V8 domain arm: {controls}/17 control verified (domain-015 ln(x^3) = 3*ln(x))");
}

/// `corpus/edge_claims.jsonl`: false claims that hide from random points and a
/// fixed tolerance, each next to a true one. SymPy decided which is which
/// (`corpus/generate_edge_claims.py`). The file is compiled in, so that this
/// test needs no more files on Nucleus than before.
#[test]
fn edge_claims_get_the_verdict_sympy_gives() {
    let rows: Vec<Json> = include_str!("../corpus/edge_claims.jsonl")
        .lines()
        .map(|line| parse_json_line(line).expect("edge_claims.jsonl"))
        .collect();
    let (mut accepted, mut rejected, mut gaps) = (0, 0, 0);
    for row in &rows {
        let id = field_str(row, "id");
        let claim = format!("{} == {}", field_str(row, "lhs"), field_str(row, "rhs"));
        let lhs = parse_expr(field_str(row, "lhs"), id, "lhs");
        let rhs = parse_expr(field_str(row, "rhs"), id, "rhs");
        let verdict = verify_identity(&lhs, &rhs, &[]);
        if row.get("true") == Some(&Json::Bool(true)) {
            must_verify(verdict, id, &claim);
            accepted += 1;
            let side = identity_gap(&lhs, &rhs).map(|(_, side)| match side {
                Side::Lhs => "lhs",
                Side::Rhs => "rhs",
            });
            assert_eq!(side, row.get("gap").and_then(Json::as_str), "{id}: {claim}");
            gaps += usize::from(side.is_some());
        } else {
            assert!(
                !verdict.is_verified(),
                "{id}: false claim Verified: {claim}"
            );
            rejected += 1;
        }
    }
    println!("edge claims: {accepted} accepted, {gaps} of them with a gap, {rejected} rejected");
    assert_eq!((accepted, rejected, gaps), (32, 29, 6));
}

/// Worked by hand. 1000000001 is not 1000000000, however large the numbers;
/// the f64 nearest to a root is accepted, although it is not the root:
/// sqrt(1000000000000000000000) = 31622776601.68379332 to 20 digits.
#[test]
fn a_root_is_judged_by_the_rounding_of_its_own_check() {
    let check = |lhs: &str, rhs: &str, root: f64| {
        let equation = Equation::new(parse(lhs).unwrap(), parse(rhs).unwrap());
        verify_equation_solution(&equation, &[root], "x").is_verified()
    };
    assert!(check("x", "1000000000", 1000000000.0));
    assert!(!check("x", "1000000000", 1000000001.0));
    assert!(!check("x^2", "1000000000000", 1000000.0001));
    assert!(check("x^2", "10^21", 31622776601.683_792));
    assert!(!check("x^2", "10^21", 31622776601.683));
    // With another variable: x = 1000000001 does not solve x*a == 1000000000*a.
    assert!(check("x*a", "1000000000*a", 1000000000.0));
    assert!(!check("x*a", "1000000000*a", 1000000001.0));
}
