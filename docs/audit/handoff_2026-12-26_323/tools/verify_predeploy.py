"""Independent immutable predeploy artifact custody; read-only, no extraction."""
import argparse, hashlib,json,re,zipfile
from pathlib import Path

def check(x,code):
    if not x: raise ValueError(code)

def sha(stream):
    h=hashlib.sha256()
    while chunk:=stream.read(1024*1024):h.update(chunk)
    return h.hexdigest()

def strict(raw):
    def pairs(items):
        out={}
        for k,v in items:
            check(k not in out,'DUPLICATE_JSON_KEY');out[k]=v
        return out
    def constant(_):raise ValueError('NONFINITE_JSON')
    val=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant)
    check(type(val) is dict,'JSON_SHAPE');return val

def verify(a):
    p=Path(a.zip);check(0<p.stat().st_size<=1024**3,'ZIP_BOUND')
    with p.open('rb') as f:check(sha(f)==a.digest.removeprefix('sha256:'),'ZIP_DIGEST_MISMATCH')
    names={'code-tests.json','porota-deploy-bundle-v2-manifest.json','functional.json','porota-deploy-bundle-v2.tgz','porota-predeploy-image.tar.gz'}
    with zipfile.ZipFile(p) as z:
        check(len(z.namelist())==6 and set(z.namelist())==names|{'release.json'},'ZIP_MEMBERS')
        def read(n,limit):
            check(0<z.getinfo(n).file_size<=limit,'JSON_BOUND');return strict(z.read(n))
        r=read('release.json',32768);c=read('code-tests.json',2*1024**2);f=read('functional.json',65536);b=read('porota-deploy-bundle-v2-manifest.json',2*1024**2)
        ident={'source_sha':a.source,'source_tree':a.tree,'image_id':r.get('image_id')}
        check(re.fullmatch('sha256:[a-f0-9]{64}',str(ident['image_id'])) is not None,'IMAGE_ID')
        for row,schema in ((r,'porota.release.v1'),(c,'porota.code-tests.v1'),(f,'porota.functional.v1')):
            check(row.get('schema')==schema and all(row.get(k)==v for k,v in ident.items()),'EXACT_SOURCE_IMAGE_BINDING')
        check(r['build_run_id']==a.run and r['build_run_attempt']==a.attempt,'EXACT_BUILD_RUN')
        check(r['operating_mode']=='PRODUCTION_PAPER' and r['execution_mode']=='SIMULATION' and r['real_order_capability']=='BLOCKED' and type(r['real_orders_sent_required']) is int and r['real_orders_sent_required']==0,'PAPER_MODE')
        check(set(r['members'])==names,'RELEASE_MEMBER_MANIFEST')
        for n in sorted(names):
            rec=r['members'][n];check(rec['bytes']==z.getinfo(n).file_size and 0<rec['bytes']<=1024**3,'INNER_SIZE')
            with z.open(n) as stream:check(sha(stream)==rec['sha256'],'INNER_DIGEST')
        check(b['schema_version']==1 and b['status']=='GREEN' and b['bundle_sha256']==r['members']['porota-deploy-bundle-v2.tgz']['sha256'] and b['file_count']==len(b['files']),'BUNDLE_MANIFEST')
        check(c['status']=='PASS' and c['runner_mode']=='GOVERNED_EXACT_SERIAL_SHARDS' and c['shards']==16 and c['execution_workers']==1 and c['automatic_deploy'] is False,'CI_MODE')
        check(type(c['collected']) is int and c['collected']>0 and c['executed']==c['collected'] and c['globally_discovered']==c['executed']+c['retired_testcases'] and all(type(c[k]) is int and c[k]==0 for k in ('failed','errors','skipped')) and c['failure_ids']==c['failure_locations']==[],'CI_QUORUM')
        if not a.baseline_322:
            sdk=c['sdk_partition'];check(sdk['schema']=='rc6.ci.sdk-partition.v1' and sdk['active_scope_verified']=='SDK_ABSENT' and sdk['archive_scope_verified']=='PINNED_OFFHOST_OVERLAY_ONLY' and sdk['discovery_scope_verified']=='ARCHIVE_DISCOVERY_ONLY' and sdk['active_collected_executed']>0 and sdk['archive_collected_executed']>0 and sdk['active_collected_executed']+sdk['archive_collected_executed']==c['collected'],'SDK_QUORUM')
        check(f['status']=='PASS' and f['environment']=='ISOLATED_SYNTHETIC_CI' and f['order_routes_blocked'] is True and f['paper_mode']=='PRODUCTION_PAPER' and type(f['real_orders_sent']) is int and f['real_orders_sent']==0 and f['sqlite_integrity']=='ok' and f['sqlite_journal_mode']=='wal' and f['tested_order_routes']>=3 and all(v==200 for v in f['http'].values()),'FUNCTIONAL_GATE')
        return {**ident,'status':'PASS_BASELINE_ONLY' if a.baseline_322 else 'IMMUTABLE_ARTIFACT_CUSTODY_PASS','run':a.run,'attempt':a.attempt,'cases':c['executed'],'retired_cases':c['retired_testcases'],'files':b['file_count'],'real_orders_sent':0}
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('zip','digest','source','tree'):p.add_argument('--'+n,required=True)
    for n in ('run','attempt'):p.add_argument('--'+n,type=int,required=True)
    p.add_argument('--baseline-322',action='store_true');a=p.parse_args()
    if a.baseline_322:check(a.run==51906991239 and a.source=='1cd1b943057b2f35f17ebff7d7fb11c3e6615582','BASELINE_ONLY')
    print(json.dumps(verify(a),sort_keys=True))
