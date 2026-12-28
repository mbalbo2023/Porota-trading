# RC6 #323 — retire historical physical incident dispatch without dropping control coverage

WRITE_OWNER scope #980/8129927222, exact base `e165197d8fa7f3a0d93a962341ee821dce4edc91` / tree `fd57a68d3f441aacab12f0a847d8d31ed1534a50`. This is an offhost source-only change. No deployment, host execution, remote mutation or physical authority claim. The full 14-file source inventory is in `RC6_323_LEGACY_DIAGNOSTIC_CONTROL_CUSTODY_20261227.md`.

## ERROR → RCA → FIX → GUARD

The current seven-workflow source catalog has no caller of any of the A665/A724/A726/A730 incident CLIs. However, the source tree is copied into the release image and these scripts retained a standalone physical entrypoint: A665 selected a default production data path, and A724/A726/A730 could dispatch physical observation using historical request pins. Workflow retirement alone did not withdraw this legacy executable authority. These are old incident-specific diagnostics; a verified historical diagnostic is not current runtime or deploy admission.

The reproduction supplies valid synthetic old request pins but no host access: mocks fail immediately if any observer, private stdin decoder or physical open is called. On the old source the default/host dispatch reaches the legacy observer or implicit data path, and two mixed host-plus-sanitize paths could instead read private stdin. The corrected direct entrypoint refuses a host request (including mixed modes) with fixed `NO_VERIFICADO / RETIRED_HOST_ENTRYPOINT`, exit 2, zero mutations/provider reads, before request pins, private input or physical state. A665 additionally requires an explicit input path in its fixture reader. The other three keep their bounded independent `--sanitize` decoder CLI; the decoders themselves and all other helper bodies are unchanged.

Do not interpret this as full path/artifact removal. The libraries remain importable for the exact current control suites, including genuine read-only mount, SQLite snapshot, archive and privacy predicates. Replacing these predicates with constant refusals would make meaningful retained regressions vacuous and was deliberately avoided. Future archive migration needs the existing trusted control partition and verified source custody; no exclusions or alternate CI mode are introduced by this patch.

## Disposition per control module (no test-file changes)

| Module | Declared / delegated / current | Decision and retained current assertions |
|---|---:|---|
| A516 | 23 / 1 / 22 | Preserve exact script and tests: metadata-only sidecar classification, policy intent not authority, bounded PID1 parser, fail-closed receipt. A652 and whole-historical A626 import A516. No PPI Watch or provider mutation. |
| A652 | 34 / 0 / 34 | Preserve exact script and tests: aggregate family readiness, bounded error taxonomy, read-only SQLite, ambiguous service states, pinned transport and no provider/order/watch changes. Transport generation and sanitizer commands are explicitly tested; removal would lose current control. Separate migration needed with A516/A617 and PPI boundary. |
| A665 | 49 / 6 / 43 | Retire only default host CLI and implicit physical source selection. Retain explicit-source fixture reader, bound queue/receipt/provenance, filesystem arithmetic, fd-read-only and archive metadata/race/privacy assertions. Six old workflow contracts remain delegated to exact historical source. |
| A724 | 30 / 0 / 30 | Retire CLI physical dispatch; preserve original observation helpers and offhost decoder: marker separation, closed PAPER/zero-order and read-only proof, bounded container/timer/image metadata, exact manifest ownership, reject unsafe values. |
| A725 | 10 / 0 / 10 | Preserve exact offhost receipt/log reconciler: pinned artifacts, no provider/network/Docker/SSH/SQLite dependencies and no inferred GO. |
| A726 | 44 / 0 / 44 | Retire CLI physical dispatch; preserve same-WAL-snapshot read-only ledger proof, alias/replacement/missing-data failure, pack bound/hash limit, arithmetic and decoder privacy. Existing negative mount guard still executes unchanged. |
| A730 | 20 / 0 / 20 | Retire CLI physical dispatch; preserve bound queue/receipt/generation, computed report permitted only after COMPLETE, bounded/hash verification, no inferred recovery and independent decoder. Existing negative mount guard still executes unchanged. |
| A626 consolidated | 15 / whole historical / 0 | Preserve exact test source, old workflow validators and A516 import at historical commit; whole historical module expands to 32 actual collected nodes. |

