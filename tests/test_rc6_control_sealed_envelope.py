"""Synthetic-only AEAD envelope and existing sealed-issuer ingress regressions."""
import copy
import hashlib
import json
from xml.etree import ElementTree as ET

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts import rc6_ci_pytest_identity as nodeid
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_control_sealed_envelope as envelope
from scripts import rc6_dual_suite_plan as dual


def public(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def specimen(monkeypatch):
    # Source product CI intentionally pins 50.0.1; the independent control
    # runtime requires 50.0.2. These in-memory synthetic transport vectors
    # exercise protocol behavior on either reviewed API version only. The
    # unmodified production gate is tested separately below: this fixture
    # does not certify the control runtime or change its version requirement.
    actual = envelope.metadata.version('cryptography')
    assert actual in {'50.0.1', envelope.CRYPTO_VERSION}
    if actual != envelope.CRYPTO_VERSION:
        original = envelope.metadata.version
        monkeypatch.setattr(envelope.metadata, 'version', lambda name:
                            envelope.CRYPTO_VERSION if name == 'cryptography' else original(name))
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
    pin = dual.canonical_digest(plan)
    key = X25519PrivateKey.generate()  # synthetic, in-memory only
    args = {'plan': plan, 'expected': expected, 'trusted_plan_sha256': pin,
            'expected_issuer_public_sha256': sha(public(key))}
    anchors, files = {}, {}
    for phase, module, source, tree in (
        ('HISTORICAL', 'tests/test_history.py', dual.HISTORY, dual.HISTORY_TREE),
        ('CURRENT', 'tests/test_current.py', expected['candidate_sha'], expected['candidate_tree_sha']),
    ):
        node = module + '::test_synthetic_case'
        manifest = shards.manifest(source, tree, [node])
        raw = json.dumps(manifest).encode()
        xml = ET.Element('testsuites')
        suite = ET.SubElement(xml, 'testsuite', tests='1', failures='0', errors='0', skipped='0')
        case = ET.SubElement(suite, 'testcase', name='test_synthetic_case')
        properties = ET.SubElement(case, 'properties')
        ET.SubElement(properties, 'property', name=nodeid.PROPERTY, value=nodeid.nodeid_digest(node))
        files[phase] = {'collected.json': raw, 'executed.json': raw, 'junit.xml': ET.tostring(xml)}
        anchors[phase] = {'identity': copy.deepcopy(expected), 'phase': phase,
                          'plan_sha256': pin, 'scope_sha256': dual._scope_digest(plan, phase),
                          'pytest_exit_code': 0, 'collected_manifest': manifest,
                          'file_sha256': {name: sha(value) for name, value in files[phase].items()}}
    return args, key, anchors, files


def seal(specimen, phase='CURRENT', **overrides):
    args, key, _, files = specimen
    return envelope.seal_phase(**{**args, 'phase': phase, 'files': files[phase],
                                  'issuer_public_key': public(key),
                                  'ephemeral_private_key': X25519PrivateKey.generate(), **overrides})


def open_phase(specimen, raw, phase='CURRENT', **overrides):
    args, key, anchors, _ = specimen
    return envelope.open_phase(**{**args, 'phase': phase, 'envelope_bytes': raw,
                                  'issuer_private_key': key, 'anchor': anchors[phase], **overrides})


def test_roundtrip_both_phases_into_existing_held_issuer(specimen):
    args, _, anchors, files = specimen
    opened = {}
    for phase in issuer.PHASES:
        raw = seal(specimen, phase)
        assert b'test_synthetic_case' not in raw
        assert raw != seal(specimen, phase)
        opened[phase] = open_phase(specimen, raw, phase)
        assert opened[phase] == files[phase]
    result = issuer.propose_sealed_control_receipt(
        plan=args['plan'], expected=args['expected'], trusted_plan_sha256=args['trusted_plan_sha256'],
        anchors=anchors, phase_files=opened)
    assert result['status'] == 'PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY'
    assert result['trusted_provenance'] == 'NO_VERIFICADO'
    assert all(result[flag] is False for flag in ('physical_custody_certified', 'release_authority', 'automatic_go'))


@pytest.mark.parametrize('offset', [0, 8, 40, -1])
def test_corrupt_framing_ephemeral_nonce_or_tag_rejected(specimen, offset):
    raw = bytearray(seal(specimen))
    raw[offset] ^= 1
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, bytes(raw))


