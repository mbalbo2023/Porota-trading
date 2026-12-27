"""Synthetic operator, fund-manager, IOL and settlement receipts on a fresh PAPER dataset."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime
from decimal import Decimal
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import bm_exit_supervisor
import bu_instrument_catalog as catalog
from be_paper_engine import PaperStore
from bv_paper_runtime import broker_from_environment
from cg_paper_workspace import artifact_root, read_identity
import rc6_fund_paper_runtime as runtime
from rc6_fund_paper_reconciler import FundReceipt, FundClassEvidence
from rc6_fund_source_quarantine import (
    REDEMPTION_SCHEMA, SETTLEMENT_AUTHORITY_SCHEMA, SETTLEMENT_AUTHORITY_FILE, content_hash,
)
import rc6_paper_admission_gate as gate
import rc6_paper_family_lifecycle as lifecycle
from tests.test_rc6_fund_attested_settlement import (
    ACCOUNT, OPEN, REDEMPTION, SETTLEMENT, END, ALLOCATION, PAYMENT, REQUEST, attestation, states,
)
from tests.test_rc6_fund_source_quarantine import bundle
from tests.test_rc6_iol_native_fund_history import capture, bar

SYMBOL = "FUNDTEST"
RECEIVED = "2026-11-24T12:00:00-03:00"
NAV = "2026-11-20T17:30:00-03:00"  # Monday 23 Nov is not an audited session.
KEY = runtime.PREFIX + OPEN[:10]
AT = datetime.fromisoformat(OPEN)


@pytest.fixture
def case(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000000")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    monkeypatch.setenv("POROTA_BUILD_SHA", "a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b"*40)
    monkeypatch.setattr(gate, "admission_status", lambda **_: (True, ""))
    monkeypatch.setattr(lifecycle, "_now", lambda: OPEN)
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    broker = broker_from_environment(store)
    import cp_contract_evidence_v2_hf6 as contracts
    catalog.init_schema(store)
    contracts.init_schema(store)
    bm_exit_supervisor.init_schema(store)
    facts = bundle()
    facts[1].fields["calendar_date"] = OPEN[:10]
    for i, fact in enumerate(facts):
        row = replace(fact, class_key=SYMBOL, market="BYMA", received_at=RECEIVED,
                      effective_at=NAV, published_at="2026-11-20T19:00:00-03:00",
                      source_kind="FUND_MANAGER_DOCUMENT" if i == 3 else fact.source_kind)
        facts[i] = replace(row, content_sha256=content_hash(row))
    terms = lifecycle.PaperFundTerms(SYMBOL, "FCI", "ARS", "BYMA", "INMEDIATA", "FIXTURE",
        subscription_min="1000", subscription_step="0.01", broker_subscription_min="MINIMUM_FIXTURE",
        broker_subscription_step="STEP_FIXTURE")
    ce = FundClassEvidence(terms, SYMBOL, "REGULATION_FIXTURE", "a"*64, RECEIVED)
    with store.connect() as db:
        catalog.persist(db, {
            "ticker": SYMBOL, "instrument_type": "FCI", "market": "BYMA",
            "currency": "ARS", "settlement": "INMEDIATA", "settlement_source": "PPI_FIELD",
            "description": "Fixture", "last_seen_at": RECEIVED, "run_id": "TEST", "status": "AVAILABLE",
            "capability": "READY_PAPER_FCI_SUBSCRIPTION",
            "raw": {"_discovery_source": "PPI_PRIMARY", "ticker": SYMBOL, "type": "FCI", "market": "BYMA",
                    "currency": "ARS", "settlement": "INMEDIATA",
                    "paper_family_contract_v1": json.loads(json.dumps(asdict(terms), default=str))}})
        db.execute("""CREATE TABLE IF NOT EXISTS candidate_identity_v2(
            ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,
            can_simulate INTEGER,status TEXT,detail TEXT,checked_at TEXT,
            PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")
        db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                   (SYMBOL, "FCI", "BYMA", "ARS", "INMEDIATA", 1, "AVAILABLE", "TEST", RECEIVED))
        db.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (OPEN,))
        db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,'READY','')", (OPEN,))
    history = capture(SYMBOL, "ARS", [bar(datetime.fromisoformat(NAV), "12.45")],
                      datetime.fromisoformat(RECEIVED), description="Synthetic class")
    ref = {"schema": "rc6-iol-family-reference-v1", "source": "IOL_REST", "decision_effect": "OBSERVE_ONLY",
           "real_money_authorized": False, "fci_nav_histories": {SYMBOL: history},
           "fci_asset_references": {SYMBOL: {"asset": SYMBOL, "market": "BCBA", "currency": "ARS",
              "transport": "IOL_REST", "description": "Synthetic class", "observed_at": RECEIVED}},
           "fci_nav_reads": {SYMBOL: {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS",
              "attempted_at": RECEIVED, "state": "BARS_OBSERVED", "response_sha256": history["last_response_sha256"]}}}
    path = tmp_path / "iol_family_reference_latest.json"
    path.write_text(json.dumps(ref))
    mandate = {"schema": runtime.SCHEMA, "release": runtime.release_coordinates(),
               "dataset_id": read_identity(store.path)["dataset_id"], "account_scope_sha256": ACCOUNT,
               "known_at": RECEIVED, "valid_until": "2026-11-24T16:00:00-03:00",
               "channel": {"source": "IOL_OFFICIAL_CHANNEL", "symbol": SYMBOL, "description": "Synthetic class",
                           "cafci_class_id": 99999, "source_sha256": "b"*64, "cutoff_hhmm": "14:30",
                           "redemption_lead_days": 2, "iol_mark_sha256": runtime.digest(history["marks"][NAV[:10]])},
               "facts": [asdict(f) for f in facts], "budget": {"holding_horizon_days": 5,
               "requested_subscription_ars": "1000", "minimum_cash_buffer_ars": "100", "max_fund_exposure_fraction": "0.1"}}
    authorities = {runtime.ENTRY: mandate, SETTLEMENT_AUTHORITY_FILE: {
        "schema": SETTLEMENT_AUTHORITY_SCHEMA, "account_scope_sha256": ACCOUNT,
        "signer_sha256": hashlib.sha256(public).hexdigest()}}
    def trusted_fixture(directory, *, receipt_name):
        assert directory == runtime.operator.OPERATOR_DIR_RUNTIME
        if receipt_name not in authorities:
            raise FileNotFoundError
        return authorities[receipt_name]
    monkeypatch.setattr(runtime.operator, "_root_owned_receipt", trusted_fixture)
    return (store, broker, ce, key, public, []), authorities, path


