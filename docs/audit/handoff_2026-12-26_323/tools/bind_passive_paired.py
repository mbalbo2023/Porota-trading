"""Offline exact source/runtime binder. Never calls GitHub or writes operational state."""
import argparse,datetime,json,re,hashlib
from pathlib import Path
import yaml
OLD_SHA='efca43f3ec1394c09b9328a298f5f149c0e65a8a'; OLD_TREE='107a0c0722856325bb96ea2e01d248cf9a7d0895'
BASE_SHA='1cd1b943057b2f35f17ebff7d7fb11c3e6615582'; BASE_TREE='b71443d3fcf45095ad6e2bd3df20f7f98e80b732'; BASE_ARTIFACT='17897068364'; BASE_DIGEST='3f09cf0d3a299ec829197b0a358291bdc14f9265a1629fbfec78c00243d85fe7'
SPEC={'source_sha':r'[a-f0-9]{40}','source_tree':r'[a-f0-9]{40}','product_sha':r'[a-f0-9]{40}','deploy_run':r'[1-9][0-9]*','deploy_number':r'323','image_id':r'sha256:[a-f0-9]{64}','predeploy_run':r'[1-9][0-9]*','after_artifact':r'[1-9][0-9]*','after_digest':r'[a-f0-9]{64}','date_ar':r'2026-12-(26|27)','exit_reader_blob':r'[a-f0-9]{40}'}
def replace(s,before,after,count):
 assert s.count(before)==count,(before,s.count(before),count)
 return s.replace(before,str(after))
def bind(kind,s,b):
 assert set(b)==set(SPEC)
 v={k:str(x) for k,x in b.items()}
 assert all(re.fullmatch(p,v[k]) for k,p in SPEC.items())
 assert datetime.date.fromisoformat(v['date_ar']).weekday()>=5
 assert v['source_sha']!=BASE_SHA and v['source_tree']!=BASE_TREE and v['after_artifact']!=BASE_ARTIFACT and v['after_digest']!=BASE_DIGEST
 if kind=='passive':
  for a,k,n in [(OLD_SHA,'source_sha',3),(OLD_TREE,'source_tree',2),('__PRODUCT_SHA__','product_sha',2),('__DEPLOY_RUN__','deploy_run',6),('__DEPLOY_NUMBER__','deploy_number',1),('__IMAGE_ID__','image_id',1),('2026-12-26','date_ar',1)]:s=replace(s,a,v[k],n)
  for a,x in [('name: "RC6 #322 post-promotion','name: "RC6 #323 post-promotion'),('name: Verify exact #322 promotion','name: Verify exact #323 promotion'),('name: rc6-322-post-audit-','name: rc6-323-post-audit-')]:s=replace(s,a,x,1)
  assert '#322\'s 0.92245 core cut' in s
 elif kind=='paired':
  for a,k,n in [(OLD_SHA,'source_sha',4),(OLD_TREE,'source_tree',3),('__PRODUCT_SHA__','product_sha',1),('__DEPLOY_RUN__','deploy_run',2),('__DEPLOY_NUMBER__','deploy_number',1),('__PREDEPLOY_RUN__','predeploy_run',1),('__AFTER_ARTIFACT__','after_artifact',1),('__AFTER_DIGEST__','after_digest',1),('4ad0dd9461adf08be47dc911fe8df521e06bd002','exit_reader_blob',1)]:s=replace(s,a,v[k],n)
  s=replace(s,'name: RC6 post-322 exact paired','name: RC6 #323 exact paired',1)
  s=replace(s,'name: rc6-322-offhost-paired-','name: rc6-323-offhost-paired-',1)
  s=replace(s,'name: rc6-322-python-calc-paired-','name: rc6-323-python-calc-paired-',1)
  s=s.replace('rc6-322-replay/result','rc6-323-replay/result').replace('$RUNNER_TEMP/rc6-322-replay"','$RUNNER_TEMP/rc6-323-replay"')
  assert all(x in s for x in [BASE_SHA,BASE_TREE,BASE_ARTIFACT,BASE_DIGEST,'branches: [audit/rc6-322-replay-offhost-20261226]','paths: [\'.github/workflows/rc6-322-replay-offhost-once.yml\']'])
 else:raise ValueError(kind)
 assert not re.search(r'__[A-Z][A-Z0-9_]+__',s)
 assert all(x in s for x in [v['source_sha'],v['source_tree'],v['product_sha'],v['deploy_run']])
 parsed=yaml.safe_load(s); assert isinstance(parsed.get('jobs'),dict)
 return s
def main():
 p=argparse.ArgumentParser();p.add_argument('kind',choices=['passive','paired']);p.add_argument('--template',type=Path,required=True);p.add_argument('--bindings',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();assert a.output.resolve()!=a.template.resolve();raw=bind(a.kind,a.template.read_text(),json.loads(a.bindings.read_bytes()));
 with a.output.open('x') as f:f.write(raw)
 print(hashlib.sha256(raw.encode()).hexdigest())
if __name__=='__main__':main()
