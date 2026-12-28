# RC6 #323 — technical admission and scheduler test reconciliation

2026-12-27, base `408c081311`; WRITE_OWNER scope four test files and this
RCA only. No production/host/Predeploy/Deploy/IOL or PPI provider operations.

## Error / RCA

Seven failures in the exact baseline (four weekend/holiday subtests,
two maintenance tests and one catalog projection test). The A229
technical-admission fixture still used a predecessor PPI/learner controller
and lacked the mandatory PAPER_ONLY_V1 topology. The actual postflight
correctly refused the fixture before exercising the expected off-hours
safety. The maintenance assertions still required the retired validation
publication, and the catalog test asserted obsolete reference terminology.

## Exact original custody

All original assertions and fixtures remain in Git source. Original file
byte identities:

| File | Git blob | SHA-256 |
| --- | --- | --- |
| tests/test_rc6_deploy_24x7.py | `c117ea5537d79cbc0443c1fafaa11b63aa9b14d6` | `e4dd75749d3e96d24233137e1a88c51f1af91a69e034c4243ba072a6f95561cc` |
| tests/test_maintenance_scheduler.py | `557b99058fa90aeb1721332a85f29ce1676378f5` | `9d37ff8ee7d1f6f034bbac2b3d81b20b0e19d8f3c668a5b477b9a7bfe11ecb24` |
| tests/test_rc6_internal_history_scheduler_guard.py | `f9298368ea6e87da761d34887ce442f719fd4454` | `eebf18ae20dea824d2763fd330e34f50be587e5d7d38f268d97df9d97b7a710c` |
| tests/test_rc6_family_scope_projection.py | `6d7272cf685985e5a377943947a4ed3960e873e2` | `6170455c98711ab64a731cbe718115b7924c9acab5ff5b8ee7e8901f8a280e0b` |

Retrieve exact bytes with `git show 408c081311:<path>` (read-only).
The retired validation publication has no active scheduler successor.
Its affirmative scheduling expectation exists solely in historical custody.

## Fix / guard

- Run the actual rootless probe and technical postflight in offline IOL
  PAPER_ONLY_V1 fixtures. Evidence is linked to the independent selector,
  current exit signer and gateway, exact eight native children, rate
  budget, and two bounded resource profiles. PPI stays NOT_ATTEMPTED.
  Closed-market selector explicitly publishes NOT_DUE. On both the Sunday
  and BYMA holiday, existing OPEN PAPER positions, database snapshot and
  exact operator pause/rearm intent survive unmodified.
- Existing private release and operator-provenance negatives remain,
  and both real order counter safety checks are reached and reject without
  loosening any runtime admission.
- Require the exact ten current maintenance jobs, no retired validation
  job, and prove its explicit CLI cannot reach the executor. Retain
  historical write scheduler exclusion and run its actual negative
  subprocess guard with a fail-on-launch fixture. No changes to PPI Watch.
- Correct the reference-only market family display text; retain every
  no-admission/no-permission and ambiguous identity assertion.

## Evidence / lesson

Exact baseline: 16 distinct tests, 29 JUnit records (unittest subtests),
seven failures. Final: 17 distinct tests, 30 JUnit records, zero failures,
errors or skips, adding the explicit denied executor regression.

Test active topology through the true admission owner, not a synthetic
historical controller. A technical calendar exception cannot relax
PAPER safety, operator provenance or physical owner evidence. A retired
scheduler producer must become an explicit denial test rather than an
expected task. Catalog identity evidence is never equivalent to PAPER
authority. No code changes, skips or broad exclusions.
