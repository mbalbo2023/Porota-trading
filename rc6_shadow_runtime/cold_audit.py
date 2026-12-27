"""Durable original audit inputs; one existing worker, bounded non-executable codec.

No business computation or DB access belongs here. A receipt attests actual
canonical bytes, and never advances the source clock of its immutable HOT cut.
"""
from dataclasses import dataclass
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import time
import uuid

from .audit_spool import CanonicalJSONStream
from . import persistence as p

EPOCH = 'rc6.audit-actual-values.v1'
FRAME = struct.Struct('!cI')
REFERENCE = struct.Struct('!QQ32s')
BLOCK, PIECE, PACK_LIMIT = 65536, 131072, 512 * 1024**2
RESERVE, DEADLINE = 2 * 1024**3, 30.0
ENCODER = json.JSONEncoder(sort_keys=True, separators=(',', ':'), default=str, allow_nan=False)
NAME = re.compile(r'(?:queue\.json|(?:manifest|receipt)-[a-f0-9]{32}\.json|[a-f0-9]{32}\.pack|\.capture-[a-f0-9]{32}\.tmp|\.write-[a-f0-9]{32}\.tmp)')
IDENT = re.compile('[a-f0-9]{32}')
PARKING_RECORD = re.compile(r'cold-expired-[a-f0-9]{40}\.json')
PARKING_SCHEMA = 'rc6.cold-expired.v1'
# Active root128/pack512/external64 limits are unchanged. Custody is private
# same-filesystem preservation with a 64 MiB sublimit charged against the
# existing PACK_LIMIT (not a new allowance). A full archive blocks, no purge.
CUSTODY_LIMIT = 64 * 1024**2
CUSTODY_NAMES = re.compile(r'(?:intent|complete)-[a-f0-9]{64}\.json|computed-[a-f0-9]{64}\.json\.gz|\.write-[a-f0-9]{32}\.tmp')
COMPUTED_NAME = re.compile(r'computed-([a-f0-9]{64})\.json\.gz')
CUSTODY_SCHEMA = 'rc6.cold-computed-custody.v1'


def _native():
    native = p._native_json_bound
    if native is None or any(not callable(getattr(native, name, None)) for name in
            ('snapshot_context', 'snapshot_encode', 'snapshot_decode', 'snapshot_batch')):
        raise ValueError('SHADOW_COLD_NATIVE_CODEC_REQUIRED')
    return native


def _identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _guard(root, *, memory=True):
    if shutil.disk_usage(root).free < RESERVE:
        raise ValueError('SHADOW_COLD_DISK_RESERVE_BREACHED')
    if memory:
        available = None
        with open('/proc/meminfo', encoding='ascii') as stream:
            for line in stream:
                if line.startswith('MemAvailable:'):
                    available = int(line.split()[1]) * 1024
                    break
        if available is None or available <= 128 * 1024**2:
            raise ValueError('SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED')


