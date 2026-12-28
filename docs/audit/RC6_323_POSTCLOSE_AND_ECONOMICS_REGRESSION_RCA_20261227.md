# RC6 #323 — source report and economic mode test regression

Base `408c081311`, 2026-12-27; offhost tests only. No live provider,
runtime write, host operation, Predeploy or Deploy.

## Error and cause

Three active diagnostic cases failed. Two supplied the retired literal to the
new strict economic mode selection rather than REPORT_ONLY. The broker
correctly rejected them before evaluating candidates. The third relied on
a deleted duplicate counterfactual projection after the factual postclose
report had been written. Its first failure in this executor was caused by
pytest's default `/tmp` being tmpfs; the scratch reader correctly raised
`SCRATCH_DISK_BACKED_REQUIRED`. Reproduction on disk-backed /workspace
revealed the precise stale-output assertion. The live CI runner already
enforces disk-backed isolated basetemp; no scratch guard may be weakened.

## Fix and regression

- The existing scalar binding net-economics and MERV fee-family/cost
  regressions now test REPORT_ONLY. Their original binding veto, unknown
  cost, no fill, real orders zero assertions are intact.
- The prior provisional snapshot regression now reads
  `decisions.output_path`, the actual single factual projection, and asserts
  read-only, no real authorization and absence of the retired duplicate.
- New active provider regression uses the real native IOL daily collector
  with an offhost GET-only fixture, proves a certified current receipt cannot
  retroactively certify a previous provisional snapshot, and a fresh snapshot
  with the same verified receipt can certify the factual report. Retain
  observation-only receipt authority, zero real orders and no retired report.
- No production code or policy modified.

## Evidence

Three exact initial failures reproduced. Historical receipt module on tmpfs
fails closed at local scratch guard; direct exception confirmed. On
disk-backed basetemp historical receipt module passed all other cases
and the designated case advanced to the retired output symbol. Final
run uses the same recovered dependency environment with disk-backed
`--basetemp` and includes the entire historical source contract, A222
scalping guarded release, public fee currency, and native IOL daily EOD
modules. Result: 113 JUnit cases, zero failures/errors/skips.

## Lesson

Test the actual current economic mode and factual publication owner, not
an archived UI label or duplicated report. CI temporary storage itself is
an evidence boundary: use certified disk-backed scratch and preserve
failure on tmpfs, rather than changing source validation to satisfy a
local harness. Add active provider parity to every archived snapshot
provenance regression so the retirement cannot weaken native source custody.
