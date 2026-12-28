# RC6 #323 — local credential cutover primitive (OFFHOST only)

**State: DESARROLLADO / tested against synthetic files; actual activation
NO_VERIFICADO.** This does not authorize a new credential, approve a
security change, contact the guest, or satisfy a security receipt.

RCA: the previous rotation protocol defines the phase evidence and a
read-only inventory but no narrow byte-preserving local file transition.
An indiscriminate append or whole-file rewrite risks duplicates, accidental
removal of an unrelated authorization, stale preconditions, and confusion
between I/O failure and an already-visible replacement.

Fix and guard: strict externally pinned plan shape; exact before/after hash
and independent probe reference for revocation; only a canonical plain
public Ed25519 enrollment line, or deletion of one exact old record.
Unrelated content remains byte-identical. Bounded inventory; reject symlink,
hardlink, wrong ownership/mode, concurrent cooperative lock and observed
stale bytes. Stage an exclusive temporary file in the same directory,
fsync, replace, fsync directory, reread. Never automatically roll back an
already-visible rename, including on failed directory fsync. Fixed failure
code requires independent reobservation. The returned synthetic local
receipt explicitly says authority_verified=false.

Limit: an advisory lock only serializes cooperating writers. The last
check does not eliminate a race with an uncooperative principal. Trusted
caller must independently bind identity, effective authorization sources,
exclusivity, actual plan approval and independent proof of the next key
prior to invoking the revoke phase. This module has no CLI, remote
transport, reference to actual credentials, or workflow activation.
Neither digest matching nor successful fixture tests proves approval.

Evidence: TDD RED import absence XML SHA256
528fc6b9a3c3125d537f4189dc027769860acb0b474e2875f78dd6ad15f99ba2.
Final synthetic tests 17 passed, XML SHA256
d6389c646644ed37be8d3b986407ccc5f92247d9663df172615915427ffe1a97.
Adjacent contract/security inventory 43 passed, XML SHA256
055e9667809cf93ae65dac4772a97d4533d78af548fa891b88085c865953d58c.
No real authorized_keys file modified. Future integration must index tests
in the independent control suite and independently review the executor.
