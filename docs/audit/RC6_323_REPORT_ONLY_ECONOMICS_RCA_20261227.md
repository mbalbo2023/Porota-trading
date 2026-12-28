# RC6 #323 — factual nonbinding economic report

Source-only isolated work from `983aafe62e0bcba736f759652b6d58f8d9c3782f`.
No host, provider, deployment, Predeploy, Promote, runtime restart, resize,
or real order. HOLD remains.

## Error, RCA, fix and permanent regression

- The general PAPER economic mode recorded the factual contemporaneous
  cost and reward/risk determination under a retired name. The old
  dashboard described this as a hypothetical evaluator, thereby implying
  live alternative decisions; one standalone panel even promised a
  mandatory veto regardless of the configured policy.
- The general report-only result is not authority to open; the price,
  unit, liquidity, risk, cash, sector, session and other native gates are
  unchanged. The general runtime mode is now `REPORT_ONLY` (or `BINDING`);
  the frozen manager emits it explicitly, and a manually supplied retired
  or unknown name is rejected by the broker. Fixed-income and scalping
  remain independently binding. No policy parameter has been changed.
- Receipt read-only compatibility preserves the original recorded mode
  and never infers a historical mode from current config. A conflict
  between raw stored modes remains a conflict even when their general
  semantic class is similar. An old service check is not current health;
  the old component is retained in the historical integrations filter,
  while the observer writes only `PAPER_ECONOMIC_GATE_REPORT`.
  Old persisted rows are not rewritten. Invalid current config is shown
  as unverified, not silently mapped or green.
- A related health defect was discovered: a globally nonbinding profile
  could fail to indicate RED when a receipt explicitly recorded a
  binding failed opening. The projection now uses the actual recorded
  mode and marks this invariant failure RED irrespective of the global
  setting; unidentified receipts are not made safe by inference.
- The offline differential replay uses the exact nonbinding token
  declared by each isolated authenticated revision, rejects unexpected
  revision defaults, and leaves the existing 186-case sample digest
  unchanged. This is offline fixture compatibility, not a live alias.
- Permanent tests cover legacy runtime rejection, manager's explicit
  frozen setting, report-only ordinary versus binding specialized
  scalping, historical raw receipt and conflict, stale old service
  health, actual binding contradiction under a report-only profile, and
  exact replay input preservation. Historical deployment scripts and
  existing ledger/index names were not changed. AI policy is separate.

**Lesson:** configuration names, factual evaluations, historical receipt
vocabulary and analysis-only hypotheses are different contracts. Health
must classify a decision by its recorded binding mode, not only the global
runtime setting. Preserve historical bytes without accepting their
selector as active authority.

## Verification

- Focused core: 109/109 passed, covering runtime, replay, shared admission,
  health, dashboard truth and retrospectively decoded receipts.
- Differential replay of all 186 cases in two isolated revisions: PASS,
  zero modified decisions or ledger facts, sample SHA
  `38e4d0bbb7b93417900a7e67c249bb186472857c1dea50b9c08f646a0f07869b`,
  results SHA before and after
  `1990a90eb7b507427cac0ca6a214f03220b6b05f3de3515fe9c54bd1f3616570`,
  zero real order counts in synthetic ledgers. This is not a live count.
- Expanded changed-file run: 921 total, 907 passed, 14 failed.
- All 14 failures reproduced at the exact unmodified base: one historical
  PPI test imports the removed evaluator module, 12 IOL tests import
  retired evaluator/module entrypoints, and one IOL startup test asserts
  a retired performance environment key. They are not evidence that the
  mode change weakened any economic gate. They remain test-custody
  migration blockers, not reason to restore old operational services.
- Receipt bytes and deployment runtime are unverified by these local
  tests. The coordinated integrator must reconcile the retired-test
  custody, run exact integrated CI, and test artifact/runtime separately.
