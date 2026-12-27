# RC6 #323 — native PAPER ledger/gate retirement

DESARROLLADO, local only; base `f7b17bd4fb597f3f7a503657cc646b2e19b5503a`. No host, Predeploy, Deploy, resize, broker orders or PPI Watch work.

## ERROR → RCA → FIX → GUARD → LESSON

- Legacy policy mode could silently defer a native veto; pure gate separately accepted arbitrary modes. Central exact vocabulary and positive sector limit; invalid/retired values fail closed both on broker and direct call. Existing binding/missing-evidence veto and valid nonbinding no-SQL unchanged. Regress all three authority keys. Lesson: an unknown authority is not nonbinding permission.
- Impossible IOL T+1 option leg read an alternate signal vector and computed momentum; direct caller could disregard settlement by a false flag. Preserve exact fresh identity/Book/Trade/generation, return factual REFERENCE_ONLY HOLD before reading vector. Guard poisoned vector, both lot families, wrong generation, paused identity, forged flag; true immediate BUY and PAPER fill reconciliation remain. Lesson: factual provenance of forbidden leg is not an alternate strategy.
- Test-only FCI model invented a percentage fee/rounded cash convention different from native fixed-policy exact unit/residual ledger, one test import and no production caller. Remove helper/test; test actual native allocation/value across amounts/NAVs with exact residual/fees and insufficient units; durable native debit/settlement/tamper tests and negative API guard. Lesson: exercise actual ledger owner.
- Live minute coverage unnecessarily calculated alternate momentum/range and unused hypothetical cost comparison. Remove computation/API; retain exact factual endpoints, volume, clocks, no forward filling, cycle output. Guard absent alternate fields/parameter and cutoff/crossing/missing metrics. Lesson: discard unconsumed alternate computation.
- Factual A3 public fee component and FI signed ledger attribution mislabeled. Use PUBLIC_COMPONENT_ONLY_NO_ENTRY_AUTHORITY and REPORT_ONLY plus explicit entry_authority=false; no change to missing rights/FX, fees, net cash, adjacency or position guards. Lesson: factual attribution isn't a trade permission.

## Exact original custody and retained identities

Base Git object custody (not compatibility code): `rc6_fund_paper_reconciler.py` e52d72e45babfb288078b8b80e5db0fb1c8a21cc / SHA-256 760cc73d38471e4873ed58adf710e212e65f865f134347476f7178c20a2a76af; `tests/test_rc6_native_fund_wire_authority.py` 145746d02cda473187f17160af0af86032b8d286 / e7d391ea5785f2a63326cee17c0eae452e943a1aec6f0c13e8b1f9752a57699c; `rc6_scalping_clock.py` 2e60725e7314bef93512412b8b8696312b7079a7 / c5f25878f63eb55437ed2a2d984a748186ecf0aa241a8498d2acf863eb35b22f; `tests/test_rc6_scalping_clock.py` bcd57ad40130bb830c18fbdb35a5ae2606b65eb4 / 4e225ea13d603e1c4bec87516c6470c1ed476b749464fd3ed2dd97b66d68eb7e.

Exact FI `_fee_contract` and `policy_digest` retain immutable dated tariff/model digest preimages under existing typed pins; changing those identifiers invalidates past positions and sale receipts. Both frozen FI digests remain verified; finite historical reason adapter unchanged. PPI event envelope consumed by Watch/selector untouched. Postclose historical scalping decoder processing hash/checkpoint compatibility untouched. Debt capacity, IOL observer, selector, index, dashboard and host out of scope.

Negative typed scopes for central guard, entire function incl. decorators/final newline:
- `tests/test_rc6_final_shared_risk.py::test_retired_or_invalid_gate_authority_never_silently_defers_native_admission`: 71a2f089e791468fd937a76fc865eb879300725e994e98464183594cbd2095cc.
- `tests/test_rc6_native_fund_wire_authority.py::test_retired_fund_cash_model_is_not_an_active_reconciler_api`: b5cfa27d02076fe8b4b4fa5adf08318421d73c4cd9d635b2e8df07e1a6b51ac1.

## TEST → EVIDENCE

- Native FCI, native runtime and frozen FI model: 124/124 passed under namespace UID0, zero skip.
- Initial UID1000 broader run: 294 passed, 63 skipped UID0, two direct native IOL fixtures incorrectly used T+1 despite expecting immediate admission. Explicitly corrected fixtures to immediate; T+1 actual negative remains HOLD.
- Subsequent option/universe/scalping/fee: 54/54 pass. Overlapping scalping readiness files reverted in favor of IOL owner's verified independent commit `de8abfa9602dc117420168128332bc36a9be9328`.
- Postclose + factual minute coverage/retrospective/counterfactual: 158/158 PASS, zero skip.
- Broad namespace UID0: 396/397 PASS; one out-of-scope old scalping source-inspection test `test_worker_source_pairs_recheck_before_advancing_rotation_cursor` failed while overlapping files were reverted, root notified. No CI/artifact/host/runtime claim.
