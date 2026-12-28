"""Active PAPER evidence: parser boundaries, integrity and bounded atomic publication."""
import gzip
import json
import zlib
import hashlib

import pytest

from rc6_paper_evidence_files import EvidenceFiles, EvidencePayloadLimit
from rc6_json_codec import canonical_ascii_chunks, streamed_digest


@pytest.mark.parametrize('block_size', [1, 2, 7, 31, 65536])
def test_incremental_json_matches_stdlib_across_all_token_boundaries(block_size):
    from rc6_json_stream_reader import _JSONBlocks, document_metadata_decoder
    payload = {'keys_order': {'b': 1, 'a': 2, 'unknown': 3},
               'values': [True, False, None, -0.0, -12.3e20, 1234567890123456789,
                          'é\x00\\"\ud800', ['nested', {'content': 'large'*20000}]],
               'items': [{'session': 's', 'strategy_id': 't', 'extra': i} for i in range(3)]}
    raw = json.dumps(payload, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()
    chunks = (raw[i:i+block_size] for i in range(0, len(raw), block_size))
    parsed = _JSONBlocks(chunks, document_metadata_decoder()).read()
    assert parsed == payload
    assert json.dumps(parsed, ensure_ascii=True, separators=(',', ':')) == raw.decode()


@pytest.mark.parametrize('raw', [b'{"a":1,}', b'[1,]', b'{"a":01}', b'12x', b'"unterminated', b'{"a":truefalse}'])
def test_incremental_json_rejects_invalid_or_trailing_tokens(raw):
    from rc6_json_stream_reader import _JSONBlocks, document_metadata_decoder
    with pytest.raises(ValueError):
        _JSONBlocks((raw[i:i+2] for i in range(0, len(raw), 2)), document_metadata_decoder()).read()


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-8-sig', 'utf-16', 'utf-32'])
def test_preopen_incremental_preserves_legacy_encoding_values_and_digest(tmp_path, encoding):
    payload = {'rows': [{'identity': ['É', 'ACCIONES', 'BYMA', 'ARS', '24HS'],
                        'metric': {'status': 'AVAILABLE', 'value': -0.0},
                        'text': 'ñ'*20000}]*4}
    envelope = {'payload': payload, 'digest': streamed_digest(payload)}
    raw = json.dumps(envelope, ensure_ascii=False, separators=(',', ':')).encode(encoding)
    with EvidenceFiles(tmp_path) as files:
        path = files.path('preopen-2026-10-05.json.gz')
        path.write_bytes(gzip.compress(raw))
        normal = files.read(path.name)
        compact = files.read(path.name, compact_preopen=True)
        assert normal == compact and streamed_digest(compact) == envelope['digest']
        assert compact['rows'][0]['metric'] is compact['rows'][1]['metric']
        envelope['payload']['rows'][0]['identity'][0] = 'ALTERED'
        path.write_bytes(gzip.compress(json.dumps(envelope, ensure_ascii=False).encode(encoding)))
        with pytest.raises(ValueError, match='DIGEST_MISMATCH'):
            files.read(path.name, compact_preopen=True)


@pytest.mark.parametrize("corruption", ["digest", "crc", "truncate", "payload"])
def test_corrupt_checkpoint_cannot_become_lazy_authority(tmp_path, corruption):
    # Current PAPER envelope, no withdrawn positional index or worker.
    name = "preopen-2026-10-05.json.gz"
    with EvidenceFiles(tmp_path) as files:
        files.write(name, {"rows": [{"value": 1, "status": "AVAILABLE"}]})
        path = files.path(name)
        blob = bytearray(path.read_bytes())
        if corruption == "crc":
            blob[-8] ^= 1
        elif corruption == "truncate":
            del blob[-8:]
        else:
            envelope = json.loads(gzip.decompress(blob))
            if corruption == "digest":
                envelope["digest"] = "0" * 64
            else:
                envelope["payload"]["rows"][0]["value"] = 2
            blob = gzip.compress(json.dumps(envelope).encode())
        path.write_bytes(blob)
        with pytest.raises((ValueError, OSError, EOFError, zlib.error)):
            files.read(name, compact_preopen=True)


def test_changed_source_closed_reader_and_failed_atomic_write(tmp_path):
    source = tmp_path / "paper.db"
    source.write_bytes(b"protected factual ledger")
    root = tmp_path / "evidence"
    name = "preopen-2026-10-05.json.gz"
    with EvidenceFiles(root, protected=(source,)) as files:
        files.write(name, {"value": "safe"})
        original = files.path(name).read_bytes()
        with pytest.raises(EvidencePayloadLimit) as failure:
            files.write(name, {"value": "x" * 1000}, payload_limit=100)
        assert failure.value.limit_bytes == 100 < failure.value.measured_bytes
        assert files.path(name).read_bytes() == original
        assert not list(root.glob("*.tmp"))
        files.maximum_bytes = 1
        with pytest.raises(ValueError, match="CAPACITY_REACHED"):
            files.write(name, {"value": "new"})
        assert files.path(name).read_bytes() == original
        assert not list(root.glob("*.tmp"))
        (root / "alias").symlink_to(source)
        with pytest.raises(ValueError, match="ALIAS_FORBIDDEN"):
            files.write("alias", {"value": "overwrite"})
        assert source.read_bytes() == b"protected factual ledger"


def test_batched_checkpoint_uses_actual_bounded_records_and_exact_utf8(monkeypatch):
    payload = {"rows": {f"{i:064x}": {"identity": ["é😀", "ACCIONES", "BYMA", "USD", "24HS"],
                                      "value": -0.0, "amount": "1.230",
                                      "stages": {"CATALOG_READY": True, "TRADEABLE": False}}
                        for i in range(1000)}}
    original = json.JSONEncoder.encode
    sizes = []
    def bounded(self, value):
        result = original(self, value)
        sizes.append(len(result.encode()))
        assert sizes[-1] <= 65536
        return result
    expected = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    with monkeypatch.context() as patch:
        patch.setattr(json.JSONEncoder, "encode", bounded)
        encoded = b"".join(canonical_ascii_chunks(payload, batch_records=True))
    assert encoded == expected
    assert streamed_digest(payload) == hashlib.sha256(expected).hexdigest()
    assert len(sizes) < 300
    payload["rows"]["0"*64]["amount"] = "1.231"
    assert streamed_digest(payload) != hashlib.sha256(expected).hexdigest()
    payload["rows"]["0"*64]["stages"]["TRADEABLE"] = float("nan")
    with pytest.raises(ValueError):
        streamed_digest(payload)
    payload["rows"]["0"*64]["stages"]["TRADEABLE"] = payload
    with pytest.raises(ValueError, match="Circular"):
        streamed_digest(payload)