The seven current modules declare 210 selectors; 203 execute on current source and seven exact historical workflow delegates execute on historical source. A626 is independently whole-historical. All eight exact test files were compared against the unchanged source-bound plan digest. The baseline and post-patch JUnit testcase identities match exactly: all 203 current nodes retained, 14 new negative/decoder-dispatch nodes, none removed. No policy, workflow, plan, Watch implementation or runtime guard file changed.

## Byte custody of the four source transitions

The exact predecessor sources are in base `e165197d8fa7f3a0d93a962341ee821dce4edc91`, whose tree is identified above. Their old CLI blocks are not reconstructed; the immutable Git blobs plus hashes below preserve every byte. The older pinned historical source `5116bd6a51f06c34d5d238bc8ab5fae019e026ee` / tree `303f21ea304929bf3fdae3e903a46b1ecbe157f9` was verified in a clean recovered checkout and used separately for the seven delegates and A626. No historical execution used the modified scripts.

| Script | Prior Git blob | Prior SHA-256 | Current Git blob | Current SHA-256 |
|---|---|---|---|---|
| `scripts/rc6_a665_cold_queue_readonly.py` | `a913b0c0442b52acd142c33d7ddb070eb175b517` | `9adcf62dfaa547d9c73220c26127d29257633d8b8390b78c60d63c5a5c11b772` | `daffc58c11284f6ab0e9cbc8ddb5132dc4f9968e` | `3f03983ff75118bb39c6deeea48c26451f4571082b88f4f2b54cf905bf2977c0` |
| `scripts/rc6_a724_postfailed_physical_ro.py` | `5a5c314e04a8fce4aac5224b1ed867165e0f0319` | `28582d921631453f11a95143f072c7b813ef6c1e46237d2050db73aed8bef55e` | `9d669c982a0e23575d87f8dcf438ce52c72b5c76` | `103675130ef1aed752a12566668a82ad6de620b6ab0db91bdccf77dab77763b9` |
| `scripts/rc6_a726_postfailure_deep_ro.py` | `1f36072721c4c33681ca2377e6e7bd2db7a15cee` | `30a0cd00eb12ef241ee25b4c09407b4059bee1d4c00f4db9e349872584260995` | `032452b95638100977a50d79c5d83656fe8e2127` | `c82b65d363d23475064569fb5ec39dc70040e697866e9580391edc5f3f0e0644` |
| `scripts/rc6_a730_cold_recovery_readonly.py` | `97758a85b808e4b7bbab157590da30cc9fe56a22` | `aea31c33e7977d9bca7d9b5c39452934ea47940fc37112941bf6a8ba6c1516f7` | `d67599a1cfc7d5b6c075f27431d0abccd73aafaa` | `4ab5e9badf5dcf8f8491f54f95ac845f9735543275d06a4f1054ffbb9c69bb3b` |

Exact predecessor dispatch source span hashes (including line endings):

