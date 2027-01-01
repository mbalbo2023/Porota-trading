"""Actual local parity projection and SQLite evidence fixtures (no provider)."""
from copy import deepcopy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rc6_broker_parity_evidence as parity
import cp_contract_evidence_v2_hf6 as evidence

AT = "2026-10-05T16:30:00+00:00"


def primary(ticker, *, family="BONOS", currency="ARS", settlement="A-24HS", **changes):
    return {"ticker": ticker, "instrument_type": family, "market": "BYMA",
            "currency": currency, "settlement": settlement, "settlement_source": "PPI_FIELD",
            "raw": {"_discovery_source": "PPI_PRIMARY"}, **changes}


def bond_record(ticker):
    return {"ticker": ticker, "instrument_type": "BONOS", "market": "BYMA",
            "currency": "ARS", "settlement": "A-24HS",
            "financial_contract_v17": {"cash_multiplier": "0.01", "minimum_quantity": "1",
            "quantity_step": "1", "fixed_income_evidence": {"quote_basis_nominal": "100",
                                                            "maturity_date": "2030-07-09"}}}


def repo(ticker, currency, term, side="COLOCADORA", **changes):
    return primary(ticker, family="CAUCIONES", currency=currency, settlement="INMEDIATA",
                   term_days=term, side=side, **changes)


def rate(term, side="COLOCADORA", **changes):
    return {"term_days": term, "side": side, "annual_rate_fraction": "0.29",
            "minimum_principal": "1000", "maturity": "2026-10-12", **changes}


def payload(ars=(), usd=(), records=(), **changes):
    return {"schema": "rc6-iol-family-reference-v1", "refreshed_at": AT,
            "cache_state": "SYNTHETIC_CAPTURE", "records": list(records),
            "cauciones": {"ARS": list(ars), "USD": list(usd)}, **changes}


def make_fixture(catalog_count=400, repeats=30):
    repos = [repo("ARS7", "ARS", 7), repo("USD7", "USD", "7"),
             repo("ARS7TAKER", "ARS", 7, "TOMADORA"),
             repo("ARS14_A", "ARS", 14), repo("ARS14_B", "ARS", 14),
             primary("ARS30", family="CAUCIONES", settlement="INMEDIATA",
                     raw={"_discovery_source": "PPI_PRIMARY", "plazo_dias": "30",
                          "caucion_type": "colocadora"}),
             repo("ARS21_CONFLICT", "ARS", 21), repo("ARS21_CONFLICT", "ARS", 22)]
    repos.append(deepcopy(repos[0]))  # exact duplicate, not a distinct primary identity
    catalog = [primary(f"SYN{i:06d}") for i in range(catalog_count)] + repos
    ar = [rate(7), rate("07"), rate(7, "TOMADORA"), rate(14), rate(30),
          rate(21), rate(7, reference_only=True, transport="IOL_REST")]
    us = [rate("7"), rate(14)]
    return catalog, payload(ars=ar * repeats, usd=us * repeats)


