"""Held transport precursor for exact three-file private control evidence.

X25519 + HKDF-SHA256 + AES-256-GCM, using the control-plan-pinned cryptography
library. Public-key encryption does NOT authenticate the sender. An independent
issuer must authenticate the expected context, public key pin and phase anchor
through a separate trusted custody channel and still call the existing sealed
receipt issuer. Stateless envelopes reject cross-context replays, not duplicate
copies within the same context: unique immutable custody must be enforced by
that caller. No provisioning, transport, publication, key storage or authority.

Envelope output hides file contents, not total byte length. No real or private
recipient key is provisioned here. The trusted caller supplies a fresh one-time
X25519 private object for each seal; only the random AEAD nonce is created here.
"""
from __future__ import annotations

import hashlib
import hmac
from importlib import metadata
import json
import os
import struct

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_dual_suite_plan as dual

CRYPTO_VERSION = '50.0.2'  # existing .github/requirements-control-ci.txt
MAGIC = b'RC6CEN1\x00'
DOMAIN = b'rc6.control.sealed-envelope.v1\x00'
KEY_SIZE, NONCE_SIZE, TAG_SIZE = 32, 12, 16
HEADER_SIZE = len(MAGIC) + KEY_SIZE + NONCE_SIZE
SIZE = struct.Struct('>I')
FILE_NAMES = ('collected.json', 'executed.json', 'junit.xml')
MAX_FRAME = sum(issuer.SEALED_FILE_LIMITS[name] + SIZE.size for name in FILE_NAMES)
MIN_FRAME = len(FILE_NAMES) * (SIZE.size + 1)
MAX_ENVELOPE = HEADER_SIZE + MAX_FRAME + TAG_SIZE
MIN_ENVELOPE = HEADER_SIZE + MIN_FRAME + TAG_SIZE
ROLES = {'HISTORICAL': 'HISTORICAL_CONTROL_COLLECTOR', 'CURRENT': 'CURRENT_CONTROL_COLLECTOR'}


class EnvelopeHold(ValueError):
    """Fixed reason codes only, never returned or logged private bytes."""


def require(ok, reason):
    if not ok:
        raise EnvelopeHold('CONTROL_ENVELOPE_' + reason)


def _crypto_version():
    try:
        require(metadata.version('cryptography') == CRYPTO_VERSION, 'CRYPTO_VERSION_UNVERIFIED')
    except metadata.PackageNotFoundError:
        raise EnvelopeHold('CONTROL_ENVELOPE_CRYPTO_VERSION_UNVERIFIED') from None


def _raw_public(private_key):
    require(isinstance(private_key, X25519PrivateKey), 'KEY_TYPE_INVALID')
    return private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _public_pin(public_key, expected_pin):
    require(type(public_key) is bytes and len(public_key) == KEY_SIZE and any(public_key)
            and issuer._nonzero_hex(expected_pin, dual.DIGEST)
            and hmac.compare_digest(hashlib.sha256(public_key).hexdigest(), expected_pin),
            'ISSUER_PUBLIC_PIN_MISMATCH')


def _context(plan, expected, trusted_plan_sha256, phase):
    issuer._identity(expected)
    issuer._scope(plan, trusted_plan_sha256)
    require(type(phase) is str and phase in ROLES and all(expected[k] < 2**63
            for k in ('run_id', 'run_attempt')), 'CONTEXT_INVALID')
    source, tree = ((dual.HISTORY, dual.HISTORY_TREE) if phase == 'HISTORICAL' else
                    (expected['candidate_sha'], expected['candidate_tree_sha']))
    return {'identity': dict(expected), 'phase': phase, 'sender_role': ROLES[phase],
            'recipient_role': 'INDEPENDENT_CONTROL_RECEIPT_ISSUER',
            'source_sha': source, 'source_tree_sha': tree, 'plan_sha256': trusted_plan_sha256,
            'scope_sha256': dual._scope_digest(plan, phase)}


def _aad(context, header, recipient_public):
    context_bytes = json.dumps(context, sort_keys=True, separators=(',', ':'),
                               ensure_ascii=True, allow_nan=False).encode('ascii')
    require(0 < len(context_bytes) <= 4096 and len(header) == HEADER_SIZE, 'CONTEXT_INVALID')
    return DOMAIN + recipient_public + header + SIZE.pack(len(context_bytes)) + context_bytes


