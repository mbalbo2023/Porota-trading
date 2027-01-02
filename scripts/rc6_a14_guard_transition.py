"""Exact additive current source guard transition for existing CI role.
The current code identity still requires protected GitHub review, same-run
required CI and complete product/control result. No source pin is an approval,
host/release authority, or a newly invented identity.
"""
from pathlib import Path
import hashlib

MARKER="ops/policy/rc6-a14-historical-current-route-intent.json"
MODULE="scripts/rc6_a14_guard_transition.py"
SELECTOR_TEST="tests/test_rc6_ancestor_boundary_ci_selector_v3.py"
PIN_PAIRS={'scripts/rc6_managed_release.py': ('2c5c42bd8d2b1e49393f7a3629dbc119e777738ad9b9344abdbea479e90a0ec0', '0228449baad75bf5ed5bf68f197fead11561948a0af34353e0a2a28e4a0726fd'), '.github/workflows/ci.yml': ('832537daead07ffbbf8c8fd084ad86181474bd8738a24d6608625ba203d6eb18', '674a1859c96bf9ca31ecfb8c8f3f00c3ef3d675c453eceff1fee9d447888144d'), '.github/workflows/porota-rootless-host-production.yml': ('eb46c512742e721a772b5fa45c595cf75ae65effa9713252b8ec2b069df4d85d', '0dc5d767ec363c26e3c19ca4af7167f266fb57ef84a8f585fb47251499653325'), 'ops/policy/rc6-dual-suite-plan-v1.json': ('8a8d02d938ef5f7a386a59ea9cdf2748c4f2ef945e0f3fc515f1ea28a3deaa51', 'aa4aed42fa616623b114c6fd398e5572bcaf6b1f4d7cfe1971ef21dca872795c'), 'scripts/rc6_ancestor_boundary_catalog_custody_v3.py': ('48743282c2ee515970f57853840d7cfde7cfbe3aebf574b9712c24a68d4509e0', 'baa2eca0b1f7d664b9c7329517c7380aaeb604fdac57ec3ef41ecadd31b57d11'), 'scripts/rc6_ancestor_boundary_ci_selector_v3.py': ('f183385a007c78ec454194ee4fd17fe9be9e00b7f878ed155d9f622499b98835', '0c44df92985c69930aa203f675e40810dc8ef5baaaafeb4a58ef641b87d21486'), 'scripts/rc6_ancestor_boundary_ci_witness_receipt_v3.py': ('c25a69830df199d8318d3cc35f2d590a43ba1501286dd9f01eb6beec810a4f83', '8033a78f030468a95123cb551f7c2bba6d78a185235000adb9b0dc04b7fab34d'), 'scripts/rc6_ancestor_boundary_ci_workflow_contract_v3.py': ('0fc8875e8840ac7543348f22867366171c97896de34f3781d794811b310a83c7', '1b4ac4e339da0b95a9166a34be451906a6f0963dfedec54e2295bf4ccd1dea18'), 'scripts/rc6_ci_parallel_runner.py': ('fe415eb5838bb5283a520c2ec430cd9f244938f0d0fb0fb3d7fd88a78829c1d3', '07fe7cba6f2bd8ef8cbe9f30552ac51dbf6fdc7f64b311afced201d8cb2031b5'), 'scripts/rc6_ci_source_product.py': ('dcbb957f9e79a85b33c8d9b8b911274d5475714c68dabe6f613cac528df75071', 'eebc7e7057739f8c431141dbe8335975b98892043b362c3353f66de9164c618e'), 'scripts/rc6_main_ci_scope.py': ('f286baf65b426b6e59943e99888ee8a2990b7e75650f00c93b74abafbbb7197a', 'd5ca3a07eea07c1eeaaf15a1dada461aaa76b617409b1151ae9f3c267ec28aec'), 'tests/rc6_v3_current_product_fixture.py': ('02831e0d9a5a0a21d55a9a38074e70088af7a32d8b5906a0e9eca98bff9d74eb', '98676cccc9619b875a378bc77b88a3dc546dcc68ddeaade9fc16371a8bd47461'), 'tests/test_rc6_ancestor_boundary_catalog_custody_v3.py': ('0859e01780ea4fd70c8ca75659e72440e0ce720f0149e365b4cddad8d70b079a', 'cab2485490a430ef649661ac2ccc5a53d93eedca05f21e2a488a9d52b3e0119a'), 'tests/test_rc6_ancestor_boundary_ci_selector_v3.py': ('69f20a3408464745811ff33e6a75bdadf9c47565b8c29bbf75592d4dcaf0b55d', '84062a9677f66d3f9708c18d415b641ec1ba3a23815c497b2a4f1e46f1ca9987'), 'tests/test_rc6_current_v3_product_successor.py': ('3912d4e7b2351e6c8a92f51b5f6569fd292f904e4d6ae6c14fc95f053e445605', '8acb34cddf7d77198aef8612add69b8b2b05839595161ba0029617952685fd6d'), 'tests/test_rc6_main_transition_guard.py': ('89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', 'a74b48800747ffb4559113ba262435a75f7ab9931bffd014bec8063391c38c1f'), 'tests/test_rc6_retired_history_preclaim_readonly_v3_product_successor.py': ('def78bed29e9a9a8ca8fb3fbadc32f5ec05fdc06db1568e9cd7c4359f6223aac', 'a062bf7c98aa4871c1ec835d9c0af7c84f5ae4c718696d1c503304388da86861'), 'tests/test_rc6_workflow_authority_guard.py': ('953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', 'e1d4f07633c8667ef82d4d70eae90705b4c76403a1148bcc15212488a9c680ed'), 'tests/test_rc6_workflow_authority_v3_successor.py': ('e1531f0f8e151bfed41e66a3746fa25925846352022fa6a20621fe633f5bf61d', 'd52394f153d1c23213be840a0c18803f1b2716b0ec0536049f14260b73a5089f'), 'tests/test_rc6_r334_root_env_genesis.py': ('5bdb3a6b6435d2ab73f420eaa5f87a2a01697ee9fb8824022d70bcdae27f0f5c', '6171a5b900d1f42aae7742b847aa8c586df31e0352ff6f60d71313c0a0ad5e98'), 'tests/test_rc6_ci_shard_schedule_diagnostic.py': ('41e46e9dbbe269beb04c99bfbc0ad807947d7e2fbc9bb77e758575526c069329', '7ad2c65434269c506ce2f20002ca9cb50ece940d72ae1fb1c739b78c292b5338'), 'tests/test_rc6_main_ci_scope.py': ('14e1e26724117e6fc7281c77573d103cfc71f4429f7ce63b6f0157c3163d0453', '48a5818cc2006497a72b2a804cee3c58c6a00b6bac15988ccfb202443aeac379')}
NEW_PINS={'tests/test_rc6_managed_release.py': '5effc2ced59afede264e60c1dd2fecc6ce9821a3c791a5be18f269bd64949e6e', 'ops/policy/rc6-a14-historical-current-route-intent.json': 'c91bab406887509f2c902487f806c9e2197fc56be7deaafc59d995028e2161b7', 'ops/policy/rc6-a14-historical-parent-phase-projection.json': 'd509d489ee5948259da3c2e95a1dcb9878d0fb13ea545225248c3cb486c45e16', 'scripts/rc6_a14_canonical_route.py': '9949ff67229ac7519ed8f0f575910d6134e40e6cc742824351907f0dcda73792', 'scripts/rc6_a14_ci_workflow_transition.py': '284b57f8189a088df20ce1ce8994303487fcdaeb9a6f5775f0441ee252f601c6', 'scripts/rc6_a14_phase_capture_plugin.py': '2ac11af9c30b1fc269d9fe874193647e64fff02bdad1f2bfa178fc1680ffbbf2', 'scripts/rc6_a14_prior_acquisition.py': '5ff19fb4275aa0b8f4bac11ec251402b4e4a584af41b275a3cba891b505e10d4', 'scripts/rc6_a14_prior_archive.py': '25f4351b3003accc9069038dada64620e533d983e764e0a932be94ccfd2d1274', 'scripts/rc6_managed_host_inspect.py': '26591a9fd1b86c8120223849f70b4c7235ba7778259968477fc27ce3a91f8ead', 'scripts/rc6_managed_inspect_authority.py': '3a8d4d64b7c99128076f5817d8a0dc98bb8d1c3e42fde9f8caf07747a2d82771', 'tests/fixtures/rc6_exact_pre_inspect_hold_tests_20270101.json': '7bcff0c1536e8ce0e8ef126f2c37dda4c15c04cfed1213ad685de50dcadb7941', 'tests/fixtures/rc6_exact_rootless_hold_workflow_20270101.yml': 'eb46c512742e721a772b5fa45c595cf75ae65effa9713252b8ec2b069df4d85d', 'tests/test_rc6_a14_canonical_route.py': '54259deeeb87ba3817fb74d58e94fac1f0b3c113442b0846fbad17f48a2adcc0', 'tests/test_rc6_a14_ci_workflow_transition.py': 'e8fb37203b5252b93b7d1ed670169f307427298dca3e2424ec9bca1d1d0d5293', 'tests/test_rc6_a14_prior_acquisition.py': 'd8e74f0e2922abd91c26c9c329550c03c63c2d9e122689b4b59144ff6470a3f5', 'tests/test_rc6_managed_host_inspect.py': 'e3af94ec2cdfb8784c7bea2f923fa09aa64b2e2ba79a17adfd9a4f98709c72ad', 'tests/test_rc6_managed_inspect_authority.py': '272e8d6f9ca53abfffdd7bbb5223973dd138565cc65e351e7676fd32714ec78b', 'scripts/rc6_ancestor_boundary_source_primitives_v3.py': '1293f71cacb2c5db3cc7870f6b1568789e647c382d75aeefa034445df48550d5', 'tests/test_rc6_ci_schedule_diagnostic_authority_v3_product_successor.py': 'e7d922f5b52f1e460decd928fc8505f8427a89d621270752a6fa00eb2c7a9136', 'tests/test_rc6_ci_source_product.py': 'c49aa107310d736f943baf3763400f1cad6856444ded979658cfcd1e5076bbf3', 'tests/test_rc6_a14_broad_lease_current_successor.py': 'e4c5773f7407a71ab6599f6439c5d45705df66ad7843e33c9a24bee9db05c2fb'}
NEW_PINS.update({'scripts/rc6_a14_provisioner_supplement.py': '03b7277369218873285db6f0e080de6b07df802f9f3fa48d5f324c2f98a1c82a', 'tests/test_rc6_a14_provisioner_supplement.py': 'befc4511d420d1ddde9e4c28bdaed2bee7f15aec86160c1e6602e71bb2aba990', 'tests/test_rc6_p1_provisioner_current_successor.py': 'e036d6b4523d2adc584adb1aeb22ed58bed5b7a34998b912023832fb39691912'})
NEW_PINS.update({'scripts/rc6_managed_root_disk_audit.py': 'bfaffed624a3887aa7b9771cf5c5e1395dd2007bc88792cfd7ad745c1ec3acf1', 'tests/test_rc6_managed_root_disk_audit.py': '8967e675318d1114ec6917cfef9686011e7b004c9b8ec2b3514ea750685cf699'})
NEW_PINS.update({'scripts/rc6_a14_provisioner_acquisition.py': '58a329ace6e042d443b852d848c52f3398985fa1ba1424d63ac45a0997d12ea7', 'tests/test_rc6_a14_provisioner_acquisition.py': 'e851790842370ac4fa7fa05d9a734269ac67fd7ca3cf1a3c4faf77fc1066640c', 'tests/test_rc6_a14_provisioner_route.py': '2da19b71bd248ba0d903c7a689d5dd065d3f051592ceaa5ae57af17b419ad90e', 'tests/fixtures/rc6_a14_provisioner_official_member_18441744004.json': '9c541fd378fbb1eae1ff42ad701ec46bf870373563e91deef18ce785aa5f24e7'})
PIN_PAIRS.update({'scripts/porota_ci.py': ('a960217d2bfc9e3282fa3d7b97d63b3cc0a7c056f606efe7050dac0a81be5135', '7a81162710125956dda355ce31103ca9f1a38c1724ab59d8fca08dcf670a9592')})
NEW_PINS.update({'scripts/rc6_a14_predeploy_workflow_transition.py': '2cb70eca15654992cf801577ce6eac5059c7ff8ab7d426d15402d61c61611ad8', 'tests/test_rc6_a14_image_route.py': '01268001b1a5b128c517317a7dd7012183472ac36ec359ac2a34621aa940daca', 'scripts/porota_release.py': 'a3b02284940e2b7fdc5c8baf819bc48b8794cc2dabe2ec0d1ab66ea5e49c91bb'})
NEW_PINS.update({'scripts/rc6_a14_provisioner_observer.py': '0039ae537c5c03af4322691a392e9320b1130c9c71d9e21dfe18a5f86a34c469', 'tests/test_rc6_a14_provisioner_observer_boundary.py': 'd9158defd9571e07ad3310a0b611b3c60130d03a44a576b1a23c003b7d8bcbf8'})
NEW_PINS.update({'scripts/rc6_root_storage_bootstrap_authority.py': 'e473538106aef33fe66644b896d681bb7117f4e7f59d871453953f2ceaf45aa4', 'tests/fixtures/rc6_exact_root_storage_bootstrap_postimages_20270102.json': '8b48ca6e597b91eb8b1cc44bd6e1adea76b6cf2e22b121be42a8359ed20f273b', 'tests/test_rc6_deploy_host_mutex.py': '1c026c656898ace2dd2a0efcb43f4547d93bf46f9d8bd788b174f5eb1b891233'})
# The MAIN maintenance successor is separately authenticated by inspection.
# Existing A14 historical source pairs remain unchanged except this exact
# additive workflow transition through the previous software candidate.
ACCOUNT_STAGE_WORKFLOW=".github/workflows/porota-rootless-host-production.yml"
ACCOUNT_STAGE_AAH_PREVIOUS_SHA="0dc5d767ec363c26e3c19ca4af7167f266fb57ef84a8f585fb47251499653325"
ACCOUNT_STAGE_AAH_CURRENT_SHA="3be4ed613594a529de7d40d8a946c6da644d48d9bab42dada1fc2985ee599ee2"
ACCOUNT_STAGE_AAH_PREVIOUS_PINS={
    "scripts/rc6_managed_inspect_authority.py": "3a8d4d64b7c99128076f5817d8a0dc98bb8d1c3e42fde9f8caf07747a2d82771",
    "scripts/rc6_root_storage_bootstrap_authority.py": "e473538106aef33fe66644b896d681bb7117f4e7f59d871453953f2ceaf45aa4",
}
ACCOUNT_STAGE_CURRENT_PINS={'scripts/rc6_account_stage_remote_envelope.py': '163d79c9d4a2be4fccca1f7282552b98ab282c4b26afa319e099c650cc994ffb', 'scripts/rc6_account_stage_runner.py': '4d58dfd168e08c0acc4107fe54953fd38c79d0e62c2a60628e7b79d3f0b2884d', 'scripts/rc6_account_stage_transport.py': '5eb898eeb260d0c587897740ae73b096be7da03e319224ee3ef36fc6e7adfa1e', 'scripts/rc6_droplet_identity_guard.py': 'b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc', 'scripts/rc6_managed_account_stage_metadata.py': '7e4ddc14249389884df93f7ca62603e46d8ebcbc5e7cd5016e240954e8d15830', 'tests/test_rc6_account_stage_main_transition.py': 'f2e341b5832587763aa2ebd6169af51d48968c2d18708e49aa2f91a96c74ea32', 'tests/test_rc6_account_stage_transport.py': 'a3b2ef7b9a2fe8ef4870e602f9b767d6111688c9372b306f07c40c33143a987e', 'tests/test_rc6_managed_account_stage_metadata.py': '23174d3187f57f0582175c35f62af635c653489fd40b045eb7e31473bd4803bb', 'scripts/rc6_managed_inspect_authority.py': '0b6f5274ea372d700d876f5f690e9d392a18201c2a93277877ef0ef85e65aa8d', 'scripts/rc6_root_storage_bootstrap_authority.py': '76f74c8d075482649cd5d5fbaa80fbcb4042e1808ffdd411eab10a53c80d8307', 'tests/fixtures/rc6_main_account_stage_bootstrap_postimages_20270102.json': '098f4fdcc03ce88b9f411822c104194f8113692aadfa2f2939a1f1eca1c7ae4f'}
# Preserve the exact historical base; project only the effective current end.
PIN_PAIRS[ACCOUNT_STAGE_WORKFLOW]=(PIN_PAIRS[ACCOUNT_STAGE_WORKFLOW][0],ACCOUNT_STAGE_AAH_CURRENT_SHA)
NEW_PINS.update(ACCOUNT_STAGE_CURRENT_PINS)
PROFILE_PRE={'requirements.lock.txt': '03c171a82143478347887d9967ea9e5a1cb9c5ac', 'requirements.txt': '0d460c2193e9f4412d5dc216ef9f3325a86c4028', '.github/requirements-control-ci.txt': '4ed4fbd2a4a2b1c7f2e72257c4ac4ad6c4f17d36', '.github/control-ci-pytest.ini': 'a6f2135fcdd0ef65a793db0f1bf0f53aa2130201', 'scripts/porota_dependency_wheelhouse.py': 'f8dce00f0bbb08e317efac818977da7b9fde39f5', 'scripts/rc6_ci_pytest_identity.py': 'a56cbfb189b986288351c4b6a21bf22b22a01f27', 'scripts/rc6_ci_shard_quorum.py': 'd89c57a29dd62a1af75a06c9b6136f417cee5b80', 'scripts/rc6_ci_sdk_partition.py': '17ce30871e3aa1b6d8a37bff6162685c35b835da', 'ops/policy/sdk-archive-tests.json': '65860d30afa367498aba3ef79ebb318c7d3c3bcf', '_rc6_json_bound.c': 'a13eee8d6a1a8e34b77dde05ad4052e6e962567e', 'scripts/rc6_main_ci_scope.py': '88321928e4ddb4204bf31e68800ee3d4fa19051b', 'scripts/rc6_dual_suite_plan.py': 'fba6372885494b8ad91bd0d9683ac6d5ff7939b4', 'scripts/rc6_ci_parallel_runner.py': '506e8df5e13e8b52c79e76731e9883258aa51192', 'ops/policy/rc6-dual-suite-plan-v1.json': '8e8fa60346d1aed5b084c8ec1064c901a33fb37d', '.github/control-ci-scopes.json': '1329d31ed810826a5d89ba3390a44f75fcac8132', 'ops/policy/test-policy.yaml': '20c3ce3470c3e8e76a54ec6c387e03818ea9ae67', 'ops/policy/retired-release-tests.json': 'ee347ce58f9e6e1af23e2956450cec80df22023c', 'scripts/rc6_ci_source_product.py': '375e13979a2812469df24cf5d2218ba795c7144b'}
PROFILE_POST={'requirements.lock.txt': '03c171a82143478347887d9967ea9e5a1cb9c5ac', 'requirements.txt': '0d460c2193e9f4412d5dc216ef9f3325a86c4028', '.github/requirements-control-ci.txt': '4ed4fbd2a4a2b1c7f2e72257c4ac4ad6c4f17d36', '.github/control-ci-pytest.ini': 'a6f2135fcdd0ef65a793db0f1bf0f53aa2130201', 'scripts/porota_dependency_wheelhouse.py': 'f8dce00f0bbb08e317efac818977da7b9fde39f5', 'scripts/rc6_ci_pytest_identity.py': 'a56cbfb189b986288351c4b6a21bf22b22a01f27', 'scripts/rc6_ci_shard_quorum.py': 'd89c57a29dd62a1af75a06c9b6136f417cee5b80', 'scripts/rc6_ci_sdk_partition.py': '17ce30871e3aa1b6d8a37bff6162685c35b835da', 'ops/policy/sdk-archive-tests.json': '65860d30afa367498aba3ef79ebb318c7d3c3bcf', '_rc6_json_bound.c': 'a13eee8d6a1a8e34b77dde05ad4052e6e962567e', 'scripts/rc6_main_ci_scope.py': '5918ac5ab741cc8ec00d57ea98540c50b8c64d8a', 'scripts/rc6_dual_suite_plan.py': 'fba6372885494b8ad91bd0d9683ac6d5ff7939b4', 'scripts/rc6_ci_parallel_runner.py': '68a3cd120b03c1eecf55700214ba2673370c30f5', 'ops/policy/rc6-dual-suite-plan-v1.json': '8f7b549c4483e8a16a4b3d0aecf81f9c0bef076c', '.github/control-ci-scopes.json': '1329d31ed810826a5d89ba3390a44f75fcac8132', 'ops/policy/test-policy.yaml': '20c3ce3470c3e8e76a54ec6c387e03818ea9ae67', 'ops/policy/retired-release-tests.json': 'ee347ce58f9e6e1af23e2956450cec80df22023c', 'scripts/rc6_ci_source_product.py': '09b2e49dccdaf920215f87e675911a590d52e7a8'}

