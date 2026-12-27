"""Historical SHADOW import path for the neutral source-evidence contract.

No provider is opened here. Each producer consumes the same pure precedence,
clock and conflict policy from its actual domain owner; this is compatibility
for earlier readers, not SHADOW authority over PAPER.
"""
from rc6_source_authority_contract import (
    Mapping, math, digest, stamp, VERSION, PRIMARY_SOURCES, NATIVE_TIMES,
    RECEIPT_TIMES, MAX_FIELD_EVIDENCE, source_rank, authority, native_time,
    receipt_time, resolve_field, _time, _same,
)
