"""Offline binding helper: emits only a candidate YAML file, never pushes."""
import argparse,datetime,json,re
from pathlib import Path
P={
 'FINAL_PRODUCT_SHA':('deployment_sha',r'[a-f0-9]{40}'),
 'FINAL_SOURCE_SHA':('source_sha',r'[a-f0-9]{40}'),
 'FINAL_SOURCE_TREE':('source_tree',r'[a-f0-9]{40}'),
 'FINAL_IMAGE_ID':('image_id',r'sha256:[a-f0-9]{64}'),
 'PROMOTION_RUN_ID':('promotion_run_id',r'[1-9][0-9]*'),
 'PROMOTION_ARTIFACT_ID':('promotion_artifact_id',r'[1-9][0-9]*'),
 'PROMOTION_ARTIFACT_DIGEST':('promotion_digest',r'sha256:[a-f0-9]{64}'),
 'PREDEPLOY_RUN_ID':('predeploy_run_id',r'[1-9][0-9]*'),
 'PREDEPLOY_RUN_ATTEMPT':('predeploy_run_attempt',r'[1-9][0-9]*'),
 'PREDEPLOY_ARTIFACT_ID':('predeploy_artifact_id',r'[1-9][0-9]*'),
 'PREDEPLOY_ARTIFACT_DIGEST':('predeploy_digest',r'sha256:[a-f0-9]{64}'),
 'SAME_DAY_TRUSTED_PAUSE_SHA256':('pause_sha256',r'[a-f0-9]{64}'),
 'EXACT_WEEKEND_DATE_AR':('date_ar',r'20[0-9]{2}-[0-9]{2}-[0-9]{2}'),
}
def bind(template,bindings):
 assert set(bindings)=={key for key,_ in P.values()}
 assert datetime.date.fromisoformat(bindings['date_ar']).weekday()>=5
 for placeholder,(key,pattern) in P.items():
  value=str(bindings[key]); token='__'+placeholder+'__'
  assert template.count(token)==1 and re.fullmatch(pattern,value), placeholder
  template=template.replace(token,value)
 assert not re.search(r'__[A-Z][A-Z0-9_]+__',template)
 return template
def main():
 p=argparse.ArgumentParser()
 for n in ('template','bindings','output'):p.add_argument('--'+n,type=Path,required=True)
 a=p.parse_args()
 assert a.output.resolve()!=a.template.resolve()
 with a.output.open('x') as f: f.write(bind(a.template.read_text(),json.loads(a.bindings.read_bytes())))
if __name__=='__main__':main()
