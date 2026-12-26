"""Archive one active FAILED COLD successor under the existing deploy lock.

Historical COMPLETE generations are immutable witnesses, never quarantine
targets. No trading routes, source clock rewrite, or live cut publication.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from scripts import rc6_cold2_quarantine as old

IDENT = re.compile(r'[a-f0-9]{32}')
SHA = re.compile(r'[a-f0-9]{64}')
SOURCE_NAME = re.compile(r'(?:queue\.json|(?:manifest|receipt)-[a-f0-9]{32}\.json|[a-f0-9]{32}\.pack)')
MAX_NAMES = 128
MAX_PACK = 512 * 1024**2
MAX_COMPUTED = 64 * 1024**2
EPOCH = 'rc6.audit-actual-values.v1'
CAPACITY_FAILURE = ('SHADOW_EVIDENCE_CAPACITY_REACHED', 'REPORT_WRITE')
PARKING_NAME = re.compile(r'cold-expired-[a-f0-9]{40}\.json')
PARKING_SCHEMA = 'rc6.cold-expired.v1'


def _recent_computed(shadow, *, sealed_at, failed_at):
    """Only files created in this failed cut's bounded reporting window."""
    for entry in shadow.iterdir():
        if not re.fullmatch(r'computed-[a-f0-9]{64}\.json\.gz', entry.name):
            continue
        info = entry.lstat()
        if sealed_at <= info.st_mtime_ns / 1e9 <= failed_at + 5:
            yield entry


def _failed_report(shadow, archive, *, sealed_at, failed_at):
    """Bind a REPORT_VERIFY failure to its sole completed audit file.

    A failed verification may already have written the complete report. Keep
    those original bytes before a later generation prunes old computed files.
    The report remains failed; it is never reclassified as a COMPLETE receipt.
    """
    reports = []
    for entry in _recent_computed(shadow, sealed_at=sealed_at, failed_at=failed_at):
        old.regular(entry, bound=MAX_COMPUTED)
        reports.append(entry)
    if len(reports) != 1:
        raise ValueError('COLD2_SUCCESSOR_REPORT_VERIFY_EVIDENCE_AMBIGUOUS')
    report = reports[0]
    digest = old.sha(report)
    archived = archive / report.name
    if archived.exists() or archived.is_symlink():
        old.regular(archived, bound=MAX_COMPUTED)
        if old.sha(archived) != digest or archived.stat().st_size != report.stat().st_size:
            raise ValueError('COLD2_SUCCESSOR_REPORT_ARCHIVE_CHANGED')
    return {'name':report.name, 'sha256':digest, 'bytes':report.stat().st_size}


def _names(path):
    names = {entry.name for entry in path.iterdir()}
    if len(names) > MAX_NAMES or any(SOURCE_NAME.fullmatch(name) is None for name in names):
        raise ValueError('COLD2_SUCCESSOR_NAMESPACE_UNSAFE')
    return names


