import itertools
import unittest
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from allocation import Budget, Limit, first_come, optimized, usage, _prepare, _validate, InvalidInput
from demo import fixture


class TestAllocation(unittest.TestCase):
    def setUp(self):
        self.cs,self.b = fixture()

    def solve(self, cs=None, b=None, **kw):
        return optimized(self.cs if cs is None else cs,self.b if b is None else b,time_limit_seconds=2.0,**kw)

    def mock_opt(self, values):
        return lambda **_: SimpleNamespace(status=0,success=True,x=values)

    def test_equal_constraints_different_allocations(self):
        old = first_come(self.cs,self.b); new = self.solve()
        self.assertEqual(old.score,D('115')); self.assertEqual(new.score,D('400'))
        self.assertEqual(set(k[1] for k in old.allocation),{'CEDEARS'})
        self.assertEqual(set(k[1] for k in new.allocation),{'ACCIONES','BONOS_CER'})
        self.assertEqual(usage(self.cs,self.b,new)['cash:ARS'],D('10670'))
        self.assertEqual(usage(self.cs,self.b,new)['new_slots'],2)

    def test_bruteforce_independent_optimum_for_fixture_and_elastic_slots(self):
        for slots,wanted in ((0,0),(1,220),(2,400),(3,460)):
            b=replace(self.b,slot_capacity=self.b.committed_slots+slots)
            cs=_prepare(self.cs,b)
            valid=[]
            for xs in itertools.product(*(range(c.max_lots+1) for c in cs)):
                try: valid.append(_validate(cs,b,xs))
                except InvalidInput: pass
            self.assertEqual(max(valid),D(wanted)); self.assertEqual(self.solve(b=b).score,max(valid))

    def test_missing_and_nonfinite_fail_closed(self):
        for bad in (replace(self.cs[0], fees=None),replace(self.cs[0],risk=D('NaN')),
                    replace(self.cs[0],key=('','CEDEARS','BYMA','ARS','24HS')),
                    replace(self.cs[0],key=('A','CEDEARS','BYMA','ARS','')),
                    replace(self.cs[0],max_lots=1.5)):
            self.assertEqual(self.solve(cs=[bad]).status,'REJECTED_INPUT')
            self.assertEqual(first_come([bad],self.b).status,'REJECTED_INPUT')
        for b in (replace(self.b,cash={'ARS':self.b.cash['ARS']}),replace(self.b,exposure={})):
            self.assertEqual(self.solve(b=b).status,'REJECTED_INPUT')

    def test_exact_key_distinguishes_settlement_but_duplicate_rejected(self):
        candidate=self.cs[0]
        self.assertEqual(self.solve(cs=[candidate,replace(candidate,sequence=2)]).status,'REJECTED_INPUT')
        second=replace(candidate,key=(*candidate.key[:4],'CI'), sequence=2)
        self.assertEqual(self.solve(cs=[candidate,second]).status,'OPTIMAL')

    def test_existing_breach_is_infeasible(self):
        self.assertEqual(self.solve(b=replace(self.b,risk=Limit(D(10),D(11)))).status,'INFEASIBLE')
        self.assertEqual(self.solve(b=replace(self.b,slot_capacity=0)).status,'INFEASIBLE')

    def test_mixed_currency_cash_not_netted_and_fees_margin_reserved(self):
        usd=self.cs[-1]
        # cash needed per USD lot: 30+1 fee+10 margin = 41; exactly one affordable
        self.assertEqual(self.solve(cs=[usd]).allocation,{usd.key:1})
        b=replace(self.b,cash={**self.b.cash,'USD':Limit(D('60.99'),D(20))})
        self.assertEqual(self.solve(cs=[usd],b=b).score,D(0))

    def test_exposure_and_risk_guards(self):
        eq=self.cs[2]
        cap=replace(self.b,exposure={**self.b.exposure,('ACCIONES','ARS'):Limit(D('2799.99'),D(0))})
        self.assertEqual(self.solve(cs=[eq],b=cap).allocation,{})
        risk=replace(self.b,risk=Limit(D('29.99'),D(10)))
        self.assertEqual(self.solve(cs=[eq],b=risk).allocation,{})

    def test_strict_integers_and_activation(self):
        c=self.cs[0]
        for values in ([0.999999999,1], [2,0], [3,1], [float('nan'),1], [1], [1,2]):
            result=self.solve(cs=[c],solver=self.mock_opt(values))
            self.assertEqual(result.status,'REJECTED_EXACT'); self.assertEqual(result.allocation,{})

    def test_exact_validation_rejects_tiny_overrun(self):
        c=self.cs[0]
        b=replace(self.b,cash={**self.b.cash,'ARS':Limit(D('6039.999999'),D(1000))})
        # 2 lots cost exactly 5040, exceeding remaining 5039.999999 by 0.000001.
        result=self.solve(cs=[c],b=b,solver=self.mock_opt([2,1]))
        self.assertEqual(result.status,'REJECTED_EXACT'); self.assertEqual(result.reason,'solution exceeds cash:ARS')
        self.assertEqual(self.solve(cs=[c],b=b).allocation,{c.key:1})

    def test_infeasible_or_timeout_does_not_consume_incumbent(self):
        for status,wanted in [(1,'TIMEOUT_OR_LIMIT'),(2,'INFEASIBLE'),(3,'SOLVER_ERROR'),(4,'SOLVER_ERROR')]:
            result=self.solve(cs=[self.cs[0]],solver=lambda **_:SimpleNamespace(status=status,success=False,x=[1,1]))
            self.assertEqual(result.status,wanted); self.assertEqual(result.allocation,{})

    def test_min_lots_and_no_nonpositive_score(self):
        c=replace(self.cs[0],min_lots=2)
        b=replace(self.b,cash={**self.b.cash,'ARS':Limit(D(4000),D(1000))})
        self.assertEqual(self.solve(cs=[c],b=b).allocation,{})
        self.assertEqual(self.solve(cs=[replace(c,net_score=D(0))]).allocation,{})
        self.assertEqual(first_come([replace(c,net_score=D(-1))],self.b).allocation,{})

    def test_unsafe_float_integer_encoding_rejected(self):
        c=replace(self.cs[0],risk=D('0.00000000000000000001'))
        self.assertEqual(self.solve(cs=[c]).status,'REJECTED_INPUT')

    def test_no_candidates_and_solver_error(self):
        self.assertEqual(self.solve(cs=[]).score,D(0))
        def broken(**kwargs): raise RuntimeError('solver failed')
        result=self.solve(solver=broken)
        self.assertEqual(result.status,'SOLVER_ERROR'); self.assertEqual(result.allocation,{})

if __name__=='__main__': unittest.main()
