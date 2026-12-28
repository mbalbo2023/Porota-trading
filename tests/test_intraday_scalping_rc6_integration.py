from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperStore, Quote
from bs_instrument_contracts import InstrumentContract
import bu_instrument_catalog as catalog
import cf_intraday_scalping as scalping
from rc6_performance.costs import paper_quote_cost_contract
from tests.rc6_convergence_fixtures import with_synthetic_volume_contract

START=datetime.fromisoformat('2026-09-07T10:30:00-03:00')

def record():
    return with_synthetic_volume_contract(dict(ticker='GGAL',instrument_type='ACCIONES',market='BYMA',currency='ARS',
                settlement='A-24HS',capability='READY_PAPER_SPOT',status='AVAILABLE'))

def payload(count, *, changed_index=None, changed_price=False):
    rows=[]
    for i in range(count):
        p=100+i/10
        v=20 if i%2==0 else 10
        if changed_index==i:
            if changed_price: p+=0.05
            v+=1
        rows.append({'date':(START+timedelta(minutes=i)).isoformat(),'price':p,'volume':v})
    return rows

def make_store(tmp_path):
    s=PaperStore(str(tmp_path/'paper.db')); catalog.init_schema(s); scalping.init_schema(s); return s


def test_recent_mutable_revision_refreshes_baseline_then_ages_cleanly(tmp_path):
    s=make_store(tmp_path); r=record()
    # Point at 10:39 is only 60s old: a provider finalization is mutable.
    first=scalping.normalize_payload(payload(10),received_at='2026-09-07T10:40:00-03:00')
    scalping.persist_payload(s,r,first,received_at='2026-09-07T10:40:00-03:00')
    revised=scalping.normalize_payload(payload(10,changed_index=9,changed_price=True),received_at='2026-09-07T10:40:30-03:00')
    second=scalping.persist_payload(s,r,revised,received_at='2026-09-07T10:40:30-03:00')
    assert second['changed']==0 and second['refreshed']==1
    # The same finalized point later becomes closed and must match the refreshed baseline.
    aged=scalping.normalize_payload(payload(11,changed_index=9,changed_price=True),received_at='2026-09-07T10:42:30-03:00')
    third=scalping.persist_payload(s,r,aged,received_at='2026-09-07T10:42:30-03:00')
    assert third['changed']==0
    with s.connect() as c:
        state=dict(c.execute('SELECT * FROM ppi_intraday_contract_state').fetchone())
        point=c.execute("SELECT price,volume FROM ppi_intraday_points WHERE event_at LIKE '2026-09-07T13:39:%'").fetchone()
    assert state['changed_closed_points']==0
    assert point is not None and point[0]=='100.95' and point[1]=='11'


def test_genuine_closed_revision_still_hard_rejects(tmp_path):
    s=make_store(tmp_path); r=record()
    first=scalping.normalize_payload(payload(10),received_at='2026-09-07T10:40:00-03:00')
    scalping.persist_payload(s,r,first,received_at='2026-09-07T10:40:00-03:00')
    revised=scalping.normalize_payload(payload(11,changed_index=0,changed_price=True),received_at='2026-09-07T10:41:00-03:00')
    out=scalping.persist_payload(s,r,revised,received_at='2026-09-07T10:41:00-03:00')
    assert out['state']=='REJECTED_MUTABLE_CLOSED_POINTS' and out['changed']==1


def test_prior_day_rejection_does_not_poison_new_session(tmp_path):
    s=make_store(tmp_path); r=record(); ident=scalping._identity(r)
    with s.connect() as c:
        c.execute("INSERT OR REPLACE INTO ppi_intraday_contract_state VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (*ident,'REJECTED_MUTABLE_CLOSED_POINTS',500,300,9000,0,None,
                   '2026-09-04T19:59:00.000000+00:00','old'))
    today=scalping.normalize_payload(payload(10),received_at='2026-09-07T10:40:00-03:00')
    out=scalping.persist_payload(s,r,today,received_at='2026-09-07T10:40:00-03:00')
    with s.connect() as c: state=dict(c.execute('SELECT * FROM ppi_intraday_contract_state').fetchone())
    assert state['observations']==1 and state['changed_closed_points']==0
    assert out['state']=='PENDING_LIVE_CONFIRMATION'


@pytest.mark.parametrize("dated_capability", ["READY_PAPER_SHADOW", "READY_SHADOW", "READY_SHADOW_COMPLEMENTED", "READY_SHADOW_PARTIAL"])
def test_historical_capability_never_enables_native_scalping_signal(tmp_path, dated_capability):
    # A dated capability is inventory/evidence, not the current PAPER contract.
    # Require a canonical denial before the missing-window gate is even reached.
    store = make_store(tmp_path)
    instrument = {**record(), "capability": dated_capability}
    assert dated_capability not in scalping.SCALPING_PAPER_CAPABILITIES
    assert scalping.evaluate_candidate(store, instrument,
        at="2026-12-04T12:40:00-03:00", iol_windows={}) == "HOLD"
    with store.connect() as db:
        action,reason = db.execute("SELECT action,reason FROM scalping_candidates").fetchone()
        assert (action,reason) == ("HOLD", "SCALPING_CONTRACT_NOT_SIMULATABLE")
        assert db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0


