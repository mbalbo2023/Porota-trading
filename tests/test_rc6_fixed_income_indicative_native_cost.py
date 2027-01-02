"""Synthetic, PAPER-only indicative risk/fee schedule alignment regression."""
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from test_rc6_fixed_income_indicative_risk import AT, EXIT, SHA, flow, setup

from rc6_fixed_income_scenario_model import evaluate_indicative
from rc6_performance.costs import paper_quote_cost_contract

CURRENT=datetime(2026,12,28,14,30,tzinfo=timezone.utc)
HORIZON=datetime(2026,12,30,14,30,tzinfo=timezone.utc)

def scenario(family,symbol,currency='ARS',at=CURRENT,exit_at=HORIZON,source='IOL_REST',settlement='A-24HS'):
    q,proof,limits=setup(family,symbol,currency=currency,quote_at=at)
    contract=replace(q.contract,settlement=settlement)
    q=replace(q,metadata_source=source,settlement=settlement,contract=contract)
    proof=replace(proof,contract=contract)
    mode='MATURITY_REDEMPTION' if family=='LETRAS' else 'MARKET_EXIT'
    f=flow('AMORTIZATION' if family=='LETRAS' else 'COUPON',amount='1' if family=='LETRAS' else '0.05',currency=currency,due=exit_at if family=='LETRAS' else exit_at-timedelta(days=1))
    result=evaluate_indicative(q,proof,[f],limits,quantity_vn=100,decision_at=at,planned_exit_at=exit_at,exit_mode=mode,book_reference='fixture:synthetic-native-book',book_sha256=SHA,book_source_kind=source)
    return q,result

class NativeCost(unittest.TestCase):
    def test_exact_native_cost_schedule(self):
        with patch.dict(os.environ,{'POROTA_RC6_MARKET_PROVIDER':'IOL_REST'}):
            for family,symbol in (('BONOS','GD30'),('OBLIGACIONES','YMCJO'),('LETRAS','S26F7')):
                with self.subTest(family=family):
                    q,r=scenario(family,symbol)
                    expected=paper_quote_cost_contract(q,CURRENT)
                    self.assertEqual(r.status,'INDICATIVE_RISK_SCENARIO')
                    self.assertEqual(r.fee_policy_sha256,expected.diagnostic().get('schedule_sha256',expected.diagnostic()['policy_sha256']))
                    self.assertEqual(r.entry_cash,Decimal('80.1')*Decimal('1.001')+expected.leg_cost(Decimal('80.1')*Decimal('1.001'),decision_at=CURRENT))
                    self.assertIs(r.entry_authority,False)
                    self.assertEqual(r.real_routes_used,())
    def test_native_unsupported_cost_variants_do_not_get_legacy_fallback(self):
        with patch.dict(os.environ,{'POROTA_RC6_MARKET_PROVIDER':'IOL_REST'}):
            for currency,settlement in (('USD_MEP','A-24HS'),('ARS','INMEDIATA')):
                with self.subTest(currency=currency,settlement=settlement):
                    q,r=scenario('BONOS','GD30',currency=currency,settlement=settlement)
                    expected=paper_quote_cost_contract(q,CURRENT)
                    self.assertEqual(r.status,'BLOCKED')
                    self.assertEqual(r.reason,'FI_MODEL_'+expected.binding_error(CURRENT))
                    self.assertEqual(r.fee_policy_sha256,expected.diagnostic().get('schedule_sha256',expected.diagnostic()['policy_sha256']))
                    self.assertIs(r.entry_authority,False)
                    self.assertEqual(r.real_routes_used,())
    def test_pre_cutover_synthetic_parity(self):
        with patch.dict(os.environ,{'POROTA_RC6_MARKET_PROVIDER':'IOL_REST'}):
            for src in ('IOL_REST','SYNTHETIC_TEST','PPI_PRIMARY'):
                with self.subTest(source=src):
                    q,r=scenario('BONOS','GD30',at=AT,exit_at=EXIT,source=src)
                    expected=paper_quote_cost_contract(q,AT)
                    self.assertEqual(r.status,'INDICATIVE_RISK_SCENARIO')
                    self.assertEqual(r.fee_policy_sha256,expected.diagnostic().get('schedule_sha256',expected.diagnostic()['policy_sha256']))
                    self.assertIs(r.entry_authority,False)