def _parked_failure(shadow, source, ident, manifest, receipt, *, hash_pack):
    """Validate an independently parked expiry; never move or change its bytes.

    The worker's parking record is immutable and binds the exact first receipt
    and queue. A FAILED pair alone is insufficient to unblock another archive.
    """
    pack_name = ident + '.pack'
    digest = old.digest(manifest)
    sealed, deadline = manifest.get('sealed_at'), manifest.get('deadline_at')
    failed = receipt.get('failed_at')
    size, fingerprint, identity = (manifest.get('pack_bytes'), manifest.get('pack_sha256'),
                                   manifest.get('pack_identity'))
    if (manifest.get('epoch') != EPOCH or manifest.get('snapshot_id') != ident or
            manifest.get('pack') != pack_name or type(size) is not int or not 0 < size <= MAX_PACK or
            type(fingerprint) is not str or SHA.fullmatch(fingerprint) is None or
            type(identity) is not list or len(identity) != 5 or
            not all(type(i) is int and i >= 0 for i in identity) or
            type(sealed) not in (float, int) or deadline != sealed+30.0 or
            receipt.get('epoch') != EPOCH or receipt.get('snapshot_id') != ident or
            receipt.get('manifest_sha256') != digest or receipt.get('state') != 'FAILED' or
            receipt.get('error_class') != 'ValueError' or 'previous_receipt' in receipt or
            receipt.get('error_code') != 'SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED' or
            receipt.get('error_phase') not in ('REPORT_WRITE', 'REPORT_VERIFY') or
            type(failed) not in (float, int) or not deadline < failed):
        raise ValueError('COLD2_SUCCESSOR_OTHER_FAILED_BINDING')
    record_queue = None
    for path in shadow.iterdir():
        if not PARKING_NAME.fullmatch(path.name):
            continue
        record = old.envelope(path)
        queue = record.get('queue')
        if not isinstance(queue, dict) or queue.get('snapshot_id') != ident:
            continue
        if (record.get('schema') != PARKING_SCHEMA or set(record) != {'schema','queue','failure'} or
                queue.get('state') != 'FAILED' or queue.get('manifest_sha256') != digest or
                old.digest(record.get('failure')) != old.digest(receipt) or
                record_queue is not None and old.digest(record_queue) != old.digest(queue)):
            raise ValueError('COLD2_SUCCESSOR_OTHER_PARKING_BINDING')
        record_queue = queue
    if record_queue is None:
        raise ValueError('COLD2_SUCCESSOR_OTHER_NOT_PARKED')
    pack = source/pack_name
    st = old.regular(pack, bound=MAX_PACK)
    if ([st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns] != identity or
            st.st_size != size or hash_pack and old.sha(pack) != fingerprint):
        raise ValueError('COLD2_SUCCESSOR_OTHER_PARKED_PACK_CHANGED')


