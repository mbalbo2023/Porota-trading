"""Fail closed on reintroduced retired component paths, source or config.

Historical evidence is permitted only by explicit, byte-exact custody entries.
This is a textual guard, not a substitute for import/runtime topology tests.
"""
from __future__ import annotations
import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

CONTROL_PATH = "scripts/rc6_retired_component_guard.py"
CONTROL_TEST = "tests/test_rc6_retired_component_guard.py"
CUSTODY = "ops/policy/rc6-retired-component-custody-v1.json"
WORKFLOW_LEDGER = "ops/policy/retired-workflows.json"
HOST_POLICY = "ops/policy/host-control-plane-reconciliation-v2.json"
RETIRED_OBSERVATION_UNITS = (
    "porota-iol-shadow-collector-rc6.service",
    "porota-iol-shadow-collector-rc6.timer",
)
BYMA_REVIEW = "ops/policy/rc6-byma-reviewed-authority-v1.json"
BYMA_REVIEWED_FOR = "2026 calendar, PAPER/SHADOW only"
# The workflow authority guard independently pins the complete retirement ledger.
# These row pins grant only two historical identity fields, never the whole policy.
WORKFLOW_ROW_CUSTODY = {
    ".github/workflows/rc6-final-shadow-test-alignment-20260910.yml": "6dd85c39afdd7fe1c74dd1c3768f76325e0b4329b685fe13ba466f1aab141adb",
    ".github/workflows/rc6-iol-shadow-observation-tests.yml": "6df0fca6d38480febd41004407aaff7f829c007e47b4f1e3165f608699195e69",
    ".github/workflows/rc6-iol-shadow-runtime-tests.yml": "f59feb8adba47d953fd51cf14158b924ba9180e0b3c2b804938409801a28dc9f",
    ".github/workflows/rc6-ppi-capacity-shadow.yml": "d26df01e8978f212af7518bb781e7d83aec840fe62ec4d2e578c4145f2d8e656",
    ".github/workflows/rc6-shadow-validation-view.yml": "23065f2e24aa787879289005d252336279aba322cd0ccda0b4f24166c8980702",
    ".github/workflows/rc6-wave6-history-web-shadow-validate-20260908.yml": "18b52d805de16baaaf7bf578fa755291c6055b58b5b8f4ae30727fcb38a443db",
}
# Exact reviewed top-level negative-test, archive-adapter, and historical
# transition scopes. The digest covers the full physical source span including
# decorators, comments and final newline, never the containing file.
# The lexical exception is confined to the selected spans. New references or
# changes in a reviewed scope require classification and review, not a rebaseline.
NEGATIVE_SCOPE_CUSTODY = {'bf_production_paper_observer.py': {('FUNCTION', '_economic_report_summary'): 'adb33b3a288bf527531da07c6603cb4882b5035a344f9b9e3b45bf0d9371d574',
                                     ('IMPORT', 'rc6_runtime_default_contract'): 'fecdcb347d949fa1315e90460b3424ea25f9224e24ee133eda62c983058c43cc'},
 'bg_paper_dashboard.py': {('FUNCTION', '_economics_status'): '728241102ca2621d161f61764193d14cd7fe266652a13f2a05aabc31376ba0fd',
                           ('IMPORT', 'rc6_runtime_default_contract'): '491787e0ec10dfe0e13d3589b184d498c63dea774989eb4c1bdd23ac3fda3ac9'},
 'rc6_family_readiness.py': {('FUNCTION', 'family_role'): '162a59b4c761642b269d625333b877566c2c25fd52a92a30c2a346dd954a23ac'},
 'rc6_fixed_income_paper_contract.py': {('FUNCTION', '_fee_contract'): 'dbbb693c2682f8999474362771e512d52fc977d20404ab13979bb77765587162'},
 'rc6_fixed_income_paper_model.py': {('FUNCTION', 'policy_digest'): '8002d6edc702cb6605fc87bf5ea02d73412bba3b1decd5ed851af63ad87f180f'},
 'rc6_fixed_income_terms_contract.py': {('ASSIGN', '_DATED_REASON_CODES'): '6b2d20dc3ab640487ae23b53e9d4ee6bdc911f6027fca76de324e1bdb02a8c39',
                                        ('FUNCTION', '_archived_reason'): '7ffe5396ada4018ae16914925baf239d712973e50534117b04fcd44e10064781'},
 'rc6_fund_nav_history.py': {('FUNCTION', 'frozen_class_terms'): '2271b83cb20c27c9ff4d1c81925e1b70d6701e9dffcaa3d4518286836dbc31f4'},
 'rc6_iol_observation_custody.py': {('ASSIGN', 'HISTORICAL_PAYLOAD_MODE'): '8dd062244951f44325dae3ef13dc49b4cd803784761d3ed150364948b4e03ddc',
                                    ('ASSIGN', 'MAX_BYTES'): 'aa5f1412e90d87cd54982cfcce0309b4db844e44540902b78111677f2c59b386',
                                    ('ASSIGN', 'SCHEMA'): 'a534f0adb90ceadf5aea67e4db84d09d4ad820503b4408f44978c502f6bf877e',
                                    ('ASSIGN', 'SCHEMAS'): 'b2757d0948b9a29e2329ea06a1d4b5912c962c147e8e18fe1637e0f864cfe32d',
                                    ('FUNCTION', '_config'): 'd5cdbd81e15a873749c2851ca08e3b9c5592523f376c01b170544199901c107a',
                                    ('FUNCTION', '_pairs_unique'): '0bbcc3496b1c41c1980ade9dc3e31a16e00645f94d770a2259c9d427f3759600',
                                    ('FUNCTION', '_read'): 'c03218ab268449f8145c60de1e527995a5b0b5f468243e36e2e65aee8b669e02',
                                    ('FUNCTION', '_require'): '05d9b6b803c8c77ed52e10cfc8e13912849c0ba09b4d90a500154df5fc330df2',
                                    ('FUNCTION', '_validate'): '1878eebef7dc53f1672ed62485822974394f74b87d6aad51cacfa13ac2b1d831',
                                    ('FUNCTION', 'inspect_namespace'): 'c2ef5c4d72f3c3bb65816ecd15f8129500b50f771d8eda4963d5e0e0070041cb',
                                    ('IMPORT', 'rc6_iol_observation_paths'): '68c5eb7f5ce9f5ae840c0d87c3a40fa4987bcfd230925a4d13a46501bbb39f62'},
 'rc6_iol_observation_paths.py': {('ASSIGN', 'LEGACY_ENV'): 'd712d60923b26e41faa3d5db56ce120e9b085ebc32e7bf7437225fefe0f63961',
                                  ('ASSIGN', 'LEGACY_FILES'): '9c87ddfa9c435960060ec944b1677242bdf95592ce0e2090f296e7387d5e6d92',
                                  ('FUNCTION', 'checked_environment'): '28df921c4275d1d7d943b6400b4cdb9795f76ab45314952a8060774e7718fbf5',
                                  ('FUNCTION', 'configured_cache'): '1cffea69b563d661009e44753d3ac9b4af0eef03d766bbc62011ecbe3bca50e3',
                                  ('FUNCTION', 'writer_root'): '4224b92717037be75dde0b088907684739e82409fd9b683852a566e65c969f93'},
 'rc6_paper_retrospective.py': {('FUNCTION', '_economics_context'): 'a26fe73c4c4256a869167f9032e8d953afe1b1b3fb97c3775ed4a10e60f4d625',
                                ('IMPORT', 'rc6_runtime_default_contract'): '155784a482f16b185e074eb242438c8b3416f18416385f0690ebaa4a103260f6'},
 'rc6_runtime_default_contract.py': {('ASSIGN', 'HISTORICAL_ECONOMICS_MODE'): '7fe361f5fae16946307e244a6bae3f3b164078f093cdd04092425c862e1d5fa5',
                                     ('FUNCTION', 'recorded_economics_mode'): 'baf85920070a1d74a11b3e87bd9633bccecd27a506475d49cae82bda95a6955e'},
 'rc6_sqlite_index_contract.py': {('ASSIGN', 'RETIRED_INDEX_SPECS'): '3bfbf40399e9c0a10c18f83789820027798acf7ae5f5d4b64ce62f7ab14307c6',
                                  ('FUNCTION', '_retired_index_specs'): '5807e301e79402a68b3438324610fd3fd617eb70ff4358020cc96d1f99b2b633',
                                  ('FUNCTION', 'execute_exact_index_transition'): 'fe0bb39d740b1d069405acd711932936519bcb538603065a101115c1df06d14a',
                                  ('FUNCTION', 'initialize_fresh_indexes'): 'd9f2702070faff22ad5869004b6170bc0ec8db196f6a3e8fd8438fafcd8613f0',
                                  ('FUNCTION', 'inspect_index_transition'): '8de8b79c64b9bc8e49634157d6f1e174d1379ac7fac99427aa519980282e8dbb',
                                  ('FUNCTION', 'require_schema_owner_ready'): '45e4dad4e8665cc43987ef545035aff9aa15f8c8fbc4cd4532bffcff3c5dfd37'},
 'rc6_trader_dashboard/paper_evidence.py': {('FUNCTION', '_economics_terms'): '9c650b7198d872a707978fe0b131a7555f5e2117abba1ed2607a0b50f15bea03',
                                            ('IMPORT', 'rc6_runtime_default_contract'): '155784a482f16b185e074eb242438c8b3416f18416385f0690ebaa4a103260f6'},
 'rc6_trader_dashboard/paper_reason_labels.py': {('FUNCTION', 'display_reason_code'): 'bbbf35a2523755f70a11e549dfbc16499b5ec567e69da3f4def65daa0c6cc5e4'},
 'rc6_trader_dashboard/projection.py': {('CLASS_HEADER', 'Projection'): '1b29d6899e4165e0ccccef8d90e20f5fc1616c34c49a3a2d6d94b61c18dff8ae',
                                        ('METHOD', 'Projection.sources'): 'd9d13d4075f105ee7a577b942cd4f5e74127896eea31980778235124aa3e3f95'},
 'scripts/rc6_sqlite_index_deploy.py': {('IMPORT', 'rc6_sqlite_index_contract'): '4982798c8b88e91ab4bf28c97dc128ca31e807ef2d6b22595ffff3b5d5e88349',
                                         ('FUNCTION', 'perform'): '40966a41648d8f1b08d5d947e0c217b642277279bb3bc491ac9cf715dbd4b61f'},
 'scripts/porota_rootless_setup.py': {('FUNCTION', 'unit_inventory'): '6e22d2cbef0ae782a425fa68ecf2c25b59dc41a66ae38ee5071d639170a278c8',
                                      ('IMPORT', 'scripts.rc6_iol_rest_units'): '042a975d3966d11d0bfc9c6c6e575c47e9ced63e6dcaf83ac728d094f70ebef7'},
 'scripts/rc6_a420_primary_source_layout_ro.py': {('FUNCTION', '_decode_historical_family_export'): 'c46a3ecdc2fb702067cf7986eb11d3ad982ddeed90f0fbad4e39fd95b185a598',
                                                  ('FUNCTION', '_family_aggregate'): '8a5de0fe18dc9bf4c0f0b93efc54766cb41c1a0addb947b09c5ca3e2e1b10946'},
 'scripts/rc6_decision_replay.py': {('ASSIGN', 'BROKER'): 'a5285abe71fbc516daf10ee68ea073a39f432b625ba5a2a6de55ddfc603c74b5',
                                    ('FUNCTION', 'execute'): '6f5f48d0fb616a9c305299e71a111b132132190185042025acc2beb5d5f08a45',
                                    ('FUNCTION', 'replay_economics_mode'): '19d334c2e571b993044670605be239228cae63a37b8614c7cb030d5fca3618e7'},
 'scripts/rc6_iol_installed_inventory.py': {('FUNCTION', '_controlled_units'): '4895d7e34dbf5dc44d168f0d8861664a5c25f5ecd0d820f9068d132b5d0ab27b',
                                            ('IMPORT', 'scripts.rc6_iol_rest_units'): '042a975d3966d11d0bfc9c6c6e575c47e9ced63e6dcaf83ac728d094f70ebef7'},
 'scripts/rc6_iol_rest_units.py': {('ASSIGN', 'HISTORICAL_COLLECTOR'): '727b381f41c882f431f312f2bd0af6717090fc22f55e16df6a1013b68c009df7',
                                   ('ASSIGN', 'HISTORICAL_TIMER'): '5f8e0e600a53ea8c6ab00405251bcbd7a829d89c68fa1d5785a7c8e0a06da3b5',
                                   ('FUNCTION', '_archive'): '65a7f1303775e2eadc74547c2f841f21befa59a88623f921cf137fdddca5e1f8',
                                   ('FUNCTION', '_historical_bytes'): 'da2c77ae563460f7ed9620a84f1550bf93b8288fc64da65129f8400882e5fab4',
                                   ('FUNCTION', '_historical_service'): '5453ec19f9a51615730a4f696308cbee42db6bdfb4f895285012d5bf03149cd4',
                                   ('FUNCTION', '_historical_timer'): '7dc964d01bf84522608d2e1051c9cfe7e0314c682d251332f9fbd158050e8249',
                                   ('FUNCTION', '_old_fenced'): 'd87b890ee6d11a6e67239ec16664962757f7e64afc269c1f348f09a98c198a16',
                                   ('FUNCTION', '_old_paths'): 'e1b31d782b7b378becd73b911b57af0bf3e00371a24d7ce6bacfdef07de17697',
                                   ('FUNCTION', '_retire_old'): '0d3ea68a1113c1093d2ed3563bb219c3844174db1b276c05d1e96b3dbbb7716a'},
 'tests/test_hotfix_rc3_hf2.py': {('FUNCTION', 'test_report_only_health_cannot_hide_a_binding_violation'): '9ee0aed8eaf379b8fb62415e10274719c4c66951166d8d33a4c490611ac4a61a'},
 'tests/test_hotfix_rc3_hf4.py': {('FUNCTION', 'test_parametros_de_riesgo_rc6_siguen_congelados'): '1d64bdcfa1e95f3248b30cc28231b7313148b839398de592e86577fcbbd88388'},
 'tests/test_intraday_scalping_hf3.py': {('FUNCTION', 'test_configuracion_rc6_es_report_only_y_reduce_riesgo'): 'debae97ed4dc3ddc629b12da6d6b5bf9c047e03dbfe706343fe4869e60f7e814'},
 'tests/test_iol_market_observation_authority.py': {('FUNCTION', 'test_copied_old_payload_never_renews_old_market_facts'): '7d8f0ef20e2a3ab1a547c839b53c9c51cfa8a4bf8b985a19c3441de58c6d1043',
                                                    ('FUNCTION', 'test_legacy_and_new_environment_never_alias'): '79d93d2e1ca548bf46ad2cdf6af4d45a8a4985a309628e4b53ec3a40b0c6c3b4',
                                                    ('FUNCTION', 'test_retired_namespace_blocks_writer_without_touching_bytes'): '98efc5cace35c36da6eb20f26fd7b3ac18651ba5708d5ed728e2d53005ca95b0'},
 'tests/test_rc6_302_decision_replay.py': {('FUNCTION', 'test_offline_replay_negotiates_exact_revision_token_without_changing_sample_sha'): 'f42efbfec17bf731cf194a7ed757693c10033a21745a4a7d409f69f8f09cf609'},
 'tests/test_rc6_719_source_check_cadence.py': {('FUNCTION', 'test_historical_economic_health_cannot_attest_current_check'): '51cfc47ccb6fc2b1112037084488b40102616258d1501a30dc9e759f8f125771'},
 'tests/test_rc6_a420_primary_source_layout_ro.py': {('CLASS_HEADER', 'A420ReadOnlyLayoutTests'): '1a61077cfac8dc35de284380df42184dd424a42aae4aba02dd8507d1ee623999',
                                                     ('CLASS_HEADER', 'A551ExistingFamilyAggregateTests'): 'aa2d155a345098e6115f9c255e80d00d7fad88114f53cdf3e13724caa1627496',
                                                     ('METHOD', 'A420ReadOnlyLayoutTests.test_cli_requires_exact_no_path_arguments'): '20f13999cc8fc0fc3802d0e27c604b41db7dc0a9d989b356f007a3c41b58cc2f',
                                                     ('METHOD', 'A551ExistingFamilyAggregateTests.test_deployed_product_baseline_v1_is_not_misread_as_extended_candidate'): '657e5cb957b36c62187433342dff920198d425d426bfa83a2605cb790ee3a4f3'},
 'tests/test_rc6_ai_binding_retirement.py': {('FUNCTION', 'test_old_optional_ai_mode_cannot_be_enabled'): '40742f6dcf3c1b581a0007b3fca2aa7a897747df4ad9d749d1256ceb45dfbcd9',
                                             ('FUNCTION', 'test_optional_duplicate_is_absent_and_binding_receipt_is_canonical'): '1a5b949164d42791c9dfe62c7032d47487ef5683ead2e1c7ff53be06cd7e1469'},
 'tests/test_rc6_dashboard_december_audit.py': {('FUNCTION', 'test_native_fi_hold_and_exact_historical_label_share_read_only_projection'): '28bc21469458ca97f48b6aa5f2b6f90a0a3df77a083d8db1f05f3cd0db3ecd7e',
                                                ('FUNCTION', 'test_provider_flow_guard_and_option_sample'): '64b6ae18b7c21558a8499c64856ca23f0302a8e0b28e6c53136e9e7d87713c9d',
                                                ('FUNCTION', 'test_release_mismatch_keeps_history_separate_and_rejects_digest_tampering'): '0770321b8941a4378430d02d2638fa5148da93ca99e80bcdb482a96f649a52bf'},
 'tests/test_rc6_final_family_source_policy.py': {('FUNCTION', 'test_full_evidence_public_capture_is_not_freshness_or_paper_authority'): 'b19da2d3ff6a44ffde6126bc21a6a9f800976a4f3f8defc6c119387b13f8394b'},
 'tests/test_rc6_fixed_income_paper_strategy.py': {('FUNCTION', 'test_retired_hypothesis_status_is_not_a_native_risk_result'): '1519efb92b77926000af1d629df07d4fcdaedfbb4668877c2b1332e85ad5da35',
                                                   ('FUNCTION', 'test_shared_scenario_type_has_single_identity_without_importing_the_evaluator'): '646afd439dd67d0e2ab825082a6b6d115e118439ed2e45490604102c12f1f55b'},
 'tests/test_rc6_fixed_income_runtime.py': {('FUNCTION', 'test_reviewed_pin_and_native_model_route_do_not_import_shadow_evaluator'): '5c55f5b559184a5281ef7398e64db0b0d4abe39e83250c60194958f975d00eaa'},
 'tests/test_rc6_graph_retirement.py': {('FUNCTION', 'test_retired_graph_has_no_entrypoint_or_environment_authority'): '160e4b05f34b9256066ecaa0840702c238a74537b152b83bea48e83a0e560754',
                                        ('FUNCTION', 'test_weekly_report_ignores_retired_sqlite_table_without_mutating_it'): '515c5b15b270813e3063841cb708b52e9f05049d97cc6ad9be967bf6c47217f4'},
 'tests/test_rc6_iol_observation_custody.py': {('FUNCTION', 'inventory'): '5e3a695faa9262de68e46aec2e3b0c5f13215603caecb6b6a90a2c74c857eaaa',
                                               ('FUNCTION', 'payload'): 'fed3aa230a08aba460765d2a1437c64ae43271ded3f469de2d5c991102385eb7',
                                               ('FUNCTION', 'put'): 'a1ad923d50f33b877d21d9deeb7a66351836ab909496e2a4a8224fc48dce814e',
                                               ('FUNCTION', 'test_installed_root_cache_conflicts_block_even_if_files_absent'): 'fb08da12de9afc650c2cb8445c942ab8401fe4d5c40cb8be7c9eacc0cc73880e',
                                               ('IMPORT', 'rc6_iol_observation_custody'): 'ab665cde36c02448e960e9763f2c5ba361afc9270b4e02c36cea47f7f884c390',
                                               ('IMPORT', 'rc6_iol_observation_paths'): '78eea2ec0166f1e5cf5004afe0a2d76034b0f3dcb73d9ae8329d861bf9066b17'},
 'tests/test_rc6_iol_observation_unit_transition.py': {('ASSIGN', 'OLD_SERVICE'): 'a51309d086f7b43adf5825927ea2f531772fd54e53aaf95a42dc2e3634e16aef',
                                                       ('ASSIGN', 'OLD_TIMER'): 'dbf0560a259d83fc8cec780d56d1b736b7f7cb9b2bcc88707628f3456dbad585',
                                                       ('FUNCTION', 'model'): 'fc9094437b40d33766e7c69c4b3197134f6039419be4cc809b347ad74eec7ceb',
                                                       ('FUNCTION', 'test_config_drift_before_stop_is_blocked'): '273ea1db17f959bae79379d2f9068ae9bce96a6441418bf083434c1303d86f45',
                                                       ('FUNCTION', 'test_one_way_drain_mask_and_enable_only_after_fence'): '46ac3a66e0ec6b2838b9c19aed346c2cf972f25dd4ede5aed04dfdf19e10e3af',
                                                       ('FUNCTION', 'test_timeout_preserves_exact_archive_and_retry_without_duplicate'): '66af1a7291ee9bbd11b417b5f94758b280a304f748d0ee0e7ee307ea6c774b4e',
                                                       ('FUNCTION', 'test_tracked_factual_units_match_installer_bytes'): '1a5e057b62878eabe0c1e76a3ac93f3b1767c01cbfa00c6f3df91d332424c625'},
 'tests/test_rc6_native_fixed_income_paper_model.py': {('FUNCTION', 'test_native_fi_contract_import_runs_with_no_shadow_package'): '005d23d02e1db8d29581c429bc112adcfcd780cd1b9b9b1b6484bf43e4ad11bc'},
 'tests/test_rc6_paper_selector_retirement.py': {('FUNCTION', '_project'): 'a4e96761bae2a484a77d3612c9e5b581befd41809729d43588cdfc67ed2d4d06',
                                                 ('FUNCTION', '_historical_golden_projection'): 'd068bf0038f22e5fa1f6694939afe4f47e808405683c4be95bb8ab3e7ca91107',
                                                 ('FUNCTION', 'test_factual_evidence_does_not_load_audit_cache_and_retains_cf_capture'): '7a376bb1c1b6d46843932354e5ba110778f07b387c81e3c8cb4d2cc88d16f7e3',
                                                 ('FUNCTION', 'test_real_native_selector_golden_without_retired_runtime'): '41b737955114fc692401e16c632f1c915dc9a77b7885d18dc5359af59e31b222',
                                                 ('FUNCTION', 'test_selector_safe_dataset_and_legacy_source_alias_blocked'): '47c96b312ef94cd3835288aec9679ab4ded5a0a69b9f492678901908d54d2b89'},
 'tests/test_rc6_runtime_safety.py': {('FUNCTION', 'test_retired_economic_setting_is_rejected_not_live_alias'): '16b59fc3b5931f273c5d81c7995a89e9a3852a012d62434f330c22784b973a05'},
 'tests/test_rc6_sqlite_index_transition.py': {('ASSIGN', 'LEGACY_INDEX_FIXTURES'): 'a2837014d3ee5bb6c2096d7cb0e89853c712e20dab726cc248679da875d51a54',
                                               ('FUNCTION', '_migrate'): 'b290d8b79d8c3f2fa0d85488c8df87413a8a5613fab9ca37765353968cd75bc9',
                                               ('FUNCTION', '_rows'): 'c92142bfa4ae8a88228b9a1d1753cfdc85b264bbd4492fb58fe82114bc904357',
                                               ('FUNCTION', 'installed'): 'f77b6925e30d6c710c760d4aff8b0ed44b3a7866dfa5cbae9956833d15a01083',
                                               ('FUNCTION', 'test_both_exact_only_removes_old_duplicate'): 'bdcfa628bba6994773550f98100b814f9bbcff8f650e0af28b3c4b3c8ffb29cf',
                                               ('FUNCTION', 'test_installed_old_schema_is_read_only_blocked_without_authority'): '5899b1267f9ce98c61d5915e9853e694595972cfc7d28c1b8d45f439577af3c3',
                                               ('FUNCTION', 'test_late_query_plan_error_aborts_atomic_schema_change'): 'c5e88008ab33b1f553c349d688a4582caf9249f2399d3cc912515bddaf85579c',
                                               ('FUNCTION', 'test_mismatched_old_definition_never_dropped'): 'eacbb1e0bb1a1ac331a57fe20066cf245ca18f400045e13aa7522141be013978',
                                               ('FUNCTION', 'test_populated_missing_index_requires_explicit_transition'): '7e771ef3b725a9adfa97a03d64aa029d5cfe5638bfbf424f287f6375d3deb1f3',
                                               ('FUNCTION', 'test_schema_change_between_review_and_write_is_blocked'): 'a9bfa064b6cc6e2fcd35e25bfefe8bcfdf30a8766850a47f2e40dcf594f3bd82',
                                               ('FUNCTION', 'test_wrong_native_definition_cannot_destroy_correct_old_index'): '25343bf3569470afcf76241377f80de678120828a8fbe36969d762b1349df5d0',
                                               ('IMPORT', 'rc6_sqlite_index_contract'): 'c846478ccaca446dfc1f4a8121afb59737248a34c82fd648589cf09ee54fcfb5'},
 'tests/test_rc6_universe_contract_receipts.py': {('FUNCTION', 'test_dated_reason_projection_preserves_all_pinned_negative_receipts'): '515938cef852c2545cffa82626eb354f8453c6a273af91da10487de6816e49a0'},
 'tests/test_retrospective_economic_mode_context.py': {('CLASS_HEADER', 'ContextTests'): '396e4d289a7642084e44c10d806e4808bda025cc97430c47c7ab449359f5fdf4',
                                                       ('FUNCTION', 'test_current_report_only_and_historical_tokens_are_not_merged_as_receipts'): '4283d5bd180bac3db8054b6dd8e1b1b61d7fdd62c502c137b58db31664c7ccd4',
                                                       ('FUNCTION', 'test_gate_payload_decoded_once_even_when_economics_conflict_checks_all_rows'): '927dda945285ce9dd76479ecb348ee8857cdc3e58113d782bbbc5e9bdd6d123b',
                                                       ('METHOD', 'ContextTests.test_atomic_mode_requires_real_receipt_integrity_and_identity'): '16ecfcf495d9fc3a9a9586bfd138e0e5191d128345a77dad620c9f190bbef351',
                                                       ('METHOD', 'ContextTests.test_gate_only_evidence_explicit'): '1ca8d35c0b28216a018ad195aac7a31c813a0e08ed0d593d6889efd5660f0ff2',
                                                       ('METHOD', 'ContextTests.test_mismatched_modes_or_outcome_conflict'): '28cf6dca82bf39863cb812eaae3f8cf87214c01a8c999ab12724a9e6b26b4fcd',
                                                       ('METHOD', 'ContextTests.test_original_mode_only_when_single_gate'): 'bda05634d5dfec89e5cb544a87e7f6eed26ff657cc328441a896871d1c94cf71',
                                                       ('METHOD', 'ContextTests.test_same_boolean_two_modes_different_effect_without_rewriting_raw_result'): '698a55a27dede7f27d78ae971773321de948eb59d08e7901bce2787c660622af',
                                                       ('METHOD', 'ContextTests.test_ui_raw_same_visible_mode_distinct_and_binding_badge'): '0b1151ba2c7eac63a0df433bb855f61d45f0b4543cbdd22012393ec152644f1e'},
'rc6_trader_dashboard/routes.py': {('FUNCTION', '_reject_retired_family_view'): '0454c8de110b4063533b4a000b4447ab5278bf1cad6f64ae5ef2b239011e2048'},
 'scripts/rc6_dashboard_playwright_postdeploy.py': {('ASSIGN', 'RETIRED_PRESENTATION'): 'add151db7d47ca61fa517c672510126eeeafdbb87d0f4a9d1eaec0f80bc225f8',
                                                    ('FUNCTION', '_assert_retired_campaign_link_absent'): 'b6ba9d4d99d73cb3d6d4300a59cb6d487eb52e4ecfad4954e8f49684b453d331',
                                                    ('FUNCTION', 'audit_paper_only_navigation'): '3724b1cb3f4066498e002acaf261fb3b1a1e753ef9cf3686e7eb34f478c49a0f'},
 'tests/test_rc6_decision_evidence_view.py': {('FUNCTION', 'test_old_profile_payload_is_rejected_not_reconstructed'): '0ea6b2db252281ea9b12721534682ca11b80212837dc911d5ec312fa32231332'},
 'tests/test_rc6_paper_only_dashboard.py': {('FUNCTION', 'db'): '959d36d7cb791ebf16eab1f6e0f350b02472ceb3f826e8a5e4a7a36fe5fbd3a1',
                                            ('FUNCTION', 'test_active_terminal_has_no_import_edge_to_retired_renderers_or_producers'): 'c00e35d0197052cb55df15c742515630b1fe64cdbac72f21ca91ba99bf71d09d',
                                            ('FUNCTION', 'test_all_active_pages_do_not_consume_old_artifacts'): 'b564f7691b63ca2913c4f660cc6b18eaf1bd0c2f1548bc810c6a20bd294f29bf',
                                            ('FUNCTION', 'test_campaign_routes_are_not_registered_or_rendered_and_paper_safety_remains'): '06d5c17d702f7b7039285c3257fe385ab53eb6425844f54ef25b93c645707622',
                                            ('FUNCTION', 'test_retired_view_cannot_fall_back_to_a_legacy_renderer'): '96caef39e63382357272cfd2d68ba03e87fc6c0c06f4c049d593b802cfb778f0'},
'scripts/rc6_operator_dashboard_readonly.py': {('ASSIGN', '_RETIRED_OPERATOR_ENV'): '67d81fe22090a250c590418795ce25383e06915afbebf2775fa5321ecbb0ecd3',
                                                ('FUNCTION', '_require_native_topology'): '9a4af853701c85101e1d4dd86ea7175d1e0cc661759d1f55925553e7b261be0c'},
 'tests/test_rc6_operator_dashboard_readonly.py': {('CLASS_HEADER', 'ProductRootlessContextTests'): 'c7363cfea9c303c9a7efdc539e088613cf3a8951d496d2dbc123e17d09493c02',
                                                  ('METHOD', 'ProductRootlessContextTests.test_retired_role_command_or_environment_never_validates_current_receipt'): '41048b3545b2f9910fef6ddbfacae94dec5fb78d88a8a916f216b6f29e999267',
                                                   ('METHOD', 'ProductRootlessContextTests.test_retired_topology_is_never_current_dashboard_authority'): 'e036571e3fff87d22b494bc71503f5164fabe5cf88d2cade7141c14173b3590c'}}
