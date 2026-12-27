# RC6 #323 — legacy diagnostics and withdrawn HF2 deployment authority

Base `80efa245862896854c6a73d57c6ed05ec75b518b`, tree `92260852b59c4ec9b93ab54c72208a4a519ff3d9`. Source-only under issue #980/8129429254. No host, remote mutation, physical workflow deletion, provider call or deploy.

## Legacy incident probes — keep until the control partition can be migrated exactly

The tracked workflow catalog was reconciled: `checkpoint-attestation.yml`, `ci.yml`, `porota-predeploy-v2.yml`, `porota-deploy-v2-promote.yml`, `porota-rootless-host.yml`, `rc6-paper-rearm.yml`, `rc6-a386-schedule-canary-readonly.yml`. No current workflow, Compose, active systemd, deploy wiring or Dockerfile entrypoint directly references the seven incident probe/report module names. This is source reachability evidence only. The Dockerfile copies the filtered tree, and these Python scripts are not excluded by .dockerignore; absence of a current caller is not proof they cannot still be invoked as standalone scripts or of physical absence in an installed image.

Exact non-policy callers found by tracked module-name search: each corresponding test module; A652 imports A516 at its runner/receipt boundaries (including source transport); wholly historical `tests/test_rc6_a626_consolidated_readonly.py` imports A516 and asserts its old workflow transport. A725 interprets historic A724 physical receipts offhost without calling the A724 script. A516/A665 also have workflow-specific historical delegates; the retirement ledger preserves A626/A652/A665 and history-fresh workflow sources and marks physical replacement and remote disable/delete unverified/not executed. Existing references in `scripts/rc6_main_ci_scope.py`, `.github/control-ci-scopes.json`, `ops/policy/rc6-dual-suite-plan-v1.json`, retirement ledger and A516 secret-fixture policy are contracts, not operational schedules.

These seven corresponding test modules remain `CONTROL_ONLY_SOURCE_BOUND` and are in current_control. Their exact declared selectors (not parameter-expanded collection counts) total 210: 203 current and 7 historical delegated selectors. Removing them or their dependencies would remove required independent coverage, not merely reduce textual references. The base retirement report counts 132 retained references across the six incident script/test groups A516/A652/A665/A724/A726/A730; A725 counts zero. No waiver, guard edit, or deletion of these paths was made.

| Module | Current declared selectors | Historical delegates |
|---|---:|---:|
| `rc6_a516_host_budget_metadata_ro` | 23 | 1 |
| `rc6_a652_watch_budget_micro_readonly` | 34 | 0 |
| `rc6_a665_cold_queue_readonly` | 49 | 6 |
| `rc6_a724_postfailed_physical_ro` | 30 | 0 |
| `rc6_a725_weekend_offhost` | 10 | 0 |
| `rc6_a726_postfailure_deep_ro` | 44 | 0 |
| `rc6_a730_cold_recovery_readonly` | 20 | 0 |

### Exact source byte custody

Historical source `5116bd6a51f06c34d5d238bc8ab5fae019e026ee` / tree `303f21ea304929bf3fdae3e903a46b1ecbe157f9` and product source `f7cdd37b0c8d73d7ad56a4572742714acb1141d3` / tree `b71443d3fcf45095ad6e2bd3df20f7f98e80b732` were read from the recovered immutable local Git object store and tree IDs verified. All 14 incident paths are absent from the product tree; 11/14 of current files match the historical tree bytes. The three mismatches are specific: A724 script updates the old IOL timer identifier to the current observation name; A726 and A730 test files switch from sys.path mutation/unqualified import to package imports. The exact current bytes below and the existing delegated coverage must survive any migration. Remote provenance of old commits and old physical workflow state are not inferred.

