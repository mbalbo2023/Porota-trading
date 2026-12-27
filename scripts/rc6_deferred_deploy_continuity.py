"""Bounded, read-only handoff of deferred SHADOW evidence across deploys.

No source snapshots, provider calls, learning evaluations or deletions. An
unbridged epoch remains attached to its exact release, not the replacement.
"""
from contextlib import closing
from datetime import datetime, timezone, date
import os
from pathlib import Path
import re
import sqlite3
import stat

from co_market_sessions_hf6 import byma_paper_spot_phase

MAX_EPOCHS=64  # bounded custody inventory, not a retention/deletion policy
MAX_EPOCH_BYTES=192*1024**2
EPOCH_NAME=re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-([0-9a-f]{64})\Z")
SHA40=re.compile(r"[0-9a-f]{40}\Z")
SHA64=re.compile(r"[0-9a-f]{64}\Z")


def _private(path, directory=False):
    if any(x.is_symlink() for x in (path,*path.parents)):raise ValueError("DEFERRED_DEPLOY_ALIAS")
    item=path.lstat()
    if item.st_uid!=os.geteuid() or item.st_mode&0o077:
        raise ValueError("DEFERRED_DEPLOY_OWNER")
    if directory:
        if not stat.S_ISDIR(item.st_mode):raise ValueError("DEFERRED_DEPLOY_DIRECTORY")
    elif not stat.S_ISREG(item.st_mode) or item.st_nlink!=1 or not 0<item.st_size<=MAX_EPOCH_BYTES:
        raise ValueError("DEFERRED_DEPLOY_FILE")
    return item


def _bridge_seal(path,binding,paper_root):
    from rc6_paper_selector_schedule import planned_session_seal
    before=_private(path)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)) as db:
        db.execute("PRAGMA query_only=ON")
        row=db.execute("SELECT head,seal_sha FROM bridge WHERE id=1").fetchone()
    after=_private(path)
    if (before.st_dev,before.st_ino,before.st_mtime_ns,before.st_size)!=(after.st_dev,after.st_ino,after.st_mtime_ns,after.st_size):
        return False
    if row is None or not all(isinstance(x,str) and SHA64.fullmatch(x) for x in row):return False
    seal=planned_session_seal(paper_root,binding['session'],expected_source_identity=binding['source_identity'],
        source_sha=binding['source_sha'],source_tree=binding['source_tree'])
    return (seal.get('state')=='SEALED' and seal.get('complete') is True and
            seal.get('epoch')==binding['producer_epoch'] and seal.get('seal_sha')==row[1])


def observe(database, *, enabled, source_sha,source_tree, now=None):
    """Public aggregate and exact unbridged coordinates, never raw evidence."""
    from cg_paper_workspace import artifact_root
    result={'schema':'rc6.deferred-deploy-continuity.v1','state':'NO_VERIFICADO','enabled':enabled,
            'source_sha':source_sha,'source_tree':source_tree,'epoch_count':0,'bridged_count':0,
            'bytes_total':0,'unbridged':[]}
    try:
        if type(enabled) is not bool or not SHA40.fullmatch(source_sha) or not SHA40.fullmatch(source_tree):
            raise ValueError("DEFERRED_DEPLOY_COORDINATES")
        at=now or datetime.now(timezone.utc)
        if at.tzinfo is None or at.utcoffset() is None:raise ValueError("DEFERRED_DEPLOY_CLOCK")
        result['checked_at']=at.isoformat();result['phase']=byma_paper_spot_phase(at)
        artifacts=artifact_root(database)
        parent=artifacts/'dynamic-shadow-deferred'
        if not parent.exists() and not parent.is_symlink():
            result['state']=('ACTIVE_WINDOW' if enabled and result['phase'] in {'PREOPEN','OPEN'} else
                             'NO_ACTIVE_EPOCH' if enabled else 'LEGACY_LANE_ABSENT')
            return result
        _private(parent,directory=True)
        from rc6_shadow_runtime.deferred_learning import Journal
        with os.scandir(parent) as entries:
            for item in entries:
                result['epoch_count']+=1
                if result['epoch_count']>MAX_EPOCHS:raise ValueError("DEFERRED_DEPLOY_INVENTORY_BOUND")
                match=EPOCH_NAME.fullmatch(item.name)
                if match is None or date.fromisoformat(match[1]).isoformat()!=match[1]:
                    raise ValueError("DEFERRED_DEPLOY_EPOCH_NAME")
                directory=Path(item.path).absolute();_private(directory,directory=True)
                path=directory/'shadow-cuts.sqlite';info=_private(path)
                result['bytes_total']+=info.st_size
                binding=Journal.peek_binding(path)
                if (binding.get('session')!=match[1] or binding.get('producer_epoch')!=match[2] or
                        not all(isinstance(binding.get(k),str) and SHA40.fullmatch(binding[k]) for k in ('source_sha','source_tree')) or
                        not isinstance(binding.get('source_identity'),str) or not SHA64.fullmatch(binding['source_identity'])):
                    raise ValueError("DEFERRED_DEPLOY_BINDING")
                coords={k:binding[k] for k in ('session','producer_epoch','source_sha','source_tree')}
                # An active journal is immutable evidence, not a stale file to remove.
                if Journal.bridge_exists(path) and _bridge_seal(path,binding,artifacts/'paper-operational-selection'):
                    result['bridged_count']+=1
                else:result['unbridged'].append(coords)
        result['state']=('UNBRIDGED_EVIDENCE' if result['unbridged'] else
                         'ACTIVE_WINDOW' if enabled and result['phase'] in {'PREOPEN','OPEN'} else 'NO_ACTIVE_EPOCH')
    except (OSError,ValueError,TypeError,KeyError,AttributeError,sqlite3.Error,ImportError,OverflowError):
        result['state']='NO_VERIFICADO'
    return result