# The existing path fence and adversarial historical-event regression are
# the only remaining reviewed references in these exact function spans.
NEGATIVE_SCOPE_CUSTODY.update({
    'rc6_paper_selector_core.py': {("FUNCTION", 'bind_evidence'): '51a4d0eea657272f6e116bfbb3974257fdaf5221a6c569f8917019123c117deb'},
    'tests/test_rc6_paper_selector_source_isolation.py': {("FUNCTION", 'test_retired_provider_receipts_cannot_change_native_paper_report'): '7bca458a6b83292a14ebb57c62cf6f72c42a72f9bd8d9799507ae1f234de0aa9'},
})
# Exact migrated negative assertions; all function bytes match the prior tree.
NEGATIVE_SCOPE_CUSTODY.update({
    'tests/test_rc6_679_dashboard_factual_liveness.py': {
        ("FUNCTION", 'test_health_summary_does_not_attribute_shadow_liveness_to_paper'): '6bafd05d9cd4426248819288ffb2cfab4e3f91f37e2d73570d40546d6946cfb2',
    },
    'tests/test_rc6_exit_admission_factual_veto.py': {
        ("FUNCTION", 'test_shared_equity_signal_keeps_the_retired_source_excluded'): '3f77e8e92f8fac8b1b0abd5bc530fc464daf5a96f7968d62f29327bc695ea02e',
        ("FUNCTION", 'test_exit_veto_preserves_fact_without_scoring_a_counterfactual'): '39ca5ca408282a5708fb8c54c97065f44335c854897f9f2aac7a45211cc8db5c',
        ("FUNCTION", 'test_even_a_candidate_is_only_one_hold_and_has_no_trade_effect'): 'a15165179f560abc891608946812c17ff11dce85aec60ced0f6e84874d2a7b4c',
        ("FUNCTION", 'test_mismatched_native_receipt_and_established_quote_veto'): '68761d40b576ef0d4c274790e14aa86cfc64aa52af5b781514fea658960d25b6',
        ("FUNCTION", 'test_observer_error_is_inert_and_redacted'): 'e34fc5253eac558b27bc178f26f86b8a1c1afcf67867a55fbbde228941a6b28c',
    },
    'tests/test_rc6_exit_historical_dashboard_marker.py': {
        ("FUNCTION", 'test_unavailable_counterfactual_is_not_counted_as_buy_or_negative_signal'): '147c4d2dd8b1602e2a4c0b4143c89952e6b9a799743641b149fd93771be6e71c',
    },
    'tests/test_rc6_retired_macro_risk_boundary.py': {
        ("FUNCTION", 'test_bcra_macro_shadow_module_is_absent'): 'a2f723afb8fe2c200551711bbf74f175b31bde1adff9cc165e0134a977d90e16',
        ("FUNCTION", 'test_trading_dashboard_does_not_expose_retired_bcra_shadow_as_active_surface'): '7ba92812d112b72616e5bafd2d71c7d8e73ae6d7337e0b21cf8103977639615e',
    },
})
# Exact newly reviewed refusal fixture only; never grants operational read/write.
NEGATIVE_SCOPE_CUSTODY.update({
    "tests/test_rc6_fci_release_failure_diagnostic.py": {
        ("CLASS_HEADER", "FundFailureTests"): "7211d33b314621f8c41ba976ba770054ba5d96eef32198ede240fb4dbd3924eb",
        ("METHOD", "FundFailureTests.test_actual_writer_root_refuses_existing_legacy_file_no_read_delete_or_provider"): "4bec9479a50c2879f82b07a7b5899eaef28e179e8a9a2e86fe2f91ff58232e56",
    },
})
# These otherwise neutral identifiers carry retired identities. Fence their
# references as well, so an alias cannot be reused for new operational code.
NEGATIVE_IDENTITY = re.compile(r"\b(?:LEGACY_ENV|LEGACY_FILES|HISTORICAL_COLLECTOR|HISTORICAL_TIMER|_DATED_REASON_CODES|HISTORICAL_PAYLOAD_MODE|rc6_iol_observation_custody|HISTORICAL_ECONOMICS_MODE|_decode_historical_family_export|RETIRED_INDEX_SPECS|LEGACY_INDEX_FIXTURES|_retired_index_specs|execute_exact_index_transition)\b")
EXACT_HISTORICAL = {
    "tests/fixtures/archive/rc6_a138_host_control_plane_reconciliation_v2.json",
    'reference_data/financial/debt_market_20261205.json',
    'reference_data/financial/debt_schedule_coverage_20261205.json',
    'reference_data/financial/debt_schedule_coverage_20261212.json',
    'reference_data/financial/debt_schedule_coverage_20261213.json',
    'reference_data/financial/debt_schedule_adaptive_20261212.json',
    'reference_data/financial/debt_schedule_lecap_20261215.json',
    'reference_data/financial/fci_cafci_terms_20261204.json',
    "POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md",
    "docs/RC6_20261119_GATEWAY_RELEASE_BLOCKERS_HANDOFF.md",
    "docs/RC6_HANDOFF_2026-11-19.md",
    "docs/ops/RC6_MAIN_BRIDGE_SOURCE_ONLY_PROPOSAL_20261226.md",
    "docs/evidence/ws_motor_11_before_after.json",
    "docs/evidence/ws_motor_12_before_after.json",
    "docs/releases/RC6_ISSUE600_EVIDENCE_20261016.json",
    "docs/releases/RC6_UNIFIED_INPUTS_2026-10-02.json",
}
# Binary files are allowed only as exact, explicitly reviewed historical evidence.
# A filename extension cannot exclude UTF-8 configuration or executable source.
EXACT_BINARY_HISTORICAL = {
    "docs/auditoria-rc6/BACKTEST_PAPER_2026-11-24.pdf",
    "docs/auditoria-rc6/BACKTEST_PAPER_2026-11-25.pdf",
    "docs/auditoria-rc6/CENSO_PAPER_2026-11-25.jsonl.gz",
    "docs/audits/Porota-RC6-metricas-R352-v3-20261114.zip",
}
VISUAL = re.compile(r"\b(?:box|text|drop)-shadow\b", re.IGNORECASE)
# The campaign had several producers without the legacy component token.  Its
# complete former entry-point names (not generic "validation") and milestone
# ranges are independently forbidden, including underscore/module spellings.
DENIED = re.compile(r"shadow", re.IGNORECASE)
RETIRED_CAMPAIGN = re.compile(
    r"(?:em_validation_campaign_rc6|en_validation_project_dashboard_rc6|"
    r"rc6_validation_(?:dynamic|operational_daily|projection|publish|review|runtime|truth)|"
    r"views_validation|rc6_m0_m11_audit|rc6_postclose_recovery|"
    r"(?<![a-z0-9_])(?:rc6_rootless_cold_recovery|rc6_cold2_successor)(?![a-z0-9_])|"
    r"(?<![a-z0-9])m0(?:\s*[-–—_/]+\s*|\s+(?:a|to|through)\s+)m11(?![a-z0-9])|"
    r"validation[-_]m(?:[0-9]|1[01])(?=$|[-_\W]))", re.IGNORECASE)


