# RC6 #323 — exact SQLite index handoff and control fixtures (offhost)

**COMMITTEADO local / NO_VERIFICADO runtime.** Root cause: the old physical
index identifiers cannot be renamed by startup, and the lower transaction
executor alone does not prove disk reserve or drain. The one release owner
now captures a read-only exact schema preflight before stopping runtime.
It uses the existing deploy mutex, market CLOSED fence, exact container
inventory and restart-disabled predecessor, then requests SQLite exclusive
locking mode BEFORE schema access. In WAL and DELETE a live reader blocks
the migration; a separate read-only SQLite connection must fail while the
exclusive writer owns the database. Recheck path/device/inode, DDL, page
footprint, WAL and actual free space at each fence. Conservative policy:
2 GiB reserve plus eight measured index/table footprints and twice the
existing sidecar bytes on each relevant filesystem. This is a selected
reserve policy, not physical measured peak. Same transaction creates and
verifies native search indexes before dropping exact retired indexes; no
table/row deletion, no runtime rollback. Failure is HOLD and no startup.

The precise old cold recovery test bytes remain source-bound historical
control input (never collected by application discovery) because removing
them violated the exact control inventory. Its executable legacy helper
remains absent. Native historical custody tests verify byte/inode/mtime,
tamper rejection and no SQLite access.

CI fixture RCA: synthetic prior-plan Git mock erroneously returned previous
JSON for historical blob reads. Separate exact synthetic blob fixture and
two-sided selector byte pins; the real source guard remains unchanged.
Bridge-focused two regression cases passed. Control history verified in
separate checkout; current full suite still requires a green quorum.
No Predeploy, Deploy, provider access, production mutation or resize.
