# Retired PPI budget selector boot boundary (2026-12-27)

Status: DESARROLLADO / off-host source regression verified.
Scope: RC6 legacy mode manager and existing boot boundary tests; no PPI Watch,
budget signer/sidecar, historical provider evidence, or active product boot changes.

- ERROR/RCA: after retirement of the old budget launcher the mode manager still
  contained a permissive stand-alone selector validator used only by unit
  tests. The actual RC6 environment generator independently excludes these
  inputs. Testing a dead permissive parser was not a proof of the real boot
  boundary, and its presence suggested duplicate activation authority.
- FIX: remove the validator and retain only seven exact historical environment
  identities in the dashboard preview's rejection-only exclusion set.
  No active caller or forwarding path is introduced. Canonical IOL PAPER
  environment generation, safe order clamps and no-secret policy are preserved.
- GUARD/TEST: replace synthetic validation assertions with an equality check
  against the actual active `runtime_environments` result with no retired
  inputs. Explicit historical values, malformed values (including control
  characters, relative paths, invalid modes and non-string values), blanks and
  absent input cannot enter either active role. The legacy preview omits every
  retired field; simulation remains retired with exit 79 and no birth, stop,
  sidecar, environment-file or other runtime effect.
- EVIDENCE: `tests/test_rc6_a652_ppi_budget_boot_wiring.py`,
  `tests/test_rc6_a716_ppi_budget_boot_bridge.py` and
  `tests/test_rc6_mode_manager_candidate_image.py` — **45 passed, 27 subtests**
  in the focused local run. Exact old source remains in Git blob
  `9e5265c8e4ab77d36f1c806309ce48240122ff2e`; no historical executable
  compatibility alias is restored.
- LESSON: when authority is retired, test the actual current entry point
  and negative propagation boundary, not a duplicate historical helper.

No host, real credentials, order, deployment or physical service changes.
