"""OFFHOST only: inspect the immutable Predeploy image archive, no docker start/network.
The report separates Git files, image logical paths and repeated layer payload.
Static reachability is review evidence, NEVER deletion authorization.
"""
from __future__ import annotations
import argparse
import ast
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile

APP = "app/"
DEPS = "usr/local/lib/python3.12/site-packages/"
MAX_FILES = 800_000

def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])

def required(condition, reason):
    if not condition:
        raise ValueError(reason)

def group(path):
    if path.startswith("tests/fixtures/archive/"):
        return "ARCHIVE_SDK_QA"
    if path.startswith("tests/") or ("/" not in path and path.startswith("test_")):
        return "QA_AND_SYNTHETIC_REPLAY"
    if path.startswith((".github/", ".agents/")):
        return "CI_CONTROL"
    if path.startswith(("docs/audit/", "docs/evidence/")):
        return "DATED_REFERENCE_OR_EVIDENCE"
    if path.startswith("docs/") or path.endswith(".md"):
        return "DOCUMENTATION"
    if path.startswith(("ops/policy/", "ops/state/")):
        return "RELEASE_POLICY_OR_STATE"
    if path.startswith(("scripts/", "systemd/", "ops/systemd/")) or path.endswith((".sh", ".service", ".timer")):
        return "DEPLOY_HOST_CONTROL"
    if path.endswith((".py", ".so", ".c", ".h")):
        return "SOURCE_CANDIDATE"
    return "CONFIG_COMPLEMENT_OR_OTHER"

def summarize(rows):
    value = defaultdict(lambda: {"files": 0, "bytes": 0})
    for row in rows:
        v = value[row["category"]]
        v["files"] += 1
        v["bytes"] += row["bytes"]
    return dict(value)

def canonical_name(raw):
    p = PurePosixPath(raw)
    required(not p.is_absolute() and ".." not in p.parts, "UNSAFE_ARCHIVE_NAME")
    return str(p)

def digest_stream(stream, size):
    a, b = hashlib.sha256(), hashlib.sha1()
    b.update(f"blob {size}\0".encode())
    count = 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        a.update(chunk)
        b.update(chunk)
        count += len(chunk)
    required(count == size, "LAYER_MEMBER_SIZE")
    return a.hexdigest(), b.hexdigest()

def scope(name):
    for prefix in (APP, DEPS):
        if name.startswith(prefix) or name == prefix[:-1]:
            return prefix
    # Whiteouts can erase entire trees declared from their parent.
    if name in {".wh.app", "usr/local/lib/python3.12/.wh.site-packages"}:
        return APP if name == ".wh.app" else DEPS
    return None

