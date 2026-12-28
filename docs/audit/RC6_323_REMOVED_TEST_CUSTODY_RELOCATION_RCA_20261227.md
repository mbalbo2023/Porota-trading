# RC6 #323 — Historical removed-test custody after active control relocation

**Owner:** #980 / 8131582102, source-only base
`c17320bb0c9c42495080b64e5a8b5ff69ce8b5dc`, tree
`1b505581228902c41f5801c0a4dfc7d339423bcb`. No runtime, workflow,
host, provider or credential operations.

## ERROR → RCA

Hosted product [run 52175816032 / job 161341530345](https://github.com/mbalbo2023/Porota-trading/actions/runs/52175816032/job/161341530345),
shard 13, failed `test_mixed_test_files_are_still_active_and_only_recorded_nodes_are_absent`
at source line 36: missing former pathname in the historical registry
(entry Git blob `38ed936d3399fc62a9be856fdd0fc22d0b422291`).
The second stale pathname is entry blob `cc22d3b71369cf2134660f5c714d2d4ad75fc604`.
Both are absent in frozen 338325d and current base; both have active,
byte-exact successors under functional names. The reviewed integrated
R100 relocation `438fec1b2493b082dc99c0da7f88ac7e01843830` parent
`4d526f9f0b958044a45ab354b8c5541f40140244` preserved the bytes,
but the historical custody test still attempted to read the former paths.

The [historical registry](RC6_323_REMOVED_TEST_SOURCE_CUSTODY.json) is
immutable: source commit `6ff3a79fb9c071bff8ced93b460b30e9c2702f5d`,
registry Git blob `c96c9ca222f3210a2c19c85be16c09bd9b554f6d`,
raw SHA256 `dd8186e85df78d1172508c5a43592ed07b60e1168994c6527802436e026169cb`.
Both recorded historical source blob and SHA256 match that exact Git commit;
both active successors match the immediate pre-rename source bytes.
The prior [relocation RCA](RC6_323_RETIREMENT_MIGRATED_CONTROLS_20261227.md)
requires this registry to remain byte-identical.

## FIX → GUARD

All 17 mixed registry entries remain unchanged. Pin the entire historical
receipt and two exact historical rows, separately validate destination
Git blob / SHA256 and current selector set, require old path absent even
as a symlink; normalize old retired nodes against the new path and prove
absence. Any recorded migrated selector must exist, no active destination
selector may enter the retirement catalogue. Unknown missing paths,
aliases, wrong successor/selector pins and incomplete relocation inventory
fail closed. No obsolete module re-created, test exclusion or source
behavior change.

| Historical record canonical SHA256 | Active destination |
|---|---|
| `a551d9976505b91e2e045836c637e65ade8a36a10f8f480e9aa09404d7eaa708` | `tests/test_rc6_exit_admission_factual_veto.py` |
| `3bbe0f1ce3c1c7f6e3de5c23d1ea8935d5e48f90caa295b7d4197f4356ac9dd1` | `tests/test_rc6_retired_macro_risk_boundary.py` |

| Active destination | Git blob | SHA256 | Base selectors | Selector digest |
|---|---|---|---|---|
| `tests/test_rc6_exit_admission_factual_veto.py` | `afc551141dd07050245bc59aa385b6657d1a663e` | `7a229b17a7239d9ba90b15de0f0fd56ef14dfe95056f1608689f50d016bc246a` | 5 | `fc00b98278b94e952049fc91dd914c285e87e1fc38dd12eb23d3e39acf3ce909` |
| `tests/test_rc6_retired_macro_risk_boundary.py` | `72ab5465bf3947a82034522b3f2b0eede4884a2b` | `af6620b44d53eb75cce2a874acab9fb919e908d4ae1cbed463bdf40b3dd65c68` | 2 | `54370d06c0a756afd13b2ed52ff8beeb273a5bdfb42a40adb21253683d6f6727` |

## TEST / evidence

Focal base RED (1 failed, no errors or skips), FileNotFoundError at line 36:
JUnit SHA256 `8a6283e13ed4154d471ac5e1598403448cfcafdff9115d4476b80ba1d1788203`.
Repaired module GREEN: 18 tests, zero failures/errors/skips; includes
missing/aliased source, bad byte and selector pin, old path resurrection,
unreviewed row, active selector wrongly retired, and forbidden retired
selector despite simulated source/selector repin.
JUnit SHA256 `03d0fb5121d126e43d63b2c5f0e3be12438435d8d054b6a5223bbaf65b241e89`.
Historical receipt raw checksum unchanged; zero retired-component
scanner hits in changed test source. Hosted regression and release/
runtime authority remain independently pending.
