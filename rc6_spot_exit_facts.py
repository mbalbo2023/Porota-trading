"""Immutable factual PAPER exit receipts for deferred closed-position analysis.

No hypothetical price, extrema, fee comparison or learning is calculated here.
The facts are captured under the existing PAPER transaction, never from a new
market request. Failures cannot veto actual fills or the mandatory exit clock.
"""
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
import logging
import os

from bs_instrument_contracts import aware_datetime, utc_microseconds

FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
MAX_ROWS = 256
MAX_BYTES = 131072
SCHEMA = "rc6.spot-exit-facts.v1"
LOG = logging.getLogger(__name__)


def init_schema(store):
    with store.connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS paper_spot_exit_facts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('START','OBSERVATION','END','GAP')),
            at TEXT NOT NULL, book_us INTEGER,
            previous_sha256 TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
            payload_json TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_spot_exit_facts_position
            ON paper_spot_exit_facts(paper_id,id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_spot_exit_facts_one_endpoint
            ON paper_spot_exit_facts(paper_id,kind) WHERE kind IN ('START','END');
        CREATE INDEX IF NOT EXISTS idx_spot_exit_capture_gap ON paper_events(paper_id)
            WHERE event_type='PAPER_SPOT_EXIT_FACT_CAPTURE_GAP';
        CREATE UNIQUE INDEX IF NOT EXISTS idx_spot_exit_facts_distinct_book
            ON paper_spot_exit_facts(paper_id,book_us) WHERE kind='OBSERVATION';
        CREATE TRIGGER IF NOT EXISTS paper_spot_exit_facts_no_update
            BEFORE UPDATE ON paper_spot_exit_facts BEGIN
                SELECT RAISE(ABORT,'IMMUTABLE_SPOT_EXIT_FACT'); END;
        CREATE TRIGGER IF NOT EXISTS paper_spot_exit_facts_no_delete
            BEFORE DELETE ON paper_spot_exit_facts BEGIN
                SELECT RAISE(ABORT,'IMMUTABLE_SPOT_EXIT_FACT'); END;
        -- REPLACE can skip DELETE triggers with recursive_triggers=OFF.
        -- Reject every possible uniqueness collision before SQLite removes a receipt.
        CREATE TRIGGER IF NOT EXISTS paper_spot_exit_facts_no_replace
            BEFORE INSERT ON paper_spot_exit_facts
            WHEN EXISTS(SELECT 1 FROM paper_spot_exit_facts WHERE id=NEW.id)
                OR (NEW.kind IN ('START','END') AND EXISTS(
                    SELECT 1 FROM paper_spot_exit_facts
                    WHERE paper_id=NEW.paper_id AND kind=NEW.kind AND kind IN ('START','END')))
                OR (NEW.kind='OBSERVATION' AND EXISTS(
                    SELECT 1 FROM paper_spot_exit_facts
                    WHERE paper_id=NEW.paper_id AND book_us=NEW.book_us AND kind='OBSERVATION'))
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_SPOT_EXIT_FACT'); END;
        """)


def encode(value):
    def decimal(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError("non-factual receipt value")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=decimal)


def _bounded(rows):
    rows = [dict(row) for row in rows]
    if len(rows) > MAX_ROWS:
        raise ValueError("SPOT_FACT_CARDINALITY")
    return rows


def _append(db, paper_id, kind, at, body, book_us=None):
    before = db.execute("SELECT payload_sha256 FROM paper_spot_exit_facts WHERE paper_id=? "
                        "ORDER BY id DESC LIMIT 1", (paper_id,)).fetchone()
    previous = before[0] if before else ""
    payload = encode(dict(schema=SCHEMA, paper_id=paper_id, kind=kind, at=at,
                          book_us=book_us, previous_sha256=previous, body=body,
                          source_sha=os.getenv("POROTA_BUILD_SHA"),source_tree=os.getenv("POROTA_CANDIDATE_TREE_SHA")))
    if len(payload.encode()) > MAX_BYTES:
        raise ValueError("SPOT_FACT_PAYLOAD_CAP")
    digest = hashlib.sha256(payload.encode()).hexdigest()
    db.execute("INSERT INTO paper_spot_exit_facts(paper_id,kind,at,book_us,previous_sha256,payload_sha256,payload_json) "
               "VALUES(?,?,?,?,?,?,?)", (paper_id,kind,at,book_us,previous,digest,payload))
    return digest


def _safe(db, paper_id, at, action):
    """A failed optional capture never rolls back a factual economic write."""
    try:
        db.execute("SAVEPOINT spot_exit_fact")
        try:
            out = action()
        except Exception:
            db.execute("ROLLBACK TO spot_exit_fact")
            raise
        finally:
            db.execute("RELEASE spot_exit_fact")
        return out
    except Exception as exc:
        LOG.warning("SPOT_EXIT_FACT_GAP:%s", type(exc).__name__)
        try:
            _append(db,paper_id,"GAP",at,{"reason":type(exc).__name__})
        except Exception:
            # An independent durable negative indication remains visible if
            # the new table cannot accept a receipt. No failure changes PAPER.
            try:
                db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                    (at,"PRODUCTION_PAPER","PAPER_SPOT_EXIT_FACT_CAPTURE_GAP",paper_id,type(exc).__name__))
            except Exception:
                LOG.error("SPOT_EXIT_FACT_GAP_UNPERSISTED")
        return None


def capture_start(db, paper_id, at):
    def action():
        root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()
        if not root or root["asset_class"] not in FAMILIES:
            return
        sample = db.execute("SELECT features_json FROM paper_learning_samples WHERE paper_id=?",
                            (paper_id,)).fetchone()
        if not sample:
            raise ValueError("SPOT_FACT_MISSING_SAMPLE")
        sample_features = json.loads(sample[0])
        key = sample_features.get("financial_admission_snapshot_key")
        receipt = db.execute("SELECT decision_key,payload_json,payload_sha256 FROM decision_evidence_snapshots "
                             "WHERE decision_key=?", (key,)).fetchone()
        buys = _bounded(db.execute("SELECT * FROM paper_fills WHERE paper_id=? AND side='BUY_SIMULATED' LIMIT ?",
                                   (paper_id,MAX_ROWS+1)))
        if len(buys) != 1 or root["source"] != "PRODUCTION_PAPER":
            raise ValueError("SPOT_FACT_START_LEDGER_MISMATCH")
        return _append(db,paper_id,"START",at,{"position":dict(root),
                       "sample_features":sample[0],"admission":dict(receipt) if receipt else None,
                       "buys":buys})
    return _safe(db,paper_id,at,action)


def capture_observation(db, broker, p, q, at, assessment, previous, cause):
    """One accepted book, exact prior consumption and original clocks; no hypothetical mark."""
    if not q or not assessment.get("book_at"):
        return False
    def action():
        book_us = utc_microseconds(q.book_at)
        if not utc_microseconds(p["opened_at"]) <= book_us <= utc_microseconds(q.observed_at) <= utc_microseconds(at):
            return False
        if not db.execute("SELECT 1 FROM paper_spot_exit_facts WHERE paper_id=? AND kind='START'", (p["paper_id"],)).fetchone():
            return False  # Historical pre-capture positions are explicitly not certifiable.
        prior = db.execute("SELECT book_us FROM paper_spot_exit_facts WHERE paper_id=? AND kind='OBSERVATION' "
                           "ORDER BY book_us DESC LIMIT 1", (p["paper_id"],)).fetchone()
        if prior and book_us <= prior[0]:
            return False
        # Native depth rows are immutable ledger observations, not the
        # counterfactual available-depth calculation. Earlier book snapshots
        # cannot change the existing available() rule; retain exact/later rows.
        from cc_spot_liquidity import book
        key, stamp, _ = book(q)
        consumption = _bounded(db.execute("SELECT fill_id,instrument_key,book_at,side,quantity,book_json "
            "FROM paper_book_consumption WHERE instrument_key=? AND book_at>=? LIMIT ?",
            (key,stamp,MAX_ROWS+1)))
        # Legacy rows have not recorded a source book. Capture them bounded,
        # preserving original clocks; the offline evaluator applies its
        # exact cutoff. Do not manufacture a depth reset after overflow.
        legacy = _bounded(db.execute("""SELECT f.filled_at FROM paper_fills f
            JOIN paper_positions p USING(paper_id) LEFT JOIN paper_book_consumption b ON b.fill_id=f.id
            WHERE b.fill_id IS NULL AND f.side='SELL_SIMULATED'
              AND p.symbol=? AND p.asset_class=? AND p.settlement=? AND p.currency=? AND p.market=? LIMIT ?""",
            (q.symbol,q.asset_class,q.settlement,*q.monetary_identity(),MAX_ROWS+1)))
        # Only factual quote fields needed by the existing replay algorithm.
        # The native receipt is separately identified, never re-fetched.
        quote = {k:getattr(q,k) for k in ("symbol","asset_class","market","currency","settlement",
                 "bid","ask","bid_size","ask_size","last","book_at","observed_at","metadata_source",
                 "trade_at","last_kind")}
        quote["contract"] = asdict(q.contract) if q.contract else None
        quote["native_book_sha256"] = hashlib.sha256(encode(q.iol_native_rest_book or {}).encode()).hexdigest()
        position = {k:p[k] for k in ("paper_id","symbol","asset_class","market","currency","settlement",
                    "quantity","entry_price","entry_cost","opened_at","currency_source")
                    if k in p}
        position["features_sha256"] = hashlib.sha256(p["features_json"].encode()).hexdigest()
        position["original_quantity"] = p.get("original_quantity",p["quantity"])
        # These are the active simulator configuration rates, not a hypothetical
        # fee. Exact versioned admission terms are frozen once at START.
        from au_fee_schedule import FAMILIAS_CON_BONIFICACION_INTRADIARIA
        body = {"position":position,"quote":quote,
                "assessment":{k:assessment.get(k) for k in ("book_at","received_at","market_source","bid","bid_size",
                            "price_state","threshold_price")}, "prior_cause":previous["cause"] if previous else None,
                "cause":cause,"partial_sale":bool(db.execute(
                    "SELECT 1 FROM paper_spot_sales WHERE paper_id=? LIMIT 1",(p["paper_id"],)).fetchone()),
                "consumption":consumption,"legacy":legacy,
                "configuration":{"slippage":str(broker.slippage),"participation":str(broker.participation),
                    "intraday_fee_rebate":bool(broker.intraday_fee_rebate),
                    "full_rate":str(broker._leg_rate(p["asset_class"],currency=p["currency"])),
                    "low_rate":str(broker._leg_rate(p["asset_class"],currency=p["currency"],rebated=True)),
                    "eligible_family":p["asset_class"] in FAMILIAS_CON_BONIFICACION_INTRADIARIA}}
        return bool(_append(db,p["paper_id"],"OBSERVATION",at,body,book_us))
    return bool(_safe(db,p["paper_id"],at,action))


def capture_end(db,p,reason,at,total_net):
    def action():
        if not db.execute("SELECT 1 FROM paper_spot_exit_facts WHERE paper_id=? AND kind='START'", (p["paper_id"],)).fetchone():
            return
        intent = db.execute("SELECT due_at,attempts FROM paper_exit_intents WHERE paper_id=?",(p["paper_id"],)).fetchone()
        carry = db.execute("SELECT receipt_json FROM paper_spot_carry WHERE paper_id=? AND decision='CARRY'",(p["paper_id"],)).fetchone()
        review = db.execute("SELECT detail FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW' AND paper_id=? ORDER BY id LIMIT 1",(p["paper_id"],)).fetchone()
        root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (p["paper_id"],)).fetchone()
        if not intent or not root or root["status"]!="CLOSED" or root["close_reason"]!=reason or root["closed_at"]!=at or Decimal(root["net_pnl"]) != Decimal(total_net):
            raise ValueError("SPOT_FACT_CLOSE_LEDGER_MISMATCH")
        sales = _bounded(db.execute("SELECT * FROM paper_fills WHERE paper_id=? AND side='SELL_SIMULATED' ORDER BY id LIMIT ?",
                                   (p["paper_id"],MAX_ROWS+1)))
        return _append(db,p["paper_id"],"END",at,{"reason":reason,"total_net":str(total_net),"intent":dict(intent),
                       "carry":carry[0] if carry else None,"review":review[0] if review else None,"sales":sales})
    return _safe(db,p["paper_id"],at,action)


def factual_clock(db, supervisor, p, at, assessment, previous, cause, attempted, verdict):
    """Required PAPER clock/read state; independent of observational learning."""
    if not cause:
        return
    policy = supervisor.session_policy
    eod = None
    if getattr(policy, "close_at_eod", False) and policy.supports(p):
        _, end = policy.bounds(p["opened_at"], p)
        eod = (end - timedelta(minutes=policy.exit_minutes)).isoformat()
    opened = aware_datetime(p["opened_at"])
    hold = opened + timedelta(minutes=assessment["effective_hold_minutes"])
    eod_at = assessment.get("effective_eod_at", eod)
    eod_dt = aware_datetime(eod_at) if eod_at else None
    first = min(hold,eod_dt) if eod_dt else hold
    plan={"hold_at":hold.isoformat(),"eod_at":eod_dt.isoformat() if eod_dt else None,
          "first_deadline":first.isoformat(),"first_clock":"EOD_PAPER" if first==eod_dt else "MAX_HOLD_PAPER",
          "simultaneous":hold==eod_dt,"seconds_to_deadline":(first-opened).total_seconds()}
    continuation = db.execute("SELECT deadline_at FROM paper_spot_carry WHERE paper_id=? AND decision='CARRY'",
                              (p["paper_id"],)).fetchone()
    if continuation:
        plan.update(original_deadline=plan["first_deadline"], original_clock=plan["first_clock"],
                    first_deadline=continuation["deadline_at"], first_clock="OVERNIGHT_CARRY_EXIT",
                    seconds_to_deadline=(aware_datetime(continuation["deadline_at"])-opened).total_seconds())
    elif "max_hold_review" in json.loads(p["features_json"]).get("exit_policy",{}):
        first = db.execute("SELECT detail FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW' AND paper_id=? ORDER BY id LIMIT 1",
                           (p["paper_id"],)).fetchone()
        if first:
            deadline=json.loads(first[0])["deadline_at"]
            plan.update(original_deadline=plan["first_deadline"],original_clock=plan["first_clock"],
                        first_deadline=deadline,first_clock="INTRADAY_REVIEW_LIMIT",
                        seconds_to_deadline=(aware_datetime(deadline)-opened).total_seconds())
    intent=previous["due_at"] if previous and previous["cause"] else at
    heartbeat=db.execute("SELECT heartbeat_at,state FROM paper_supervisor_state WHERE id=1").fetchone()
    trace={**plan,"intent_at":intent,"binding_cause":cause,"state":verdict.state,
           "intent_minus_deadline_s":(aware_datetime(intent)-aware_datetime(plan["first_deadline"])).total_seconds(),
           "attempts_before":previous["attempts"] if previous else 0,"attempt_failed":attempted,
           "heartbeat":dict(heartbeat) if heartbeat else None,
           "entry_sha":(json.loads(p["features_json"]).get("performance_lineage") or {}).get("git_sha")}
    assessment["exit_clock"]=trace
    if attempted or verdict.state=="EXIT_DUE" or not previous or previous["state"]!=verdict.state or previous["blocked_reason"]!=verdict.reason:
        db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",(at,"PRODUCTION_PAPER","PAPER_SPOT_EXIT_CLOCK",
                   p["paper_id"],json.dumps({**trace,"detail":verdict.reason},separators=(",",":"))))
