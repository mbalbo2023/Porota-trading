"""FCI failure namespace diagnostic, metadata only; no CLI/dispatch."""
from pathlib import Path, PurePosixPath
import stat

ROOT=Path('/opt/porota-trading/data/market')
CONTAINER_ROOT='/app/data/market'
FILES=('iol_observation_latest.json','iol_observation_rotation.json','iol_observation_checkpoint.json','iol_observation_metadata.json')
LEGACY_FILES=('iol_shadow_latest.json','iol_shadow_rotation.json','iol_shadow_checkpoint.json','iol_shadow_metadata.json')
LEGACY_ENV=('POROTA_IOL_SHADOW_ROOT','POROTA_IOL_SHADOW_CACHE_PATH','POROTA_IOL_SHADOW_MODE','POROTA_IOL_SHADOW_SCOPE','POROTA_IOL_SHADOW_UNIVERSE')
ROOT_ENV='POROTA_IOL_OBSERVATION_ROOT'
CACHE_ENV='POROTA_IOL_OBSERVATION_CACHE_PATH'
SCHEMA='rc6.fci-namespace-metadata-diagnostic.v1'


class Hold(ValueError):
    pass


def need(ok):
    if not ok: raise Hold('FCI_NAMESPACE_DIAGNOSTIC_UNVERIFIED')


def _dir(root):
    for part in (*reversed(root.parents),root):
        info=part.lstat()
        need(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode))
    return root.lstat()


def _fingerprint(meta):
    return (meta.st_dev,meta.st_ino,meta.st_mode,meta.st_nlink,meta.st_uid,meta.st_gid,meta.st_size,meta.st_mtime_ns,meta.st_ctime_ns)


def _read_eight(root,uid):
    anchor=_dir(root)
    result={}
    private={}
    for name in (*FILES,*LEGACY_FILES):
        path=root/name
        try: m=path.lstat()
        except FileNotFoundError:
            result[name]={'present':False,'kind':'MISSING','single_link':None,'owner_matches':None}
            private[name]=None
            continue
        kind=('REGULAR' if stat.S_ISREG(m.st_mode) else 'SYMLINK' if stat.S_ISLNK(m.st_mode)
              else 'DIRECTORY' if stat.S_ISDIR(m.st_mode) else 'OTHER')
        result[name]={'present':True,'kind':kind,'single_link':m.st_nlink==1,'owner_matches':m.st_uid==uid}
        private[name]=_fingerprint(m)
    need(_fingerprint(_dir(root))==_fingerprint(anchor))
    return result,private


def _config(item):
    env=item.get('Config',{}).get('Env')
    need(type(env) is list and all(type(x) is str and '=' in x and '\x00' not in x for x in env))
    keys=set(); selected={}
    for row in env:
        k,_,v=row.partition('=')
        need(k and k not in keys);keys.add(k)
        if k in (ROOT_ENV,CACHE_ENV): selected[k]=v
    root=selected.get(ROOT_ENV,'')
    cache=selected.get(CACHE_ENV,'').strip()
    # Actual funds-only child overrides ROOT explicitly to canonical path.
    # Never follow an arbitrary override path; classify by lexical equality only.
    root_state='DEFAULT' if not root else 'CANONICAL' if root==CONTAINER_ROOT else 'NONCANONICAL'
    cache_state=('DEFAULT' if not cache else 'CANONICAL' if cache==CONTAINER_ROOT+'/'+FILES[0]
                 else 'LEGACY' if PurePosixPath(cache).name in LEGACY_FILES else 'NONCANONICAL')
    return {'legacy_env_present':{k:k in keys for k in LEGACY_ENV},
            'observer_root_config':root_state,'collector_root_effective':'FORCED_CANONICAL',
            'observer_cache_config':cache_state}


def capture(root,uid,item):
    """Internal fixed actor helper; caller holds verified existing SH fences."""
    need(type(uid) is int and uid==1000)
    config=_config(item)
    first,before=_read_eight(root,uid)
    second,after=_read_eight(root,uid)
    need(first==second and before==after)
    legacy=any(first[k]['present'] for k in LEGACY_FILES)
    env=any(config['legacy_env_present'].values())
    invalid=any(first[k]['present'] and (first[k]['kind']!='REGULAR' or first[k]['single_link'] is not True) for k in FILES)
    conflict=config['observer_cache_config'] not in ('DEFAULT','CANONICAL')
    blockers=[]
    if env: blockers.append('IOL_OBSERVATION_RETIRED_CONFIGURATION')
    if conflict: blockers.append('IOL_OBSERVATION_WRITER_CACHE_CONFLICT_OR_RETIRED_PATH')
    if legacy: blockers.append('IOL_OBSERVATION_CUSTODY_REQUIRED')
    if invalid: blockers.append('IOL_OBSERVATION_CANONICAL_PATH_UNSAFE')
    return {'schema':SCHEMA,'state':'OBSERVED_METADATA_ONLY','files':first,**config,
            'possible_writer_root_blockers':blockers,
            'effective_fci_failure_cause':'NO_VERIFICADO',
            'content_reads':0,'content_hashes':0,'writes':0,'provider_calls':0,
            'refresh_authority':False,'archive_authority':False,'deletion_authority':False,
            'runtime_authority':False,'server_enforced_read_only':False,'automatic_go':False}