@pytest.mark.parametrize('mutant', ['truncated', 'extra', 'nonbytes'])
def test_envelope_length_and_type_rejected(specimen, mutant):
    raw = seal(specimen)
    invalid = {'truncated': raw[:-1], 'extra': raw+b'x', 'nonbytes': bytearray(raw)}[mutant]
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, invalid)


@pytest.mark.parametrize('field,value', [('run_id', 713), ('run_attempt', 4),
                                         ('candidate_sha', 'c'*40), ('candidate_tree_sha', 'd'*40)])
def test_cross_context_replay_rejected_even_with_matching_new_anchor(specimen, field, value):
    args, _, anchors, _ = specimen
    changed = {**args['expected'], field: value}
    anchor = {**anchors['CURRENT'], 'identity': changed}
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, seal(specimen), expected=changed, anchor=anchor)


def test_cross_phase_and_plan_replay_rejected(specimen):
    args, _, anchors, _ = specimen
    raw = seal(specimen)
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, raw, 'HISTORICAL')
    plan = {**args['plan'], 'future_control': {**args['plan']['future_control'],
                                           'current_modules': ['tests/test_other.py']}}
    new_pin = dual.canonical_digest(plan)
    new_anchor = {**anchors['CURRENT'], 'scope_sha256': dual._scope_digest(plan, 'CURRENT'),
                  'plan_sha256': new_pin}
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, raw, plan=plan, trusted_plan_sha256=new_pin, anchor=new_anchor)


def test_wrong_key_pin_or_null_ephemeral_rejected(specimen):
    raw = seal(specimen)
    for changes in ({'issuer_private_key': X25519PrivateKey.generate()},
                    {'expected_issuer_public_sha256': '0'*64}):
        with pytest.raises(envelope.EnvelopeHold):
            open_phase(specimen, raw, **changes)
    with pytest.raises(envelope.EnvelopeHold):
        seal(specimen, issuer_public_key=b'\0'*32,
             expected_issuer_public_sha256=sha(b'\0'*32))
    with pytest.raises(envelope.EnvelopeHold):
        seal(specimen, expected_issuer_public_sha256='1'*64)


def test_encryption_is_not_sender_authentication_and_independent_anchor_required(specimen):
    _, _, anchors, files = specimen
    # Anyone possessing an issuer public key can encrypt changed content.
    raw = seal(specimen, files={**files['CURRENT'], 'junit.xml': b'forged'})
    with pytest.raises(envelope.EnvelopeHold, match='FILE_PIN_MISMATCH'):
        open_phase(specimen, raw)
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, seal(specimen), anchor=None)
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, seal(specimen), anchor={**anchors['CURRENT'], 'pytest_exit_code': 1})


def test_exact_member_framing_rejects_missing_extra_nonbytes_and_invalid_lengths(specimen):
    _, _, _, files = specimen
    good = files['CURRENT']
    for invalid in ({'collected.json': b'x'}, {**good, 'extra': b'x'},
                    {**good, 'junit.xml': b''}, {**good, 'junit.xml': bytearray(b'x')}):
        with pytest.raises(envelope.EnvelopeHold):
            seal(specimen, files=invalid)
    packed = envelope._pack(good)
    assert envelope._unpack(packed) == good
    for invalid in (packed[:-1], packed+b'x', b'\0'*4+packed[4:], b'\xff'*4+packed[4:]):
        with pytest.raises(envelope.EnvelopeHold):
            envelope._unpack(invalid)


