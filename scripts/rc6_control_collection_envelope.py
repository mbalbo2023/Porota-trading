"""Held one-file collection transport between collector and independent custodian.

The current execution envelope intentionally requires all three execution files;
COLLECT produces *only* collected.json. This is a distinct framing/context
subprotocol using its exact pinned crypto implementation, without modifying it.

Both roles must receive the canonical context anchor and its digest, recipient
key pin and job/run coordinates from independent trusted control. On open, a
separately authenticated immutable-artifact custody anchor binds the envelope
and collection bytes. This module does not acquire/authenticate REST artifacts,
container bytes, identities, external pins or origin; encryption with a public
key is NOT sender authentication. No source of authority is created here.

Cross-context replays fail authentication. Exact copies in the same context
require external immutable one-use custody/ledger; stateless decryption cannot
prove uniqueness. No keys are provisioned or persisted, no transport or
publication performed, no receipt, execution or release is authorized.
The caller supplies a fresh one-time ephemeral X25519 private object per seal;
only a random AEAD nonce is created here.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_control_sealed_envelope as crypto
from scripts import rc6_dual_suite_plan as dual

# Distinct wire magic and context schema are bound into the existing HKDF info
# and AEAD AAD, separating this one-file protocol from the execution envelope.
MAGIC = b'RC6CCL1\x00'
CONTEXT_SCHEMA = 'rc6.control.collection-envelope-context.v1'
CUSTODY_SCHEMA = 'rc6.control.collection-envelope-custody.v1'
FILE_NAME = 'collected.json'
MAX_FILE = issuer.SEALED_FILE_LIMITS[FILE_NAME]
MAX_ANCHOR = 4096
MIN_ENVELOPE = crypto.HEADER_SIZE + crypto.SIZE.size + 1 + crypto.TAG_SIZE
MAX_ENVELOPE = crypto.HEADER_SIZE + crypto.SIZE.size + MAX_FILE + crypto.TAG_SIZE
CUSTODY_KEYS = {'schema', 'context_anchor_sha256', 'artifact_id', 'artifact_sha256',
                'envelope_sha256', 'envelope_size', 'collected_sha256', 'collected_size'}
# Reuse the existing fixed-reason error family and version gate unchanged.
EnvelopeHold = crypto.EnvelopeHold


def require(condition, reason):
    crypto.require(condition, 'COLLECTION_' + reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest_pin(value):
    return issuer._nonzero_hex(value, dual.DIGEST)


def _job_id(value):
    return type(value) is int and 0 < value < 10**19


def _context(plan, expected, trusted_plan_sha256, phase, collector_job_id,
             custodian_job_id, expected_custodian_public_sha256):
    base = crypto._context(plan, expected, trusted_plan_sha256, phase)
    require(_job_id(collector_job_id) and _job_id(custodian_job_id)
            and collector_job_id != custodian_job_id, 'JOB_ID_INVALID')
    require(_digest_pin(expected_custodian_public_sha256), 'CUSTODIAN_KEY_PIN_INVALID')
    return {**base, 'schema': CONTEXT_SCHEMA, 'sender_role': 'COLLECTOR',
            'recipient_role': 'COLLECTION_CUSTODIAN', 'collector_job_id': collector_job_id,
            'custodian_job_id': custodian_job_id, 'custodian_public_sha256': expected_custodian_public_sha256}


def collection_context_bytes(*, plan, expected, trusted_plan_sha256, phase, collector_job_id,
                             custodian_job_id, expected_custodian_public_sha256):
    """Canonical context descriptor only; not an independently approved pin."""
    try:
        return _canonical(_context(plan, expected, trusted_plan_sha256, phase, collector_job_id,
                                   custodian_job_id, expected_custodian_public_sha256))
    except EnvelopeHold:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_COLLECTION_CONTEXT_UNVERIFIED') from None


def _pinned_anchor(raw, expected_sha256, reason):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_ANCHOR and _digest_pin(expected_sha256)
            and hmac.compare_digest(_sha(raw), expected_sha256), reason)


def _bind_context(context, anchor_bytes, expected_anchor_sha256):
    _pinned_anchor(anchor_bytes, expected_anchor_sha256, 'CONTEXT_ANCHOR_PIN')
    # Exact canonical bytes prevent type-coercion, duplicate-key and unknown-
    # field equivalences. Compare to independently named role coordinates.
    require(hmac.compare_digest(anchor_bytes, _canonical(context)), 'CONTEXT_ANCHOR_MISMATCH')
    return {**context, 'context_anchor_sha256': expected_anchor_sha256}


def _file(raw):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_FILE, 'COLLECTED_FILE_SIZE')


def _manifest(raw, context, plan):
    _file(raw)
    manifest = shards._validate_manifest(dual.strict_json(raw))
    require(manifest['source_sha'] == context['source_sha']
            and manifest['source_tree_sha'] == context['source_tree_sha'], 'COLLECTED_SOURCE')
    issuer._check_node_scope(manifest['nodeids'], context['phase'], issuer._scope(plan, context['plan_sha256']))


def _pack(files, context, plan):
    require(type(files) is dict and set(files) == {FILE_NAME}, 'FILE_SET_INVALID')
    raw = files[FILE_NAME]
    _manifest(raw, context, plan)
    return crypto.SIZE.pack(len(raw)) + raw


def _unpack(raw):
    require(type(raw) is bytes and crypto.SIZE.size + 1 <= len(raw) <= crypto.SIZE.size + MAX_FILE,
            'FRAME_SIZE_INVALID')
    size = crypto.SIZE.unpack_from(raw)[0]
    require(0 < size <= MAX_FILE and size == len(raw) - crypto.SIZE.size, 'FRAME_LENGTH_INVALID')
    return raw[crypto.SIZE.size:]


def _custody(anchor_bytes, expected_anchor_sha256, context, envelope_bytes, expected_collected_sha256):
    _pinned_anchor(anchor_bytes, expected_anchor_sha256, 'CUSTODY_ANCHOR_PIN')
    anchor = dual.strict_json(anchor_bytes)
    require(issuer._exact(anchor, CUSTODY_KEYS) and _canonical(anchor) == anchor_bytes
            and anchor['schema'] == CUSTODY_SCHEMA
            and anchor['context_anchor_sha256'] == context['context_anchor_sha256']
            and _job_id(anchor['artifact_id']) and _digest_pin(anchor['artifact_sha256'])
            and _digest_pin(anchor['envelope_sha256']) and type(anchor['envelope_size']) is int
            and anchor['envelope_size'] == len(envelope_bytes)
            and hmac.compare_digest(anchor['envelope_sha256'], _sha(envelope_bytes))
            and _digest_pin(anchor['collected_sha256']) and _digest_pin(expected_collected_sha256)
            and hmac.compare_digest(anchor['collected_sha256'], expected_collected_sha256)
            and type(anchor['collected_size']) is int and 0 < anchor['collected_size'] <= MAX_FILE,
            'CUSTODY_ANCHOR_MISMATCH')
    # Artifact ID/container digest are bounded metadata supplied by outer
    # independent acquisition; we cannot verify the container or its origin.
    return anchor['collected_size']


def seal_collection(*, plan, expected, trusted_plan_sha256, phase, collector_job_id, custodian_job_id,
                    context_anchor_bytes, expected_context_anchor_sha256, files, custodian_public_key,
                    expected_custodian_public_sha256, ephemeral_private_key):
    """Encrypt one scoped collection; no independent content approval is asserted."""
    try:
        crypto._crypto_version()
        context = _bind_context(_context(plan, expected, trusted_plan_sha256, phase, collector_job_id,
                                         custodian_job_id, expected_custodian_public_sha256),
                                context_anchor_bytes, expected_context_anchor_sha256)
        crypto._public_pin(custodian_public_key, expected_custodian_public_sha256)
        ephemeral = crypto._raw_public(ephemeral_private_key)
        require(ephemeral != custodian_public_key, 'EPHEMERAL_KEY_INVALID')
        plaintext = _pack(files, context, plan)
        nonce = os.urandom(crypto.NONCE_SIZE)
        header = MAGIC + ephemeral + nonce
        aad = crypto._aad(context, header, custodian_public_key)
        shared = ephemeral_private_key.exchange(X25519PublicKey.from_public_bytes(custodian_public_key))
        return header + AESGCM(crypto._derive(shared, aad)).encrypt(nonce, plaintext, aad)
    except EnvelopeHold:
        raise
    except (UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError, OverflowError,
            RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_COLLECTION_SEAL_UNVERIFIED') from None


def open_collection(*, plan, expected, trusted_plan_sha256, phase, collector_job_id, custodian_job_id,
                    context_anchor_bytes, expected_context_anchor_sha256, envelope_bytes, custodian_private_key,
                    expected_custodian_public_sha256, custody_anchor_bytes, expected_custody_anchor_sha256,
                    expected_collected_sha256):
    """Return exact private collection bytes only; no origin or one-use proof."""
    try:
        crypto._crypto_version()
        context = _bind_context(_context(plan, expected, trusted_plan_sha256, phase, collector_job_id,
                                         custodian_job_id, expected_custodian_public_sha256),
                                context_anchor_bytes, expected_context_anchor_sha256)
        recipient_public = crypto._raw_public(custodian_private_key)
        crypto._public_pin(recipient_public, expected_custodian_public_sha256)
        require(type(envelope_bytes) is bytes and MIN_ENVELOPE <= len(envelope_bytes) <= MAX_ENVELOPE
                and envelope_bytes.startswith(MAGIC), 'ENVELOPE_FRAMING_INVALID')
        size = _custody(custody_anchor_bytes, expected_custody_anchor_sha256, context,
                        envelope_bytes, expected_collected_sha256)
        header = envelope_bytes[:crypto.HEADER_SIZE]
        ephemeral = header[len(MAGIC):len(MAGIC) + crypto.KEY_SIZE]
        nonce = header[-crypto.NONCE_SIZE:]
        require(any(ephemeral) and ephemeral != recipient_public, 'EPHEMERAL_KEY_INVALID')
        aad = crypto._aad(context, header, recipient_public)
        shared = custodian_private_key.exchange(X25519PublicKey.from_public_bytes(ephemeral))
        raw = _unpack(AESGCM(crypto._derive(shared, aad)).decrypt(nonce, envelope_bytes[crypto.HEADER_SIZE:], aad))
        require(len(raw) == size and hmac.compare_digest(_sha(raw), expected_collected_sha256),
                'COLLECTED_FILE_PIN_MISMATCH')
        _manifest(raw, context, plan)
        return {FILE_NAME: raw}
    except EnvelopeHold:
        raise
    except (InvalidTag, UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError,
            OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_COLLECTION_OPEN_UNVERIFIED') from None


# Additive V2 wire contract. The next GitHub job does not necessarily have a
# numeric ID while its predecessor is sealing. Bind the approved stable role
# edge, known sender/original collector ID and independently pinned recipient
# key then; require the actual recipient ID from a separate authenticated
# acquisition at open. Never guess a future ID or put a placeholder into AAD.
# A different header/schema participates in existing HKDF info and GCM AAD.
# V1 remains unchanged for historical specimens and incompatible wire input.
EDGE_MAGIC = b'RC6CCL2\x00'
EDGE_CONTEXT_SCHEMA = 'rc6.control.collection-edge-context.v2'
EDGE_CUSTODY_SCHEMA = 'rc6.control.collection-edge-custody.v2'
EDGE_ROLES = {'COLLECTOR_TO_CUSTODIAN': ('COLLECTOR', 'CUSTODIAN'),
              'CUSTODIAN_TO_EXECUTOR': ('CUSTODIAN', 'EXECUTOR')}
EDGE_COORDINATES = ('edge', 'sender_role', 'recipient_role',
                    'collection_origin_job_id', 'sender_job_id')
EDGE_CUSTODY_KEYS = CUSTODY_KEYS | set(EDGE_COORDINATES) | {'recipient_job_id'}


def _edge_id(value):
    return type(value) is int and 0 < value < 2**63


def _edge_context(plan, expected, trusted_plan_sha256, phase, edge,
                  collection_origin_job_id, sender_job_id, expected_recipient_public_sha256):
    base = crypto._context(plan, expected, trusted_plan_sha256, phase)
    # Match the distinct V2 six-role topology contract. No cross-attempt
    # replay or older-try recovery is admitted under this proposed protocol.
    require(expected['run_attempt'] == 1, 'EDGE_FIRST_ATTEMPT')
    require(type(edge) is str and edge in EDGE_ROLES, 'EDGE_ROLE_INVALID')
    sender, recipient = EDGE_ROLES[edge]
    require(_edge_id(collection_origin_job_id) and _edge_id(sender_job_id)
            and ((collection_origin_job_id == sender_job_id) == (sender == 'COLLECTOR')),
            'EDGE_JOB_ID_INVALID')
    require(_digest_pin(expected_recipient_public_sha256), 'EDGE_RECIPIENT_KEY_PIN_INVALID')
    return {**base, 'schema': EDGE_CONTEXT_SCHEMA, 'edge': edge,
            'sender_role': sender, 'recipient_role': recipient,
            'collection_origin_job_id': collection_origin_job_id,
            'sender_job_id': sender_job_id, 'recipient_public_sha256': expected_recipient_public_sha256}


def collection_edge_context_bytes(*, plan, expected, trusted_plan_sha256, phase, edge,
                                  collection_origin_job_id, sender_job_id, expected_recipient_public_sha256):
    """Describe stable V2 edge context; never manufacture independent pins or recipient ID."""
    try:
        return _canonical(_edge_context(plan, expected, trusted_plan_sha256, phase, edge,
                                        collection_origin_job_id, sender_job_id, expected_recipient_public_sha256))
    except EnvelopeHold:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_COLLECTION_EDGE_CONTEXT_UNVERIFIED') from None


def _bind_edge_context(context, anchor_bytes, expected_anchor_sha256):
    _pinned_anchor(anchor_bytes, expected_anchor_sha256, 'EDGE_CONTEXT_ANCHOR_PIN')
    require(hmac.compare_digest(anchor_bytes, _canonical(context)), 'EDGE_CONTEXT_ANCHOR_MISMATCH')
    return {**context, 'context_anchor_sha256': expected_anchor_sha256}


def _edge_custody(anchor_bytes, expected_anchor_sha256, context, envelope_bytes,
                  expected_recipient_job_id, expected_artifact_id, expected_artifact_sha256,
                  expected_collected_sha256):
    # These independent pins must originate outside the producer, and the
    # caller must already have acquired and authenticated the actual artifact
    # metadata/container and actual recipient job from attempt-specific REST.
    # Equality here proves neither its origin nor an immutable one-use ledger.
    require(_edge_id(expected_recipient_job_id)
            and expected_recipient_job_id not in (context['collection_origin_job_id'], context['sender_job_id']),
            'EDGE_RECIPIENT_JOB_ID_INVALID')
    require(_edge_id(expected_artifact_id) and _digest_pin(expected_artifact_sha256)
            and _digest_pin(expected_collected_sha256), 'EDGE_EXTERNAL_PIN_INVALID')
    _pinned_anchor(anchor_bytes, expected_anchor_sha256, 'EDGE_CUSTODY_ANCHOR_PIN')
    anchor = dual.strict_json(anchor_bytes)
    require(issuer._exact(anchor, EDGE_CUSTODY_KEYS) and _canonical(anchor) == anchor_bytes
            and anchor['schema'] == EDGE_CUSTODY_SCHEMA
            and anchor['context_anchor_sha256'] == context['context_anchor_sha256']
            and all(type(anchor[key]) is type(context[key]) and anchor[key] == context[key]
                    for key in EDGE_COORDINATES)
            and _edge_id(anchor['recipient_job_id']) and anchor['recipient_job_id'] == expected_recipient_job_id
            and _edge_id(anchor['artifact_id']) and anchor['artifact_id'] == expected_artifact_id
            and _digest_pin(anchor['artifact_sha256'])
            and hmac.compare_digest(anchor['artifact_sha256'], expected_artifact_sha256)
            and _digest_pin(anchor['envelope_sha256']) and type(anchor['envelope_size']) is int
            and anchor['envelope_size'] == len(envelope_bytes)
            and hmac.compare_digest(anchor['envelope_sha256'], _sha(envelope_bytes))
            and _digest_pin(anchor['collected_sha256'])
            and hmac.compare_digest(anchor['collected_sha256'], expected_collected_sha256)
            and type(anchor['collected_size']) is int and 0 < anchor['collected_size'] <= MAX_FILE,
            'EDGE_CUSTODY_ANCHOR_MISMATCH')
    return anchor['collected_size']


def seal_collection_edge(*, plan, expected, trusted_plan_sha256, phase, edge, collection_origin_job_id,
                         sender_job_id, context_anchor_bytes, expected_context_anchor_sha256,
                         files, recipient_public_key, expected_recipient_public_sha256, ephemeral_private_key):
    """Encrypt an exact V2 collection for a stable role, with no future recipient job ID.

    Trusted control must independently resolve keys and the known sender/collector
    job identities. This function accepts no authority, provisioning, transport,
    publication or replay-ledger responsibility; public-key encryption alone
    does not authenticate the sender or original collector.
    """
    try:
        crypto._crypto_version()
        context = _bind_edge_context(_edge_context(plan, expected, trusted_plan_sha256, phase, edge,
                    collection_origin_job_id, sender_job_id, expected_recipient_public_sha256),
                    context_anchor_bytes, expected_context_anchor_sha256)
        crypto._public_pin(recipient_public_key, expected_recipient_public_sha256)
        ephemeral = crypto._raw_public(ephemeral_private_key)
        require(ephemeral != recipient_public_key, 'EDGE_EPHEMERAL_KEY_INVALID')
        plaintext = _pack(files, context, plan)
        nonce = os.urandom(crypto.NONCE_SIZE)
        header = EDGE_MAGIC + ephemeral + nonce
        aad = crypto._aad(context, header, recipient_public_key)
        shared = ephemeral_private_key.exchange(X25519PublicKey.from_public_bytes(recipient_public_key))
        return header + AESGCM(crypto._derive(shared, aad)).encrypt(nonce, plaintext, aad)
    except EnvelopeHold:
        raise
    except (UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError, OverflowError,
            RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_COLLECTION_EDGE_SEAL_UNVERIFIED') from None


def open_collection_edge(*, plan, expected, trusted_plan_sha256, phase, edge, collection_origin_job_id,
                         sender_job_id, context_anchor_bytes, expected_context_anchor_sha256, envelope_bytes,
                         recipient_private_key, expected_recipient_public_sha256, custody_anchor_bytes,
                         expected_custody_anchor_sha256, expected_recipient_job_id, expected_artifact_id,
                         expected_artifact_sha256, expected_collected_sha256):
    """Return exact private bytes after V2 role/content agreement, not origin or one-use proof.

    Authenticated actual recipient/sender/collector job coordinates, immutable
    container acquisition, independent collection and key pins, and external
    atomic one-use custody ledger are prerequisites to operational use. This
    pure stateless helper cannot prove those prerequisites; matching bytes
    do not authorize execution, release, artifact admission or runtime.
    """
    try:
        crypto._crypto_version()
        context = _bind_edge_context(_edge_context(plan, expected, trusted_plan_sha256, phase, edge,
                    collection_origin_job_id, sender_job_id, expected_recipient_public_sha256),
                    context_anchor_bytes, expected_context_anchor_sha256)
        recipient_public = crypto._raw_public(recipient_private_key)
        crypto._public_pin(recipient_public, expected_recipient_public_sha256)
        require(type(envelope_bytes) is bytes and MIN_ENVELOPE <= len(envelope_bytes) <= MAX_ENVELOPE
                and envelope_bytes.startswith(EDGE_MAGIC), 'EDGE_ENVELOPE_FRAMING_INVALID')
        size = _edge_custody(custody_anchor_bytes, expected_custody_anchor_sha256, context, envelope_bytes,
                    expected_recipient_job_id, expected_artifact_id, expected_artifact_sha256,
                    expected_collected_sha256)
        header = envelope_bytes[:crypto.HEADER_SIZE]
        ephemeral = header[len(EDGE_MAGIC):len(EDGE_MAGIC) + crypto.KEY_SIZE]
        nonce = header[-crypto.NONCE_SIZE:]
        require(any(ephemeral) and ephemeral != recipient_public, 'EDGE_EPHEMERAL_KEY_INVALID')
        aad = crypto._aad(context, header, recipient_public)
        shared = recipient_private_key.exchange(X25519PublicKey.from_public_bytes(ephemeral))
        raw = _unpack(AESGCM(crypto._derive(shared, aad)).decrypt(nonce, envelope_bytes[crypto.HEADER_SIZE:], aad))
        require(len(raw) == size and hmac.compare_digest(_sha(raw), expected_collected_sha256),
                'EDGE_COLLECTED_FILE_PIN_MISMATCH')
        _manifest(raw, context, plan)
        return {FILE_NAME: raw}
    except EnvelopeHold:
        raise
    except (InvalidTag, UnsupportedAlgorithm, ValueError, TypeError, OSError, AttributeError, KeyError,
            OverflowError, RecursionError):
        raise EnvelopeHold('CONTROL_ENVELOPE_COLLECTION_EDGE_OPEN_UNVERIFIED') from None
