# RC6 #323 — sterile control checkout preparation (local source, HOLD)

Base d9371c834ae8ce48151956d895f7366262586c9e /
050a64c441c90ddf3af685e31598837a0a95ebf2. Isolated local scope, no
existing workflow/issuer/runner/guard/mutex modification, no remote write,
credential, guest, test partition activation or release.

## ERROR → RCA → FIX → GUARD

The strict runner rejects persisted Git transport/credential config but has
no ingress to prepare a genuine detached checkout from separately
authenticated source bytes. A regular actions/checkout working copy is not
the runner's required sterile repository; a Git bundle verified by its
caller is not yet a byte-verified worktree. Existing synthetic fixture
constructs new miniature repositories, not the real source.

Introduce `prepare_sterile_checkout` in the independent stdlib-only
`scripts/rc6_control_source_preparation.py`. Its future trusted caller must
supply independently acquired/approved SHA256 of a **full local Git bundle**,
the exact 40-hex commit and tree and a private scratch directory. The helper:

- Rejects zero/missing/malformed pins, nonprivate scratch, nonregular/link
  bundle, changed input bytes or pin mismatch. Copies bounded source bytes to
  newly created private file and verifies before Git ingestion.
- Initializes a fresh repository with empty template, exact base config,
  explicitly sterile environment, no persistent credentials, hooks or
  network protocols. Verifies/unbundles locally without importing refs,
  rejecting prerequisites missing from this empty repository. No alternate
  object store, fetch, clone to remote, or candidate execution.
- Requires exact commit and tree, only regular tracked mode 100644/100755
  blobs, detached HEAD, no refs/remote/alternate store, exact harmless config
  keys (never prints values), clean Git status, and exact raw on-disk Git
  blob hashes and executable mode. Rejects e.g. checkout transformation even
  if Git reports clean. Bounds files, byte counts, command time; disposable
  scratch remains required. Erases only its own new scratch on rejection;
  temporary bundle copy is removed after success.

The helper does not obtain/authenticate pins or prove independent
custody/network isolation. Its result is local path plus explicit
`LOCAL_STERILE_SOURCE_CHECKOUT_MATCH_ONLY`, trusted provenance
NO_VERIFICADO and every release/runtime/admission flag false. Do not put
its private local path or raw bundle on public artifacts. No actual
control collection/run/issuer occurred. No native sandbox claim for Git
parsing; use trusted Git binary and private disposable scratch filesystem,
not a credential-bearing/candidate-writable domain.

## TEST → EVIDENCE

RED initial missing entrypoint, collection error: XML SHA256
8babe1f4fa9cb08a2c5f9fc67a7d6630c489d5e05250f83782ee0adb02323e52.
GREEN seven synthetic fixture tests, including wrong pins and commit/tree,
partial/incremental bundle, symlink/nonregular input, non-private scratch,
unsupported tree mode and malformed package.
Additional transformation regression; final eight tests, zero F/E/S,
Python 3.12.16, pytest 9.1.1, XML SHA256
baa832374f0b25ceb38a9464bcc9c3b754accd26b7aa6d787b41376118eab985.
No real control tests executed.

For separate **real-source checkout only** probe, use existing local Git
objects and newly constructed complete local bundles (the local hash
is not an independent authenticated transport anchor):

| Phase | Commit / tree | Local full bundle bytes / SHA256 | Exact tracked raw file count |
| --- | --- | --- | ---: |
| CURRENT | d9371c834ae8ce48151956d895f7366262586c9e / 050a64c441c90ddf3af685e31598837a0a95ebf2 | 11631559 / f19aab321e483523abe3437d64f2987c8ceb869fb84d8a424bfe92f30e834fc9 | 2076 |
| HISTORICAL | 5116bd6a51f06c34d5d238bc8ab5fae019e026ee / 303f21ea304929bf3fdae3e903a46b1ecbe157f9 | 3083410 / 518f6bc10a57e090e45d0ce1c5acf2c6020556b6165235380d6b62bc2e1bf9f2 | 252 |

Both completed exact raw worktree verification, detached HEAD, 0 refs,
0 remotes. Local sanitized JSON receipt SHA256
d374763a4d81a0c06055aea8fe294b6fabfe40cbcef81976b4482aeeb0b9f77d.
Disposable bundle/checkouts removed. Do not substitute local d9371c8
commit hash for remote candidate 86fe241bb3a1f0e1118ac0c89a4812738cd5ce7f
despite equal tree. New protected-main source identity must independently
be observed when actual custody becomes available.

## Actual control dependency custody — not yet acquired