@pytest.mark.parametrize('role_field', ['sender_role', 'recipient_role'])
def test_authenticated_ciphertext_for_wrong_role_cannot_cross_boundary(specimen, role_field):
    args, key, _, files = specimen
    context = envelope._context(args['plan'], args['expected'], args['trusted_plan_sha256'], 'CURRENT')
    context[role_field] = 'WRONG_ROLE'
    ephemeral = X25519PrivateKey.generate()  # synthetic, in-memory only
    nonce = b'\x19' * envelope.NONCE_SIZE  # unique to this synthetic ephemeral key
    header = envelope.MAGIC + public(ephemeral) + nonce
    aad = envelope._aad(context, header, public(key))
    shared = ephemeral.exchange(key.public_key())
    raw = header + AESGCM(envelope._derive(shared, aad)).encrypt(nonce, envelope._pack(files['CURRENT']), aad)
    with pytest.raises(envelope.EnvelopeHold):
        open_phase(specimen, raw)


def test_recipient_public_encryption_does_not_admit_authenticated_malformed_payload(specimen):
    args, key, _, files = specimen
    context = envelope._context(args['plan'], args['expected'], args['trusted_plan_sha256'], 'CURRENT')
    ephemeral = X25519PrivateKey.generate()  # synthetic, in-memory only
    nonce = b'\x29' * envelope.NONCE_SIZE
    header = envelope.MAGIC + public(ephemeral) + nonce
    aad = envelope._aad(context, header, public(key))
    malformed = envelope._pack(files['CURRENT']) + b'undeclared-member'
    raw = header + AESGCM(envelope._derive(ephemeral.exchange(key.public_key()), aad)).encrypt(nonce, malformed, aad)
    with pytest.raises(envelope.EnvelopeHold, match='FRAME_TRAILING_BYTES'):
        open_phase(specimen, raw)


def test_control_crypto_version_drift_fails_closed(specimen, monkeypatch):
    raw = seal(specimen)
    monkeypatch.setattr(envelope.metadata, 'version', lambda name: '50.0.1')
    with pytest.raises(envelope.EnvelopeHold, match='CRYPTO_VERSION_UNVERIFIED'):
        open_phase(specimen, raw)
    with pytest.raises(envelope.EnvelopeHold, match='CRYPTO_VERSION_UNVERIFIED'):
        seal(specimen)


def test_unmodified_runtime_control_pin_gate():
    actual = envelope.metadata.version('cryptography')
    if actual == envelope.CRYPTO_VERSION:
        envelope._crypto_version()
    else:
        with pytest.raises(envelope.EnvelopeHold, match='CRYPTO_VERSION_UNVERIFIED'):
            envelope._crypto_version()


# V2 executor-to-issuer edge: synthetic vectors, not a custody claim.
def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


@pytest.fixture
def execution_edge(specimen):
    args, key, anchors, files = specimen
    expected = {**args['expected'], 'run_attempt': 1}
    anchor = {**anchors['CURRENT'], 'identity': expected}
    common = {**args, 'expected': expected, 'phase': 'CURRENT',
              'role_job_ids': {'collector': 1001, 'custodian': 1002, 'executor': 1003},
              'expected_collected_sha256': sha(files['CURRENT']['collected.json'])}
    return common, key, anchor, files['CURRENT']


def edge_material(fixture):
    args, key, anchor, files = fixture
    context = envelope.execution_edge_context_bytes(**args)
    context_args = {**args, 'context_anchor_bytes': context, 'expected_context_anchor_sha256': sha(context)}
    raw = envelope.seal_execution_edge(**context_args, files=files, issuer_public_key=public(key),
                                       ephemeral_private_key=X25519PrivateKey.generate())
    anchor_bytes = canonical(anchor)
    custody = {'schema': envelope.EXECUTION_CUSTODY_SCHEMA, 'context_sha256': sha(context),
               'artifact_id': 7001, 'artifact_sha256': 'c'*64, 'issuer_job_id': 1004, 'envelope_sha256': sha(raw),
               'envelope_size': len(raw), 'issuer_anchor_sha256': sha(anchor_bytes)}
    custody_bytes = canonical(custody)
    open_args = {**context_args, 'envelope_bytes': raw, 'issuer_private_key': key,
                 'issuer_anchor_bytes': anchor_bytes, 'expected_issuer_anchor_sha256': sha(anchor_bytes),
                 'custody_anchor_bytes': custody_bytes, 'expected_custody_anchor_sha256': sha(custody_bytes),
                 'expected_artifact_id': 7001, 'expected_artifact_sha256': 'c'*64, 'expected_issuer_job_id': 1004}
    return raw, open_args, custody, files


