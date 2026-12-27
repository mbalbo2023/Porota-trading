#!/usr/bin/env python3
"""Classify exact GitHub head snapshots for review; never delete or authorize deletion.

Ancestry is evaluated against an exact main commit in a complete local Git DAG.
Text search is conservative (literal substring, including URL/ref prefixes), not
proof that consumers, historical links, reruns, environments or leases are absent.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

SHA = re.compile(r"[0-9a-f]{40}\Z")


class BranchReviewHold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise BranchReviewHold(reason)


def strict_json(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "OPEN_PR_SNAPSHOT_DUPLICATE_KEY")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique_pairs)


def git(root, *args, allow_empty=False):
    result = subprocess.run(["git", "--no-replace-objects", *args], cwd=root,
                            capture_output=True, timeout=120, check=False)
    require(result.returncode == 0 or (allow_empty and result.returncode == 1),
            "GIT_PROOF_UNAVAILABLE")
    return result.stdout


def parse_heads(root, raw):
    heads = {}
    require(0 < len(raw) <= 32 * 1024 * 1024, "HEAD_SNAPSHOT_SIZE")
    for row in raw.decode("utf-8", "strict").splitlines():
        fields = row.split("\t")
        require(len(fields) == 2 and SHA.fullmatch(fields[0]) and fields[0] != "0" * 40
                and fields[1].startswith("refs/heads/"), "HEAD_ROW_INVALID")
        sha, ref = fields
        name = ref.removeprefix("refs/heads/")
        require(bool(name) and name not in heads, "HEAD_DUPLICATE_OR_EMPTY")
        # Reuse Git's exact ref grammar; no ref is evaluated as a revision.
        git(root, "check-ref-format", ref)
        heads[name] = sha
    require("main" in heads, "MAIN_HEAD_MISSING")
    return heads


def protected_refs(heads, prs):
    require(isinstance(prs, list), "OPEN_PR_SNAPSHOT_INVALID")
    pinned = {"main"}
    seen = set()
    for pr in prs:
        require(isinstance(pr, dict) and type(pr.get("number")) is int and pr["number"] > 0
                and pr["number"] not in seen, "OPEN_PR_IDENTITY_INVALID")
        seen.add(pr["number"])
        head, base, sha = (pr.get(k) for k in ("head", "base", "head_sha"))
        require(all(isinstance(x, str) for x in (head, base, sha)) and head in heads
                and base in heads and heads[head] == sha, "OPEN_PR_HEAD_BASE_MISMATCH")
        pinned.update((head, base))
    return pinned


def classify(root, raw, prs, main, candidate):
    root = Path(root).resolve()
    require(all(isinstance(x, str) and SHA.fullmatch(x) for x in (main, candidate)), "COMMIT_ID_INVALID")
    require(git(root, "rev-parse", "--is-shallow-repository").strip() == b"false", "SHALLOW_DAG")
    grafts = Path(git(root, "rev-parse", "--git-path", "info/grafts").decode().strip())
    require(not (root / grafts).exists(), "GRAFTED_DAG")
    heads = parse_heads(root, raw)
    require(heads["main"] == main, "MAIN_SNAPSHOT_MISMATCH")
    for rev in {main, candidate}:
        require(git(root, "cat-file", "-t", rev).strip() == b"commit", "COMMIT_OBJECT_INVALID")
    pinned = protected_refs(heads, prs)
    ancestors = set(git(root, "rev-list", main).decode("ascii").splitlines())
    candidates = {name for name, sha in heads.items() if sha in ancestors and name not in pinned}
    names = defaultdict(set)
    encoded = [(name, name.encode("utf-8")) for name in candidates]
    if encoded:
        with tempfile.NamedTemporaryFile("wb") as patterns:
            patterns.write(b"\n".join(data for _, data in encoded))
            patterns.flush()
            for rev in {main, candidate}:
                for line in git(root, "grep", "-I", "-n", "-F", "-f", patterns.name,
                                rev, "--", allow_empty=True).splitlines():
                    fields = line.split(b":", 3)
                    require(len(fields) == 4, "GREP_RESULT_UNPARSEABLE")
                    path = fields[1].decode("utf-8", "strict")
                    for name, needle in encoded:
                        if needle in fields[3]:
                            names[name].add(path)
    rows = []
    for name, sha in sorted(heads.items()):
        if name in pinned:
            status = "RETAIN_MAIN_OR_OPEN_PR"
        elif sha not in ancestors:
            status = "REVIEW_NO_LOCAL_ANCESTRY_PROOF"
        elif names[name]:
            status = "REVIEW_MERGED_WITH_TRACKED_REFERENCE"
        else:
            status = "REVIEW_MERGED_NO_LITERAL_TRACKED_REFERENCE"
        rows.append(dict(ref=name, sha=sha, status=status, tracked_ref_paths=sorted(names[name])))
    summary = dict(main=main, local_candidate=candidate, snapshot_sha256=hashlib.sha256(raw).hexdigest(),
                   counts=dict(Counter(row["status"] for row in rows)),
                   main_ancestor_count=sum(sha in ancestors for sha in heads.values()),
                   retain_pinned=len(pinned), DELETE_SAFE=0,
                   state="READ_ONLY_REVIEW_NO_DELETION_AUTHORITY",
                   unverified=["external consumers", "closed PR and historical evidence links", "encoded/templated references",
                               "rulesets/environments/reruns/dispatch", "ownership/physical release custody"])
    return summary, rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--heads", type=Path, required=True)
    parser.add_argument("--open-prs", type=Path, required=True)
    parser.add_argument("--main", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--rows", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        summary, rows = classify(args.repo_root, args.heads.read_bytes(), strict_json(args.open_prs.read_bytes()),
                                 args.main, args.candidate)
        # Exclusive creation prevents clobbering a previous snapshot report.
        with args.rows.open("x", encoding="utf-8") as out:
            json.dump(rows, out, ensure_ascii=True, indent=2)
            out.write("\n")
        print(json.dumps(summary, sort_keys=True))
    except (BranchReviewHold, OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc) if isinstance(exc, BranchReviewHold) else "BRANCH_REVIEW_INPUT_UNVERIFIED")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
