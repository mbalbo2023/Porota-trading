"""Exercise exact FCI obligations across midnight, with a local daily-bar source."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from be_paper_engine import PaperStore
from rc6_fund_nav_history import market_capture
from rc6_fund_paper_runtime import NATIVE_SCHEMA, _native_obligation_mark
from rc6_iol_family_reference import collect, fund_daily_read_due
from rc6_paper_family_lifecycle import init_schema


class FundSuccessorTest(unittest.TestCase):
    def test_empty_exact_read_cannot_be_replaced_by_one_range_read_after_midnight(self):
        self.check_successor(locked=False)

    def test_unreadable_ledger_preserves_the_exact_lane_across_midnight(self):
        self.check_successor(locked=True)

    def check_successor(self, *, locked):
        symbol = "ADBARFA"
        opening = datetime.fromisoformat("2026-12-14T10:01:31-03:00")
        day = opening.date()
        native = opening.replace(hour=17, minute=48, second=52)
        first = opening.replace(hour=23, minute=45, second=0)
        asset = dict(symbol=symbol, market="BCBA", type="FCI", currency="ARS", description="Fund")
        calls = []

        class DailySource:
            source = "IOL_REST"

            def call(self, name, arguments):
                if name == "get_fci_asset_info":
                    return asset
                if name != "get_fci_daily_closes":
                    return []
                exact = arguments.get("valuation_date")
                calls.append(exact)
                rows = [] if self.now == first else [
                    dict(date=day.isoformat(), time=int(native.timestamp()), close="6.438681")]
                raw = dict(symbol=symbol, market="BCBA", bars=rows, total_bars=len(rows))
                return market_capture(asset, raw, day if exact else day - timedelta(days=9),
                                      day, received_at=self.now)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "paper.db"
            store = PaperStore(str(path))
            init_schema(store)
            entry = dict(asset, schema=NATIVE_SCHEMA)
            with store.connect() as db:
                db.execute("""INSERT INTO paper_family_lifecycle
                    (lifecycle_id,family,instrument,currency,state,updated_at)
                    VALUES('fund','FCI',?,'ARS','SUBSCRIBE_REQUESTED',?)""", (symbol, opening.isoformat()))
                db.execute("""INSERT INTO paper_family_lifecycle_events
                    (event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
                    VALUES('entry','fund','FCI','SUBSCRIBE_REQUESTED','-100',?,?)""",
                    (opening.isoformat(), json.dumps({"fci_entry_v1": entry})))
            cache = Path(directory) / "iol_family_reference_latest.json"
            cache.write_text(json.dumps({"fci": [{"asset": symbol, "currency": "ARS"}]}))
            client = DailySource()
            args = dict(root=directory, db_path=str(path))
            client.now = first
            empty = collect(client, now=first, funds_only=True, pending_only=True, **args)
            self.assertEqual(empty["fci_nav_reads"][symbol]["state"], "NO_BARS_RETURNED")
            client.now = first + timedelta(minutes=20)
            self.assertFalse(fund_daily_read_due(now=client.now, **args)["due"])
            if locked:
                # A failed ledger read must not expose the cooling-down symbol
                # to discovery, even when the next SQLite call succeeds.
                connect = sqlite3.connect
                def busy_then_recover():
                    pending = True
                    def read(*a, **kw):
                        nonlocal pending
                        if pending:
                            pending = False
                            raise sqlite3.OperationalError("database is locked")
                        return connect(*a, **kw)
                    return patch("rc6_iol_family_reference.sqlite3.connect", side_effect=read)
                for pending in (False, True):
                    with busy_then_recover():
                        plan = fund_daily_read_due(now=client.now, pending_only=pending, **args)
                    self.assertEqual((plan["due"], plan["status"], plan["reason"]),
                                     (False, "BLOCKED", "FCI_OBLIGATION_LEDGER_UNAVAILABLE"))
                for funds_only, pending in ((True, True), (True, False), (False, False)):
                    before = cache.read_bytes()
                    with busy_then_recover():
                        blocked = collect(client, now=client.now, funds_only=funds_only,
                                          pending_only=pending, **args)
                    outcome = blocked["fci_collection"]
                    self.assertEqual((outcome["state"], outcome["reason"]),
                                     ("DEFERRED", "FCI_OBLIGATION_LEDGER_UNAVAILABLE"))
                    if funds_only:
                        self.assertEqual(cache.read_bytes(), before)
                    else:
                        self.assertEqual(blocked["fci_nav_reads"], empty["fci_nav_reads"])
                        self.assertEqual(blocked["fci_nav_histories"], empty["fci_nav_histories"])
                    self.assertEqual(calls, [day.isoformat()])
            for funds_only in (False, True):
                ref = collect(client, now=client.now, funds_only=funds_only, **args)
                self.assertNotIn(day.isoformat(), ref["fci_nav_histories"][symbol]["marks"])
            self.assertEqual(calls, [day.isoformat()])
            client.now = first + timedelta(hours=1)
            once = collect(client, now=client.now, funds_only=True, pending_only=True, **args)
            self.assertEqual(once["fci_nav_reads"][symbol]["reason"], "FCI_DAILY_NAV_PROVENANCE_INVALID")
            client.now += timedelta(hours=1)
            twice = collect(client, now=client.now, funds_only=True, pending_only=True, **args)
            mark = _native_obligation_mark(twice, entry, day, client.now, "WAIT")
            self.assertEqual(calls, [day.isoformat()] * 3)
            self.assertEqual(mark["known_at"], client.now.isoformat())
            self.assertEqual(mark["nav_confirmation"]["match"], "DAILY_BAR")