@pytest.mark.parametrize("rebate", ["true", "false"])
def test_iol_binding_roundtrip_preserves_actual_decision_authority(tmp_path, monkeypatch, rebate):
    from bq_exit_policy import PaperSessionPolicy
    from rc6_iol_intraday import stream_window, quote_matches
    from rc6_iol_market_data import iol_trade_stream_key

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("PAPER_EOD_POLICY", "FORCE_CLOSE")
    monkeypatch.setenv("PAPER_INTRADAY_FEE_REBATE", rebate)
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("PAPER_SCALPING_MIN_NET_MARGIN", "0.005")
    at = datetime.fromisoformat("2026-12-04T12:40:00-03:00")
    instrument = record()
    key = scalping._identity(instrument)
    transport = list(iol_trade_stream_key(key))
    generation, stream_session = "a" * 64, "b" * 64
    rows = []
    # Sixteen authenticated-shaped receipts yield fifteen measured intervals,
    # 840 seconds of observation, and a narrow 1.6% executable market range.
    for index in range(16):
        trade_at = at - timedelta(minutes=15-index, seconds=2)
        rows.append({"transport_key": transport, "stream_session": stream_session,
            "trade_at": trade_at.isoformat(), "received_at": (trade_at+timedelta(seconds=1)).isoformat(),
            "price": str(10000 + 160*(index-1)//14), "day_nominals": str(1000+17*index)})
    contract = InstrumentContract("GGAL", "ACCIONES", "ARS", "BYMA", "A-24HS",
                                  Decimal(1), Decimal(1), "IOL_CONTRACT", minimum_quantity=Decimal(10))
    end = rows[-1]
    price = Decimal(end["price"])
    quote = Quote("GGAL", "ACCIONES", "A-24HS", price, price, price,
                  Decimal(12), Decimal(25), at.isoformat(), contract=contract,
                  currency="ARS", market="BYMA", metadata_source="IOL_REST", book_at=at.isoformat(),
                  trade_at=end["trade_at"], last_kind="TRADE", iol_trade_evidence={
                      **end, "identity": list(key), "gateway_generation": generation})
    window = stream_window(rows, generation, key, at, quote=quote)
    assert len(window["points"]) == 15 and quote_matches(quote, window)
    store = make_store(tmp_path)
    store.add_quote(quote)
    # The historical cost contract permits the rebate only as a ledger policy,
    # never as a lower entry threshold. No hypothetical comparison writer.
    costs = paper_quote_cost_contract(quote, at)
    assert costs.leg_cost(Decimal(100_000), decision_at=at)*2 == Decimal("1573.00")
    assert costs.leg_cost(Decimal(100_000), decision_at=at)+costs.leg_cost(
        Decimal(100_000), decision_at=at, rebated=True) == Decimal("847.00")
    assert scalping.evaluate_candidate(store, instrument, at=at, iol_windows={key: window}) == "HOLD"
    with store.connect() as db:
        candidate = db.execute("SELECT action,reason,economics_json FROM scalping_candidates").fetchone()
        economics = json.loads(candidate["economics_json"])
        assert (candidate["action"], candidate["reason"]) == ("HOLD", "ECONOMICS_BINDING_RANGE_BELOW_COST")
        assert economics["binding"] is True and economics["execution_enabled"] is False
        assert economics["passed"] is False
        assert Decimal(economics["observed_event_window_range_fraction"]) == Decimal("0.016")
        assert Decimal(economics["required_move_fraction"]) == Decimal("0.02113")
        assert economics["temporal_contract"]["passed"] is True
        receipt = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots").fetchone()[0])
        assert receipt["inputs_used"]["economics"] == economics
        assert db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
    # Session admission retains its independent, binding cutoff regardless of
    # the rebate or cost result. No synthetic EOD comparison can lift it.
    assert PaperSessionPolicy().admission_error(quote, "2026-12-04T16:50:00-03:00") == "EOD_NO_NEW_ENTRIES"


def test_default_scanner_capacity_can_confirm_large_universe_inside_regular_session():
    # Worst practical priority budget = 8 focus + up to 8 additional open
    # positions. Every rotation identity needs a BASELINE + RECHECK pair.
    universe = 1200
    priority = 16
    rotation_slots = scalping.DEFAULT_INTRADAY_BATCH_LIMIT - priority
    batches = ((universe - priority) + rotation_slots - 1) // rotation_slots
    required_seconds = batches * 2 * scalping.DEFAULT_INTRADAY_SCAN_SECONDS
    assert scalping.DEFAULT_INTRADAY_BATCH_LIMIT == 40
    assert required_seconds <= 390 * 60


def test_worker_source_pairs_recheck_before_advancing_rotation_cursor():
    import inspect
    source = inspect.getsource(scalping.run_worker)
    assert "paired_recheck = False" in source
    assert 'phase = "RECHECK" if paired_recheck else "BASELINE"' in source
    assert "cursor = paired_next_cursor" in source
    assert "paired_next_cursor = next_cursor" in source
    assert "fase_confirmacion={phase}" in source
