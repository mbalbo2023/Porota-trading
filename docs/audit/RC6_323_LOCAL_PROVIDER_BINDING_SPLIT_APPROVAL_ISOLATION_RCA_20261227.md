# #323 — phase-zero local binding: split isolation, independent one-run approval (OFFHOST)

State: DESARROLLADO / local tests only; see mandatory v3 policy/time follow-up
last in this document. Hosted isolation, actual provider/key
match, administrative pin and operational authority remain NO_VERIFICADO.
Base: `3c6e2bf386276f80d0806a0d7827bd21184f6601`. Scope: local-provider-binding
workflow, its script, direct tests, this RCA. No GitHub, administrative,
credential, droplet or PPI changes; no workflow dispatch; no release authority.

## RCA and fix-forward contract

The first proposed local binding ran metadata, production environment legacy
values and reporting on one runner. The dispatch identity and checkout SHA
were checked but did not independently approve the exact tree, workflow and
provider pin for one invocation. A local-only helper was also not physical
evidence of network isolation. Separate execution domains and fail closed:

* Metadata: new Github-hosted job, protected main / exact repository + owner
  identifiers / attempt 1, no production environment and no six legacy secret
  references. Read-only actions, contents and issues token (the last is needed
  for the owner lease comment); strict GET paths only. Exact current repo,
  workflow ID/name/path/state, branch SHA/protected flag, run ID/number/attempt,
  production environment/sole main branch policy IDs and exact issue #980
  comment author, body digest and update time are reobserved twice. Outputs a
  bounded digest/identifier envelope, not the approval or raw comment.
* Local binding: separate Github-hosted job, production environment only after
  successful metadata. Checkout pinned by SHA, contents read only and
  persist-credentials false. A separate preflight step receives no legacy
  values or explicit GH token. It checks the independently pinned toolchain
  and a real Linux namespace bootstrap, PID 1, effective/permitted/ambient/
  inheritable capabilities zero, NoNewPrivs, five fresh namespaces, no /run,
  exactly loopback network interface and no IPv4 route entries. On any failure
  there is no credential-bearing step. No install/fallback or host networking.
  The credential step checks the prior envelope/probe and re-probes before
  reading the six legacy values; only then uses them via stdin PIPE to a new
  equivalent isolated namespace. No values in argv, child env, Github
  outputs, logs or host-mounted temporary files. The checkout and necessary
  runtime are read-only, /tmp is private tmpfs, and there are no writable host
  mounts. ssh-keygen may derive the public key in that private tmpfs. Namespace
  PID-1 exit/kill-child plus bounded process timeout closes descendants; errors
  emit only a fixed HOLD state. This is the actual consumer of the existing
  local-only provider helper; no direct outer invocation.
* Report: separated Github-hosted job, no production environment/legacy
  secrets; same read-only permissions as metadata. Wrong context or missing/
  failed predecessors abort before checkout/report. Reobserve metadata and
  approval, check exact binding envelope/pins/false-authority flags; output only
  digest/identifier observation. Last step is unconditional exit 79. Even a
  full local match is intentionally never workflow success or release receipt.

The outer GitHub Actions orchestrator does have an ephemeral read-only
checkout token/context, and production environment context may be available
to it when the job is admitted. That is **not** a sandbox without a token or
proof of physical custody. This change prevents injecting the six explicit
legacy values into the binding Python process until the real no-network
preflight passes; only the isolated child receives the credential pipe. The
trusted outer credential step necessarily handles the six values in memory
and does not certify the runner, OS image, or administrative control plane.
A future actual hosted kernel/tool/pin failure must HOLD before that step.
A local namespace smoke is not a hosted certification.

## Independent approval (not provisioned by this change)

The required trust anchor is a repository-level externally administered
configuration variable `RC6_LOCAL_BINDING_APPROVAL_SHA256`. The workflow
dispatch input `approval_json` is untrusted, and does not set that variable.
There is no default pin, no in-source replacement, no auto-approval and no
permission to set it from the workflow. It is deliberately not provisioned by
this change. Missing, zero, malformed, mismatched or stale pin causes HOLD
before any production job. Do not add a production environment override with
the same variable name. The approving administrator must be independent of
candidate dispatch input and review the exact immutable source/tree and
supporting evidence. Administrative possession and pin installation are not
proved by the code, and must be independently witnessed.

After a successor is integrated, independently and through the authorized
administrative control plane:

