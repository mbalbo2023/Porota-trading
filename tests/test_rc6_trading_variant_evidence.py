"""The Trading detail can only join the same PAPER contract and its contemporary source."""
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from types import SimpleNamespace

from rc6_trader_dashboard.projection import Page, Store
from rc6_trader_dashboard.variant_evidence import add_variant_evidence

NOW = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)
AT = NOW.isoformat()
KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "CI")
FIELDS = ("ticker", "instrument_type", "market", "currency", "settlement")


def book_and_ledger(db):
    db.executescript("""
        CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,source,decision_key,symbol,decided_at,action,reason);
        CREATE TABLE decision_evidence_snapshots(decision_key PRIMARY KEY,payload_sha256,payload_json);
        CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,symbol,asset_class,market,currency,settlement,
            source,metadata_source,observed_at,trade_at,book_at,opening_block_reason);
        CREATE TABLE paper_positions(paper_id PRIMARY KEY,symbol,asset_class,market,currency,settlement,
            source,currency_source,status,opened_at,closed_at);
        CREATE TABLE paper_future_positions(symbol,market,currency,settlement,status,opened_at,closed_at);
        CREATE TABLE paper_family_lifecycle(lifecycle_id,family,instrument,currency,state,updated_at);
        CREATE TABLE paper_family_lifecycle_events(lifecycle_id,family,to_state,detail_json);
    """)


def decision(db, n, key, reason, *, observed=AT, damaged=False):
    docket = str(n)
    quote = dict(zip(("symbol","asset_class","market","currency","settlement"),key), observed_at=observed)
    raw = json.dumps({"decision_key":docket,"quote_used":quote})
    db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)", (n,"PRODUCTION_PAPER",docket,key[0],AT,"HOLD",reason))
    db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?)",
               (docket,"invalid" if damaged else hashlib.sha256(raw.encode()).hexdigest(),raw))


def detail(path, keys, *, paper=None, shadow=None):
    rows = [dict(zip(FIELDS,k)) for k in keys]
    with Store(path,now=NOW) as st:
        p = SimpleNamespace(store=st,now=NOW,paper_selection=paper or {"state":"UNAVAILABLE"},
                            live_selection=shadow or {"state":"UNAVAILABLE"})
        add_variant_evidence(p, Page("catalog",rows), "equity-spot")
        assert not st.errors
    return rows


def test_exact_variant_spot_decision_book_and_ledger(tmp_path):
    path = tmp_path/"case.sqlite"
    other = (*KEY[:3],"USD",KEY[4])
    with sqlite3.connect(path) as db:
        book_and_ledger(db)
        decision(db,1,KEY,"HOLD_TEST")
        decision(db,2,other,"OTRA_MONEDA")
        decision(db,3,KEY,"DIGEST_DAMAGED",damaged=True)
        decision(db,4,KEY,"CLOCK_AFTER_DECISION",observed="2026-12-02T17:00:00.000001+00:00")
        db.execute("INSERT INTO market_snapshots VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                   (*KEY,"PRODUCTION_PAPER","IOL_REST",AT,AT,AT,"IOL_EXIT_OBSERVATION_ONLY"))
        db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   ("p",*KEY,"PRODUCTION_PAPER","IOL_REST","OPEN",AT,None))
        db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   ("q",*other,"PRODUCTION_PAPER","LEGACY_ASSUMED_ARS","OPEN",AT,None))
    paper = {"state":"PAPER_OPERATIONAL_SELECTION","report":{"as_of":AT,"engines":{"EQUITY_SPOT":{
        "telemetry":[{"identity":list(KEY),"state":"HOT","rejection_reason":["CAPACITY"]}]}}}}
    ars, usd, duplicate = detail(path, [KEY, other, KEY], paper=paper)
    assert duplicate == ars
    assert "vigente" in ars["market_evidence"] and "EXIT" in ars["market_evidence"]
    assert "HOLD_TEST" in ars["admission_evidence"] and "OPEN" in ars["admission_evidence"]
    assert all(reason not in ars["admission_evidence"] for reason in ("OTRA_MONEDA","DIGEST_DAMAGED","CLOCK_AFTER_DECISION"))
    assert "HOT" in ars["routing_evidence"] and "CAPACITY" in ars["routing_evidence"]
    assert "OTRA_MONEDA" in usd["admission_evidence"] and "Sin registro de posición" in usd["admission_evidence"]
    assert "Sin cotización" in usd["market_evidence"] and "no retuvo" in usd["routing_evidence"]
    # An equally fresh experimental SHADOW cut cannot supply PAPER routing.
    shadow = {**paper, "state":"LIVE_SELECTION"}
    rejected, = detail(path, [KEY], shadow=shadow)
    assert "Falta una publicación vigente" in rejected["routing_evidence"]
    assert "HOT" not in rejected["routing_evidence"] and "CAPACITY" not in rejected["routing_evidence"]
    assert rejected["admission_evidence"] == ars["admission_evidence"]
    assert rejected["market_evidence"] == ars["market_evidence"]


def test_native_ledgers_and_incomplete_keys(tmp_path):
    path=tmp_path/"native.sqlite"
    fund=("FUNDX","FCI","BYMA","ARS","48H")
    future=("FUTX","FUTUROS","A3","USD","CI")
    with sqlite3.connect(path) as db:
        book_and_ledger(db)
        terms={"mode":"PRODUCTION_PAPER","execution":"SIMULATION",
               "fund_terms":{"symbol":fund[0],"market":fund[2],"currency":fund[3],"settlement":fund[4]}}
        db.execute("INSERT INTO paper_family_lifecycle VALUES(?,?,?,?,?,?)",("fund","FCI","FUNDX","ARS","SETTLED",AT))
        db.execute("INSERT INTO paper_family_lifecycle_events VALUES(?,?,?,?)",("fund","FCI","SUBSCRIBE_REQUESTED",json.dumps(terms)))
        db.execute("INSERT INTO paper_future_positions VALUES(?,?,?,?,?,?,?)",(future[0],*future[2:],"ACTIVE",AT,None))
    fc,wrong,ft,inc=detail(path,[fund,(*fund[:4],"CI"),future,(*KEY[:3],"UNKNOWN","CI")])
    assert "suscripción FCI PAPER · SETTLED" in fc["admission_evidence"]
    assert "Sin registro de suscripción FCI" in wrong["admission_evidence"]
    assert "posición de futuros PAPER · ACTIVE" in ft["admission_evidence"]
    assert all("Faltan datos de identidad" in inc[k] for k in ("admission_evidence","market_evidence","routing_evidence"))