def inspect(root, *, hash_pack=True):
    shadow, source, _ = old.paths(root)
    names = _names(source)
    pointer = old.envelope(shadow/'CURRENT.json')
    cut_name = pointer.get('file')
    if (not isinstance(cut_name, str) or
            re.fullmatch(r'cut-[a-f0-9]{64}\.json\.gz', cut_name) is None or
            pointer.get('generation_id') != cut_name[4:-8]):
        raise ValueError('COLD2_SUCCESSOR_CURRENT_UNSAFE')
    cut = old.envelope(shadow/cut_name, zipped=True)
    reference = cut.get('report', {}).get('computed_report', {})
    ident = reference.get('snapshot_id')
    if (not isinstance(ident, str) or IDENT.fullmatch(ident) is None or
            reference.get('schema') != 'rc6.computed-audit-reference.v2' or
            reference.get('state') != 'PENDING' or
            type(cut.get('status', {}).get('real_orders_sent')) is not int or
            cut.get('status', {}).get('real_orders_sent') != 0 or
            cut.get('status', {}).get('real_routes') != 'NOT_CALLED'):
        raise ValueError('COLD2_SUCCESSOR_CUT_UNSAFE')
    archive = root/'data/deploy'/('rc6-failed-cold-'+ident)
    if archive.exists():
        if old.directory(archive).st_dev != old.directory(source).st_dev:
            raise ValueError('COLD2_SUCCESSOR_SAME_FILESYSTEM_REQUIRED')
    elif archive.is_symlink():
        raise ValueError('COLD2_SUCCESSOR_ARCHIVE_ALIAS')
    archived = {p.name for p in archive.iterdir()} if archive.exists() else set()
    manifest_name, receipt_name, pack_name = 'manifest-'+ident+'.json', 'receipt-'+ident+'.json', ident+'.pack'
    files = (manifest_name, receipt_name, 'queue.json')
    allowed_archive = set(files) | {pack_name, 'quarantine.json'} | {'.write-'+n+'.tmp' for n in files+('quarantine.json',)}
    for name in files+(pack_name,):
        if name not in names and name not in archived:
            raise ValueError('COLD2_SUCCESSOR_MISSING_'+name.split('-')[0].upper())
        if name in names and name in archived:
            old.regular(source/name, bound=MAX_PACK if name==pack_name else 256*1024)
            old.regular(archive/name, bound=MAX_PACK if name==pack_name else 256*1024)
            if name==pack_name or old.sha(source/name)!=old.sha(archive/name):
                raise ValueError('COLD2_SUCCESSOR_DUPLICATE_MISMATCH')
    get = lambda name: source/name if name in names else archive/name
    manifest = old.envelope(get(manifest_name), cold=True)
    receipt = old.envelope(get(receipt_name), cold=True)
    queue = old.envelope(get('queue.json'), cold=True)
    manifest_sha = old.digest(manifest)
    pack_sha = manifest.get('pack_sha256')
    size = manifest.get('pack_bytes')
    original_identity = manifest.get('pack_identity')
    if (manifest.get('epoch') != 'rc6.audit-actual-values.v1' or
            manifest.get('snapshot_id') != ident or manifest.get('pack') != pack_name or
            type(size) is not int or not 0 < size <= MAX_PACK or
            not isinstance(pack_sha, str) or SHA.fullmatch(pack_sha) is None or
            type(original_identity) is not list or len(original_identity) != 5 or
            not all(type(x) is int and x >= 0 for x in original_identity) or
            type(manifest.get('sealed_at')) not in (float, int) or
            manifest.get('deadline_at') != manifest['sealed_at']+30.0 or
            reference.get('manifest_sha256') != manifest_sha or
            reference.get('deadline_at') != manifest['deadline_at'] or
            reference.get('source_as_of') != manifest.get('source_as_of') or
            reference.get('configuration_fingerprint') != manifest.get('configuration_fingerprint') or
            receipt.get('snapshot_id') != ident or receipt.get('state') != 'FAILED' or
            receipt.get('manifest_sha256') != manifest_sha or
            receipt.get('error_class') != 'ValueError' or
            (receipt.get('error_code'), receipt.get('error_phase')) not in {
                ('SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED', 'REPORT_WRITE'),
                ('SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED', 'REPORT_VERIFY'),
                ('SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED', 'PACK_HASH'),
                ('SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED', 'REPORT_VERIFY'),
                ('SHADOW_COLD_DISK_RESERVE_BREACHED', 'REPORT_WRITE'),
                CAPACITY_FAILURE,
            } or
            type(receipt.get('failed_at')) not in (float, int) or
            not manifest['sealed_at'] <= receipt['failed_at'] <= manifest['deadline_at']+5 or
            queue.get('snapshot_id') != ident or queue.get('state') != 'FAILED' or
            queue.get('manifest_sha256') != manifest_sha):
        raise ValueError('COLD2_SUCCESSOR_BINDING')
    capacity = (receipt['error_code'], receipt['error_phase']) == CAPACITY_FAILURE
    # Pin the original first-failure metadata bytes, not merely a matching
    # envelope that could be re-created during a crash/retry.
    raw_metadata = {'manifest_file_sha256':old.sha(get(manifest_name)),
                    'receipt_sha256':old.sha(get(receipt_name)),
                    'queue_sha256':old.sha(get('queue.json'))}
    # A capacity failure at REPORT_WRITE happened only after the full sealed
    # pack hash check, before the verified report or any COMPLETE receipt.
    if capacity and (receipt.get('epoch') != EPOCH or 'previous_receipt' in receipt or
                     reference.get('epoch') != EPOCH or receipt['failed_at'] > manifest['deadline_at']):
        raise ValueError('COLD2_SUCCESSOR_CAPACITY_FIRST_FAILURE_REQUIRED')
    report = (_failed_report(shadow, archive, sealed_at=manifest['sealed_at'],
                             failed_at=receipt['failed_at'])
              if receipt['error_phase'] == 'REPORT_VERIFY' else None)
    if receipt['error_phase'] == 'REPORT_WRITE' and any(_recent_computed(
            shadow, sealed_at=manifest['sealed_at'], failed_at=receipt['failed_at'])):
        # A write failure may leave an output that never reached verification.
        # A matching new file has no attested provenance; refuse recovery.
        raise ValueError('COLD2_SUCCESSOR_REPORT_WRITE_UNVERIFIED')
    if report is not None:
        allowed_archive.update((report['name'], '.write-'+report['name']+'.tmp'))
    if archived - allowed_archive:
        raise ValueError('COLD2_SUCCESSOR_ARCHIVE_UNEXPECTED')
    pack = get(pack_name)
    st = old.regular(pack, bound=MAX_PACK)
    if (st.st_size != size or [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns] != original_identity[:4] or
            pack_name in names and [st.st_dev, st.st_ino, st.st_size,
                                    st.st_mtime_ns, st.st_ctime_ns] != original_identity or
            hash_pack and old.sha(pack) != pack_sha):
        raise ValueError('COLD2_SUCCESSOR_PACK_CHANGED')
    # Historical COMPLETE pairs remain untouched. A second FAILED cut is
    # allowed only when already independently parked and its original pack,
    # first receipt and immutable parking record all bind to one manifest.
    others = names - set(files) - {pack_name}
    ids = {n[9:-5] for n in others if n.startswith('manifest-')}
    paired = {n for other in ids for n in ('manifest-'+other+'.json','receipt-'+other+'.json')}
    if not paired <= others or others - paired - {other+'.pack' for other in ids}:
        raise ValueError('COLD2_SUCCESSOR_OTHER_UNPAIRED')
    parked = set()
    for other in ids:
        if other == ident:
            raise ValueError('COLD2_SUCCESSOR_ID_COLLISION')
        m = old.envelope(source/('manifest-'+other+'.json'), cold=True)
        r = old.envelope(source/('receipt-'+other+'.json'), cold=True)
        if (m.get('snapshot_id') != other or r.get('snapshot_id') != other or
                r.get('manifest_sha256') != old.digest(m)):
            raise ValueError('COLD2_SUCCESSOR_OTHER_BINDING')
        if r.get('state') == 'COMPLETE' and other+'.pack' not in others:
            continue
        if r.get('state') != 'FAILED' or other+'.pack' not in others:
            raise ValueError('COLD2_SUCCESSOR_OTHER_NOT_COMPLETE')
        _parked_failure(shadow, source, other, m, r, hash_pack=hash_pack)
        parked.add(other)
    # Active storage quota is never relaxed: moving one sealed file by rename
    # can only decrease the total of active packs, not consume another slot.
    if sum(old.regular(source/n, bound=MAX_PACK).st_size for n in names if n.endswith('.pack')) > MAX_PACK:
        raise ValueError('COLD2_SUCCESSOR_PACK_QUOTA')
    status = old.envelope(shadow/'status.json')
    if (status.get('status') != 'FAIL_CLOSED' or status.get('real_routes') != 'NOT_CALLED' or
            type(status.get('real_orders_sent')) is not int or status['real_orders_sent'] != 0):
        raise ValueError('COLD2_SUCCESSOR_STATUS_UNSAFE')
    if 'quarantine.json' in archived:
        record = old.envelope(archive/'quarantine.json')
        if (record.get('state') != 'QUARANTINED_FAILED' or
                record.get('snapshot_id') != ident or record.get('pack_sha256') != pack_sha or
                record.get('manifest_sha256') != manifest_sha or
                record.get('pack_bytes') != size or record.get('old_cut_revoked') is not True or
                type(record.get('real_orders_sent')) is not int or record['real_orders_sent'] != 0 or
                record.get('revoked_cut') != pointer['generation_id'] or
                record.get('failed_computed_report') != report or
                capacity and any(record.get(k) != v for k,v in raw_metadata.items())):
            raise ValueError('COLD2_SUCCESSOR_RECEIPT_CHANGED')
    return {'snapshot_id':ident,'manifest_sha256':manifest_sha,'pack_sha256':pack_sha,
            'pack_bytes':size,'cut':pointer['generation_id'],
            'source_names':sorted(names),'archive_names':sorted(archived),
            'archive_complete':all(n in archived for n in files+(pack_name,'quarantine.json')+
                                   ((report['name'],) if report else ())),
            'queue_failed': 'queue.json' in names,
            'failure_code': receipt['error_code'],
            'failure_phase': receipt['error_phase'],
            'parked_failed_count':len(parked),**raw_metadata,
            'failed_computed_report':report}


