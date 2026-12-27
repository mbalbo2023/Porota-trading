"""Forward reserve and A3 fee admission preserve historical/held obligations."""
import json
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import patch

from be_paper_engine import PaperBroker
from rc6_a3_public_fee_diagnostic import diagnostic, native_forward
from rc6_iol_public_secondary_cost_model import KNOWN_AT
from rc6_performance.costs import paper_cost_contract

AT = datetime.fromisoformat(KNOWN_AT)
BEFORE = AT - timedelta(microseconds=1)
AFTER = AT + timedelta(days=2)
KEY = ("GD30","BONOS","BYMA","ARS","A-24HS")


def future_quote(at=AFTER):
    contract=SimpleNamespace(family="FUTUROS",market="A3",currency="ARS",
        symbol="DLR/DEC26",settlement="INMEDIATA",paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE",
        paper_margin_rate=D(1),price=lambda *a,**k:None)
    return SimpleNamespace(contract=contract,asset_class="FUTUROS",symbol=contract.symbol,
        settlement=contract.settlement,monetary_identity=lambda:("ARS","A3"),a3_book_evidence={},
        metadata_source="A3_VISOR_SEQUENCED",observed_at=at,bid=D(1500),ask=D(1501),
        last_kind="TRADE",last=D(1500),opening_block_reason=None)


class TestNativeFeeReserveFuture(unittest.TestCase):
    def test_future_components_partial_and_forward_admission_blocks_before_legacy_fee(self):
        q=future_quote()
        d=diagnostic()
        self.assertTrue(native_forward(q,AFTER))
        self.assertFalse(native_forward(future_quote(BEFORE),BEFORE))
        self.assertEqual(d["public_broker_commission_fraction"],"0.0015")
        self.assertIsNone(d["total_leg_rate"])
        self.assertIsNone(d["rights_fx"])
        self.assertFalse(d["entry_authority"])
        self.assertEqual(d["real_routes_used"],[])
        features={}
        b=SimpleNamespace(_future_market_source_error=lambda *a,**k:None,
                          _preopen_admission_error=lambda q:None,
                          _timed_admission=lambda q,**kw:(AFTER,None))
        with patch("rc6_paper_family_lifecycle._validate_future_contract"), \
                patch("au_fee_schedule.costo_por_tramo",side_effect=AssertionError("retired entry fee")):
            self.assertEqual(PaperBroker._open_future(b,q,D(".8"),features),
                             (False,"FUTURES_A3_RIGHTS_FX_COST_UNVERIFIED",None))
        self.assertFalse(features["economics"]["passed"])
        self.assertEqual(features["future_fee_observation"],d)

    def test_technical_signal_retains_buy_but_diagnostic_not_admission_authority(self):
        q=future_quote()
        b=SimpleNamespace(clock_fn=lambda:AFTER,
            _future_signal_components=lambda q:("BUY",D(".8"),"TECHNICAL",{}))
        with patch("rc6_performance.lineage.resolved_configuration",
                   return_value={"configuration_fingerprint":"base"}), \
                patch("rc6_performance.lineage.frozen_source",return_value={}), \
                patch("au_fee_schedule.costo_por_tramo",side_effect=AssertionError("retired signal fee")):
            action,score,reason,features=PaperBroker._decide_future(b,q)
        self.assertEqual((action,score,reason),("BUY",D(".8"),"TECHNICAL"))
        self.assertFalse(features["future_fee_observation"]["entry_authority"])
        self.assertIn("PARTIAL_NATIVE_FEE_STATUS",features["performance_lineage"]["configuration_scope"])

    def test_native_future_factual_receipt_names_only_verified_public_component(self):
        q = future_quote()
        q.contract.expires_at = AFTER + timedelta(days=10)
        q.contract.cash_multiplier = D(1000)
        b = SimpleNamespace(signal_min_samples=4, signal_window_minutes=20,
                            _signal_temporal_check=lambda *a: {})
        with patch("au_fee_schedule.costo_por_tramo", side_effect=AssertionError("retired signal fee")):
            receipt = PaperBroker._entry_signal_inputs(b, [], q, AFTER)
        self.assertEqual(receipt["cost_model_scope"], "PUBLIC_COMPONENT_ONLY_NO_ENTRY_AUTHORITY")
        self.assertIsNone(receipt["fee_rate"])
        self.assertFalse(receipt["fee_components"]["entry_authority"])
        self.assertIsNone(receipt["fee_components"]["total_leg_rate"])

    def test_held_future_fee_path_unchanged(self):
        contract=SimpleNamespace(notional=lambda price,quantity:price*quantity*D(1000))
        with patch("au_fee_schedule.costo_por_tramo",return_value=D(".002")):
            self.assertEqual(PaperBroker._future_cost(None,D(1500),D(2),contract),D(6000))

    def test_fi_risk_reserve_uses_original_buy_policy_for_partial_lot_and_cash_unit_price(self):
        old=paper_cost_contract(KEY[1],KEY[3],BEFORE,symbol=KEY[0],market=KEY[2],
                                settlement=KEY[4],market_data_channel="IOL_REST")
        current=paper_cost_contract(KEY[1],KEY[3],AT,symbol=KEY[0],market=KEY[2],
                                    settlement=KEY[4],market_data_channel="IOL_REST")
        contract=SimpleNamespace(key=KEY,cash_multiplier=D(".01"))
        meta={"financial_contract":{"cash_multiplier":".01"}}
        root={"symbol":KEY[0],"asset_class":KEY[1],"market":KEY[2],"currency":KEY[3],
              "settlement":KEY[4],"currency_source":"IOL_REST","quantity":"100",
              "paper_id":"PAPER-test","opened_at":BEFORE.isoformat(),"features_json":json.dumps(meta)}
        partial=dict(root,quantity="50",original_quantity="100")
        db=SimpleNamespace(execute=lambda sql,args:SimpleNamespace(fetchone=lambda:root))
        b=SimpleNamespace(store=object(),
            _position_versioned_cost_terms=lambda *a,**k:self.fail("unfrozen fee"),
            _cost=lambda *a,**k:self.fail("current raw rate"))
        with patch("bs_instrument_contracts.contract_from_metadata",return_value=contract), \
                patch("rc6_fixed_income_paper_market_sale._frozen_sale_cost",return_value=old) as resolve:
            actual=PaperBroker._position_exit_fee_reserve(b,partial,D(200),D(50),at=AFTER,connection=db)
            self.assertEqual(resolve.call_args.args[2],root)
            self.assertIs(resolve.call_args.args[3],contract)
        self.assertEqual(actual,D("61.00"))
        self.assertEqual(current.leg_cost(D(10000),decision_at=AFTER),D("51.00"))
        self.assertNotEqual(actual,current.leg_cost(D(10000),decision_at=AFTER))