def denied(value):
    return DENIED.search(value) or RETIRED_CAMPAIGN.search(value)


def tracked_paths(root: Path):
    raw = subprocess.check_output(["git","-C",str(root),"ls-files","-z"])
    return [v.decode("utf-8") for v in raw.split(b"\0") if v]


def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("RETIREMENT_CUSTODY_DUPLICATE_KEY")
        result[key]=value
    return result


def validate_custody(custody):
    if not isinstance(custody,dict):
        raise ValueError("RETIREMENT_CUSTODY_SCHEMA")
    for rel,digest in custody.items():
        if (not isinstance(rel,str) or not (
                rel in EXACT_BINARY_HISTORICAL or
                ((rel in EXACT_HISTORICAL or rel.startswith(("docs/audit/","docs/history/","docs/auditoria-rc6/")))
                 and PurePosixPath(rel).suffix in {".md",".json",".txt"}))
            or PurePosixPath(rel).as_posix()!=rel
            or any(x==".." for x in PurePosixPath(rel).parts)
            or not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest)):
            raise ValueError("RETIREMENT_CUSTODY_ENTRY_INVALID")
    return custody


def load_custody(root: Path):
    file=root/CUSTODY
    if not file.exists():
        return {}
    payload=json.loads(file.read_text(encoding="utf-8"),object_pairs_hook=unique_object)
    if not isinstance(payload,dict) or payload.get("schema")!="rc6.retired-component-custody.v1":
        raise ValueError("RETIREMENT_CUSTODY_SCHEMA")
    return validate_custody(payload.get("entries"))


