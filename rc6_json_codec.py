"""Canonical bounded JSON for PAPER observation evidence and digests.

The native extension only measures candidate record sizes. The stdlib encoder
remains the authority for actual values and all digests.
"""
import hashlib
import json

class CanonicalJSONStream:
    """Internal ASCII canonical value whose iterator verifies actual bytes."""
    __slots__ = ()
    def iter_bytes(self):
        raise NotImplementedError

    def iter_ascii(self):
        for chunk in self.iter_bytes():
            try:
                yield chunk.decode('ascii')
            except UnicodeDecodeError as exc:
                raise ValueError('PAPER_CANONICAL_STREAM_NOT_ASCII') from exc


class _FrozenEmptyList(list):
    """An empty JSON array which cannot be changed through normal list APIs."""
    def _readonly(self,*args,**kwargs):
        raise TypeError("IMMUTABLE_JSON_EVIDENCE")
    __setitem__=__delitem__=__iadd__=__imul__=_readonly
    append=clear=extend=insert=pop=remove=reverse=sort=_readonly
    __init__=_readonly
    def __copy__(self):return self
    def __deepcopy__(self,memo):return self


class FrozenJSONDict(dict):
    """Private scalar/empty-array evidence with a bounded encoding-size hint.

    Only missing-field summaries use this type. Other field observations and
    all mutable quote/identity envelopes remain independent ordinary objects.
    """
    __slots__=("_canonical_json",)
    def __init__(self,payload):
        if hasattr(self,"_canonical_json"):
            raise TypeError("IMMUTABLE_JSON_EVIDENCE")
        values={}
        for key,value in payload.items():
            if type(key) is not str:
                raise TypeError("IMMUTABLE_JSON_SCALAR_KEYS_REQUIRED")
            if type(value) is list and not value:
                value=list.__new__(_FrozenEmptyList)
            elif value is not None and type(value) not in (str,int,float,bool):
                raise TypeError("IMMUTABLE_JSON_SCALARS_OR_EMPTY_ARRAYS_REQUIRED")
            values[key]=value
        encoded=json.dumps(values,sort_keys=True,separators=(",",":"),allow_nan=False)
        dict.__init__(self,values)
        object.__setattr__(self,"_canonical_json",encoded)
    def _readonly(self,*args,**kwargs):
        raise TypeError("IMMUTABLE_JSON_EVIDENCE")
    __setitem__=__delitem__=__ior__=__setattr__=__delattr__=_readonly
    clear=pop=popitem=setdefault=update=_readonly
    def __copy__(self):return self
    def __deepcopy__(self,memo):return self

    @classmethod
    def _from_owned_metadata_tree(cls, payload):
        """Freeze one small missing-data summary, including its provenance.

        Only scalar leaves, empty arrays and already frozen children are
        supported. This is a per-call private view, never a cross-tick cache.
        """
        remaining = [256]
        def freeze(value):
            remaining[0] -= 1
            if remaining[0] < 0:
                raise ValueError("IMMUTABLE_METADATA_TREE_BUDGET")
            if type(value) is cls:
                return value
            if type(value) is dict:
                if any(type(key) is not str for key in value):
                    raise TypeError("IMMUTABLE_JSON_SCALAR_KEYS_REQUIRED")
                values = {key: freeze(item) for key,item in value.items()}
                result = dict.__new__(cls)
                dict.__init__(result, values)
                object.__setattr__(result, '_canonical_json', json.dumps(values,
                    sort_keys=True,separators=(',',':'),allow_nan=False))
                return result
            if type(value) is list and not value:
                return list.__new__(_FrozenEmptyList)
            if value is None or type(value) in (str,int,float,bool):
                return value
            raise TypeError("IMMUTABLE_METADATA_LEAVES_REQUIRED")
        return freeze(payload)


def _preopen_scalar_decoder():
    """Intern only exact scalar metrics within one immutable preopen read.

    The on-disk envelope remains unchanged. No cross-generation cache exists,
    and the canonical digest below is calculated from the decoded values.
    Type-tagged keys preserve bool/int and signed-zero distinctions.
    """
    shared = {}
    charged = 0
    def decode(value):
        nonlocal charged
        if not ("status" in value and "value" in value) or len(value) > 16:
            return value
        key = []
        for name, item in value.items():
            kind = type(item)
            if len(name) > 128 or (kind is str and len(item) > 4096):
                return value
            if item is None or kind in (str, int, bool):
                key.append((name, kind.__name__, item))
            elif kind is float:
                key.append((name, "float", item.hex()))
            elif kind is list and not item:
                key.append((name, "empty_array", None))
            else:
                return value
        key = tuple(sorted(key))
        prior = shared.get(key)
        if prior is not None:
            return prior
        if len(shared) < 4096 and charged < 1024**2:
            frozen = FrozenJSONDict(value)
            cost = len(frozen._canonical_json) + 256 + 96 * len(key)
            if charged + cost <= 1024**2:
                value = frozen
                shared[key] = value
                charged += cost
        return value
    return decode


def streamed_digest(payload):
    """Canonical SHA without a document-sized string and UTF-8 copy."""
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"),
                               default=str, allow_nan=False)
    hasher = hashlib.sha256()
    for chunk in _canonical_chunks(encoder, payload):
        hasher.update(chunk)
    return hasher.hexdigest()