def test_execution_edge_v2_roundtrip_and_legacy_ciphertext_rejection(execution_edge, specimen):
    raw, open_args, _, files = edge_material(execution_edge)
    assert raw.startswith(envelope.EXECUTION_EDGE_MAGIC) and not raw.startswith(envelope.MAGIC)
    assert b'test_synthetic_case' not in raw
    assert envelope.open_execution_edge(**open_args) == files
    with pytest.raises(envelope.EnvelopeHold):
        envelope.open_execution_edge(**{**open_args, 'envelope_bytes': seal(specimen)})


@pytest.mark.parametrize('mutation', ['duplicate_roles', 'unknown_role', 'bool_job', 'retry', 'zero_key', 'zero_collection'])
def test_execution_edge_context_rejects_invalid_topology(execution_edge, mutation):
    args, _, _, _ = execution_edge
    changed = copy.deepcopy(args)
    if mutation == 'duplicate_roles': changed['role_job_ids']['custodian'] = changed['role_job_ids']['executor']
    if mutation == 'unknown_role': changed['role_job_ids']['other'] = 888
    if mutation == 'bool_job': changed['role_job_ids']['custodian'] = True
    if mutation == 'retry': changed['expected']['run_attempt'] = 2
    if mutation == 'zero_key': changed['expected_issuer_public_sha256'] = '0'*64
    if mutation == 'zero_collection': changed['expected_collected_sha256'] = '0'*64
    with pytest.raises(envelope.EnvelopeHold):
        envelope.execution_edge_context_bytes(**changed)


@pytest.mark.parametrize('role', ['collector', 'custodian', 'executor'])
def test_execution_edge_forged_role_context_cannot_open(execution_edge, role):
    _, open_args, custody, _ = edge_material(execution_edge)
    changed = {**open_args['role_job_ids'], role: 9000}
    new_context = envelope.execution_edge_context_bytes(**({k: v for k, v in open_args.items() if k in execution_edge[0]} | {'role_job_ids': changed}))
    new_custody = canonical({**custody, 'context_sha256': sha(new_context)})
    with pytest.raises(envelope.EnvelopeHold):
        envelope.open_execution_edge(**{**open_args, 'role_job_ids': changed,
             'context_anchor_bytes': new_context, 'expected_context_anchor_sha256': sha(new_context),
             'custody_anchor_bytes': new_custody, 'expected_custody_anchor_sha256': sha(new_custody)})


@pytest.mark.parametrize('mutation', ['artifact_id', 'artifact_sha256', 'issuer_job_id', 'envelope_sha256', 'envelope_size', 'issuer_anchor_sha256', 'context_sha256', 'extra'])
def test_execution_edge_custody_mutation_rejected_even_with_recomputed_pin(execution_edge, mutation):
    _, open_args, custody, _ = edge_material(execution_edge)
    changed = dict(custody)
    changed[mutation] = 9999 if mutation in ('artifact_id', 'issuer_job_id', 'envelope_size') else 'f'*64
    raw = canonical(changed)
    with pytest.raises(envelope.EnvelopeHold):
        envelope.open_execution_edge(**{**open_args, 'custody_anchor_bytes': raw,
                                        'expected_custody_anchor_sha256': sha(raw)})


