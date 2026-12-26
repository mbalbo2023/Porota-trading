"""Offline independent custody check. Does not contact or change runtime."""
import argparse, hashlib, io, json, re, zipfile
from datetime import datetime
from pathlib import Path

def require(condition, reason):
    if not condition:
        raise ValueError(reason)

def strict_json(raw):
    def pairs(values):
        out={}
        for k,v in values:
            require(k not in out,'DUPLICATE_JSON_KEY')
            out[k]=v
        return out
    def bad(_): raise ValueError('NONFINITE_JSON')
    result=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)
    require(type(result)is dict,'BAD_JSON_OBJECT')
    return result

def validate_parked_safety(gate):
    require(type(gate) is dict and gate.get('status')=='READY' and gate.get('acceptance_mode')=='PARKED_NOT_DUE','PARKED_LIVENESS_MISSING')
    require(gate.get('heartbeat_count')==2 and gate.get('learning_validated') is False and gate.get('source_freshness_renewed') is False,'PARKED_LIVENESS_SCOPE')
    p=gate.get('prior_safety')
    require(type(p) is dict and set(p)=={'scope','state','status_receipt_at','real_orders_sent','provider_requests','real_routes'},'PRIOR_SAFETY_RECEIPT_SHAPE')
    require(p['scope']=='LAST_RETAINED_SHADOW_STATUS_NOT_CURRENT','PRIOR_SAFETY_SCOPE')
    expected={'PRIOR_SAFE_OBSERVATION':'PRIOR_ZERO_OBSERVED','PRIOR_SAFETY_UNKNOWN':'NO_VERIFICADO','NO_PRIOR_RECEIPT':'NOT_APPLICABLE','PRIOR_UNSAFE_OBSERVATION':'BLOCKED'}
    require(p['state'] in expected and gate.get('prior_safety_gate')==expected[p['state']],'PRIOR_SAFETY_GATE_INCONSISTENT')
    for key in ('real_orders_sent','provider_requests'):
        value=p[key]
        require(value is None or (type(value) is int and value>=0),'PRIOR_SAFETY_COUNTER_INVALID')
    require(p['real_routes'] is None or p['real_routes'] in ('NOT_CALLED','CALLED'),'PRIOR_SAFETY_ROUTE_INVALID')
    unsafe=any(type(p[k]) is int and p[k]>0 for k in ('real_orders_sent','provider_requests')) or p['real_routes']=='CALLED'
    require(not unsafe and p['state']!='PRIOR_UNSAFE_OBSERVATION','PRIOR_SHADOW_SAFETY_INCIDENT')
    if p['status_receipt_at'] is not None:
        observed=datetime.fromisoformat(p['status_receipt_at'])
        require(observed.tzinfo is not None,'PRIOR_SAFETY_CLOCK_INVALID')
    if p['state']=='PRIOR_SAFE_OBSERVATION':
        require(p['real_orders_sent']==p['provider_requests']==0 and p['real_routes']=='NOT_CALLED' and p['status_receipt_at'] is not None,'PRIOR_SAFETY_ZERO_UNVERIFIED')
    if p['state']=='NO_PRIOR_RECEIPT':
        require(all(p[k] is None for k in ('status_receipt_at','real_orders_sent','provider_requests','real_routes')),'PRIOR_SAFETY_ABSENCE_INCONSISTENT')
    return {'state':p['state'],'gate':gate['prior_safety_gate'],'scope':p['scope']}