def rootless_plan(root, *, hash_pack=True):
    """Read-only discovery for the canonical three-role Deploy V2 owner.

    A healthy/no-COLD installation is not a recovery target. Any active FAILED
    cut must be the proven capacity failure; do not bypass an unrelated backlog.
    An interrupted quarantine after queue unlink is recoverable only from its
    CURRENT-bound immutable archive and durable receipt.
    """
    shadow = root/'data/paper_v17/artifacts/observer_v17.db/dynamic-shadow'
    source = shadow/'cold-audit'
    if not source.exists() and not source.is_symlink():
        return None
    old.directory(shadow)
    old.directory(source)
    queue_path = source/'queue.json'
    if queue_path.exists() or queue_path.is_symlink():
        queue = old.envelope(queue_path, cold=True)
        if queue.get('state') in ('PENDING','COMPLETE'):
            return None
        if queue.get('state') != 'FAILED':
            raise ValueError('COLD2_SUCCESSOR_ROOTLESS_QUEUE_UNSAFE')
    else:
        # Old parked failures are not active; do not move them. If CURRENT
        # instead names an already archived successor, prove the finished cut.
        pointer_path = shadow/'CURRENT.json'
        if not pointer_path.exists() and not pointer_path.is_symlink():
            return None
        pointer = old.envelope(pointer_path)
        name = pointer.get('file')
        if not isinstance(name,str) or re.fullmatch(r'cut-[a-f0-9]{64}\.json\.gz',name) is None:
            raise ValueError('COLD2_SUCCESSOR_CURRENT_UNSAFE')
        cut = old.envelope(shadow/name, zipped=True)
        ident = cut.get('report',{}).get('computed_report',{}).get('snapshot_id')
        if not isinstance(ident,str) or IDENT.fullmatch(ident) is None:
            return None
        archive = root/'data/deploy'/('rc6-failed-cold-'+ident)
        if not archive.exists() and not archive.is_symlink():
            return None
    plan = inspect(root, hash_pack=hash_pack)
    if ((plan['failure_code'],plan['failure_phase']) != CAPACITY_FAILURE or
            not plan['queue_failed'] and not plan['archive_complete']):
        raise ValueError('COLD2_SUCCESSOR_ROOTLESS_CAPACITY_REQUIRED')
    return plan