def _derive(shared_secret, aad):
    # A fixed domain salt plus the complete context in HKDF info and GCM AAD
    # binds both keys, nonce, exact phase role, source and run/attempt identity.
    return HKDF(algorithm=hashes.SHA256(), length=KEY_SIZE,
                salt=hashlib.sha256(DOMAIN).digest(), info=aad).derive(shared_secret)


def _pack(files):
    require(type(files) is dict and set(files) == set(FILE_NAMES), 'FILE_SET_INVALID')
    parts = []
    for name in FILE_NAMES:
        raw = files[name]
        require(type(raw) is bytes and 0 < len(raw) <= issuer.SEALED_FILE_LIMITS[name], 'FILE_SIZE_INVALID')
        parts.extend((SIZE.pack(len(raw)), raw))
    return b''.join(parts)


def _unpack(raw):
    require(type(raw) is bytes and MIN_FRAME <= len(raw) <= MAX_FRAME, 'FRAME_SIZE_INVALID')
    start = 0
    files = {}
    for name in FILE_NAMES:
        require(start + SIZE.size <= len(raw), 'FRAME_TRUNCATED')
        size = SIZE.unpack_from(raw, start)[0]
        start += SIZE.size
        require(0 < size <= issuer.SEALED_FILE_LIMITS[name] and size <= len(raw) - start,
                'FRAME_LENGTH_INVALID')
        files[name] = raw[start:start + size]
        start += size
    require(start == len(raw), 'FRAME_TRAILING_BYTES')
    return files


def _anchors(anchor, context):
    require(issuer._exact(anchor, issuer.SEALED_ANCHOR_KEYS), 'INDEPENDENT_ANCHOR_REQUIRED')
    issuer._identity(anchor['identity'])
    require(anchor['identity'] == context['identity'] and anchor['phase'] == context['phase']
            and anchor['plan_sha256'] == context['plan_sha256']
            and anchor['scope_sha256'] == context['scope_sha256']
            and type(anchor['pytest_exit_code']) is int and anchor['pytest_exit_code'] == 0,
            'ANCHOR_CONTEXT_MISMATCH')
    pins = anchor['file_sha256']
    require(issuer._exact(pins, set(FILE_NAMES))
            and all(issuer._nonzero_hex(pins[name], dual.DIGEST) for name in FILE_NAMES),
            'FILE_PINS_REQUIRED')
    return dict(pins)


