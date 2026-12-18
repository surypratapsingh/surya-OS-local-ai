# Work order N4g: command model v6, scored once on test6

Written by the lead (claude), 2026-12-18, before any v6 change. Blocks PR #29.

## Why
PR #29 (`n8/nova-os-apps`, N1 to N8b) cannot merge: `test_intent.GateTests` fails in CI
and locally. Command model v5 on `intent/data/test5.jsonl`: 82 right, 8 missed,
8 wrong, 2 false actions (need at least 84, at most 2 wrong, 0 false). The branch
records this itself in commit 5a74bf3 and `docs/logs/n4f-evidence.log` (on `n8/nova-os-apps`, not yet on main). test5 is spent.

## The test set
`intent/data/test6.jsonl`, hand-written by the lead, committed to main before v6 exists.
sha256 `2f9150382d47ea2df9756f13017f9ffc6c0f523fc66408360a2b1e6bc91eea1f`.
153 lines: 98 actions, 55 chat, the same per-capability mix as test5. Config: the
existing `intent/data/test2-config.json` on `n8/nova-os-apps`. No model has been scored on it.
`tools/check_intent_test_set.py intent/data/test6.jsonl intent/data` exits 0 against
the 47,959 distinct lines of intent/data at 710a017 (no line of test6 is in any
training, dev or earlier test file).

## Rules
1. Do not open, read or print test6 while building v6. Build and tune on test5,
   dev-hand and generated data only.
2. Before training, re-run `tools/check_intent_test_set.py` against the new training
   data. If any test6 line appears in it, stop and report; do not edit test6.
3. Freeze v6 (commit the model and its sha256) before scoring test6, as N4f did.
4. Score test6 once. Switch `TEST_SET` in `novacore/tests/test_intent.py` to test6.
   The gate stays as it is: 0 false actions, at most 2 wrong, at least 84 right.
   Do not change the thresholds or the test.
5. If v6 fails, commit the failing result, as 5a74bf3 did. That is an acceptable outcome.

## Done means
CI green on the PR #29 branch with test6 as the gate, and the scoring transcript committed
as `docs/logs/n4g-evidence.log` (does not exist yet; it is the deliverable).