def test_execution_edge_wrong_collected_file_at_seal(execution_edge):
    args, key, _, files = execution_edge
    context = envelope.execution_edge_context_bytes(**args)
    with pytest.raises(envelope.EnvelopeHold):
        envelope.seal_execution_edge(**args, context_anchor_bytes=context,
            expected_context_anchor_sha256=sha(context), files={**files, 'collected.json': b'forged'},
            issuer_public_key=public(key), ephemeral_private_key=X25519PrivateKey.generate())


def test_execution_edge_both_phases_feed_existing_held_issuer(specimen):
    args, key, anchors, files = specimen
    expected = {**args['expected'], 'run_attempt': 1}
    opened = {}
    anchors = {p: {**a, 'identity': expected} for p, a in anchors.items()}
    for phase in issuer.PHASES:
        common = {**args, 'expected': expected, 'phase': phase,
                  'role_job_ids': {'collector': 1001, 'custodian': 1002, 'executor': 1003},
                  'expected_collected_sha256': sha(files[phase]['collected.json'])}
        _, open_args, _, _ = edge_material((common, key, anchors[phase], files[phase]))
        opened[phase] = envelope.open_execution_edge(**open_args)
    result = issuer.propose_sealed_control_receipt(plan=args['plan'], expected=expected,
        trusted_plan_sha256=args['trusted_plan_sha256'], anchors=anchors, phase_files=opened)
    assert result['status'] == 'PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY'
    assert result['trusted_provenance'] == 'NO_VERIFICADO'
    assert not any(result[k] for k in ('physical_custody_certified', 'release_authority', 'automatic_go'))


@pytest.mark.parametrize('field', ['executed.json', 'junit.xml'])
def test_execution_edge_ciphertext_created_by_untrusted_sender_not_enough(execution_edge, field):
    args, key, anchor, files = execution_edge
    _, open_args, _, _ = edge_material((args, key, anchor, files))
    _, forged_args, _, _ = edge_material((args, key, anchor, {**files, field: b'forged'}))
    # Even with newly matching envelope-level custody and recipient key,
    # an independently unchanged issuer anchor prohibits forged plaintext.
    assert forged_args['expected_issuer_anchor_sha256'] == open_args['expected_issuer_anchor_sha256']
    with pytest.raises(envelope.EnvelopeHold, match='EXECUTION_EDGE_FILE_PIN_MISMATCH'):
        envelope.open_execution_edge(**forged_args)


@pytest.mark.parametrize('invalid', [1001, 1002, 1003, 0, True, None, 5222])
def test_execution_edge_recipient_id_independently_resolved_at_open(execution_edge, invalid):
    _, open_args, _, _ = edge_material(execution_edge)
    with pytest.raises(envelope.EnvelopeHold):
        envelope.open_execution_edge(**{**open_args, 'expected_issuer_job_id': invalid})


def test_execution_edge_no_future_issuer_id_or_placeholder_at_seal(execution_edge):
    args, _, _, _ = execution_edge
    with pytest.raises(envelope.EnvelopeHold):
        envelope.execution_edge_context_bytes(**{**args, 'role_job_ids': {**args['role_job_ids'], 'issuer': 0}})


@pytest.fixture
def dual_phase_edge_inputs(specimen):
    """Two actual synthetic encryptions; independent pins represented by fixtures only."""
    args, _, anchors, files = specimen
    expected = {**args['expected'], 'run_attempt': 1}
    roles = {'collector': 1001, 'custodian': 1002, 'executor': 1003, 'issuer': 1004}
    phase_inputs = {}
    for ix, phase in enumerate(issuer.PHASES):
        key = X25519PrivateKey.generate()
        common = {**args, 'expected': expected, 'phase': phase,
                  'expected_issuer_public_sha256': sha(public(key)),
                  'role_job_ids': {name: roles[name] for name in envelope.EXECUTION_ROLES},
                  'expected_collected_sha256': sha(files[phase]['collected.json'])}
        anchor = {**anchors[phase], 'identity': expected}
        _, opened, custody, _ = edge_material((common, key, anchor, files[phase]))
        # Distinct fixture artifacts for each phase; these are supplied pins,
        # not claims about actual GitHub archive IDs or authenticated metadata.
        artifact_id, artifact_sha = 7001 + ix, ('c' if ix == 0 else 'd') * 64
        custody = {**custody, 'artifact_id': artifact_id, 'artifact_sha256': artifact_sha}
        raw = canonical(custody)
        row = {k: v for k, v in opened.items()
               if k not in {'plan', 'expected', 'trusted_plan_sha256', 'phase',
                            'role_job_ids', 'expected_issuer_job_id'}}
        row.update(expected_artifact_id=artifact_id, expected_artifact_sha256=artifact_sha,
                   custody_anchor_bytes=raw, expected_custody_anchor_sha256=sha(raw))
        phase_inputs[phase] = row
    return {'plan': args['plan'], 'expected': expected, 'trusted_plan_sha256': args['trusted_plan_sha256'],
            'role_job_ids': roles, 'phase_inputs': phase_inputs}, anchors, files


