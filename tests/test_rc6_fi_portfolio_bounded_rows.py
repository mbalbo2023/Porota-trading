"""Bound invalid ledger materialization in the checked production FI reader."""
import sqlite3
import unittest
from datetime import datetime, timezone

from rc6_fixed_income_event_ledger import init_schema, _canonical
from rc6_fixed_income_event_reducer import EconomicEvent, PositionSeed
from rc6_fixed_income_portfolio_bridge import MAX_LOT_EVENTS, _validated_events


class Store:
    def __init__(self, db):
        self.db = db

    def connect(self):
        return self.db


class TestFiPortfolioBoundedRows(unittest.TestCase):
    OPEN = "2026-12-29T10:00:00+00:00"
    RECORDED = "2026-12-29T12:00:00+00:00"
    BOOKED = "2026-12-29T13:00:00+00:00"
    LATER = "2026-12-30T12:00:00+00:00"

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY)")
        init_schema(Store(self.db))
        self.delivered = {"events": 0, "cash": 0}

        def counted(cursor, values):
            columns = tuple(field[0] for field in cursor.description)
            if "event_json" in columns:
                self.delivered["events"] += 1
            if "event_row_id" in columns:
                self.delivered["cash"] += 1
            return sqlite3.Row(cursor, values)

        self.db.row_factory = counted
        self.seed = PositionSeed("PAPER-FI", "AL30", "BONOS", "BYMA", "CI", "ARS",
                                 "100", "VN", self.OPEN, "paper-fill:1", "a"*64)

    def read(self, at=BOOKED):
        return _validated_events(self.db, self.seed.paper_id, self.seed,
                                 datetime.fromisoformat(at))

    def event(self, index, *, fixing=False, at=None, booked=None):
        at = at or self.RECORDED
        booked = booked or self.BOOKED
        kind = "FIXING" if fixing else "COUPON"
        event = EconomicEvent(f"event-{index}", f"obligation-{index}", self.seed.paper_id,
                              kind, at, at,
                              "OFFICIAL_FIXING" if fixing else "SETTLEMENT_PROOF",
                              "source", "b"*64, at,
                              fixing_code=f"CODE-{index}" if fixing else None,
                              fixing_value="1" if fixing else None,
                              fixing_unit="ARS" if fixing else None,
                              payment_currency=None if fixing else "ARS",
                              cash_amount=None if fixing else "2",
                              nominal_base=None if fixing else "100")
        self.db.execute("""INSERT INTO paper_fi_economic_events
           (id,paper_id,event_id,obligation_id,kind,event_json,receipt_sha256,source_sha256,booked_at,entitlement_record_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
           (index,self.seed.paper_id,event.event_id,event.obligation_id,kind,
            _canonical(event.__dict__),"c"*64,"b"*64,booked,None if fixing else self.OPEN))
        if not fixing:
            self.db.execute("INSERT INTO paper_fi_cash_entries VALUES(?,?,?,?,?,?,?,?)",
                            (index,self.seed.paper_id,"ARS","2",kind,at,at,booked))
        return event

    def test_event_overflow_fetches_only_limit_plus_sentinel(self):
        excess = MAX_LOT_EVENTS + 257
        self.db.executemany("""INSERT INTO paper_fi_economic_events
           (id,paper_id,event_id,obligation_id,kind,event_json,receipt_sha256,source_sha256,booked_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
           ((i,self.seed.paper_id,f"e{i}",f"o{i}","FIXING","x"*4096,
             "b"*64,"c"*64,self.BOOKED) for i in range(1,excess+1)))
        with self.assertRaisesRegex(ValueError, "FI_PORTFOLIO_EVENT_BOUND_EXCEEDED"):
            self.read()
        self.assertEqual(self.delivered, {"events": MAX_LOT_EVENTS+1, "cash": 0})

    def test_orphan_cash_fetches_only_event_count_plus_sentinel(self):
        self.event(1)
        self.db.executemany("INSERT INTO paper_fi_cash_entries VALUES(?,?,?,?,?,?,?,?)",
            ((i,self.seed.paper_id,"ARS","2","COUPON",self.RECORDED,self.RECORDED,self.BOOKED)
             for i in range(2,1025)))
        with self.assertRaisesRegex(ValueError, "FI_PORTFOLIO_ORPHAN_CASH_ENTRY"):
            self.read()
        self.assertEqual(self.delivered, {"events": 1, "cash": 2})

    def test_valid_pit_complete_and_late_bookings_preserved(self):
        first = self.event(1)
        later = self.event(2, at=self.LATER, booked=self.LATER)
        visible, dates, snapshot = self.read()
        self.assertEqual(visible, [first])
        self.assertEqual(set(dates), {first.event_id, later.event_id})
        self.assertIsNone(snapshot)
        visible, dates, snapshot = self.read(self.LATER)
        self.assertEqual(visible, [first, later])
        self.assertEqual(tuple(snapshot.applied_event_ids), (first.event_id, later.event_id))
        self.assertEqual(dict(snapshot.cash_by_currency), {"ARS": 4})

    def test_exact_event_limit_is_not_truncated(self):
        for i in range(1,MAX_LOT_EVENTS+1):
            self.event(i, fixing=True)
        visible, dates, snapshot = self.read()
        self.assertEqual(len(visible), MAX_LOT_EVENTS)
        self.assertEqual(len(snapshot.applied_event_ids), MAX_LOT_EVENTS)
        self.assertEqual(dates, {})
        self.assertEqual(self.delivered, {"events": MAX_LOT_EVENTS, "cash": 0})


if __name__ == "__main__":
    unittest.main()