def test_single_debit_across_concurrent_workers_and_restart(case):
    fund, _, _ = case
    store, broker, *_ = fund
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: runtime.run_tick(store, AT), range(2)))
    assert sum(row["code"] == "FCI_PAPER_SUBSCRIPTION_RECORDED" for row in results) == 1, results
    assert runtime.run_tick(PaperStore(store.path), AT)["code"] == runtime.SETTLEMENT_RECEIPT_REQUIRED
    assert states(store) == ["SUBSCRIBE_REQUESTED"]
    assert broker._cash(OPEN, "ARS") == Decimal("999000")
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    snapshot = portfolio_capacity(broker, "ARS", OPEN, candidate_risk=Decimal("24001"))
    assert snapshot.open_stop_risk == 1000 and not snapshot.admitted


@pytest.mark.parametrize("delay", [1, 2])
def test_signed_allocation_and_t_plus_payment_survive_reopen_and_closed_entry_gate(case, monkeypatch, delay):
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    fund, authorities, _ = case
    store, broker, *_ = fund
    mandate = authorities[runtime.ENTRY]
    mandate["channel"]["redemption_lead_days"] = delay
    fact = runtime.FundSourceFact(**mandate["facts"][0])
    fact.fields["redemption_lead_days"] = str(delay)
    mandate["facts"][0] = asdict(replace(fact, content_sha256=content_hash(fact)))
    assert runtime.run_tick(store, AT)["state"] == "SUBSCRIBE_REQUESTED"
    del authorities[runtime.ENTRY]
    monkeypatch.setattr(gate, "admission_status", lambda **_: (False, "NO_GO"))
    target = artifact_root(store.path) / runtime.SETTLEMENT
    target.parent.mkdir(parents=True, exist_ok=True)

    def advance(at, rows, transitions, payout="0"):
        monkeypatch.setattr(lifecycle, "_now", lambda: at)
        extra = {}
        if transitions == REQUEST:
            extra = {"schema": REDEMPTION_SCHEMA, "redemption_channel": {
                "source": "IOL_OFFICIAL_CHANNEL", "source_sha256": "d"*64,
                "calendar_date": at[:10], "cutoff_hhmm": "14:15", "cafci_class_id": 99999,
                "redemption_lead_days": delay}}
        proof = attestation(fund, rows, transitions, at, lifecycle_id=KEY, payout_ars=payout, **extra)
        target.write_text(json.dumps({"proof": proof, "receipts": [asdict(r) for r in rows]}))
        return runtime.run_tick(PaperStore(store.path), datetime.fromisoformat(at))

    nav_at = OPEN.replace("13:00:00", "17:30:00")
    nav = FundReceipt("e2", "NAV_APPLIED", SYMBOL, "ARS", "FUND_ADMINISTRATOR_NAV",
                      "ADMIN", "a"*64, "2026-11-24T19:00:00-03:00", "2026-11-24T19:01:00-03:00",
                      nav_effective_at=nav_at, nav_per_unit="10")
    allocation = FundReceipt("e3", "SETTLED", SYMBOL, "ARS", "BROKER_FUND_ALLOCATION",
                      "ALLOCATION", "b"*64, "2026-11-25T11:54:00-03:00", "2026-11-25T11:56:00-03:00",
                      nav_effective_at=nav_at, nav_per_unit="10", units="100", explicit_fee="0",
                      nav_reference="ADMIN", cash_amount="1000")
    assert advance(SETTLEMENT, [nav, allocation], ALLOCATION)["state"] == "SETTLED"
    assert lifecycle.fund_risk_snapshot(store, "ARS", SETTLEMENT)["stale"] is False
    assert advance(REDEMPTION, [], REQUEST)["state"] == "REDEEM_REQUESTED"
    assert lifecycle.fund_risk_snapshot(store, "ARS", END.replace("11-27", "11-26"))["stale"] is True
    assert broker._cash(REDEMPTION, "ARS") == 999000

    def pay(at):
        payment = FundReceipt("e5", "REDEEMED", SYMBOL, "ARS", "BROKER_FUND_PAYMENT",
                   "PAY", "c"*64, at[:10]+"T11:50:00-03:00", at[:10]+"T11:51:00-03:00",
                   nav_effective_at="2026-11-25T17:30:00-03:00", nav_per_unit="9.9",
                   units="100", explicit_fee="0", nav_reference="EXIT_NAV", cash_amount="990")
        return advance(at, [payment], PAYMENT, "990")

    t1 = END.replace("11-27", "11-26")
    if delay == 2:
        assert pay(t1)["code"] == "FCI_REDEMPTION_NOT_DUE"
        assert broker._cash(t1, "ARS") == 999000
    paid_at = END if delay == 2 else t1
    assert pay(paid_at)["state"] == "REDEEMED"
    assert broker._cash(paid_at, "ARS") == 999990
    assert states(store) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED", "REDEEM_REQUESTED", "REDEEMED"]
    snapshot = portfolio_capacity(broker, "ARS", paid_at, candidate_risk=Decimal("1"))
    assert snapshot.open_stop_risk == 0 and snapshot.realized_loss_consumed == 10


