import copy,unittest
from paper_owner_runtime313_followup import ownership_verdict

def baseline(phase='CLOSED'):
    src,tree='a'*40,'b'*40
    return {'status':'OBSERVED','real_orders_sent':0,'provider_requests':0,'host_mutations':0,'query_only':True,'read_only':True,'python':'3.12.16','dependencies':{'numpy':'2.5.5','scipy':'1.18.1','scikit-learn':'1.10.0'},'shadow_network_isolated':True,'shadow_deferred_flag':True,'source_sha':src,'source_tree':tree,'market_phase':phase,'selector_worker':{'controller_fresh':True,'pid_alive':True,'roles_match':True,'canonical_gate':'READY','canonical_receipt':{'current_worker_bound':True,'phase':phase,'source_sha':src,'source_tree':tree,'state':'PAPER_SELECTION_NOT_DUE','source_observation_required':False,'at':None,'age_s':None}},'selector':{'status':'NOT_PUBLISHED'},'operational_reader':{'state':'NO_VERIFICADO'}}

def open_cut():
    r=baseline('OPEN'); r['selector']={'publisher':'PAPER_OPERATIONAL_SELECTOR','release_match':True,'digest_match':True,'authority_valid':True,'dataset_match':True,'entry_authority':False,'provider_requests':0,'real_orders_sent':0}; r['operational_reader']={'state':'PAPER_OPERATIONAL_SELECTION'};r['selector_worker']['canonical_receipt'].update(state='PAPER_OPERATIONAL_SELECTION',after_worker_start=True,dataset_identity_verified=True,source_observation_required=True,entry_authority=False,selection_authority='OBSERVATION_PRIORITY_ONLY',age_s=1.0,at='clock',real_orders_sent=0);return r

class TestOwnership(unittest.TestCase):
    def test_closed_current_worker_without_publication(self): self.assertEqual(ownership_verdict(baseline()),'VERIFIED_NOT_DUE')
    def test_preopen_current_worker_without_publication(self): self.assertEqual(ownership_verdict(baseline('PREOPEN')),'VERIFIED_NOT_DUE')
    def test_open_requires_current_cut(self): self.assertEqual(ownership_verdict(baseline('OPEN')),'NO_VERIFICADO')
    def test_open_exact_authority(self): self.assertEqual(ownership_verdict(open_cut()),'VERIFIED_CURRENT_OPEN')
    def test_unobserved_runtime(self): self.assertEqual(ownership_verdict({'status':'NO_VERIFICADO'}),'NO_VERIFICADO')
    def test_safety_guards_fail(self):
        for k,v in [('real_orders_sent',1),('provider_requests',False),('host_mutations',1),('query_only',False),('read_only',False),('python','3.11'),('shadow_network_isolated',False),('shadow_deferred_flag',False)]:
            with self.subTest(key=k): r=baseline();r[k]=v;self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
    def test_worker_cannot_be_stale(self):
        for k,v in [('pid_alive',False),('controller_fresh',False),('roles_match',False),('canonical_gate','PENDING')]:
            with self.subTest(key=k):r=baseline();r['selector_worker'][k]=v;self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
    def test_close_no_false_signal(self):
        for k,v in [('source_observation_required',True),('state','PAPER_OPERATIONAL_SELECTION'),('age_s',0),('at','today'),('current_worker_bound',False),('source_tree','wrong')]:
            with self.subTest(key=k):r=baseline();r['selector_worker']['canonical_receipt'][k]=v;self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
    def test_wrong_current_published_receipt_closed(self):
        r=baseline();r['selector']={'release_match':True,'digest_match':False};self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
    def test_old_historical_receipt_not_current(self):
        r=baseline();r['selector']={'release_match':False,'entry_authority':False};self.assertEqual(ownership_verdict(r),'VERIFIED_NOT_DUE');r['selector']['entry_authority']=True;self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
    def test_open_rejects_bad_digest_authority_and_clock(self):
        for k,v in [('digest_match',False),('authority_valid',False),('dataset_match',False),('release_match',False),('entry_authority',True),('provider_requests',1)]:
            with self.subTest(key=k):r=open_cut();r['selector'][k]=v;self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
        for k,v in [('age_s',121.0),('after_worker_start',False),('selection_authority','SHADOW'),('entry_authority',True),('source_observation_required',False)]:
            with self.subTest(key=k):r=open_cut();r['selector_worker']['canonical_receipt'][k]=v;self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
    def test_reader_cannot_claim_open_outside_market(self): r=baseline();r['operational_reader']['state']='PAPER_OPERATIONAL_SELECTION';self.assertEqual(ownership_verdict(r),'NO_VERIFICADO')
if __name__=='__main__':unittest.main()
