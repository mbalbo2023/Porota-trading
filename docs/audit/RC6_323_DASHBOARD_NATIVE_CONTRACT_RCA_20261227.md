# RCA · Dashboard native PAPER contract · RC6 #323 · 2026-12-27

- **Error:** Four tests in `tests/test_dashboard_paper_v1634.py` and
  `tests/test_rc6_732_family_ui_contract.py` reproduced on exact local
  base `2b3d2e437a593be47bd12e0edd9355f91ef7dbdd` (tree
  `597d283869046e5a47df3d511fa6fa3ada351455`). The original failing test
  identities are retained in the base commit and prior shard-3 receipt
  (`91f8c38e83fc45dd4a753b8433b34e179bd6652e`).
- **RCA:** The assertions depended on the withdrawn validation navigation
  and a removed experimental dataset accessor, although the dashboard
  intentionally replaced both with factual PAPER evidence. Two tests
  required the obsolete route; two failed before exercising the active
  view, when attempting to patch the nonexistent accessor.
- **Fix/guard:** Retain idempotent, single-navigation, modern-document
  assertions; explicitly require absence of the withdrawn route and
  presence of the remaining system/learning entries. Test the actual
  family-view dispatch: absent IOL authority permits catalog fallback with
  a reason, while IOL REST obtains PAPER coverage. Test that the signals
  view requests factual decisions only and publishes the instrument's
  recorded score, decision provenance and reason, never cohort performance
  as prospective instrument evidence. Preserve the existing independent
  route-absence, current-catalog/scanner, native decision, and all-page
  read-only regressions. No source/product change or exemption to a CI
  selector, and no restoration of a withdrawn route or executable module.
- **Test/evidence:** Exact base: four focal failures. Fixed test-only delta:
  93 passed, zero failures/errors/skips across
  `test_dashboard_paper_v1634.py`, `test_rc6_732_family_ui_contract.py`,
  `test_rc6_paper_only_dashboard.py`,
  `test_rc6_trader_navigation_semantics.py`, and
  `test_rc6_wheel_dashboard_display.py`, in local Python 3.12.16 using
  the existing test venv. Full source CI, browser visual and host/runtime
  evidence remain NO_VERIFICADO.
- **Lesson:** Retirement must migrate the positive assertions of every
  consumer test to the current authority and carry negative regressions
  for retired navigation, not merely remove assertions or reintroduce
  obsolete accessors for compatibility with stale fixtures.
