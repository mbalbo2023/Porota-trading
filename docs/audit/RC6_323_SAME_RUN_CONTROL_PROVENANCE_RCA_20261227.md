# RC6 #323 — Proposed independent same-run release-control provenance

**Owner:** #980 / 8129927222; isolated base `e165197d8fa7f3a0d93a962341ee821dce4edc91`.
**State:** DESARROLLADO (local source contract and offline regressions); SOURCE_BRIDGE_HOLD. No remote security setting, credential, workflow activation, host operation, release image, artifact, deploy, or runtime validation.

## ERROR → RCA

The planned dual-suite partition previously had `validate_receipt_shape` only. An internally self-consistent JSON with nonzero equal counts, plan digest and a declared run/attempt did not establish which workflow, latest attempt, reviewed source, jobs or artifact actually produced it. Existing source CI provides a separate source regression quorum, not same-run Predeploy evidence. The governing `release_receipt_blocked` correctly refuses to grant a release receipt. Requiring a completed successful whole Predeploy run from inside its artifact-gate consumer would also create a circular dependency.

This RCA is independent of remote credential exclusivity (legacy unscoped Promote/Rearm and the empty production environment). Source work cannot revoke historical routes or safely migrate unavailable credentials. The earlier remote authority RCA remains binding.

## FIX / GUARD — proposed future interface, not wired

Extend the existing `scripts/rc6_dual_suite_plan.py` owner rather than create a second receipt architecture. Reuse the established R163 `GitHubReadOnlyREST`, unique JSON, exact workflow-path matching, artifact-list/detail identity, strict raw ZIP envelope and decompression helpers. No candidate code is loaded or run by the read-only verifier itself.

`verify_same_run_control_provenance(client, plan=..., expected=..., trust=...)` checks:

1. Exact repository and workflow path/name/id, active GitHub definition, protected-main dispatch identity (not PR/push or the old deploy ref). Fetch main ref, main/candidate commit trees, the workflow bytes at the independently pinned main commit (Git blob and SHA256), and the candidate plan bytes and digest. Separately bind the release candidate SHA/tree; the GitHub dispatch run and artifact metadata identify the main workflow source, not necessarily the candidate input.
2. Current run ID/attempt and attempt-specific start from authenticated REST. The run must be in progress, not already completed, because the consumer is inside it. Do not infer attempt start from the original run timestamp.
3. Exactly four unique jobs from the attempt-specific jobs endpoint: historical control, current control, independent receipt issuer, and artifact-gate consumer. Require exact run/attempt/head identity, three successful predecessor jobs and their ordered essential completed-success steps, no failed predecessor step, distinct job IDs, and a separately bound in-progress consumer job. Strict chronological separation (ambiguous same-second overlap HOLD) brackets the issuer's own window.
4. Exactly one matching immutable artifact by deterministic name `rc6-control-ci-partition-<run>-<attempt>-<candidate>`. Require complete unambiguous list, matching detail/ID/size/digest, not expired, workflow run binding and timestamps within the completed issuer window. Compare the raw downloaded ZIP SHA256 to REST, permit only one bounded regular JSON member, strict entire ZIP32 framing, no opaque members or extracted files, unique JSON, and the existing exact two-partition receipt shape.
5. Re-read identities, artifact and jobs after download; any observable race or API ambiguity HOLD. No inference from a run name, source check, receipt payload or previous attempt. REST proof is not a transactional lock: later admission must independently reconfirm live authority.
6. Return `SAME_RUN_REST_AND_BYTES_MATCH_ONLY`, job/artifact identities and digests, `trusted_provenance=NO_VERIFICADO`, `physical_custody_certified=false`, `release_authority=false`, `artifact_admission=false`, `application_exclusions_activated=false`, `runtime_authority=false`, `automatic_go=false`. The product runner still returns HOLD and no workflow calls this verifier.

### Future reviewed topology (NOT PRESENT in the active held workflow)

| Job display name | Required ordering/essential successful step names |
|---|---|
| Historical control evidence | Run exact historical control partition → Seal historical control evidence |
| Current control evidence | needs historical; Run exact current control partition → Seal current control evidence |
| Independent control receipt issuer | needs both; Verify independent control evidence → Upload immutable same-run control receipt |
| Exact artifact predeploy gate | needs issuer; verify before product code-test receipt/admission |

