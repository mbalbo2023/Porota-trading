# RC6 #323 — native committed counterfactual reader RCA

Date 2026-12-27; base `408c081311`. Scope only
`tests/test_rc6_counterfactual_learning.py` and this report. No runtime
change, host access, provider call, Predeploy/Deploy.

## Error / RCA

The four existing compatibility-reader tests failed: they asserted fabricated
zero counts when no closure existed, or required the deliberately retired
standalone JSON snapshot path and fallback to live profile hints in the
factual decision projection. This contradicted the real current reader,
which authorizes only a bounded, committed after-hours learning generation
bound to the native PAPER database identity and immutable captured input.

Exact archived original source:
Git object `e2e4fea8faa2da5c96ce44a0103c5342ab552532`,
SHA-256 `a816a13ec5878d765d166e3fb29f2cab3c9c8366c05d1f8f998dd8561a506547`.
Recover by
`git show 408c081311:tests/test_rc6_counterfactual_learning.py`.
The obsolete affirmative fallback is kept only in immutable source custody,
not restored as behavior.

## Fix / permanent guard

Four original behavioral categories have actual native coverage:
- Missing committed closure yields NO_VERIFICADO, empty counts and unknown
  totals (not falsely measured zeros); neither read path creates a store.
- Native postclose `materialize` with genuine frozen synthetic decision
  receipts rejects non-comparable temporal evidence and unsigned capture,
  even if a self-asserted comparable flag is supplied. Explicit rejection
  reasons and no entry authority survive into the bounded reader.
- Materialized closure reports current version and manifest, and remains
  historical observational only; no pre-cut data, no live evaluator called
  by read, native factual ledger unchanged and real orders zero.
- Old standalone JSON, duplicate projection and a factual projection
  carrying injected profile hints cannot authorize a comparison. Neither
  reader evaluates a live profile or creates a close DB.

No import/compatibility shim for the retired publisher, no old fallback,
no skipped or excluded case, no change in production code.

## Lesson

Do not normalize absent evidence to measured zeros, and never interpret
unverified JSON descriptions or factual decision projection as a second
counterfactual authority. Preserve the exact historical contract under
versioned custody; verify the new actual owner with a real commit and
bounded reader. The same immutable source and evaluation window are
mandatory preconditions; no resulting row can authorize an entry.

## Evidence

Baseline exact four tests reproduce four failures. Updated four pass.
The expanded current counterfactual suite is executed in the same recovered
offhost environment with disk-backed pytest basetemp. Result: 74 cases, zero failures, errors or skips.