@pytest.mark.parametrize("fault,expected", [
    ("authority", "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"),
    ("pin", "FCI_RUNTIME_SETTLEMENT_SOURCE_PIN_MISSING"),
    ("release", "FCI_CHANNEL_OR_RELEASE_SCOPE_UNVERIFIED"),
    ("dataset", "FCI_ENTRY_SCOPE_OR_RECEIPT_CHANGED"),
    ("go", "NO_GO"),
    ("hold", "FCI_EXACT_CATALOG_NOT_READY"),
    ("class", "FCI_NATIVE_CLASS_OR_READ_MISMATCH"),
    ("revision", "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"),
    ("nav_late", "FCI_DAILY_NAV_PROVENANCE_INVALID"),
    ("empty", "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"),
    ("cutoff", "FCI_CLASS_CUTOFF_PASSED"),
    ("risk", "FCI_FULL_PRINCIPAL_RISK_LIMIT"),
    ("cash", "FCI_CASH_OR_POSITION_LIMIT"),
    ("fee", "FCI_NONZERO_FEE_NOT_MODELED_IN_LEDGER"),
    ("reserve", "FCI_STRATEGY_LIABILITY_OR_EXPOSURE_LIMIT"),
])
def test_first_guard_never_creates_a_debit(case, monkeypatch, fault, expected):
    fund, authorities, path = case
    store = fund[0]
    ref = json.loads(path.read_text())
    history = ref["fci_nav_histories"][SYMBOL]
    mandate = authorities[runtime.ENTRY]
    if fault == "authority":
        # A document in the writeable market directory cannot grant admission.
        (path.parent / runtime.ENTRY).write_text(json.dumps(authorities.pop(runtime.ENTRY)))
    elif fault == "pin":
        del authorities[SETTLEMENT_AUTHORITY_FILE]
    elif fault == "release":
        monkeypatch.setenv("POROTA_BUILD_SHA", "c"*40)
    elif fault == "dataset":
        mandate["dataset_id"] = "different"
    elif fault == "go":
        monkeypatch.setattr(gate, "admission_status", lambda **_: (False, "NO_GO"))
    elif fault == "hold":
        with store.connect() as db:
            db.execute("UPDATE candidate_identity_v2 SET can_simulate=0")
    elif fault == "class":
        history["cafci_class_id"] = 12345
    elif fault == "revision":
        history["marks"][NAV[:10]]["conflict_known_at"] = RECEIVED
    elif fault == "nav_late":
        history["marks"][NAV[:10]]["known_at"] = SETTLEMENT
    elif fault == "empty":
        history["marks"].clear()
    elif fault == "cutoff":
        instants = iter([OPEN, OPEN, OPEN.replace("13:00", "14:30")])
        monkeypatch.setattr(lifecycle, "_now", lambda: next(instants))
    elif fault == "risk":
        mandate["budget"]["requested_subscription_ars"] = "3000"
    elif fault == "cash":
        mandate["budget"]["minimum_cash_buffer_ars"] = "999001"
    elif fault == "fee":
        fee = runtime.FundSourceFact(**mandate["facts"][2])
        fee.fields["subscription_fee"] = "1"
        mandate["facts"][2] = asdict(replace(fee, content_sha256=content_hash(fee)))
    elif fault == "reserve":
        with store.connect() as db:
            db.execute("""INSERT INTO paper_family_lifecycle VALUES(
                'unposted','FUTUROS','SYNTH','ARS','OPEN',?,'-999000','{}')""", (RECEIVED,))
    path.write_text(json.dumps(ref))
    result = runtime.run_tick(store, AT)
    assert result["code"] == expected, result
    assert result["native_ars"] == 1 and states(store) == []


