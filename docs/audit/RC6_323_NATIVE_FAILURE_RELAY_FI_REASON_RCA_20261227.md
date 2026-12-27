# RC6 #323 — learning relay, FI fee and dashboard provenance regressions

Date 2026-12-27; base `739ab92b69`. Scope three test modules and this
RCA. Offline fixtures, no production code, host, provider network, real
orders, Predeploy or Deploy.

## Error and cause

Reproduced 15 failures in 60 cases on the exact base: 5 learning failure
relay tests expecting the retired validation publication as a fourth owner
command, 1 FI entry fee test demanding the former alternative exit ladder,
and 9 dashboard reason tests with source `TEST` omitted by the native factual
provenance filter. Each production behavior is intentional. The dashboard
StopIteration is not a rendering or digest defect: the fixture itself does
not claim admitted PAPER provenance.

## Exact original custody

| Original test file | Git blob | SHA-256 |
| --- | --- | --- |
| tests/test_rc6_learning_failure_relay.py | `4ca83f379101f17130f2ee65329a7b2404012b4c` | `994b8b0487c49cabdda4bc40e96d27e3fe205870ed1194e7cbf6028a37349c49` |
| tests/test_rc6_iol_public_secondary_cost_20261226.py | `77eedb2632ea00f622f93375e9121d37dc9b7340` | `b9fe48098b422f1c8cc82e4e486e2e60ea40feb470b464ec864e77a67d947431` |
| tests/test_rc6_dashboard_decision_reason_version.py | `3f6fa0e9685a651a3f1cf7ce35f576f431c937b6` | `fd7f9ae8c2901816aac21fcc58de9fd6060794854bf68cf0f2df4f5a4681ddd2` |

Exact old file bytes recover from `git show 739ab92b69:<path>`. The retired
hypothetical output and validation publication must remain historical only.

## Fix and permanent regression

- Native learning refresh issues exactly three observer-owner execs:
  bounded native FCI collection, native EOD daily receipt, and learning
  refresh. Mock dispatch fails if a retired parallel publisher is invoked.
  All child exit code, full-output digest/bytes, exact failure reason/phase,
  counters, private string boundary, immutable source coordinates and
  host→Actions→physical receipt causality assertions remain.
- Native FI current observed entry candidate uses unchanged public fee
  policy digest and full entry leg fee, plus exact entered cash. The
  retired scenario ladder is absent; its historical valuation remains
  in archived evidence. The real EXIT lane owns actual disposition costs,
  covered separately by native runtime/strategy tests.
- Dashboard provenance fixtures now use `PRODUCTION_PAPER` to exercise
  the original unmodified raw reason digest, independently computed SQL
  digest, point-in-time snapshot hash, receipt phase/symbol checks,
  missing gate stage and concurrent WAL writer regression. Add explicit
  rejection of unknown/retired provenance, and distinguish read-only
  historical LEGACY_IMPORT from the paper-only current projection. No
  schema or index edits and no weaker source filter.

## Evidence / lesson

Focal modules: baseline 15 failures in 60 cases; final 61 cases, all
passing, including one new provenance-negative test. Expanded suite
includes rootless jobs plus native FI runtime and strategy. All use the
same recovered offhost environment and disk-backed isolated basetemp. Expanded result: 202 cases, zero failures/errors/skips.

Gate and receipt evidence must be asserted against the rightful native
owner and source, not fake provenance or historical command counts.
A new factual fee guard must not recreate hypothetical alternatives for
parity with an abandoned model; keep actual entry/exit fees bound and
only archive exact prior counterfactual inputs. Do not weaken source
admission to make a test fixture visible.
