# RC6 #323 hosted package measurement — isolated trust-anchor RCA

## Evidence and boundaries

Protected main `9a6a9f424a74cc31948ca99d4d0a7a1ee7c793b8`, run
52205675073, job 161437488722, artifact 18014201773, ZIP SHA256
`90c33a333f43382a9fc6206a01f3e71ad59069c57a21f4e71c3e9f982375719a`.
Receipt exit 2: `HOSTED_TOOLCHAIN_KEYRING_PERMISSIONS`. The precise failed
stat predicate was not recorded; it is NO_VERIFICADO, not an inferred symlink
or writable owner. Runner keyring runtime trust remains NO_VERIFICADO.

Independent Ubuntu archive trust anchor, verified during this work:

- [Ubuntu published package size and SHA256](https://packages.ubuntu.com/noble/all/ubuntu-keyring/download).
- [Exact official archive object](https://archive.ubuntu.com/ubuntu/pool/main/u/ubuntu-keyring/ubuntu-keyring_2023.11.28.1_all.deb):
  package ubuntu-keyring 2023.11.28.1 all, 11,124 bytes, SHA256
  `36de43b15853ccae0028e9a767613770c704833f82586f28eb262f0311adb8a8`.
- Direct HTTPS download, no redirect, exact package bytes verified against
  published digest. `dpkg-deb --contents` showed the member
  `./usr/share/keyrings/ubuntu-archive-keyring.gpg`, regular root:root 0644,
  3,607 bytes; `dpkg-deb --fsys-tarfile` and exact member read verified SHA256
  `80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31`.
  Package parents observed as root:root directories 0755. No install or
  candidate executable run.

The official package contains the expected regular keyring, which is not
evidence that the provisioned runner object has those properties. Do not relax
that system-file policy or trust arbitrary symlink targets. Instead use only the
independently pinned exact package member for rootless authenticated archive
metadata, extracted as bytes (not as a path) into the private temporary directory
with O_EXCL/O_NOFOLLOW and mode 0400. No ambient proxy, redirect, candidate
package execution, system APT mutation, sudo, or fallback to runner-provisioned
keys. Exact archive origins, signed-by, strict APT update, valid-until/date,
SHA256+size and installed/archive equality remain mandatory. If the pinned
anchor does not verify current signed metadata, the result is BLOQUEADO.

The hosted run measures util-linux (unshare, setpriv), python3.12-minimal
(python3.12), openssh-client (ssh-keygen, required for subsequent local binding),
and the authenticated archive bubblewrap candidate (bwrap, not installed).
For every installed package, remeasure the version and installed binary bytes
at the end; package SHA256 and size are explicit in the receipt. The runner's
fixed lexical parent/keyring stat observations are bounded and sanitized, with
specific predicates, missing/error status, and no symlink target inspection.
They are diagnostic only, never a trust substitution and never used by APT.

`measurement_scope=PINNED_UBUNTU_ARCHIVE_METADATA_TOOLCHAIN_ONLY`,
`automatic_go=false`, `release_authority=false`. OBSERVED means only
authenticated archive metadata and byte comparison observed; does not assert
trusted runner keyring, canary sandbox, local binding, guest, credential,
release authority, or production deploy. The guarded hosted workflow must run
on its exact protected source commit; no selector/default changes here.

Regression tests use synthetic package/tar fixtures, wrong package/member
digest, ownership, mode, symlink, duplicate and missing metadata, runner
lexical observations, and receipt scope on success or failure. No live apt or
guest tests. Actual protected-run package versions/hashes remain NO_VERIFICADO
until the next authenticated artifact is obtained.
