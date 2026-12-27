# RC6 factual public snapshot health scope (2026-12-27)

Status: DESARROLLADO / verified off-host source regression; no physical validation.
Single-writer scope only (public BYMA snapshot consumer); option contracts are a
separate owner and are not included in this RCA.

- ERROR/RCA: health metadata on the observer's read-only capture retained the
  retired experimental mode label even after the public snapshot writer had
  moved out of the observer. The fact was a reference, not an authority or
  execution mode. This mislabeled valid provenance and risked coupling an
  independently supplied snapshot to obsolete mode handling.
- FIX: label this metadata `REFERENCE_ONLY` consistently for fresh, stale and
  absent snapshot diagnostics. Retain the existing freshness and single-writer
  behavior; the observer does not fetch or rewrite the payload.
- GUARD/TEST: `tests/test_rc6_public_snapshot_single_writer.py` verifies the
  canonical scope with actual observer consumption, no outbound fetch and
  unchanged snapshot bytes/mtime. Its three tests passed in the focused
  off-host run. This is a source regression, not a live snapshot receipt.
- LESSON: factual observations should identify a neutral authority scope and
  provenance, never inherit a retired execution mode. Keep negative/freshness
  evidence with the existing writer rather than create another source.

No production, provider calls, PPI Watch, deployment, database or order
changes were made.
