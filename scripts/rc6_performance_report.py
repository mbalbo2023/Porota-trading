#!/usr/bin/env python3
"""Export a bounded historical archive view to a new file, never runtime status."""
import argparse
import os
import tempfile
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rc6_performance.common import canonical
from rc6_performance.report import evidence_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink():
        raise ValueError("REPORT_OUTPUT_MUST_BE_NEW")
    base, output = args.evidence.resolve(), args.out.resolve()
    if output.parent == base.parent:
        reserved = {base.name + suffix for suffix in ("-wal", "-shm", "-journal",
                    ".segments.json", ".segments.lock", ".latest.json")}
        if output.name in reserved or output.name.startswith(base.name + ".segment."):
            raise ValueError("REPORT_CANNOT_OVERWRITE_ARCHIVE_COORDINATES")
    report = evidence_report(args.evidence)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Publish only to a new pathname; no archive, prior export, or concurrent
    # output can be overwritten. The historical ledger is never modified.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                     dir=args.out.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(canonical(report)+"\n")
            file.flush()
            os.fsync(file.fileno())
            os.link(temporary, args.out)
        finally:
            temporary.unlink(missing_ok=True)
    print(canonical({"mode": report["mode"], "selection": report["selection"],
                     "economic_edge_validated": False}))


if __name__ == "__main__":
    main()
