"""Exact predecessor read-only learning continuity proof after #315 preinstall block."""
from pathlib import Path
import os, json, sys, argparse, re
ROOT=Path('/opt/porota-trading')

def host():
    import pwd
    account=pwd.getpwuid(os.getuid())
    assert account.pw_name=='porotaadmin' and os.getuid()==os.geteuid()
    source=Path(account.pw_dir)/'.local/state/porota-rc6/releases'/SOURCE/'source'
    assert source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents))
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    from scripts.rc6_deferred_deploy_continuity import observe
    from scripts.porota_rootless_host import parse_env
    user=Identity.current(); path=ROOT/DB_RELATIVE
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state['deployment_sha'],state['source_sha'],state['source_tree'],state['image_id'],state['attempt'])==(PRODUCT,SOURCE,TREE,IMAGE,ATTEMPT)
        assert state['real_orders_sent']==0 and state['health']['orders_guard']=='BLOCKED' and state['execution_mode']=='SIMULATION' and state['operating_mode']=='PRODUCTION_PAPER'
        assert database_snapshot(path)==state['database']
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ('observer','dashboard','shadow'):
        c=manager.check_role(state,role)
        assert c['State']['Running'] and not c['State'].get('Restarting',False) and c['Image']==IMAGE
        roles[role]={'running':True,'health':c['State'].get('Health',{}).get('Status')}
    c=manager.check_role(state,'shadow')
    env=parse_env('\n'.join(c['Config']['Env']))
    enabled={'true':True,'false':False}[env.get('POROTA_SHADOW_DEFERRED_LEARNING','false').lower()]
    proof=observe(path,enabled=enabled,source_sha=SOURCE,source_tree=TREE)
    run=manager.docker.command_result('container','exec',state['roles']['shadow'],'python','-B','-c',FRAGMENT,SOURCE,TREE,EPOCH,'2026-12-22',timeout=25)
    if run.returncode or len(run.stdout)>262144:
        fragment={'state':'NO_VERIFICADO','reason':'SHADOW_RO_FRAGMENT_FAILED','exit_code':run.returncode}
    else:
        fragment=json.loads(run.stdout)
    with scheduler_lock(user):
        final,_=read_release_state(user)
        assert final==state and database_snapshot(path)==state['database']
    return {'state':'OBSERVED','source_sha':SOURCE,'source_tree':TREE,'deployment_sha':PRODUCT,'image_id':IMAGE,'attempt':ATTEMPT,'roles':roles,'deferred':proof,'fragment':fragment,'real_orders_sent':0,'provider_requests':0,'host_mutations':0}

def main():
    p=argparse.ArgumentParser();p.add_argument('--receipt',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--fragment',type=Path,required=True);a=p.parse_args()
    sys.path.insert(0,str(Path('installed-code').resolve()))
    from scripts.porota_actions_host import connection,ssh_run,validate_runtime_receipt
    receipt=json.loads(a.receipt.read_bytes());validate_runtime_receipt(receipt,receipt,0)
    assert receipt['source_sha']=='9140671332ee4199d6aa773f6b9924c7ab8b2ad8' and receipt['source_tree']=='04ee296f90b8462c69c26b823b82b8b6f306b96e' and receipt['attempt']=='50958002908-1'
    assert receipt['deployment_sha']=='9c45079869bde91a599b75bc54fb11681e279f17' and receipt['image_id']=='sha256:308ee2e2a74c0cc86006a8593ac009ce7d0ee4b55ef12fa806b240c38cb0e1ac'
    text=Path(__file__).read_text().rsplit('\ndef main():',1)[0]
    for name,key in [('PRODUCT','deployment_sha'),('SOURCE','source_sha'),('TREE','source_tree'),('IMAGE','image_id'),('ATTEMPT','attempt')]:text+=f'\n{name}={receipt[key]!r}\n'
    text+='\nEPOCH="8010134421badeb5a202226be35c6868d8285d7bb7f7185402a8f7c158a8dfd3"\n'
    text+=f'\nFRAGMENT={a.fragment.read_text()!r}\n'
    text+='\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({"state":"NO_VERIFICADO","error":type(e).__name__}))\n'
    result={'state':'NO_VERIFICADO','reason':'REMOTE_OBSERVATION_UNAVAILABLE'}
    try:
        with connection(os.environ) as (ssh,_,_target):
            got=ssh_run(ssh,['/usr/bin/python3','-I','-B','-'],data=text.encode(),timeout=90)
        if not got.returncode and len(got.stdout)<=524288:result=json.loads(got.stdout)
    except (OSError,ValueError):pass
    a.out.write_text(json.dumps(result,sort_keys=True,separators=(',',':'))+'\n')
    print('READ_ONLY',result.get('state'),result.get('deferred',{}).get('state'),result.get('fragment',{}).get('state'),result.get('real_orders_sent'))
    return int(result.get('state')!='OBSERVED')
if __name__=='__main__':raise SystemExit(main())
