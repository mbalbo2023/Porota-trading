"""Regression: an exact FCI obligation cannot use a contradicted cache or lose its date."""
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rc6_fund_nav_history import SAME_DAY_NAV_CONFLICT, market_capture, observed_history
from rc6_fund_paper_runtime import _native_mark, NATIVE_SCHEMA
from rc6_iol_daily_bar import normalization_diagnostic
from rc6_iol_family_reference import _fund_valuation_obligation

DAY = date(2026, 12, 17)
SYMBOL = "FCITEST"
AT = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
ASSET = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS", "type": "FCI", "description": "Test Fund"}
REF_ASSET = {"asset": SYMBOL, "market": "BCBA", "currency": "ARS",
             "transport": "IOL_REST", "description": ASSET["description"],
             "observed_at": (AT - timedelta(hours=5)).isoformat()}
ENTRY = {"symbol": SYMBOL, "market":"BCBA", "currency":"ARS", "description": ASSET["description"],
         "schema": NATIVE_SCHEMA}


def response(values, day=DAY):
    rows = []
    for n, value in enumerate(values):
        stamp = datetime(day.year, day.month, day.day, 21, n, tzinfo=timezone.utc)
        rows.append({"time": int(stamp.timestamp()), "date": day.isoformat(),
                     "interval": "daily", "is_final": True, "close": value})
    return {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS",
            "total_bars": len(rows), "bars": rows}


def sample():
    previous = market_capture(ASSET, response(["10.25"]), DAY, DAY,
                              received_at=AT - timedelta(hours=4))
    conflict_raw = response(["10.25", "10.35"])
    with unittest.TestCase().assertRaisesRegex(ValueError, SAME_DAY_NAV_CONFLICT):
        market_capture(ASSET, conflict_raw, DAY, DAY, received_at=AT - timedelta(hours=2))
    receipt = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS",
               "attempted_at": (AT - timedelta(hours=2)).isoformat(),
               "state": "READ_FAILED", "stage": "DAILY_BARS", "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED",
               "requested_valuation_date": DAY.isoformat(),
               "normalization_diagnostic": normalization_diagnostic(conflict_raw, SAME_DAY_NAV_CONFLICT)}
    return {"fci_asset_references": {SYMBOL: REF_ASSET},
            "fci_nav_histories": {SYMBOL: previous}, "fci_nav_reads": {SYMBOL: receipt}}


def ledger(path):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT, instrument TEXT, state TEXT, "
                   "family TEXT, currency TEXT, updated_at TEXT)")
        db.execute("CREATE TABLE paper_family_lifecycle_events(lifecycle_id TEXT, family TEXT, to_state TEXT, "
                   "occurred_at TEXT, detail_json TEXT)")
        opening = datetime(2026, 12, 17, 14, tzinfo=timezone.utc).isoformat()
        db.execute("INSERT INTO paper_family_lifecycle VALUES (?,?,?,?,?,?)",
                   ("id", SYMBOL, "SUBSCRIBE_REQUESTED", "FCI", "ARS", opening))
        db.execute("INSERT INTO paper_family_lifecycle_events VALUES (?,?,?,?,?)",
                   ("id", "FCI", "SUBSCRIBE_REQUESTED", opening, json.dumps({"fci_entry_v1": ENTRY})))


