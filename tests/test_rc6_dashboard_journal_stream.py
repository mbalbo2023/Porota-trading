"""Complete journal sample streaming; no row cap or partial attribution."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from rc6_trader_dashboard.projection import Store
from rc6_trader_dashboard.daily import journal_details
from rc6_performance.metrics import realized_drawdown
from rc6_paper_retrospective import FI_SETTLEMENT
from bs_instrument_contracts import utc_microseconds

NOW = datetime(2026,12,31,20,tzinfo=timezone.utc)
OPEN = datetime(2026,12,31,13,tzinfo=timezone.utc)
COND = "source=? AND status=?"
PARAMS = ("PRODUCTION_PAPER","CLOSED")
MISMATCH = "La lectura de los cierres individuales no concuerda con la muestra agrupada."


def stamp(at):
    return at.isoformat(timespec="microseconds")


def db_schema(connection):
    connection.executescript("""
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,currency TEXT,
            asset_class TEXT,strategy_version TEXT,net_pnl TEXT,opened_at TEXT,closed_at TEXT,
            close_reason TEXT,source TEXT);
        CREATE TABLE paper_exit_intents(paper_id TEXT PRIMARY KEY, state TEXT,cause TEXT,due_at TEXT,
            blocked_reason TEXT,supervised_at TEXT,attempts INTEGER);
        CREATE TABLE paper_exit_assessments(paper_id TEXT,phase TEXT CHECK(phase IN ('ORIGINAL','LATEST')),evaluated_at TEXT,
            clock_us INTEGER,evidence_json TEXT, PRIMARY KEY(paper_id,phase));
    """)


def add(c,key,currency="ARS",family="ACCIONES",strategy="S",amount="1",opened=None,closed=None,reason="STOP_PAPER"):
    c.execute("INSERT INTO paper_positions VALUES(?, 'CLOSED', ?, ?, ?, ?, ?, ?, ?, 'PRODUCTION_PAPER')",
              (key,currency,family,strategy,str(amount),stamp(OPEN) if opened is None else opened,
               stamp(OPEN+timedelta(seconds=1)) if closed is None else closed,reason))


def cohort(n,currency="ARS",family="ACCIONES",strategy="S",invalid=0):
    return {"currency":currency,"family":family,"strategy":strategy,"sample_size":n,
            "invalid_amounts":invalid,"drawdown":"NO_VERIFICADO"}


class TrackingStore(Store):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.closed_materialized=0
        self.closed_streamed=0
        self.max_receipt_batch=0

    def query(self,sql,params=()):
        rows=super().query(sql,params)
        if sql.startswith("WITH visible"):
            self.closed_materialized += len(rows)
        return rows

    def iter_query(self,sql,params=()):
        for row in super().iter_query(sql,params):
            if sql.startswith("WITH visible"):
                self.closed_streamed+=1
            yield row

    def by_keys(self,table,column,keys):
        self.max_receipt_batch=max(self.max_receipt_batch,len(keys))
        return super().by_keys(table,column,keys)


class Journal(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/"journal.db"
        with sqlite3.connect(self.db) as c:
            db_schema(c)

    def test_full_sample_not_materialized_or_capped(self):
        size=10001
        with sqlite3.connect(self.db) as c:
            c.executemany("""INSERT INTO paper_positions VALUES(?, 'CLOSED', 'ARS','ACCIONES','S','-1',?,?, 'STOP_PAPER','PRODUCTION_PAPER')""",
                ((str(i),stamp(OPEN),stamp(OPEN+timedelta(seconds=1,microseconds=i))) for i in range(size)))
        groups=[cohort(size)]
        with TrackingStore(self.db,now=NOW) as s:
            journal_details(s,groups,COND,PARAMS)
            self.assertEqual(groups[0]["drawdown"],str(-size))
            self.assertEqual(groups[0]["exit_reasons"],f"STOP_PAPER ({size}/{size})")
            self.assertEqual(groups[0]["clock_coverage"],f"{size}/{size} cierres con apertura y cierre ordenados")
            self.assertEqual(s.closed_materialized,0)
            self.assertEqual(s.closed_streamed,size)
            self.assertFalse(s.errors)

    def test_precision_order_by_id_and_unknown_currency(self):
        with sqlite3.connect(self.db) as c:
            # Tie in canonical clocks (different offsets), then near microseconds.
            a=OPEN+timedelta(seconds=3,microseconds=1)
            b=a.astimezone(timezone(timedelta(hours=-3)))
            add(c,"z",amount="-6",closed=stamp(a))
            add(c,"a",amount="5",closed=stamp(b))
            add(c,"late",amount="2",closed=stamp(a+timedelta(microseconds=1)),reason="")
            add(c,"usd",currency="USD",amount="-2.25",closed=stamp(a))
            add(c,"unknown",currency="UNKNOWN",amount="-99")
        groups=[cohort(3),cohort(1,"USD"),cohort(1,"UNKNOWN")]
        with Store(self.db,now=NOW) as s:
            journal_details(s,groups,COND,PARAMS)
        a,usd,unknown=groups
        self.assertEqual(a["drawdown"],"-6")
        self.assertEqual(a["holding_time"],sum([3.000001,3.000001,3.000002])/3)
        self.assertEqual(a["reason_coverage"],"2/3 cierres con causa registrada")
        self.assertEqual(usd["drawdown"],"-2.25")
        self.assertEqual(unknown["drawdown"],"NO_VERIFICADO")
        self.assertIn("requiere moneda",unknown["drawdown_reason"])

    def test_fi_receipts_full_batches_missing_or_noncausal_retained_as_sample(self):
        size=205
        opened=stamp(OPEN)
        due=stamp(OPEN+timedelta(seconds=30))
        closed=stamp(OPEN+timedelta(seconds=60))
        with sqlite3.connect(self.db) as c:
            for i in range(size):
                key=f"fi{i:03}"
                add(c,key,family="BONOS",amount="-1",opened=opened,closed=closed,reason=FI_SETTLEMENT)
                if i==size-1:
                    continue
                cause="EOD_PAPER" if i%2 else "MAX_HOLD_PAPER"
                body='{"eod_due":true}' if i%2 else '{"hold_cause":"MAX_HOLD_PAPER"}'
                c.execute("INSERT INTO paper_exit_intents VALUES(?, 'EXITED', ?, ?, NULL, ?,1)",(key,cause,due,due))
                c.execute("INSERT INTO paper_exit_assessments VALUES(?, 'ORIGINAL', ?, ?, ?)",
                          (key,due,utc_microseconds(due),body))
                # A later row is never the initiating round.
                c.execute("INSERT INTO paper_exit_assessments VALUES(?, 'LATEST', ?, ?, '{}')",
                          (key,closed,utc_microseconds(closed)))
        groups=[cohort(size,family="BONOS")]
        with TrackingStore(self.db,now=NOW) as s:
            journal_details(s,groups,COND,PARAMS)
            self.assertLessEqual(s.max_receipt_batch,100)
            self.assertFalse(s.errors)
        row=groups[0]
        self.assertEqual(row["drawdown"],str(-size))
        self.assertEqual(row["exit_reasons"],f"EOD_PAPER (102/{size}) · MAX_HOLD_PAPER (102/{size})")
        self.assertEqual(row["reason_coverage"],f"204/{size} cierres con causa registrada")
        self.assertEqual(row["holding_time"],60)

    def test_invalid_clocks_pnl_and_mismatched_sample_do_not_fabricate(self):
        with sqlite3.connect(self.db) as c:
            add(c,"a",amount="-1",opened="no-clock")
            add(c,"b",amount="BAD",closed="no-clock")
            add(c,"c",currency="USD",amount="2")
        groups=[cohort(2,invalid=1),cohort(2,"USD")]
        with Store(self.db,now=NOW) as s:
            journal_details(s,groups,COND,PARAMS)
        a,usd=groups
        self.assertIsNone(a["holding_time"])
        self.assertEqual(a["clock_coverage"],"0/2 cierres con apertura y cierre ordenados")
        self.assertEqual(a["drawdown"],"NO_VERIFICADO")
        self.assertEqual(usd["holding_time_reason"],MISMATCH)
        self.assertEqual(usd["drawdown_reason"],MISMATCH)
        self.assertNotIn("exit_reasons",usd)

    def test_receipt_read_failure_invalidates_every_group(self):
        class FailedReceipt(Store):
            def by_keys(self,*args,**kwargs):
                self.query("SELECT no_such_column FROM paper_positions")
                return []
        with sqlite3.connect(self.db) as c:
            add(c,"a")
            add(c,"fi",family="BONOS",reason=FI_SETTLEMENT)
        groups=[cohort(1),cohort(1,family="BONOS")]
        with FailedReceipt(self.db,now=NOW) as s:
            journal_details(s,groups,COND,PARAMS)
            self.assertTrue(s.errors)
        for row in groups:
            self.assertEqual(row["holding_time_reason"],MISMATCH)
            self.assertNotIn("exit_reasons",row)

    def test_stream_sql_error_after_first_batch_and_query_only(self):
        # The real SQLite cursor, not a mocked result. A fault after 100
        # successful rows must be represented in Store.errors and no writes.
        with sqlite3.connect(self.db) as c:
            c.executemany("INSERT INTO paper_positions VALUES(?, 'CLOSED','ARS','ACCIONES','S','1',NULL,NULL,NULL,'PRODUCTION_PAPER')",
                          ((str(i),) for i in range(300)))
        with Store(self.db,now=NOW) as s:
            seen=0
            def value(x):
                nonlocal seen
                seen+=1
                if seen>150:
                    raise ValueError("fixture cursor fault")
                return x
            s.connection.create_function("fixture_read",1,value)
            query_count=s.query_count
            result=list(s.iter_query("SELECT fixture_read(paper_id) id FROM paper_positions"))
            self.assertGreater(len(result),0)
            self.assertLess(len(result),300)
            self.assertEqual(s.errors,["QUERY_UNAVAILABLE"])
            self.assertEqual(s.query_count,query_count+1)
            self.assertEqual(s.connection.execute("PRAGMA query_only").fetchone()[0],1)
            self.assertTrue(s.connection.in_transaction)

    def test_drawdown_public_function_exact_value_and_generator(self):
        self.assertEqual(str(realized_drawdown(iter(("5.2","-8.3","2.0","-0.5")))),"-8.3")
        self.assertEqual(str(realized_drawdown(iter(()))),"0")


if __name__=="__main__":
    unittest.main()
