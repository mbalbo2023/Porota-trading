"""Exclusive bounded private files. Trading inputs are never writable outputs."""
import fcntl
import codecs
import gzip
import hashlib
import json
import os
import re
import stat
import sys
import time
import zlib
from pathlib import Path
import tempfile

from rc6_dynamic_universe.common import digest
from .audit_spool import CanonicalJSONStream


DASHBOARD_GENERATIONS_RETAINED = 2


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


def checkpoint_metrics(payload):
    """Hash and count the exact performance canonical JSON in bounded pieces.

    The checkpoint signature excludes only its top-level signature field.
    Its byte budget includes that field. A signed size is also returned so
    a new signature can be installed without serializing the whole tree a
    second time. This uses ensure_ascii=False, unlike the evidence envelope.
    No encoded content or object survives this call.
    """
    encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), default=str, allow_nan=False)
    body = {key: value for key, value in payload.items() if key != "checkpoint_sha256"}
    hasher, body_bytes = hashlib.sha256(), 0
    for fragment in _canonical_fragments(encoder, body, batch_records=True):
        # Even a large scalar stays bounded while converting to UTF-8.
        for offset in range(0, len(fragment), 16384):
            block = fragment[offset:offset + 16384].encode("utf-8")
            body_bytes += len(block)
            hasher.update(block)
    signature = hasher.hexdigest()
    overhead = len(b'"checkpoint_sha256":') + (1 if body else 0)
    actual = body_bytes
    if "checkpoint_sha256" in payload:
        # A malformed signature still has its exact original encoded size;
        # callers independently compare its value with the computed hash.
        actual += overhead + len(encoder.encode(payload["checkpoint_sha256"]).encode("utf-8"))
    return {"sha256": signature, "canonical_bytes": actual,
            "signed_canonical_bytes": body_bytes + overhead + 66}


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
    from . import _rc6_json_bound as _native_json_bound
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


_SHARED_SNAPSHOT_COMPRESSED_LIMIT = 4 * 1024**2
_SHARED_SNAPSHOT_RAW_LIMIT = 32 * 1024**2


def _canonical_fragments(encoder, payload, *, immutable_shared_rows=(), stream_bytes=False,
                         batch_records=False):
    """Encode actual values; memoize only explicitly owned immutable row lists.

    The private worker supplies shared preopen lists which cannot change during
    this write. The default generic path has no snapshot memo. No constructor
    encoding hint is used as content authority; the first pass uses the normal
    encoder and every later pass verifies the captured byte digest.
    """
    active = set()
    targets = {}
    for rows in immutable_shared_rows:
        if type(rows) is not list:
            raise ValueError("SHADOW_IMMUTABLE_ROWS_LIST_REQUIRED")
        targets[id(rows)] = rows
    memo = {}
    charged = 0
    capturing = False

    def fragments(value):
        nonlocal charged, capturing
        identity = id(value)
        cached = memo.get(identity)
        if cached is not None:
            original, pieces, expected_bytes, expected_digest = cached
            if original is not value:
                raise ValueError("SHADOW_SNAPSHOT_CACHE_IDENTITY_MISMATCH")
            decoded = 0
            hasher = hashlib.sha256()
            inflater = zlib.decompressobj()
            for piece in pieces:
                pending = piece
                while pending:
                    block = inflater.decompress(pending, 65536)
                    pending = inflater.unconsumed_tail
                    if block:
                        decoded += len(block)
                        if decoded > expected_bytes:
                            raise ValueError("SHADOW_SNAPSHOT_CACHE_SIZE_MISMATCH")
                        hasher.update(block)
                        yield block.decode("ascii")
            while True:
                block = inflater.decompress(b"", 65536)
                if not block:
                    break
                decoded += len(block)
                if decoded > expected_bytes:
                    raise ValueError("SHADOW_SNAPSHOT_CACHE_SIZE_MISMATCH")
                hasher.update(block)
                yield block.decode("ascii")
            if (not inflater.eof or inflater.unused_data or decoded != expected_bytes
                    or hasher.hexdigest() != expected_digest):
                raise ValueError("SHADOW_SNAPSHOT_CACHE_DIGEST_MISMATCH")
            return
        if identity not in targets or capturing:
            yield from fresh(value)
            return
        compressor = zlib.compressobj(level=1)
        pieces, pending = [], []
        pending_size = cost = raw_size = 0
        raw_hash = hashlib.sha256()
        fits = True

        def remember(piece):
            nonlocal cost, fits
            if not piece:
                return
            cost += sys.getsizeof(piece) + 16
            if charged + cost + 512 <= _SHARED_SNAPSHOT_COMPRESSED_LIMIT:
                pieces.append(piece)
            else:
                pieces.clear()
                fits = False

        def flush_pending():
            nonlocal pending_size
            if pending:
                raw = "".join(pending).encode("ascii")
                raw_hash.update(raw)
                remember(compressor.compress(raw))
                pending.clear()
                pending_size = 0

        capturing = True
        try:
            for fragment in fresh(value):
                if fits:
                    raw_size += len(fragment)
                    if raw_size > _SHARED_SNAPSHOT_RAW_LIMIT:
                        pieces.clear()
                        pending.clear()
                        fits = False
                    else:
                        # A scalar string may exceed one encoder chunk. Never
                        # create an unbounded joined capture buffer for it.
                        for offset in range(0, len(fragment), 65536):
                            part = fragment[offset:offset + 65536]
                            if pending and pending_size + len(part) > 65536:
                                flush_pending()
                            if not fits:
                                break
                            pending.append(part)
                            pending_size += len(part)
                yield fragment
            if fits:
                flush_pending()
                if fits:
                    remember(compressor.flush())
        finally:
            capturing = False
        if fits:
            memo[identity] = (value, tuple(pieces), raw_size, raw_hash.hexdigest())
            charged += cost + 512

    def fresh(value):
        if isinstance(value, CanonicalJSONStream):
            if (not encoder.ensure_ascii or not encoder.sort_keys or encoder.allow_nan
                    or encoder.item_separator != ',' or encoder.key_separator != ':'):
                raise ValueError('SHADOW_STREAM_CANONICAL_ENCODER_REQUIRED')
            if stream_bytes:
                for chunk in value.iter_bytes():
                    if not chunk.isascii():
                        raise ValueError('SHADOW_CANONICAL_STREAM_NOT_ASCII')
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