def verify_rootless_custody(root, plan):
    """Revalidate an already committed CAPACITY archive after CURRENT advances.

    Only the prior observed identity can address this path. No source writes,
    queue changes, new generation certification or archive pruning occur.
    """
    ident = plan.get('snapshot_id') if isinstance(plan,dict) else None
    if not isinstance(ident,str) or IDENT.fullmatch(ident) is None:
        raise ValueError('COLD2_SUCCESSOR_ARCHIVE_IDENTITY_REQUIRED')
    if ((plan.get('failure_code'),plan.get('failure_phase')) != CAPACITY_FAILURE or
            any(not isinstance(plan.get(key),str) or SHA.fullmatch(plan[key]) is None for key in
                ('manifest_sha256','pack_sha256','manifest_file_sha256','receipt_sha256','queue_sha256','cut')) or
            type(plan.get('pack_bytes')) is not int or not 0 < plan['pack_bytes'] <= MAX_PACK):
        raise ValueError('COLD2_SUCCESSOR_ARCHIVE_IDENTITY_REQUIRED')
    for path in (root,root/'data',root/'data/deploy'):
        if not path.is_dir() or path.is_symlink():
            raise ValueError('COLD2_SUCCESSOR_ARCHIVE_ALIAS')
    archive = root/'data/deploy'/('rc6-failed-cold-'+ident)
    old.directory(archive)
    manifest_path,receipt_path,queue_path = archive/('manifest-'+ident+'.json'),archive/('receipt-'+ident+'.json'),archive/'queue.json'
    manifest,receipt,queue = (old.envelope(path,cold=True) for path in (manifest_path,receipt_path,queue_path))
    record = old.envelope(archive/'quarantine.json')
    pack = archive/(ident+'.pack')
    st = old.regular(pack,bound=MAX_PACK)
    original = manifest.get('pack_identity')
    if (manifest.get('epoch') != EPOCH or manifest.get('snapshot_id') != ident or
            manifest.get('pack') != pack.name or old.digest(manifest) != plan['manifest_sha256'] or
            manifest.get('pack_sha256') != plan['pack_sha256'] or manifest.get('pack_bytes') != plan['pack_bytes'] or
            old.sha(manifest_path) != plan['manifest_file_sha256'] or old.sha(receipt_path) != plan['receipt_sha256'] or
            old.sha(queue_path) != plan['queue_sha256'] or
            receipt.get('state') != 'FAILED' or receipt.get('snapshot_id') != ident or receipt.get('epoch') != EPOCH or
            receipt.get('manifest_sha256') != plan['manifest_sha256'] or receipt.get('error_class') != 'ValueError' or
            (receipt.get('error_code'),receipt.get('error_phase')) != CAPACITY_FAILURE or 'previous_receipt' in receipt or
            queue.get('snapshot_id') != ident or queue.get('state') != 'FAILED' or
            queue.get('manifest_sha256') != plan['manifest_sha256'] or
            type(original) is not list or len(original) != 5 or
            [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns] != original[:4] or
            st.st_size != plan['pack_bytes'] or old.sha(pack) != plan['pack_sha256'] or
            record != {'schema':'rc6.issue624.cold2.successor.v1','state':'QUARANTINED_FAILED',
                       'snapshot_id':ident,'manifest_sha256':plan['manifest_sha256'],'pack_sha256':plan['pack_sha256'],
                       'pack_bytes':plan['pack_bytes'],'revoked_cut':plan['cut'],'old_cut_revoked':True,
                       'real_orders_sent':0,'failed_computed_report':None,
                       **{k:plan[k] for k in ('manifest_file_sha256','receipt_sha256','queue_sha256')}}):
        raise ValueError('COLD2_SUCCESSOR_ARCHIVE_BINDING_CHANGED')
    return {'state':'PRESERVED','snapshot_id':ident,'manifest_sha256':plan['manifest_sha256'],
            'pack_sha256':plan['pack_sha256'],'pack_bytes':plan['pack_bytes'],'cut':plan['cut'],
            **{k:plan[k] for k in ('manifest_file_sha256','receipt_sha256','queue_sha256')}}


