"""Exclusive bounded PAPER evidence files, never writable trading inputs."""
import codecs
from contextlib import contextmanager
import fcntl
import gzip
import hashlib
import json
import os
import re
import stat
from pathlib import Path
import tempfile

from rc6_dynamic_universe.common import digest
from rc6_json_codec import FrozenJSONDict, _preopen_scalar_decoder, streamed_digest, _canonical_chunks

DISK_RESERVE = 2 * 1024**3

class EvidencePayloadLimit(ValueError):
    """Bounded context for a rejected evidence payload; never contains its data."""
    def __init__(self, name, measured_bytes, limit_bytes):
        super().__init__("PAPER_EVIDENCE_PAYLOAD_LIMIT")
        self.evidence_file = (name if name in {"latest.json.gz", "checkpoint.json.gz", "status.json"}
                              else "preopen" if name.startswith("preopen-") and name.endswith(".json.gz")
                              else "other")
        self.measured_bytes = int(measured_bytes)
        self.limit_bytes = int(limit_bytes)


class EvidenceCapacityReached(ValueError):
    """The bounded file set cannot admit another publication's peak bytes."""
    def __init__(self):
        super().__init__("PAPER_EVIDENCE_CAPACITY_REACHED")


class _BoundedStage:
    """Count actual staging writes without exceeding the remaining byte quota.

    After exceeding the quota, discard compressed/plain output but continue
    validation. An invalid/oversized payload must still raise its original
    error, not a capacity error that could authorize diagnostic eviction.
    """
    def __init__(self, stream, remaining):
        self.stream = stream
        self.remaining = max(0, remaining)
        self.overflowed = False

    def write(self, data):
        if self.overflowed or len(data) > self.remaining:
            self.overflowed = True
            return len(data)
        written = self.stream.write(data)
        if written != len(data):
            raise OSError("PAPER_EVIDENCE_STAGE_SHORT_WRITE")
        self.remaining -= written
        return written