| Script | Prior span | Line range | SHA-256 |
|---|---|---:|---|
| `scripts/rc6_a665_cold_queue_readonly.py` | default DATA | 26–26 | `deb97b5ed311bf4e39ebc6c4f96a221c17d82876908eb55c4617def558a71545` |
| `scripts/rc6_a665_cold_queue_readonly.py` | inspect signature | 685 | `893186ce3fc35a9c67acf1b02e108ade48d7f69185551a337780c8b23d461662` |
| `scripts/rc6_a665_cold_queue_readonly.py` | direct dispatch | 757–758 | `ad6121a27935dda695d82c274e929c7fb25989f46e95ba48787499f19d66a5b7` |
| `scripts/rc6_a724_postfailed_physical_ro.py` | old main | 1085–1120 | `cc8402e6428310edbb00494a91d76bd64dab5bd37375eb3baa77b6487cac4bcc` |
| `scripts/rc6_a726_postfailure_deep_ro.py` | old main | 565–582 | `0f54f04e00a6af9ab5dea9827e5be3205fe5640e591b6f2b777058edac658ec9` |
| `scripts/rc6_a730_cold_recovery_readonly.py` | old main | 440–453 | `04d639bd1707decae56562a730e4ddb0c6d0b4c86cdbba7dcffe70e445f72a8e` |

Source-equivalence check compares each retained top-level function span against base, including all decoder bodies: A665 15 helpers (inspect body equal, signature alone changes), A724 22, A726 17, A730 11. A516/A652/A725 entire files unchanged. Eight test-file SHA-256 values exactly equal the source inventory.

## Tests → evidence

Recovered Python 3.12.16 / pytest 9.1.1, local offhost fixtures, no host/provider calls. Separate historical source verified HEAD and tree, no tracked changes, historical fixture cache disabled. JUnit identities counted by testcase elements (suite totals also include subtests, not independent nodes).

| Evidence | Result | SHA-256 |
|---|---|---|
| `cold-control-base.xml` | 203 current nodes, 344 incl. subtests, 0 failures/errors/skips | `1e09de84823e829975ccba17792042b806492a199fdab09b5b74f9a336798b4a` |
| `cold-historical-delegates.xml` | 39 exact historical nodes, 41 incl. subtests, 0 failures/errors/skips | `9f30bf0958ec54221cd43fb567be98bfb463d249530416dd343a978f50cb84a9` |
| `cold-entrypoints-red.xml` | 11 initial new nodes, 8 reproduced failures, 3 pre-existing sanitizer passes, no physical reads (mocks) | `56c00a4c8694a3f0387ea2b01954c49e3a6dfb917c39386274dfb7495a5fce32` |
| `cold-entrypoints-green.xml` | same 11 initial new nodes PASS | `49e72172952a54f77c246685a845868f0ef3a55b595b67f41ce3e9b388b584d0` |
| `cold-control-equivalent-green.xml` | 217 current/new nodes, 358 incl. subtests, 0 failures/errors/skips; 203 exact baseline identities still present + 14 new | `4d80637f6169baf9e8ec91938a724804b5d11d9ff5d3e0172242e14c083155a6` |

The 14 new nodes cover rejection of old CLI and ambiguous flags before any observer/private input, direct program execution with physical read/syscall/SQLite/subprocess mocks, explicit queue input, and equality of retained rejected-receipt decoder dispatch. Existing tests exercise positive and negative decoder results in full, unchanged. Suite counts overlap and are not summed.

`python -m scripts.rc6_dual_suite_plan --repo-root .`: PROPOSAL_SOURCE_VERIFIED; plan SHA-256 `22eb45b7ae7ddf8f0c378e4f272f0e36f16203721adf48a3e2a1b4e0f55f9082`, application exclusions false, artifact admission false, automatic GO false, trusted receipt issuer NO_VERIFICADO. That source verifier does not grant runtime or release authority.

## Remaining pending boundary

The 14 control source paths and eight test cohorts remain retained intentionally. A516/A652 historical transport and read-only PPI budget/watch controls require distinct coordination and cannot be removed by this patch. Full archive-only transfer of library helpers and current test paths remains blocked by the unactivated source partition and unverified trusted exact-predeploy receipt; move only after exact current and historical selectors, dependencies, archive bytes and product discovery exclusion are independently proven in the integrated candidate. No new exclusion or policy bypass was added. Real installed artifact, physical workflow state, host/runtime and deployment remain NO_VERIFICADO.