class TestExactConflictRetry(unittest.TestCase):
    def test_cached_nav_does_not_cancel_exact_obligation(self):
        with TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            ref = sample()
            ledger(tmp_path / "paper.db")
            assert DAY.isoformat() in observed_history(ref["fci_nav_histories"][SYMBOL], SYMBOL, "ARS", AT)
            with unittest.TestCase().assertRaisesRegex(ValueError, SAME_DAY_NAV_CONFLICT):
                _native_mark(ref, ENTRY, DAY, AT)
            reserved = set()
            assert _fund_valuation_obligation(tmp_path / "paper.db", ref, AT, pending_only=True,
                                             reserved=reserved) == (SYMBOL, DAY.isoformat())
            assert reserved == {SYMBOL}


    def test_cached_mark_without_related_conflict_is_not_polled(self):
        with TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            ref = sample()
            ledger(tmp_path / "paper.db")
            ref["fci_nav_reads"][SYMBOL]["requested_valuation_date"] = "2026-12-18"
            assert _fund_valuation_obligation(tmp_path / "paper.db", ref, AT, pending_only=True) is None
            assert _native_mark(ref, ENTRY, DAY, AT)["nav"] == "10.25"


    def test_existing_cooldown_still_applies_exact_date(self):
        with TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            ref = sample()
            ledger(tmp_path / "paper.db")
            receipt = ref["fci_nav_reads"][SYMBOL]
            receipt["attempted_at"] = (AT - timedelta(minutes=10)).isoformat()
            reserved, waiting = set(), []
            assert _fund_valuation_obligation(tmp_path / "paper.db", ref, AT, pending_only=True,
                                             reserved=reserved, waiting=waiting) is None
            assert reserved == {SYMBOL}
            assert waiting[0][1:] == (DAY.isoformat(), SYMBOL)

    def test_deferred_and_empty_read_keep_original_conflict_until_exact_positive(self):
        from rc6_fund_nav_history import exact_nav_conflict_receipt, merge_history, retain_exact_nav_conflict
        ref = sample()
        old = ref["fci_nav_reads"][SYMBOL]
        date_text = DAY.isoformat()
        attempt1 = AT - timedelta(minutes=40)
        deferred = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS",
                    "attempted_at": attempt1.isoformat(), "requested_valuation_date": date_text,
                    "state": "DEFERRED", "stage": "DAILY_BARS", "reason": "IOL_GATEWAY_RATE_HOLD",
                    "scope": "SHARED_SOURCE", "retry_policy": "NEXT_NORMAL_COLLECTOR_TICK"}
        history = ref["fci_nav_histories"][SYMBOL]
        retained = retain_exact_nav_conflict(old, deferred, history, SYMBOL, "ARS", date_text, AT)
        assert retained["state"] == "DEFERRED"
        assert exact_nav_conflict_receipt(retained, SYMBOL, "ARS", DAY, AT)["attempted_at"] == old["attempted_at"]
        ref["fci_nav_reads"][SYMBOL] = retained
        with self.assertRaisesRegex(ValueError, SAME_DAY_NAV_CONFLICT):
            _native_mark(ref, ENTRY, DAY, AT)
        # A second exact read with no bars is positive transport but not positive NAV evidence.
        empty = market_capture(ASSET, response([]), DAY, DAY, received_at=AT - timedelta(minutes=30))
        history = merge_history(history, empty)
        empty_read = {**deferred, "attempted_at": empty["last_read_at"], "state": "NO_BARS_RETURNED",
                      "response_sha256": empty["last_response_sha256"]}
        ref["fci_nav_histories"][SYMBOL] = history
        retained2 = retain_exact_nav_conflict(retained, empty_read, history, SYMBOL, "ARS", date_text, AT)
        ref["fci_nav_reads"][SYMBOL] = retained2
        assert retained2["pending_nav_conflict"] == retained["pending_nav_conflict"]
        with self.assertRaisesRegex(ValueError, SAME_DAY_NAV_CONFLICT):
            _native_mark(ref, ENTRY, DAY, AT)
        # New exact unique native close agreeing with the historical amount
        # recertifies the mark. It must not redatetime the original NAV.
        fresh = market_capture(ASSET, response(["10.25"]), DAY, DAY, received_at=AT - timedelta(minutes=20))
        combined = merge_history(history, fresh)
        fresh_read = {**empty_read, "attempted_at": fresh["last_read_at"], "state": "BARS_OBSERVED",
                      "response_sha256": fresh["last_response_sha256"]}
        fresh_read = retain_exact_nav_conflict(retained2, fresh_read, combined, SYMBOL, "ARS", date_text, AT)
        assert "pending_nav_conflict" not in fresh_read
        ref["fci_nav_histories"][SYMBOL] = combined
        ref["fci_nav_reads"][SYMBOL] = fresh_read
        mark = _native_mark(ref, ENTRY, DAY, AT)
        assert mark["nav"] == "10.25"
        assert mark["known_at"] == sample()["fci_nav_histories"][SYMBOL]["marks"][date_text]["known_at"]

    def test_provider_revision_not_promoted_over_known_different_value(self):
        from rc6_fund_nav_history import merge_history, retain_exact_nav_conflict
        ref = sample()
        day_text = DAY.isoformat()
        prior = ref["fci_nav_reads"][SYMBOL]
        fresh = market_capture(ASSET, response(["10.35"]), DAY, DAY, received_at=AT - timedelta(minutes=20))
        combined = merge_history(ref["fci_nav_histories"][SYMBOL], fresh)
        read = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS",
                "requested_valuation_date": day_text, "attempted_at": fresh["last_read_at"],
                "state": "BARS_OBSERVED", "stage": "DAILY_BARS",
                "response_sha256": fresh["last_response_sha256"]}
        ref["fci_nav_reads"][SYMBOL] = retain_exact_nav_conflict(prior, read, combined, SYMBOL, "ARS", day_text, AT)
        ref["fci_nav_histories"][SYMBOL] = combined
        assert day_text not in observed_history(combined, SYMBOL, "ARS", AT)
        with self.assertRaisesRegex(ValueError, SAME_DAY_NAV_CONFLICT):
            _native_mark(ref, ENTRY, DAY, AT)

    def test_retained_conflict_wrong_date_currency_or_future_is_ignored(self):
        from rc6_fund_nav_history import exact_nav_conflict_receipt, retain_exact_nav_conflict
        ref = sample()
        old = ref["fci_nav_reads"][SYMBOL]
        day = DAY.isoformat()
        retained = retain_exact_nav_conflict(old, {**old, "state": "DEFERRED",
                         "attempted_at": AT.isoformat()}, ref["fci_nav_histories"][SYMBOL],
                         SYMBOL, "ARS", day, AT)
        assert exact_nav_conflict_receipt(retained, SYMBOL, "ARS", DAY, AT)
        assert exact_nav_conflict_receipt(retained, SYMBOL, "USD", DAY, AT) is None
        assert exact_nav_conflict_receipt(retained, SYMBOL, "ARS", DAY + timedelta(days=1), AT) is None
        assert exact_nav_conflict_receipt(retained, SYMBOL, "ARS", DAY, AT - timedelta(seconds=1)) is None
        assert exact_nav_conflict_receipt(retained, "OTHER", "ARS", DAY, AT) is None

    def test_dashboard_observed_series_does_not_revive_retained_conflict(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from rc6_fund_nav_history import retain_exact_nav_conflict
        from rc6_investment_series import _funds, NAV_BASES

        ref = sample()
        old = ref["fci_nav_reads"][SYMBOL]
        day = DAY.isoformat()
        ref["fci_nav_reads"][SYMBOL] = retain_exact_nav_conflict(old,
            {**old, "state": "DEFERRED", "attempted_at": AT.isoformat()},
            ref["fci_nav_histories"][SYMBOL], SYMBOL, "ARS", day, AT)
        key = (SYMBOL, "FCI", "BCBA", "ARS", "RESCATE T+1", *NAV_BASES)
        p = SimpleNamespace(store=object(), now=AT)
        with patch("rc6_fund_paper_runtime._reference", return_value=(ref, None, None)), \
                patch("rc6_fund_nav_history.frozen_histories", return_value={}), \
                patch("rc6_fund_nav_history.frozen_native_assets", return_value={}), \
                patch("rc6_fund_nav_history.observed_iol_redemption_terms", return_value={"business_days": 1}):
            assert _funds(p, {"symbol": SYMBOL}) == {key: None}
            ref["fci_nav_reads"][SYMBOL].pop("pending_nav_conflict")
            assert _funds(p, {"symbol": SYMBOL})[key][0]["date"] == day