def exact_lines(lines, expected):
    result=set()
    for value in expected:
        matches={i for i,line in enumerate(lines,1) if line.strip() in {value,value+","}}
        if len(matches)!=1:
            return set(),False
        result.update(matches)
    return result,True


def host_mask_custody(root: Path, lines):
    """Only an exact negative mask list, with no source systemd unit."""
    try:
        payload=json.loads("\n".join(lines),object_pairs_hook=unique_object)
        if (payload.get("schema_version")!=2 or
            payload.get("retired_observation_unit_masks")!=list(RETIRED_OBSERVATION_UNITS)):
            return set(),False
        for unit in RETIRED_OBSERVATION_UNITS:
            source=root/"systemd"/unit
            if source.exists() or source.is_symlink():
                return set(),False
        return exact_lines(lines,[json.dumps(unit) for unit in RETIRED_OBSERVATION_UNITS])
    except (ValueError,TypeError,AttributeError):
        return set(),False


def byma_review_custody(lines):
    """Preserve the exact wording of the dated review, not an operational mode."""
    try:
        payload=json.loads("\n".join(lines),object_pairs_hook=unique_object)
        if (payload.get("schema")!="porota-byma-authority-review-v1" or
            payload.get("reviewed_at_utc")!="2026-12-10T15:24:24Z" or
            payload.get("reviewed_for")!=BYMA_REVIEWED_FOR or
            payload.get("decision_effect")!="OBSERVE_ONLY" or payload.get("real_money_authorized") is not False):
            return set(),False
        return exact_lines(lines,[json.dumps("reviewed_for")+": "+json.dumps(BYMA_REVIEWED_FOR)])
    except (ValueError,TypeError,AttributeError):
        return set(),False