def quarantine(root, *, admission, expected_owned_ids, checkpoint=lambda step: None,
               rootless_admission=False, should_abort=None):
    if (type(rootless_admission) is not bool or should_abort is not None and
            (not rootless_admission or not callable(should_abort))):
        raise ValueError('COLD2_SUCCESSOR_ABORT_CALLBACK_INVALID')
    def admit():
        if rootless_admission:
            old._admit(root, admission, expected_owned_ids, rootless_admission=True)
        else:
            old._admit(root, admission, expected_owned_ids)
    admit()
    before = inspect(root)
    if not rootless_admission:
        return _quarantine(root, before, admit, checkpoint)
    if (before['failure_code'],before['failure_phase']) != CAPACITY_FAILURE:
        raise ValueError('COLD2_SUCCESSOR_ROOTLESS_CAPACITY_REQUIRED')
    # Rootless admission proves all three owners stopped under the deploy lock.
    # Also own the COLD writer lock while recovering quota and relocating the
    # active failed pack: neither operation may race its normal worker.
    from rc6_shadow_runtime import cold_audit
    from rc6_shadow_runtime.persistence import EvidenceFiles

    shadow = root/'data/paper_v17/artifacts/observer_v17.db/dynamic-shadow'
    with EvidenceFiles(shadow) as files:
        admit()
        current = inspect(root)
        if current != before:
            raise ValueError('COLD2_SUCCESSOR_PLAN_CHANGED')
        selected = before['snapshot_id']
        source_names = set(before['source_names'])
        if {'manifest-'+selected+'.json','receipt-'+selected+'.json'} <= source_names:
            with cold_audit.Directory(files) as directory:
                cold_audit.recover_report_capacity(files, directory=directory, before_move=admit,
                                                   should_abort=should_abort)
            checkpoint('report_capacity_reconciled')
        # If one active metadata file has already moved, a previous invocation
        # passed report recovery before starting the archive transaction. The
        # immutable staged manifest/receipt and moved same-inode pack are
        # verified by inspect; do not rescan a revoked CURRENT manifest.
        admit()
        return _quarantine(root, before, admit, checkpoint)


