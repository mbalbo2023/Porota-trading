# RC6 #323 independent closure / historical campaign custody — 2026-12-27

Status: DESARROLLADO; no production/runtime verification is claimed.

## RCA and fix-forward

The standalone campaign-only `rc6_postclose_recovery.py` remained in the
frozen handoff after the validation campaign was withdrawn. A tracked search
found only its architecture-debt entries, its own CLI, and one test's import;
no scheduled job, deploy workflow, service, active PAPER caller or dashboard
consumer references it. Keeping a second manual late-repair authority beside
the normal durable closure path would blur the attribution of the daily cut.
The old CLI and only its campaign-archive case are withdrawn, rather than
silently treating a late replay as on-time evidence.

The old campaign-specific archive namespace `reports/postclose-recovery` is
historical custody only; no data in it is deleted, modified or asserted to
exist on the host. The old standalone joint-digest archive/attestation
capability is intentionally withdrawn; this is not a prohibition on retaining
existing historical evidence, nor on independent normal daily recovery.

## Exact source custody

Recovered candidate commit: `9c1453f222fd188ca1d25cf27ff465ebb1cdc4ae`
(tree `7f5e5568c78714b78a07f9eb5fd6bc4324d39648`). The unchanged original
files and the removed test case are recoverable from that exact tree (subject
to preserving it in GitHub).

| Original tracked path | Git blob | SHA-256 |
|---|---|---|
| `rc6_postclose_recovery.py` | `7593172ae81a8accf8a317e5505e7ba7013cbbd8` | `d0d46214f0d02089e12d7c7d26327020b96e042a06e2aec45abef949df1db0ba` |
| `tests/test_rc6_306_postclose.py` | `d5cb0fe2c4d445015e3cbb470663a8dee852116a` | `cbc1ffda679f5eda5f2d4940ff7afa4ec890f5e95a0c15ee7615b43fe6a36276` |

## Permanent guard and retained factual regressions

The strict retirement guard rejects the exact withdrawn source path and any
active import of its CLI. Its positive cases explicitly try both forms.
Historical references in this document are permitted only under its exact
content digest, not a wildcard historical-path exemption.

Preserved in `tests/test_rc6_306_postclose.py`: catalog churn versus operated
bar digest, same-day clock cut, durable retry following publication timeout,
and rejection of a failed retry or changed source (five collected tests
including the two parametrizations). Active snapshot safety and native
nonzero-order refusal remain separately tested in
`tests/test_rc6_postclose_retrospective_wiring.py`. The independent daily
materializer tests retain previous-session partial retry, no holiday or
unscheduled writes, immutable original hashes, source identity, generation
and failure evidence without inferring a new publication.

Lesson: remove orphan one-off producers only after proving no active
consumers, retaining exact original bytes and recovery guards. A successful
late retry is not proof of the original scheduled window succeeding.
