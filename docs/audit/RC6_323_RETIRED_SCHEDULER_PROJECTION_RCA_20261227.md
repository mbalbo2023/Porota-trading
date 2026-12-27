# RC6 323: retired-provider rows reappeared in the active scheduler

- RCA (source-only): at parent `80efa245862896854c6a73d57c6ed05ec75b518b`,
  the scheduler dashboard catalog statically advertised PPI history, catalog,
  focus quotes, universe coverage and an IOL-on-PPI-failure cascade. The generic
  persisted-row discovery path also treated any PPI job or cascade row as an
  internal current job. Thus a stale `source_sync`, `api_health`,
  `operational_jobs` or contract execution record was enough to keep a retired
  worker visible. The active IOL-only provider contract does not authorize
  that. This is a projection defect, not evidence of an actual host worker.
- Fix: remove the retired static catalog entries; apply the same closed
  current-scope filter to static and discovered rows. Preserve their
  persisted data, source identities and history (no DB writes). Preserve
  the real BYMA read-only consumer and its minimum 900-second cadence,
  single writer and no-entry authority. The observer implementation at
  `bf_production_paper_observer.py::_observe_structured_public_capture`
  confirms it reads the host publication rather than writes it. Retain
  native IOL receipts, unknown legitimate discovered jobs, existing contract
  negative and PAPER worker receipt guards. Correct the functional health
  label.
- Guard/regression: all four persisted evidence types, static catalog,
  factual native IOL receipt, BYMA read-only projection and prior worker
  constraints exercised. Updated existing generic source-sync proof from
  an old inactive PPI row to the actual BYMA reader. No test skipped or
  weakened; former source assertion inverted to forbid reintroduction.
- Test: 12 targeted cases pass on recovered local pinned Python 3.12 env
  (2026-12-27, no runtime/market data access). Full source CI and host
  timer/PID/receipt evidence remain NO_VERIFICADO.
- Lesson: a retired provider is not merely a removed worker. Both static
  descriptions and generic discovery from retained receipts require
  current-scope enforcement. Keep historical evidence read-only; only
  active authority may enter current operations projections.