class LocalStore:
    def __init__(self, db):
        self.db = str(db)
    def connect(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        return c


def visits_for(module, catalog, data):
    visits = {"iterations": 0, "rows": 0, "unique": 0}
    original_index = module._ppi_index
    class CountedItems(dict):
        def items(self):
            visits["iterations"] += 1
            for item in super().items():
                visits["rows"] += 1
                yield item
    def index(rows):
        value = CountedItems(original_index(rows))
        visits["unique"] = len(value)
        return value
    with patch.object(module, "_ppi_index", index):
        result = module.iol_structured_records(data, catalog)
    return result, visits


class BrokerParityIndexedLookupTests(unittest.TestCase):
    def test_two_currencies_scan_primary_index_at_most_once_each(self):
        catalog, data = make_fixture()
        report, visits = visits_for(parity, catalog, data)
        expected_per_repeat = {"accepted": 4, "blocked": 5}
        for key, n in expected_per_repeat.items():
            self.assertEqual(len(report[key]), n * 30)
        self.assertEqual({row["ticker"] for row in report["accepted"]},
                         {"ARS7", "USD7", "ARS7TAKER", "ARS30"})
        self.assertEqual({row["blocker"] for row in report["blocked"]},
                         {"BLOCKED_IDENTITY", "IOL_REST_REPO_BOOK_CLOCK_UNVERIFIED"})
        self.assertEqual(visits["iterations"], 2)
        self.assertEqual(visits["rows"], visits["unique"] * 2)

    def test_ambiguity_is_per_exact_currency_term_side_and_not_cached_across_calls(self):
        catalog = [repo("A", "ARS", 7), repo("U", "USD", 7),
                   repo("T", "ARS", 7, "TOMADORA")]
        data = payload(ars=[rate(7), rate("07"), rate(7, "TOMADORA")], usd=[rate(7)])
        first = parity.iol_structured_records(data, catalog)
        self.assertEqual([x["ticker"] for x in first["accepted"]], ["A", "T", "U"])
        self.assertEqual(first["blocked"][0]["blocker"], "BLOCKED_IDENTITY")
        second = parity.iol_structured_records(data, catalog + [repo("Z", "ARS", 7)])
        self.assertEqual([x["ticker"] for x in second["accepted"]], ["T", "U"])
        self.assertEqual(len(second["blocked"]), 2)
        self.assertEqual({x["blocker"] for x in second["blocked"]}, {"BLOCKED_IDENTITY"})

    def test_rest_cache_never_emits_tradeable_repo_evidence(self):
        catalog = [repo("A", "ARS", 7)]
        result = parity.iol_structured_records(payload(ars=[rate(7, transport="IOL_REST")],
                                                        source="IOL_REST"), catalog)
        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["blocked"][0]["identity"]["ticker"], "A")
        self.assertEqual(result["blocked"][0]["blocker"], "IOL_REST_REPO_BOOK_CLOCK_UNVERIFIED")


class BrokerParityMalformedMetadataTests(unittest.TestCase):
    def test_json_non_object_catalog_metadata_does_not_abort_healthy_sqlite_evidence(self):
        for wire in ("null", "[]", '"PPI_PRIMARY"', "5", "true"):
            with self.subTest(metadata_json=wire), tempfile.TemporaryDirectory() as directory:
                store = LocalStore(Path(directory) / "local.db")
                bad = primary("BAD", raw=None, metadata_json=wire, settlement_source="UNVERIFIED")
                good = primary("GOOD")
                report = parity.ingest_iol_structured_cache(
                    store, payload(records=[bond_record("BAD"), bond_record("GOOD")]), [bad, good])
                self.assertEqual(len(report["written"]), 1)
                self.assertEqual(report["real_routes_used"], [])
                self.assertEqual(report["blocked"][0]["blocker"], "BLOCKED_IDENTITY")
                self.assertEqual(report["blocked"][0]["identity"]["ticker"], "BAD")
                rows = evidence.current_records(store, family="BONOS", ticker="GOOD",
                                                currency="ARS", settlement="A-24HS")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["evidence"]["freshness_basis"], "CAPTURE_TIMESTAMP_STATIC_ONLY")
                self.assertIsNone(rows[0]["evidence"]["provider_timestamp"])
                self.assertEqual(evidence.current_records(store, family="BONOS", ticker="BAD",
                                                         currency="ARS", settlement="A-24HS"), [])

    def test_independent_settlement_provenance_remains_identical_to_invalid_json_fallback(self):
        data = payload(records=[bond_record("GOOD")])
        baseline = parity.iol_structured_records(data, [primary("GOOD", raw=None, metadata_json="invalid")])
        self.assertEqual(len(baseline["accepted"]), 1)
        for wire in ("null", "[]", '"PPI_PRIMARY"', "5", "true"):
            with self.subTest(metadata_json=wire):
                actual = parity.iol_structured_records(data, [primary("GOOD", raw=None, metadata_json=wire)])
                self.assertEqual(actual, baseline)


if __name__ == "__main__":
    unittest.main(verbosity=2)
