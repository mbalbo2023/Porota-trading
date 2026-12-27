"""Reference-only inventory state; never an executable/PAPER-ready status.

The historical on-disk spelling is accepted solely when reading prior receipts.
A current catalog writer or derived candidate publication always uses the new
state. No database migration or historical receipt rewrite occurs on read.
"""
OBSERVED_REFERENCE = "OBSERVED_REFERENCE"
_HISTORICAL_REFERENCE = "OBSERVED_SHADOW"
OBSERVATION_READ_STATES = (OBSERVED_REFERENCE, _HISTORICAL_REFERENCE)
CURRENT_REFERENCE_READ_STATES = ("AVAILABLE", *OBSERVATION_READ_STATES)
REFERENCE_READ_STATES = ("AVAILABLE", "STALE", *OBSERVATION_READ_STATES)


def is_observed_reference(status):
    return status in OBSERVATION_READ_STATES


def reference_status_for_publication(status):
    return OBSERVED_REFERENCE if is_observed_reference(status) else status