def test_iol_liquidity_worker_writes_one_bounded_receipt_after_sweep_check(case):
    from tests.test_rc6_iol_caucion_book_runtime import _read_tick
    fund, authorities, _ = case
    store = fund[0]
    del authorities[runtime.ENTRY]
    assert _read_tick(store, AT)["code"] == "SWEEP_WINDOW_NOT_OPEN"
    with store.connect() as db:
        rows = db.execute("SELECT detail FROM paper_events WHERE event_type='FCI_PAPER_TICK'").fetchall()
    assert len(rows) == 1
    report = json.loads(rows[0][0])
    assert report["worker"] == "caucion_cash_sweep" and report["native_ars"] == 1
    assert report["code"] == "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"
    assert states(store) == []


def test_treasury_latest_receipt_uses_legacy_index_and_rejects_other_release(case, monkeypatch):
    from datetime import timedelta
    from rc6_trader_dashboard.projection import Store, Projection
    from rc6_trader_dashboard.views_trading import FCI_TICK_SQL, fund_paper_status, render
    from rc6_trader_dashboard.navigation import DESTINATIONS
    fund, authorities, _ = case
    store = fund[0]
    del authorities[runtime.ENTRY]
    runtime.run_tick(store, AT)
    with store.connect() as db:
        db.execute("UPDATE paper_events SET event_at=? WHERE event_type='FCI_PAPER_TICK'", (OPEN,))
        db.execute("INSERT INTO paper_events VALUES(NULL,?,'PRODUCTION_PAPER','UNRELATED',NULL,'private')", (OPEN,))
    with Store(store.path, now=AT) as reader:
        plan = reader.query("EXPLAIN QUERY PLAN " + FCI_TICK_SQL)
        assert len(plan) == 1 and "SEARCH paper_events USING INDEX idx_rc6_paper_event_type_at_jd" in plan[0]["detail"]
        html = render(Projection(reader), next(d for d in DESTINATIONS if d.key == "trading"), "tesoreria")
        assert "data-fci-paper='FRESH'" in html and "data-fci-state='HOLD'" in html
        assert "data-fci-native='1'" in html and "data-fci-mandates='0'" in html
        assert "13:00:00 ART" in html and "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM" in html and "private" not in html
    with Store(store.path, now=AT + timedelta(minutes=7)) as reader:
        assert "data-fci-paper='STALE'" in fund_paper_status(Projection(reader))
        monkeypatch.setenv("POROTA_BUILD_SHA", "e"*40)
        assert "data-fci-paper='NO_VERIFICADO'" in fund_paper_status(Projection(reader))
    with store.connect() as db:
        db.execute("DROP INDEX idx_rc6_paper_event_type_at_jd")
    with Store(store.path, now=AT) as reader:
        assert "data-fci-paper='NO_VERIFICADO'" in fund_paper_status(Projection(reader))