def _quarantine(root, before, admit, checkpoint):
    ident = before['snapshot_id']
    archive = root/'data/deploy'/('rc6-failed-cold-'+ident)
    source = root/'data/paper_v17/artifacts/observer_v17.db/dynamic-shadow/cold-audit'
    if before['archive_complete'] and not before['queue_failed']:
        return {'state':'ALREADY_QUARANTINED','snapshot_id':ident,'old_cut_revoked':True}
    if not archive.exists():
        admit()
        archive.mkdir(mode=0o700)
        old.fsync_dir(archive.parent)
    report = before['failed_computed_report']
    if report is not None:
        original = source.parent / report['name']
        target = archive / report['name']
        admit()
        if not target.exists():
            old._atomic_copy(original, target)
        old.regular(target, bound=MAX_COMPUTED)
        if old.sha(target) != report['sha256'] or target.stat().st_size != report['bytes']:
            raise ValueError('COLD2_SUCCESSOR_REPORT_ARCHIVE_CHANGED')
        checkpoint('report_copied')
    names = ('manifest-'+ident+'.json','receipt-'+ident+'.json','queue.json')
    for name in names:
        admit()
        if (source/name).exists():
            old._atomic_copy(source/name, archive/name)
        else:
            old.regular(archive/name)
        checkpoint('archive_'+name)
    pack = ident+'.pack'
    if (source/pack).exists():
        admit()
        if (archive/pack).exists() or (archive/pack).is_symlink():
            raise ValueError('COLD2_SUCCESSOR_PACK_DUPLICATED')
        same = inspect(root, hash_pack=False)
        if any(same[k] != before[k] for k in ('snapshot_id','pack_sha256','manifest_sha256',
                'manifest_file_sha256','receipt_sha256','queue_sha256','cut')):
            raise ValueError('COLD2_SUCCESSOR_PLAN_CHANGED')
        os.rename(source/pack, archive/pack)
        old.fsync_dir(source)
        old.fsync_dir(archive)
    inspect(root)
    checkpoint('pack_moved')
    for name, binding in zip(names[:2],('manifest_file_sha256','receipt_sha256')):
        admit()
        if (source/name).exists() or (source/name).is_symlink():
            old.regular(source/name)
            old.regular(archive/name)
            if (old.sha(source/name) != before[binding] or
                    old.sha(archive/name) != before[binding]):
                raise ValueError('COLD2_SUCCESSOR_METADATA_CHANGED')
            (source/name).unlink()
            old.fsync_dir(source)
        inspect(root, hash_pack=False)
        checkpoint('source_'+name+'_removed')
    admit()
    record={'schema':'rc6.issue624.cold2.successor.v1','state':'QUARANTINED_FAILED',
            'snapshot_id':ident,'manifest_sha256':before['manifest_sha256'],
            'pack_sha256':before['pack_sha256'],'pack_bytes':before['pack_bytes'],
            'revoked_cut':before['cut'],'old_cut_revoked':True,'real_orders_sent':0,
            'failed_computed_report':report}
    if (before['failure_code'],before['failure_phase']) == CAPACITY_FAILURE:
        record.update({k:before[k] for k in ('manifest_file_sha256','receipt_sha256','queue_sha256')})
    # The same atomic receipt helper as original COLD2, parameterized here
    # for a successor ID; a crash before its fsync keeps queue FAILED.
    target, temp = archive/'quarantine.json', archive/'.write-quarantine.json.tmp'
    if target.exists():
        if old.envelope(target) != record:
            raise ValueError('COLD2_SUCCESSOR_RECEIPT_CHANGED')
    else:
        if temp.exists():
            old.regular(temp)
            temp.unlink()
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(fd,'w') as stream:
                json.dump({'payload':record,'digest':old.digest(record)},stream,sort_keys=True,separators=(',',':'))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp,target)
            old.fsync_dir(archive)
        finally:
            if temp.exists():
                temp.unlink()
    inspect(root, hash_pack=False)
    checkpoint('receipt_durable')
    admit()
    if (source/'queue.json').exists() or (source/'queue.json').is_symlink():
        old.regular(source/'queue.json')
        old.regular(archive/'queue.json')
        if (old.sha(source/'queue.json') != before['queue_sha256'] or
                old.sha(archive/'queue.json') != before['queue_sha256']):
            raise ValueError('COLD2_SUCCESSOR_METADATA_CHANGED')
        (source/'queue.json').unlink()
        old.fsync_dir(source)
    final=inspect(root)
    if not final['archive_complete'] or final['queue_failed']:
        raise ValueError('COLD2_SUCCESSOR_ARCHIVE_INCOMPLETE')
    checkpoint('queue_removed')
    return {'state':'QUARANTINED_FAILED','snapshot_id':ident,'old_cut_revoked':True,
            'pack_sha256':before['pack_sha256'],'manifest_sha256':before['manifest_sha256']}
