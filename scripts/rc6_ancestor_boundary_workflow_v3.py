"""Fixed V3 admit -> independent refresh -> consume/observe launcher.

No dispatcher, no external parameters. Every failure is a categorical HOLD;
private proof packet is runner-local, exclusive, mode 0600, and single-use.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

from scripts import rc6_ancestor_boundary_authority_v3 as authority
from scripts import rc6_ancestor_boundary_admission_v3 as admission

CONTROL_DIR = ".rc6-ancestor-boundary-v3-control"
ADMIT_ENV = "RC6_ANCESTOR_BOUNDARY_V3_ADMIT_PROOF"
ADMIT_HOLD = "rc6-ancestor-boundary-v3-admit-hold.json"
RECEIPT = "rc6-ancestor-boundary-v3-proof.json"
PRIVATE = "rc6-ancestor-boundary-v3-private-admission.json"
MAX_PRIVATE = 32768


def need(ok):
    if not ok:
        raise ValueError("V3_BOUNDARY_LAUNCHER_UNVERIFIED")


def runner_temp():
    p = Path(os.environ["RUNNER_TEMP"])
    need(p.is_absolute() and p.is_dir() and p.resolve(strict=True) == p)
    return p


def write_private(p, raw):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_PRIVATE)
    fd = os.open(p, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(),0o600)
        f.write(raw)


def unique_pairs(items):
    row = {}
    for key, value in items:
        need(key not in row)
        row[key] = value
    return row


def reject_constant(_):
    raise ValueError("V3_BOUNDARY_LAUNCHER_UNVERIFIED")


def read_private(p):
    fd = os.open(p, os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW|os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        m = os.fstat(f.fileno())
        need(stat.S_ISREG(m.st_mode) and m.st_uid == os.getuid() and
             stat.S_IMODE(m.st_mode) == 0o600 and m.st_nlink == 1 and
             0 < m.st_size <= MAX_PRIVATE)
        raw = f.read(MAX_PRIVATE+1)
        need(len(raw) == m.st_size)
    named = p.lstat()
    need((named.st_dev,named.st_ino,named.st_size,named.st_mode,named.st_uid,named.st_nlink) ==
         (m.st_dev,m.st_ino,m.st_size,m.st_mode,m.st_uid,m.st_nlink))
    value = json.loads(raw, object_pairs_hook=unique_pairs,parse_constant=reject_constant)
    need(raw == admission.canonical(value))
    return value


def consume_private(p):
    # Cleanup independent of parser/read failure. No host if unlink fails.
    try:
        return read_private(p)
    finally:
        p.unlink(missing_ok=True)


def emit_digest(path, runner_directory, proof):
    need(authority.hex_digest(proof))
    p = Path(path)
    need(p.is_absolute() and p.parent.resolve(strict=True) == p.parent and
         p.is_relative_to(runner_directory))
    fd = os.open(p, os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    with os.fdopen(fd, "ab") as f:
        m = os.fstat(f.fileno())
        need(stat.S_ISREG(m.st_mode) and m.st_uid == os.getuid() and m.st_nlink == 1)
        f.write(("proof="+proof+"\n").encode("ascii"))


def envelope(state, stage, coordinates, *, proof_digest=None, observation=None):
    source, tree, run = coordinates
    row = {"schema":"rc6.ancestor-boundary-launcher-receipt.v3", "role":authority.ROLE,
           "state":state, "stage":stage, "run_id":run,
           "control_source_sha":source, "control_source_tree":tree,
           **authority.UNVERIFIED_FIELDS, **{k:False for k in authority.FALSE_FIELDS}}
    if proof_digest is not None:
        need(authority.hex_digest(proof_digest))
        row["admission_proof_sha256"] = proof_digest
    if observation is not None:
        # Only the strict transport decoder's sanitized categorical receipt.
        row["observation"] = observation
    return row


def main(argv):
    stage = "RUNNER_CONTEXT"
    coordinates = None
    output = None
    private = None
    mode = None
    handoff_written = False
    handoff_consumed = False
    try:
        need(argv in (["admit"],["refresh"],["observe"]))
        mode = argv[0]
        repo = Path.cwd().resolve()
        need(repo.name == CONTROL_DIR)
        temp = runner_temp()
        private = temp/PRIVATE
        _, source, tree, run = authority.context(repo, mode)
        coordinates = (source,tree,run)
        output = temp/(ADMIT_HOLD if mode=="admit" else RECEIPT)
        if mode in ("admit","refresh"):
            stage = "SOURCE_AND_LEASE_CUSTODY"
            # Admit and refresh receive only read token, not any host alias.
            need(not any(os.environ.get(k) for k in admission.HOST_ALIASES))
            expected = os.environ.get(ADMIT_ENV) if mode=="refresh" else None
            need(mode!="admit" or not os.environ.get(ADMIT_ENV))
            proof = authority.authenticate_official(control_repository=repo, phase=mode,
                                                      expected_admit_digest=expected)
            raw = admission.canonical(proof)
            need(0<len(raw)<=MAX_PRIVATE)
            digest = authority.digest(proof)
            stage = "PRIVATE_PROOF"
            if mode == "admit":
                emit_digest(os.environ["GITHUB_OUTPUT"],temp,digest)
            else:
                need(expected == digest)
                write_private(private,raw)
                handoff_written = True
            return 0
        stage = "CREDENTIAL_SCOPE"
        need(not os.environ.get("GITHUB_TOKEN"))
        stage = "PRIVATE_PROOF"
        proof = consume_private(private)
        handoff_consumed = True
        expected = os.environ.get(ADMIT_ENV)
        need(authority.hex_digest(expected) and authority.digest(proof)==expected)
        stage = "SOURCE_AND_LEASE_BINDING"
        row = authority.sealed_row(repo)
        authority.verify_host_context(repo,row,proof,expected_admit_digest=expected)
        # acquire independently revalidates the sealed row/context before
        # constructing credentials or fixed source payload; no generic executor.
        stage = "FIXED_METADATA_TRANSPORT"
        observation = authority.acquire(control_repository=repo,row=row,proof=proof,
                                        expected_admit_digest=expected)
        stage = "WIRE"
        from scripts import rc6_ancestor_boundary_transport_v3 as transport
        state = observation.get("state")
        need(state in ("METADATA_BOUNDARY_MATCH_ONLY","HOLD"))
        rc = 0 if state=="METADATA_BOUNDARY_MATCH_ONLY" else 2
        need(transport.decode_wire(admission.canonical(observation),rc,
                                   allow_transport=True)==observation)
        stage = "RECEIPT_ARTIFACT"
        write_private(output,admission.canonical(envelope(state,stage,coordinates,
            proof_digest=expected,observation=observation)))
        return rc
    except BaseException:
        # Unexpected exceptions are not wire evidence; never print details.
        if coordinates is not None and output is not None:
            try:
                write_private(output,admission.canonical(envelope("HOLD",stage,coordinates)))
            except BaseException:
                pass
        print("ANCESTOR_BOUNDARY_V3=HOLD:"+stage)
        return 2
    finally:
        # On refresh errors, and on all observe exits, remove the runner-local
        # handoff independently even if earlier parsing/guard/transport failed.
        if private is not None and (mode=="observe" and not handoff_consumed
                                    or mode=="refresh" and not handoff_written):
            try:
                private.unlink(missing_ok=True)
            except BaseException:
                print("ANCESTOR_BOUNDARY_V3=HOLD:PRIVATE_CLEANUP")
                # Never return success if cleanup cannot be assured.
                return 2


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
