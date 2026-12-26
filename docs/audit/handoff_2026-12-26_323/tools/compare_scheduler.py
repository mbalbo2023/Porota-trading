"""Compare the two exact canonical promotion inventories offline, never run a unit."""
import argparse, collections, hashlib, io, json, zipfile
from datetime import datetime
from pathlib import Path
def require(x,why):
    if not x:raise ValueError(why)
def utc(s):
    return datetime.fromisoformat(s.replace('Z','+00:00')) if s else None
def load(path,digest,source,tree,promotion):
    p=Path(path);require(p.stat().st_size<=32_000_000,'ZIP_OVERSIZE')
    raw=p.read_bytes();require(hashlib.sha256(raw).hexdigest()==digest.removeprefix('sha256:'),'ZIP_DIGEST_MISMATCH')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist().count('runtime.json')==1,'RUNTIME_RECEIPT_MISSING')
        require(z.getinfo('runtime.json').file_size<=8_000_000,'RECEIPT_OVERSIZE')
        r=json.loads(z.read('runtime.json'))
    require(r['source_sha']==source and r['source_tree']==tree and r['attempt']==f'{promotion}-1','RECEIPT_IDENTITY')
    require(r['state']=='VALIDADO_RUNTIME' and r['phase']=='COMPLETE' and r['real_orders_sent']==0,'RECEIPT_STATE')
    s=r['installed_inventory']['scheduler'];require(s['state']=='OBSERVED' and s['requested_units']==s['observed_units'] and not s['unit_probe_failures'],'SCHEDULER_INCOMPLETE')
    require(s['requested_units']==len(s['services'])+len(s['timers']),'CENSUS_COUNT_MISMATCH')
    require(s['critical_bindings']['state']=='VALIDADO_RUNTIME','CRITICAL_BINDINGS')
    return s,utc(r['deployment_phases']['physical_installation']['containers_started_at'])
def compare(b,a,installed):
    changes={}
    for k in ('services','timers'):
        differences=[]
        for n in sorted(set(b[k])|set(a[k])):
            if n not in b[k] or n not in a[k]:
                differences.append({'unit':n,'change':'ADDED' if n not in b[k] else 'REMOVED'})
                continue
            before,after=b[k][n],a[k][n]
            fields=['load','enabled','role']
            if k=='timers': fields+=['active','binding','service_expected','service_observed']
            Delta={f:[before.get(f),after.get(f)] for f in fields if before.get(f)!=after.get(f)}
            if Delta:differences.append({'unit':n,'changed_fields':Delta})
        changes[k]=differences
    failures=[]
    for n,v in sorted(a['services'].items()):
        if v.get('active')!='failed':continue
        clock=utc(v.get('finished_at'))
        failures.append({'unit':n,'classification':'POSTINSTALL_FAILURE' if clock and installed and clock>=installed else 'HISTORICAL_PREINSTALL_FAILURE' if clock and installed else 'TIMESTAMP_UNVERIFIED','exit_status':v.get('exit_status'),'finished_at':v.get('finished_at')})
    parked_required=[n for n in b['services'] if b['services'][n].get('active')=='failed' and n in a['services']]
    historical_recovery=[]
    for n in parked_required:
        v=a['services'][n];clock=utc(v.get('finished_at'))
        historical_recovery.append({'unit':n,'status':'POSTINSTALL_EXIT_ZERO' if clock and installed and clock>=installed and v.get('exit_status')==0 and v.get('active')!='failed' else 'NO_POSTINSTALL_SUCCESS_OBSERVED','finished_at':v.get('finished_at')})
    return {'status':'INVESTIGATE_CHANGE' if any(changes.values()) or any(v['classification']!='HISTORICAL_PREINSTALL_FAILURE' for v in failures) else 'NO_NEW_TIMER_OR_SCHEDULER_CONFIG_DRIFT_OBSERVED','before_count':b['requested_units'],'after_count':a['requested_units'],'before_active_timers':sum(v.get('active')=='active' for v in b['timers'].values()),'after_active_timers':sum(v.get('active')=='active' for v in a['timers'].values()),'changes':changes,'failed_services':failures,'historical_recovery':historical_recovery}
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('before','before-digest','after','after-digest','after-source','after-tree'):
        p.add_argument('--'+n,required=True)
    p.add_argument('--after-promotion',type=int,required=True)
    g=p.parse_args()
    b,_=load(g.before,g.before_digest,'1cd1b943057b2f35f17ebff7d7fb11c3e6615582','b71443d3fcf45095ad6e2bd3df20f7f98e80b732',51943299218)
    a,installed=load(g.after,g.after_digest,g.after_source,g.after_tree,g.after_promotion)
    print(json.dumps(compare(b,a,installed),sort_keys=True))