def _canonical_chunks(encoder, payload, block_bytes=65536, *, immutable_shared_rows=(),
                      batch_records=False):
    """Bounded byte blocks preserve the exact canonical JSON token stream."""
    # These canonical encoders escape non-ASCII characters, so character and
    # UTF-8 byte lengths agree. Join small tokens in C before encoding them.
    pending, pending_size = [], 0
    fragments = _canonical_fragments(encoder, payload,
        immutable_shared_rows=immutable_shared_rows, stream_bytes=not bool(immutable_shared_rows),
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


class EvidencePayloadLimit(ValueError):
    """Bounded context for a rejected evidence payload; never contains its data."""
    def __init__(self, name, measured_bytes, limit_bytes):
        super().__init__("SHADOW_PAYLOAD_LIMIT")
        self.evidence_file = (name if name in {"latest.json.gz", "checkpoint.json.gz", "status.json"}
                              else "preopen" if name.startswith("preopen-") and name.endswith(".json.gz")
                              else "other")
        self.measured_bytes = int(measured_bytes)
        self.limit_bytes = int(limit_bytes)


_ABANDONED_COMPUTED_STAGE = re.compile(r"\.computed-report\.[a-z0-9_]{8}\.tmp\Z")


class EvidenceFiles:
    def __init__(self, root, *, protected=(), maximum_bytes=128 * 1024**2,
                 payload_limit=64 * 1024**2):
        raw = Path(root).absolute()
        if raw.is_symlink():
            raise ValueError("SHADOW_DIRECTORY_ALIAS_FORBIDDEN")
        self.root = raw.resolve()
        self.protected = {Path(p).resolve() for p in protected if p is not None}
        if any(p == self.root or p.is_relative_to(self.root) for p in self.protected):
            raise ValueError("SHADOW_OUTPUT_MUST_BE_SEPARATE")
        if maximum_bytes <= 0 or payload_limit <= 0:
            raise ValueError("INVALID_EVIDENCE_BUDGET")
        self.maximum_bytes, self.payload_limit = maximum_bytes, payload_limit
        self.lock = None
        self._checked_report_staging = False

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.path("writer.lock")
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        self.lock = os.fdopen(fd, "a+")
        try:
            if os.fstat(fd).st_nlink != 1:
                raise ValueError("SHADOW_FILE_ALIAS_FORBIDDEN")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not self._checked_report_staging:
                self._remove_abandoned_report_staging()
                self._checked_report_staging = True
        except BaseException:
            self.lock.close()
            self.lock = None
            raise
        return self

    def __exit__(self, *args):
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def _remove_abandoned_report_staging(self):
        """Reclaim only the uncommitted report files of an earlier writer."""
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            owner = os.fstat(directory)
            current = self.root.lstat()
            if (owner.st_uid != os.geteuid() or owner.st_mode & 0o022
                    or (owner.st_dev, owner.st_ino) != (current.st_dev, current.st_ino)):
                return
            removed = False
            for name in os.listdir(directory):
                if _ABANDONED_COMPUTED_STAGE.fullmatch(name) is None:
                    continue
                try:
                    item = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if (stat.S_ISREG(item.st_mode) and item.st_uid == owner.st_uid
                            and item.st_nlink == 1 and not item.st_mode & 0o077
                            and self.root / name not in self.protected):
                        os.unlink(name, dir_fd=directory)
                        removed = True
                except FileNotFoundError:
                    continue
            if removed:
                os.fsync(directory)
        finally:
            os.close(directory)

    def path(self, name):
        if Path(name).name != name:
            raise ValueError("SHADOW_BASENAME_REQUIRED")
        target = self.root / name
        if target.is_symlink() or (target.exists() and target.stat().st_nlink != 1):
            raise ValueError("SHADOW_FILE_ALIAS_FORBIDDEN")
        if target.resolve() in self.protected:
            raise ValueError("SHADOW_OUTPUT_MUST_BE_SEPARATE")
        return target

    def read(self, name, *, compact_preopen=False, compact_checkpoint=False,
             with_verified_preopen_digest=False):
        # The receipt is inseparable from the compact reader's fresh
        # envelope verification. Existing callers still receive only payload.
        if (type(with_verified_preopen_digest) is not bool or
                (with_verified_preopen_digest and compact_preopen is not True)):
            raise ValueError("SHADOW_PREOPEN_DIGEST_RECEIPT_ROLE_REQUIRED")
        if type(compact_checkpoint) is not bool or (compact_checkpoint and name != 'checkpoint.json.gz'):
            raise ValueError('SHADOW_COMPACT_CHECKPOINT_ROLE_REQUIRED')
        path = self.path(name)
        if not path.exists():
            return None
        if path.stat().st_size > self.payload_limit:
            raise EvidencePayloadLimit(name, path.stat().st_size, self.payload_limit)
        if compact_preopen and not re.fullmatch(r"preopen-\d{4}-\d{2}-\d{2}(?:-t(?:45|20|10))?\.json\.gz", name):
            raise ValueError("SHADOW_COMPACT_PREOPEN_ROLE_REQUIRED")
        opener = gzip.open if name.endswith(".gz") else open
        if compact_preopen:
            from .checkpoint_parts import _JSONBlocks, funnel_metadata_decoder
            keys, metrics = funnel_metadata_decoder(), _preopen_scalar_decoder()
            def decode(value):
                value = metrics(value)
                return value if type(value) is FrozenJSONDict else keys(value)
            def text_chunks(stream):
                decoder, total = None, 0
                while chunk := stream.read(65536):
                    total += len(chunk)
                    if total > self.payload_limit:
                        raise EvidencePayloadLimit(name, total, self.payload_limit)
                    if decoder is None:
                        decoder = codecs.getincrementaldecoder(json.detect_encoding(chunk))('surrogatepass')
                    yield decoder.decode(chunk)
                if decoder is not None:
                    yield decoder.decode(b'', final=True)
            with opener(path, 'rb') as stream:
                envelope = _JSONBlocks(text_chunks(stream), decode).read()
            verified_digest = streamed_digest(envelope.get('payload'))
            if envelope.get('digest') != verified_digest:
                raise ValueError('SHADOW_EVIDENCE_DIGEST_MISMATCH')
            payload = envelope['payload']
            return (payload, verified_digest) if with_verified_preopen_digest else payload
        with opener(path, "rb") as stream:
            raw = stream.read(self.payload_limit + 1)
        if len(raw) > self.payload_limit:
            raise EvidencePayloadLimit(name, len(raw), self.payload_limit)
        if compact_preopen and not re.fullmatch(r"preopen-\d{4}-\d{2}-\d{2}(?:-t(?:45|20|10))?\.json\.gz", name):
            raise ValueError("SHADOW_COMPACT_PREOPEN_ROLE_REQUIRED")
        # json.loads(bytes) retains the byte document while constructing the
        # decoded object graph. Release it before construction. Preserve the
        # stdlib's UTF-8/16/32 and surrogate policy for legacy envelopes.
        text = raw.decode(json.detect_encoding(raw), "surrogatepass")
        del raw
        if compact_checkpoint:
            from .checkpoint_parts import funnel_metadata_decoder
            decoder = funnel_metadata_decoder(share_keys=False)
        else:
            decoder = _preopen_scalar_decoder() if compact_preopen else None
        envelope = json.loads(text, object_hook=decoder)
        del text
        calculated = streamed_digest(envelope.get("payload"))
        if envelope.get("digest") != calculated:
            raise ValueError("SHADOW_EVIDENCE_DIGEST_MISMATCH")
        return envelope["payload"]

    def _checkpoint_normalization_envelope(self):
        """Decode only; CheckpointParts verifies its digest while indexing.

        The returned data is never an operational checkpoint until the exact
        canonical writer has compared its actual SHA and validated the index.
        A whole-document stdlib scan already shares keys within this read.
        """
        from .checkpoint_parts import funnel_metadata_decoder
        if self.lock is None:
            raise ValueError('SHADOW_WRITER_LOCK_REQUIRED')
        path = self.path('checkpoint.json.gz')
        if path.stat().st_size > self.payload_limit:
            raise EvidencePayloadLimit(path.name, path.stat().st_size, self.payload_limit)
        with gzip.open(path, 'rb') as stream:
            raw = stream.read(self.payload_limit+1)
        if len(raw) > self.payload_limit:
            raise EvidencePayloadLimit(path.name, len(raw), self.payload_limit)
        text = raw.decode(json.detect_encoding(raw), 'surrogatepass')
        del raw
        return json.loads(text, object_hook=funnel_metadata_decoder(share_keys=False))

    def write_checkpoint(self, payload):
        """Commit one indexed standard gzip with the original canonical envelope."""
        from .checkpoint_parts import PREFIX, TAIL_BYTES, CheckpointPayloadLimit, write_indexed
        if self.lock is None:
            raise ValueError('SHADOW_WRITER_LOCK_REQUIRED')
        target = self.path('checkpoint.json.gz')
        files = list(self.root.iterdir())
        if len(files)+1 > 512:
            raise ValueError('SHADOW_EVIDENCE_CAPACITY_REACHED')
        size = sum(p.lstat().st_size for p in files)
        with tempfile.NamedTemporaryFile(dir=self.root, prefix='.checkpoint.', suffix='.tmp', delete=False) as stream:
            tmp = Path(stream.name)
            try:
                try:
                    write_indexed(stream, payload, checkpoint_ascii_chunks,
                                  self.payload_limit-len(PREFIX)-TAIL_BYTES)
                except CheckpointPayloadLimit as exc:
                    raise EvidencePayloadLimit('checkpoint.json.gz',
                        exc.measured_bytes+len(PREFIX)+TAIL_BYTES, self.payload_limit) from exc
                stream.flush()
                os.fsync(stream.fileno())
                if size+stream.tell() > self.maximum_bytes:
                    raise ValueError('SHADOW_EVIDENCE_CAPACITY_REACHED')
                tmp.replace(target)
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                tmp.unlink(missing_ok=True)

    def write(self, name, payload, *, immutable=False, payload_limit=None):
        if self.lock is None:
            raise ValueError("SHADOW_WRITER_LOCK_REQUIRED")
        # A narrower reader budget must be enforced before atomic replacement.
        # A caller can only tighten the existing limit for this one publication.
        if payload_limit is not None and (type(payload_limit) is not int or payload_limit <= 0):
            raise ValueError("INVALID_EVIDENCE_BUDGET")
        effective_limit = self.payload_limit if payload_limit is None else min(payload_limit, self.payload_limit)
        target = self.path(name)
        if immutable and target.exists():
            existing = self.read(name)
            if digest(existing) != digest(payload):
                raise ValueError("SHADOW_IMMUTABLE_FREEZE_CONFLICT")
            return
        # One bounded canonical pass hashes and compresses the payload. The
        # digest follows it in the envelope; readers already validate by keys.
        # A zlib call per tiny JSON token stalled full-catalog generations.
        encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"),
                                   default=str, allow_nan=False)
        hasher = hashlib.sha256()
        prefix = b'{"payload":'
        overhead = len(prefix) + len(b',"digest":"') + 64 + len(b'"}')

        def emit(sink):
            payload_bytes = 0
            sink.write(prefix)
            for chunk in _canonical_chunks(encoder, payload):
                payload_bytes += len(chunk)
                if payload_bytes + overhead > effective_limit:
                    raise EvidencePayloadLimit(name, payload_bytes + overhead, effective_limit)
                hasher.update(chunk)
                sink.write(chunk)
            sink.write(b',"digest":"' + hasher.hexdigest().encode() + b'"}')

        files = list(self.root.iterdir())
        # The fsynced staging file temporarily coexists with the prior target.
        # Both file and byte quotas bound that peak, not just the final rename.
        if len(files) + 1 > 512:
            raise ValueError("SHADOW_EVIDENCE_CAPACITY_REACHED")
        size = sum(p.lstat().st_size for p in files)
        with tempfile.NamedTemporaryFile(dir=self.root, prefix="." + name + ".",
                suffix=".tmp", delete=False) as stream:
            tmp = Path(stream.name)
            try:
                if name.endswith(".gz"):
                    with gzip.GzipFile(fileobj=stream, filename="", mode="wb", compresslevel=1,
                                       mtime=0) as zipped:
                        emit(zipped)
                else:
                    emit(stream)
                stream.flush()
                os.fsync(stream.fileno())
                if size + stream.tell() > self.maximum_bytes:
                    raise ValueError("SHADOW_EVIDENCE_CAPACITY_REACHED")
                # No overwrite of existing sources via a deterministic .tmp alias.
                tmp.replace(target)
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                tmp.unlink(missing_ok=True)

    def _report_capacity(self, *, staged_bytes=0, staged_entry=False):
        """Joined staging/live quota; diagnostic has no file names or contents."""
        count, size = 0, 0
        for path in self.root.iterdir():
            count += 1
            if count > 512:
                break
            size += path.lstat().st_size
        return {"entries": count + int(staged_entry), "entry_limit": 512,
                "bytes": size + staged_bytes, "byte_limit": self.maximum_bytes,
                "staged_bytes": staged_bytes}

    @staticmethod
    def _check_report_capacity(capacity):
        if capacity["entries"] > capacity["entry_limit"] or capacity["bytes"] > capacity["byte_limit"]:
            error = ValueError("SHADOW_EVIDENCE_CAPACITY_REACHED")
            error.rc6_capacity = dict(capacity)
            raise error

    def write_streamed_report(self, payload, *, raw_limit=512 * 1024**2, immutable_shared_rows=()):
        """Store canonical full audit separately from the bounded hot-path view."""
        if self.lock is None:
            raise ValueError("SHADOW_WRITER_LOCK_REQUIRED")
        encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"),
                                   default=str, allow_nan=False)
        hasher = hashlib.sha256()
        raw_bytes = 0
        profile = {name: 0.0 for name in ('encode_seconds', 'encode_cpu_seconds',
            'compress_hash_seconds', 'compress_hash_cpu_seconds', 'fsync_seconds', 'fsync_cpu_seconds')}
        def charge(name, wall, cpu):
            profile[name + '_seconds'] += time.monotonic() - wall
            profile[name + '_cpu_seconds'] += time.process_time() - cpu
        admission = self._report_capacity(staged_entry=True)
        self._check_report_capacity(admission)
        with tempfile.NamedTemporaryFile(dir=self.root, prefix=".computed-report.",
                suffix=".tmp", delete=False) as stream:
            tmp = Path(stream.name)
            try:
                with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=1, mtime=0) as zipped:
                    chunks = (_canonical_chunks(encoder, payload, immutable_shared_rows=immutable_shared_rows)
                              if immutable_shared_rows else _canonical_chunks(encoder, payload))
                    chunks = iter(chunks)
                    while True:
                        wall, cpu = time.monotonic(), time.process_time()
                        try:
                            chunk = next(chunks)
                        except StopIteration:
                            charge('encode', wall, cpu)
                            break
                        charge('encode', wall, cpu)
                        raw_bytes += len(chunk)
                        if raw_bytes > raw_limit:
                            raise EvidencePayloadLimit("computed-report", raw_bytes, raw_limit)
                        wall, cpu = time.monotonic(), time.process_time()
                        hasher.update(chunk)
                        zipped.write(chunk)
                        # Gas gauge before the next block: actual buffered bytes,
                        # including staging, may not exceed the live root quota.
                        written = stream.tell()
                        self._check_report_capacity({**admission, "bytes":admission["bytes"]+written,
                                                     "staged_bytes":written})
                        charge('compress_hash', wall, cpu)
                wall, cpu = time.monotonic(), time.process_time()
                stream.flush()
                os.fsync(stream.fileno())
                charge('fsync', wall, cpu)
                name = "computed-" + hasher.hexdigest() + ".json.gz"
                target = self.path(name)
                # Reconcile exact current namespace (including staged file)
                # after gzip trailer and fsync, not just the preflight estimate.
                measured = self._report_capacity()
                measured["staged_bytes"] = stream.tell()
                self._check_report_capacity(measured)
                if not target.exists():
                    tmp.replace(target)
                    directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                self.report_write_profile = {key: round(value, 6) for key, value in profile.items()}
                self.report_write_profile.update(raw_bytes=raw_bytes, compressed_bytes=target.stat().st_size)
                return {"file": name, "sha256": hasher.hexdigest(),
                        "raw_bytes": raw_bytes, "compressed_bytes": target.stat().st_size}
            finally:
                tmp.unlink(missing_ok=True)

    def prune_computed_reports(self, *, keep):
        """After the new view and status commit, remove superseded private audits."""
        if self.lock is None or not re.fullmatch(r"computed-[a-f0-9]{64}\.json\.gz", keep):
            raise ValueError("SHADOW_AUDIT_PRUNE_INVALID")
        for target in self.root.glob("computed-*.json.gz"):
            if target.name != keep and re.fullmatch(r"computed-[a-f0-9]{64}\.json\.gz", target.name):
                self.path(target.name).unlink()

    def publish_generation(self, report, status):
        """Publish the small dashboard cut only after all worker writes commit.

        The causal checkpoint remains private to the worker. Readers need the
        exact selection report and status, not a 64 MiB checkpoint per request.
        A single atomic pointer commits both immutable members together.
        """
        if (report.get("as_of") != status.get("as_of") or
                digest(report) != status.get("report_digest")):
            raise ValueError("GENERATION_REPORT_STATUS_MISMATCH")
        watermark = {"as_of": report["as_of"]}
        configuration = status["configuration_fingerprint"]
        ident = digest({"report": report, "status": status})
        from datetime import datetime
        sequence = int(datetime.fromisoformat(report["as_of"].replace("Z", "+00:00")).timestamp()*1000000)
        members = {role: {**member, "generation_id": ident,
                   "source_watermark": watermark, "configuration_fingerprint": configuration}
                   for role, member in (("report", report), ("status", status))}
        manifest = {"schema": "rc6.dashboard-generation.v1", "generation_id": ident,
                    "sequence": sequence, "source_watermark": watermark,
                    "configuration_fingerprint": configuration,
                    "files": {role: {"payload_digest": digest(member)}
                              for role, member in members.items()}}
        name = "cut-" + ident + ".json.gz"
        cut = {"manifest": manifest, **members}
        encoded_size = sum(len(fragment.encode()) for fragment in json.JSONEncoder(
            sort_keys=True,separators=(",", ":"),default=str,allow_nan=False).iterencode(cut))
        if encoded_size > 4 * 1024**2 - 1024:
            raise ValueError("SHADOW_DASHBOARD_CUT_LIMIT")
        old = self.read("CURRENT.json")
        if old and sequence <= old['sequence'] and old['generation_id'] != ident:
            raise ValueError("GENERATION_CLOCK_REGRESSION")
        self.write(name, cut, immutable=True)
        self.write("CURRENT.json", {"generation_id": ident, "sequence": sequence,
                   "manifest_sha256": digest(manifest), "file": name})
        # Keep the previous generation for a concurrent reader. A reader of a
        # much older pointer fails closed if it loses a race with bounded GC.
        cuts = sorted(self.root.glob("cut-*.json.gz"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for old in cuts[DASHBOARD_GENERATIONS_RETAINED:]:
            if re.fullmatch(r"cut-[a-f0-9]{64}\.json\.gz", old.name):
                self.path(old.name).unlink()
        return {"generation_id": ident, "sequence": sequence,
                "manifest_sha256": digest(manifest)}


LIVE_SELECTION_FILE = "live-selection.json.gz"
LIVE_SELECTION_SCHEMA = "rc6.live-selection.v1"
LAST_SELECTION_FAILURE = "live-selection-last-failure.json.gz"


def _selection_failure(envelope, now):
    from bs_instrument_contracts import aware_datetime

    if envelope.get("failure_digest") != digest({k: v for k, v in envelope.items() if k != "failure_digest"}):
        return {"reason": "LIVE_SELECTION_DIGEST_MISMATCH"}
    if (type(envelope.get("real_orders_sent")) is not int or envelope["real_orders_sent"] != 0
            or envelope.get("real_routes") != "NOT_CALLED" or type(envelope.get("provider_requests")) is not int
            or envelope["provider_requests"] != 0):
        return {"reason": "LIVE_SELECTION_SAFETY_UNVERIFIED"}
    attempt = aware_datetime(envelope["as_of"])
    success = envelope.get("last_success_at")
    if attempt > now or (success and aware_datetime(success) > attempt):
        return {"reason": "LIVE_SELECTION_FUTURE_CLOCK"}
    problem = envelope.get("sqlite_errorname") or envelope.get("error_class")
    details = {k: value for k in ("error_module", "runtime_read_stage", "sqlite_errorname")
               if isinstance((value := envelope.get(k)), str) and re.fullmatch("[A-Za-z_]{1,48}", value)}
    line = envelope.get("error_line")
    if type(line) is int and 0 < line < 100000:
        details["error_line"] = line
    return {"reason": "LIVE_SELECTION_ATTEMPT_FAILED", "last_attempt_at": envelope["as_of"],
            "last_success_at": success, "error_details": details,
            "last_error": problem if isinstance(problem, str) and re.fullmatch("[A-Za-z_]{1,48}", problem) else "FAIL_CLOSED"}


def read_last_selection_failure(root, *, as_of):
    """One bounded, release-bound diagnostic for a worker that recovered."""
    from bs_instrument_contracts import aware_datetime
    try:
        receipt = EvidenceFiles(root, payload_limit=65536).read(LAST_SELECTION_FAILURE)
        release, tree = os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")
        if (not isinstance(receipt, dict) or receipt.get("status") != "FAIL_CLOSED"
                or not re.fullmatch("[0-9a-f]{40}", release) or not re.fullmatch("[0-9a-f]{40}", tree)
                or receipt.get("source_sha") != release or receipt.get("source_tree") != tree):
            return {}
        failure = _selection_failure(receipt, aware_datetime(as_of))
        return failure if failure["reason"] == "LIVE_SELECTION_ATTEMPT_FAILED" else {}
    except (EOFError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def read_live_selection(root, *, as_of):
    """Read current IOL selection, independent of the complete COLD archive."""
    from bs_instrument_contracts import aware_datetime
    from co_market_sessions_hf6 import byma_paper_spot_open, TZ

    unavailable = {"state": "UNAVAILABLE", "reason": "IOL_LIVE_SELECTION_UNAVAILABLE", "report": {}}
    try:
        envelope = EvidenceFiles(root, payload_limit=4 * 1024**2).read(LIVE_SELECTION_FILE)
        if not isinstance(envelope, dict):
            return {**unavailable, "reason": "LIVE_SELECTION_NOT_PUBLISHED"}
        now = aware_datetime(as_of)
        release, tree = os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")
        if (re.fullmatch("[0-9a-f]{40}", release) is None or re.fullmatch("[0-9a-f]{40}", tree) is None
                or envelope.get("source_sha") != release or envelope.get("source_tree") != tree):
            return {**unavailable, "reason": "LIVE_SELECTION_RELEASE_MISMATCH"}
        if envelope.get("status") == "FAIL_CLOSED":
            return {**unavailable, **_selection_failure(envelope, now)}
        report = envelope["report"]
        if envelope.get("schema") != LIVE_SELECTION_SCHEMA or envelope.get("sha256") != digest(report):
            return {**unavailable, "reason": "LIVE_SELECTION_DIGEST_MISMATCH"}
        if (report.get("mode") != "SHADOW" or report.get("source_database_effect") != "READ_ONLY"
                or report.get("factual_execution") != "NOT_CALLED" or report.get("real_routes") != "NOT_CALLED"
                or type(report.get("real_orders_sent")) is not int or report["real_orders_sent"] != 0
                or type(report.get("provider_requests")) is not int or report["provider_requests"] != 0):
            return {**unavailable, "reason": "LIVE_SELECTION_SAFETY_UNVERIFIED"}
        cut = aware_datetime(report["as_of"])
        if cut > now:
            return {**unavailable, "reason": "LIVE_SELECTION_FUTURE_CLOCK"}
        observed = {"last_attempt_at": report["as_of"], "last_success_at": report["as_of"]}
        if report.get("status") != "SHADOW_OBSERVING":
            return {**unavailable, "reason": "LIVE_SELECTION_PLAN_UNAVAILABLE", "last_attempt_at": report["as_of"]}
        if report.get("phase") != "OPEN" or not byma_paper_spot_open(now):
            return {**unavailable, **observed, "reason": "LIVE_SELECTION_PHASE_NOT_OPEN"}
        if (now-cut).total_seconds() > 120 or cut.astimezone(TZ).date() != now.astimezone(TZ).date():
            return {**unavailable, **observed, "reason": "LIVE_SELECTION_STALE"}
        # EvidenceFiles verifies the complete envelope; expose only fixed retention slots.
        receipt = envelope.get("retained_receipt")
        if isinstance(receipt, dict) and receipt.get("status") == "RETENTION_UNAVAILABLE":
            receipt = {"status": "RETENTION_UNAVAILABLE"}
        elif not (isinstance(receipt, dict) and receipt.get("as_of") == report["as_of"] and
                  re.fullmatch(r"live-receipts-[0-6]", str(receipt.get("directory"))) and
                  re.fullmatch(r"quarter-(?:[0-8][0-9]|9[0-5])\.json\.gz", str(receipt.get("file"))) and
                  re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("sha256")))):
            receipt = None
        return {"state": "LIVE_SELECTION", "reason": "", "report": report, **observed,
                "pointer": {"generation_id": envelope["sha256"]}, "retained_receipt": receipt,
                "manifest": {"configuration_fingerprint": report.get("runtime_configuration")}}
    except ValueError as exc:
        if str(exc) == "SHADOW_EVIDENCE_DIGEST_MISMATCH":
            return {**unavailable, "reason": "LIVE_SELECTION_DIGEST_MISMATCH"}
        return unavailable
    except (EOFError, OSError, TypeError, KeyError, AttributeError):
        return unavailable


def read_committed_generation(root, *, payload_limit=4 * 1024**2, require_current_status=True):
    """Read immutable bytes. Historical consumers may explicitly waive live health.

    The default always checks current status; the historical option never
    attests runtime health and retains manifest, identity and safety checks.
    """
    if type(require_current_status) is not bool:
        raise ValueError("GENERATION_READER_MODE_INVALID")
    files = EvidenceFiles(root, payload_limit=payload_limit)
    pointer = files.read("CURRENT.json")
    if not isinstance(pointer, dict):
        raise ValueError("COMMITTED_GENERATION_MISSING")
    name = pointer.get("file", "")
    if not isinstance(name, str) or not re.fullmatch(r"cut-[a-f0-9]{64}\.json\.gz", name):
        raise ValueError("GENERATION_PATH_INVALID")
    cut = files.read(name)
    if not isinstance(cut, dict):
        raise ValueError("GENERATION_CUT_MISSING")
    manifest = cut.get("manifest", {})
    if (digest(manifest) != pointer.get("manifest_sha256") or
            manifest.get("generation_id") != pointer.get("generation_id") or
            manifest.get("sequence") != pointer.get("sequence")):
        raise ValueError("GENERATION_ENVELOPE_MISMATCH")
    for role in ("report", "status"):
        member = cut[role]
        if (digest(member) != manifest["files"][role]["payload_digest"] or
                member.get("generation_id") != pointer["generation_id"] or
                member.get("source_watermark") != manifest["source_watermark"] or
                member.get("configuration_fingerprint") != manifest["configuration_fingerprint"] or
                member.get("as_of") != manifest["source_watermark"]["as_of"]):
            raise ValueError("GENERATION_MEMBER_MISMATCH")
    # A new failure revokes a previously good cut, even if CURRENT was not
    # advanced. An incomplete publication also cannot resurrect old health.
    status = cut["status"]
    for member in (cut["report"], status):
        if (type(member.get("real_orders_sent")) is not int or member["real_orders_sent"] != 0 or
                member.get("real_routes") != "NOT_CALLED"):
            raise ValueError("GENERATION_SAFETY_UNVERIFIED")
    if require_current_status:
        live = files.read("status.json")
        if (not isinstance(live, dict) or live.get("as_of") != status.get("as_of") or
                live.get("status") != status.get("status") or
                live.get("report_digest") != status.get("report_digest")):
            raise ValueError("GENERATION_REVOKED_OR_PUBLICATION_IN_PROGRESS")
        idle = files.read("idle.json")
        if isinstance(idle, dict) and idle.get("last_generation_id") == pointer["generation_id"]:
            from bs_instrument_contracts import aware_datetime
            if (idle.get("schema") != "rc6.shadow-closed-idle.v1" or idle.get("state") != "SHADOW_IDLE_MARKET_CLOSED"
                    or idle.get("source_freshness_renewed") is not False or idle.get("real_routes") != "NOT_CALLED"
                    or type(idle.get("real_orders_sent")) is not int or idle["real_orders_sent"] != 0
                    or status.get("phase") != "CLOSED" or idle.get("last_source_as_of") != status.get("as_of")
                    or aware_datetime(idle.get("heartbeat_at")) < aware_datetime(status["as_of"])):
                raise ValueError("GENERATION_IDLE_EVIDENCE_UNVERIFIED")
            # Deploy V2 exposes reviewed codes only on the exact ValueError type.
            # The dashboard also reads the verified idle clock from this exception.
            error = ValueError("GENERATION_IDLE_MARKET_CLOSED")
            error.heartbeat = {key: idle[key] for key in
                               ("heartbeat_at", "last_generation_id", "last_source_as_of", "real_orders_sent")}
            raise error
    result = {"pointer": pointer, "live_status_required":require_current_status, **cut}
    reference = cut['report'].get('computed_report', {})
    contract = status.get('computed_audit_contract')
    if (not isinstance(reference, dict) or contract is not None and
            contract != 'rc6.computed-audit-reference.v2' or
            bool(contract) != (reference.get('schema') == 'rc6.computed-audit-reference.v2') or
            ('snapshot_id' in reference and not contract)):
        raise ValueError('GENERATION_COLD_CONTRACT_UNVERIFIED')
    if reference.get('schema') == 'rc6.computed-audit-reference.v2':
        from .cold_audit import resolve
        if (reference.get('source_as_of') != status['as_of'] or
                reference.get('configuration_fingerprint') != manifest['configuration_fingerprint'] or
                status.get('computed_report_digest') is not None):
            raise ValueError('GENERATION_COLD_SOURCE_OR_DIGEST_MISMATCH')
        result['computed_audit'] = resolve(files, reference)

    # Measurement is outside the immutable generation hash to avoid recursion.
    # A missing/racing receipt is visible to strict deployment consumers;
    # ordinary report readers still validate the complete immutable cut above.
    if (status.get('generation_timing') or {}).get('tick_measurement_boundary') == 'BEFORE_STATUS_AND_CURRENT':
        measured = files.read('publication.json')
        if (isinstance(measured,dict) and measured.get('generation_id')==pointer['generation_id']
                and measured.get('manifest_sha256')==pointer['manifest_sha256']
                and measured.get('sequence')==pointer['sequence']
                and measured.get('source_as_of')==status['as_of']):
            result['publication'] = measured
    return result
