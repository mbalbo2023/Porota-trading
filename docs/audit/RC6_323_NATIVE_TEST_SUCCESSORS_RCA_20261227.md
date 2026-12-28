# RC6 — RCA: retired evaluation tests and their native successors

Date: 2026-12-27. Base: `219fa6178f0e46020b84113f7f29cbbd12bdd0af`.
Scope: detached WRITE_OWNER, offhost, no provider calls, no runtime/host
actions, no Predeploy/Deploy. Tests only; no authority changes.

## Error / cause

The broad diagnostic suite retained 14 parameterized failures reproducible at
the base: 13 in `test_rc6_iol_migration_offhost.py` and one in
`test_issue465_capability_cache.py`. Their stale imports or expected worker
roles referenced the intentionally removed learner, capture mode and publisher,
rather than testing the real independent PAPER successor. Reintroducing
those modules or skipping the tests would hide the architectural defect.

## Fix / permanent guards

| Cases | Retired contract | Native contract tested |
| --- | --- | --- |
| 1 | Optional learner and capture worker / config | `bv_paper_runtime.main` exact eight PAPER children, native selector and exit, retired flags excluded from release env, retired CLI rejected, real orders zero |
| 5 | Scalping publisher monkeypatch | Actual IOL scalping worker, exact same stream and REST-confirmed sample assertions; a forbidden-import guard instead of importing the retired publisher |
| 5 | Scanner publisher monkeypatch | Actual scanner planning, exact same stale/future/duplicate/cross-currency and open-priority checks; forbidden-import guard |
| 2 | Old parallel observation planner | `rc6_dynamic_universe.live.plan_observations`, the precise planner called by `PaperSelectionCore.tick`; retain original DISCOVERY/WARM/HOT, SCALPING NOT_READY, measured-cycle capacity, expiry, rate-limit and asset-reuse evidence checks; add explicit OBSERVE_ONLY / NOT_CALLED |
| 1 | Historical diagnostic consumer | `PaperSelectionCore._metadata`, actual read-only consumer of recorded negative events; preserve native identity/reason; verify no useful market fields, no event writes and zero real orders |

Historical diagnostic fixtures remain historical with an offline mock only;
this does not grant PPI an active provider role. No code, legacy evaluator,
replacement shim, or test exclusion was added. The native planner's output
does not authorize an entry.

## Evidence

The 14 direct migrated parameterized cases pass in the isolated recovered
dependency environment. The previously recorded baseline failures were
reproduced before this migration. All historical source files remain in Git
history. Expanded native-suite results are recorded by the owner after
collection.

## Lesson learned

Retirement is not complete when only production imports are removed.
Follow every former test contract to the exact current runtime owner. Convert
negative seams to tests that reject retired imports/config/CLI; retain all
domain assertions against the real native path and explicitly prove zero
market authority where consuming dated diagnostics. If no native successor
exists, record exact historical custody rather than fabricate one.
