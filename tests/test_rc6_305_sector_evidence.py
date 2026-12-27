"""Trace the native PAPER sector vote from the gate ledger into both read-only views."""
from datetime import datetime
from decimal import Decimal
import json

import pytest

import ck_policy_gate_hf6 as gate
import et_shadow_learning_rc6 as learning
from rc6_trader_dashboard import counterfactuals as dashboard
from rc6_trader_dashboard.projection import Projection, Store


POLICY = "SECTOR_CONCENTRATION"
READERS = (learning._policy_would_block, dashboard._would_block)


def detail(**gates):
    return {"policy_evaluation": {"gates": gates}}


def assert_views(path, now, *, allowed, blocked):
    before = path.read_bytes()
    with Store(path, now=now) as db:
        assert db.connection.execute("PRAGMA query_only").fetchone()[0] == 1
        page = dashboard.gates(Projection(db))
        assert not db.errors
    rows = [item for item in page.rows if item["policy"] == POLICY]
    assert all(item["actual_paper_pnl"] is None and not item["entry_authority"] for item in rows)
    report = learning.collect(path)
    assert report["read_only"] and not report["real_money_authorized"]
    metrics = report["policies"][POLICY]["metrics"]
    for key, expected in (("evaluated", allowed + blocked), ("would_allow", allowed),
                          ("would_block", blocked), ("outcome_pending", allowed + blocked)):
        assert sum(item[key] for item in rows) == metrics[key] == expected
    assert path.read_bytes() == before