Existing authenticated [run 52213335220, job
161462208640](https://github.com/mbalbo2023/Porota-trading/actions/runs/52213335220/job/161462208640)
observed CPython **3.11.18**, and 2026-12-28T02:58:46.4469530Z
(27 Dec 23:58:46 ART) successful installation of exactly nine wheel
distributions: pytest 9.1.1, PyYAML 6.0.3, cryptography 50.0.2, cffi
2.1.1, iniconfig 2.3.1, packaging 26.4, pluggy 1.7.0, pycparser 3.12,
Pygments 2.21.1. Filename observations distinguish cp311 PyYAML/cffi and
cp311-abi3 cryptography. The job log does not authenticate downloaded
wheel SHA256. The local executor has Python 3.12.16 only (3.11
unavailable); actual wheel bytes including cryptography 50.0.2 and
CPython3.11 PyYAML/cffi were not available in the examined recovered
dependency cache. Cached synthetic five-wheel allowlist has different
transitive versions (e.g. pluggy 1.6.0); cached runtime cryptography
50.0.1 must not be substituted. No actual real-control lock or
interpreter/pin qualification was created.

Next: after independently approved source/toolchain acquisition, pin
and authenticate exact interpreter+all nine wheel bytes and compatible
platform/ABI, preserve current/historical control scopes and time limit,
then run real-control collection and execution in separately reviewed
isolated environment. Private authenticated ciphertext custody and
protected same-run issuer remain separate missing gates. No release
authorization.

## Follow-forward review — bounded subprocess and pre-materialization

Base local 0351fb77ff90ea59fcd4061757193c237ca2231b. Independent
review identified two concrete gaps: `subprocess.run(capture_output=True)`
consumed entire stdout/stderr before checking stdout alone; selected
compressed tree contents were counted only **after** checkout had expanded
them. Neither a bundle byte ceiling nor a post-checkout byte ceiling
bounded those two operations.

Fix: read stdout and stderr concurrently with selectors, a single strict
combined live byte ceiling, monotonic time deadline, and a new process
session. Preserve only bounded stdout; never retain or print stderr.
On overflow, timeout, exit failure, or interrupted read kill the ordinary
Git process group. This is not proof of termination of an adversarial
descendant that escapes its session. Use `ls-tree -l` with exact pinned
tree, parse and sum every selected blob (including repeated paths), and
reject overflow/unknown sizes before calling checkout. The full input
bundle copy already has the 512MiB streaming read ceiling, exact
pin and stat check; Git pack/index processing may still expand internal
objects or consume RAM/disk, so a genuinely isolated quota-limited
disposable filesystem and trusted Git toolchain remain required. No
resource-isolation certification is emitted.

For path and configuration defense in depth, disable system and external
attributes in addition to ambient config/hooks/transport; check the
fresh repository's exact harmless local config prior to bundle ingestion
and after checkout. Traverse every parent directory relative to opened
directory FDs with `O_DIRECTORY|O_NOFOLLOW`, and the final file with
`O_NOFOLLOW`, not a check-then-follow absolute path. This rejects
symlink ancestors and prevents their traversal during the read; exclusive
private scratch ownership still required, no claim against arbitrary
same-UID concurrent tampering.

Initial self-induced test typo produced collection error (XML SHA256
11cdb3d81a45f7621788a9b1f0f771bca0e335898052a34f7ea46fcd3fad6d72),
corrected before evidentiary RED. Corrected pre-fix result: 22 JUnit
entries, 6 failures (including old selected oversize tree observed
actually reaching checkout), 0 E/S, XML SHA256
ba4547dcf89a5dbcbdf883cc1735817f1abcba9588a2fb41102b3abe5c6d7720.
Exact post-fix: 14 test functions, 22 JUnit entries including subtests,
0 F/E/S, XML SHA256
f01201d316d5ec354e1a4000fb8a15b6287134d05fa87e93a3d2cfecbae0eb30.
Actual subprocess fixture floods stdout and stderr separately, rejects
combined budget overflow while accepting an exact boundary, and proves
a started same-session descendant did not write its late marker after
timeout. Negative real miniature bundle proves checkout is never
called above pre-materialization limit; direct ancestor symlink fixture
rejects. Revalidated real local full-source checkout **only** on exact
d9371c8 and historical 5116bd6, since the helper execution path changed.
Same bundle hashes and 2076/252 files, same sanitized JSON bytes
d374763a4d81a0c06055aea8fe294b6fabfe40cbcef81976b4482aeeb0b9f77d.
No actual control test suites repeated, no hosted observation or credentials.
All HOLD and release authority limitations unchanged.
