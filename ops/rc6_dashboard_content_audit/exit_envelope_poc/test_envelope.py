import unittest
from dataclasses import replace
from envelope import *

NOW=100*US
P=Position('paper-1',('SYN01','BONOS','BYMA','ARS','A-24HS'),'r1')
Q=Position('hyp-2',('SYN02','ACCIONES','BYMA','ARS','A-24HS'),'r1')
A3=Position('hyp-3',('SYN03','FUTUROS','A3','ARS','INMEDIATA'),'r1')

def fixture():
    # Arbitrary illustrative owner RATE (not a claim about IOL), reserves and clocks.
    b=Budget(NOW-2*US,NOW+US,'sock1','gen1','cfg1',(P,),75,12,10,4,500_000,0,2,2,20*US,20*US,True,True,True,True,NOW-1,True)
    def proof(scope,kind):
        rounds=[]
        for start in (NOW-(59-5*i)*US for i in range(ROUNDS_PER_MINUTE)):
            books=tuple(Book(p,start+100_000,start+200_000,start+300_000,start+100_000+b.book_max_age_us,True) for p in scope)
            rounds.append(Round(start,start+3*US,3*US,scope,scope,b.owner,b.owner,b.generation,b.generation,b.config,0,True,True,True,True,True,books))
        return Series(kind,scope,tuple(rounds),True,b.expires)
    return b,proof((P,),'ACTUAL'),proof((P,Q),'HYPOTHETICAL_SERVICE_REHEARSAL')