def seal_phase(*, plan, expected, trusted_plan_sha256, phase, files, issuer_public_key,
               expected_issuer_public_sha256, ephemeral_private_key):
    """Return bounded ciphertext bytes; caller's expected key pin must be independent."""
    try:
        _crypto_version()
        context = _context(plan, expected, trusted_plan_sha256, phase)
        _public_pin(issuer_public_key, expected_issuer_public_sha256)
        ephemeral = _raw_public(ephemeral_private_key)
        require(ephemeral != issuer_public_key, 'EPHEMERAL_KEY_INVALID')
        plaintext = _pack(files)
        nonce = os.urandom(NONCE_SIZE)
        header = MAGIC + ephemeral + nonce
        aad = _aad(context, header, issuer_public_key)
        shared = ephemeral_private_key.exchange(X25519PublicKey.from_public_bytes(issuer_public_key))
        return header + AESGCM(_derive(shared, aad)).encrypt(nonce, plaintext, aad)
    except EnvelopeHold:
        raise
    except (UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError, OverflowError,
            RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_SEAL_UNVERIFIED') from None


def open_phase(*, plan, expected, trusted_plan_sha256, phase, envelope_bytes, issuer_private_key,
               expected_issuer_public_sha256, anchor):
    """Return exact original file bytes for the existing proposed issuer only.

    This authenticates AEAD bytes and compares independently supplied file
    pins, not the identity of the sender or the external anchor's authority.
    Caller must authenticate and isolate those sources and enforce one-time
    custody. Never publish or log these plaintext bytes.
    """
    try:
        _crypto_version()
        context = _context(plan, expected, trusted_plan_sha256, phase)
        pins = _anchors(anchor, context)
        recipient_public = _raw_public(issuer_private_key)
        _public_pin(recipient_public, expected_issuer_public_sha256)
        require(type(envelope_bytes) is bytes and MIN_ENVELOPE <= len(envelope_bytes) <= MAX_ENVELOPE
                and envelope_bytes.startswith(MAGIC), 'ENVELOPE_FRAMING_INVALID')
        header = envelope_bytes[:HEADER_SIZE]
        ephemeral = header[len(MAGIC):len(MAGIC) + KEY_SIZE]
        nonce = header[-NONCE_SIZE:]
        require(any(ephemeral) and ephemeral != recipient_public, 'EPHEMERAL_KEY_INVALID')
        aad = _aad(context, header, recipient_public)
        shared = issuer_private_key.exchange(X25519PublicKey.from_public_bytes(ephemeral))
        files = _unpack(AESGCM(_derive(shared, aad)).decrypt(nonce, envelope_bytes[HEADER_SIZE:], aad))
        require(all(hmac.compare_digest(hashlib.sha256(files[name]).hexdigest(), pins[name])
                    for name in FILE_NAMES), 'FILE_PIN_MISMATCH')
        return files
    except EnvelopeHold:
        raise
    except (InvalidTag, UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError,
            OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_OPEN_UNVERIFIED') from None


# V2 distinct executor-to-issuer edge; preserve historical V1.
EXECUTION_EDGE_MAGIC = b'RC6CEN2\x00'
EXECUTION_EDGE_SCHEMA = 'rc6.control.execution-edge.v2'
EXECUTION_CUSTODY_SCHEMA = 'rc6.control.execution-custody.v2'
# Sender-side coordinates are already materialized. Downstream issuer ID
# is independently bound at open, never guessed before scheduling.
EXECUTION_ROLES = ('collector', 'custodian', 'executor')


def _edge_canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                      allow_nan=False).encode('ascii')


def _edge_id(value):
    return type(value) is int and 0 < value < 2**63


def _edge_pin(value):
    return issuer._nonzero_hex(value, dual.DIGEST)


def _execution_context(plan, expected, trusted_plan_sha256, phase, role_job_ids,
                       expected_issuer_public_sha256, expected_collected_sha256):
    base = _context(plan, expected, trusted_plan_sha256, phase)
    require(type(expected['run_attempt']) is int and expected['run_attempt'] == 1, 'EXECUTION_EDGE_FIRST_ATTEMPT')
    require(issuer._exact(role_job_ids, set(EXECUTION_ROLES))
            and all(_edge_id(value) for value in role_job_ids.values())
            and len(set(role_job_ids.values())) == len(EXECUTION_ROLES), 'EXECUTION_EDGE_JOB_IDS')
    require(_edge_pin(expected_issuer_public_sha256) and _edge_pin(expected_collected_sha256),
            'EXECUTION_EDGE_EXTERNAL_PINS')
    return {**base, 'schema': EXECUTION_EDGE_SCHEMA, 'edge': 'EXECUTOR_TO_ISSUER',
            'sender_role': 'EXECUTOR', 'recipient_role': 'ISSUER',
            'role_job_ids': dict(role_job_ids), 'issuer_public_sha256': expected_issuer_public_sha256,
            'collected_sha256': expected_collected_sha256}


def execution_edge_context_bytes(*, plan, expected, trusted_plan_sha256, phase, role_job_ids,
                                 expected_issuer_public_sha256, expected_collected_sha256):
    """Describe the exact known role/collection/key context, never authenticate its source."""
    try:
        return _edge_canonical(_execution_context(plan, expected, trusted_plan_sha256, phase, role_job_ids,
                                                 expected_issuer_public_sha256, expected_collected_sha256))
    except EnvelopeHold:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_EXECUTION_EDGE_CONTEXT_UNVERIFIED') from None


def _edge_pinned(raw, pin, limit, reason):
    require(type(raw) is bytes and 0 < len(raw) <= limit and _edge_pin(pin)
            and hmac.compare_digest(hashlib.sha256(raw).hexdigest(), pin), reason)


def _execution_bound_context(plan, expected, trusted_plan_sha256, phase, role_job_ids,
                             expected_issuer_public_sha256, expected_collected_sha256,
                             context_anchor_bytes, expected_context_anchor_sha256):
    context = _execution_context(plan, expected, trusted_plan_sha256, phase, role_job_ids,
                                 expected_issuer_public_sha256, expected_collected_sha256)
    _edge_pinned(context_anchor_bytes, expected_context_anchor_sha256, 4096, 'EXECUTION_EDGE_CONTEXT_PIN')
    require(hmac.compare_digest(context_anchor_bytes, _edge_canonical(context)), 'EXECUTION_EDGE_CONTEXT_MISMATCH')
    return {**context, 'context_anchor_sha256': expected_context_anchor_sha256}


def seal_execution_edge(*, plan, expected, trusted_plan_sha256, phase, role_job_ids,
                        expected_issuer_public_sha256, expected_collected_sha256,
                        context_anchor_bytes, expected_context_anchor_sha256, files,
                        issuer_public_key, ephemeral_private_key):
    """Seal three files to a known V2 receiver; external attested key and role pins required.

    No sender authentication, receipt publication, observation or replay ledger.
    This helper does not establish that the supplied roles ever ran.
    """
    try:
        _crypto_version()
        context = _execution_bound_context(plan, expected, trusted_plan_sha256, phase, role_job_ids,
                    expected_issuer_public_sha256, expected_collected_sha256, context_anchor_bytes,
                    expected_context_anchor_sha256)
        _public_pin(issuer_public_key, expected_issuer_public_sha256)
        ephemeral = _raw_public(ephemeral_private_key)
        require(ephemeral != issuer_public_key, 'EXECUTION_EDGE_EPHEMERAL_KEY_INVALID')
        plaintext = _pack(files)
        _edge_pinned(files['collected.json'], expected_collected_sha256,
                     issuer.SEALED_FILE_LIMITS['collected.json'], 'EXECUTION_EDGE_COLLECTION_PIN')
        nonce = os.urandom(NONCE_SIZE)
        header = EXECUTION_EDGE_MAGIC + ephemeral + nonce
        # Distinct magic and V2 role context enter HKDF info and AEAD AAD;
        # V1 ciphertext cannot authenticate as V2.
        aad = _aad(context, header, issuer_public_key)
        shared = ephemeral_private_key.exchange(X25519PublicKey.from_public_bytes(issuer_public_key))
        return header + AESGCM(_derive(shared, aad)).encrypt(nonce, plaintext, aad)
    except EnvelopeHold:
        raise
    except (UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError, OverflowError,
            RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_EXECUTION_EDGE_SEAL_UNVERIFIED') from None


def open_execution_edge(*, plan, expected, trusted_plan_sha256, phase, role_job_ids,
                        expected_issuer_public_sha256, expected_collected_sha256,
                        context_anchor_bytes, expected_context_anchor_sha256, envelope_bytes,
                        issuer_private_key, issuer_anchor_bytes, expected_issuer_anchor_sha256,
                        custody_anchor_bytes, expected_custody_anchor_sha256,
                        expected_artifact_id, expected_artifact_sha256, expected_issuer_job_id):
    """Match independent context, exact received artifact and plaintext pins; private bytes only.

    Caller must authenticate roles/keys (including exact actual issuer job), acquire immutable archive and observed
    anchor, and atomically consume an external one-use ledger. Matching digests
    proves none of those facts. This stateless helper grants no authority.
    """
    try:
        _crypto_version()
        context = _execution_bound_context(plan, expected, trusted_plan_sha256, phase, role_job_ids,
                    expected_issuer_public_sha256, expected_collected_sha256, context_anchor_bytes,
                    expected_context_anchor_sha256)
        recipient_public = _raw_public(issuer_private_key)
        _public_pin(recipient_public, expected_issuer_public_sha256)
        require(type(envelope_bytes) is bytes and MIN_ENVELOPE <= len(envelope_bytes) <= MAX_ENVELOPE
                and envelope_bytes.startswith(EXECUTION_EDGE_MAGIC), 'EXECUTION_EDGE_FRAMING')
        require(_edge_id(expected_artifact_id) and _edge_pin(expected_artifact_sha256), 'EXECUTION_EDGE_ARTIFACT_PIN')
        require(_edge_id(expected_issuer_job_id) and expected_issuer_job_id not in role_job_ids.values(),
                'EXECUTION_EDGE_ISSUER_JOB_ID')
        _edge_pinned(issuer_anchor_bytes, expected_issuer_anchor_sha256,
                     issuer.SEALED_FILE_LIMITS['collected.json'] + 4096, 'EXECUTION_EDGE_ISSUER_ANCHOR_PIN')
        _edge_pinned(custody_anchor_bytes, expected_custody_anchor_sha256, 4096, 'EXECUTION_EDGE_CUSTODY_PIN')
        custody = {'schema': EXECUTION_CUSTODY_SCHEMA, 'context_sha256': expected_context_anchor_sha256,
                   'artifact_id': expected_artifact_id, 'artifact_sha256': expected_artifact_sha256,
                   'issuer_job_id': expected_issuer_job_id,
                   'envelope_sha256': hashlib.sha256(envelope_bytes).hexdigest(),
                   'envelope_size': len(envelope_bytes), 'issuer_anchor_sha256': expected_issuer_anchor_sha256}
        require(hmac.compare_digest(custody_anchor_bytes, _edge_canonical(custody)), 'EXECUTION_EDGE_CUSTODY_MISMATCH')
        anchor = dual.strict_json(issuer_anchor_bytes)
        require(hmac.compare_digest(issuer_anchor_bytes, _edge_canonical(anchor)), 'EXECUTION_EDGE_ISSUER_ANCHOR_CANONICAL')
        pins = _anchors(anchor, context)
        require(hmac.compare_digest(pins['collected.json'], expected_collected_sha256), 'EXECUTION_EDGE_COLLECTION_PIN')
        header = envelope_bytes[:HEADER_SIZE]
        ephemeral = header[len(EXECUTION_EDGE_MAGIC):len(EXECUTION_EDGE_MAGIC) + KEY_SIZE]
        nonce = header[-NONCE_SIZE:]
        require(any(ephemeral) and ephemeral != recipient_public, 'EXECUTION_EDGE_EPHEMERAL_KEY_INVALID')
        aad = _aad(context, header, recipient_public)
        shared = issuer_private_key.exchange(X25519PublicKey.from_public_bytes(ephemeral))
        files = _unpack(AESGCM(_derive(shared, aad)).decrypt(nonce, envelope_bytes[HEADER_SIZE:], aad))
        require(all(hmac.compare_digest(hashlib.sha256(files[name]).hexdigest(), pins[name])
                    for name in FILE_NAMES), 'EXECUTION_EDGE_FILE_PIN_MISMATCH')
        return files
    except EnvelopeHold:
        raise
    except (InvalidTag, UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError,
            OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_EXECUTION_EDGE_OPEN_UNVERIFIED') from None


DUAL_PHASE_ROLES = (*EXECUTION_ROLES, 'issuer')
DUAL_PHASE_PIN_FIELDS = (
    'expected_issuer_public_sha256', 'expected_collected_sha256',
    'expected_context_anchor_sha256', 'expected_issuer_anchor_sha256',
    'expected_custody_anchor_sha256', 'expected_artifact_sha256',
)
DUAL_PHASE_PHASE_FIELDS = {
    *DUAL_PHASE_PIN_FIELDS, 'context_anchor_bytes', 'issuer_anchor_bytes',
    'custody_anchor_bytes', 'envelope_bytes', 'issuer_private_key', 'expected_artifact_id',
}


def propose_dual_phase_execution_receipt(*, plan, expected, trusted_plan_sha256,
                                         role_job_ids, phase_inputs):
    """Compose both V2 opens and the existing issuer inside its private domain.

    All coordinates and pins must be independently acquired by the trusted
    caller. The four already materialized role IDs are shared by both phases;
    no future consumer or summary job ID is predicted. Each phase has a fresh
    issuer key and separate immutable archive, context, custody and collection
    pins. This adapter rejects replay *between* phases, not a repeated call
    with the same exact context. Authentication of the pins and an external
    atomic one-use ledger remain prerequisites, NOT results of this function.
    No producer path, caller-selected opener, plaintext or wire receipt is
    exported; no artifact publication, candidate execution or authority.
    """
    try:
        issuer._identity(expected)
        issuer._scope(plan, trusted_plan_sha256)
        require(expected['run_attempt'] == 1, 'DUAL_PHASE_FIRST_ATTEMPT')
        require(issuer._exact(role_job_ids, set(DUAL_PHASE_ROLES))
                and all(_edge_id(v) for v in role_job_ids.values())
                and len(set(role_job_ids.values())) == len(DUAL_PHASE_ROLES),
                'DUAL_PHASE_ROLE_IDS')
        require(issuer._exact(phase_inputs, set(issuer.PHASES))
                and all(issuer._exact(row, DUAL_PHASE_PHASE_FIELDS) for row in phase_inputs.values()),
                'DUAL_PHASE_INPUT_SCHEMA')
        # Snapshot exact role/phase mappings. The sensitive evidence members
        # must be immutable, as in the independently pinned per-edge opener.
        ids = dict(role_job_ids)
        rows = {phase: dict(phase_inputs[phase]) for phase in issuer.PHASES}
        for row in rows.values():
            require(_edge_id(row['expected_artifact_id'])
                    and all(_edge_pin(row[key]) for key in DUAL_PHASE_PIN_FIELDS)
                    and all(type(row[key]) is bytes and 0 < len(row[key]) <= limit for key, limit in (
                        ('context_anchor_bytes', 4096), ('custody_anchor_bytes', 4096),
                        ('issuer_anchor_bytes', issuer.SEALED_FILE_LIMITS['collected.json'] + 4096),
                        ('envelope_bytes', MAX_ENVELOPE))),
                    'DUAL_PHASE_INPUT_BOUND')
            _public_pin(_raw_public(row['issuer_private_key']), row['expected_issuer_public_sha256'])
        # Reject shared pins/archives/ciphertexts across phases before any
        # opening. Actual bytes are also rechecked by the existing V2 opener.
        historical, current = (rows[phase] for phase in issuer.PHASES)
        require(all(historical[key] != current[key] for key in (
            *DUAL_PHASE_PIN_FIELDS, 'expected_artifact_id', 'envelope_bytes',
            'context_anchor_bytes', 'custody_anchor_bytes', 'issuer_anchor_bytes')),
            'DUAL_PHASE_REPLAY')
        anchors, files, commitments = {}, {}, {}
        roles = {name: ids[name] for name in EXECUTION_ROLES}
        for phase in issuer.PHASES:
            row = rows[phase]
            files[phase] = open_execution_edge(
                plan=plan, expected=expected, trusted_plan_sha256=trusted_plan_sha256,
                phase=phase, role_job_ids=roles, expected_issuer_job_id=ids['issuer'], **row)
            # These same immutable bytes were independently pin-checked,
            # range-checked, canonicalized and context-bound by the opener.
            anchors[phase] = dual.strict_json(row['issuer_anchor_bytes'])
            commitments[phase] = {
                'collected_sha256': row['expected_collected_sha256'],
                'issuer_public_sha256': row['expected_issuer_public_sha256'],
                'context_anchor_sha256': row['expected_context_anchor_sha256'],
                'issuer_anchor_sha256': row['expected_issuer_anchor_sha256'],
                'custody_anchor_sha256': row['expected_custody_anchor_sha256'],
                'artifact_sha256': row['expected_artifact_sha256'],
                'envelope_sha256': hashlib.sha256(row['envelope_bytes']).hexdigest(),
            }
        proposed = issuer.propose_sealed_control_receipt(
            plan=plan, expected=expected, trusted_plan_sha256=trusted_plan_sha256,
            anchors=anchors, phase_files=files)
        flags = ('automatic_go', 'artifact_admission', 'release_authority',
                 'runtime_authority', 'application_exclusions_activated', 'physical_custody_certified')
        require(proposed.get('status') == 'PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY'
                and proposed.get('trusted_provenance') == 'NO_VERIFICADO'
                and all(proposed.get(flag) is False for flag in flags),
                'DUAL_PHASE_ISSUER_CONTRACT')
        return {'schema': 'rc6.control.dual-phase-execution-observation.v1',
                'status': 'PROPOSED_DUAL_PHASE_EXECUTION_RECEIPT_CONTENT_MATCH_ONLY',
                'trusted_provenance': 'NO_VERIFICADO',
                'role_job_ids_sha256': dual.canonical_digest(ids),
                'receipt_sha256': dual.canonical_digest(proposed['receipt']),
                'phase_commitments': commitments, **dict.fromkeys(flags, False),
                'role_identity_authenticated': False, 'one_use_ledger_verified': False}
    except (EnvelopeHold, issuer.IssuerHold, dual.PartitionHold, UnsupportedAlgorithm, ValueError,
            TypeError, OSError, AttributeError, KeyError, OverflowError, RecursionError):
        # Do not expose even a lower-level failure's diagnostic text: a failed
        # two-phase composition may have decrypted private evidence already.
        raise EnvelopeHold('CONTROL_ENVELOPE_DUAL_PHASE_COMPOSITION_UNVERIFIED') from None