def canonical_ascii_chunks(payload, *, batch_records=False):
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"),
                               default=str, allow_nan=False)
    yield from _canonical_chunks(encoder, payload, batch_records=batch_records)


def checkpoint_ascii_chunks(payload):
    yield from canonical_ascii_chunks(payload, batch_records=True)


def _small_json_tree_python(value, maximum=65536, nodes=4096):
    """Bound one C-encoded record without recursively walking every key."""
    pending = [value]
    while pending:
        item = pending.pop()
        nodes -= 1
        if nodes < 0:
            return False
        kind = type(item)
        if kind is FrozenJSONDict:
            maximum -= len(item._canonical_json)
        elif kind is str:
            maximum -= len(json.encoder.encode_basestring_ascii(item))
        elif item is None or kind is bool:
            maximum -= 5
        elif kind is int:
            maximum -= max(1, item.bit_length()) + 3
        elif kind is float:
            maximum -= 64
        elif kind is dict:
            if len(item) > 256:
                return False
            maximum -= 2 + 2 * len(item)
            # String keys are overwhelmingly common. Their exact C escape
            # length avoids a pessimistic 12x bound splitting ordinary rows.
            for key in item:
                if type(key) is str:
                    maximum -= len(json.encoder.encode_basestring_ascii(key))
                else:
                    pending.append(key)
                    maximum -= 2  # numeric/null/bool keys become strings
            pending.extend(item.values())
        elif kind is list or kind is tuple:
            if len(item) > 256:
                return False
            maximum -= 2 + len(item)
            pending.extend(item)
        else:
            return False
        if maximum < 0:
            return False
    return True


try:
    import _rc6_json_bound as _native_json_bound
except ImportError:
    _native_json_bound = None


def _small_json_tree(value, maximum=65536, nodes=4096):
    """Select the same bounded size predicate; canonical values still encode normally.

    Source-only tools retain the Python implementation. Frozen images must
    prove the compiled backend during exact-image Predeploy validation.
    """
    if (_native_json_bound is None or type(maximum) is not int or type(nodes) is not int
            or maximum != 65536 or nodes != 4096):
        return _small_json_tree_python(value, maximum, nodes)
    return _native_json_bound.is_small(value, FrozenJSONDict, maximum, nodes)


def _canonical_fragments(encoder, payload, *, stream_bytes=False, batch_records=False):
    """Preserve the canonical JSON token stream with bounded record encoding."""
    active = set()

    def fragments(value):
        if isinstance(value, CanonicalJSONStream):
            if (not encoder.ensure_ascii or not encoder.sort_keys or encoder.allow_nan
                    or encoder.item_separator != ',' or encoder.key_separator != ':'):
                raise ValueError('PAPER_STREAM_CANONICAL_ENCODER_REQUIRED')
            if stream_bytes:
                for chunk in value.iter_bytes():
                    if not chunk.isascii():
                        raise ValueError('PAPER_CANONICAL_STREAM_NOT_ASCII')
                    yield chunk
            else:
                yield from value.iter_ascii()
            return
        container = isinstance(value, (dict, list, tuple))
        if not container or _small_json_tree(value):
            yield encoder.encode(value)
            return
        if id(value) in active:
            raise ValueError("Circular reference detected")
        active.add(id(value))
        try:
            if isinstance(value, dict):
                yield "{"
                keys = sorted(value)
                width = 16 if batch_records else 1
                for offset in range(0, len(keys), width):
                    group_keys = keys[offset:offset+width]
                    group = {key: value[key] for key in group_keys} if batch_records else None
                    if batch_records and _small_json_tree(group):
                        if offset:
                            yield ','
                        # The existing native predicate bounds actual records
                        # to64KiB/4096nodes. Encode their current values once;
                        # no cached content or value survives this iteration.
                        yield encoder.encode(group)[1:-1]
                    else:
                        for index, key in enumerate(group_keys, offset):
                            if index:
                                yield ","
                            key_object = encoder.encode({key: None})
                            yield key_object[1:-len(":null}")]
                            yield ":"
                            yield from fragments(value[key])
                yield "}"
            else:
                yield "["
                for index, item in enumerate(value):
                    if index:
                        yield ","
                    yield from fragments(item)
                yield "]"
        finally:
            active.remove(id(value))
    yield from fragments(payload)


def _canonical_chunks(encoder, payload, block_bytes=65536, *, batch_records=False):
    """Bounded byte blocks preserve the exact canonical JSON token stream."""
    # These canonical encoders escape non-ASCII characters, so character and
    # UTF-8 byte lengths agree. Join small tokens in C before encoding them.
    pending, pending_size = [], 0
    fragments = _canonical_fragments(encoder, payload,
        stream_bytes=True,
        batch_records=batch_records)
    for fragment in fragments:
        if type(fragment) is bytes:
            if pending:
                yield ''.join(pending).encode('ascii')
                pending, pending_size = [], 0
            for offset in range(0, len(fragment), block_bytes):
                yield fragment[offset:offset+block_bytes]
            continue
        size = len(fragment)
        if pending and pending_size + size > block_bytes:
            yield ''.join(pending).encode('ascii')
            pending, pending_size = [], 0
        if size > block_bytes:
            for offset in range(0, size, block_bytes):
                yield fragment[offset:offset + block_bytes].encode('ascii')
        else:
            pending.append(fragment)
            pending_size += size
    if pending:
        yield ''.join(pending).encode('ascii')