1. Obtain the protected main SHA, immutable tree, raw workflow SHA256 and exact
   numeric workflow ID for that version. Review this script, its dependencies,
   the complete checkout and the workflow contract. Independently authenticate
   the provider ID/region/IP fingerprint/key fingerprint and compare the
   canonical provider pin SHA256 (below). Verify main protection details,
   protection/bypass posture and production environment/sole main branch
   policy IDs. No payload contains raw key, host, secret or token.
2. Observe the active exclusive DEPLOY_OWNER/rotation lease for issue #980.
   Verify no later lease/session or concurrent actor supersedes it. Record the
   exact owner comment numeric ID, SHA256 of its UTF8 raw body and API
   `updated_at`. Retain a bounded independent evidence hash attesting active
   exclusivity, detailed provider review, protected-environment review and
   namespace/toolchain review. These four external evidence digests are
   necessary approval assertions, not direct operational authorization
   evidence proved by this workflow. If anything cannot be independently
   verified, do not provision the pin and remain HOLD.
3. Independently determine the exact intended workflow run_number and
   first attempt for that workflow ID; permit only that one run. If another
   dispatch consumes the number, runs are deleted/number is ambiguous, or
   another actor appears, abort; never guess, broaden, or auto-reapprove.
   Obtain expected trusted hosted system Python, ssh-keygen, unshare, bwrap
   and setpriv binary pins through an independent reviewed image/toolchain
   evidence source. Do not derive the approval from the credential job itself.
   If such pins or kernel isolation cannot be trusted beforehand, no pin.
4. Construct the exact JSON schema in `APPROVAL_FIELDS`:
   `rc6.rotation.local-binding-approval.v3` (v2 is rejected), repository, operation
   `LOCAL_PROVIDER_BINDING_ONLY`, owner issue/ID/comment/body digest/update
   time, main SHA/tree, workflow ID/raw digest, provider pin digest, environment
   and branch policy IDs and `environment_policy_sha256` (projection below),
   exact run number/attempt 1, mutex
   `rc6-unified-paper-deploy` with cancel false, independently reviewed binary
   pins and four named evidence digests. Set issued/expires UTC timestamps;
   expiry is strictly after issuance and at most 600 seconds; the lease
   update time cannot be later than issuance. Type/field set is exact.
   Hash canonical JSON: UTF8, ensure_ascii=True, sort_keys=True,
   separators=(',', ':'), allow_nan=False; compare SHA256 to immutable
   approved content. Dispatch input is merely this non-secret JSON.
5. Only on separate administrative authorization, configure the repository
   variable to that exact hash. Observe via independent administrative read
   that exact value and no same-name override; ensure no other write changes
   it. On dispatch, the real metadata API must observe the exact approved
   number/attempt and every identity and current main. A wrong/late run,
   expired pin, stale comment, unknown API response or toolchain mismatch
   cannot enter the binding step. After that one run or expiry, remove the
   variable through the same authorized admin channel and verify removal.
   Do not dispatch or configure anything from this OFFHOST result.

No trusted receipt is produced. Even if a valid pin and local digest match
are observed in the future, effective host identity, actual guest
authorization, exclusive ownership, prior sessions, admin bypass, environment
shadowing and physical custody remain independently unverified. Run failure
with exit 79 is by design. No rotation, guest login, deployment or release.

## Evidence / guard integration

Local RED (two focused tests on baseline; 2 failed, 0 skipped/errors):
`/tmp/rc6-323-local-binding-split-red.xml`,
SHA256 `6f930a00b8655139c08a51659fc3e170f56a6e87ffc448270bcce3fe8a6e5797`.
Absent admin pin was accepted and direct local helper was reached before fix.

Focal GREEN 25/25:
`/tmp/rc6-323-local-binding-split-focused.xml`,
SHA256 `68c3d39d5db145783b84b48dfd012c344ec4775a27c55eabbd7fab8f606e021b`.
Final changed-module regression (not unrelated suites), 74 tests, 0 failed,
0 skipped/errors:
`/tmp/rc6-323-local-binding-split-regression-final.xml`,
SHA256 `b2914bc049e7d81c969d0b7ae05764ed5df8bce00548562c766492a3d65a813f`.
Executed with `RC6_REQUIRE_NAMESPACE_CANARY=1`: a real local Linux namespace
probe passed; malformed synthetic inputs inside the namespace failed closed.
No actual provider secret or guest was used. No positive actual key binding
claim, hosted result or operational evidence. XML is local temporary evidence.

