"""Exact active PAPER canonical JSON without whole-document string copies."""
import copy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
from unittest.mock import patch

import pytest

from rc6_json_codec import canonical_ascii_chunks, streamed_digest


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)


@pytest.mark.parametrize('payload', [
    {}, {'checkpoint_sha256': 'old'},
    {'á': ['漢字', '😀', '\\', '\n', -0.0, 1.25, True, 1, None]},
    {'nested': {'checkpoint_sha256': 'this nested field stays in the hash'}},
    {'decimal': Decimal('1.230'), 'clock': datetime(2026, 10, 17, tzinfo=timezone.utc)},
    {'rows': [{'key': str(n), 'value': 'á😀' * 30} for n in range(600)]},
    {'checkpoint_sha256': {'invalid': 'still measured exactly'}, 'n': [1, 2]},
    {'tuple': (1, 2), 'keys': {1: 'numeric', 2: 'still numeric'}},
])
def test_active_canonical_bytes_and_digest_are_exact(payload):
    before = copy.deepcopy(payload)
    expected = canonical(payload).encode()
    assert b"".join(canonical_ascii_chunks(payload)) == expected
    assert streamed_digest(payload) == hashlib.sha256(expected).hexdigest()
    assert payload == before


def test_every_call_hashes_actual_current_values_without_memo():
    payload = {'nested': {'rows': ['one']}}
    first = streamed_digest(payload)
    payload['nested']['rows'][0] = 'two'
    second = streamed_digest(payload)
    assert second != first
    assert second == hashlib.sha256(canonical(payload).encode()).hexdigest()


@pytest.mark.parametrize('bad', [math.nan, math.inf, -math.inf])
def test_nonfinite_values_still_fail_closed(bad):
    with pytest.raises(ValueError):
        streamed_digest({'bad': bad})


def test_circular_values_still_fail_closed():
    payload = {'rows': []}
    payload['rows'].append(payload)
    with pytest.raises(ValueError, match='Circular reference'):
        streamed_digest(payload)


def test_active_codec_never_passes_a_large_tree_to_the_c_encoder():
    original = json.JSONEncoder.encode
    calls = []
    def bounded(self, value):
        result = original(self, value)
        calls.append(len(result.encode()))
        assert calls[-1] <= 65536
        return result
    # Broad top-level maps and two retained sessions reproduce the copied
    # checkpoint working set without changing any production capacity limit.
    value = {'reaches': {str(n): {'session': str(n % 2), 'identity': ['á', 'CEDEARS', 'A-24HS', 'USD', 'BYMA'],
                               'stages': {'CATALOG_READY': '2026-10-17T10:00:00+00:00'}} for n in range(2000)}}
    with patch.object(json.JSONEncoder, 'encode', bounded):
        measured = streamed_digest(value)
        raw = b"".join(canonical_ascii_chunks(value))
    assert len(raw) > 100000
    assert measured == hashlib.sha256(raw).hexdigest()
    assert calls and max(calls) <= 65536