class Directory:
    """Anchor all private I/O to a checked directory fd, including rename."""
    def __init__(self, files, *, create=False, custody=False):
        self.files, self.root = files, files.root / ('computed-custody' if custody else 'cold-audit')
        self.allowed_names = CUSTODY_NAMES if custody else NAME
        if create:
            if files.lock is None:
                raise ValueError('SHADOW_COLD_WRITER_REQUIRED')
            self.root.mkdir(mode=0o700, exist_ok=True)
        self.fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(self.fd)
        if (info.st_uid != os.getuid() and (create or os.getuid() != 0) or
                stat.S_IMODE(info.st_mode) & 0o077):
            os.close(self.fd)
            raise ValueError('SHADOW_COLD_PRIVATE_DIRECTORY_REQUIRED')
        self.identity = (info.st_dev, info.st_ino)
        self.owner_uid = info.st_uid

    def __enter__(self):
        return self

    def __exit__(self, *args):
        os.close(self.fd)

    def check(self, name, *, write=False):
        if not isinstance(name, str) or self.allowed_names.fullmatch(name) is None:
            raise ValueError('SHADOW_COLD_BASENAME_REQUIRED')
        info = self.root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != self.identity
                or info.st_uid != self.owner_uid or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError('SHADOW_COLD_DIRECTORY_CHANGED')
        if write and self.files.lock is None:
            raise ValueError('SHADOW_COLD_WRITER_REQUIRED')
        return name

    def open(self, name, *, create=False):
        self.check(name, write=create)
        flags = os.O_NOFOLLOW | (os.O_RDWR | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY)
        fd = os.open(name, flags, 0o600, dir_fd=self.fd)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_uid != self.owner_uid or stat.S_IMODE(info.st_mode) & 0o077):
            os.close(fd)
            raise ValueError('SHADOW_COLD_PRIVATE_FILE_REQUIRED')
        return os.fdopen(fd, 'w+b' if create else 'rb', buffering=0)

    def read(self, name):
        try:
            with self.open(name) as stream:
                raw = stream.read(256 * 1024 + 1)
        except FileNotFoundError:
            return None
        if len(raw) > 256 * 1024:
            raise ValueError('SHADOW_COLD_MANIFEST_BOUND')
        envelope = json.loads(raw)
        if (type(envelope) is not dict or set(envelope) != {'payload', 'sha256'} or
                not isinstance(envelope['payload'], dict) or
                p.digest(envelope['payload']) != envelope['sha256']):
            raise ValueError('SHADOW_COLD_MANIFEST_HASH')
        return envelope['payload']

    def write(self, name, payload):
        self.check(name, write=True)
        # Refuse a pre-existing alias even though rename itself is fd-anchored.
        try:
            with self.open(name):
                pass
        except FileNotFoundError:
            pass
        raw = ENCODER.encode({'payload': payload, 'sha256': p.digest(payload)}).encode('ascii')
        if len(raw) > 256 * 1024:
            raise ValueError('SHADOW_COLD_MANIFEST_BOUND')
        temp = '.write-' + uuid.uuid4().hex + '.tmp'
        try:
            with self.open(temp, create=True) as stream:
                _write_all(stream, raw)
                os.fsync(stream.fileno())
            os.replace(temp, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            os.fsync(self.fd)
        finally:
            try:
                os.unlink(temp, dir_fd=self.fd)
            except FileNotFoundError:
                pass

    def remove(self, name):
        self.check(name, write=True)
        with self.open(name):
            pass
        os.unlink(name, dir_fd=self.fd)
        os.fsync(self.fd)

    def entries(self):
        names = os.listdir(self.fd)
        if len(names) > 512:
            raise ValueError('SHADOW_COLD_FILE_COUNT_BOUND')
        result = []
        for name in names:
            self.check(name)
            with self.open(name) as stream:
                result.append((name, os.fstat(stream.fileno())))
        return result


def _write_all(stream, data):
    pending = memoryview(data)
    while pending:
        count = stream.write(pending)
        if not count:
            raise OSError('SHADOW_COLD_SHORT_WRITE')
        pending = pending[count:]


def _hash(stream, offset=0, length=None, *, guard=None):
    digest = hashlib.sha256()
    stream.seek(offset)
    length = os.fstat(stream.fileno()).st_size - offset if length is None else length
    while length:
        if guard:
            guard()
        chunk = stream.read(min(length, BLOCK))
        if not chunk:
            raise ValueError('SHADOW_COLD_TRUNCATED')
        digest.update(chunk)
        length -= len(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class SnapshotValue(CanonicalJSONStream):
    owner: object
    descriptor: dict

    def iter_bytes(self):
        yield from self.owner.expand(self.descriptor)


class Snapshot:
    """One cut's complete actual input, captured at original final-use sites."""
    def __init__(self, files, *, should_abort=None, custody_should_abort=None):
        if (should_abort is not None and not callable(should_abort)
                or custody_should_abort is not None and not callable(custody_should_abort)):
            raise ValueError('SHADOW_COLD_CANCEL_CALLBACK_INVALID')
        self.should_abort = should_abort or (lambda: False)
        self.custody_should_abort = custody_should_abort or self.should_abort
        self.files = files
        self.ident = uuid.uuid4().hex
        self.temp = '.capture-' + self.ident + '.tmp'
        self.pack = self.ident + '.pack'
        self.stream = self.directory = None
        self.profile, self.ranges = [], []
        self.total_bytes = self.last_sync = self.external_bytes = 0
        self.context = None
        self.active, self.pending = set(), bytearray()
        self.sealed = False

    def __enter__(self):
        self.codec = _native()  # Immutable process code, validated once per cut.
        self.directory = Directory(self.files, create=True)
        try:
            ensure_idle(self.files, directory=self.directory)
            recover_report_capacity(self.files, directory=self.directory, should_abort=self.custody_should_abort)
            self.retained_pack_bytes = _retained_pack_bytes(self.files, self.directory)
            if self.retained_pack_bytes >= PACK_LIMIT:
                raise ValueError('SHADOW_COLD_PACK_QUOTA')
            if shutil.disk_usage(self.files.root).free < RESERVE + (512 + 64) * 1024**2:
                raise ValueError('SHADOW_COLD_DISK_ADMISSION_BLOCKED')
            # Anonymous until sealed: no mutable pathname can be copied or
            # mistaken for durable input by a concurrent filesystem reader.
            self.directory.check(self.pack, write=True)
            fd = os.open('.', os.O_RDWR | os.O_TMPFILE, 0o600, dir_fd=self.directory.fd)
            self.stream = os.fdopen(fd, 'w+b', buffering=0)
            info = os.fstat(fd)
            if info.st_nlink != 0 or not stat.S_ISREG(info.st_mode):
                raise ValueError('SHADOW_COLD_ANONYMOUS_CAPTURE_REQUIRED')
            self.capture_identity = (info.st_dev, info.st_ino)
        except BaseException:
            if self.stream is not None:
                self.stream.close()
            self.directory.__exit__()
            raise
        return self

    def __exit__(self, *args):
        if self.stream is not None:
            self.stream.close()
        if self.directory is not None:
            if not self.sealed:
                # This input never acquired a durable manifest or a HOT cut.
                try:
                    self.directory.remove(self.temp)
                except FileNotFoundError:
                    pass
            self.directory.__exit__()

    def _sync(self):
        info = os.fstat(self.stream.fileno())
        if info.st_nlink != 0 or (info.st_dev, info.st_ino) != self.capture_identity:
            raise ValueError('SHADOW_COLD_CAPTURE_IDENTITY_CHANGED')
        os.fsync(self.stream.fileno())
        if hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(self.stream.fileno(), self.last_sync,
                            self.total_bytes-self.last_sync, os.POSIX_FADV_DONTNEED)
        self.last_sync = self.total_bytes

    def _frame(self, kind, raw):
        if not 0 < len(raw) <= PIECE:
            raise ValueError('SHADOW_COLD_FRAME_BOUND')
        frame = FRAME.pack(kind, len(raw)) + hashlib.sha256(raw).digest() + raw
        if (type(self.external_bytes) is not int or not 0 <= self.external_bytes <= 64*1024**2
                or self.retained_pack_bytes + self.total_bytes + len(frame) > PACK_LIMIT):
            raise ValueError('SHADOW_COLD_PACK_QUOTA')
        if self.total_bytes-self.last_sync+len(frame) > 8*1024**2:
            if self.should_abort():
                raise ValueError('SHADOW_COLD_CAPTURE_CANCELLED')
            self._sync()
            _guard(self.files.root)
        if shutil.disk_usage(self.files.root).free < RESERVE + len(frame):
            raise ValueError('SHADOW_COLD_DISK_RESERVE_BREACHED')
        _write_all(self.stream, frame)
        self.hasher.update(frame)
        self.segment_hash.update(frame)
        self.total_bytes += len(frame)

    def _flush(self):
        if self.pending:
            raw = bytes(self.pending)
            self.pending.clear()
            self._frame(b'J', raw)

    def record(self, kind, raw):
        if kind == b'J':
            pending = memoryview(raw)
            while pending:
                count = min(BLOCK-len(self.pending), len(pending))
                self.pending.extend(pending[:count])
                pending = pending[count:]
                if len(self.pending) == BLOCK:
                    self._flush()
        else:
            self._flush()
            self._frame(kind, raw)

    def literal(self, value):
        for at in range(0, len(value), BLOCK):
            self.record(b'J', value[at:at+BLOCK].encode('ascii'))

    def value(self, value, depth=0):
        if depth > 128:
            raise ValueError('SHADOW_COLD_CAPTURE_DEPTH')
        if type(value) is SnapshotValue:
            desc = value.descriptor
            if value.owner is not self or desc not in self.ranges or desc['offset']+desc['length'] > self.offset:
                raise ValueError('SHADOW_COLD_REFERENCE_NOT_BACKWARD')
            self.record(b'R', REFERENCE.pack(desc['offset'], desc['length'], bytes.fromhex(desc['sha256'])))
            return
        captured = self.codec.snapshot_encode(value, self.context)
        if captured is not None:
            # Pay the canonical encoding cost while the original value is
            # still owned by HOT. The durable frame remains the exact ASCII
            # bytes of that value, so COLD need only verify/copy it. On the
            # current shared Droplet, decoding and re-encoding 12k native
            # frames consumed most of the original 30-second COLD budget.
            self.record(b'J', ENCODER.encode(value).encode('ascii'))
            return
        if not isinstance(value, (dict, list, tuple)):
            # Preserve stdlib default=str and oversized leaf semantics before
            # HOT publication; no arbitrary object is ever decoded in COLD.
            for chunk in p.canonical_ascii_chunks(value):
                self.record(b'J', chunk)
            return
        marker = id(value)
        if marker in self.active:
            raise ValueError('SHADOW_COLD_CAPTURE_CYCLE')
        self.active.add(marker)
        try:
            if isinstance(value, dict):
                self.literal('{')
                for index, key in enumerate(sorted(value)):
                    if index:
                        self.literal(',')
                    encoded_key = ENCODER.encode({key: None})
                    self.literal(encoded_key[1:-len(':null}')] + ':')
                    self.value(value[key], depth+1)
                self.literal('}')
            else:
                self.literal('[')
                offset = 0
                while offset < len(value):
                    group = list(value[offset:offset+16])
                    captured = self.codec.snapshot_batch(group, self.context)
                    if offset:
                        self.literal(',')
                    if captured is not None:
                        raw, consumed = captured
                        if type(consumed) is not int or not 1 <= consumed <= len(group):
                            raise ValueError('SHADOW_COLD_BATCH_PROGRESS_REQUIRED')
                        canonical = ENCODER.encode(group[:consumed]).encode('ascii')
                        self.record(b'J', canonical[1:-1])
                    else:
                        self.value(value[offset], depth+1)
                        consumed = 1
                    offset += consumed
                self.literal(']')
        finally:
            self.active.remove(marker)

    def stage(self, role, value):
        if self.should_abort():
            raise ValueError('SHADOW_COLD_CAPTURE_CANCELLED')
        if self.sealed or self.stream is None or self.stream.closed:
            raise ValueError('SHADOW_COLD_CAPTURE_ALREADY_SEALED_OR_CLOSED')
        if not re.fullmatch('[A-Za-z0-9_]{1,64}', role) or len(self.ranges) >= 64:
            raise ValueError('SHADOW_COLD_ROLE_BOUND')
        wall, cpu = time.monotonic(), time.process_time()
        if not self.ranges:
            self.hasher = hashlib.sha256()
        self.offset = self.total_bytes
        self.segment_hash = hashlib.sha256()
        self.context = self.codec.snapshot_context(p.FrozenJSONDict, p._FrozenEmptyList)
        self.value(value)
        self._flush()
        self._sync()
        desc = {'role': role, 'offset': self.offset, 'length': self.total_bytes-self.offset,
                'sha256': self.segment_hash.hexdigest()}
        self.ranges.append(desc)
        self.profile.append({'role': role, 'snapshot_bytes': desc['length'],
                             'wall_seconds': round(time.monotonic()-wall, 6),
                             'cpu_seconds': round(time.process_time()-cpu, 6)})
        return SnapshotValue(self, desc)

    def seal(self, payload, *, source_as_of, configuration):
        root = self.stage('full_computed_root', payload).descriptor
        self._sync()
        if self.should_abort():
            raise ValueError('SHADOW_COLD_CAPTURE_CANCELLED')
        # linkat(AT_SYMLINK_FOLLOW) through our checked fd publishes the SAME
        # O_TMPFILE inode. It cannot overwrite an existing target. /proc is
        # required explicitly; unsupported capability fails before CURRENT.
        self.directory.check(self.pack, write=True)
        self.directory.entries()  # Unknown namespace entries still fail closed.
        before = os.fstat(self.stream.fileno())
        os.link('/proc/self/fd/'+str(self.stream.fileno()), self.pack,
                dst_dir_fd=self.directory.fd, follow_symlinks=True)
        linked = os.stat(self.pack, dir_fd=self.directory.fd, follow_symlinks=False)
        if (linked.st_dev, linked.st_ino) != (before.st_dev, before.st_ino) or linked.st_nlink != 1:
            raise ValueError('SHADOW_COLD_ATOMIC_LINK_IDENTITY')
        os.fsync(self.directory.fd)
        self.stream.close()
        self.stream = None
        with self.directory.open(self.pack) as stream:
            identity = _identity(os.fstat(stream.fileno()))
        sealed_at = time.time()
        manifest = {'epoch': EPOCH, 'snapshot_id': self.ident, 'pack': self.pack,
                    'pack_identity': identity, 'pack_sha256': self.hasher.hexdigest(),
                    'pack_bytes': self.total_bytes, 'root': root, 'segments': self.ranges,
                    'source_as_of': source_as_of, 'configuration_fingerprint': configuration,
                    'sealed_at': sealed_at, 'deadline_at': sealed_at+DEADLINE}
        self.directory.write('manifest-'+self.ident+'.json', manifest)
        self.directory.write('queue.json', {'snapshot_id': self.ident, 'manifest_sha256': p.digest(manifest),
                                          'state': 'PENDING'})
        self.sealed = True
        return {'schema': 'rc6.computed-audit-reference.v2', 'state': 'PENDING',
                'snapshot_id': self.ident, 'manifest_sha256': p.digest(manifest), 'epoch': EPOCH,
                'source_as_of': source_as_of, 'configuration_fingerprint': configuration,
                'deadline_at': manifest['deadline_at']}

    def expand(self, descriptor):
        yield from _expand(self.directory, self.pack, descriptor, self.ranges,
                           source_fd=None if self.sealed else self.stream.fileno())


def _descriptor(desc, maximum):
    if (not isinstance(desc, dict) or type(desc.get('offset')) is not int or
            type(desc.get('length')) is not int or not 0 <= desc['offset'] < maximum or
            not 0 < desc['length'] <= maximum-desc['offset'] or
            not re.fullmatch('[a-f0-9]{64}', str(desc.get('sha256', '')))):
        raise ValueError('SHADOW_COLD_SEGMENT_BOUND')


class _Cursor:
    # pread keeps each recursive segment's position independent of the live
    # anonymous capture fd. dup/seek would share its open-file-description.
    def __init__(self, fd):
        self.fd, self.position = os.dup(fd), 0
    def __enter__(self): return self
    def __exit__(self, *args): os.close(self.fd)
    def fileno(self): return self.fd
    def seek(self, offset): self.position = offset
    def tell(self): return self.position
    def read(self, count):
        value = os.pread(self.fd, count, self.position)
        self.position += len(value)
        return value


def _expand(directory, name, desc, segments, *, depth=0, check=None,
            source_fd=None, pack_prevalidated=False):
    if depth > 32:
        raise ValueError('SHADOW_COLD_REFERENCE_DEPTH')
    with (directory.open(name) if source_fd is None else _Cursor(source_fd)) as stream:
        _descriptor(desc, os.fstat(stream.fileno()).st_size)
        # COLD has already hashed the *entire sealed pack* against its durable
        # manifest before opening the report temp file. Rehashing each segment
        # here rereads ~200 MiB while competing with gzip on the 1 GiB host.
        # HOT/unsealed expansion still verifies each segment independently.
        if not pack_prevalidated and _hash(stream, desc['offset'], desc['length'], guard=check) != desc['sha256']:
            raise ValueError('SHADOW_COLD_SEGMENT_HASH')
        stream.seek(desc['offset'])
        end = desc['offset']+desc['length']
        native = _native()
        context = native.snapshot_context()
        while stream.tell() < end:
            if check:
                check()
            header = stream.read(FRAME.size)
            if len(header) != FRAME.size:
                raise ValueError('SHADOW_COLD_HEADER_TRUNCATED')
            kind, size = FRAME.unpack(header)
            if not 0 < size <= PIECE or stream.tell()+32+size > end:
                raise ValueError('SHADOW_COLD_FRAME_BOUND')
            expected, raw = stream.read(32), stream.read(size)
            if hashlib.sha256(raw).digest() != expected:
                raise ValueError('SHADOW_COLD_FRAME_HASH')
            if kind == b'R':
                if size != REFERENCE.size:
                    raise ValueError('SHADOW_COLD_REFERENCE_SHAPE')
                start, count, checksum = REFERENCE.unpack(raw)
                child = {'offset': start, 'length': count, 'sha256': checksum.hex()}
                if start+count > desc['offset'] or not any(
                        all(s.get(k) == v for k, v in child.items()) for s in segments):
                    raise ValueError('SHADOW_COLD_REFERENCE_NOT_BACKWARD')
                yield from _expand(directory, name, child, segments, depth=depth+1,
                                   check=check, source_fd=source_fd,
                                   pack_prevalidated=pack_prevalidated)
            elif kind == b'J':
                if not raw.isascii():
                    raise ValueError('SHADOW_COLD_LITERAL_ASCII')
                yield raw
            elif kind in (b'P', b'A'):
                value = native.snapshot_decode(raw, context)
                if kind == b'A' and (type(value) is not list or len(value) > 16):
                    raise ValueError('SHADOW_COLD_BATCH_TYPE')
                encoded = ENCODER.encode(value).encode('ascii')
                yield encoded[1:-1] if kind == b'A' else encoded
            else:
                raise ValueError('SHADOW_COLD_FRAME_TYPE')


def _retained_pack_bytes(files,directory):
    retained = sum(info.st_size for name,info in directory.entries() if name.endswith(('.pack','.tmp')))
    path=files.root/'computed-custody'
    if path.exists() or path.is_symlink():
        with Directory(files,custody=True) as custody:
            entries=custody.entries()
            archived=sum(info.st_size for _,info in entries)
            if archived > min(CUSTODY_LIMIT,files.maximum_bytes):
                raise ValueError('SHADOW_CUSTODY_CAPACITY_REACHED')
            retained += archived
    return retained


def _archived_capacity_cut(files, reference, ident, check):
    """Exactly the canonical stopped deploy archive, never arbitrary missing refs."""
    snapshot=reference.get('snapshot_id')
    root=files.root
    if (not isinstance(snapshot,str) or not IDENT.fullmatch(snapshot) or
            root.name != 'dynamic-shadow' or root.parent.name != 'observer_v17.db' or
            root.parents[1].name != 'artifacts' or root.parents[2].name != 'paper_v17'):
        raise ValueError('SHADOW_CUSTODY_ARCHIVED_CUT_UNVERIFIED')
    from scripts import rc6_cold2_quarantine as archive_reader
    deploy=root.parents[3]/'deploy'
    archive=deploy/('rc6-failed-cold-'+snapshot)
    for path in (deploy,archive):
        if path.is_symlink() or not path.is_dir():
            raise ValueError('SHADOW_CUSTODY_ARCHIVED_CUT_UNVERIFIED')
    archive_reader.directory(archive)
    q=archive_reader.envelope(archive/'quarantine.json')
    metadata_paths={'manifest_file_sha256':archive/('manifest-'+snapshot+'.json'),
                    'receipt_sha256':archive/('receipt-'+snapshot+'.json'),
                    'queue_sha256':archive/'queue.json'}
    m=archive_reader.envelope(metadata_paths['manifest_file_sha256'],cold=True)
    receipt=archive_reader.envelope(metadata_paths['receipt_sha256'],cold=True)
    queue=archive_reader.envelope(metadata_paths['queue_sha256'],cold=True)
    for field,path in metadata_paths.items():
        if q.get(field) != archive_reader.sha(path):
            raise ValueError('SHADOW_CUSTODY_ARCHIVED_METADATA_CHANGED')
    pack=archive/(snapshot+'.pack')
    info=archive_reader.regular(pack,bound=PACK_LIMIT)
    if (q.get('schema') != 'rc6.issue624.cold2.successor.v1' or q.get('state') != 'QUARANTINED_FAILED'
            or q.get('snapshot_id') != snapshot or q.get('revoked_cut') != ident
            or q.get('old_cut_revoked') is not True or type(q.get('real_orders_sent')) is not int
            or q['real_orders_sent'] != 0 or q.get('failed_computed_report') is not None
            or p.digest(m) != reference.get('manifest_sha256') or p.digest(m) != q.get('manifest_sha256')
            or m.get('epoch') != EPOCH or m.get('snapshot_id') != snapshot
            or m.get('pack') != pack.name or m.get('pack_bytes') != info.st_size
            or m.get('deadline_at') != m.get('sealed_at',0)+DEADLINE
            or m.get('deadline_at') != reference.get('deadline_at')
            or m.get('source_as_of') != reference.get('source_as_of')
            or m.get('configuration_fingerprint') != reference.get('configuration_fingerprint')
            or m.get('pack_sha256') != q.get('pack_sha256') or q.get('pack_bytes') != info.st_size
            or _identity(info)[:4] != m.get('pack_identity',[])[:4]
            or receipt.get('state') != 'FAILED' or receipt.get('snapshot_id') != snapshot
            or receipt.get('manifest_sha256') != p.digest(m)
            or receipt.get('error_code') != 'SHADOW_EVIDENCE_CAPACITY_REACHED'
            or receipt.get('error_phase') != 'REPORT_WRITE'
            or not m['sealed_at'] <= receipt.get('failed_at',0) <= m['deadline_at']
            or queue.get('state') != 'FAILED' or queue.get('snapshot_id') != snapshot
            or queue.get('manifest_sha256') != p.digest(m)):
        raise ValueError('SHADOW_CUSTODY_ARCHIVED_CUT_UNVERIFIED')
    # Host archive operation already hashed every original byte. Rechecking
    # sealed inode/mtime and full digest here occurs only when new local
    # custody is actually required, never on normal healthy/OPEN cadence.
    with pack.open('rb',buffering=0) as stream:
        if _hash(stream,guard=check) != m['pack_sha256']:
            raise ValueError('SHADOW_CUSTODY_ARCHIVED_PACK_CHANGED')
    return receipt


def _custody_refs(files, directory, check):
    """Verify retained cuts and *all* receipts before considering a report unbound."""
    refs, verify_windows = set(), []
    cuts = sorted(files.root.glob('cut-*.json.gz'))
    if len(cuts) > p.DASHBOARD_GENERATIONS_RETAINED + 1:
        raise ValueError('SHADOW_CUSTODY_CUT_BOUND')
    pointer = files.read('CURRENT.json')
    if bool(pointer) != bool(cuts) or pointer and pointer.get('file') not in {x.name for x in cuts}:
        raise ValueError('SHADOW_CUSTODY_CURRENT_UNVERIFIED')
    for path in cuts:
        check()
        if not re.fullmatch(r'cut-[a-f0-9]{64}\.json\.gz', path.name):
            raise ValueError('SHADOW_CUSTODY_CUT_IDENTITY')
        # Dashboard cut publication bounds raw envelope to 4 MiB.
        cut = p.EvidenceFiles(files.root,payload_limit=4*1024**2).read(path.name)
        manifest = cut['manifest']
        ident = path.name[4:-8]
        if manifest['generation_id'] != ident:
            raise ValueError('SHADOW_CUSTODY_CUT_IDENTITY')
        for role in ('report','status'):
            member = cut[role]
            if (member['generation_id'] != ident or member['real_routes'] != 'NOT_CALLED'
                    or type(member['real_orders_sent']) is not int or member['real_orders_sent'] != 0
                    or member.get('source_watermark') != manifest.get('source_watermark')
                    or member.get('as_of') != manifest.get('source_watermark',{}).get('as_of')
                    or member.get('configuration_fingerprint') != manifest.get('configuration_fingerprint')
                    or p.digest(member) != manifest['files'][role]['payload_digest']):
                raise ValueError('SHADOW_CUSTODY_CUT_BINDING')
        if path.name == pointer['file'] and (pointer['manifest_sha256'] != p.digest(manifest)
                or pointer['generation_id'] != ident or pointer['sequence'] != manifest['sequence']):
            raise ValueError('SHADOW_CUSTODY_CURRENT_UNVERIFIED')
        reference = cut['report'].get('computed_report')
        if not isinstance(reference, dict):
            raise ValueError('SHADOW_CUSTODY_CUT_REFERENCE')
        if reference.get('schema') == 'rc6.computed-audit-reference.v2':
            if (reference.get('source_as_of') != cut['status']['as_of']
                    or reference.get('configuration_fingerprint') != manifest.get('configuration_fingerprint')):
                raise ValueError('SHADOW_CUSTODY_CUT_REFERENCE')
            snapshot=reference.get('snapshot_id')
            if not isinstance(snapshot,str) or not IDENT.fullmatch(snapshot):
                raise ValueError('SHADOW_CUSTODY_CUT_RECEIPT_UNVERIFIED')
            manifest_path='manifest-'+snapshot+'.json'
            receipt_path='receipt-'+snapshot+'.json'
            if directory.read(manifest_path) is None and directory.read(receipt_path) is None:
                # CURRENT or previous retained cut can be the specifically
                # revoked CAPACITY archive. Other missing references fail.
                _archived_capacity_cut(files,reference,ident,check)
            else:
                m = _manifest(directory, reference)
                receipt = directory.read(receipt_path)
                if (receipt is None or receipt.get('manifest_sha256')!=p.digest(m)
                        or receipt.get('snapshot_id') != snapshot):
                    raise ValueError('SHADOW_CUSTODY_CUT_RECEIPT_UNVERIFIED')
        elif (COMPUTED_NAME.fullmatch(str(reference.get('file','')))
                and reference.get('sha256') == COMPUTED_NAME.fullmatch(reference['file']).group(1)):
            refs.add(reference['file'])
        else:
            raise ValueError('SHADOW_CUSTODY_CUT_REFERENCE')
    for name, _ in directory.entries():
        check()
        if not name.startswith('receipt-'):
            continue
        receipt = directory.read(name)
        ident = name[8:-5]
        if receipt.get('snapshot_id') != ident:
            raise ValueError('SHADOW_CUSTODY_RECEIPT_IDENTITY')
        state = receipt.get('state')
        if state == 'ABORTED_UNPUBLISHED':
            continue
        if state not in ('COMPLETE','FAILED'):
            raise ValueError('SHADOW_CUSTODY_RECEIPT_STATE')
        # COMPLETE and FAILED receipts both remain evidence; a previous
        # COMPLETE embedded by a failed re-verification also retains a report.
        m = _manifest(directory, receipt)
        for row in (receipt,receipt.get('previous_receipt',{})):
            record = row.get('computed_report')
            if record is not None:
                if not COMPUTED_NAME.fullmatch(str(record.get('file',''))):
                    raise ValueError('SHADOW_CUSTODY_RECEIPT_REFERENCE')
                refs.add(record['file'])
                if row.get('state') == 'COMPLETE' and state == 'COMPLETE':
                    stream, identity = _report_identity(files, record)
                    with stream:
                        if identity != row.get('computed_identity'):
                            raise ValueError('SHADOW_CUSTODY_BOUND_REPORT_CHANGED')
        # A failed REPORT_VERIFY may not name its already written gzip.
        # Do not move any report in that failure's original write window.
        if (state == 'FAILED' and receipt.get('error_phase') == 'REPORT_VERIFY'):
            failed_at = receipt.get('failed_at')
            if type(failed_at) not in (int,float) or failed_at < m['sealed_at']:
                raise ValueError('SHADOW_CUSTODY_FAILURE_CLOCK')
            verify_windows.append((m['sealed_at'],failed_at+5))
    return refs, verify_windows


def _private_report(rootfd, name, owner):
    fd = os.open(name, os.O_RDONLY|os.O_NOFOLLOW, dir_fd=rootfd)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != owner or stat.S_IMODE(info.st_mode)&0o077:
        os.close(fd)
        raise ValueError('SHADOW_CUSTODY_PRIVATE_REPORT_REQUIRED')
    return os.fdopen(fd,'rb'),info


def _report_checksums(stream, raw_digest, check):
    """Verify both compressed bytes and canonical content-address; bounded I/O."""
    if not 0 < os.fstat(stream.fileno()).st_size <= CUSTODY_LIMIT:
        raise ValueError('SHADOW_CUSTODY_REPORT_BOUND')
    before = _identity(os.fstat(stream.fileno()))
    compressed = _hash(stream, guard=check)
    stream.seek(0)
    hashed, raw_bytes = hashlib.sha256(), 0
    with gzip.GzipFile(fileobj=stream,mode='rb') as zipped:
        while chunk := zipped.read(BLOCK):
            raw_bytes += len(chunk)
            if raw_bytes > PACK_LIMIT:
                raise ValueError('SHADOW_CUSTODY_REPORT_BOUND')
            hashed.update(chunk)
            check()
    if hashed.hexdigest() != raw_digest or _identity(os.fstat(stream.fileno())) != before:
        raise ValueError('SHADOW_CUSTODY_REPORT_HASH')
    return compressed, raw_bytes


def _write_immutable(directory, name, payload):
    old = directory.read(name)
    if old is None:
        directory.write(name,payload)
    elif old != payload:
        raise ValueError('SHADOW_CUSTODY_RECORD_CHANGED')


def _move_custody(files, custody, rootfd, intent, refs, verify_windows, check, before_move=lambda:None):
    key = p.digest(intent)
    source = intent['source_name']
    target = 'computed-'+key+'.json.gz'
    if (set(intent)!={'schema','source_name','identity','compressed_bytes','compressed_sha256','raw_bytes','raw_sha256'}
            or intent.get('schema') != CUSTODY_SCHEMA or
            type(intent.get('identity')) is not list or len(intent['identity'])!=5
            or any(type(x) is not int or x<0 for x in intent['identity'])
            or not re.fullmatch('[a-f0-9]{64}',str(intent.get('compressed_sha256','')))
            or type(intent.get('raw_bytes')) is not int or not 0<intent['raw_bytes']<=PACK_LIMIT
            or not COMPUTED_NAME.fullmatch(source) or
            intent.get('raw_sha256') != COMPUTED_NAME.fullmatch(source).group(1)
            or intent.get('identity',[None])[2] != intent.get('compressed_bytes')):
        raise ValueError('SHADOW_CUSTODY_INTENT_BINDING')
    completion = custody.read('complete-'+key+'.json')
    def destination():
        try:
            return _private_report(custody.fd,target,custody.owner_uid)
        except FileNotFoundError:
            return None
    dest = destination()
    if completion is not None:
        if dest is None:
            raise ValueError('SHADOW_CUSTODY_REPORT_MISSING')
        stream,info = dest
        with stream:
            if completion != {'schema':CUSTODY_SCHEMA,'intent_sha256':key,'state':'PRESERVED',
                               'identity':_identity(info)}:
                raise ValueError('SHADOW_CUSTODY_COMMIT_CHANGED')
        return
    if dest is None:
        if source in refs:
            raise ValueError('SHADOW_CUSTODY_REFERENCED')
        stream,info = _private_report(rootfd,source,custody.owner_uid)
        with stream:
            if (_identity(info) != intent['identity'] or
                    any(low <= info.st_mtime_ns/1e9 <= high for low,high in verify_windows)
                    or _hash(stream,guard=check) != intent['compressed_sha256']):
                raise ValueError('SHADOW_CUSTODY_SOURCE_CHANGED')
        # Existing exclusive writer, private checked namespace, same-device
        # atomic rename. No unlink or copy-delete of original report bytes.
        check(force=True)
        before_move()
        check(force=True)
        custody.check(target,write=True)
        os.rename(source,target,src_dir_fd=rootfd,dst_dir_fd=custody.fd)
        os.fsync(rootfd)
        os.fsync(custody.fd)
        dest = destination()
    stream,info = dest
    with stream:
        # Rename changes ctime; original dev/inode/size/mtime and exact bytes
        # still bind the intent. Completion captures the new physical ctime.
        if (_identity(info)[:4] != intent['identity'][:4] or
                _hash(stream,guard=check) != intent['compressed_sha256']):
            raise ValueError('SHADOW_CUSTODY_DESTINATION_CHANGED')
    check(force=True)
    _write_immutable(custody,'complete-'+key+'.json',
                     {'schema':CUSTODY_SCHEMA,'intent_sha256':key,
                      'state':'PRESERVED','identity':_identity(info)})


def recover_report_capacity(files, *, directory, should_abort=None, before_move=lambda:None):
    """Before a new HOT capture, preserve unbound legacy reports on pressure.

    No existing live limit is raised. A full archive, invalid reference, or
    unresolved transaction fails closed before a new sealed input is created.
    The archive is only used by COLD owners holding the existing writer lock.
    """
    if files.lock is None:
        raise ValueError('SHADOW_COLD_WRITER_REQUIRED')
    if should_abort is not None and not callable(should_abort) or not callable(before_move):
        raise ValueError('SHADOW_CUSTODY_ABORT_CALLBACK_INVALID')
    deadline, last_checked=time.monotonic()+DEADLINE,0.0
    def check(force=False):
        nonlocal last_checked
        now=time.monotonic()
        if now>deadline:
            raise ValueError('SHADOW_CUSTODY_DEADLINE')
        if force or now-last_checked >= .25:
            if should_abort is not None and should_abort():
                raise ValueError('SHADOW_CUSTODY_CANCELLED')
            _guard(files.root)
            last_checked=now
    computed = []
    for path in files.root.glob('computed-*.json.gz'):
        if not COMPUTED_NAME.fullmatch(path.name):
            raise ValueError('SHADOW_CUSTODY_COMPUTED_NAME')
        info = path.lstat()
        computed.append((path.name,info.st_size,info.st_mtime_ns/1e9))
    floor = max((size for _,size,_ in computed),default=0)
    cap = files._report_capacity(staged_entry=True)
    pressure = cap['entries'] > cap['entry_limit'] or cap['bytes'] + floor > cap['byte_limit']
    exists = (files.root/'computed-custody').exists() or (files.root/'computed-custody').is_symlink()
    if not pressure and not exists:
        return
    # Avoid full cut/receipt scans on a healthy cadence; only pressure and
    # actual unfinished archival intents trigger a bounded reconciliation.
    if exists and not pressure:
        with Directory(files,custody=True) as custody:
            names = {n for n,_ in custody.entries()}
            intent_keys={n[7:-5] for n in names if n.startswith('intent-')}
            expected={kind+key+suffix for key in intent_keys for kind,suffix in
                      (('intent-','.json'),('complete-','.json'),('computed-','.json.gz'))}
            if names==expected:
                for key in intent_keys:
                    intent=custody.read('intent-'+key+'.json')
                    if p.digest(intent)!=key:
                        raise ValueError('SHADOW_CUSTODY_INTENT_HASH')
                    # Already committed: metadata identity only, never reread
                    # the report bytes on healthy operational cadences.
                    _move_custody(files,custody,None,intent,set(),[],check)
                return
    check(force=True)
    refs, windows = _custody_refs(files,directory,check)
    rootfd = os.open(files.root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        rootinfo = os.fstat(rootfd)
        if rootinfo.st_uid != os.getuid() or stat.S_IMODE(rootinfo.st_mode)&0o022:
            raise ValueError('SHADOW_CUSTODY_ROOT_PRIVATE_REQUIRED')
        with Directory(files,create=True,custody=True) as custody:
            if os.fstat(custody.fd).st_dev != rootinfo.st_dev:
                raise ValueError('SHADOW_CUSTODY_SAME_FILESYSTEM_REQUIRED')
            entries = custody.entries()
            if len(entries) > 512 or sum(info.st_size for _,info in entries) > min(CUSTODY_LIMIT,files.maximum_bytes):
                raise ValueError('SHADOW_CUSTODY_CAPACITY_REACHED')
            intents = {}
            for name,_ in entries:
                if name.startswith('.write-'):
                    # Only the abandoned staging file of this exclusive
                    # writer; not an original report or committed record.
                    before_move()
                    custody.remove(name)
                elif name.startswith('intent-') and name.endswith('.json'):
                    intent = custody.read(name)
                    if name != 'intent-'+p.digest(intent)+'.json':
                        raise ValueError('SHADOW_CUSTODY_INTENT_HASH')
                    intents[name[7:-5]] = intent
            for name,_ in custody.entries():
                if name.startswith('computed-') or name.startswith('complete-'):
                    key = name.split('-',1)[1].split('.')[0]
                    if key not in intents:
                        raise ValueError('SHADOW_CUSTODY_ORPHAN')
            for intent in intents.values():
                if _retained_pack_bytes(files,directory)>PACK_LIMIT:
                    raise ValueError('SHADOW_CUSTODY_CAPACITY_REACHED')
                _move_custody(files,custody,rootfd,intent,refs,windows,check,before_move)
            if pressure:
                # Preserve all current pressure candidates, not the active
                # generation, any direct legacy cut, or any receipt witness.
                for name,size,mtime in computed:
                    if name in refs or any(low <= mtime <= high for low,high in windows):
                        continue
                    try:
                        stream,info = _private_report(rootfd,name,custody.owner_uid)
                    except FileNotFoundError:
                        continue  # A durable intent reconciled it just above.
                    with stream:
                        compressed, raw_bytes = _report_checksums(stream,COMPUTED_NAME.fullmatch(name).group(1),check)
                        intent = {'schema':CUSTODY_SCHEMA,'source_name':name,
                                  'identity':_identity(info),'compressed_bytes':info.st_size,
                                  'compressed_sha256':compressed,'raw_bytes':raw_bytes,
                                  'raw_sha256':COMPUTED_NAME.fullmatch(name).group(1)}
                    entries = custody.entries()
                    # Reserve bounded metadata staging and the moved report
                    # before publishing the intent. No disk allocation of
                    # report bytes occurs (same-inode move).
                    if (len(entries)+4 > 512 or
                            sum(item.st_size for _,item in entries)+size+4096 > min(CUSTODY_LIMIT,files.maximum_bytes)
                            or _retained_pack_bytes(files,directory)+size+4096 > PACK_LIMIT):
                        raise ValueError('SHADOW_CUSTODY_CAPACITY_REACHED')
                    check(force=True)
                    key=p.digest(intent)
                    _write_immutable(custody,'intent-'+key+'.json',intent)
                    _move_custody(files,custody,rootfd,intent,refs,windows,check,before_move)
            room = files._report_capacity(staged_entry=True)
            files._check_report_capacity({**room,'bytes':room['bytes']+floor})
    finally:
        os.close(rootfd)


def resolve_custodied_report(files, name, *, compressed_sha256=None):
    """Explicit local historical lookup, never a live health/decision endpoint.

    Require exact canonical name and optional compressed hash, verify durable
    intent/completion and both original content hashes. Ambiguity fails closed.
    Returns only a private local path; no report payload or source clock change.
    """
    if (not isinstance(name,str) or COMPUTED_NAME.fullmatch(name) is None
            or compressed_sha256 is not None and
                (not isinstance(compressed_sha256,str) or not re.fullmatch('[a-f0-9]{64}',compressed_sha256))):
        raise ValueError('SHADOW_CUSTODY_LOOKUP_INVALID')
    candidates=[]
    with Directory(files,custody=True) as custody:
        for item,_ in custody.entries():
            if not item.startswith('intent-'):
                continue
            intent=custody.read(item)
            key=p.digest(intent)
            if item != 'intent-'+key+'.json':
                raise ValueError('SHADOW_CUSTODY_INTENT_HASH')
            if intent.get('source_name')!=name or (compressed_sha256 is not None
                    and intent.get('compressed_sha256')!=compressed_sha256):
                continue
            # Metadata validation on the immutable completion record.
            if custody.read('complete-'+key+'.json') is None:
                raise ValueError('SHADOW_CUSTODY_LOOKUP_UNCOMMITTED')
            _move_custody(files,custody,None,intent,set(),[],lambda **kw:None)
            candidates.append((intent,key))
        if len(candidates)!=1:
            raise ValueError('SHADOW_CUSTODY_LOOKUP_NOT_UNIQUE')
        intent,key=candidates[0]
        target='computed-'+key+'.json.gz'
        with custody.open(target) as stream:
            if _report_checksums(stream,COMPUTED_NAME.fullmatch(name).group(1),
                                 lambda:_guard(files.root)) != (intent['compressed_sha256'],intent['raw_bytes']):
                raise ValueError('SHADOW_CUSTODY_DESTINATION_CHANGED')
        return custody.root/target


def _manifest(directory, reference):
    ident = reference.get('snapshot_id')
    if not isinstance(ident, str) or not IDENT.fullmatch(ident):
        raise ValueError('SHADOW_COLD_SNAPSHOT_ID')
    manifest = directory.read('manifest-'+ident+'.json')
    if (not isinstance(manifest, dict) or p.digest(manifest) != reference.get('manifest_sha256') or
            manifest.get('epoch') != EPOCH or reference.get('epoch', EPOCH) != EPOCH or
            manifest.get('snapshot_id') != ident or manifest.get('pack') != ident+'.pack' or
            type(manifest.get('pack_bytes')) is not int or not 0 < manifest['pack_bytes'] <= PACK_LIMIT or
            not isinstance(manifest.get('segments'), list) or not 1 <= len(manifest['segments']) <= 64 or
            manifest.get('root') != manifest['segments'][-1] or
            manifest.get('deadline_at') != manifest.get('sealed_at', 0)+DEADLINE):
        raise ValueError('SHADOW_COLD_MANIFEST_BINDING')
    for desc in manifest['segments']:
        _descriptor(desc, manifest['pack_bytes'])
    for key in ('source_as_of', 'configuration_fingerprint', 'deadline_at'):
        if key in reference and reference[key] != manifest[key]:
            raise ValueError('SHADOW_COLD_ORIGINAL_SOURCE_BINDING')
    return manifest


def _check_deadline(manifest):
    now = time.time()
    if not manifest['sealed_at'] <= now <= manifest['deadline_at']:
        raise ValueError('SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED')


def _pack_identity(directory, manifest):
    with directory.open(manifest['pack']) as stream:
        if _identity(os.fstat(stream.fileno())) != manifest['pack_identity']:
            raise ValueError('SHADOW_COLD_SEALED_INPUT_CHANGED')


def _release_pack_clean_cache(directory, manifest):
    """Advisory reclaim only for verified immutable failed pack; no global cache drop."""
    if not hasattr(os,'posix_fadvise') or not hasattr(os,'POSIX_FADV_DONTNEED'):
        return
    try:
        with directory.open(manifest['pack']) as stream:
            if _identity(os.fstat(stream.fileno())) == manifest['pack_identity']:
                os.posix_fadvise(stream.fileno(),0,0,os.POSIX_FADV_DONTNEED)
    except (OSError,ValueError):
        # Never obscure the durable first failure or claim cache reclamation.
        pass


def _report_identity(files, record):
    name = record.get('file', '')
    if (not isinstance(name, str) or not re.fullmatch('computed-[a-f0-9]{64}\\.json\\.gz', name) or
            name != 'computed-'+str(record.get('sha256'))+'.json.gz'):
        raise ValueError('SHADOW_COLD_COMPUTED_IDENTITY')
    path = files.path(name)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise ValueError('SHADOW_COLD_COMPUTED_ALIAS')
    return os.fdopen(fd, 'rb'), _identity(info)


def _verified_report(files, record, check):
    stream, before = _report_identity(files, record)
    digest, count = hashlib.sha256(), 0
    with stream, gzip.GzipFile(fileobj=stream, mode='rb') as zipped:
        while chunk := zipped.read(BLOCK):
            check()
            count += len(chunk)
            if count > 512 * 1024**2:
                raise ValueError('SHADOW_COLD_COMPUTED_RAW_BOUND')
            digest.update(chunk)
        if _identity(os.fstat(stream.fileno())) != before:
            raise ValueError('SHADOW_COLD_COMPUTED_CHANGED_DURING_VERIFICATION')
    if digest.hexdigest() != record.get('sha256') or count != record.get('raw_bytes') or before[2] != record.get('compressed_bytes'):
        raise ValueError('SHADOW_COLD_COMPUTED_HASH')
    return before


class _ParkingEvidenceError(ValueError):
    """A parking inconsistency cannot attest failure of another queued cut."""


def _expired_report(manifest, failure):
    return (isinstance(failure, dict) and failure.get('state') == 'FAILED'
            and failure.get('epoch') == EPOCH
            and failure.get('snapshot_id') == manifest['snapshot_id']
            and failure.get('manifest_sha256') == p.digest(manifest)
            and failure.get('error_code') == 'SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED'
            and failure.get('error_phase') in ('REPORT_WRITE', 'REPORT_VERIFY')
            and type(failure.get('failed_at')) in (int, float)
            and manifest['deadline_at'] < failure['failed_at'])


def _parked_queues(directory):
    files = directory.files
    parked = {}
    for path in files.root.glob('cold-expired-*.json'):
        if PARKING_RECORD.fullmatch(path.name) is None:
            continue
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != directory.owner_uid or stat.S_IMODE(info.st_mode) & 0o077):
                raise ValueError('SHADOW_COLD_PRIVATE_FILE_REQUIRED')
            record = files.read(path.name)
            queue = record.get('queue') if isinstance(record, dict) else None
            if (not isinstance(queue, dict) or queue.get('state') != 'FAILED'
                    or record.get('schema') != PARKING_SCHEMA
                    or set(record) != {'schema', 'queue', 'failure'}):
                raise ValueError('SHADOW_COLD_PARKING_RECORD_CONTRACT')
            manifest = _manifest(directory, queue)
            ident = manifest['snapshot_id']
            failure = directory.read('receipt-' + ident + '.json')
            if (not _expired_report(manifest, failure) or p.digest(record.get('failure')) != p.digest(failure)
                    or (ident in parked and p.digest(parked[ident]) != p.digest(queue))):
                raise ValueError('SHADOW_COLD_PARKING_RECORD_BINDING')
            # REPORT_WRITE and REPORT_VERIFY follow the full pack hash check.
            # Recheck the sealed file identity without rereading the retained pack.
            _pack_identity(directory, manifest)
            parked[ident] = queue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _ParkingEvidenceError('SHADOW_COLD_PARKING_EVIDENCE_INVALID') from exc
    return parked


def _release_parked_queue(directory, queue, parked):
    if queue and queue.get('snapshot_id') in parked:
        if p.digest(queue) != p.digest(parked[queue['snapshot_id']]):
            raise _ParkingEvidenceError('SHADOW_COLD_PARKING_EVIDENCE_INVALID')
        directory.remove('queue.json')
        return None
    return queue


def ensure_idle(files, *, directory=None):
    """Recover sealed-but-not-queued input, never silently discard a backlog."""
    if directory is None:
        with Directory(files, create=True) as own:
            return ensure_idle(files, directory=own)
    parked = _parked_queues(directory)
    queue = _release_parked_queue(directory, directory.read('queue.json'), parked)
    entries = directory.entries()
    # Sealing manifest is durable before queue.json. Recover that crash gap.
    pending, failed = [], []
    for name, info in entries:
        if name.startswith('receipt-'):
            if name[8:-5] in parked:
                continue
            receipt = directory.read(name)
            if receipt.get('state') == 'FAILED':
                failed.append(receipt)
        elif name.startswith('manifest-'):
            ident = name[9:-5]
            receipt = directory.read('receipt-'+ident+'.json')
            if receipt is None:
                manifest = directory.read(name)
                pending.append({'snapshot_id': ident, 'manifest_sha256': p.digest(manifest), 'state': 'PENDING'})
        elif name.startswith('.capture-') or name.startswith('.write-'):
            # Existing writer lock proves the former writer is gone. No
            # committed manifest references either temporary naming class.
            directory.remove(name)
    if failed:
        if len(failed) != 1:
            raise ValueError('SHADOW_COLD_MULTIPLE_FAILED_BACKLOGS')
        first = failed[0]
        if not queue or queue.get('state') != 'FAILED':
            directory.write('queue.json', {'snapshot_id': first['snapshot_id'],
                'manifest_sha256': first['manifest_sha256'], 'state': 'FAILED'})
        raise ValueError('SHADOW_COLD_FAILED_BACKLOG_REQUIRES_FIX_FORWARD')
    # A crash before manifest fsync cannot have published a cut. Record that
    # fact before removing only the writer-owned uncommitted pack. Completed
    # packs left after receipt/queue fsync can also be reclaimed safely.
    names = {name for name, info in entries}
    for name, info in entries:
        if not name.endswith('.pack'):
            continue
        ident = name[:-5]
        if 'manifest-'+ident+'.json' not in names:
            with directory.open(name) as stream:
                checksum = _hash(stream)
            directory.write('receipt-'+ident+'.json', {'state': 'ABORTED_UNPUBLISHED',
                'snapshot_id': ident, 'pack_identity': _identity(info), 'pack_sha256': checksum})
            directory.remove(name)
        else:
            receipt = directory.read('receipt-'+ident+'.json')
            if receipt and receipt.get('state') == 'COMPLETE':
                manifest = directory.read('manifest-'+ident+'.json')
                resolve(files, {'schema': 'rc6.computed-audit-reference.v2', 'state': 'PENDING',
                    'snapshot_id': ident, 'manifest_sha256': p.digest(manifest), 'epoch': EPOCH})
                directory.remove(name)
    if len(pending) > 1:
        raise ValueError('SHADOW_COLD_BACKLOG_BOUND')
    if (pending and queue and queue.get('state') == 'COMPLETE' and
            queue.get('snapshot_id') == pending[0]['snapshot_id']):
        raise ValueError('SHADOW_COLD_COMPLETE_RECEIPT_MISSING')
    if pending and queue != pending[0]:
        if queue and queue.get('state') not in ('COMPLETE',):
            raise ValueError('SHADOW_COLD_QUEUE_CONFLICT')
        directory.write('queue.json', pending[0])
        queue = pending[0]
    if queue and queue.get('state') == 'FAILED':
        raise ValueError('SHADOW_COLD_FAILED_BACKLOG_REQUIRES_FIX_FORWARD')
    if queue and queue.get('state') == 'PENDING':
        raise ValueError('SHADOW_COLD_PENDING_BACKPRESSURE')
    if queue and queue.get('state') != 'COMPLETE':
        raise ValueError('SHADOW_COLD_QUEUE_STATE')
    if _retained_pack_bytes(files,directory) > PACK_LIMIT:
        raise ValueError('SHADOW_COLD_PACK_QUOTA')


class _StoredValue(CanonicalJSONStream):
    def __init__(self, directory, manifest, check):
        self.directory, self.manifest, self.check = directory, manifest, check

    def iter_bytes(self):
        m = self.manifest
        # _drain verified manifest.pack_sha256 and its inode before this call.
        # Frame hashes and persisted report verification remain mandatory.
        yield from _expand(self.directory, m['pack'], m['root'], m['segments'],
                           check=self.check, pack_prevalidated=True)


def _drain(files, phase):
    """Materialize/replay one original snapshot, under the caller's writer lock."""
    phase[0] = 'NAMESPACE'
    with Directory(files, create=True) as directory:
        # Always reconcile manifest-before-queue crash gaps, including a new
        # seal beside the previous COMPLETE queue, before looking at state.
        phase[0] = 'BACKLOG_RECONCILE'
        try:
            ensure_idle(files, directory=directory)
        except ValueError as exc:
            if str(exc) != 'SHADOW_COLD_PENDING_BACKPRESSURE':
                raise
        queue = directory.read('queue.json')
        if queue is None:
            return None
        if queue.get('state') == 'FAILED':
            raise ValueError('SHADOW_COLD_FAILED_BACKLOG_REQUIRES_FIX_FORWARD')
        phase[0] = 'MANIFEST'
        manifest = _manifest(directory, queue)
        reference = {'schema': 'rc6.computed-audit-reference.v2', 'state': 'PENDING',
                     'snapshot_id': manifest['snapshot_id'], 'manifest_sha256': p.digest(manifest),
                     'epoch': EPOCH, 'source_as_of': manifest['source_as_of'],
                     'configuration_fingerprint': manifest['configuration_fingerprint'],
                     'deadline_at': manifest['deadline_at']}
        prior = directory.read('receipt-'+manifest['snapshot_id']+'.json')
        if prior is not None:
            # Crash after COMPLETE receipt fsync, before queue transition or
            # snapshot cleanup: retain the actual original completion time.
            phase[0] = 'PRIOR_RECEIPT'
            validated = resolve(files, reference)
            if queue.get('state') != 'COMPLETE':
                directory.write('queue.json', {**queue, 'state': 'COMPLETE'})
            try:
                directory.remove(manifest['pack'])
            except FileNotFoundError:
                pass
            return validated
        if queue.get('state') == 'COMPLETE':
            raise ValueError('SHADOW_COLD_COMPLETE_RECEIPT_MISSING')
        phase[0] = 'NATIVE'
        _native()
        if queue.get('state') != 'PENDING':
            raise ValueError('SHADOW_COLD_QUEUE_STATE')
        wall, cpu, monotonic_deadline = time.monotonic(), time.process_time(), time.monotonic()+DEADLINE
        checked_at = [0.0]
        def check():
            _check_deadline(manifest)
            if time.monotonic() > monotonic_deadline:
                raise ValueError('SHADOW_COLD_MONOTONIC_DEADLINE')
            if time.monotonic()-checked_at[0] >= .25:
                _guard(files.root)
                checked_at[0] = time.monotonic()
        phase[0] = 'INPUT_CHECK'
        check()
        _pack_identity(directory, manifest)
        phase[0] = 'PACK_HASH'
        with directory.open(manifest['pack']) as stream:
            if _hash(stream, guard=check) != manifest['pack_sha256']:
                raise ValueError('SHADOW_COLD_PACK_HASH')
        phase[0] = 'REPORT_WRITE'
        computed = files.write_streamed_report(_StoredValue(directory, manifest, check))
        phase[0] = 'REPORT_VERIFY'
        _pack_identity(directory, manifest)
        identity = _verified_report(files, computed, check)
        check()
        receipt = {'state': 'COMPLETE', 'epoch': EPOCH, 'snapshot_id': manifest['snapshot_id'],
                   'manifest_sha256': p.digest(manifest), 'source_as_of': manifest['source_as_of'],
                   'configuration_fingerprint': manifest['configuration_fingerprint'],
                   'computed_report': computed, 'computed_identity': identity,
                   'completed_at': time.time(), 'wall_seconds': time.monotonic()-wall,
                   'cpu_seconds': time.process_time()-cpu}
        phase[0] = 'RECEIPT_COMMIT'
        directory.write('receipt-'+manifest['snapshot_id']+'.json', receipt)
        phase[0] = 'QUEUE_COMMIT'
        directory.write('queue.json', {**queue, 'state': 'COMPLETE'})
        # Receipt+report are durable and independently verified. No reader
        # needs the snapshot once it resolves this COMPLETE attestation.
        phase[0] = 'PACK_CLEANUP'
        directory.remove(manifest['pack'])
        return receipt


def _failure_code(exc):
    """Persist only bounded internal error identifiers; never exception text."""
    args = exc.args
    code = args[0] if len(args) == 1 and type(args[0]) is str else None
    if isinstance(exc, ValueError) and code is not None and re.fullmatch(r'SHADOW_[A-Z0-9_]{1,120}', code):
        return code
    return 'UNCLASSIFIED'


def drain(files):
    """All failed transitions leave durable first-failure evidence, including
    invalid manifests, missing native APIs and COMPLETE receipt corruption.
    """
    phase = ['ENTRY']
    try:
        return _drain(files, phase)
    except _ParkingEvidenceError:
        raise
    except Exception as exc:
        with Directory(files, create=True) as directory:
            queue = directory.read('queue.json')
            if (isinstance(queue, dict) and isinstance(queue.get('snapshot_id'), str)
                    and IDENT.fullmatch(queue['snapshot_id'])):
                name = 'receipt-'+queue['snapshot_id']+'.json'
                prior = directory.read(name)
                if not isinstance(prior, dict) or prior.get('state') != 'FAILED':
                    failure = {'state': 'FAILED', 'epoch': EPOCH,
                               'snapshot_id': queue['snapshot_id'],
                               'manifest_sha256': queue.get('manifest_sha256'),
                               'failed_at': time.time(), 'error_class': type(exc).__name__,
                               'error_code': _failure_code(exc), 'error_phase': phase[0]}
                    capacity = getattr(exc, 'rc6_capacity', None)
                    if (_failure_code(exc) == 'SHADOW_EVIDENCE_CAPACITY_REACHED'
                            and isinstance(capacity, dict)
                            and set(capacity) == {'entries','entry_limit','bytes','byte_limit','staged_bytes'}
                            and all(type(v) is int and v >= 0 for v in capacity.values())):
                        failure['capacity'] = capacity
                    if prior is not None:
                        failure['previous_receipt'] = prior
                    directory.write(name, failure)
                    # A complete COLD read of a failed ~230 MiB retained pack
                    # otherwise leaves its inactive page cache charged to
                    # SHADOW on a small shared host. Never discard the file.
                    if phase[0] in ('REPORT_WRITE','REPORT_VERIFY'):
                        try:
                            _release_pack_clean_cache(directory,_manifest(directory,queue))
                        except (OSError,ValueError,KeyError,TypeError):
                            pass
                if queue.get('state') != 'FAILED':
                    directory.write('queue.json', {**queue, 'state': 'FAILED'})
        raise


def park_expired(files, release):
    """Free one failed queue slot per release, preserving its pack and receipt."""
    if not isinstance(release, str) or re.fullmatch(r"[0-9a-f]{40}", release) is None:
        return
    with Directory(files, create=True) as directory:
        queue = directory.read("queue.json")
        if not queue or queue.get("state") != "FAILED":
            return
        if _release_parked_queue(directory, queue, _parked_queues(directory)) is None:
            return
        manifest = _manifest(directory, queue)
        failed = directory.read("receipt-" + manifest["snapshot_id"] + ".json")
        if not _expired_report(manifest, failed):
            return
        _pack_identity(directory, manifest)
        name = "cold-expired-" + release + ".json"
        if files.read(name) is not None:
            return
        record = {"schema": PARKING_SCHEMA, "queue": queue, "failure": failed}
        files.write(name, record, immutable=True)
        directory.remove("queue.json")


def resolve(files, reference):
    """Bounded reader validation; verified immutable file identities avoid a
    100MiB decompression on every dashboard request. Full bytes were read and
    hashed before COMPLETE; any later write/replace changes ctime/inode.
    """
    if reference.get('schema') != 'rc6.computed-audit-reference.v2' or reference.get('state') != 'PENDING':
        raise ValueError('SHADOW_COLD_REFERENCE_CONTRACT')
    with Directory(files) as directory:
        manifest = _manifest(directory, reference)
        receipt = directory.read('receipt-'+manifest['snapshot_id']+'.json')
        queue = directory.read('queue.json')
        if (queue and queue.get('snapshot_id') == manifest['snapshot_id'] and
                (queue.get('state') == 'FAILED' or
                 queue.get('state') == 'COMPLETE' and receipt is None)):
            raise ValueError('SHADOW_COLD_AUDIT_REVOKED')
        if receipt is not None:
            if (receipt.get('state') != 'COMPLETE' or receipt.get('epoch') != EPOCH or
                    receipt.get('snapshot_id') != manifest['snapshot_id'] or
                    receipt.get('manifest_sha256') != p.digest(manifest) or
                    receipt.get('source_as_of') != manifest['source_as_of'] or
                    receipt.get('configuration_fingerprint') != manifest['configuration_fingerprint'] or
                    not manifest['sealed_at'] <= receipt.get('completed_at', 0) <= manifest['deadline_at']):
                raise ValueError('SHADOW_COLD_AUDIT_REVOKED')
            stream, identity = _report_identity(files, receipt['computed_report'])
            with stream:
                if identity != receipt.get('computed_identity'):
                    raise ValueError('SHADOW_COLD_COMPUTED_CHANGED_AFTER_VERIFICATION')
            return receipt
        _check_deadline(manifest)
        _pack_identity(directory, manifest)
        return {'state': 'PENDING', 'snapshot_id': manifest['snapshot_id'],
                'manifest_sha256': p.digest(manifest), 'deadline_at': manifest['deadline_at']}


def prune_completed(files):
    """Retain both immutable cuts and their full audits; never prune failures."""
    with Directory(files, create=True) as directory:
        active, reports = set(), set()
        for path in files.root.glob('cut-*.json.gz'):
            if not re.fullmatch(r'cut-[a-f0-9]{64}\.json\.gz', path.name):
                continue
            cut = files.read(path.name)
            reference = (cut or {}).get('report', {}).get('computed_report', {})
            if reference.get('schema') == 'rc6.computed-audit-reference.v2':
                active.add(reference.get('snapshot_id'))
                receipt = directory.read('receipt-'+reference['snapshot_id']+'.json')
                if receipt and receipt.get('state') == 'COMPLETE':
                    reports.add(receipt['computed_report']['file'])
            elif reference.get('file'):
                reports.add(reference['file'])
        queue = directory.read('queue.json')
        if queue:
            active.add(queue.get('snapshot_id'))
        for name, info in directory.entries():
            if not name.startswith('receipt-'):
                continue
            ident = name[8:-5]
            receipt = directory.read(name)
            if ident in active or receipt.get('state') != 'COMPLETE':
                continue
            report = receipt['computed_report']['file']
            if report not in reports:
                target = files.path(report)
                if target.exists():
                    target.unlink()
            directory.remove('manifest-'+ident+'.json')
            directory.remove(name)
        rootfd = os.open(files.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(rootfd)
        finally:
            os.close(rootfd)
