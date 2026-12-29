# #323 — temporary, preclaim READ_ONLY diagnosis

Authorization scope: the operator requested one standalone diagnostic for the
specific retired-history preflight failure of Promote run 52596782086 attempt 1.
The sole predecessor is #322 (run 51943299218, attempt 1, runtime artifact
17910712129), pinned by its source, tree, image, attempt, manifest digest and
legacy role-map digest. Before host credentials are exposed a separate runner
step uses actions:read and the ephemeral github.token only to authenticate the
exact failed activity and artifact 18177421085, exact ZIP and runtime.json
digests, the failed preclaim phase and failure signature. No bearer is passed
to SSH or storage redirect. If any pin is unverifiable, no host observation. This source revision provides no deployment, GO,
rearm, deletion, claim, artifact, PPI access, or runtime-validation authority.

The workflow is an additive exact managed-main catalog successor, not a new
operating workflow and not reactivation of held Host Maintenance or PAPER
Rearm. It has no dispatch inputs, is owner-only, protected main, attempt 1,
uses the existing production environment and exact six production aliases in
one fixed step, and uses the existing strict SSH host/key/identity guard. A
remote fixed isolated Python stdin bundle observes metadata only, without an
upload/stage, shell command selection, filesystem writes, Docker, SQLite, claim
or cleanup. Nonblocking shared locks must already exist; no lock is created.
The shared deploy lock lasts only for the bounded observation; an active
writer lock blocks diagnosis. The exact failed tree journal entry is checked
absent before and after the observation, with directory identity stable.
An existing inode, including an alias or unreadable claim, blocks; no claim
is read, written or removed. SSH can have normal audit/access side effects.

The existing fixed account SSH transport is a general login, not server-side
read-only credentials. This is a reviewed-source and protected-workflow
constraint, not an OS-enforced privilege separation. Environment access must
be verified by the genuine workflow; never relax branch/environment policy.

The output only binds current private #322 receipt, manifest and durable PAUSE
record before/after. The receipt reports `live_database_safety`, `effective_pause_gate` and
`live_roles` as `NO_VERIFICADO`, distinct from historical receipt and persistent
PAUSE. This metadata probe intentionally does not open SQLite (read-only WAL
access may create sidecars), or start Docker commands. It does not prove the
current DB real_orders_sent, effective gate, live container inventory, data
durability or runtime health; all existing physical Promote gates remain required.
The existing inventory is invoked without hash_bytes, using unchanged
budgets. A separate bounded per-family logical-byte census can explain an
inventory budget HOLD, not override it. A changing live writer can make
metadata stale; the census does not attest content, deletion, or admissible
retired-history custody. No raw paths, keys, data or exceptions are emitted.

One dispatch is enforced operationally by the exclusive coordinator and
ledger, not a durable diagnostic counter (which would require host writes);
attempt 2+ is rejected by code. After the one diagnostic, retire this
temporary workflow/authority through a separately reviewed exact catalog and
source successor before the final product Promote. Do not simply edit the
workflow inputs, reuse it for another predecessor, expand permissions or
overwrite previous pins. This revision does not rebaseline historical HOLD
fixtures. New source hashes and the previous managed canary pin are bound.

No diagnostic dispatch, runtime, environment/secret access, CI or physical
evidence is asserted by this source alone.