def verify(a):
    require(Path(a.zip).stat().st_size<=32_000_000,'ZIP_OVERSIZE')
    raw=Path(a.zip).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==a.zip_digest.removeprefix('sha256:'),'ZIP_DIGEST_MISMATCH')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name in ('download.json','runtime.json','dashboard-playwright.json'):
            require(z.namelist().count(name)==1,'RECEIPT_MEMBER_INVALID')
            require(z.getinfo(name).file_size<=8_000_000,'RECEIPT_MEMBER_OVERSIZE')
        raw_dl=z.read('download.json')
        D=strict_json(raw_dl);R=strict_json(z.read('runtime.json'));J=strict_json(z.read('dashboard-playwright.json'))
    source=dict(source_sha=a.source_sha,source_tree=a.source_tree)
    identity=dict(**source,image_id=D.get('image_id'))
    require(re.fullmatch(r'sha256:[0-9a-f]{64}',str(identity['image_id'])) is not None,'IMAGE_ID_INVALID')
    require(D.get('schema')=='porota.release.download.v1','DOWNLOAD_SCHEMA')
    for k,v in dict(**identity,deployment_sha=a.product_sha,run_id=a.predeploy_run,run_attempt=a.predeploy_attempt,artifact_id=a.predeploy_artifact,artifact_digest=a.predeploy_digest).items():
        require(D.get(k)==v,'DOWNLOAD_BINDING_'+k.upper())
    require(R.get('schema')=='porota.rootless.deploy.v1','RUNTIME_SCHEMA')
    require(R.get('deployment_sha')==a.product_sha,'PRODUCT_MISMATCH')
    require(R.get('download_receipt_sha256')==hashlib.sha256(raw_dl).hexdigest(),'DOWNLOAD_RECEIPT_HASH_MISMATCH')
    attempt=f'{a.promotion_run}-{a.promotion_attempt}'
    for name,row in [('RUNTIME',R),('DASHBOARD',J),('INVENTORY',R['installed_inventory']),('REPLAY',R['synthetic_replay']),('RELEASE',R['release_evidence'])]:
        require(all(row.get(k)==v for k,v in identity.items()),name+'_IDENTITY_MISMATCH')
        require(row.get('attempt')==attempt,name+'_ATTEMPT_MISMATCH')
        if name!='RELEASE':
            require(type(row.get('real_orders_sent')) is int and row['real_orders_sent']==0,name+'_ORDERS_NOT_ZERO')
    require(R.get('state')=='VALIDADO_RUNTIME' and R.get('phase')=='COMPLETE','RUNTIME_INCOMPLETE')
    P=R['deployment_phases']
    require(P['physical_installation']['state']=='DESPLEGADO' and P['initial_health']['state']=='VALIDADO_RUNTIME','PHYSICAL_INSTALL_MISSING')
    integral=P['integral_audit']
    expected={'critical_scheduler_bindings','dashboard_playwright','installed_inventory','isolated_replay','physical_and_initial_health','release_evidence'}
    require(integral['state']=='VALIDADO_RUNTIME' and set(integral['checks'])==expected and all(v is True for v in integral['checks'].values()),'POSTFLIGHT_INCOMPLETE')
    require(R['operating_mode']=='PRODUCTION_PAPER' and R['execution_mode']=='SIMULATION' and R['shadow_isolated'] is True,'MODE_OR_ISOLATION')
    require(R['health']['orders_guard']=='BLOCKED' and R['health']['market_session']=='MARKET_CLOSED','MARKET_OR_ORDER_GUARD')
    require(R['database']['paper_mode']=='PRODUCTION_PAPER' and type(R['database']['real_orders_sent'])is int and R['database']['real_orders_sent']==0,'DATABASE_SAFETY')
    require(R['boca_touched'] is False and R['ppi_watch_touched'] is False,'UNRELATED_SCOPE_TOUCHED')
    require(J['schema']=='porota.dashboard.playwright.v1' and J['state']=='VERIFICADO' and J['read_only'] is True and J['dashboard_cid']==R['roles']['dashboard'],'DASHBOARD_NOT_VERIFIED')
    require(type(J['javascript_error_count'])is int and J['javascript_error_count']==0,'DASHBOARD_JS_ERRORS')
    require(R['installed_inventory']['read_only'] is True,'INVENTORY_NOT_READ_ONLY')
    require(R['synthetic_replay']['status']=='PASS' and R['synthetic_replay']['network']=='NONE' and R['synthetic_replay']['operational_mounts']==0 and R['synthetic_replay']['failed_or_skipped']==0,'REPLAY_INCOMPLETE')
    F=R['release_evidence']['details']['counterfactual']
    prior_safety=None
    if not a.baseline_322:
        prior_safety=validate_parked_safety(R.get('shadow_parked'))
        require(R['fixed_income_sale_requested'] is False,'UNAUTHORIZED_FI_SALE_REQUEST')
        require(F.get('state')=='DEFERRED_NOT_DUE' and F.get('reason')=='CANONICAL_POSTCLOSE_OWNER_ONLY' and F.get('analysis_performed') is False and F.get('source_freshness_renewed') is False and F.get('calendar_phase_due') is False and F.get('mode')=='PRODUCTION_PAPER' and type(F.get('real_orders_sent')) is int and F['real_orders_sent']==0,'COUNTERFACTUAL_DEPLOY_ADMISSION')
    return {'status':'PASS_BASELINE_ONLY' if a.baseline_322 else 'CANONICAL_RECEIPT_CUSTODY_PASS','image_id':identity['image_id'],'source_sha':a.source_sha,'source_tree':a.source_tree,'product_sha':a.product_sha,'attempt':attempt,'state':R['state'],'phase':R['phase'],'cf_release_state':F['state'],'shadow_prior_safety':prior_safety,'real_orders_sent':R['real_orders_sent'],'dashboard_routes':J['menu_navigation_count'],'dashboard_details':J['first_page_details']['opened'],'tablet_details':J['tablet_first_page_details']['opened'],'synthetic_cases':R['synthetic_replay']['count']}

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('zip','zip-digest','source-sha','source-tree','product-sha','predeploy-digest'):
        p.add_argument('--'+n,required=True)
    for n in ('predeploy-run','predeploy-attempt','predeploy-artifact','promotion-run','promotion-attempt'):
        p.add_argument('--'+n,required=True,type=int)
    p.add_argument('--baseline-322',action='store_true')
    a=p.parse_args()
    if a.baseline_322:
        require(a.promotion_run==51943299218 and a.source_sha=='1cd1b943057b2f35f17ebff7d7fb11c3e6615582','BASELINE_MODE_NOT_AUTHORIZED_FOR_OTHER_SOURCE')
    print(json.dumps(verify(a),sort_keys=True))