The shared compact workflow authority guard/catalog is intentionally not edited
here. The integration owner must add a separate exact held extension for this
new workflow path, not change prior retained-production pins, metadata or
canary rows. Bind exact raw workflow/script/provider-policy and dependency
hashes; parse trusted workflow and call
`scripts.rc6_rotation_local_binding.validate_workflow_contract` (pure AST
comparison; no I/O or secret input). Ensure classification explicitly bans
any alternative trigger, permissions, environment, input, steps or artifact/
release path and checks the held catalog row. Adjust catalog size/extension
digest and direct adversarial guard tests consistently; run source-only CI
with actual exact successor SHA. Do not call it release authority.

Historical raw SHA256 pins at the initial split revision (script superseded by v3 below):

| Path | SHA256 |
|---|---|
| .github/workflows/rc6-security-local-provider-binding-readonly.yml | a5319216d7542eb3d03ed54220ab91f08e2b83912589cc4c48790313589bb9dc |
| scripts/rc6_rotation_local_binding.py | 293756149f25e8a2a10efbfd4618694b6b0a3def8090a54e68a2f52a73c5e358 |
| ops/policy/rc6-rotation-provider-pin-v1.json | 3cbfe4606d701f20fd6ca95cb635e9680aee4f53e0703bb4b2aa6f8eafe4cefe |
| scripts/rc6_control_partition_namespace.py | 70ebb0868feef7e003f01d549b26e0d66a1ea90c5c1a85b731874ec97b4eaad5 |
| scripts/rc6_rotation_security_precheck.py | 66ca73bd16234ae002fc78d78f1381858a99d9f10e46c49b12d9c70265971009 |
| scripts/rc6_rotation_metadata_observer.py | b3d4d90c8e71a981153c383352c9faaa7b4d01f3e4871dd3170a7da394909085 |
| scripts/rc6_host_credential_rotation.py | 3aad1543bb200b14c5baffe87a282d09db73650511c4b7027f09f0f88d0c13a9 |

Canonical provider pin SHA256 is
`947d7e1c05c706458713f7cd15164c778b946bae7aa87c28c03011abb223705c`;
it binds provider coordinates, not actual effective guest key authorization.
The exact approved tree binds transitive imports as well.

## Follow-up: exact environment policy and preapproval-queue guard (v3)

Independent review found the original phase-zero policy observation bound only
the environment and selected-branch policy IDs; a changed protection rule or
unknown admin-bypass posture could still pass. Exact run number also did not
reject an already created queued run. Local RED reproduced 5/5 failures.

The v3 approval is mandatory. Using the same external administrative pin,
independently approve SHA256 of canonical projection:

* schema `rc6.rotation.production-environment-policy.v1`; environment_id.
* deployment_branch_policy exactly the custom-only flags already required.
* branch_policies: exactly one selected main branch row projected to id,
  type=branch and name=main.
* protection_rules: precisely one branch_policy row with exact fields id,
  opaque node_id, type. No reviewers, wait rule, unfamiliar key or type is
  accepted. The full row is pinned; replacing its ID or node_id is a mismatch.
* custom_deployment_protection_rules: exactly [] and documented separate GET
  endpoint must return integer total_count 0, with no unfamiliar response
  keys. No extra permissions or mutations are required (existing actions:read).
* can_admins_bypass: strictly observed JSON boolean false from environment
  GET. This member is not guaranteed by the public REST documentation. Its
  absence, unknown type or true means HOLD with no metadata output, even if
  the administrative plan includes a digest, an earlier UI observation or a
  self-asserted bypass state. No fallback is implemented. A future separate
  independently approved/pinned administrative evidence route would need
  its own explicit review and is not supplied here.