class TestEnvelope(unittest.TestCase):
    def setUp(self): self.b,self.actual,self.rehearsal=fixture()
    def result(self,b=None,actual=None,candidate=Q,rehearsal='DEFAULT',**kw):
        return evaluate(self.b if b is None else b,self.actual if actual is None else actual,candidate,NOW,
                        rehearsal=self.rehearsal if rehearsal=='DEFAULT' else rehearsal,**kw)
    def modify(self,s,**fields): return replace(s,rounds=(*s.rounds[:-1],replace(s.rounds[-1],**fields)))
    def test_complete_exact_series_only(self):
        r=self.result(); self.assertEqual((r.status,r.wire_cap,r.exact_series_cap,r.max_supervisable),('RECOMMENDATION_ONLY',2,2,2)); self.assertTrue(r.recommendation); self.assertFalse(r.entry_authority)
    def test_wire_rate_and_reserves_dynamic_not_fixed(self):
        for b in (replace(self.b,calls_per_min=40),replace(self.b,used_last_minute=68),replace(self.b,worst_position_calls=3),replace(self.b,min_interval_us=2*US)):
            self.assertIn(self.result(b=b).status,('WIRE_CAP_REACHED','EXISTING_CAPACITY_BREACH'))
            self.assertFalse(self.result(b=b).recommendation)
    def test_worst_case_cold_not_cache_assumption(self):
        self.assertEqual(self.result(b=replace(self.b,worst_position_calls=1)).status,'NO_VERIFICADO')
    def test_incomplete_prospective_no_extrapolation(self):
        for s in (None,replace(self.rehearsal,complete_window=False),replace(self.rehearsal,rounds=())):
            r=self.result(rehearsal=s); self.assertFalse(r.recommendation);self.assertEqual(r.max_supervisable,1)
    def test_all_books_complete_but_deadline_failed(self):
        r=self.result(rehearsal=self.modify(self.rehearsal,elapsed_us=CADENCE+1));self.assertEqual(r.reason,'DEADLINE');self.assertFalse(r.recommendation)
    def test_partial_failed_or_wrong_scope(self):
        for kwargs,reason in (({'failures':1},'FAILED_READS'),({'books':self.rehearsal.rounds[-1].books[:1]},'COVERAGE_MISMATCH'),({'scope_after':(P,)},'PORTFOLIO_CHANGED'),({'scope_after':(replace(P,version='changed'),Q)},'PORTFOLIO_CHANGED')):
            r=self.result(rehearsal=self.modify(self.rehearsal,**kwargs));self.assertEqual(r.reason,reason);self.assertFalse(r.recommendation)
    def test_owner_circuit_and_freshness(self):
        for kwargs in ({'generation_after':'different'},{'owner_after':'different'},{'circuit_closed_after':False}):
            self.assertFalse(self.result(rehearsal=self.modify(self.rehearsal,**kwargs)).recommendation)
        for b in (replace(self.b,circuit_closed=False),replace(self.b,expires=NOW-1),replace(self.b,evidence_complete=False)):
            self.assertFalse(self.result(b=b).recommendation)
    def test_book_stale_or_forged_expiry(self):
        rr=self.rehearsal.rounds[-1]
        bk=replace(rr.books[0],source_at=rr.start-30*US,expires=rr.start-10*US)
        r=self.result(rehearsal=self.modify(self.rehearsal,books=(bk,*rr.books[1:])));self.assertEqual(r.reason,'BOOK_EXPIRY_INVALID_OR_STALE')
        forged=replace(rr.books[0],expires=rr.books[0].expires+1)
        r=self.result(rehearsal=self.modify(self.rehearsal,books=(forged,*rr.books[1:])));self.assertEqual(r.reason,'BOOK_EXPIRY_INVALID_OR_STALE')
    def test_book_expired_after_complete_round_still_blocks_admission(self):
        rr=self.rehearsal.rounds[-1]
        bk=replace(rr.books[0],source_at=rr.start-16_500_000,expires=rr.start+3_500_000)
        result=self.result(rehearsal=self.modify(self.rehearsal,books=(bk,*rr.books[1:])))
        self.assertEqual(result.reason,'LATEST_ROUND_OR_BOOK_STALE');self.assertFalse(result.recommendation)
    def test_rate_collapse_does_not_certify_unmeasured_smaller_subset(self):
        r=self.result(b=replace(self.b,calls_per_min=10))
        self.assertEqual(r.status,'EXISTING_CAPACITY_BREACH');self.assertIsNone(r.max_supervisable)
    def test_actual_portfolio_change_blocks_even_if_hypothesis_passes(self):
        r=self.result(b=replace(self.b,portfolio=(replace(P,version='r2'),)));self.assertFalse(r.recommendation);self.assertEqual(r.reason,'SERIES_SCOPE_OR_KIND_MISMATCH')
    def test_a3_proof_does_not_bypass_global(self):
        a3=A3Proof((A3,),True,NOW+US,NOW-1,True,True)
        r=self.result(candidate=A3,a3_proof=a3);self.assertEqual(r.status,'A3_INDEPENDENT_RECOMMENDATION');self.assertFalse(r.entry_authority);self.assertEqual(r.max_supervisable,1)
        for actual in (self.modify(self.actual,failures=1),self.modify(self.actual,elapsed_us=CADENCE+1)):
            self.assertFalse(self.result(candidate=A3,a3_proof=a3,actual=actual).recommendation)
        for b in (replace(self.b,global_supervisor_ready=False),replace(self.b,all_open_exit_intents_ready=False),replace(self.b,global_supervisor_heartbeat=NOW-21*US)):
            self.assertFalse(self.result(candidate=A3,a3_proof=a3,b=b).recommendation)
        self.assertFalse(self.result(candidate=A3,a3_proof=replace(a3,expiry=NOW-1)).recommendation)
        self.assertFalse(self.result(candidate=A3,a3_proof=None).recommendation)
    def test_hypothetical_service_never_substitutes_actual_proof(self):
        r=self.result(actual=replace(self.actual,kind='HYPOTHETICAL_SERVICE_REHEARSAL'));self.assertFalse(r.recommendation)
    def test_missing_round_between_verified_rows(self):
        incomplete=self.rehearsal.rounds[:5]+self.rehearsal.rounds[6:]
        r=self.result(rehearsal=replace(self.rehearsal,rounds=incomplete));self.assertFalse(r.recommendation)
        stale=replace(self.rehearsal,rounds=self.rehearsal.rounds[:2],complete_window=True)
        r=self.result(rehearsal=stale); self.assertEqual(r.reason,'SERIES_INCOMPLETE_OR_STALE')

if __name__=='__main__':unittest.main()
