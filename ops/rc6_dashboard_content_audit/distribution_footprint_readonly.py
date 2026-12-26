"""READ_ONLY installed distribution RECORD and dependency graph audit.

Run against a frozen image OFFHOST, -B, --network none. No import of audited
packages, no external source, no writes. Output describes logical installed
bytes, not physical Docker disk allocation or process RSS.
"""
from __future__ import annotations
import argparse
import csv
import io
from collections import defaultdict, deque
import importlib.metadata
import json
from pathlib import Path
import stat
import sysconfig
from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def summarize(site, requirements):
    site = site.resolve(strict=True)
    installed = {}
    owned = defaultdict(set)
    sizes = {}
    for dist in importlib.metadata.distributions(path=[str(site)]):
        raw = dist.metadata.get("Name")
        if not raw:
            raise ValueError("DIST_NAME_MISSING")
        name = canonicalize_name(raw)
        if name in installed:
            raise ValueError("DIST_AMBIGUOUS:" + name)
        record = dist.read_text("RECORD")
        row = {"name": name, "version": dist.version, "logical_payload_bytes": 0,
               "record_regular_files": 0, "record_missing": 0, "record_external": 0,
               "record_nonregular": 0, "record_unavailable": record is None,
               "requires": []}
        # importlib.metadata.files can silently omit absent RECORD paths.
        # Read the actual wheel RECORD CSV instead, preserving missing counts.
        for record_row in csv.reader(io.StringIO(record or "")):
            if len(record_row) != 3 or not record_row[0] or "\0" in record_row[0]:
                raise ValueError("DIST_RECORD_MALFORMED:" + name)
            path = Path(dist.locate_file(record_row[0]))
            try:
                actual = path.resolve(strict=False)
                if not actual.is_relative_to(site):
                    row["record_external"] += 1
                    continue
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or actual != path:
                    row["record_nonregular"] += 1
                    continue
            except FileNotFoundError:
                row["record_missing"] += 1
                continue
            if name not in owned[actual]:
                owned[actual].add(name)
                sizes[actual] = info.st_size
                row["record_regular_files"] += 1
                row["logical_payload_bytes"] += info.st_size
        declared = [Requirement(value) for value in (dist.requires or ())]
        row["requires"] = [str(value) for value in declared]
        row["provides_extras"] = sorted(dist.metadata.get_all("Provides-Extra") or [])
        installed[name] = (row, declared)

    roots = []
    for line in requirements.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            roots.append(Requirement(line.split(" #", 1)[0]))
    closure = defaultdict(set)
    closure_parents = defaultdict(set)
    reverse_installed = defaultdict(list)
    missing = set()
    env = default_environment()
    # Reverse installed graph includes exact marker-satisfied base requirements
    # and separately identified optional extras; installed presence alone does
    # not prove the selected extra or active runtime import.
    for parent, (row, declared) in installed.items():
        for dependency in declared:
            target = canonicalize_name(dependency.name)
            if target not in installed:
                continue
            active_extras = [extra for extra in ("", *row["provides_extras"])
                             if dependency.marker is None or dependency.marker.evaluate({**env, "extra": extra})]
            if active_extras:
                reverse_installed[target].append({
                    "distribution": parent,
                    "requirement": str(dependency),
                    "base": "" in active_extras,
                    "optional_extras": sorted(x for x in active_extras if x),
                })
    # Track each root's extras and propagate exact declared extras through
    # Requires-Dist markers; no import reachability is inferred here.
    for root in roots:
        root_name = canonicalize_name(root.name)
        pending = deque([(root, "", None)])
        seen = set()
        while pending:
            req, parent_extra, parent = pending.popleft()
            if req.marker is not None and not req.marker.evaluate({**env, "extra": parent_extra}):
                continue
            name = canonicalize_name(req.name)
            if name not in installed:
                missing.add((root_name, name))
                continue
            closure[name].add(root_name)
            if parent is not None:
                closure_parents[name].add(parent)
            extras = frozenset({"", *req.extras})
            key = (name, extras)
            if key in seen:
                continue
            seen.add(key)
            for dependency in installed[name][1]:
                for extra in extras:
                    pending.append((dependency, extra, name))

    regular = {path: path.stat().st_size for path in site.rglob("*")
               if not path.is_symlink() and path.is_file() and path.resolve() == path}
    rows = []
    for name, (row, _) in installed.items():
        row["required_by_declared_roots"] = sorted(closure.get(name, ()))
        row["required_by_declared_root_closure_parents"] = sorted(closure_parents.get(name, ()))
        row["required_by_installed"] = sorted(reverse_installed[name], key=lambda item: (item["distribution"], item["requirement"]))
        rows.append(row)
    return {
        "schema": "rc6.distribution-footprint-readonly.v1",
        "site_packages": str(site),
        "distribution_count": len(rows),
        "site_regular_file_count": len(regular),
        "site_regular_logical_bytes": sum(regular.values()),
        "record_owned_unique_logical_bytes": sum(sizes.values()),
        "record_overlap_file_count": sum(len(names)>1 for names in owned.values()),
        "record_overlap_logical_bytes": sum(sizes[path] for path,names in owned.items() if len(names)>1),
        "record_duplicate_attribution_bytes": sum(sizes[path]*(len(names)-1) for path,names in owned.items()),
        "record_overlap_examples": [{"path": str(path.relative_to(site)), "distributions": sorted(names),
                                     "bytes": sizes[path]} for path,names in sorted(owned.items()) if len(names)>1][:100],
        "unowned_regular_file_count": len(set(regular)-set(owned)),
        "unowned_regular_logical_bytes": sum(size for path,size in regular.items() if path not in owned),
        "declared_roots": [str(item) for item in roots],
        "declared_closure_missing_distributions": sorted(missing),
        "installed_not_reached_by_declared_requirements": sorted(set(installed)-set(closure)),
        "distributions": sorted(rows, key=lambda row: (-row["logical_payload_bytes"], row["name"])),
        "scope": "LOGICAL_RECORD_BYTES_NOT_RUNTIME_IMPORT_AUTHORITY",
        "real_orders_sent": 0,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--site", type=Path, default=Path(sysconfig.get_paths()["purelib"]))
    p.add_argument("--requirements",type=Path,default=Path("/app/requirements.txt"))
    args=p.parse_args()
    print(json.dumps(summarize(args.site,args.requirements),sort_keys=True,separators=(",",":")))


if __name__=="__main__":
    main()