def test_native_sector_votes_use_open_positions_and_skip_unmapped(tmp_path, monkeypatch):
    from test_rc6_final_shared_risk import START, make_broker, spot_quote

    for name in ("POROTA_SECTOR_MAP_PATH", "POROTA_RUNTIME_SCHEMA_READY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "BINDING")
    monkeypatch.setenv("PAPER_MAX_POSITIONS_PER_SECTOR", "2")
    broker = make_broker(tmp_path, [START])
    # Only the opportunity is synthetic. Admission, policy, writes and readers are native.
    monkeypatch.setattr(broker, "decide", lambda quote: ("BUY", Decimal(".8"), "FIXTURE", {}))
    for symbol in ("GGAL", "BMA", "BBAR", "TESTUNMAPPED"):
        quote = spot_quote(symbol=symbol)
        broker.store.add_quote(quote)
        broker.on_quote(quote)
    with broker.store.connect() as db:
        records = db.execute("SELECT final_result,reason,detail_json FROM trade_gate_evaluations ORDER BY id").fetchall()
    assert [r[0] for r in records] == ["OPENED_SIMULATED"] * 2 + ["BLOCKED"] * 2
    assert records[2][1] == "SECTOR_CONCENTRATION_LIMIT_FINANCIERO"
    assert records[3][1] == "SECTOR_UNMAPPED_BINDING"
    votes = [json.loads(r[2])["policy_evaluation"]["gates"]["sector"] for r in records]
    assert [g["state"] for g in votes] == ["PASS", "PASS", "FAIL", "INSUFFICIENT_EVIDENCE"]
    assert_views(tmp_path / "paper.sqlite", datetime.fromisoformat(START), allowed=2, blocked=1)


def test_fixed_income_paper_decision_persists_the_native_sector_verdict(tmp_path, monkeypatch):
    from be_paper_engine import PaperBroker, PaperStore
    from test_rc6_fi_market_sale_authority import reviewed_market_entry

    opening, *_ = reviewed_market_entry(tmp_path, monkeypatch, "BONOS")
    path = tmp_path / "debt.sqlite"
    store = PaperStore(str(path))
    broker = PaperBroker(store, initial_cash="1000000", clock_fn=lambda: opening.observed_at)
    store.add_quote(opening)
    broker.on_quote(opening)
    with store.connect() as db:
        record, = db.execute("SELECT final_result,detail_json FROM trade_gate_evaluations").fetchall()
    assert record[0] == "OPENED_SIMULATED"
    proof = json.loads(record[1])
    assert proof["policy_evaluation"]["gates"]["sector"]["state"] == proof["sector_locked"]["state"] == "PASS"
    assert_views(path, datetime.fromisoformat(opening.observed_at), allowed=1, blocked=0)


@pytest.mark.parametrize("value", [True, False])
def test_historical_alias_and_native_agreement_count_once(value):
    current = {"state": "FAIL" if value else "PASS", "would_block": value}
    legacy = {"would_block": value}
    for reader in READERS:
        assert reader(detail(sector=current), POLICY) is value
        assert reader(detail(sector_concentration=legacy), POLICY) is value
        assert reader({"rc4_policy_evaluation": {"gates": {"sector_concentration": legacy}}}, POLICY) is value
        assert reader(detail(sector=current, sector_concentration=legacy), POLICY) is value
        assert reader(detail(expectancy=legacy), "EXPECTANCY") is value
        assert reader(detail(regime=legacy), "MARKET_REGIME") is value
        assert reader({"economics": {"passed": value}}, "ECONOMIC_GATE") is not value


@pytest.mark.parametrize("bad", [
    None, {}, [], {"would_block": "false"}, {"would_block": 0}, {"would_block": None},
    {"would_block": False, "state": "INSUFFICIENT_EVIDENCE"},
    {"would_block": False, "state": "PASS", "evidence_block": True},
    {"would_block": False, "reason": "SECTOR_UNMAPPED"},
    {"would_block": False, "sector": None},
    {"would_block": False, "state": "PASS", "authority": "BINDING", "execute_block": True},
    {"would_block": False, "state": "PASS", "execute_block": True},
    {"would_block": False, "state": "PASS", "execute_block": "false"},
    {"would_block": False, "state": "FAIL"}, {"would_block": True, "state": "PASS"},
    {"would_block": False, "limit": 2, "open_positions": 2},
    {"would_block": True, "open_positions": 2},
])
def test_missing_or_inconsistent_alias_never_manufactures_a_pass(bad):
    for reader in READERS:
        assert reader(detail(sector_concentration=bad), POLICY) is None
        assert reader(detail(sector=bad, sector_concentration={"would_block": False}), POLICY) is None
        assert reader(detail(sector={"would_block": False, "state": "PASS"}, sector_concentration=bad), POLICY) is None


def test_native_unknown_and_conflicting_verdicts_are_not_evaluations():
    missing = gate.evaluate(sectors={"groups": []}, candidate_sector=None)
    positive = {"state": "FAIL", "would_block": True}
    negative = {"would_block": False}
    for reader in READERS:
        assert reader({"policy_evaluation": missing}, POLICY) is None
        assert reader(detail(sector={"would_block": True}), POLICY) is None
        assert reader(detail(sector=positive, sector_concentration=negative), POLICY) is None
        assert reader({**detail(sector=positive),
                       "rc4_policy_evaluation": {"gates": {"sector_concentration": negative}}}, POLICY) is None
        assert reader({"sector_locked": positive}, POLICY) is None


def test_matching_boolean_cannot_reconcile_two_sectors_or_limits():
    native = dict(state="FAIL", would_block=True, sector="ENERGIA", limit=2, open_positions=3,
                  authority="OBSERVATION_ONLY", execute_block=False)
    for reader in READERS:
        assert reader(detail(sector=native), POLICY) is True
        assert reader(detail(sector=native, sector_concentration=dict(native, sector="FINANCIERO")), POLICY) is None
        assert reader(detail(sector=native, sector_concentration=dict(native, limit=3)), POLICY) is None
        other = dict(native, authority="BINDING", execute_block=True)
        assert reader(detail(sector=native, sector_concentration=other), POLICY) is None



@pytest.mark.parametrize("key,field", [("EXPECTANCY","expectancy"),("MARKET_REGIME","regime"),("ECONOMIC_GATE",None)])
@pytest.mark.parametrize("value", ["false", "true", 0, 1, [], None])
def test_malformed_observation_does_not_change_the_denominator(key, field, value):
    payload = {"economics": {"passed": value}} if field is None else detail(**{field: {"would_block": value}})
    for reader in READERS:
        assert reader(payload, key) is None
