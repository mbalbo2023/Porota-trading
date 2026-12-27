# RC6 Python physical-retirement audit — exact d0911f44 (engineering-only)

Base **d0911f446675160323b03c0e1f294a86f0902c27** / tree **e9ed47e6b48bc6e8996c4e79688c125642424277**. READ_ONLY census; no claim of publication, physical installation or permission to delete. Source bridge adds historic main paths; recalculate against integrated tree.

## Counts and method
- 1576 tracked .py. Exact deploy-bundle selector includes 629 non-QA Python and excludes 947 paths under tests; exclusions are not deletion. Docker COPY intentionally retains QA in image except archive inputs and other .dockerignore exclusions.
- Existing exact python_source_provenance from artifact validator with declared PAPER roots, Docker CMD and active host-unit policy: 948 TEST_ONLY (includes a root test script), 409 DEPENDENCY_DECLARED, 212 REVIEW_REQUIRED, 4 HOST_ENTRYPOINT_DECLARED, 3 ENTRYPOINT_DECLARED; zero parse errors, unresolved container/child/source-cycle stages; one dynamic nonliteral site in tests/test_porota_runtime_controller.py, 13 shell/indirect host services unresolved. Declared reachability, not runtime-confirmed execution.
- rc6_python_provenance_d0911.json contains per-path classifications/reasons; rc6_ppi_name_refs_d0911.json contains exact case-sensitive filename/module-stem references in Python, QA, YAML/shell/systemd, policy, historical manifests and docs. Textual references are not automatically imports; AST provenance separately recovers literal dynamic imports.
- The 22 in devops-integrated-v3-summary.json are test nodes retired by existing exact policy (620 discovered / 598 active), not 22 source files. Retirement policy: 320 exact historical node bases across 62 modules, preserving other tests. SDK archive: 5 modules + 70 exact bases.
- All 26 non-test PPI-named Python paths are currently selected for deploy source bundle and copied by Docker; 16 declared reachable, 10 REVIEW_REQUIRED by static roots but with concrete historical/QA consumers. Retirement as a provider does not retire every compatibility schema or helper. No PPI Watch process inferred.

## Exact PPI-named source classification

ACTIVE (declared dependency) means a consumer path exists even if its branch is now disabled by IOL/policy; HISTORICAL_REQUIRED means concrete archival QA/control/data reference, not a statement of live runtime. No unreviewed path SAFE_DELETE.

