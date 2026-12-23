"""CLOSED-only SHADOW exit-observation replay.

Source SQLite is query_only. An independent SHADOW database owns all computed
paths/comparisons/checkpoints. The receipt and algorithm are versioned so an
incomplete historical path cannot be passed off as a reconstructed one.
"""
from contextlib import closing
from decimal import Decimal, ROUND_HALF_EVEN
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from bs_instrument_contracts import InstrumentContract, aware_datetime, utc_microseconds
from rc6_spot_exit_facts import SCHEMA, MAX_BYTES, encode
from .learning_clock import downstream_learning_closed
from cg_paper_workspace import artifact_root

ALGORITHM="rc6.spot-exit-replay.v1"
MAX_BATCH=64
MAX_SECONDS=2
MAX_STATE_BYTES=512*1024
MAX_DB_BYTES=128*1024*1024


def _path(database):
    return artifact_root(database)/"shadow-spot-exit"/"replay.sqlite"


def _identity(database):
    stat=Path(database).stat()
    return f"{stat.st_dev}:{stat.st_ino}"


def _open_ro(path):
    conn=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=.1)
    conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _writer(database):
    path=_path(database)
    if path.parent.is_symlink() or path.is_symlink() or path.resolve()==Path(database).resolve():
        raise ValueError("SHADOW_EXIT_OUTPUT_ALIAS")
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.exists() and path.stat().st_nlink!=1:
        raise ValueError("SHADOW_EXIT_OUTPUT_ALIAS")
    # Existing SHADOW owns this output; no shared PAPER write handle.
    conn=sqlite3.connect(path,timeout=.1)
    conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA journal_mode=DELETE")
    page_size=conn.execute("PRAGMA page_size").fetchone()[0]
    conn.execute(f"PRAGMA max_page_count={MAX_DB_BYTES//page_size}")
    conn.executescript("""CREATE TABLE IF NOT EXISTS meta(id INTEGER PRIMARY KEY CHECK(id=1),
        identity TEXT NOT NULL, algorithm TEXT NOT NULL, cursor INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS positions(paper_id TEXT PRIMARY KEY,last_id INTEGER NOT NULL,
          last_sha TEXT NOT NULL,state_json TEXT NOT NULL);""")
    from .debt_capacity_replay import OUTPUT_SCHEMA
    conn.executescript(OUTPUT_SCHEMA)
    return conn