def workflow_custody(root: Path, lines):
    """Recognize exact historical path/URL fields, not arbitrary policy strings."""
    try:
        payload=json.loads("\n".join(lines),object_pairs_hook=unique_object)
        if payload.get("schema")!="porota.retired-workflows.v1":
            return set(),False
        rows=payload["retired"]
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            return set(),False
        indexed={}
        for row in rows:
            path=row["path"]
            if not isinstance(path,str) or path in indexed:
                return set(),False
            indexed[path]=row
        permitted=set()
        for path,pin in WORKFLOW_ROW_CUSTODY.items():
            row=indexed[path]
            digest=hashlib.sha256(json.dumps(row,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
            retired_path=root/path
            if digest!=pin or retired_path.exists() or retired_path.is_symlink():
                return set(),False
            fields,valid=exact_lines(lines,[json.dumps(key)+": "+json.dumps(row[key]) for key in ("path","source_url")])
            if not valid:
                return set(),False
            permitted.update(fields)
        return permitted,True
    except (ValueError,KeyError,TypeError,AttributeError):
        return set(),False


def scope_identity(node):
    if isinstance(node,ast.FunctionDef):
        return "FUNCTION",node.name
    if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
        return "ASSIGN",node.targets[0].id
    if isinstance(node,ast.ImportFrom):
        return "IMPORT",node.module
    return None


def binding_names(node):
    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
        return {node.name}
    if isinstance(node,(ast.Assign,ast.AnnAssign,ast.AugAssign)):
        targets=node.targets if isinstance(node,ast.Assign) else [node.target]
        return {part.id for target in targets for part in ast.walk(target) if isinstance(part,ast.Name) and isinstance(part.ctx,ast.Store)}
    if isinstance(node,(ast.Import,ast.ImportFrom)):
        return {alias.asname or alias.name.split(".")[0] for alias in node.names}
    return set()


def negative_scope_custody(rel,source):
    expected=NEGATIVE_SCOPE_CUSTODY.get(rel,{})
    if not expected:
        return set(),True
    try:
        nodes=ast.parse(source).body
    except SyntaxError:
        return set(),False
    lines=source.splitlines(keepends=True)
    seen=set()
    reviewed=set()
    expected_bindings={name for kind,name in expected if kind not in {"IMPORT","METHOD"}}

    def start_line(node):
        return min([node.lineno,*[part.lineno for part in getattr(node,"decorator_list",[])]])

    def check_span(key,node,end=None):
        if key in seen:
            return False
        seen.add(key)
        start=start_line(node)
        end=node.end_lineno if end is None else end
        actual=hashlib.sha256("".join(lines[start-1:end]).encode()).hexdigest()
        if actual!=expected[key]:
            return False
        reviewed.update(range(start,end+1))
        return True

    for node in nodes:
        if isinstance(node,ast.ClassDef) and ("CLASS_HEADER",node.name) in expected:
            if not check_span(("CLASS_HEADER",node.name),node,start_line(node.body[0])-1):
                return set(),False
            names={name.split(".",1)[1] for kind,name in expected
                   if kind=="METHOD" and name.startswith(node.name+".")}
            for member in node.body:
                if isinstance(member,ast.FunctionDef) and member.name in names:
                    if not check_span(("METHOD",node.name+"."+member.name),member):
                        return set(),False
                elif binding_names(member)&names:
                    return set(),False
            continue
        key=scope_identity(node)
        if key not in expected:
            if binding_names(node)&expected_bindings:
                return set(),False
            continue
        if not check_span(key,node):
            return set(),False
    return (reviewed,True) if seen==set(expected) else (set(),False)


def scan(root: Path, paths, custody=None, *, complete=False):
    custody=validate_custody({} if custody is None else custody)
    hits=[]
    paths=set(paths)
    seen=set()
    for rel in sorted(set(paths)):
        if rel in {CONTROL_PATH,CONTROL_TEST,CUSTODY}:
            continue
        if rel in custody:
            path=root/rel
            seen.add(rel)
            if not path.is_file() or any((root/parent).is_symlink() for parent in (PurePosixPath(rel),*PurePosixPath(rel).parents)) or hashlib.sha256(path.read_bytes()).hexdigest()!=custody[rel]:
                hits.append({"path":rel,"line":0,"reason":"HISTORICAL_CUSTODY_CHANGED"})
            continue
        path=root/rel
        if denied(rel):
            hits.append({"path":rel,"line":0,"reason":"RETIRED_PATH"})
        if rel in NEGATIVE_SCOPE_CUSTODY and (not path.is_file() or path.is_symlink()):
            hits.append({"path":rel,"line":0,"reason":"RETIRED_NEGATIVE_SCOPE_MISSING"})
            continue
        if any((root / parent).is_symlink()
               for parent in (PurePosixPath(rel), *PurePosixPath(rel).parents)):
            hits.append({"path":rel,"line":0,"reason":"SOURCE_ALIAS"})
            continue
        if not path.is_file():
            hits.append({"path":rel,"line":0,"reason":"TRACKED_SOURCE_MISSING"})
            continue
        try:
            source=path.read_bytes().decode("utf-8")
            if "\x00" in source:
                raise UnicodeError("NUL in textual source")
        except (OSError, UnicodeError):
            hits.append({"path":rel,"line":0,"reason":"SOURCE_ENCODING_INVALID"})
            continue
        lines=source.splitlines()
        permitted=set()
        if rel==WORKFLOW_LEDGER:
            permitted,valid=workflow_custody(root,lines)
            if not valid:
                hits.append({"path":rel,"line":0,"reason":"RETIRED_WORKFLOW_CUSTODY_CHANGED"})
        elif rel==HOST_POLICY:
            permitted,valid=host_mask_custody(root,lines)
            if not valid:
                hits.append({"path":rel,"line":0,"reason":"RETIRED_HOST_MASK_CUSTODY_CHANGED"})
        elif rel==BYMA_REVIEW and any(denied(line) for line in lines):
            permitted,valid=byma_review_custody(lines)
            if not valid:
                hits.append({"path":rel,"line":0,"reason":"HISTORICAL_BYMA_REVIEW_CUSTODY_CHANGED"})
        reviewed,valid=negative_scope_custody(rel,source)
        if not valid:
            hits.append({"path":rel,"line":0,"reason":"RETIRED_NEGATIVE_SCOPE_CHANGED"})
        for no,line in enumerate(lines,1):
            if no in reviewed:
                # Neutralize the reviewed lexical matches, not the file or
                # path. No mutable line-level allowlist is accepted.
                line=NEGATIVE_IDENTITY.sub("",RETIRED_CAMPAIGN.sub("",DENIED.sub("",line)))
            if path.suffix==".py" and NEGATIVE_IDENTITY.search(line):
                hits.append({"path":rel,"line":no,"reason":"RETIRED_NEGATIVE_IDENTITY_REFERENCE"})
            if no in permitted:
                continue
            # CSS decoration does not name a component.
            if denied(VISUAL.sub("",line)):
                hits.append({"path":rel,"line":no,"reason":"RETIRED_REFERENCE"})
    for rel in sorted(set(custody)-seen):
        hits.append({"path":rel,"line":0,"reason":"HISTORICAL_CUSTODY_MISSING"})
    if complete:
        for rel in sorted(set(NEGATIVE_SCOPE_CUSTODY)-paths):
            hits.append({"path":rel,"line":0,"reason":"RETIRED_NEGATIVE_SCOPE_MISSING"})
    return hits


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--detail",action="store_true")
    args=parser.parse_args()
    root=args.root.resolve();hits=scan(root,tracked_paths(root),load_custody(root),complete=True)
    receipt={"schema":"rc6.retired-component-guard.v1","status":"REVIEW_REQUIRED" if hits else "PASS",
             "references":len(hits),"files":len({h["path"] for h in hits}),"scope":"TRACKED_SOURCE_CONFIGURATION_TESTS_AND_DOCUMENTATION"}
    if args.detail:
        receipt["issues"]=hits
    print(json.dumps(receipt,sort_keys=True))
    return 1 if hits else 0

if __name__=="__main__":
    raise SystemExit(main())
