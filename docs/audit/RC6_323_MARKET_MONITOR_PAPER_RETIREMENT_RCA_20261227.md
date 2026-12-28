# RC6 #323 — Market monitor PAPER retirement contract reconciliation

**Owner lease:** #980 / 8131303036; scope source only. Exact frozen base
`338325dfb64ff21fa225355b517208357507192a` (tree
`97294a465ee93b35ca3a498f29cf56311753d0dd`). No host, PPI Watch,
provider network, credential, workflow, reference or production state was touched.

## ERROR → RCA

GitHub Actions [run 52175816032, job 161341530346](https://github.com/mbalbo2023/Porota-trading/actions/runs/52175816032/job/161341530346)
on PR #1456: historical control reported GREEN 2066; current control
reported 52 failures/subfailures, all 30 distinct methods in
`tests/test_rc6_market_watch_readonly.py::MonitorContracts`. The previous
source regression selected the exact mixed module, not merely its four
designated historical-workflow selectors.

1. The Shadow retirement commit `df02a89931169ec4bd9332f3886519354951f4c9`
   accidentally removed five adjacent constants from the **Porota read-only**
   gateway/intake diagnostic. These retained code paths accessed undefined
   names even without any Shadow code. Three active tests failed NameError.
2. The same commit intentionally removed retired archive/live Shadow
   diagnostics, active performance freshness/capacity and report projection.
   Twenty-seven old tests had still expected those outputs or used obsolete
   CLI actions; several also checked still-valid PAPER safety, IOL health,
   release identity and current read-only transport. Those assertions were
   not disposable. The performance reader remains a bounded historical
   decoder, and `80efa245862896854c6a73d57c6ed05ec75b518b` explicitly
   refuses archive-v2 as current status.
3. The old control card exercised only four workflow-specific test selectors
   in the immutable historical checkout. The 30 failing methods were distinct
   current selections, not covered by the historical workflow fixture replay.

## FIX → GUARD

Restore exactly the five prior definitions `_GATEWAY_CATALOG_REASONS`,
`_GATEWAY_CONSTRUCTION_REASONS`, `_GATEWAY_LOCAL_ROLES`,
`_GATEWAY_PROBE_SCHEMA`, `_PPI_OBSERVATION_ENDPOINTS` byte-for-byte from
the parent of the retirement commit. No PPI Watch service, provider action,
network call, transport, runtime role, host setting or release authority
has changed. The three original active diagnostic regression methods remain
byte-identical.

Twenty-four retired/mixed methods have named active successor tests, three
active mixed methods preserve their identities with revised PAPER assertions.
The source monitor continues to ignore retired archive artifacts: tests
intercept file opens/lstat/decoder/capacity reads and prove no old snapshot
fields or alerts, no PPI Watch access, broker requests or real-order routes.
Retired CLI names fail before host/DB/SSH/Docker operations. Adversarial old
raw, stale, malformed, oversized, gzip and linked payloads cannot replace
current health or expose private data. The retained historical performance
decoder still proves bounded metadata classification, redaction, type,
link, oversize and malformed JSON controls. Explicit current PAPER real
order counter, observer heartbeat, market freshness, IOL source/freshness,
release identity, after-hours transport and legacy PAPER fail-closed
conditions remain enforced. This does not revive any Shadow diagnostics or
make historical proof current operational evidence.

The original and revised modules each have 144 selectors; 24 replaced one
for one, 3 updated, 3 unchanged after repair. No global test exclusion,
skip, new retirement selector or reduced method count. The four exact
historic workflow methods continue their existing historical replay,
byte fingerprint unchanged; the previously reviewed mixed-source SHA pair
is re-pinned to this exact successor, not a general exception. The 27
superseded expectations are preserved in the frozen historical test file
and recorded individually below; this is historical custody, not a claim
that all 30 were replayed in the prior hosted historical job.

## Evidence and exact custody

Historical commit: [5116bd6a51f06c34d5d238bc8ab5fae019e026ee](https://github.com/mbalbo2023/Porota-trading/blob/5116bd6a51f06c34d5d238bc8ab5fae019e026ee/tests/test_rc6_market_watch_readonly.py); old test blob `62af9b3597fb3f1bc20443e75b70662c28116ec8`, old SHA256 `eed8a957eee5ebe836fa14100ef32d6e4ddfa62f5dd986d6b1018ab0e2b1c8fe`. Frozen candidate original test SHA256 `5252354ccb8d972b6fb0aa316d6e60ca8082541c0fc1c467c29de52f6907e16c` (blob `676a4650af5063a53b051bd0a6b09d3f25266608`). Exact revised test SHA256 `2ae6bb7f4ab13f83e0a7be2de628bbddd49f34f461c0153054d032a8f9d9906a`. All 30 predecessor selector fingerprints are byte-equal between frozen historical and candidate source.

| Old selector method | Active successor | Disposition | Historical AST SHA256 | Successor AST SHA256 |
|---|---|---|---|---|
| `test_explicit_fail_closed_is_p1_even_in_preopen` | `test_paper_preopen_session_disagreement_remains_p1_despite_retired_failure` | `PAPER_OR_DECODER_SUCCESSOR` | `c498b6acc83420dd781f59badcd0e119ffb889287c7368ec4dde350d5498fcdd` | `988aa09700f62e47cfc3f388b09a246a46446d08684a897064c5300d037305f7` |
| `test_fresh_manual_diagnostic_still_reaches_each_read_only_transport_after_close` | `test_fresh_manual_diagnostic_still_reaches_each_read_only_transport_after_close` | `MIGRATED_ACTIVE` | `bebfcbc6f1a325e2c3890a0cc77a58ebe593d45e3405dfbe58f6c580a7221e4a` | `c5d4d3ab46831e4aa6926f70f48556f756b4819ae3855c6e6e8ead8865bb4cae` |
| `test_gateway_probe_requires_product_tree_and_exports_only_local_evidence` | `test_gateway_probe_requires_product_tree_and_exports_only_local_evidence` | `UNCHANGED_ACTIVE_RESTORED_CONSTANTS` | `017d616a5a6480008428e286924630fead6c056acaa7ee5deba067b13e7c68af` | `017d616a5a6480008428e286924630fead6c056acaa7ee5deba067b13e7c68af` |
| `test_gateway_provider_transport_exports_only_passive_timing_and_valid_limit_numbers` | `test_gateway_provider_transport_exports_only_passive_timing_and_valid_limit_numbers` | `UNCHANGED_ACTIVE_RESTORED_CONSTANTS` | `2d0b50b5110afeb540fc620c2b579b1ee466443f1ea7a2742a87863b4cdcd175` | `2d0b50b5110afeb540fc620c2b579b1ee466443f1ea7a2742a87863b4cdcd175` |
| `test_healthy_with_no_trades_or_economic_edge` | `test_healthy_paper_does_not_require_retired_economic_publication` | `PAPER_OR_DECODER_SUCCESSOR` | `35e107d86b0eb569fc1ae4c03eca57c85b74bf4f664232567f4449ed8b69eae1` | `beb257b27fb1818f2b1fa65ac6b99a7d3c6a9f801255b282145e6d072c527f2c` |
| `test_host_diagnostic_uses_bounded_container_read_and_redacts_stderr` | `test_retired_shadow_host_transport_rejected_before_docker_or_ssh` | `PAPER_OR_DECODER_SUCCESSOR` | `0c6c4b53d1890aef0bade1f7e4e0dc947d616fcdbcfff769dd7418580e81ec41` | `1bff21bf5ba6b245202164d205bd656fc7778f834dae0f5d0c41f5cbafc6608d` |
| `test_iol_closed_session_keeps_archive_and_never_reads_the_live_pair` | `test_iol_closed_session_never_reads_cold_artifacts_or_requires_open_quotes` | `PAPER_OR_DECODER_SUCCESSOR` | `77e31c064fbfe19c160a173a47a0c401bb3fa4ad57a3d1a8b7f1c86809e22af3` | `10aeef02b5b3798c2625df5ea03f3cfdead4214c93729e70df239f4227bf7ffe` |
| `test_iol_requires_private_identity_and_fresh_source_bound_health` | `test_iol_requires_private_identity_and_fresh_source_bound_health` | `MIGRATED_ACTIVE` | `bb054b7156233226eed22d09a48f93c5d4761b4a7a27414b0c91914a1b9ed375` | `b4db351723ebeb8e84ec101c42fb85f829f5357070872a4cb361275a4e895b04` |
| `test_learning_failure_does_not_mask_selector_or_leak_any_payload` | `test_invalid_retired_learning_never_masks_current_iol_health_or_leaks_payload` | `PAPER_OR_DECODER_SUCCESSOR` | `5d3f0ab3a9acc31fc5755a982fb8125b3507355dfe8bd15c29e87a10c25c6dce` | `483e55bf520f6fd94f70cb7f8102c1bcab3f5873b49f131e8f488ca000429ae0` |
| `test_live_failure_cannot_be_hidden_by_a_fresh_archive_or_a_previous_lab` | `test_fresh_retired_archive_and_lab_cannot_hide_current_paper_heartbeat_failure` | `PAPER_OR_DECODER_SUCCESSOR` | `8971925d1e9462651439b95fe0d8c363a9c1e3db63611339a58e35c7ef20034b` | `276ed649333c08ab5b84ca6c6fbe8c13990c288e3751e65e11969681fb54f558` |
| `test_live_gzip_reader_rejects_bad_digest_links_and_inflated_size` | `test_corrupt_or_linked_cold_gzip_never_opened_by_current_monitor` | `PAPER_OR_DECODER_SUCCESSOR` | `5c259923fd61770a4786d8563134b7e9274db1fcb07925b23eba4657faae6bfd` | `06e59458b701fa6a2a762b48fb684ca5e38fadf4033919f63cfe3ae752255aa7` |
| `test_live_pair_reads_lab_first_and_uses_completed_file_clock` | `test_retired_live_readers_absent_and_iol_clock_independent_of_archive` | `PAPER_OR_DECODER_SUCCESSOR` | `2308e8aa3ab95bbc7d8bafd4903b6e87429a316402eef09fadf57b96da603c33` | `108fd3d14a20d3925f95aa3ffc46f650fc7906fa450e539acede96cf2b607be9` |
| `test_live_pair_replaces_only_closed_liveness_and_retains_independent_clocks` | `test_iol_paper_health_uses_current_source_not_retired_live_pair` | `PAPER_OR_DECODER_SUCCESSOR` | `415147749115b41f6820f66f6cb6d1f2464caafa2b4b1867f770b027de6e0025` | `eb21ef0a2bf4d2aa1c6816c885c9df2b70a9912ed254a69f47145500a04a5881` |
| `test_live_selection_requires_valid_digest_release_phase_clock_and_safety` | `test_invalid_retired_selection_cannot_grant_live_authority_or_hide_paper_safety` | `PAPER_OR_DECODER_SUCCESSOR` | `e482bc4e4e3370fff2a2e485d20168fe943df229b80d9c0eb9b074547aaccb34` | `eaf3fd29d527e2c30bfc67870d2a743c61b754385f45d944e8eba47dfc6403e9` |
| `test_manual_shadow_diagnostic_redacts_sqlite_failure_and_never_ticks` | `test_retired_shadow_diagnostic_does_not_load_runtime_or_tick` | `PAPER_OR_DECODER_SUCCESSOR` | `d2166f584a11a540585b3f3d30814409a42972f0f19680a28f9500cd77d5615d` | `44354f7b540a22c97ecf997958fd7bc0ffe27eabbfc963cb24bf3415e8589334` |
| `test_performance_report_at_observed_size_preserves_staleness_and_redaction` | `test_retired_performance_decoder_bounded_metadata_and_stale_data_not_active` | `PAPER_OR_DECODER_SUCCESSOR` | `4c3bd494d4a7ff8dcaf5c5ff4bcbb0e3165a17ed312486e369d122761dae6586` | `e58e82ca74160122774f663c2adb77fcda4201a3caf8eab6197cc46d2a2bece1` |
| `test_performance_report_fields_are_allowlisted_in_snapshot` | `test_retired_performance_payload_never_read_or_exported_by_paper_monitor` | `PAPER_OR_DECODER_SUCCESSOR` | `159d92c481f33335631492a1a8b45625c7a8f575ef002ef68e811746037d47ca` | `9fc58f5a6315fc40e563ca8f561898b80eb5bc836cffe9fdbe684c7aff8d6f66` |
| `test_performance_report_malformed_json_object_and_depth_fail_closed` | `test_retired_performance_decoder_malformed_depth_and_object_fail_closed` | `PAPER_OR_DECODER_SUCCESSOR` | `0417cd0583afe413b56bc3b20828ac59def536576ae5e27889b52b66559c68c3` | `f20f6f4d5a458900628695d790cefee3f245a9edf949c1a8bb5bb1b5cd288525` |
| `test_performance_report_missing_is_not_conflated_with_invalid` | `test_retired_performance_decoder_distinguishes_missing_and_invalid` | `PAPER_OR_DECODER_SUCCESSOR` | `7096cf2ca8187dc3a91fedd1cc81913e37c3a450098e09793b5e1dbd066f7647` | `fbc0ba6463d3d6949a9d7e2a490ff27906cbdc7daeb81e362d8234078a4c1825` |
| `test_performance_report_non_regular_symlink_or_fifo_not_read` | `test_retired_performance_decoder_refuses_symlink_or_fifo` | `PAPER_OR_DECODER_SUCCESSOR` | `0d3e72039abd12a2ec364d1fb4a488c3440693862af8c5c92f9595973889bba0` | `8aff4964ed3400ba8207a12eb78e8101aa81536dcedd8ba8757f7100f13b0fad` |
| `test_performance_report_oversize_is_metadata_only_and_does_not_open` | `test_retired_performance_decoder_oversize_is_metadata_only` | `PAPER_OR_DECODER_SUCCESSOR` | `37e2cd76d4fa82650fa1baddf03835e492610f1625f2f4767e19bb7f291a2397` | `ff4b54579aa1e7c0b2a9b383bfbc2a5a9ec88d7decea9fc64a1982da379f0b09` |
| `test_performance_report_rejects_non_json_nan_or_infinity_constants` | `test_retired_performance_decoder_rejects_nan_or_infinity` | `PAPER_OR_DECODER_SUCCESSOR` | `2e23e53ff3ab6a0ed94dbd57ffcb0d0a0c202cbdeb63823aae3018c97872b603` | `0874d01e76ecbe17fd6308da2c5433356c77a759ec909b1b1e6fe6593a3031a3` |
| `test_ppi_intake_distinguishes_guard_native_and_exit_in_current_session` | `test_ppi_intake_distinguishes_guard_native_and_exit_in_current_session` | `UNCHANGED_ACTIVE_RESTORED_CONSTANTS` | `fc4c6ddde580614e12aeffbe796a29e052e9976fedb179aa3120eb0ea4f18b16` | `fc4c6ddde580614e12aeffbe796a29e052e9976fedb179aa3120eb0ea4f18b16` |
| `test_shadow_hash_corruption_is_detected` | `test_corrupt_retired_archive_does_not_replace_verified_paper_state` | `PAPER_OR_DECODER_SUCCESSOR` | `927d8756156fff9e51309ce7f1d470491183f1ed4d4ff4e4209cf92b509c7521` | `d78843f7c270aab6cc078acc29b6e005df0dd7bd6ca2d69c22cd925df42192fb` |
| `test_shadow_payload_context_is_strictly_allowlisted` | `test_archived_oversize_payload_does_not_create_current_paper_finding` | `PAPER_OR_DECODER_SUCCESSOR` | `d7652b3278a5ae7b52379cf61e8c630c84dad4606ece067d40343c0ac00b2e46` | `7ac878f22124fc2a4ee0fe45471351ed271de88625c57a13d314de320d2830d5` |
| `test_shadow_probe_executes_only_validated_private_observer_cid` | `test_retired_shadow_host_probe_not_resolvable_or_executable` | `PAPER_OR_DECODER_SUCCESSOR` | `72ab7c5162ec5c47c026dc4b6f0f8e14cf481634fdbc9c54dffb80ffe05e85a6` | `fa1062477506a12fba4470e80eeb2876509dd43bd7e96207ad27d6a9cff4125e` |
| `test_shadow_sqlite_context_is_allowlisted` | `test_archived_sqlite_diagnostics_not_active_paper_evidence` | `PAPER_OR_DECODER_SUCCESSOR` | `a933be243992e86b68d15cc3ae00aa046d126327b5a2dab1ed080a4abb56181a` | `361bbafaaf5ecea3190844f38520064e27337a197583e39f51b28dfe57b3c70e` |
| `test_shadow_stale_when_market_open` | `test_stale_retired_archive_ignored_but_current_market_staleness_is_p1` | `PAPER_OR_DECODER_SUCCESSOR` | `07c178d6c205dc46efca63f2f9c963798f5ad617e4b14def079370fc52a7c940` | `80f4204007b41eb05d9836c0ae478794eb8543a588a66ad52bc97f7c32ecc8b3` |
| `test_shadow_value_error_keeps_only_reviewed_site` | `test_archived_error_sites_never_export_private_values_or_generate_alerts` | `PAPER_OR_DECODER_SUCCESSOR` | `498315ad074781b21d7a1d1bbfbe6a763efac6856c5d49d5dddf2300146dfc06` | `60976b10a0c37f3654ad2ba669da8e67a8548b72e9974a5207bce0958dd53838` |
| `test_two_distinct_physically_verified_releases_with_ahead_product_are_pending` | `test_two_distinct_physically_verified_releases_with_ahead_product_are_pending` | `MIGRATED_ACTIVE` | `1be6b628feee1201300eeb1ad1589ad135c010a0b73df1ce5b45754dbfe0777b` | `b7fd4224c887270e589465b6bdbe182a22b8892f627fa7043a3399e5e810f215` |

## TEST / local evidence

Focused current module: 140 selected pytest cases, 283 aggregate JUnit tests including successful unittest subtests; zero failures/errors/skips. The only four deselections are the pre-existing, exact historical selectors (historic CI already green; names and source fingerprints unchanged).
Raw JUnit SHA256 `0ddcfc6f008243348810e67b06ad9de1db5eb5cdc28ab777e38acf5203b4e5e1`. Exact revised mixed pair verified locally against real historical Git blob; old current pin is rejected. Source candidate plan and doc index require the integrator’s separate exact regeneration; no release/host/runtime assertion.