Each job uses a separate reviewed GitHub-hosted runner, immutable checkout and pinned dependencies. The historical job executes the complete exact frozen historical selection; the current job executes the complete exact candidate control selection. The independently reviewed issuer must observe and verify the sealed execution/collection manifests and JUnit evidence from both jobs, node-ID membership, exit and zero failure/error/skip, provenance and raw bytes, without running candidate code. Only that issuer may create the single attempt-bound JSON artifact; no candidate job may hold its publication path/credentials. Artifact upload must be immutable and yield authenticated Actions REST digest. The issuer and trusted-base consumer use read-only repository/Actions metadata credentials for inspection; keep tokens out of candidate processes, artifact bytes and logs. The R163 transport never forwards API bearer to storage redirects.

The caller MUST obtain trust pins independently: reviewed protected-main SHA/tree and complete workflow Git blob/SHA256, stable workflow ID, independently approved candidate plan digest, and actual consumer job identity; never trust candidate-controlled input or a receipt for these. The local fixture constructs pins and REST responses solely to test rejection behavior. It is not an external trust root. A protected-main job must use independently reviewed verifier bytes, not the candidate's copy, and the exact wrapper/protection plus publisher isolation must be independently reviewed. The GitHub artifact REST API binds to a run, not a job's physical upload process; the strict issuer-only window and exact job/step topology constrain attribution but do not certify physical custody or prove test execution beyond the reviewed issuer obligation. The receipt shape is a summary, not replay of private JUnit. No current trusted issuer, real metadata, workflow topology, credential exclusivity or physical custody has been verified. GitHub runner/endpoint field support and real artifact encoding remain future canary requirements; missing fields, malformed ZIP, unsupported format or ambiguous timing fail closed.

## TEST / evidence

Offline TDD initial focused run (before implementation): 31 failed entries, 2 wrapper passes across 33 JUnit entries, because the required verifier did not exist. After implementation, positive shape+metadata/bytes matching stays HOLD for release. Adversarial fixtures reject wrong main/ref/workflow/ID, candidate tree or plan, stale/foreign attempt or job, skipped step, duplicate job/receipt artifact, issuer/consumer timing overlap, expired or malformed artifact, wrong digest/bytes, source pin substitution, REST race, and resealed invalid payload, duplicate keys, extra/traversal members and unclaimed bytes. Source partition regeneration updates only the changed current-control test module's exact source/selector pins; historical selection and application discovery remain unchanged.

Final isolated scoped pytest: 112 testcases, 251 JUnit entries including subtests; zero failures, errors or skips, exit 0. Raw JUnit SHA256 `d5852f2eabbf7554badfc9639859edfc982f96cd88f9acdfbf6e62499e11b623` (`2026-12-27T20:44:26.445672Z`, 17:44:26 ART). Initial RED JUnit SHA256 `5b0225932174b8e7023ce4de92e4ecaefbfa47ead523b3767fb38ff24b05c994` (20:40:56Z / 17:40:56 ART). Local plan digest `e136696846eedc9b8b1b6ab3bc853455db352e681f5840f4d5cc6350a4fbf9f4`; verifies 91 proposed control-only modules, 78 current, 19 whole historical, 95 explicit historical nodes; all authority booleans false.

## Remaining admission sequence

1. Independent authorized credential/host-security cutover proves legacy routes cannot access host, securely scoped replacement to main production and no conflicting active owner/run. No old-route invocation, secret export or host touch from this proposal.
2. Review exact CONFIGURED_MAIN candidate, preservation of historical/current control contracts and source workflow authority, protected wrapper and environment, implement the above issuer and consumer wiring; test positive real GitHub REST/artifact metadata and rejection without release first. No blind policy flip and no inference of credential custody from branch or artifact.
3. Require independent same-attempt proof and actual trusted execution/issuer custody; only after review of all release admission prerequisites may the existing governing HOLD be replaced by an explicit fail-closed gate in a subsequent authorized candidate. Full exact Deploy V2 Predeploy/build-once/tested immutable artifact/Promote/postflight remain separate. PAPER/zero real orders and IOL-only invariants unchanged.
