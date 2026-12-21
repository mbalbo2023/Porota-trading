"""Read an existing sanitized artifact, no network, no runtime writes."""
import json, zipfile, hashlib, sys
from collections import Counter
from pathlib import Path

def main():
    path=Path(sys.argv[1])
    with zipfile.ZipFile(path) as z:
        data=json.loads(z.read('exit_root_causes_16_18.json'))
    assert data['read_only'] is True and data['provider_requests']==0 and data['host_mutations']==0
    receipts={}; cause_decisions=Counter(); cause_rounds=Counter(); errors=Counter(); by_day=[]
    for day in data['days']:
        groups=day['exit_decisions']; daycause=Counter()
        for r in groups['rounds']:
            assert r['ref'] not in receipts
            receipts[r['ref']]=r; cause_rounds[r['cause']]+=1;cause_decisions[r['cause']]+=r['decision_count'];daycause[r['cause']]+=1
        for r in day['exit_book_events']['by_stage_exception_sqlite_iol']:
            errors['/'.join(str(x) for x in r['key'])]+=r['count']
        by_day.append({'day':day['session_date_art'],'rounds':dict(daycause),'decision_counts':groups['scope_counts']})
    print(json.dumps({'artifact_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'scope':data['scope'],
        'by_day':by_day,'distinct_degraded_rounds':len(receipts),'decision_cause_counts':dict(cause_decisions),'round_cause_counts':dict(cause_rounds),
        'round_budget_statuses':dict(Counter(r['budget_round'] for r in receipts.values())),
        'error_event_counts':dict(errors),'safe_capacity':'NO_VERIFICADO','global_round_success_rate':'NO_VERIFICADO'},indent=2))
if __name__=='__main__':main()
