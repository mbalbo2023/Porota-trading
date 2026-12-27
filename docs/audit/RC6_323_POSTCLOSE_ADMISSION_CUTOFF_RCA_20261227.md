# RC6 #323 — native postclose admission and common knowledge clock

Source base `80efa245862896854c6a73d57c6ed05ec75b518b`, tree
`92260852b59c4ec9b93ab54c72208a4a519ff3d9`. Offhost source-only
scope under issue #980/8129429254. No runtime or host write, no provider call,
no Predeploy/Deploy, no change of factual ledger or real-order authority.

## Actual wiring checked before modifying source

The existing `porota-snapshot-postclose-rc6.timer` / oneshot service selects
one audited calendar tick using `postclose_snapshot`. Its rootless
dispatcher `scripts/porota_rootless_jobs.py` runs snapshot, review,
`rc6_decision_evidence_report.py` as bounded dashboard-container child
processes, with a shared monotonic deadline and termination reserve. The
decision-report CLI denies off-slot calls before publication. Its
`materialize(..., scheduled=True)` admits only the audited slot after
BYMA, A3 and US closes. It writes immutable closure/revision/results and
daily admission receipt into the existing shared learning artifact
(`counterfactual_learning.sqlite`); repeated complete admission returns the
stored receipt, not another evaluation. The release path emits
`counterfactual_release_deferral`, not a generation. Dashboard readers
(`read_bounded`, `rc6_trader_dashboard/counterfactuals.py`,
`rc6_counterfactual_results.read_page`) consume versioned committed cuts.
Existing regression guards and proof of zero PAPER-reachable postclose
authority remain in place; no additional timer, worker, evaluator, or
replacement store was introduced. This is a source contract, not evidence of
what is physically installed on the Droplet.

## ERROR → RCA → FIX → GUARD

1. **Denied admission created an empty learning DB.** The scheduled producer
   previously called `_writer` (including schema initialization) before its
   environment and native source PAPER/zero-orders/CLOSED checks. An unsafe
   or OPEN source could therefore create an apparently present learning
   artifact despite a rejected computation. Reproduced for environment,
   nonzero native orders and OPEN session. Move the original safety guard and
   identity-bound native check before opening the learning store; recheck
   source and safety under the writer lock. Do not add a new store or relax a
   source guard.
2. **Revocation after reconciliation allowed publication.** Input source
   transactions are deliberately released between bounded reads. The old
   final check only compared the prepared cut to the previously recorded
   identity, not the actual current source guard. If the native guard changed
   after both cuts were prepared, the daily receipt could commit. Reproduced
   by changing native real-orders count in the real source after the prior
   session callback; the previous implementation returned successfully.
   Recheck the same environment and identity-bound native guard immediately
   before committing the output transaction. A revoked guard rolls back both
   prepared revisions/receipts; the previous immutable cut survives. This
   is a bounded read at the publication boundary, not a cross-database
   atomic lock on PAPER, and makes no live-runtime assertion.
3. **Factual report could use a later clock than its postclose source cut.**
   `publish` previously built the factual projection using default wall time
   before resolving `source_at`, then used the source cut for retrospective
   producers. A position closed just after an explicit cut incorrectly
   appeared as factual realized P&L. Resolve the actual observation cut first,
   pass it into `build(as_of=...)` and all four learning producers, including
   the NO_VERIFICADO fallback timestamp. Live EOD retry may select a genuinely
   later observed cut, but an explicit cut never upgrades to wall time.
   Reject conflicting explicit `source_at` and `as_of` before reads/writes.
   No changes to strategy calculations or ledger.

## TEST → EVIDENCIA

- Initial exact regression on `80efa245`: 5 failures (three denied writes,
  one mid-run revocation, one mismatched factual cutoff), reproduced locally.
- Same tests after the fix: 5 passed.
- Affected suite (counterfactual close, result and bounded readers, retired
  authority/boundary guards, learning storage, factual report, postclose
  retrospective wiring and native source, release refresh): 144 JUnit tests,
  0 errors/failures/skips, recovered dependency environment, disk-backed
  basetemp. This includes the existing real producer→store→dashboard
  integration, durable daily behavior, immutable prior sessions, and source
  bytes untouched. JUnit `cf-postclose-regression.xml`.
- Expanded explicit clock variants (source_at, as_of, both equal) and
  contradictory clocks before reads: 4 passed, 0 errors/failures/skips.
  JUnit `cf-cutoff-regression.xml`; the first case overlaps the preceding
  suite, so do not sum the counts as disjoint.
- Static `scripts.rc6_counterfactual_authority_guard`: PASS, zero
  violations. Architecture guard: PASS, 669 modules, 2170 edges, 601
  inherited cyclic edges, zero PAPER-reachable unresolved neutral sites.
  No new source imports or runtime roles.

## LESSON / remaining boundary

A safe scheduler slot is necessary but not sufficient to authorize writing.
Check both native source identity and current PAPER safety before schema
initialization and immediately before admitting durable results. Use one
observed knowledge clock for factual projections and postclose production;
do not compare later observed monetary outcomes against an earlier cut.
Real timer/child receipt, installed process/cgroup inventory, absence of
persistent evaluator, physical SQLite/runtime evidence, and postclose
production on the next applicable audited actual trading day remain
NO_VERIFICADO until the integrated deployment and subsequent wheel.