def _mini_db(start, obs):
    """Only exact captured rows participate in the original fee/depth algorithm."""
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
        CREATE TABLE paper_positions(paper_id TEXT,symbol TEXT,asset_class TEXT,settlement TEXT,currency TEXT,market TEXT);
        CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id TEXT,side TEXT,filled_at TEXT,
            quantity TEXT,price TEXT,costs TEXT,source TEXT);
        CREATE TABLE paper_book_consumption(fill_id INTEGER,instrument_key TEXT,book_at TEXT,side TEXT,quantity TEXT,book_json TEXT);
        CREATE TABLE paper_spot_sales(paper_id TEXT);
        CREATE TABLE paper_learning_samples(paper_id TEXT,features_json TEXT);
        CREATE TABLE decision_evidence_snapshots(decision_key TEXT,payload_json TEXT,payload_sha256 TEXT);
    """)
    p=obs["position"]
    db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?)",tuple(p[k] for k in
               ("paper_id","symbol","asset_class","settlement","currency","market")))
    db.execute("INSERT INTO paper_learning_samples VALUES(?,?)",(p["paper_id"],start["sample_features"]))
    if start["admission"]:
        entry=start["admission"]
        db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?)",
                   tuple(entry[k] for k in ("decision_key","payload_json","payload_sha256")))
    for buy in start["buys"]:
        db.execute("INSERT INTO paper_fills VALUES(?,?,?,?,?,?,?,?)",
                   tuple(buy[k] for k in ("id","paper_id","side","filled_at","quantity","price","costs","source")))
    for i,legacy in enumerate(obs["legacy"],1):
        db.execute("INSERT INTO paper_fills VALUES(?,?,?,?,NULL,NULL,NULL,NULL)",(-i,p["paper_id"],"SELL_SIMULATED",legacy["filled_at"]))
    for row in obs["consumption"]:
        db.execute("INSERT INTO paper_book_consumption VALUES(?,?,?,?,?,?)",
                    tuple(row[k] for k in ("fill_id","instrument_key","book_at","side","quantity","book_json")))
    if obs["partial_sale"]:
        db.execute("INSERT INTO paper_spot_sales VALUES(?)",(p["paper_id"],))
    return db


def _mark(start,obs,path,at):
    from be_paper_engine import PaperBroker, PaperStore, Quote
    from au_fee_schedule import FAMILIAS_CON_BONIFICACION_INTRADIARIA
    from rc6_spot_horizon import _observe
    config=obs["configuration"]
    p=obs["position"]
    initial=start["position"]
    for k in ("paper_id","symbol","asset_class","currency","market","settlement","opened_at","entry_price","currency_source"):
        if initial.get(k)!=p.get(k):
            raise ValueError("SPOT_EXIT_REPLAY_POSITION_LINEAGE")
    if hashlib.sha256(initial["features_json"].encode()).hexdigest()!=p.pop("features_sha256"):
        raise ValueError("SPOT_EXIT_REPLAY_FEATURES_CHANGED")
    p["features_json"]=initial["features_json"]
    if config["eligible_family"]!=(p["asset_class"] in FAMILIAS_CON_BONIFICACION_INTRADIARIA):
        raise ValueError("SPOT_EXIT_REPLAY_FEE_RULE_CHANGED")
    # No constructor: a replay must not initialize a PAPER store or run its
    # schema, balances, risk, execution or network components.
    broker=object.__new__(PaperBroker)
    broker.store=PaperStore  # financial_admission_snapshot is a static validator
    broker.slippage=Decimal(config["slippage"])
    broker.participation=Decimal(config["participation"])
    broker.intraday_fee_rebate=config["intraday_fee_rebate"]
    full,low=Decimal(config["full_rate"]),Decimal(config["low_rate"])
    broker._cost=lambda price,qty,*a,**kw:(Decimal(price)*Decimal(qty)*full).quantize(Decimal(".01"),rounding=ROUND_HALF_EVEN)
    broker._leg_rate=lambda *a,rebated=False,**kw:low if rebated else full
    q=dict(obs["quote"])
    q.pop("native_book_sha256",None)
    for name in ("bid","ask","bid_size","ask_size","last"):
        q[name]=Decimal(q[name])
    q["contract"]=InstrumentContract(**q["contract"]) if q["contract"] else None
    quote=Quote(**q)
    with closing(_mini_db(start,obs)) as facts:
        _observe(facts,broker,p,quote,at,obs["assessment"],path,obs["cause"],obs["prior_cause"])


def _comparison(start,end,path,at):
    from rc6_spot_horizon import settlement_comparison
    p=start["position"]
    sold=sum((Decimal(row["quantity"]) for row in end["sales"]),Decimal(0))
    if sold!=Decimal(p["quantity"]) or not end["sales"]:
        raise ValueError("SPOT_EXIT_REPLAY_CLOSE_QUANTITY")
    if (any(row["source"]!="PRODUCTION_PAPER" or row["paper_id"]!=p["paper_id"]
            for row in end["sales"]) or utc_microseconds(end["sales"][-1]["filled_at"])!=utc_microseconds(at)):
        raise ValueError("SPOT_EXIT_REPLAY_CLOSE_FILL")
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory=sqlite3.Row
        db.executescript("""CREATE TABLE paper_exit_assessments(paper_id TEXT,phase TEXT,evidence_json TEXT);
            CREATE TABLE paper_exit_intents(paper_id TEXT,due_at TEXT,attempts INTEGER);
            CREATE TABLE paper_spot_carry(paper_id TEXT,decision TEXT,receipt_json TEXT);
            CREATE TABLE paper_events(id INTEGER PRIMARY KEY,at TEXT,source TEXT,event_type TEXT,paper_id TEXT,detail TEXT);""")
        db.execute("INSERT INTO paper_exit_assessments VALUES(?,'LATEST',?)",(p["paper_id"],encode({"shadow_path":path})))
        db.execute("INSERT INTO paper_exit_intents VALUES(?,?,?)",(p["paper_id"],end["intent"]["due_at"],end["intent"]["attempts"]))
        if end.get("carry"):
            db.execute("INSERT INTO paper_spot_carry VALUES(?,'CARRY',?)",(p["paper_id"],end["carry"]))
        if end.get("review"):
            db.execute("INSERT INTO paper_events VALUES(NULL,?,'PRODUCTION_PAPER','PAPER_MAX_HOLD_REVIEW',?,?)",
                       (at,p["paper_id"],end["review"]))
        settlement_comparison(db,p,end["reason"],at,Decimal(end["total_net"]))
        row=db.execute("SELECT detail FROM paper_events WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'").fetchone()
        if not row:
            raise ValueError("SPOT_EXIT_REPLAY_COMPARISON_ABSENT")
        return json.loads(row[0])


def _negative(reason):
    return {"state":"NO_VERIFICADO","reason":reason,"mode":"SHADOW","decision_effect":"OBSERVE_ONLY"}


def _apply(row, prior):
    if prior is not None:
        state=json.loads(prior["state_json"])
        previous=prior["last_sha"]
    else:
        state=None
        previous=""
    try:
        raw=row["payload_json"]
        data=json.loads(raw)
        if (len(raw.encode())>MAX_BYTES or hashlib.sha256(raw.encode()).hexdigest()!=row["payload_sha256"]
                or row["previous_sha256"]!=previous
                or any(data[k]!=row[k] for k in ("paper_id","kind","at","book_us","previous_sha256"))
                or data["schema"]!=SCHEMA):
            raise ValueError("SPOT_EXIT_FACT_CHAIN_INVALID")
        if state and state["state"]=="NO_VERIFICADO":
            return state
        kind=data["kind"]
        body=data["body"]
        if kind=="GAP":
            return _negative("SPOT_EXIT_FACT_GAP")
        if kind=="START":
            if state is not None or body["position"]["paper_id"]!=row["paper_id"]:
                raise ValueError("SPOT_EXIT_FACT_START_INVALID")
            return {"state":"PARTIAL_OBSERVATIONS","mode":"SHADOW","decision_effect":"OBSERVE_ONLY",
                    "start":body,"path":{"mode":"SHADOW","decision_effect":"OBSERVE_ONLY",
                                    "schema":"rc6.spot-bid-path.v1","marks":0,
                                    "scope":"OBSERVED_BIDS_FULL_LOT_BEFORE_PARTIAL_SALES"}}
        if not state or state.get("state")!="PARTIAL_OBSERVATIONS":
            raise ValueError("SPOT_EXIT_FACT_WITHOUT_OPEN_ANCHOR")
        if kind=="OBSERVATION":
            if utc_microseconds(body["quote"]["book_at"])!=row["book_us"]:
                raise ValueError("SPOT_EXIT_FACT_BOOK_CLOCK_MISMATCH")
            _mark(state["start"],body,state["path"],row["at"])
            state["observed_at"]=row["at"]
            return state
        if kind=="END":
            comparison=_comparison(state["start"],body,state["path"],row["at"])
            return {"state":"REPLAYED_FACTS","mode":"SHADOW","decision_effect":"OBSERVE_ONLY",
                    "path":state["path"],"comparison":comparison,"closed_at":row["at"],
                    "observed_at":state.get("observed_at")}
        raise ValueError("SPOT_EXIT_FACT_BAD_KIND")
    except (ValueError,KeyError,TypeError,AttributeError,ArithmeticError,sqlite3.Error):
        return _negative("SPOT_EXIT_FACT_UNVERIFIED")


def run_closed(database,as_of,*,clock=None):
    """Bounded batch under the existing CLOSED worker; no new scheduler or native request."""
    if not downstream_learning_closed(as_of):
        return {"state":"NOT_DUE","processed":0}
    started=time.monotonic()
    count=0
    path=Path(database)
    source_identity=_identity(path)
    with closing(_open_ro(path)) as source, closing(_writer(path)) as out, out:
        source.execute("BEGIN")
        safety=source.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if not safety or tuple(safety)!=("PRODUCTION_PAPER",0):
            raise ValueError("SPOT_EXIT_REPLAY_SAFETY_UNKNOWN")
        out.execute("BEGIN IMMEDIATE")
        meta=out.execute("SELECT * FROM meta WHERE id=1").fetchone()
        if meta and (meta["identity"]!=source_identity or meta["algorithm"]!=ALGORITHM):
            raise ValueError("SPOT_EXIT_REPLAY_SOURCE_CHANGED")
        if not meta:
            out.execute("INSERT INTO meta VALUES(1,?,?,0)",(source_identity,ALGORITHM))
        from .debt_capacity_replay import drain as drain_debt
        debt=drain_debt(source,out,as_of,clock=clock)
        cursor=meta["cursor"] if meta else 0
        highest=source.execute("SELECT coalesce(max(id),0) FROM paper_spot_exit_facts").fetchone()[0]
        if highest<cursor:
            raise ValueError("SPOT_EXIT_REPLAY_SOURCE_REWOUND")
        for row in source.execute("SELECT * FROM paper_spot_exit_facts WHERE id>? ORDER BY id LIMIT ?",(cursor,MAX_BATCH)):
            if time.monotonic()-started>=MAX_SECONDS:
                break
            if clock is not None and not downstream_learning_closed(clock()):
                break
            if utc_microseconds(row["at"])>utc_microseconds(as_of):
                break
            prior=out.execute("SELECT * FROM positions WHERE paper_id=?",(row["paper_id"],)).fetchone()
            state=_apply(row,prior)
            state["known_at"]=aware_datetime(as_of).isoformat()
            if len(encode(state).encode())>MAX_STATE_BYTES:
                state=_negative("SPOT_EXIT_REPLAY_STATE_CAP")
            out.execute("INSERT INTO positions VALUES(?,?,?,?) ON CONFLICT(paper_id) DO UPDATE SET "
                        "last_id=excluded.last_id,last_sha=excluded.last_sha,state_json=excluded.state_json",
                        (row["paper_id"],row["id"],row["payload_sha256"],encode(state)))
            cursor=row["id"]
            count+=1
        if _identity(path)!=source_identity or tuple(source.execute(
                 "SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())!=("PRODUCTION_PAPER",0):
            raise ValueError("SPOT_EXIT_REPLAY_SOURCE_CHANGED")
        out.execute("UPDATE meta SET cursor=? WHERE id=1",(cursor,))
        return {"state":"BACKLOG" if cursor<highest or debt["state"]=="BACKLOG" else "DRAINED",
                "processed":count,"cursor":cursor,"highest":highest,"debt_capacity":debt}


def read_position(database,paper_id,*,source_connection=None,now=None):
    """Bounded dashboard read, no SHADOW calculation or PAPER writes."""
    path=_path(database)
    if not path.exists() or path.is_symlink() or path.parent.is_symlink():
        return _negative("SPOT_EXIT_REPLAY_NOT_AVAILABLE")
    try:
        with closing(_open_ro(path)) as db:
            meta=db.execute("SELECT * FROM meta WHERE id=1").fetchone()
            row=db.execute("SELECT * FROM positions WHERE paper_id=?",(paper_id,)).fetchone()
            if not meta or meta["identity"]!=_identity(database) or meta["algorithm"]!=ALGORITHM or not row:
                return _negative("SPOT_EXIT_REPLAY_SOURCE_UNVERIFIED")
            if len(row["state_json"].encode())>MAX_STATE_BYTES:
                return _negative("SPOT_EXIT_REPLAY_STATE_CAP")
            result=json.loads(row["state_json"])
            if now is not None and aware_datetime(result["known_at"])>aware_datetime(now):
                return _negative("SPOT_EXIT_REPLAY_FUTURE_PUBLICATION")
        # No stale success: compare the exact terminal/current receipt to the
        # source at the caller's SQL read snapshot, and account for durable GAP.
        def confirmed(c):
            current=c.execute("SELECT id,payload_sha256 FROM paper_spot_exit_facts WHERE paper_id=? ORDER BY id DESC LIMIT 1",
                              (paper_id,)).fetchone()
            gap=c.execute("SELECT 1 FROM paper_events WHERE paper_id=? AND event_type='PAPER_SPOT_EXIT_FACT_CAPTURE_GAP' LIMIT 1",
                          (paper_id,)).fetchone()
            return (current and tuple(current)==(row["last_id"],row["last_sha"]) and not gap)
        if source_connection is None:
            with closing(_open_ro(database)) as c:
                verified=confirmed(c)
        else:
            verified=confirmed(source_connection)
        if not verified:
            return _negative("SPOT_EXIT_REPLAY_PENDING_OR_GAP")
        return {k:v for k,v in result.items() if k!="start"}
    except (sqlite3.Error,ValueError,KeyError,TypeError,OSError):
        return _negative("SPOT_EXIT_REPLAY_SOURCE_UNVERIFIED")