class Hold(ValueError):pass

def need(ok,code):
    if not ok:raise Hold("A14_EXACT_SOURCE_TRANSITION_"+code)

def sha(raw):return hashlib.sha256(raw).hexdigest()
def blob(raw):return hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()

COMBINED_PLAN_SHA="aa4aed42fa616623b114c6fd398e5572bcaf6b1f4d7cfe1971ef21dca872795c"
FIX_FORWARD_PLAN_ROWS=(({'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 53, 'declared_selector_sha256': '64021f15e11ecf8bb968efa53334618d9b80de3b174e5be9b2b7e81857508815', 'historical_exact_nodes': [], 'path': 'tests/test_porota_actions_host.py', 'source_blob': '10bb530d5eb51279d0b2245fb64e0c9fa5345bc8', 'source_sha256': '392fe58b1014651d75e57229f079d57e45f0bef223c2f3f6db0233c0708f39aa', 'whole_historical': True}, {'path': 'tests/test_porota_actions_host.py', 'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'source_blob': 'f25acf978e63ba132c81a01c4824b5cc6181335f', 'source_sha256': 'd4d623c2a4f8122fe81b73996be96b42be5847b49680efe287410df58f785ecf', 'declared_selector_count': 53, 'declared_selector_sha256': 'b923430b710434bcefbd7c9fab7e3c74be1023a21a05a9ada8706430bacdfedf', 'whole_historical': True, 'historical_exact_nodes': []}), ({'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 13, 'declared_selector_sha256': '17477043dee12b8eabc854b458dfcf6b87b8361dbadd0581967f7a00491ede2e', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_r334_root_env_genesis.py', 'source_blob': '4670c6fce69cbb2e786f92b0caeb539e6fdb9ad7', 'source_sha256': '5bdb3a6b6435d2ab73f420eaa5f87a2a01697ee9fb8824022d70bcdae27f0f5c', 'whole_historical': False}, {'path': 'tests/test_rc6_r334_root_env_genesis.py', 'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'source_blob': 'b3e08916c9c490c01e50b5c08c006c8c4fd7a491', 'source_sha256': '6171a5b900d1f42aae7742b847aa8c586df31e0352ff6f60d71313c0a0ad5e98', 'declared_selector_count': 13, 'declared_selector_sha256': 'be1b6e47d7abcace66173a3de85ad150fd4a298228139c2c918ecb548b372def', 'whole_historical': False, 'historical_exact_nodes': []}), ({'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 60, 'declared_selector_sha256': '811dae7bec7c5c13c552c3ae4ed78186aa0dd5e3ab7e631aecc91c060b5b47ac', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_ci_scope.py', 'source_blob': '2a4791ff29e03485fc84013161199346fd0bc99f', 'source_sha256': '14e1e26724117e6fc7281c77573d103cfc71f4429f7ce63b6f0157c3163d0453', 'whole_historical': False}, {'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 60, 'declared_selector_sha256': '915b4ab69143c93d332c06f2ff3aee902c4ad8d5f9ac4acf88a6417930bc30bb', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_ci_scope.py', 'source_blob': 'd483ed58af4170ee6690df53530fd594f7b61941', 'source_sha256': '48a5818cc2006497a72b2a804cee3c58c6a00b6bac15988ccfb202443aeac379', 'whole_historical': False}))

SCOPE_TEST_PREVIOUS_SHA="14e1e26724117e6fc7281c77573d103cfc71f4429f7ce63b6f0157c3163d0453"
SCOPE_TEST_CURRENT_SHA="48a5818cc2006497a72b2a804cee3c58c6a00b6bac15988ccfb202443aeac379"
SCOPE_TEST_HUNKS=((133, 134, b"            'Observe supplemental provisioner history only (HOLD)',\n", b''), (141, 142, b"                         'ancestor-boundary-v3-prior-route-receipt','a14-provisioner-history'):\n", b"                         'ancestor-boundary-v3-prior-route-receipt'):\n"), (1444, 1445, b'        from scripts import rc6_a14_ci_workflow_transition as a14\n', b''), (1450, 1451, b"                                                'ancestor-boundary-v3-selector', diagnostic.PRODUCT, diagnostic.CONTROL,prior.JOB,a14.SUPPLEMENT_JOB})\n", b"                                                'ancestor-boundary-v3-selector', diagnostic.PRODUCT, diagnostic.CONTROL,prior.JOB})\n"), (1456, 1457, b"            self.assertEqual(job['if'],diagnostic.PULL_ONLY_IF[:-3]+a14.LEGACY_APPLICABILITY_SUFFIX+' }}')\n", b"            self.assertEqual(job['if'],diagnostic.PULL_ONLY_IF)\n"), (1467, 1474, b"        supplement=workflow['jobs'][a14.SUPPLEMENT_JOB]\n        self.assertEqual(supplement['permissions'],{'contents':'read'})\n        self.assertEqual(supplement['if'],diagnostic.PULL_ONLY_IF[:-3]+a14.SEALED_PRODUCER_SUFFIX+' }}')\n        self.assertEqual(supplement['needs'],'infrastructure')\n        self.assertNotIn('environment',supplement);self.assertNotIn('outputs',supplement)\n        self.assertNotIn(a14.SUPPLEMENT_JOB,workflow['jobs']['application']['needs'])\n        self.assertFalse(any('env' in step for step in supplement['steps']))\n", b''), (1489, 1490, b"                 + supplement['steps']\n", b''))

def project_v3_scope_test(raw):
    """Invert only reviewed current roster assertion edits to exact V3 test."""
    need(type(raw) is bytes and sha(raw)==SCOPE_TEST_CURRENT_SHA,"SCOPE_TEST_PIN")
    lines=raw.splitlines(keepends=True)
    for i,j,after,before in reversed(SCOPE_TEST_HUNKS):
        need(b"".join(lines[i:j])==after,"SCOPE_TEST_HUNK")
        lines[i:j]=before.splitlines(keepends=True)
    projected=b"".join(lines)
    need(sha(projected)==SCOPE_TEST_PREVIOUS_SHA,"SCOPE_TEST_PREDECESSOR")
    return projected

def _restore_fix_forward_plan_rows(doc):
    rows=doc["source_inventory"]
    for old,new in FIX_FORWARD_PLAN_ROWS:
        match=[i for i,r in enumerate(rows) if r["path"]==new["path"]]
        need(len(match)==1 and rows[match[0]]==new,"FIX_FORWARD_PLAN_ROW")
        rows[match[0]]=old


def project_v3_plan(raw):
    import json
    from scripts import rc6_managed_inspect_authority as inspection
    from scripts import rc6_ancestor_boundary_source_primitives_v3 as v3
    need(type(raw) is bytes and sha(raw)==COMBINED_PLAN_SHA,"COMBINED_PLAN_PIN")
    doc=json.loads(raw);_restore_fix_forward_plan_rows(doc);rows=doc["source_inventory"]
    for old,new in inspection.PLAN_ROWS:
        match=[i for i,r in enumerate(rows) if r["path"]==new["path"]]
        need(len(match)==1 and rows[match[0]]==new,"INSPECT_PLAN_ROW")
        rows[match[0]]=old
    projected=(json.dumps(doc,sort_keys=True,indent=2,ensure_ascii=True)+"\n").encode("ascii")
    need(sha(projected)==v3.DUAL_PLAN_CURRENT_SHA,"V3_PLAN_PREDECESSOR")
    return projected

def project_route_plan(raw):
    import json
    from scripts import rc6_managed_inspect_authority as inspection
    from scripts import rc6_ancestor_boundary_source_primitives_v3 as v3
    need(type(raw) is bytes and sha(raw)==COMBINED_PLAN_SHA,"COMBINED_PLAN_PIN")
    doc=json.loads(raw);_restore_fix_forward_plan_rows(doc);rows=doc["source_inventory"]
    match=[i for i,r in enumerate(rows) if r["path"]==v3.CURRENT_SCOPE_TEST]
    need(len(match)==1,"V3_PLAN_ROW")
    rows[match[0]]=dict(v3._DUAL_PLAN_PRIOR_SCOPE_ROW)
    projected=(json.dumps(doc,sort_keys=True,indent=2,ensure_ascii=True)+"\n").encode("ascii")
    inspection.project_plan(projected)
    return projected

def observe(root, *, managed, expected_module_sha256):
    root=Path(root)
    marker=root/MARKER
    if not marker.exists() and not marker.is_symlink():return None
    from scripts import rc6_ancestor_boundary_source_primitives_v3 as custody
    need(managed is True and custody.hex_digest(expected_module_sha256),"STAGE")
    pins={MODULE:expected_module_sha256,**NEW_PINS,**{p:v[1] for p,v in PIN_PAIRS.items()}}
    for p,expected in pins.items():
        raw=custody._source_bytes(root,p,frozenset(pins))
        need(sha(raw)==expected,"SOURCE_PIN")
    # Enforce full existing current V3 profile with only exact changed runner
    # postimages. Keep PROFILE_PINS of old diagnostic and history untouched.
    for p,expected in PROFILE_POST.items():
        raw=custody._source_bytes(root,p,frozenset(PROFILE_POST))
        need(blob(raw)==expected,"PROFILE_SOURCE_PIN")
    from scripts import rc6_managed_inspect_authority as inspection
    host_workflow=custody._source_bytes(root,inspection.WORKFLOW,frozenset({inspection.WORKFLOW}))
    need(inspection.WORKFLOW_AAH_PREVIOUS_SHA256==ACCOUNT_STAGE_AAH_PREVIOUS_SHA
         and inspection.WORKFLOW_CURRENT_SHA256==ACCOUNT_STAGE_AAH_CURRENT_SHA
         and inspection.BOOTSTRAP_MODULE_SHA256==ACCOUNT_STAGE_AAH_PREVIOUS_PINS[inspection.BOOTSTRAP_MODULE],
         "ACCOUNT_STAGE_ANCESTRY")
    inspection.verify_bootstrap_ancestor(root)
    inspection.verify_main_maintenance_ancestor(root)
    need(sha(inspection.project_account_stage_previous(host_workflow))==ACCOUNT_STAGE_AAH_PREVIOUS_SHA,
         "ACCOUNT_STAGE_WORKFLOW_PREDECESSOR")
    inspection.project_inspect_workflow_bytes(host_workflow)
    combined=custody._source_bytes(root,custody.DUAL_PLAN,frozenset({custody.DUAL_PLAN}))
    project_v3_plan(combined);project_route_plan(combined)
    from scripts import rc6_control_selector_identity as identity
    for _,row in FIX_FORWARD_PLAN_ROWS:
        path=row["path"];raw=custody._source_bytes(root,path,frozenset({path}))
        declared=identity.selectors(path,raw)
        need(sha(raw)==row["source_sha256"] and blob(raw)==row["source_blob"]
             and len(declared)==row["declared_selector_count"] and custody.digest(declared)==row["declared_selector_sha256"],"FIX_FORWARD_CURRENT_SOURCE")
    scope_source=custody._source_bytes(root,custody.CURRENT_SCOPE_TEST,frozenset({custody.CURRENT_SCOPE_TEST}))
    project_v3_scope_test(scope_source)
    return dict(PIN_PAIRS)

def effective(pins,transition):
    if transition is None:return pins
    need(type(pins) is dict and type(transition) is dict and transition==PIN_PAIRS,"PIN_SCOPE")
    selected=set(pins)&set(PIN_PAIRS)
    need(all(pins[p]==PIN_PAIRS[p][0] for p in selected),"PREDECESSOR_PIN")
    return {**pins,**{p:PIN_PAIRS[p][1] for p in selected}}

def selector_transition(sources):
    # Witness verification is not source admission. It may accept the exact
    # pinned old or current selector test bytes; its remote consumer separately
    # authenticates the corresponding old/new workflow bytes on tested SHA.
    try:
        raw=sources["current"][SELECTOR_TEST]
        need(type(raw) is bytes,"SELECTOR_SOURCE")
        if sha(raw)==PIN_PAIRS[SELECTOR_TEST][1]:return dict(PIN_PAIRS)
        return None
    except (KeyError,TypeError):raise Hold("A14_EXACT_SOURCE_TRANSITION_SELECTOR_SOURCE") from None


def historical_adapter_bytes(root, path):
    """Exact archived TEST FIXTURE, not a current source verification input."""
    import base64,json,zlib
    from scripts import rc6_managed_inspect_authority as inspection
    fixture="tests/fixtures/rc6_exact_pre_inspect_hold_tests_20270101.json"
    need(path in inspection.PAIRS and path.startswith("tests/"),"FIXTURE_PATH")
    raw=(Path(root)/fixture).read_bytes()
    need(sha(raw)==NEW_PINS[fixture],"FIXTURE_PIN")
    row=json.loads(raw)["files"][path]
    pin=inspection.PAIRS[path][0]
    need(row["sha256"]==pin and type(row["size"]) is int and 0<row["size"]<=2*1024*1024,"FIXTURE_SCOPE")
    inflater=zlib.decompressobj()
    data=inflater.decompress(base64.b64decode(row["zlib_base64"],validate=True),row["size"]+1)
    need(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail and
         len(data)==row["size"] and sha(data)==pin,"FIXTURE_BYTES")
    return data