class EvidenceFiles:
    def __init__(self, root, *, protected=(), maximum_bytes=128 * 1024**2,
                 payload_limit=64 * 1024**2):
        raw = Path(root).absolute()
        if raw.is_symlink():
            raise ValueError("PAPER_EVIDENCE_DIRECTORY_ALIAS_FORBIDDEN")
        self.root = raw.resolve()
        self.protected = {Path(p).resolve() for p in protected if p is not None}
        if any(p == self.root or p.is_relative_to(self.root) for p in self.protected):
            raise ValueError("PAPER_EVIDENCE_OUTPUT_MUST_BE_SEPARATE")
        if maximum_bytes <= 0 or payload_limit <= 0:
            raise ValueError("INVALID_EVIDENCE_BUDGET")
        self.maximum_bytes, self.payload_limit = maximum_bytes, payload_limit
        self.lock = None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.path("writer.lock")
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = path.lstat()
            if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                    or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)):
                raise ValueError("PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN")
            self.lock = os.fdopen(fd, "a+")
        except BaseException:
            os.close(fd)
            self.lock = None
            raise
        return self

    def __exit__(self, *args):
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def path(self, name):
        if Path(name).name != name:
            raise ValueError("PAPER_EVIDENCE_BASENAME_REQUIRED")
        target = self.root / name
        try:
            info = target.lstat()
        except FileNotFoundError:
            info = None
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN")
        if target.resolve() in self.protected:
            raise ValueError("PAPER_EVIDENCE_OUTPUT_MUST_BE_SEPARATE")
        return target

    @contextmanager
    def _open_read(self, path, name):
        # A fixed basename is a pathname check, not the type of the file
        # actually opened. Nonblocking descriptors reject FIFO/device aliases
        # before any gzip/JSON read, including replacement after path().
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN")
            if info.st_size > self.payload_limit:
                raise EvidencePayloadLimit(name, info.st_size, self.payload_limit)
            with os.fdopen(fd, "rb", closefd=False) as raw:
                if name.endswith(".gz"):
                    with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
                        yield stream
                else:
                    yield raw
        finally:
            os.close(fd)

    def read(self, name, *, compact_preopen=False,
             with_verified_preopen_digest=False):
        # The receipt is inseparable from the compact reader's fresh
        # envelope verification. Existing callers still receive only payload.
        if (type(with_verified_preopen_digest) is not bool or
                (with_verified_preopen_digest and compact_preopen is not True)):
            raise ValueError("PAPER_EVIDENCE_PREOPEN_DIGEST_RECEIPT_ROLE_REQUIRED")
        path = self.path(name)
        if not path.exists():
            return None
        if compact_preopen and not re.fullmatch(r"preopen-\d{4}-\d{2}-\d{2}(?:-t(?:45|20|10))?\.json\.gz", name):
            raise ValueError("PAPER_EVIDENCE_COMPACT_PREOPEN_ROLE_REQUIRED")
        if compact_preopen:
            from rc6_json_stream_reader import _JSONBlocks, document_metadata_decoder
            keys, metrics = document_metadata_decoder(), _preopen_scalar_decoder()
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
            with self._open_read(path, name) as stream:
                envelope = _JSONBlocks(text_chunks(stream), decode).read()
            verified_digest = streamed_digest(envelope.get('payload'))
            if envelope.get('digest') != verified_digest:
                raise ValueError('PAPER_EVIDENCE_DIGEST_MISMATCH')
            payload = envelope['payload']
            return (payload, verified_digest) if with_verified_preopen_digest else payload
        with self._open_read(path, name) as stream:
            raw = stream.read(self.payload_limit + 1)
        if len(raw) > self.payload_limit:
            raise EvidencePayloadLimit(name, len(raw), self.payload_limit)
        if compact_preopen and not re.fullmatch(r"preopen-\d{4}-\d{2}-\d{2}(?:-t(?:45|20|10))?\.json\.gz", name):
            raise ValueError("PAPER_EVIDENCE_COMPACT_PREOPEN_ROLE_REQUIRED")
        # json.loads(bytes) retains the byte document while constructing the
        # decoded object graph. Release it before construction. Preserve the
        # stdlib's UTF-8/16/32 and surrogate policy for legacy envelopes.
        text = raw.decode(json.detect_encoding(raw), "surrogatepass")
        del raw
        decoder = None
        envelope = json.loads(text, object_hook=decoder)
        del text
        calculated = streamed_digest(envelope.get("payload"))
        if envelope.get("digest") != calculated:
            raise ValueError("PAPER_EVIDENCE_DIGEST_MISMATCH")
        return envelope["payload"]

    def write(self, name, payload, *, immutable=False, payload_limit=None):
        if self.lock is None:
            raise ValueError("PAPER_EVIDENCE_WRITER_LOCK_REQUIRED")
        # A narrower reader budget must be enforced before atomic replacement.
        # A caller can only tighten the existing limit for this one publication.
        if payload_limit is not None and (type(payload_limit) is not int or payload_limit <= 0):
            raise ValueError("INVALID_EVIDENCE_BUDGET")
        effective_limit = self.payload_limit if payload_limit is None else min(payload_limit, self.payload_limit)
        target = self.path(name)
        if immutable and target.exists():
            existing = self.read(name)
            if digest(existing) != digest(payload):
                raise ValueError("PAPER_EVIDENCE_IMMUTABLE_FREEZE_CONFLICT")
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
            raise EvidenceCapacityReached()
        size = sum(p.lstat().st_size for p in files)
        with tempfile.NamedTemporaryFile(dir=self.root, prefix="." + name + ".",
                suffix=".tmp", delete=False) as stream:
            tmp = Path(stream.name)
            try:
                bounded = _BoundedStage(stream, self.maximum_bytes - size)
                if name.endswith(".gz"):
                    with gzip.GzipFile(fileobj=bounded, filename="", mode="wb", compresslevel=1,
                                       mtime=0) as zipped:
                        emit(zipped)
                else:
                    emit(bounded)
                if bounded.overflowed:
                    raise EvidenceCapacityReached()
                stream.flush()
                os.fsync(stream.fileno())
                if size + stream.tell() > self.maximum_bytes:
                    raise EvidenceCapacityReached()
                # No overwrite of existing sources via a deterministic .tmp alias.
                tmp.replace(target)
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                tmp.unlink(missing_ok=True)