def image_inventory(path, image_id):
    with tarfile.open(path, "r:*") as outer:
        members = outer.getmembers()
        by_name = {canonical_name(m.name): m for m in members}
        required(len(by_name) == len(members), "DUPLICATE_OUTER_MEMBERS")
        def read_json(name):
            member = by_name[canonical_name(name)]
            required(member.isfile() and member.size <= 8 * 1024 * 1024, "IMAGE_JSON_MEMBER")
            return json.loads(outer.extractfile(member).read())
        manifest = read_json("manifest.json")
        required(isinstance(manifest, list) and len(manifest) == 1, "IMAGE_MANIFEST_SCOPE")
        image = manifest[0]
        config_member = by_name[canonical_name(image["Config"])]
        required(config_member.isfile() and config_member.size <= 8 * 1024 * 1024, "IMAGE_CONFIG_MEMBER")
        raw_config = outer.extractfile(config_member).read()
        required("sha256:" + hashlib.sha256(raw_config).hexdigest() == image_id, "IMAGE_ID_MISMATCH")
        config = json.loads(raw_config)
        layers = [canonical_name(n) for n in image["Layers"]]
        diff_ids = config["rootfs"]["diff_ids"]
        required(isinstance(diff_ids, list) and all(isinstance(v, str) and
                 re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in diff_ids),
                 "IMAGE_DIFF_ID_FORMAT")
        counts = f"layers={len(layers)} unique_members={len(set(layers))} diff_ids={len(diff_ids)}"
        required(len(layers) == len(diff_ids), "IMAGE_LAYER_SCOPE: " + counts)
        # Docker may reference an identical immutable layer archive multiple
        # times. It is stored once, but each reference contributes a diff ID
        # and must be applied at its own position in rootfs/history.
        diff_by_member = {}
        for member, diff_id in zip(layers, diff_ids):
            required(member in by_name, "IMAGE_LAYER_MEMBER_MISSING: " + counts)
            required(diff_by_member.setdefault(member, diff_id) == diff_id,
                     "IMAGE_REPEATED_LAYER_DIFF_ID_CONFLICT: " + counts)
        history = [h for h in config.get("history", []) if not h.get("empty_layer")]
        required(len(history) == len(layers),
                 "IMAGE_HISTORY_LAYER_SCOPE: " + counts + f" history_nonempty={len(history)}")
        # Scan in archive-offset order to avoid decompressing the outer gzip
        # separately for each layer. Apply the results in canonical layer order.
        scans = {}
        members_seen = 0
        for name in sorted(set(layers), key=lambda n: by_name[n].offset_data):
            outer_member = by_name[name]
            required(outer_member.isfile(), "IMAGE_LAYER_NOT_REGULAR")
            changes = []
            with tarfile.open(fileobj=outer.extractfile(outer_member), mode="r|*") as layer:
                for m in layer:
                    members_seen += 1
                    required(members_seen <= MAX_FILES, "IMAGE_MEMBER_BUDGET")
                    n = canonical_name(m.name)
                    base = PurePosixPath(n).name
                    included = scope(n)
                    # Whiteouts under app/site-packages and their ancestors.
                    if base.startswith(".wh."):
                        parent = PurePosixPath(n).parent
                        if base == ".wh..wh..opq":
                            target = str(parent)
                            if included or any(target == "." or x.rstrip("/").startswith(target + "/") for x in (APP, DEPS)):
                                changes.append({"name": target, "kind": "opaque"})
                        else:
                            target = str(parent / base[4:])
                            if included or any(x.rstrip("/") == target or x.startswith(target + "/") for x in (APP, DEPS)):
                                changes.append({"name": target, "kind": "whiteout"})
                        continue
                    if not included:
                        continue
                    if m.isdir():
                        changes.append({"name": n, "kind": "directory"})
                        continue
                    row = {"name": n, "bytes": 0, "uid": m.uid, "gid": m.gid, "mode": m.mode}
                    if m.isfile():
                        row.update(kind="regular", bytes=m.size)
                        if included == APP:
                            row["sha256"], row["git_blob"] = digest_stream(layer.extractfile(m), m.size)
                    elif m.islnk():
                        row.update(kind="hardlink", target=canonical_name(m.linkname))
                    elif m.issym():
                        row.update(kind="symlink", target=m.linkname)
                    else:
                        row.update(kind="other")
                    changes.append(row)
            scans[name] = changes
        final = {}
        directories = set()
        layer_rows = []
        duplicate_per_path = Counter()
        def remove(target, descendants_only=False):
            for p in tuple(final):
                if p.startswith(target + "/") or (not descendants_only and p == target):
                    final.pop(p, None)
            for p in tuple(directories):
                if p.startswith(target + "/") or (not descendants_only and p == target):
                    directories.discard(p)
        remaining = Counter(layers)
        seen_layer_blobs = set()
        for i, name in enumerate(layers):
            reused_layer_blob = name in seen_layer_blobs
            seen_layer_blobs.add(name)
            changes = scans[name]
            remaining[name] -= 1
            if not remaining[name]:
                scans.pop(name)
            cmd = history[i].get("created_by", "")
            label = ("RECURSIVE_CHOWN" if "chown -R" in cmd else
                     "COPY" if re.search(r"\bCOPY\b", cmd) else "OTHER")
            metrics = Counter()
            # OCI whiteouts affect previous layers; same-layer additions win.
            for row in changes:
                if row["kind"] in ("whiteout", "opaque"):
                    metrics["whiteout_events"] += 1
                    remove(row["name"], descendants_only=row["kind"] == "opaque")
            for row in changes:
                p, kind = row["name"], row["kind"]
                if kind in ("whiteout", "opaque"):
                    continue
                if kind == "directory":
                    if p in final:
                        remove(p)
                    directories.add(p)
                    continue
                if p.startswith(APP) and kind == "regular":
                    metrics["app_regular_bytes_in_layer"] += row["bytes"]
                    metrics["app_regular_files_in_layer"] += 1
                    prior = final.get(p)
                    if prior and prior.get("sha256") == row["sha256"]:
                        metrics["identical_path_payload_bytes"] += row["bytes"]
                        metrics["identical_path_payload_files"] += 1
                        duplicate_per_path[p[len(APP):]] += row["bytes"]
                        if not reused_layer_blob:
                            metrics["identical_path_distinct_blob_bytes"] += row["bytes"]
                        if (prior.get("uid"), prior.get("gid")) != (row["uid"], row["gid"]):
                            metrics["identical_payload_owner_changed_bytes"] += row["bytes"]
                # A known directory replacement may remove a subtree.
                # Ordinary file insertion is O(path depth), not O(image files).
                if p in directories:
                    remove(p)
                else:
                    final.pop(p, None)
                parent = PurePosixPath(p).parent
                while str(parent) not in (".", ""):
                    directories.add(str(parent))
                    parent = parent.parent
                final[p] = row
            layer_rows.append({"index": i, "kind": label,
                               "archive_member_bytes": by_name[name].size,
                               "archive_member_unique_bytes": 0 if reused_layer_blob else by_name[name].size,
                               "reused_layer_blob": reused_layer_blob, **metrics})
        app, deps = [], []
        for p, body in sorted(final.items()):
            prefix = scope(p)
            if prefix not in (APP, DEPS) or not p.startswith(prefix):
                continue
            rel = p[len(prefix):]
            row = {k: v for k, v in body.items() if k not in ("name", "target")}
            row["path"] = rel
            row["category"] = group(rel) if prefix == APP else "SITE_PACKAGES"
            # Count regular payload bytes, not fictitious duplicate hardlink allocations.
            (app if prefix == APP else deps).append(row)
        return app, deps, layer_rows, duplicate_per_path

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--image-archive", required=True, type=Path)
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    a = parser.parse_args()
    root = a.repo_root.resolve()
    required(git(root, "rev-parse", "HEAD").decode().strip() == a.sha, "CHECKOUT_SHA")
    required(git(root, "rev-parse", "HEAD^{tree}").decode().strip() == a.tree, "CHECKOUT_TREE")
    required(not git(root, "status", "--porcelain", "--untracked-files=normal"), "CHECKOUT_DIRTY")
    with a.image_archive.open("rb") as f:
        required(hashlib.file_digest(f, "sha256").hexdigest() == a.archive_sha256, "IMAGE_ARCHIVE_DIGEST")
    sys.path.insert(0, str(root))
    from scripts.porota_validate_deploy_artifact import (is_runtime_relevant, python_source_provenance,
        PAPER_IMAGE_ENTRYPOINTS, active_host_python_services, git_tracked_python_files)
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths
    source = []
    for item in git(root, "ls-tree", "-rlz", "--full-tree", a.sha).split(b"\0"):
        if not item:
            continue
        header, name = item.split(b"\t", 1)
        mode, kind, sha, size = header.decode().split()
        path = name.decode()
        source.append({"path": path, "mode": mode, "kind": kind, "git_blob": sha,
                       "bytes": int(size) if size != "-" else 0, "category": group(path),
                       "bundle_expected": is_runtime_relevant(path)})
    bundle = set(select_bundle_paths([r["path"] for r in source]))
    for row in source:
        row["bundle_expected"] = row["path"] in bundle
    app, deps, layers, duplicate_path = image_inventory(a.image_archive, a.image_id)
    image_by_path = {row["path"]: row for row in app}
    source_by_path = {row["path"]: row for row in source}
    for row in source:
        image = image_by_path.get(row["path"])
        row["image_membership"] = ("OMITTED" if image is None else "EXACT_GIT_BYTES"
                                   if image.get("git_blob") == row["git_blob"] else "IMAGE_BYTES_OR_KIND_DIFFER")
    for row in app:
        row["tracked"] = row["path"] in source_by_path
    # Canonical declared reachability, not guessed runtime work.
    reachability = python_source_provenance(root, git_tracked_python_files(root),
        entrypoints=PAPER_IMAGE_ENTRYPOINTS, host_services=active_host_python_services(root))
    classifications = Counter(row["classification"] for row in reachability["sources"])
    for row in reachability["sources"]:
        f = source_by_path[row["path"]]
        row["bytes"] = f["bytes"]
        row["image_membership"] = f["image_membership"]
        # Physical lines and AST decision nodes are descriptive complexity
        # proxies, not a cyclomatic score or a justification to delete.
        if f["mode"] in ("100644", "100755"):
            try:
                txt = (root / row["path"]).read_text(encoding="utf-8")
                tree = ast.parse(txt)
                row["physical_lines"] = len(txt.splitlines())
                row["definitions"] = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in ast.walk(tree))
                row["decision_nodes"] = sum(isinstance(n, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.Match)) for n in ast.walk(tree))
            except (ValueError, SyntaxError, UnicodeDecodeError):
                row["complexity"] = "UNVERIFIED"
    identical = defaultdict(list)
    for row in app:
        if row.get("sha256") and row["bytes"]:
            identical[row["sha256"]].append(row)
    duplicate_groups = [{"sha256": key, "paths": [r["path"] for r in rows],
                         "repeated_logical_bytes": (len(rows)-1)*rows[0]["bytes"]}
                        for key, rows in identical.items() if len(rows)>1]
    duplicate_groups.sort(key=lambda row: -row["repeated_logical_bytes"])
    runtime_missing = [r["path"] for r in source if r["bundle_expected"] and r["image_membership"] != "EXACT_GIT_BYTES"]
    report = {
        "schema": "rc6.file-inventory-offhost.v1", "source_sha": a.sha, "source_tree": a.tree,
        "image_id": a.image_id, "image_archive_sha256": a.archive_sha256,
        "scope": "IMMUTABLE_IMAGE_OFFHOST_NO_PROCESS_NO_PROVIDER_ACCESS",
        "repo": summarize(source), "image_app": summarize(app), "image_site_packages": summarize(deps),
        "site_package_dist_info": sorted({r["path"].split("/")[0] for r in deps if r["path"].split("/")[0].endswith(".dist-info")}),
        "runtime_bundle_inputs_missing_or_different": runtime_missing,
        "source_files": source, "image_app_files": app,
        "image_layers": layers, "image_layer_reference_count": len(layers),
        "image_unique_layer_blob_count": sum(not row["reused_layer_blob"] for row in layers),
        "same_path_repeated_layer_payload_bytes": sum(duplicate_path.values()),
        "same_path_distinct_layer_blob_payload_bytes": sum(row.get("identical_path_distinct_blob_bytes", 0) for row in layers),
        "same_path_repeated_layer_payload": dict(duplicate_path.most_common()),
        "identical_content_different_path_groups": duplicate_groups,
        "declared_python_reachability_counts": dict(classifications), "declared_python_reachability": reachability,
        "limitations": ["layer bytes are uncompressed member payload/logical sizes, not physical Docker disk usage",
                        "repeated layer references are applied logically each time; archive_member_unique_bytes excludes reused blobs",
                        "hardlinks have zero payload bytes; no disk allocation inference",
                        "reachability is declared wiring, not observed process loads or removal authority",
                        "legacy evidence, conditional import paths and host policies remain protected"],
    }
    a.output.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2)+"\n")
    print(json.dumps({k: report[k] for k in ("source_sha", "image_id", "repo", "image_app", "image_site_packages",
        "same_path_repeated_layer_payload_bytes", "declared_python_reachability_counts")}, sort_keys=True))
if __name__ == "__main__":
    main()