| Source path | Current Git blob | Current SHA-256 | Historical Git blob (if different) |
|---|---|---|---|
| `scripts/rc6_a516_host_budget_metadata_ro.py` | `1e1336c8cb67c5dd21821352a9e3e6e070c1601a` | `9d08b92323d0839a0e215f829d997ce895700252a51259b1732a97979074431b` | same |
| `tests/test_rc6_a516_host_budget_metadata_ro.py` | `6aab9cb7ced721548e8df14d3631cac376411619` | `2180bbefdb6e039d2b598754af0f4d0ccb8e30cc68eddb133f9b6e2d08dd78c1` | same |
| `scripts/rc6_a652_watch_budget_micro_readonly.py` | `3df3bb2f84306a4910f56775b4eba210c6ff6c72` | `a3b6741ad5983f7e3cf4ea8cc97161208fc9a1c26fe1dbe1724efb6a6c45a2f2` | same |
| `tests/test_rc6_a652_watch_budget_micro_readonly.py` | `540a2f7368f20253664c1d987ad41cba69cbc372` | `9ce5d8f7dac0a1f425509ae9493e0f67f5bc73b2b460bee71195333cc6c03137` | same |
| `scripts/rc6_a665_cold_queue_readonly.py` | `a913b0c0442b52acd142c33d7ddb070eb175b517` | `9adcf62dfaa547d9c73220c26127d29257633d8b8390b78c60d63c5a5c11b772` | same |
| `tests/test_rc6_a665_cold_queue_readonly.py` | `70dda6b7e4dc7814b48c2edfd7a962e59198700c` | `35fd4a934d9b0c65841039c3525f03ef100fa2f39372c8ec2d33e91942f48f72` | same |
| `scripts/rc6_a724_postfailed_physical_ro.py` | `5a5c314e04a8fce4aac5224b1ed867165e0f0319` | `28582d921631453f11a95143f072c7b813ef6c1e46237d2050db73aed8bef55e` | `09a151e152f1f50ec0d8bfd97540be7d6e44e84c` |
| `tests/test_rc6_a724_postfailed_physical_ro.py` | `5e40cfe41b34a97e59203ef517f65c5989afa125` | `3260ad3fc4cf3ab3ac52159393f40e83dc27bbcd52b6fbfeeffc6b354782421f` | same |
| `scripts/rc6_a725_weekend_offhost.py` | `58e124db61bf317b90f06080c721e2b969dbcde8` | `32675c5ff1ca746539e63f27d2c46cd1b8092a71475f790f122f166861500e24` | same |
| `tests/test_rc6_a725_weekend_offhost.py` | `1a8e6c3d0f747f929fea4332e29a88e40a1049a0` | `aa132be64d98b0a7226a91f515003236c9a73787c96b2eae746e81ae7cf0b81b` | same |
| `scripts/rc6_a726_postfailure_deep_ro.py` | `1f36072721c4c33681ca2377e6e7bd2db7a15cee` | `30a0cd00eb12ef241ee25b4c09407b4059bee1d4c00f4db9e349872584260995` | same |
| `tests/test_rc6_a726_postfailure_deep_ro.py` | `83e617c64f20ae594453233b772778fa9fbd0a05` | `b799cbd57e663e2cd7537988543805c2afed146e7754d5c0b6b6561354cf0852` | `6d60c6dd7eb662e27fbfdb67efcbaf0aa12e90a6` |
| `scripts/rc6_a730_cold_recovery_readonly.py` | `97758a85b808e4b7bbab157590da30cc9fe56a22` | `aea31c33e7977d9bca7d9b5c39452934ea47940fc37112941bf6a8ba6c1516f7` | same |
| `tests/test_rc6_a730_cold_recovery_readonly.py` | `7db4f8bfe0c92ad0138f81cff2488bae901ea73e` | `35edd17a0031203c00048e1ced80f07251491f3e647f0abb6bf5081bf96ddc17` | `4e6a72d98c8dbf066f789516482c52244f2f9311` |

Migration acceptance: keep exact test/source blobs in a published, verified immutable control source; preserve all current and delegated node IDs (seven existing historical selectors run at their existing source authority), including A626 import dependencies; compare exact selector inventory before/after; prove the current workflow route never invokes these probes; verify archived evidence is excluded from application discovery and release image; then remove executable copies and collect both suites on the exact candidate. Do not repin a changed A724/A726/A730 source to an older SHA or drop control tests. This remains BLOQUEADO for an uncoordinated deletion; actual remote and physical state NO_VERIFICADO.

## ERROR → RCA → FIX → GUARD: explicitly obsolete HF2 deployer

The old `scripts/v17_rc3_hf2_deploy.py` was still importable and admitted into the Dockerfile filtered checkout. Its implementation explicitly acquired a host lock, used non-interactive sudo/Docker, built an old image on the host, attempted activation and automatically rolled back to HF1 on failure. This is incompatible with the current rootless, artifact-only Deploy V2 and FIX-FORWARD-only contract. Its exclusively old test file asserted this exact deployment and rollback implementation; it was not a successor runtime safety contract.

The exact module name and test name had no current entrypoint, workflow, systemd, deploy, control-policy, delegated selector or retired-product selector caller. The only nonhistorical test import was the five-node `tests/test_deploy_rc3_hf2.py` cohort. Historic package manifests mention both paths; preserved as history with no byte changes. Remove the two executable/collectable paths; keep the actual Deploy V2, release artifact, host mutex and PAPER safety controls. New `tests/test_rc6_retired_hf2_deploy_authority.py` asserts both paths and the old import surface are absent (including dangling symlinks), and searches current source/control plane files for the exact old entrypoint identity. Two exact legacy JSON manifest filenames are evidence, not entrypoints; no broad path waiver.

### HF2 source and test evidence

Both removed full files match the original product commit/tree above exactly; both SHA-256 values also match the unmodified `HF2_MANIFEST.sha256`. Git blobs are byte-exact source custody, not runnable files in the new tree.

