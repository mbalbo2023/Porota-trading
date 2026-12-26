"""Local verification of two already-downloaded, digest-verified audit ZIPs."""
import argparse,hashlib,json,zipfile
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--before',required=True,type=Path)
p.add_argument('--before-digest',required=True)
p.add_argument('--after',required=True,type=Path)
p.add_argument('--after-digest',required=True)
p.add_argument('--after-source',required=True)
p.add_argument('--after-tree',required=True)
p.add_argument('--after-product',required=True)
p.add_argument('--after-promotion',required=True,type=int)
def load(path,expected):
    b=path.read_bytes()
    assert len(b)<=16*1024*1024 and hashlib.sha256(b).hexdigest()==expected.removeprefix('sha256:')
    with zipfile.ZipFile(path) as z:
        files=[f for f in z.infolist() if f.filename in ('post-audit-322.json','post-audit-323.json')]
        assert len(files)==1 and files[0].file_size<=4*1024*1024
        j=json.loads(z.read(files[0]))
    assert j['state']=='OBSERVED' and j['read_only'] is True
    assert j['real_orders_sent']==j['provider_requests']==j['host_mutations']==0
    assert j['safety']['phase']=='CLOSED'
    return j
def view(j):
    r=j['resources']
    c=r['process_role_census']
    assert c['state']=='OBSERVED' and 25<=r['elapsed_s']<=45
    roles={}
    for row in c['rows']:
        role=row['role']
        if role=='UNKNOWN':continue
        assert role not in roles
        roll=row.get('rollup_kib_end') or {}
        io=row.get('io_delta') or {}
        roles[role]={'cores':row.get('cpu_cores_mean'),
                     'PSS_MiB':round(row['pss_kib_end']/1024,2) if type(row.get('pss_kib_end')) in (int,float) else None,
                     'swap_PSS_MiB':round(roll['SwapPss']/1024,2) if type(roll.get('SwapPss')) in (int,float) else None,
                     'disk_read_MiB':round(io['read_bytes']/1024**2,2) if type(io.get('read_bytes')) is int else None,
                     'disk_write_MiB':round(io['write_bytes']/1024**2,2) if type(io.get('write_bytes')) is int else None}
    return roles
def main():
    a=p.parse_args()
    before,after=load(a.before,a.before_digest),load(a.after,a.after_digest)
    assert (before['source_sha'],before['source_tree'],before['deployment_sha'])==('1cd1b943057b2f35f17ebff7d7fb11c3e6615582','b71443d3fcf45095ad6e2bd3df20f7f98e80b732','f7cdd37b0c8d73d7ad56a4572742714acb1141d3')
    assert (after['source_sha'],after['source_tree'],after['deployment_sha'])==(a.after_source,a.after_tree,a.after_product)
    assert int(after['promotion_receipt']['run_id'])==a.after_promotion
    assert after['shadow_daily_gate']['state']=='OBSERVED_PARKED_NOT_DUE'
    prior=after['shadow_custody']['shadow_prior_safety']
    assert prior['scope']=='LAST_RETAINED_SHADOW_STATUS_NOT_CURRENT'
    assert prior['state'] in ('PRIOR_SAFE_OBSERVATION','PRIOR_SAFETY_UNKNOWN','NO_PRIOR_RECEIPT')
    assert all(prior[k] is None or (type(prior[k]) is int and prior[k]==0) for k in ('real_orders_sent','provider_requests')) and prior['real_routes'] in (None,'NOT_CALLED')
    vb,va=view(before),view(after)
    print(json.dumps({'scope':'OBSERVED DIFFERENT HISTORICAL CUTS, NOT CONTROLLED A/B',
       'before_utc':before['cut_at_utc'],'after_utc':after['cut_at_utc'],
       'before_window_s':before['resources']['elapsed_s'],'after_window_s':after['resources']['elapsed_s'],'shadow_prior_safety':prior,
       'roles':{r:{'before':vb[r],'after':va[r]} for r in sorted(vb.keys()&va.keys())}},sort_keys=True))
if __name__=='__main__':main()
