"""Scope-aware aggregate of canonical receipts. Does not imply live readiness."""
import argparse,hashlib,io,json,zipfile
from pathlib import Path
def req(v,w):
    if not v:raise ValueError(w)
def read(p,sha,source,tree,attempt):
    f=Path(p);req(f.stat().st_size<=32_000_000,'ZIP_OVERSIZE')
    raw=f.read_bytes();req(hashlib.sha256(raw).hexdigest()==sha.removeprefix('sha256:'),'DIGEST_MISMATCH')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for n in ('runtime.json','dashboard-playwright.json'):req(z.namelist().count(n)==1 and z.getinfo(n).file_size<=8_000_000,'RECEIPT_MEMBER')
        r=json.loads(z.read('runtime.json'));d=json.loads(z.read('dashboard-playwright.json'))
    for x in (r,d):
        req(x['source_sha']==source and x['source_tree']==tree and x['attempt']==attempt and x['real_orders_sent']==0,'IDENTITY_OR_ORDERS')
    s=r['sector_universe'];req(s['source_sha']==source and s['source_tree']==tree and s['paper_entry_authority'] is False,'SECTOR_RECEIPT_NOT_AUTHORITY')
    keys=set(s['totals'])
    req(all(set(row)==keys and all(type(v)is int and v>=0 for v in row.values()) for row in s['by_family'].values()),'SECTOR_COUNT_SCHEMA')
    req(all(s['totals'][k]==sum(row[k] for row in s['by_family'].values()) for k in keys),'SECTOR_COUNT_SUM')
    req(all(row['mapped']+row['unmapped']==row['scanner'] and row['scanner_hold']<=row['scanner'] and row['scanner_ambiguous']<=row['scanner'] for row in s['by_family'].values()),'SCANNER_COUNT_PARTITION')
    f=d['family_execution'];coverage={}
    for n,row in f['pagination_coverage'].items():
        v_count=row['rows_verified'];v_total=row['visible_total']
        req(type(v_count)is int and type(v_total)is int and 0<=v_count<=v_total,'UI_COVERAGE_COUNT')
        if row['state']=='COMPLETE_VISIBLE_SNAPSHOT':req(v_count==v_total,'FALSE_UI_COMPLETE')
        coverage[n]={'rows_verified':v_count,'visible_total':v_total,'state':row['state']}
    return {'source_sha':source,'source_tree':tree,'attempt':attempt,'sector_scope':'PHYSICAL_REFERENCE_NOT_READY_NOT_ENTRY_AUTHORITY','sector_totals':s['totals'],'sector_families':s['by_family'],'dashboard_pagination_scope':f['scope'],'dashboard_pagination_complete':f['pagination_complete'],'dashboard_family_visible_snapshot_coverage':coverage}
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for n in ('zip','digest','source-sha','source-tree','attempt'):p.add_argument('--'+n,required=True)
    a=p.parse_args();print(json.dumps(read(a.zip,a.digest,a.source_sha,a.source_tree,a.attempt),sort_keys=True))
