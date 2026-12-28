"""Synthetic-only held collection transport; no real custody is established."""
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_collection_envelope as collection
from scripts import rc6_control_sealed_envelope as v1
from scripts import rc6_dual_suite_plan as dual


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def public(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


@pytest.fixture
def specimen(monkeypatch):
    # Protocol-only in-memory vectors on the reviewed product API. The actual
    # control version gate is separately exercised without this fixture.
    actual = v1.metadata.version('cryptography')
    assert actual in {'50.0.1', v1.CRYPTO_VERSION}
    if actual != v1.CRYPTO_VERSION:
        original = v1.metadata.version
        monkeypatch.setattr(v1.metadata, 'version', lambda name: v1.CRYPTO_VERSION
                            if name == 'cryptography' else original(name))
    plan = {
        'schema': 'rc6.dual-suite-plan.v4', 'state': 'SOURCE_BRIDGE_HOLD_PROPOSAL',
        'historical_commit': dual.HISTORY, 'historical_tree': dual.HISTORY_TREE,
        'release_receipt_trust': 'PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER',
        'application_partition_activated': False, 'automatic_go': False,
        'future_control': {'current_modules': ['tests/test_current.py'],
                           'historical_modules': ['tests/test_history.py'],
                           'historical_exact_nodes': [], 'historical_whole_module_nodes': []},
    }
    expected = {'repository': dual.REPO, 'workflow_path': dual.CONTROL_WORKFLOW,
                'candidate_sha': 'a' * 40, 'candidate_tree_sha': 'b' * 40,
                'run_id': 712, 'run_attempt': 3}
    key = X25519PrivateKey.generate()  # synthetic memory-only recipient
    args = {'plan': plan, 'expected': expected, 'trusted_plan_sha256': dual.canonical_digest(plan),
            'collector_job_id': 111, 'custodian_job_id': 222,
            'expected_custodian_public_sha256': sha(public(key))}
    files = {}
    for phase, module, source, tree in (
        ('HISTORICAL', 'tests/test_history.py', dual.HISTORY, dual.HISTORY_TREE),
        ('CURRENT', 'tests/test_current.py', expected['candidate_sha'], expected['candidate_tree_sha']),
    ):
        files[phase] = {'collected.json': canonical(shards.manifest(source, tree, [module + '::test_private']))}
    return args, key, files


def context(args, phase):
    # Exact independent expected vector constructed without production helper.
    source, tree = ((dual.HISTORY, dual.HISTORY_TREE) if phase == 'HISTORICAL' else
                    (args['expected']['candidate_sha'], args['expected']['candidate_tree_sha']))
    return {'schema': 'rc6.control.collection-envelope-context.v1', 'identity': args['expected'],
            'phase': phase, 'sender_role': 'COLLECTOR', 'recipient_role': 'COLLECTION_CUSTODIAN',
            'collector_job_id': args['collector_job_id'], 'custodian_job_id': args['custodian_job_id'],
            'source_sha': source, 'source_tree_sha': tree, 'plan_sha256': args['trusted_plan_sha256'],
            'scope_sha256': dual._scope_digest(args['plan'], phase),
            'custodian_public_sha256': args['expected_custodian_public_sha256']}


def context_pins(args, phase):
    raw = canonical(context(args, phase))
    return {'context_anchor_bytes': raw, 'expected_context_anchor_sha256': sha(raw)}


def seal(specimen, phase='CURRENT', **overrides):
    args, key, files = specimen
    return collection.seal_collection(**{**args, 'phase': phase,
                                         **context_pins(args, phase), 'files': files[phase],
                                         'custodian_public_key': public(key),
                                         'ephemeral_private_key': X25519PrivateKey.generate(), **overrides})


def custody(args, phase, raw, data):
    return {'schema': 'rc6.control.collection-envelope-custody.v1',
            'context_anchor_sha256': context_pins(args, phase)['expected_context_anchor_sha256'],
            'artifact_id': 987, 'artifact_sha256': 'c' * 64,
            'envelope_sha256': sha(raw), 'envelope_size': len(raw),
            'collected_sha256': sha(data), 'collected_size': len(data)}


def custody_pins(args, phase, raw, data):
    row = custody(args, phase, raw, data)
    anchor = canonical(row)
    return {'custody_anchor_bytes': anchor, 'expected_custody_anchor_sha256': sha(anchor),
            'expected_collected_sha256': row['collected_sha256']}


def open_collection(specimen, raw, phase='CURRENT', **overrides):
    args, key, files = specimen
    return collection.open_collection(**{**args, 'phase': phase, **context_pins(args, phase),
                                         'envelope_bytes': raw, 'custodian_private_key': key,
                                         **custody_pins(args, phase, raw, files[phase]['collected.json']),
                                         **overrides})


def test_exact_collection_roundtrip_both_phases_not_execution_envelope(specimen):
    args, _, files = specimen
    for phase in files:
        raw = seal(specimen, phase)
        assert raw.startswith(collection.MAGIC) and not raw.startswith(v1.MAGIC)
        assert b'test_private' not in raw and raw != seal(specimen, phase)
        assert open_collection(specimen, raw, phase) == files[phase]
        assert collection.collection_context_bytes(**args, phase=phase) == canonical(context(args, phase))


@pytest.mark.parametrize('change', [
    {'collector_job_id': 112}, {'custodian_job_id': 223},
    {'expected': {'run_id': 713}}, {'expected': {'run_attempt': 4}},
    {'expected': {'candidate_sha': 'd'*40}}, {'expected': {'candidate_tree_sha': 'e'*40}},
])
def test_new_independent_context_and_new_custody_anchors_do_not_admit_replay(specimen, change):
    args, key, files = specimen
    raw = seal(specimen)
    new_args = {**args, **change}
    if 'expected' in change:
        new_args['expected'] = {**args['expected'], **change['expected']}
    moved = (new_args, key, files)
    with pytest.raises(v1.EnvelopeHold):
        open_collection(moved, raw)


def test_cross_phase_and_plan_replay(specimen):
    args, key, files = specimen
    raw = seal(specimen)
    with pytest.raises(v1.EnvelopeHold):
        open_collection(specimen, raw, 'HISTORICAL')
    plan = {**args['plan'], 'future_control': {**args['plan']['future_control'],
                                            'current_modules': ['tests/test_other.py']}}
    moved = ({**args, 'plan': plan, 'trusted_plan_sha256': dual.canonical_digest(plan)}, key, files)
    with pytest.raises(v1.EnvelopeHold):
        open_collection(moved, raw)


@pytest.mark.parametrize('collector,custodian', [(True, 222), (0, 222), (111, 111), (111, -1), (10**19, 222)])
def test_invalid_or_same_job_ids_fail_closed(specimen, collector, custodian):
    args, key, files = specimen
    bad = ({**args, 'collector_job_id': collector, 'custodian_job_id': custodian}, key, files)
    with pytest.raises(v1.EnvelopeHold, match='JOB_ID'):
        seal(bad)


@pytest.mark.parametrize('field,value', [('sender_role', 'EXECUTOR'), ('recipient_role', 'ISSUER'),
                                         ('source_sha', 'd'*40), ('scope_sha256', 'e'*64),
                                         ('custodian_public_sha256', 'd'*64)])
def test_context_anchor_wrong_role_or_coordinate_rejected_even_matching_its_hash(specimen, field, value):
    args, _, _ = specimen
    bad = canonical({**context(args, 'CURRENT'), field: value})
    with pytest.raises(v1.EnvelopeHold, match='CONTEXT_ANCHOR'):
        seal(specimen, context_anchor_bytes=bad, expected_context_anchor_sha256=sha(bad))


@pytest.mark.parametrize('offset', [0, 8, 40, -1])
def test_header_nonce_or_tag_mutation_fails_with_new_outer_pin(specimen, offset):
    raw = bytearray(seal(specimen))
    raw[offset] ^= 1
    with pytest.raises(v1.EnvelopeHold):
        open_collection(specimen, bytes(raw))


@pytest.mark.parametrize('mutant', ['truncated', 'extra', 'nonbytes'])
def test_envelope_bounds_and_exact_framing(specimen, mutant):
    raw = seal(specimen)
    bad = {'truncated': raw[:-1], 'extra': raw+b'x', 'nonbytes': bytearray(raw)}[mutant]
    with pytest.raises(v1.EnvelopeHold):
        open_collection(specimen, bad)


def test_collection_exact_member_and_scope(specimen):
    args, _, files = specimen
    good = files['CURRENT']
    for bad in ({}, {**good, 'executed.json': b'x'}, {'collected.json': b''},
                {'collected.json': bytearray(b'x')}, files['HISTORICAL'], {'collected.json': b'{}'}):
        with pytest.raises(v1.EnvelopeHold):
            seal(specimen, files=bad)
    # Even a correctly hashed collection in a different module is not admitted.
    wrong = canonical(shards.manifest(args['expected']['candidate_sha'], args['expected']['candidate_tree_sha'],
                                     ['tests/test_other.py::test_wrong']))
    with pytest.raises(v1.EnvelopeHold):
        seal(specimen, files={'collected.json': wrong})


@pytest.mark.parametrize('field,value', [('artifact_id', 0), ('artifact_sha256', '0'*64),
                                         ('context_anchor_sha256', 'd'*64), ('envelope_sha256', 'd'*64),
                                         ('envelope_size', 1), ('collected_sha256', 'd'*64),
                                         ('collected_size', 1)])
def test_independently_pinned_but_wrong_custody_coordinates_are_rejected(specimen, field, value):
    args, _, files = specimen
    raw = seal(specimen)
    bad = canonical({**custody(args, 'CURRENT', raw, files['CURRENT']['collected.json']), field: value})
    with pytest.raises(v1.EnvelopeHold):
        open_collection(specimen, raw, custody_anchor_bytes=bad, expected_custody_anchor_sha256=sha(bad))


def test_missing_mismatched_independent_pins_and_public_encryption_not_authentication(specimen):
    args, key, files = specimen
    raw = seal(specimen)
    for overrides in ({'expected_context_anchor_sha256': 'd'*64},
                      {'expected_custody_anchor_sha256': 'd'*64}, {'custody_anchor_bytes': None},
                      {'expected_collected_sha256': 'd'*64}, {'custodian_private_key': X25519PrivateKey.generate()}):
        with pytest.raises(v1.EnvelopeHold):
            open_collection(specimen, raw, **overrides)
    with pytest.raises(v1.EnvelopeHold):
        seal(specimen, expected_context_anchor_sha256='d'*64)
    # Anyone with the public key can encrypt another scoped manifest. Its
    # successful encryption is never evidence of the independently pinned bytes.
    forged = canonical(shards.manifest(args['expected']['candidate_sha'], args['expected']['candidate_tree_sha'],
                                      ['tests/test_current.py::test_forged']))
    forged_raw = seal(specimen, files={'collected.json': forged})
    with pytest.raises(v1.EnvelopeHold, match='COLLECTED_FILE_PIN'):
        open_collection(specimen, forged_raw)
    # A custody anchor must not accept ignored synthetic fields or noncanonical bytes.
    anchor = custody(args, 'CURRENT', raw, files['CURRENT']['collected.json'])
    for bad in (canonical({**anchor, 'extra': 'ignored'}), json.dumps(anchor).encode()):
        with pytest.raises(v1.EnvelopeHold):
            open_collection(specimen, raw, custody_anchor_bytes=bad, expected_custody_anchor_sha256=sha(bad))


def test_authentic_aead_ciphertext_with_trailing_member_rejected(specimen):
    args, key, files = specimen
    phase = 'CURRENT'
    ctx = {**context(args, phase), 'context_anchor_sha256': context_pins(args, phase)['expected_context_anchor_sha256']}
    ephemeral = X25519PrivateKey.generate()
    nonce = b'\x39' * v1.NONCE_SIZE  # synthetic one-time ephemeral only
    header = collection.MAGIC + public(ephemeral) + nonce
    aad = v1._aad(ctx, header, public(key))
    shared = ephemeral.exchange(key.public_key())
    data = files[phase]['collected.json']
    forged_frame = v1.SIZE.pack(len(data)) + data + b'undeclared-member'
    raw = header + AESGCM(v1._derive(shared, aad)).encrypt(nonce, forged_frame, aad)
    with pytest.raises(v1.EnvelopeHold, match='FRAME'):
        open_collection(specimen, raw)


@pytest.mark.parametrize('field', ['sender_role', 'recipient_role'])
def test_aead_ciphertext_for_wrong_role_rejected_with_matching_outer_custody_hash(specimen, field):
    args, key, files = specimen
    phase = 'CURRENT'
    ctx = {**context(args, phase), 'context_anchor_sha256': context_pins(args, phase)['expected_context_anchor_sha256'],
           field: 'WRONG_ROLE'}
    ephemeral = X25519PrivateKey.generate()
    nonce = b'\x49' * v1.NONCE_SIZE
    header = collection.MAGIC + public(ephemeral) + nonce
    aad = v1._aad(ctx, header, public(key))
    data = files[phase]['collected.json']
    raw = header + AESGCM(v1._derive(ephemeral.exchange(key.public_key()), aad)).encrypt(
        nonce, v1.SIZE.pack(len(data)) + data, aad)
    with pytest.raises(v1.EnvelopeHold, match='COLLECTION_OPEN_UNVERIFIED'):
        open_collection(specimen, raw)


def test_valid_three_file_v1_ciphertext_is_not_a_collection_envelope(specimen):
    args, key, files = specimen
    data = files['CURRENT']['collected.json']
    raw = v1.seal_phase(plan=args['plan'], expected=args['expected'], trusted_plan_sha256=args['trusted_plan_sha256'],
                        phase='CURRENT', files={'collected.json': data, 'executed.json': data, 'junit.xml': b'<testsuite/>'},
                        issuer_public_key=public(key), expected_issuer_public_sha256=sha(public(key)),
                        ephemeral_private_key=X25519PrivateKey.generate())
    with pytest.raises(v1.EnvelopeHold, match='ENVELOPE_FRAMING_INVALID'):
        open_collection(specimen, raw)


def test_drifted_actual_crypto_pin_is_not_bypassed(specimen, monkeypatch):
    raw = seal(specimen)
    monkeypatch.setattr(v1.metadata, 'version', lambda name: '50.0.1')
    with pytest.raises(v1.EnvelopeHold, match='CRYPTO_VERSION_UNVERIFIED'):
        seal(specimen)
    with pytest.raises(v1.EnvelopeHold, match='CRYPTO_VERSION_UNVERIFIED'):
        open_collection(specimen, raw)


def test_unmodified_control_crypto_pin():
    if v1.metadata.version('cryptography') == v1.CRYPTO_VERSION:
        v1._crypto_version()
    else:
        with pytest.raises(v1.EnvelopeHold, match='CRYPTO_VERSION_UNVERIFIED'):
            v1._crypto_version()


# V2 tests deliberately construct independent synthetic anchor bytes rather
# than trusting the envelope implementation's own context or receipt helpers.
@pytest.fixture
def edge_specimen(specimen):
    old, key, files = specimen
    args = {k: old[k] for k in ('plan', 'expected', 'trusted_plan_sha256')}
    args['expected'] = {**args['expected'], 'run_attempt': 1}
    args.update(edge='COLLECTOR_TO_CUSTODIAN', collection_origin_job_id=111,
                sender_job_id=111, expected_recipient_public_sha256=sha(public(key)))
    return args, key, files


def edge_context(args, phase):
    source, tree = ((dual.HISTORY, dual.HISTORY_TREE) if phase == 'HISTORICAL' else
                    (args['expected']['candidate_sha'], args['expected']['candidate_tree_sha']))
    roles = {'COLLECTOR_TO_CUSTODIAN': ('COLLECTOR', 'CUSTODIAN'),
             'CUSTODIAN_TO_EXECUTOR': ('CUSTODIAN', 'EXECUTOR')}
    sender, recipient = roles[args['edge']]
    return {'schema': 'rc6.control.collection-edge-context.v2', 'identity': args['expected'],
            'phase': phase, 'edge': args['edge'], 'sender_role': sender, 'recipient_role': recipient,
            'collection_origin_job_id': args['collection_origin_job_id'], 'sender_job_id': args['sender_job_id'],
            'source_sha': source, 'source_tree_sha': tree, 'plan_sha256': args['trusted_plan_sha256'],
            'scope_sha256': dual._scope_digest(args['plan'], phase),
            'recipient_public_sha256': args['expected_recipient_public_sha256']}


def edge_context_pins(args, phase):
    raw = canonical(edge_context(args, phase))
    return {'context_anchor_bytes': raw, 'expected_context_anchor_sha256': sha(raw)}


def edge_seal(specimen, phase='CURRENT', **overrides):
    args, key, files = specimen
    return collection.seal_collection_edge(**{**args, 'phase': phase, **edge_context_pins(args, phase),
                                              'files': files[phase], 'recipient_public_key': public(key),
                                              'ephemeral_private_key': X25519PrivateKey.generate(), **overrides})


def edge_receipt(args, phase, raw, data, recipient_job_id):
    ctx = edge_context(args, phase)
    return {'schema': 'rc6.control.collection-edge-custody.v2',
            'context_anchor_sha256': edge_context_pins(args, phase)['expected_context_anchor_sha256'],
            'edge': ctx['edge'], 'sender_role': ctx['sender_role'], 'recipient_role': ctx['recipient_role'],
            'collection_origin_job_id': ctx['collection_origin_job_id'], 'sender_job_id': ctx['sender_job_id'],
            'recipient_job_id': recipient_job_id, 'artifact_id': 987, 'artifact_sha256': 'c'*64,
            'envelope_sha256': sha(raw), 'envelope_size': len(raw),
            'collected_sha256': sha(data), 'collected_size': len(data)}


def edge_receipt_pins(args, phase, raw, data, recipient_job_id):
    row = edge_receipt(args, phase, raw, data, recipient_job_id)
    anchor = canonical(row)
    return {'custody_anchor_bytes': anchor, 'expected_custody_anchor_sha256': sha(anchor),
            'expected_artifact_id': row['artifact_id'], 'expected_artifact_sha256': row['artifact_sha256'],
            'expected_collected_sha256': row['collected_sha256'], 'expected_recipient_job_id': recipient_job_id}


def edge_open(specimen, raw, phase='CURRENT', recipient_job_id=222, **overrides):
    args, key, files = specimen
    return collection.open_collection_edge(**{**args, 'phase': phase, **edge_context_pins(args, phase),
            **edge_receipt_pins(args, phase, raw, files[phase]['collected.json'], recipient_job_id),
            'envelope_bytes': raw, 'recipient_private_key': key, **overrides})


@pytest.mark.parametrize('phase', ['HISTORICAL', 'CURRENT'])
def test_v2_role_stable_roundtrip_both_edges_without_future_job_id(edge_specimen, phase):
    args, _, files = edge_specimen
    first = edge_seal(edge_specimen, phase)
    assert first.startswith(collection.EDGE_MAGIC) and not first.startswith(collection.MAGIC)
    assert b'test_private' not in first
    context_bytes = canonical(edge_context(args, phase))
    assert collection.collection_edge_context_bytes(**args, phase=phase) == context_bytes
    assert 'recipient_job_id' not in json.loads(context_bytes)
    # Recipient ID becomes known only on open from independent actual custody.
    assert edge_open(edge_specimen, first, phase, recipient_job_id=222) == files[phase]
    new_key = X25519PrivateKey.generate()
    next_args = {**args, 'edge': 'CUSTODIAN_TO_EXECUTOR', 'sender_job_id': 222,
                 'expected_recipient_public_sha256': sha(public(new_key))}
    next_specimen = (next_args, new_key, files)
    second = edge_seal(next_specimen, phase)
    assert edge_open(next_specimen, second, phase, recipient_job_id=333) == files[phase]


def test_v2_wrong_fabricated_recipient_id_fails_despite_matching_anchor_hash(edge_specimen):
    args, _, files = edge_specimen
    raw = edge_seal(edge_specimen)
    row = {**edge_receipt(args, 'CURRENT', raw, files['CURRENT']['collected.json'], 222),
           'recipient_job_id': 444}
    anchor = canonical(row)
    with pytest.raises(v1.EnvelopeHold, match='EDGE_CUSTODY'):
        edge_open(edge_specimen, raw, custody_anchor_bytes=anchor, expected_custody_anchor_sha256=sha(anchor))
    # A future recipient ID cannot be inserted into the seal context (or set
    # to zero/placeholder); it simply does not belong in the V2 schema.
    anchor = canonical({**edge_context(args, 'CURRENT'), 'recipient_job_id': 0})
    with pytest.raises(v1.EnvelopeHold, match='EDGE_CONTEXT_ANCHOR'):
        edge_seal(edge_specimen, context_anchor_bytes=anchor, expected_context_anchor_sha256=sha(anchor))


@pytest.mark.parametrize('role,origin,sender,recipient', [
    ('COLLECTOR_TO_CUSTODIAN', 111, 111, 111), ('COLLECTOR_TO_CUSTODIAN', 111, 111, True),
    ('COLLECTOR_TO_CUSTODIAN', 111, 111, 0), ('CUSTODIAN_TO_EXECUTOR', 111, 222, 111),
    ('CUSTODIAN_TO_EXECUTOR', 111, 222, 222), ('CUSTODIAN_TO_EXECUTOR', 111, 222, 2**63),
])
def test_v2_actual_recipient_must_be_distinct_live_numeric_role(edge_specimen, role, origin, sender, recipient):
    args, key, files = edge_specimen
    moved = ({**args, 'edge': role, 'collection_origin_job_id': origin, 'sender_job_id': sender}, key, files)
    raw = edge_seal(moved)
    with pytest.raises(v1.EnvelopeHold, match='EDGE_RECIPIENT_JOB_ID'):
        edge_open(moved, raw, recipient_job_id=recipient)


@pytest.mark.parametrize('change', [{'sender_job_id': True}, {'sender_job_id': 0},
                                    {'sender_job_id': 112}, {'collection_origin_job_id': 0},
                                    {'collection_origin_job_id': 222}, {'edge': 'EXECUTOR_TO_ISSUER'}])
def test_v2_reject_impossible_or_unknown_sender_edge(edge_specimen, change):
    args, key, files = edge_specimen
    # Generate original valid descriptor; pass only changed arguments so a
    # bad role fails even before independently pinned context is consulted.
    with pytest.raises(v1.EnvelopeHold, match='EDGE_(JOB|ROLE)'):
        edge_seal(edge_specimen, **change)
    with pytest.raises(v1.EnvelopeHold, match='EDGE_JOB'):
        edge_seal(edge_specimen, edge='CUSTODIAN_TO_EXECUTOR', sender_job_id=111)


def test_v2_edge_phase_attempt_and_source_replay_is_rejected(edge_specimen):
    args, key, files = edge_specimen
    raw = edge_seal(edge_specimen)
    # Use same key intentionally; reject moved ciphertext by context, not key difference.
    cross = ({**args, 'edge': 'CUSTODIAN_TO_EXECUTOR', 'sender_job_id': 222}, key, files)
    with pytest.raises(v1.EnvelopeHold):
        edge_open(cross, raw, recipient_job_id=333)
    with pytest.raises(v1.EnvelopeHold):
        edge_open(edge_specimen, raw, 'HISTORICAL')
    changed = ({**args, 'expected': {**args['expected'], 'run_attempt': 2}}, key, files)
    with pytest.raises(v1.EnvelopeHold, match='EDGE_FIRST_ATTEMPT'):
        edge_seal(changed)
    for identity in ({'run_id': 913}, {'candidate_sha': 'd'*40}, {'candidate_tree_sha': 'e'*40}):
        moved = ({**args, 'expected': {**args['expected'], **identity}}, key, files)
        with pytest.raises(v1.EnvelopeHold):
            edge_open(moved, raw)


@pytest.mark.parametrize('field,value', [('collection_origin_job_id', 777), ('sender_job_id', 555),
     ('sender_role', 'CUSTODIAN'), ('recipient_role', 'EXECUTOR'), ('edge', 'CUSTODIAN_TO_EXECUTOR'),
     ('artifact_id', 988), ('artifact_sha256', 'd'*64), ('envelope_sha256', 'e'*64),
     ('envelope_size', 1), ('collected_sha256', 'd'*64), ('collected_size', 1)])
def test_v2_custody_exact_role_container_payload_pins(edge_specimen, field, value):
    args, _, files = edge_specimen
    raw = edge_seal(edge_specimen)
    anchor = canonical({**edge_receipt(args, 'CURRENT', raw, files['CURRENT']['collected.json'], 222), field: value})
    with pytest.raises(v1.EnvelopeHold):
        edge_open(edge_specimen, raw, custody_anchor_bytes=anchor, expected_custody_anchor_sha256=sha(anchor))


def test_v2_context_custody_wire_protocol_and_public_encryption_do_not_prove_authority(edge_specimen, specimen):
    args, key, files = edge_specimen
    raw = edge_seal(edge_specimen)
    anchor = edge_receipt(args, 'CURRENT', raw, files['CURRENT']['collected.json'], 222)
    for bad in (canonical({**anchor, 'trusted_provenance': True}), json.dumps(anchor).encode(),
                canonical(anchor)[:-1] + b',"recipient_job_id":222}'):
        with pytest.raises(v1.EnvelopeHold):
            edge_open(edge_specimen, raw, custody_anchor_bytes=bad, expected_custody_anchor_sha256=sha(bad))
    for changes in ({'expected_context_anchor_sha256': 'd'*64}, {'expected_custody_anchor_sha256': 'd'*64},
                    {'recipient_private_key': X25519PrivateKey.generate()}, {'expected_artifact_id': 988},
                    {'expected_artifact_sha256': 'd'*64}):
        with pytest.raises(v1.EnvelopeHold):
            edge_open(edge_specimen, raw, **changes)
    with pytest.raises(v1.EnvelopeHold):
        open_collection(specimen, raw)
    with pytest.raises(v1.EnvelopeHold):
        edge_open(edge_specimen, seal(specimen))
    # A separate key-holder can encrypt arbitrary in-scope content, so a
    # matching independent collected digest is still mandatory.
    forged = canonical(shards.manifest(args['expected']['candidate_sha'], args['expected']['candidate_tree_sha'],
                                      ['tests/test_current.py::test_forged']))
    forged_raw = edge_seal(edge_specimen, files={'collected.json': forged})
    with pytest.raises(v1.EnvelopeHold):
        edge_open(edge_specimen, forged_raw)
    # Same-context duplicate proof is explicitly NOT provided by decryption.
    assert edge_open(edge_specimen, raw) == edge_open(edge_specimen, raw) == files['CURRENT']


@pytest.mark.parametrize('offset', [0, 8, 40, -1])
def test_v2_ciphertext_mutation_fails_even_with_recomputed_external_envelope_pin(edge_specimen, offset):
    raw = bytearray(edge_seal(edge_specimen))
    raw[offset] ^= 1
    with pytest.raises(v1.EnvelopeHold):
        edge_open(edge_specimen, bytes(raw))
