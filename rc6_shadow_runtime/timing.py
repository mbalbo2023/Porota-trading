"""Generation liveness budget; never changes quote or entry freshness gates."""
import math

from rc6_observation_clock import POLL_SECONDS
SOURCE_MAX_AGE_SECONDS = 120  # Existing runtime useful-observation ceiling.
PUBLICATION_HISTORY_FILE = 'publication-history.json'
PUBLICATION_HISTORY_SCHEMA = 'rc6.publication-history.v1'
PUBLICATION_HISTORY_LIMIT = 16
PUBLICATION_COORDINATES = ('generation_id', 'sequence', 'manifest_sha256')


def generation_budget(status):
    timing = status.get('generation_timing') if isinstance(status,dict) else None
    if not isinstance(timing,dict):
        return POLL_SECONDS, 'CADENCE_UNVERIFIED_LEGACY_CUT'
    elapsed = timing.get('tick_seconds')
    if (timing.get('poll_seconds') != POLL_SECONDS or type(elapsed) not in (int,float)
            or not math.isfinite(elapsed) or elapsed < 0):
        return POLL_SECONDS, 'CADENCE_MEASUREMENT_INVALID'
    # A cut spans compute + sleep. Two cycles detect absent progress; the
    # source ceiling prevents a slow tick granting unbounded apparent freshness.
    return min(SOURCE_MAX_AGE_SECONDS,2*(POLL_SECONDS+elapsed)), 'TWO_MEASURED_CYCLES_SOURCE_CAPPED'