| Path | Class at d0911 | Concrete reference (code/QA/control file counts) |
|---|---|---|
| ae_ppi_api_watch.py | ACTIVE (declared) | 4/0/0; LITERAL_DYNAMIC_IMPORT:o_dashboard.py; STATIC_IMPORT:am_api_health.py; STATIC_IMPORT:c_ppi_client.py |
| bd_ppi_readonly_guard.py | ACTIVE (declared) | 17/34/1; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:cf_intraday_scalping.py; STATIC_IMPORT:dj_caucion_live_ppi_rc6.py |
| c_ppi_client.py | ACTIVE (declared) | 18/9/1; STATIC_IMPORT:b_notifiers.py; STATIC_IMPORT:bb_runtime_status.py; STATIC_IMPORT:bc_dashboard_v163.py |
| ci_ppi_bond_estimate_patch_hf6.py | HISTORICAL_REQUIRED | 1/1/1; HF6 evidence runner + legacy shell runtime; old contract still has test. |
| cn_ppi_authenticated_family_scraper_hf6.py | HISTORICAL_REQUIRED | 3/0/2; Two legacy installation/collector shells, RC4 inventory and historical string in sources; not a new login path. |
| ct_ppi_history_salvage_hf6.py | ACTIVE (declared) | 2/6/1; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:scripts/rc6_history_cutoff_repair_once.py |
| dj_caucion_live_ppi_rc6.py | ACTIVE (declared) | 3/6/1; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:bt_caucion_paper.py; STATIC_IMPORT:di_caucion_cash_sweep_runtime_hf6.py |
| rc4_ppi_contract_normalizer.py | HISTORICAL_REQUIRED | 1/1/0; Historical trusted browser contract collector + regression. |
| rc6_ppi_contract_normalizer.py | HISTORICAL_REQUIRED | 2/2/0; Trusted browser contract and RC4 import job + tests; identity evidence must be retained. |
| rc6_ppi_future_contract_policy.py | ACTIVE (declared) | 6/13/1; STATIC_IMPORT:bs_instrument_contracts.py; STATIC_IMPORT:cp_contract_evidence_v2_hf6.py; STATIC_IMPORT:cr_contract_evidence_v2_mass_hf6.py |
| rc6_ppi_gateway_reader_adapter.py | ACTIVE (declared) | 4/18/1; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:cf_intraday_scalping.py; STATIC_IMPORT:dj_caucion_live_ppi_rc6.py |
| rc6_ppi_global_budget.py | ACTIVE (declared) | 9/18/1; STATIC_IMPORT:bd_ppi_readonly_guard.py; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:bl_candle_engine.py |
| rc6_ppi_iol_reconciliation_rc6.py | ACTIVE (declared) | 1/5/0; STATIC_IMPORT:iol_shadow_collector_rc6.py |
| rc6_ppi_native_request_receipt.py | ACTIVE (declared) | 5/5/1; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:bu_instrument_catalog.py; STATIC_IMPORT:rc6_fund_paper_runtime.py |
| rc6_ppi_option_contract_policy.py | ACTIVE (declared) | 4/6/1; STATIC_IMPORT:cr_contract_evidence_v2_mass_hf6.py; STATIC_IMPORT:rc6_paper_admission_gate.py; STATIC_IMPORT:rc6_reference_identity.py |
| rc6_ppi_public_fci_reference.py | HISTORICAL_REQUIRED | 0/1/0; Explicit IOL installed replay selection (scripts/rc6_iol_offhost.py:189 -> test_rc6_ppi_public_fci_reference.py). |
| rc6_ppi_scanner_provenance.py | ACTIVE (declared) | 2/6/0; STATIC_IMPORT:bf_production_paper_observer.py; STATIC_IMPORT:scripts/rc6_full_universe_evidence.py |
| rc6_ppi_shared_feed.py | ACTIVE (declared) | 8/30/1; STATIC_IMPORT:bl_candle_engine.py; STATIC_IMPORT:rc6_etf_minimum_investment.py; STATIC_IMPORT:rc6_fixed_income_sale_authority.py |
| rc6_ppi_shared_producer.py | ACTIVE (declared) | 2/2/0; STATIC_IMPORT:bd_ppi_readonly_guard.py |
| rc6_ppi_shared_rest_producer.py | ACTIVE (declared) | 4/2/1; STATIC_IMPORT:bl_candle_engine.py; STATIC_IMPORT:rc6_ppi_native_request_receipt.py; STATIC_IMPORT:rc6_ppi_shared_feed.py |
| rc6_ppi_shared_session_owner.py | HISTORICAL_REQUIRED | 0/6/0; Six QA references, including native replay test_rc6_ppi_gateway_family_ready.py and historical spot SDK. |
| scripts/build_v17_ppi_probe.py | HISTORICAL_REQUIRED | 0/1/0; Probe package builder only; counterpart + test_ppi_public_probe_v17.py and old manifest pins. Exact archive trial. |
| scripts/rc6_history_import_ppi_archive.py | HISTORICAL_REQUIRED | 0/1/0; Historical history import + explicit test; cannot assume data provenance obsolete. |
| scripts/rc6_ppi_capacity_benchmark.py | HISTORICAL_REQUIRED | 0/2/0; Capacity benchmark tests and promotion guard; archival SDK/native contract evidence. |
| scripts/v17_ppi_public_probe.py | HISTORICAL_REQUIRED | 1/1/0; Legacy CLI can access provider/host; counterpart + test_ppi_public_probe_v17.py and old manifest pins. Exact archive trial. |
| x_ppi_websocket.py | ACTIVE (declared) | 5/1/1; STATIC_IMPORT:ab_log_watch.py; STATIC_IMPORT:ah_market_tools.py; STATIC_IMPORT:c_ppi_client.py |

## First cohort: two probes retire from product artifact, preserve exact source/QA
- Old diagnostic CLIs have no current product Compose, systemd or workflow path references; main 5116bd6 did not contain either original path. Only each other, tests/test_ppi_public_probe_v17.py and old HF2/HF5/RC4 manifest pins. Public-probe host/provider code is unsuitable in runtime package even if guarded.
- Both files byte-identical to #322 product source f7cdd37: exact Git blobs 861feb679763dec349a369f37a040db61ddad9c9 and e20f8976c8ae351eeeff4c04efd231e26fd9e399. Local trial R100 moves into existing excluded and read-only-mounted tests/fixtures/archive/ppi_probe_v17/scripts/; manifest preserves Git SHA/blob/SHA256. All 51 original QA nodeids exact parity; old ZIP wire contract re-created with temporary mocked fixture. Scope partition policy unchanged.
- Local targeted tests (all 131 collected): 120 ACTIVE passed with SDK absent, 10 ARCHIVE_FIXTURES passed with pinned overlay, 1 existing retired workflow-name assertion excluded by exact existing policy. No new exclusions or skips. Original files and archival prefix rejected in actual artifact completeness and exact image provenance; original source paths rejected by source bundle selector. Permanent tests prove archive hashes and readonly mount. No provider or host calls. Scope guards exact path/prefix (not universal anti-renaming scanner).
- No other SAFE_DELETE. Next migration extract metadata/provenance and canonical identity helpers used in rc6_ppi_shared_feed, rc6_ppi_native_request_receipt, rc6_ppi_global_budget, rc6_ppi_gateway_reader_adapter while preserving contracts; move legacy SDK implementations/test assets only when reachability/fixture parity proven. rc6_ppi_public_fci_reference and historical native family tests are explicit IOL replay dependencies; migration must pair test/replay with installed exact-image proof.

## Required next evidence
1. Candidate CI exact proves all active and archived tests executed and image/source-bundle contain neither old path nor archive source. Current state DESARROLLADO local, no physical artifact claim.
2. Resolve remaining 212 unreviewed paths/13 indirect host services and historical SHA/external consumers before further retirement. Recompute union inventory only after source integration.
3. Preserve old manifests as dated evidence. No SAFE_DELETE (unrecoverable removal) for remaining named paths; first cohort RETIRED_NOT_PACKAGED only when candidate immutable artifact validated.
