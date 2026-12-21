"""Causal historical census, not an alternative portfolio or proposal to force a hold."""
from pathlib import Path
from decimal import Decimal
from collections import defaultdict
from argparse import ArgumentParser
from hashlib import sha256
from datetime import datetime
import json,zipfile
p=ArgumentParser(description=__doc__);p.add_argument('zip');p.add_argument('sha256');a=p.parse_args();raw=Path(a.zip).read_bytes();assert sha256(raw).hexdigest()==a.sha256
with zipfile.ZipFile(a.zip) as z:r=json.loads(z.read('wheels_16_18.json'))
assert r['read_only'] and r['query_only'] and r['real_orders_sent']==0
out=[]
for d in r['days']:
 assert d['ledger']['status']=='OBSERVED'; group=defaultdict(list)
 for pos in d['ledger']['positions']:
  if pos['key'][1] in ('BONOS','LETRAS','OBLIGACIONES','ON') and pos['closed_at']:
   group[tuple(pos['key'])].append(pos)
 previous_loss=[]
 for key,rows in group.items():
  rows.sort(key=lambda pos:datetime.fromisoformat(pos['opened_at']))
  for pos in rows[1:]:
   prior=[q for q in rows if datetime.fromisoformat(q['closed_at'])<datetime.fromisoformat(pos['opened_at'])]
   if prior and Decimal(max(prior,key=lambda q:datetime.fromisoformat(q['closed_at']))['net'])<0:previous_loss.append(pos)
 out.append({'day':d['session_date_art'],'debt_closed':sum(map(len,group.values())),'distinct_debt_keys':len(group),'same_day_reentry_after_prior_known_loss':len(previous_loss),'factual_net_ars':str(sum((Decimal(pos['net']) for pos in previous_loss),Decimal(0))),'profitable':sum(Decimal(pos['net'])>0 for pos in previous_loss)})
print(json.dumps({'schema':'rc6.debt-reentry-census.v1','source_zip_sha256':a.sha256,'observed_release_source_sha':r['source_sha'],'method':'exact instrument key; exclude equal timestamp and later outcomes; same session only; factual subset, NOT counterfactual P&L','new_fills':None,'alternative_pnl':None,'days':out},indent=2))
