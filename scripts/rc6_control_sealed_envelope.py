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