Public REST documentation consulted (no repository API access):
[environment GET](https://docs.github.com/en/rest/deployments/environments?apiVersion=2022-11-28),
[custom-rule GET](https://docs.github.com/en/rest/deployments/protection-rules?apiVersion=2022-11-28),
[workflow run attempt GET](https://docs.github.com/en/rest/actions/workflow-runs?apiVersion=2022-11-28#get-a-workflow-run-attempt).
The workflow-run attempt example exposes created_at and run_started_at;
the code requires both, in exact UTC timestamp format:
issued_at <= created_at <= run_started_at <= observed UTC now < expires_at.
Missing, malformed, future, reversed or preapproval timestamps hold. Both
timestamps and exact policy digest are bound into the v3 metadata, and the
two metadata observations and later independent report must match. The
binding has no metadata API token and relies on the previously accepted
metadata envelope; this does not prove an administrator could not change
policy between observations and credential transfer, or prevent a transient
change reverted before report. The external owner/administrator must hold
the exact approved policy unchanged throughout the operation. No broad
administrator bypass, environment state, hosted status or guest access is
claimed here.

Evidence: focal RED 5 failed, 0 skipped/errors,
`/tmp/rc6-323-policy-followup-red.xml` SHA256
`ffdf42460248a70f5d7de9210929261a8f12d703e3c5732a5ef59a79e49ba486`.
Focal GREEN 37 passed, 0 skipped/errors (new policy/timestamp tests and
direct affected metadata/binding/report/CLI regressions),
`/tmp/rc6-323-policy-followup-green.xml` SHA256
`c0e27e983a967bffac917b9a28e4219d4253d50146eaa5c06004312364ffd1f1`.
No unrelated suites repeated; all fixture observations synthetic.
No workflow, real credentials, administrative setting, repo or guest changed.
The exact current script raw SHA256 for guard integration replaces the initial
split script pin with `3b1950322554be5f18099963f5bf08de24a96200b3747f02f2d632f4ddd86de6`.
Workflow and other prior pins unchanged. Terminal HOLD79 unchanged.

## Pre-credential verified hosted package setup (approval v4)

The earlier isolation step assumed bwrap was preinstalled, and the hosted
observation actually held at KEYRING_PERMISSIONS. This fix requires exact
independently approved package observations, including openssh-client's signed
archive and installed ssh-keygen, and pins the Ubuntu archive keyring from
the reviewed independent anchor. An observed archive hash is not runtime
authority. The administrative approval pin remains absent, workflow unchanged,
and successful binding still ends HOLD79. No credential is accepted before
the actual isolated probe.

The setup uses isolated signed APT metadata and downloads and extracts exactly
pinned .deb bytes without installation scripts; current runner keyring is not
an anchor. Existing bwrap must be exact root:root 0755 and is never replaced;
only if absent, the helper installs the exact verified binary through a fixed
sudo install command, never setuid. SSH binary is verified but never installed
or replaced. Setup's child environment is scrubbed; actual isolation and
rechecked binary/approval pins remain mandatory before credentials. This is
not a claim of physical runner custody, network isolation of ordinary checkout
or hosted success. No environment/secret/host access was used in testing.
The shared approved_binary and install_bwrap_if_absent functions can be reused
for an independently approved synthetic hosted canary; this patch does not
change the canary or activate it. Failed metadata/anchor/download/identity/
permission/probe is HOLD, not a fallback or loosened check.

Dependencies: exact reviewed independent observer commit
00d88f88d635378942ae9b4b1d60394b6e90ca78; integrate through the existing
LOCAL_BINDING_FILES extension (add scripts/rc6_hosted_binding_toolchain.py,
and include scripts/rc6_hosted_toolchain_measurement.py dependency; update
its overlapping measurement extension pin separately). Existing tests path
is unchanged; no new partition/catalog test path. Recompute canonical
extension digests and exact current source inventories at integration. Do not
reuse any v3 external approval or self-assert pins. Future approval must include
ubuntu_keyring_sha256 and toolchain_packages exact archive/package rows from
independently reviewed hosted observation and existing run/time/provider/
lease/policy evidence. No external approval pin is provisioned here.

Focal RED two failures, no skip/error, XML
6c335838ceb48e8901c772465e636288d12215569997865eddfd9a9bd8565005.
Focal GREEN 35 passed, no skip/error, XML
27e7f7605b4e0a1442eac360fa57fefcaa2e3d376cacc0644d87a9bc5d6ce96e.
Both were synthetic; no actual apt/sudo/guest/network executed.
The 30 new parameterized nodes were then consolidated into the existing
test module without modifying their assertions (only removed redundant
imports); final collection succeeded, collection receipt
e9a8c7b531b7dd51f1e29de6fd91b6904176d484a2d51369ab1cd7446a4cbb85.
Final raw hashes:
helper 697f43092fca7343c41543f67dc727b8de584d6deb0dc3d25ca530959fa2c5f8;
binding 933382114f559c7350492f3951bd18ed6280c2f677426347a6cf596042477383;
tests 1308fbd6feb17a33348465ab5de6f3831a98b3de252b8aafab4343f3a5d44948.