def test_dual_phase_adapter_invokes_real_opens_and_existing_issuer(dual_phase_edge_inputs, monkeypatch):
    args, anchors, files = dual_phase_edge_inputs
    expected_anchors = {phase: {**anchor, 'identity': args['expected']} for phase, anchor in anchors.items()}
    reference = issuer.propose_sealed_control_receipt(plan=args['plan'], expected=args['expected'],
                  trusted_plan_sha256=args['trusted_plan_sha256'], anchors=expected_anchors, phase_files=files)
    opens=[]; proposals=[]
    opener=envelope.open_execution_edge
    propose=issuer.propose_sealed_control_receipt
    def open_spy(**kw):
        opens.append(kw['phase'])
        return opener(**kw)
    def issuer_spy(**kw):
        proposals.append(tuple(kw['phase_files']))
        return propose(**kw)
    monkeypatch.setattr(envelope, 'open_execution_edge', open_spy)
    monkeypatch.setattr(issuer, 'propose_sealed_control_receipt', issuer_spy)
    result=envelope.propose_dual_phase_execution_receipt(**args)
    assert opens==list(issuer.PHASES)
    assert proposals==[issuer.PHASES]
    assert result['status']=='PROPOSED_DUAL_PHASE_EXECUTION_RECEIPT_CONTENT_MATCH_ONLY'
    assert result['trusted_provenance']=='NO_VERIFICADO'
    assert result['receipt_sha256']==dual.canonical_digest(reference['receipt'])
    assert set(result['phase_commitments'])==set(issuer.PHASES)
    for phase,row in args['phase_inputs'].items():
        committed=result['phase_commitments'][phase]
        assert committed['collected_sha256']==row['expected_collected_sha256']
        assert committed['custody_anchor_sha256']==row['expected_custody_anchor_sha256']
        assert committed['envelope_sha256']==sha(row['envelope_bytes'])
    assert all(result[k] is False for k in ('automatic_go','artifact_admission','release_authority',
                'runtime_authority','application_exclusions_activated','physical_custody_certified',
                'role_identity_authenticated','one_use_ledger_verified'))
    serialized=json.dumps(result)
    assert all(k not in serialized for k in ('issuer_private_key','test_synthetic_case','envelope_bytes','nodeids'))
    assert 'receipt' not in result


@pytest.mark.parametrize('defect', ['missing_phase','extra_phase','future_role','role_collision','bool_role',
    'later_attempt','missing_custody','extra_field','duplicate_artifact_id','duplicate_artifact_sha',
    'duplicate_key','duplicate_collection','duplicate_context','duplicate_issuer_anchor','duplicate_custody',
    'duplicate_envelope','mutable_envelope'])