| Removed file | Git blob | SHA-256 | Bytes |
|---|---|---|---:|
| `scripts/v17_rc3_hf2_deploy.py` | `0b55e3e3c237c306a9d39df803ae8619af8076ed` | `613d51b75c24d5769dda96ebfab9869bd3ef8d51b2ad8cf7c0a08b0b33c3303b` | 12584 |
| `tests/test_deploy_rc3_hf2.py` | `3af992a29b7b5e2e325eafcd42ea9d03b8d56dea` | `eb47460d10e546f9a7ecc6046258ee4b91bb78d141d9793da48f0e8a3fa895b7` | 1724 |

Exact five base node IDs with original source spans and SHA-256 (span includes the original line ending):

| Removed node ID | Source lines | SHA-256 |
|---|---:|---|
| `tests/test_deploy_rc3_hf2.py::test_deploy_no_hace_backup_antes_de_validar_runtime` | 8–13 | `0756f307c08c5b9cecd31d317000ad1479d421c445e274905ac1b6adfc6587da` |
| `tests/test_deploy_rc3_hf2.py::test_sudo_es_siempre_no_interactivo` | 16–21 | `f899637bd4eb42a244e45463181846d73f6dc20a743f8c5af88cd5b55bab517a` |
| `tests/test_deploy_rc3_hf2.py::test_entorno_del_contenedor_no_se_imprime_y_no_expone_secretos` | 24–26 | `d22dc657cf09c83e450667229fd408991181c3719d538040340685f47117d2e3` |
| `tests/test_deploy_rc3_hf2.py::test_validacion_exige_modo_simulado_y_cero_ordenes_reales` | 29–38 | `cfff7295e2636cb14fc217e420c742ceae443a2e66190c38bcda5954e1476072` |
| `tests/test_deploy_rc3_hf2.py::test_falla_posterior_a_activacion_dispara_rollback_hf1` | 41–45 | `e60bb9ef4cf89cc60a745bc6c49f95da9d53f7dff0646db75d26063bfa787735` |

Preserved historical source manifest SHA-256:
- `HF2_MANIFEST.sha256`: `b68fd632a8d880843e27dd4ef6cbbc5d24103503cbb50123fb1b29a791f74e93`
- `HF5_EXPORT_MANIFEST.json`: `f52db6c75dfdc40da3e325142d7efbed9ec3b4b05c2a4a2d21c83f702988eee8`
- `RC4_PACKAGE_MANIFEST.json`: `b318b3016975a9d2c5e05cbd2b3531e7b85d412ecfc666e0af2caae892e9b4ae`
- `RC4_TEST_FILE_MATRIX.tsv`: `aa600c3a18d51910ecd6bb02b0e4a5d98ca5fa1618d72f9c7a34585083199680`

### TEST → EVIDENCE

- RED: both negative tests failed on source containing HF2; five original tests passed. `hf2-retirement-red.xml`: 7 tests, 2 failures, 0 errors/skips; SHA-256 `479a20d1b95e388b419b3047529aa9aeefc5a6a267f74064a8b4e9771f19161a`.
- GREEN: negative tests, workflow authority guard and PAPER deploy preflight: 89 passed, 0 failures/errors/skips. `hf2-retirement-focused-green.xml` SHA-256 `8c91d8a9d8a1b1a67ddf517901a7c3bda932e1147f2185940909937203e1e961`.
- A broader raw generic-deploy test invocation collected 125 nodes, 21 failed due to exact existing product-retired workflow selectors. All 21 were checked against `ops/policy/retired-release-tests.json`, and the same explicit pre-existing governed selector list (unchanged) yielded 104 passed, 0 failures/errors/skips. `hf2-retirement-governed-green.xml` SHA-256 `e636443ef395e8758deeb38cc78108e70a2b050c94bc3dbe6f0e849aa6dff085`. The two suites overlap; their counts are not additive.
- Old source collection declared five removed nodes; current focused collection declares two new nodes. No current-control selector, historical delegate, or product-retired selector was changed by this removal.

The broader `scripts/ws_motor_11_replay.py` and its six tests are a disposable fixture exercising the current catalog/identity boundary per instrument and remain preserved, not retired by name. Other old release scripts (including HF6) and modern replay, source repair and risk modules are out of this narrow change; separate RCA and exact caller/coverage analysis is required before any further removal.

LESSON: old workflow retirement is not the same as deleting obsolete executable authority. Preserve exact historical bytes and identify policy-selected tests before removal, especially mixed audit collectors. Where the obsolete file actually implements an outdated deployment mechanism, retire its path and its exclusively old contract together and add a negative reintroduction regression. Artifact removal and deployment/runtime safety remain NO_VERIFICADO until validated on the integrated candidate.
