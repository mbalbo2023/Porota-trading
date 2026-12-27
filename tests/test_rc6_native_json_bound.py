"""Native sizing is bounded; actual canonical values remain stdlib authority."""
import hashlib
import json
import subprocess
import pytest

import rc6_json_codec as codec
from tests.rc6_native_storage import native_storage


@pytest.fixture(scope="module")
def native(tmp_path_factory):
    return native_storage(tmp_path_factory.mktemp("native-bound"))


def test_native_predicate_matches_python_at_size_node_and_width_edges(native):
    cases = ['x'*n for n in (0,65532,65533,65534,65535,65536)]
    cases += ['😀'*n for n in (5460,5461,5462)]
    cases += [[None]*n for n in (0,255,256,257)]
    cases += [{str(n):None for n in range(width)} for width in (255,256,257)]
    full={str(n):[None]*255 for n in range(16)}
    cases += [full, {**full,'15':[None]*254}, object(), {'nested':[True, None, -0.0, 'á']}]
    for value in cases:
        assert native.is_small(value, codec.FrozenJSONDict, 65536, 4096) == codec._small_json_tree_python(value)
    assert set(n for n in dir(native) if not n.startswith('__')) == {"is_small"}


def test_actual_values_not_forged_hint_are_digest_authority(native, monkeypatch):
    monkeypatch.setattr(codec, "_native_json_bound", native)
    payload=codec.FrozenJSONDict({'price':'1.25','actual':None,'empty':[]})
    object.__setattr__(payload,'_canonical_json','FORGED')
    for expected in ('1.25','2.50'):
        dict.__setitem__(payload,'price',expected)
        actual=b''.join(codec.canonical_ascii_chunks(payload))
        canonical=json.dumps(payload,sort_keys=True,separators=(',',':'),default=str,allow_nan=False).encode('ascii')
        assert actual==canonical
        assert json.loads(actual)['price']==expected
        assert codec.streamed_digest(payload)==hashlib.sha256(actual).hexdigest()


def test_codec_native_has_only_cpython_dependencies(native):
    binary=native.__file__
    assert 'NEEDED' not in subprocess.check_output(['readelf','-d',binary],text=True)
    symbols=subprocess.check_output(['readelf','--dyn-syms','--wide',binary],text=True)
    names=[row.split()[7] for row in symbols.splitlines() if len(row.split())>=8 and row.split()[6]=='UND']
    assert names and all(n.startswith(('Py','_Py')) for n in names)


class _LiteralStream(codec.CanonicalJSONStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def iter_bytes(self):
        yield from self.chunks


@pytest.mark.parametrize("read", [lambda stream: stream.iter_ascii(), codec.canonical_ascii_chunks])
def test_canonical_stream_non_ascii_is_rejected_with_paper_reason(read):
    stream = _LiteralStream([b'"', b'\xc3\xa1', b'"'])
    with pytest.raises(ValueError, match=r'^PAPER_CANONICAL_STREAM_NOT_ASCII$'):
        list(read(stream))


@pytest.mark.parametrize("option,value", [("ensure_ascii", False), ("sort_keys", False),
                                          ("allow_nan", True), ("separators", (", ", ":"))])
def test_canonical_stream_rejects_noncanonical_encoder_with_paper_reason(option, value):
    options = dict(ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(',', ':'))
    options[option] = value
    with pytest.raises(ValueError, match=r'^PAPER_STREAM_CANONICAL_ENCODER_REQUIRED$'):
        list(codec._canonical_chunks(json.JSONEncoder(**options), _LiteralStream([b'1'])))


def test_canonical_stream_valid_bytes_and_digest_are_unchanged(native, monkeypatch):
    monkeypatch.setattr(codec, "_native_json_bound", native)
    canonical = b'{"a":1,"z":"\\u00e1"}'
    stream = _LiteralStream([canonical[:5], canonical[5:]])
    assert ''.join(stream.iter_ascii()).encode('ascii') == canonical
    assert b''.join(codec.canonical_ascii_chunks(stream)) == canonical
    assert codec.streamed_digest(stream) == hashlib.sha256(canonical).hexdigest()
