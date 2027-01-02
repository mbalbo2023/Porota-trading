"""Complement ingestion must not invent identity or select an ambiguous primary."""
import unittest
from copy import deepcopy
from rc6_broker_parity_evidence import iol_structured_records


class BrokerParityExplicitIdentityTest(unittest.TestCase):
    def primary(self, **changes):
        return {'ticker':'GD30','instrument_type':'BONOS','market':'BYMA','currency':'ARS',
                'settlement':'A-24HS','settlement_source':'PPI_FIELD',
                'metadata_json':'{"_discovery_source":"PPI_PRIMARY"}',**changes}

    def cache(self, **changes):
        return {'schema':'rc6-iol-family-reference-v1','refreshed_at':'2026-12-30T15:00:00+00:00',
                'records':[{'ticker':'GD30','instrument_type':'BONOS','market':'BYMA','currency':'ARS',
                            'settlement':'A-24HS','financial_contract_v17':{'currency':'ARS',
                            'cash_multiplier':'0.01','quantity_step':'1','minimum_quantity':'1',
                            'fixed_income_evidence':{'quote_basis_nominal':'100','maturity_date':'2030-07-09'}},
                            **changes}]}

    def assertBlocked(self, payload, catalog):
        result = iol_structured_records(payload,catalog)
        self.assertEqual(result['accepted'],[])
        self.assertEqual(result['blocked'][0]['blocker'],'BLOCKED_IDENTITY')

    def test_missing_ppi_settlement_cannot_be_defaulted(self):
        primary = self.primary()
        del primary['settlement']
        self.assertBlocked(self.cache(),[primary])

    def test_missing_iol_settlement_cannot_be_defaulted(self):
        payload = self.cache()
        del payload['records'][0]['settlement']
        self.assertBlocked(payload,[self.primary()])

    def test_conflicting_canonical_ppi_rows_are_ambiguous_in_both_orders(self):
        first = self.primary(raw={'_discovery_source':'PPI_PRIMARY','isin':'AR0000000001'})
        second = self.primary(market='BCBA',raw={'_discovery_source':'PPI_PRIMARY','isin':'AR0000000002'})
        for catalog in ([first,second],[second,first],[first,second,first]):
            with self.subTest(catalog=catalog): self.assertBlocked(self.cache(),catalog)

    def test_identical_primary_duplicates_are_not_conflicting_identity(self):
        primary = self.primary()
        result = iol_structured_records(self.cache(),[primary,deepcopy(primary)])
        self.assertEqual(len(result['accepted']),1)

    def test_known_explicit_venue_and_settlement_aliases_still_normalize(self):
        result = iol_structured_records(self.cache(market='BCBA',settlement='T1'),[self.primary()])
        self.assertEqual(len(result['accepted']),1)
        self.assertEqual(result['accepted'][0]['settlement'],'A-24HS')

    def test_other_currency_does_not_make_valid_primary_ambiguous(self):
        result = iol_structured_records(self.cache(),[self.primary(),self.primary(currency='USD')])
        self.assertEqual(len(result['accepted']),1)
        self.assertEqual(result['accepted'][0]['currency'],'ARS')