def test_dual_phase_adapter_rejects_mixed_or_replayed_coordinates_before_open(dual_phase_edge_inputs, monkeypatch, defect):
    args, _, _=dual_phase_edge_inputs
    phases=args['phase_inputs']; historical,current=phases['HISTORICAL'],phases['CURRENT']
    if defect=='missing_phase': del phases['CURRENT']
    elif defect=='extra_phase': phases['EXTRA']={}
    elif defect=='future_role': args['role_job_ids']['consumer']=1005
    elif defect=='role_collision': args['role_job_ids']['issuer']=1003
    elif defect=='bool_role': args['role_job_ids']['collector']=True
    elif defect=='later_attempt': args['expected']['run_attempt']=2
    elif defect=='missing_custody': del current['custody_anchor_bytes']
    elif defect=='extra_field': current['private']='PRIVATE_RAW'
    elif defect=='mutable_envelope': current['envelope_bytes']=bytearray(current['envelope_bytes'])
    else:
        key={'duplicate_artifact_id':'expected_artifact_id','duplicate_artifact_sha':'expected_artifact_sha256',
             'duplicate_key':'expected_issuer_public_sha256','duplicate_collection':'expected_collected_sha256',
             'duplicate_context':'expected_context_anchor_sha256','duplicate_issuer_anchor':'expected_issuer_anchor_sha256',
             'duplicate_custody':'expected_custody_anchor_sha256','duplicate_envelope':'envelope_bytes'}[defect]
        current[key]=historical[key]
    def unopened(**_):
        pytest.fail('invalid dual-phase coordinates must fail before opening')
    monkeypatch.setattr(envelope,'open_execution_edge',unopened)
    with pytest.raises(envelope.EnvelopeHold) as error:
        envelope.propose_dual_phase_execution_receipt(**args)
    assert 'PRIVATE_RAW' not in str(error.value)


@pytest.mark.parametrize('defect', ['swap_phases','wrong_common_role','wrong_issuer_role','wrong_run',
                                    'custody_bytes','issuer_anchor','context_anchor','ciphertext','issuer_key'])
def test_dual_phase_adapter_rejects_authenticated_context_or_plaintext_mismatch(dual_phase_edge_inputs,
                                                                                monkeypatch, defect):
    args, _, _=dual_phase_edge_inputs
    phases=args['phase_inputs']; current=phases['CURRENT']
    if defect=='swap_phases': phases['HISTORICAL'],phases['CURRENT']=current,phases['HISTORICAL']
    elif defect=='wrong_common_role': args['role_job_ids']['custodian']=1234
    elif defect=='wrong_issuer_role': args['role_job_ids']['issuer']=1234
    elif defect=='wrong_run': args['expected']['run_id']+=1
    elif defect=='issuer_key': current['issuer_private_key']=X25519PrivateKey.generate()
    else:
        key={'custody_bytes':'custody_anchor_bytes','issuer_anchor':'issuer_anchor_bytes',
             'context_anchor':'context_anchor_bytes','ciphertext':'envelope_bytes'}[defect]
        current[key]=current[key][:-1]+bytes([current[key][-1]^1])
    def unissued(**_):
        pytest.fail('no receipt from partially opened or invalid dual phase')
    monkeypatch.setattr(issuer,'propose_sealed_control_receipt',unissued)
    with pytest.raises(envelope.EnvelopeHold):
        envelope.propose_dual_phase_execution_receipt(**args)


def test_dual_phase_adapter_sanitizes_issuer_failure_and_remains_stateless(dual_phase_edge_inputs, monkeypatch):
    args, _, _=dual_phase_edge_inputs
    first=envelope.propose_dual_phase_execution_receipt(**args)
    # Same exact call is NOT an external atomic one-use ledger. Document the
    # limit instead of pretending in-memory cryptography proves replay custody.
    second=envelope.propose_dual_phase_execution_receipt(**args)
    assert first==second and first['one_use_ledger_verified'] is False
    def failed(**_):
        raise issuer.IssuerHold('PRIVATE_RAW path or node')
    monkeypatch.setattr(issuer,'propose_sealed_control_receipt',failed)
    with pytest.raises(envelope.EnvelopeHold) as error:
        envelope.propose_dual_phase_execution_receipt(**args)
    assert 'PRIVATE_RAW' not in str(error.value)
