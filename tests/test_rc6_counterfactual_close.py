from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from cg_paper_workspace import mark_new_database
import rc6_counterfactual_close as close
from rc6_decision_evidence_report import _canonical_hash, publish
from rc6_counterfactual_learning import read_bounded
from rc6_trader_dashboard.counterfactuals import profile_decisions, profiles
from rc6_trader_dashboard.projection import Projection, Store

UTC = timezone.utc
NOW = datetime(2026, 12, 2, 21, 25, tzinfo=UTC)
FIRST = NOW.replace(hour=14, minute=0)


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        mark_new_database(writer)
        writer.executescript("""
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER,session_state TEXT);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,'MARKET_CLOSED');
            CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,
                payload_sha256 TEXT,payload_json TEXT);
            CREATE INDEX idx_decision_evidence_captured ON decision_evidence_snapshots(captured_at,decision_key);
            CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,net_pnl TEXT,closed_at TEXT);
        """)
        yield path, writer


def add(writer, key, at=FIRST, *, change=None, wrong_hash=False, signed=False):
    stamp = at.isoformat() if isinstance(at, datetime) else at
    data = {"schema": "rc6.decision-inputs.v1", "capture_phase": "NATIVE_DECISION",
            "decision_key": str(key), "captured_at": stamp,
            "decision": {"final_result": "HOLD", "symbol": "GGAL"},
            "quote_used": {"symbol": "GGAL", "currency": "ARS", "asset_class": "ACCIONES",
                           "market": "BYMA", "settlement": "A-24HS", "observed_at": stamp},
            "inputs_used": {"hard_safety": {"real_orders_blocked": True, "market_admission": True},
                            "candidate": {"action": "BUY", "score": ".7", "score_threshold": ".65",
                                          "spread_bps": 90, "max_spread_bps": 200,
                                          "confirmation_count": 8, "required_confirmations": 8}}}
    if signed:
        data.update(signal_at=stamp, decision_at=stamp,
                    runtime=dict(strategy_id="SPOT_MOMENTUM_BASELINE", signal_at=stamp, decision_at=stamp,
                                 clock_mode="NATIVE", real_money_authorized=False,
                                 execution_mode="PRODUCTION_PAPER_SIMULATED"))
        data["decision"].update(action="HOLD", reason="BASELINE_SCORE_THRESHOLD")
        data["inputs_used"]["entry_gate_trace"] = {"first_veto": "BASELINE_SCORE_THRESHOLD"}
    if change:
        change(data)
    if signed:
        from rc6_deferred_profile_capture_contract import defer_at_decision
        defer_at_decision(data)
    writer.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
                   (str(key), stamp, "bad" if wrong_hash else _canonical_hash(data), json.dumps(data)))


def test_full_session_uses_existing_job_and_both_dashboard_panels(source, monkeypatch):
    path, db = source
    import rc6_decision_evidence_report as compatibility_report
    monkeypatch.setattr(compatibility_report, "DEFAULT_ROOT", path.parent / "compatibility")
    for k in range(510):
        add(db, k, FIRST + timedelta(seconds=k), signed=True)
    add(db, "older", "2026-12-02T02:59:59.999999+00:00")
    add(db, "boundary", "2026-12-02T00:00:00-03:00", signed=True)
    add(db, "aux", change=lambda d: d.update(schema="RC6_FUTURE_ATOMIC_PPI_QUOTE_V1"))
    db.commit()
    from rc6_audit_evidence import sqlite_snapshot
    def unexpected(*args, **kwargs):
        pytest.fail("the IOL decision producer attempted a full database copy")
    monkeypatch.setattr(sqlite_snapshot, "readonly_copy", unexpected)
    before = path.read_bytes(), path.with_name(path.name+"-wal").read_bytes()
    report = publish(db_path=path, postclose=True, scheduled=True, source_at=NOW, snapshot_path=path.with_name("missing.json"))
    assert report["counterfactual_closure"]["state"] == "COMPLETE"
    assert report["counterfactual_closure"]["inspected"] == 512
    assert report["counterfactual_closure"]["decisions"] == 511
    assert report["counterfactual_closure"]["auxiliary"] == 1
    assert report["counterfactual_closure"]["release_sha"] == "a"*40
    assert (path.read_bytes(), path.with_name(path.name+"-wal").read_bytes()) == before
    assert not (path.parent / "artifacts" / path.name / "sqlite-read-scratch").exists()
    rows = read_bounded(as_of=NOW, offset=510)
    assert len(rows["decision_rows"]) == 1 and len(rows["rows"]) == 3
    assert rows["total"] == 1533 and rows["counts"]["WOULD_WARN"] == 1022
    assert all(row["original_decision"] == "HOLD" and row["entry_authority"] is False for row in rows["rows"])
    with Store(path, now=NOW) as store:
        p = Projection(store)
        main, counts = profiles(p)
        first = profile_decisions(p)
        assert main.total == sum(counts.values()) == 1533 and first.total == 511
        assert first.rows and all(r["balanced"] == "CANDIDATE_OPEN" for r in first.rows)


def test_manifest_late_input_failure_retry_and_hash_divergence(source, monkeypatch):
    _, db = source
    for i in range(75):
        add(db, f"{i:03d}", signed=True)
    db.commit()
    original = close._insert_result
    def concurrent(out, cid, r, at):
        if r["decision_key"] == "001":
            add(db, "late", signed=True)
            db.commit()
        original(out, cid, r, at)
    monkeypatch.setattr(close, "_insert_result", concurrent)
    first = close.materialize(at=NOW)
    assert first["decisions"] == 75
    assert close.materialize(at=NOW)["daily_admission"] == "ALREADY_PUBLISHED"
    tomorrow = NOW + timedelta(days=1)
    add(db, "today", FIRST+timedelta(days=1), signed=True)
    db.commit()
    def interrupted(out, cid, r, at):
        original(out, cid, r, at)
        if r["decision_key"] == "late":
            raise sqlite3.OperationalError("INTERRUPTED_TEST")
    monkeypatch.setattr(close, "_insert_result", interrupted)
    partial = close.materialize(at=tomorrow)
    assert partial["daily_admission"] == "PARTIAL_RETRY_DUE"
    assert partial["reconciliation_error"]
    after = read_bounded(as_of=tomorrow, session=first["session"])
    assert after["total"] == 225
    monkeypatch.setattr(close, "_insert_result", original)
    retry = close.materialize(at=tomorrow+timedelta(seconds=1))
    assert retry["previous_session"] == {"session":first["session"], "revision":2}
    assert read_bounded(as_of=tomorrow+timedelta(seconds=1),session=first["session"])["total"] == 228
    assert read_bounded(as_of=NOW)["total"] == 225
    db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='different' WHERE decision_key='today'")
    db.commit()
    next_cut = close.materialize(at=NOW+timedelta(days=2))
    assert next_cut["daily_admission"] == "PARTIAL_RETRY_DUE"
    assert "IMMUTABLE_DECISION_DIVERGED" in next_cut["reconciliation_error"]


def test_empty_session_is_measured_and_bad_inputs_have_reasons(source):
    _, db = source
    empty = close.materialize(at=NOW)
    zero = read_bounded(as_of=NOW)
    assert empty["decisions"] == 0 and zero["total"] == 0 and set(zero["counts"].values()) == {0}
    open_time = FIRST+timedelta(days=1)
    when = NOW+timedelta(days=1)
    add(db, "bad-hash",open_time, signed=True, wrong_hash=True)
    add(db, "unknown-identity",open_time,signed=True, change=lambda d: d["quote_used"].update(settlement=""))
    add(db, "future-quote",open_time,signed=True, change=lambda d: d["quote_used"].update(book_at=when.isoformat()))
    add(db, "hard-gate",open_time,signed=True, change=lambda d: d["inputs_used"]["hard_safety"].update(market_admission=False))
    db.commit()
    close.materialize(at=when)
    page = read_bounded(as_of=when)
    assert page["total"] == 12 and page["counts"]["INSUFFICIENT_EVIDENCE"] == 9
    assert page["counts"]["WOULD_REJECT"] == 3
    assert {r["reason"] for r in page["rows"] if r["outcome"] == "INSUFFICIENT_EVIDENCE"} >= {
        "DECISION_HASH_MISMATCH", "CONTRACT_IDENTITY_INCOMPLETE"}
    with pytest.raises(ValueError, match="POSTCLOSE_SESSION_REQUIRED"):
        close.materialize(at=FIRST)
    db.execute("UPDATE observer_state SET real_orders_sent=1")
    db.commit()
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
        close.materialize(at=when)

def test_previous_close_reconciles_late_decision_without_mixing_next_day(source):
    _, db = source
    add(db, "early")
    db.commit()
    first = close.materialize(at=NOW)
    add(db, "late")
    add(db, "today", FIRST + timedelta(days=1))
    db.commit()
    tomorrow = NOW + timedelta(days=1)
    second = close.materialize(at=tomorrow)
    previous = read_bounded(as_of=tomorrow, session=first["session"])
    assert second["decisions"] == 1 and second["previous_session"]["revision"] == 2
    assert previous["decision_total"] == 2 and previous["total"] == 6
    assert read_bounded(as_of=tomorrow)["total"] == 3
    assert read_bounded(as_of=tomorrow, session="2026-11-26")["total"] is None


def test_first_failure_cannot_expose_legacy_counts_as_current(source, monkeypatch):
    _, db = source
    add(db, "closed")
    db.commit()
    monkeypatch.setenv("ALLOW_REAL_ORDERS", "true")
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_SAFETY_CONTRADICTION"):
        close.materialize(at=NOW)
    first = read_bounded(as_of=NOW)
    assert first["total"] is None and first["counts"] == {}


def native_spot_clock(data):
    signal = (FIRST + timedelta(milliseconds=700)).isoformat()
    decision = (FIRST + timedelta(seconds=1)).isoformat()
    data.update(signal_at=signal, decision_at=decision, runtime={
        "strategy_id": "SPOT_MOMENTUM_BASELINE", "clock_mode": "NATIVE",
        "signal_at": signal, "decision_at": decision, "real_money_authorized": False,
        "execution_mode": "PRODUCTION_PAPER_SIMULATED"})


def test_native_spot_uses_signal_and_decision_without_lookahead(source):
    _, db = source
    def change(key):
        def mutate(p):
            native_spot_clock(p)
            if key == "late_book":
                p["quote_used"]["book_at"] = (FIRST + timedelta(seconds=2)).isoformat()
            elif key == "after_signal":
                p["quote_used"]["trade_at"] = (FIRST + timedelta(milliseconds=800)).isoformat()
            elif key == "future_sample":
                p["inputs_used"]["entry_signal_inputs"] = {"price_samples": [{
                    "price": "100", "source_at": FIRST.isoformat(), "received_at": FIRST.isoformat(),
                    "known_at": (FIRST + timedelta(milliseconds=800)).isoformat()}]}
            elif key == "contradiction":
                p["runtime"]["decision_at"] = FIRST.isoformat()
            elif key == "simulated_clock":
                p["runtime"]["clock_mode"] = "EVENT_TIME_SIMULATION_UNVERIFIED"
            elif key == "short_circuit":
                p["inputs_used"] = {"reason_code": "SIGNAL_WARMUP"}
        return mutate
    keys = ("eligible", "late_book", "after_signal", "future_sample", "contradiction",
            "simulated_clock", "short_circuit")
    for key in keys:
        add(db, key, change=change(key), signed=True)
    db.commit()
    close.materialize(at=NOW)
    rows = close.read_page(as_of=NOW, offset=0, limit=20)
    assert rows["counts"]["WOULD_WARN"] == 2
    assert {r["decision_key"]:r["reason"] for r in rows["rows"] if r["profile"] == "CF_AGGRESSIVE_V1"} == {
        "eligible":"PROFILE_ENTRY_CRITERIA_MET", "late_book":"DECISION_QUOTE_AFTER_RECEIPT",
        "after_signal":"DECISION_QUOTE_AFTER_RECEIPT", "contradiction":"DECISION_NATIVE_CLOCK_MISMATCH",
        "future_sample":"DECISION_INPUT_AFTER_SIGNAL",
        "simulated_clock":"DECISION_INPUT_AFTER_CAPTURE", "short_circuit":"CANDIDATE_EVIDENCE_MISSING"}


def test_previous_rules_remain_visible_and_next_closure_recomputes_last_session(source, monkeypatch):
    path, db = source
    add(db, "legacy", change=native_spot_clock, signed=True)
    db.commit()
    with monkeypatch.context() as old:
        old.setattr(close, "RULES", close.PREVIOUS_RULES)
        original = close.materialize(at=NOW)
    assert read_bounded(as_of=NOW)["state"] == "NO_VERIFICADO"
    tomorrow = NOW + timedelta(days=1)
    close.materialize(at=tomorrow)
    revised = close.read_page(as_of=tomorrow, session=NOW.date().isoformat(), offset=0)
    assert revised["rules"] == close.RULES and revised["manifest"] == original["manifest"]
    with closing(sqlite3.connect(close._reports(path,None)/close.DB_NAME)) as ledger:
        old = ledger.execute("SELECT manifest FROM closures WHERE rules=?",(close.PREVIOUS_RULES,)).fetchone()
        assert old == (original["manifest"],)


def test_new_rules_cannot_publish_a_changed_original_hash(source, monkeypatch):
    _, db = source
    add(db, "original", change=native_spot_clock, signed=True)
    db.commit()
    with monkeypatch.context() as old:
        old.setattr(close, "RULES", close.PREVIOUS_RULES)
        close.materialize(at=NOW)
    db.execute("DELETE FROM decision_evidence_snapshots WHERE decision_key='original'")
    add(db, "original", change=lambda payload: payload["decision"].update(final_result="BLOCKED"), signed=True)
    db.commit()
    later = NOW+timedelta(days=1)
    result = close.materialize(at=later)
    assert result["daily_admission"] == "PARTIAL_RETRY_DUE"
    assert "IMMUTABLE_DECISION_DIVERGED" in result["reconciliation_error"]


def test_scalping_identity_binds_the_exact_old_contract_and_preserves_future_quote_rejection(source):
    from rc6_dynamic_universe.common import digest
    from rc6_native_entry_evidence import native_entry_snapshot
    _, db = source
    config = {"strategy_id": "SCALPING_BASELINE", "strategy_version":"V2", "configuration_fingerprint":"fixture"}
    for symbol, variant in (("AAA","old"), ("BBB","wrong_key"), ("CCC","new"), ("DDD","future_quote"),
                            ("EEE", "wrong_contract_with_symbol")):
        signal=(FIRST+timedelta(seconds=1)).isoformat()
        stamp=FIRST.isoformat() if variant!="future_quote" else (FIRST+timedelta(seconds=2)).isoformat()
        five=(symbol,"ACCIONES","BYMA","ARS","A-24HS")
        quote=dict(zip(("symbol","asset_class","market","currency","settlement"),five))
        quote.update(observed_at=stamp,book_at=stamp)
        key=f"scalping-native:{digest(five)}:{signal}:{stamp}"
        if variant=="wrong_key":
            key="scalping-native:unrelated"
        data=native_entry_snapshot(decision_key=key,quote=quote,action="HOLD",score=".4",reason="LOW",
            signal_at=signal,decision_at=signal,entry_signal_inputs={},**config)
        assert data["decision"]["symbol"]==symbol
        if variant in {"old","wrong_key"}:
            del data["decision"]["symbol"]
        if variant == "wrong_contract_with_symbol":
            data["quote_used"]["settlement"] = "A-CI"
        db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
                   (key,stamp,_canonical_hash(data),json.dumps(data)))
    db.commit()
    close.materialize(at=NOW)
    rows=close.read_page(as_of=NOW,offset=0)
    assert rows["counts"]["INSUFFICIENT_EVIDENCE"]==15
    from collections import Counter
    assert Counter(r["reason"] for r in rows["rows"])=={
        "COUNTERFACTUAL_CAPTURE_NOT_CURRENT":6, "CONTRACT_IDENTITY_INCOMPLETE":6,
        "DECISION_INPUT_AFTER_DECISION":3}


def test_independent_conservative_policy_exact_variant_and_revision_pagination(source):
    _, db = source

    def variant(payload):
        payload["quote_used"].update(settlement="A-CI")
        payload["inputs_used"]["candidate"].update(score=".85", confirmation_count=9)

    for key in range(12):
        add(db, str(key).zfill(2), change=variant if key % 2 == 0 else None, signed=True)
    db.commit()
    first = close.materialize(at=NOW)
    result = read_bounded(as_of=NOW, offset=0, limit=10)
    next_page = read_bounded(as_of=NOW, offset=10, limit=10)
    assert len(result["decision_rows"]) == 10 and len(next_page["decision_rows"]) == 2
    assert {row["decision_key"] for row in result["decision_rows"]}.isdisjoint(
        row["decision_key"] for row in next_page["decision_rows"])
    eligible, hold = result["decision_rows"][:2]
    assert eligible["factual_decision"] == hold["factual_decision"] == "HOLD"
    assert eligible["conservative"] == eligible["aggressive"] == "CANDIDATE_OPEN"
    assert hold["conservative"] == "HOLD" and hold["aggressive"] == "CANDIDATE_OPEN"
    assert eligible["conservative_policy"] == "CF_CONSERVATIVE_V1"
    conservative = eligible["conservative_evidence"]
    assert conservative["thresholds"] == {"score": "0.8125", "max_spread_bps": "160.0", "required_confirmations": 9}
    assert conservative["policy"]["derived_from"] == "CF_AGGRESSIVE_V1"
    assert len(conservative["policy"]["policy_sha256"]) == 64
    assert eligible["source_hash"] != hold["source_hash"] and eligible["entry_authority"] is False
    ci = read_bounded(as_of=NOW, filters={"symbol": "GGAL", "settlement": "A-CI"})
    assert ci["decision_total"] == 6 and ci["total"] == 18
    assert {row["settlement"] for row in ci["decision_rows"]} == {"A-CI"}
    add(db, "late", FIRST + timedelta(seconds=4), signed=True)
    db.commit()
    assert close.materialize(at=NOW)["daily_admission"] == "ALREADY_PUBLISHED"
    tomorrow = NOW+timedelta(days=1)
    assert close.materialize(at=tomorrow)["previous_session"]["revision"] == 2
    pinned = read_bounded(as_of=tomorrow, session=first["session"], rules=first["rules"], revision=1)
    assert pinned["decision_total"] == 12 and pinned["decision_rows"][0]["decision_key"] == "00"
    assert read_bounded(as_of=tomorrow,session=first["session"])["decision_rows"][0]["decision_key"] == "late"


def test_learning_rerun_rejects_policy_change_under_published_version(source, monkeypatch):
    _, db = source
    add(db, "first",signed=True)
    db.commit()
    close.materialize(at=NOW)
    before = read_bounded(as_of=NOW)["decision_rows"][0]["conservative_evidence"]["policy"]
    producer = close.policy_parameters
    monkeypatch.setattr(close, "policy_parameters", lambda name: producer(name) | {"confirmation_delta": 42})
    with pytest.raises(ValueError, match="LEARNING_POLICY_VERSION_DIVERGED"):
        close.materialize(at=NOW + timedelta(days=1))
    after = read_bounded(as_of=NOW + timedelta(days=1),session=NOW.date().isoformat())
    assert after["revision"] == 1 and after["decision_rows"][0]["conservative_evidence"]["policy"] == before


def test_closed_day_republishes_frozen_last_session_under_new_rules_at_actual_known_time(source, monkeypatch):
    path, db = source
    friday = datetime(2026, 12, 4, 17, 0, tzinfo=UTC)
    closed = friday.replace(hour=21, minute=25)
    holiday = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)
    assert close.latest_complete_session(holiday).isoformat() == "2026-12-04"
    add(db, "friday", friday, signed=True)
    db.commit()
    original = close.materialize(at=closed)
    monkeypatch.setattr(close, "_writer", lambda *a: pytest.fail("holiday write"))
    with pytest.raises(ValueError, match="POSTCLOSE_SESSION_REQUIRED|POSTCLOSE_SCHEDULE_NOT_DUE"):
        close.materialize(at=holiday, session=close.latest_complete_session(holiday))
    after = close.read_page(as_of=holiday, offset=0)
    assert after["manifest"] == original["manifest"] and after["revision"] == original["revision"]
    assert after["decision_rows"][0]["source_hash"]


def test_session_budget_preserves_last_committed_generation(source, monkeypatch):
    _, db = source
    add(db, "first")
    db.commit()
    first = close.materialize(at=NOW)
    tomorrow=NOW+timedelta(days=1)
    add(db, "second",FIRST+timedelta(days=1))
    add(db, "third",FIRST+timedelta(days=1))
    db.commit()
    monkeypatch.setattr(close, "MAX_SESSION_DECISIONS", 1)
    with pytest.raises(ValueError, match="DECISION_SESSION_READ_BUDGET"):
        close.materialize(at=tomorrow)
    page = close.read_page(as_of=tomorrow, session=first["session"], offset=0)
    assert page["manifest"] == first["manifest"] and page["decision_total"] == 1


def test_specialized_native_clocks_do_not_turn_causal_signals_into_late_quotes(source):
    """#73: debt and option signals followed capture, but preceded the decision."""
    _, db = source
    from rc6_fixed_income_paper_model import STRATEGY_IDS
    from rc6_option_paper_strategy import STRATEGY_ID
    cases = [(f, s) for f, s in STRATEGY_IDS.items()]
    cases += [(f, "FI_EVIDENCE_GATED_PAPER_V1") for f in STRATEGY_IDS]
    cases += [("OPCIONES", STRATEGY_ID), ("OPCIONES", "OPTION_EVIDENCE_GATED_PAPER_V1")]

    def change(family, strategy, fault=None):
        def prepare(payload):
            native_spot_clock(payload)
            q, rt = payload["quote_used"], payload["runtime"]
            q["asset_class"] = family
            rt["strategy_id"] = strategy
            if fault == "future":
                q["book_at"] = (FIRST + timedelta(microseconds=1)).isoformat()
            if fault == "contradiction":
                rt["decision_at"] = FIRST.isoformat()
            if fault == "unverified":
                rt["clock_mode"] = "EVENT_TIME_SIMULATION_UNVERIFIED"
        return prepare

    expected = {}
    for family, strategy in cases:
        key = family + "-" + strategy
        add(db, key, change=change(family, strategy))
        expected[key] = "ENTRY_PROFILE_FAMILY_NOT_APPLICABLE"
    for fault, reason in (("future", "DECISION_QUOTE_AFTER_RECEIPT"),
                          ("contradiction", "DECISION_NATIVE_CLOCK_MISMATCH"),
                          ("unverified", "DECISION_INPUT_AFTER_CAPTURE")):
        add(db, fault, change=change("BONOS", STRATEGY_IDS["BONOS"], fault))
        expected[fault] = reason
    add(db, "wrong-family", change=change("BONOS", STRATEGY_IDS["LETRAS"]))
    expected["wrong-family"] = "DECISION_INPUT_AFTER_CAPTURE"
    db.commit()
    close.materialize(at=NOW)
    view = close.read_page(as_of=NOW, offset=0, limit=50)
    assert view["counts"]["INSUFFICIENT_EVIDENCE"] == 3 * len(expected)
    assert {r["decision_key"]: r["reason"] for r in view["rows"]} == expected


def test_expired_manifest_clock_does_not_interrupt_later_profile_processing(source, monkeypatch):
    from types import SimpleNamespace

    _, db = source
    for i in range(130):
        add(db, f"{i:03d}")
    db.commit()
    clock = [0.0]
    monkeypatch.setattr(close, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    insert = close._insert_result
    identity = close.identity_from_connection
    observed = []

    def delayed_projection(*args):
        result = insert(*args)
        clock[0] = 21.0  # More than the old manifest's leaked absolute deadline.
        return result

    def identity_probe(read):
        if clock[0]:
            observed.append(read.execute("""WITH RECURSIVE n(x) AS
                   (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<2048)
                   SELECT SUM(x) FROM n""").fetchone()[0])
        return identity(read)

    monkeypatch.setattr(close, "_insert_result", delayed_projection)
    monkeypatch.setattr(close, "identity_from_connection", identity_probe)
    result = close.materialize(at=NOW)
    assert result["decisions"] == result["inspected"] == 130
    assert observed and all(x == 2048*2049//2 for x in observed)


def test_manifest_budget_is_shared_and_clears_handler_before_further_work(monkeypatch):
    from types import SimpleNamespace

    clock = [0.0]
    monkeypatch.setattr(close, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    query = """WITH RECURSIVE n(x) AS
        (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<2048) SELECT SUM(x) FROM n"""
    with closing(sqlite3.connect(":memory:")) as read:
        budget = close._ReadBudget(read, 75)
        budget.start_manifest()
        with budget.reading("SOURCE_MANIFEST_CLOCKS"):
            clock[0] = 12
            assert read.execute("SELECT 1").fetchone()[0] == 1
        clock[0] = 18  # Digest/parse work spends the same manifest wall allowance.
        assert read.execute(query).fetchone()[0] == 2048*2049//2
        with pytest.raises(close.CloseBudgetError, match="DECISION_SESSION_READ_BUDGET") as fail:
            with budget.reading("SOURCE_MANIFEST_HASHES"):
                clock[0] = 21
                read.execute(query).fetchone()
        assert fail.value.failure_phase == "SOURCE_MANIFEST_HASHES"
        assert read.execute(query).fetchone()[0] == 2048*2049//2
        with budget.reading("SOURCE_IDENTITY_RECHECK"):
            assert read.execute(query).fetchone()[0] == 2048*2049//2
        with pytest.raises(close.CloseBudgetError, match="DECISION_SESSION_READ_BUDGET"):
            with budget.reading("SOURCE_MANIFEST_CLOCKS"):
                pytest.fail("A second manifest batch must not renew its deadline")
        with pytest.raises(close.CloseBudgetError, match="DECISION_SESSION_READ_BUDGET") as query_failure:
            with budget.reading("SOURCE_FACTUAL_FOLLOWUP"):
                clock[0] = 42
                read.execute(query).fetchone()
        assert query_failure.value.failure_phase == "SOURCE_FACTUAL_FOLLOWUP"
        clock[0] = 75
        with pytest.raises(close.CloseBudgetError, match="COUNTERFACTUAL_PROCESSING_TIME_BUDGET"):
            with budget.reading("SOURCE_IDENTITY_RECHECK"):
                pytest.fail("No phase may renew the overall deadline")


def test_processing_deadline_blocks_new_generation_and_retains_prior_evidence(source, monkeypatch):
    from types import SimpleNamespace

    _, db = source
    add(db, "first")
    db.commit()
    first = close.materialize(at=NOW)
    add(db, "second", FIRST+timedelta(days=1))
    db.commit()
    clock = [0.0]
    monkeypatch.setattr(close, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    insert = close._insert_result

    def delayed_projection(*args):
        result = insert(*args)
        clock[0] = close.MAX_CLOSE_WALL_SECONDS + 1
        return result

    monkeypatch.setattr(close, "_insert_result", delayed_projection)
    with pytest.raises(close.CloseBudgetError, match="COUNTERFACTUAL_PROCESSING_TIME_BUDGET") as failure:
        close.materialize(at=NOW+timedelta(days=1))
    assert failure.value.failure_phase in close.COUNTERFACTUAL_FAILURE_PHASES
    after = close.read_page(as_of=NOW+timedelta(days=1), session=first["session"], offset=0)
    assert after["manifest"] == first["manifest"] and after["revision"] == first["revision"]
    assert after["total"] == 3 and "COUNTERFACTUAL_PROCESSING_TIME_BUDGET" in after["reason"]


def test_covering_clock_pass_exactly_matches_original_manifest_digest(source):
    from hashlib import sha256

    path, db = source
    for k in range(130):
        add(db, f"inside-{k:03d}", FIRST + timedelta(seconds=k))
    for key, stamp in [
        ("outside-before", "2026-12-02T02:59:59.999999+00:00"),
        ("outside-after", "2026-12-03T00:00:00-03:00"),
        ("exact-start", "2026-12-02T00:00:00-03:00"),
        ("utc-start", "2026-12-02T03:00:00+00:00"),
        ("outside-offset", "2026-12-02T00:00:00+03:00"),
    ]:
        add(db, key, stamp)
    db.commit()
    day = NOW.astimezone(close.ART).date()
    envelope = ((day-timedelta(days=1)).isoformat(), (day+timedelta(days=2)).isoformat())
    digest = sha256()
    count = 0
    original = """SELECT decision_key,captured_at,payload_sha256 FROM decision_evidence_snapshots
                  INDEXED BY idx_decision_evidence_captured WHERE captured_at>=? AND captured_at<?
                  ORDER BY captured_at,decision_key"""
    with close.source_reader(path) as read:
        plan = read.execute("EXPLAIN QUERY PLAN "+original, envelope).fetchone()[3]
        clock_sql = original.replace("decision_key,captured_at,payload_sha256", "decision_key,captured_at")
        clock_plan = read.execute("EXPLAIN QUERY PLAN "+clock_sql, envelope).fetchone()[3]
        assert "COVERING INDEX" not in plan and "COVERING INDEX" in clock_plan
        for key, clock, fingerprint in read.execute(original, envelope):
            if close._clock(clock).astimezone(close.ART).date() == day:
                digest.update(json.dumps([key, clock, fingerprint], separators=(",", ":")).encode()+b"\n")
                count += 1
    result = close.materialize(at=NOW)
    assert result["manifest"] == digest.hexdigest()
    assert result["inspected"] == count == 132


def test_factual_followup_does_not_persist_interrupted_query_as_unverified(source):
    path, db = source
    db.commit()
    payload = {"quote_used": {"symbol":"GGAL", "asset_class":"ACCIONES", "market":"BYMA",
                              "currency":"ARS", "settlement":"A-24HS"},
               "decision":{"final_result":"OPENED_SIMULATED"}, "decision_key":"k",
               "decision_at":FIRST.isoformat(), "runtime":{"strategy_id":"SPOT_MOMENTUM_BASELINE"}}
    with close.source_reader(path) as read:
        read.set_progress_handler(lambda: 1, 1)
        with pytest.raises(sqlite3.OperationalError) as failed:
            close.factual_followup(read, payload, NOW, strict_interrupt=True)
        assert failed.value.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT
        read.set_progress_handler(None, 0)
        read.set_progress_handler(lambda: 1, 1)
        assert close.factual_followup(read, payload, NOW) == {"state":"PAPER_ADMISSION_UNVERIFIED"}
        read.set_progress_handler(None, 0)


def test_output_interrupt_auto_rollback_preserves_typed_failure_and_old_cut(source, monkeypatch):
    from types import SimpleNamespace

    path, db = source
    add(db, "old")
    db.commit()
    first = close.materialize(at=NOW)
    tomorrow = NOW + timedelta(days=1)
    add(db, "new", FIRST+timedelta(days=1))
    db.commit()
    clock = [0.0]
    monkeypatch.setattr(close, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    run = close._run

    def interrupt_previous(source, out, at, day, deadline):
        if day == NOW.astimezone(close.ART).date():
            out.execute("CREATE TEMP TABLE synthetic_interrupt(n)")
            clock[0] = close.MAX_CLOSE_WALL_SECONDS + 1
            # An interrupted SQLite INSERT automatically rolls back the
            # transaction, including both current and previous savepoints.
            out.execute("""INSERT INTO synthetic_interrupt WITH RECURSIVE n(x) AS
                   (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<2048) SELECT x FROM n""")
        return run(source, out, at, day, deadline)

    monkeypatch.setattr(close, "_run", interrupt_previous)
    with pytest.raises(close.CloseBudgetError, match="COUNTERFACTUAL_PROCESSING_TIME_BUDGET") as failure:
        close.materialize(at=tomorrow)
    assert failure.value.failure_phase == "PUBLICATION"
    assert failure.value.__cause__.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT
    with closing(sqlite3.connect(close._reports(path,None)/close.DB_NAME)) as ledger:
        assert ledger.execute("SELECT session,revision,manifest FROM closures WHERE session>=?",(first["session"],)).fetchall() == [
                    (first["session"],first["revision"],first["manifest"])]
        assert ledger.execute("SELECT error FROM attempts").fetchone()[0] == "COUNTERFACTUAL_PROCESSING_TIME_BUDGET"

@pytest.mark.parametrize("at", [
    datetime(2026, 12, 26, 21, 23, tzinfo=UTC),  # Saturday
    datetime(2026, 12, 24, 21, 23, tzinfo=UTC),  # limited/no normal rueda
    datetime(2026, 12, 25, 21, 23, tzinfo=UTC),  # holiday
    datetime(2026, 12, 28, 16, 0, tzinfo=UTC),   # market open
    datetime(2026, 12, 28, 21, 30, tzinfo=UTC),  # window ended
])
def test_scheduled_close_parks_before_writer_outside_actual_slot(source, monkeypatch, at):
    monkeypatch.setattr(close, "_writer", lambda *a: pytest.fail("NOT_DUE touched CF writer"))
    with pytest.raises(ValueError, match="POSTCLOSE_SESSION_REQUIRED|POSTCLOSE_SCHEDULE_NOT_DUE"):
        close.materialize(at=at, scheduled=True)


def test_scheduled_close_durable_once_per_day_and_prior_actual_rueda_after_holidays(source, monkeypatch):
    path, db = source
    monday = datetime(2026, 12, 28, 21, 24, tzinfo=UTC)
    add(db, "wed_missed", datetime(2026, 12, 23, 14, tzinfo=UTC))
    add(db, "mon_capture", datetime(2026, 12, 28, 14, tzinfo=UTC))
    db.commit()
    first = close.materialize(at=monday, scheduled=True)
    assert first["daily_admission"] == "PUBLISHED" and first["decisions"] == 1
    assert first["previous_session"] == {"session": "2026-12-23", "revision": 1}
    assert read_bounded(as_of=monday, session="2026-12-23")["decision_total"] == 1
    add(db, "late_mon", datetime(2026, 12, 28, 15, tzinfo=UTC))
    db.commit()
    original = close._run
    monkeypatch.setattr(close, "_run", lambda *a: pytest.fail("completed daily CF was recomputed"))
    again = close.materialize(at=monday + timedelta(minutes=1), scheduled=True)
    assert again["daily_admission"] == "ALREADY_PUBLISHED"
    assert (again["manifest"], again["revision"], again["completed_at"]) == (
        first["manifest"], first["revision"], first["completed_at"])
    assert again["previous_session"] == first["previous_session"]
    db.execute("UPDATE observer_state SET real_orders_sent=1")
    db.commit()
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
        close.materialize(at=monday + timedelta(minutes=2), scheduled=True)
    db.execute("UPDATE observer_state SET real_orders_sent=0")
    db.commit()
    from uuid import uuid4
    previous_dataset = db.execute("SELECT dataset_id FROM paper_workspace").fetchone()[0]
    db.execute("UPDATE paper_workspace SET dataset_id=?", (str(uuid4()),))
    db.commit()
    with pytest.raises(ValueError, match="PAPER_SOURCE_REPLACED"):
        close.materialize(at=monday + timedelta(minutes=2), scheduled=True)
    db.execute("UPDATE paper_workspace SET dataset_id=?", (previous_dataset,))
    db.commit()
    monkeypatch.setattr(close, "_run", original)
    tuesday = monday + timedelta(days=1)
    resumed = close.materialize(at=tuesday, scheduled=True)
    assert resumed["daily_admission"] == "PUBLISHED"
    assert resumed["previous_session"] == {"session": "2026-12-28", "revision": 2}
    assert read_bounded(as_of=tuesday, session="2026-12-28")["decision_total"] == 2


@pytest.mark.parametrize("guard", ["environment", "state", "orders"])
def test_invalid_postclose_admission_never_initializes_learning_store(source, monkeypatch, guard):
    path, db = source
    target = close._reports(path, None) / close.DB_NAME
    assert not target.exists()
    if guard == "environment":
        monkeypatch.setenv("ALLOW_REAL_ORDERS", "true")
        reason = "POSTCLOSE_PAPER_SAFETY_CONTRADICTION"
    else:
        db.execute("UPDATE observer_state SET session_state='OPEN'" if guard == "state"
                   else "UPDATE observer_state SET real_orders_sent=1")
        db.commit()
        reason = "POSTCLOSE_PAPER_STATE_UNVERIFIED"
    with pytest.raises(ValueError, match=reason):
        close.materialize(at=NOW)
    assert not target.exists()


def test_revoked_paper_guard_before_commit_rejects_completed_cut(source, monkeypatch):
    path, db = source
    add(db, "first", signed=True)
    db.commit()
    first = close.materialize(at=NOW)
    tomorrow = NOW + timedelta(days=1)
    add(db, "second", FIRST + timedelta(days=1), signed=True)
    db.commit()
    # Prior-session reconciliation is the last expensive source step. A
    # guard change after both cuts are prepared must invalidate the whole
    # transaction rather than emit a durable new daily receipt.
    original = close._run
    def revoked(source_path, out, at, day, deadline):
        cut = original(source_path, out, at, day, deadline)
        if day == NOW.astimezone(close.ART).date():
            db.execute("UPDATE observer_state SET real_orders_sent=1")
            db.commit()
        return cut
    monkeypatch.setattr(close, "_run", revoked)
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
        close.materialize(at=tomorrow)
    with closing(sqlite3.connect(close._reports(path, None) / close.DB_NAME)) as ledger:
        assert ledger.execute("SELECT session FROM scheduled_daily_receipts").fetchall() == [(first["session"],)]
        assert ledger.execute("SELECT session,revision,manifest FROM closures WHERE session>=?", (first["session"],)).fetchall() == [
            (first["session"], first["revision"], first["manifest"])]


def carry_schema(db):
    db.executescript("""
        CREATE TABLE paper_spot_carry(paper_id TEXT PRIMARY KEY,evaluated_at TEXT NOT NULL,
            decision TEXT NOT NULL,resume_at TEXT,deadline_at TEXT,reference_net TEXT,receipt_json TEXT NOT NULL);
        CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_at TEXT NOT NULL,source TEXT NOT NULL,
            event_type TEXT NOT NULL,paper_id TEXT,detail TEXT NOT NULL);
        CREATE INDEX idx_rc6_paper_event_type_at_jd ON paper_events(event_type,julianday(event_at));
        ALTER TABLE paper_positions ADD source TEXT;
        ALTER TABLE paper_positions ADD symbol TEXT;
        ALTER TABLE paper_positions ADD asset_class TEXT;
        ALTER TABLE paper_positions ADD market TEXT;
        ALTER TABLE paper_positions ADD currency TEXT;
        ALTER TABLE paper_positions ADD settlement TEXT;
        ALTER TABLE paper_positions ADD opened_at TEXT;
        ALTER TABLE paper_positions ADD entry_price TEXT;
    """)


def add_carry(db, key, *, legacy=False, change=None, scenario_nets=("0", "20")):
    from decimal import Decimal as D
    evaluated = NOW.replace(hour=19, minute=50).isoformat()
    identity = dict(paper_id=key, symbol="GGAL", asset_class="ACCIONES", market="BYMA",
                    currency="ARS", settlement="A-24HS", opened_at=FIRST.isoformat(), entry_price="100")
    receipt = dict(schema="rc6.paper-spot-carry.v1", policy="RISK_CHECKED_NEXT_SESSION",
                   identity=identity, quantity="1", evaluated_at=evaluated, decision="CARRY",
                   reason="QUALIFIED", resume_at="2026-12-03T10:30:00-03:00",
                   deadline_at="2026-12-03T11:30:00-03:00", book_at=evaluated,
                   reference_net="1", immediate_exit_net="2",
                   modeled_gap_net_mean=str(sum(map(D, scenario_nets))/len(scenario_nets)),
                   gap_downside=str(max(D(0), D(1)-min(map(D,scenario_nets)))),
                   gap_pairs=[[2*i+1,2*i+2,"0.01"] for i in range(len(scenario_nets))])
    receipt["net_advantage_after_stress"] = str(D(receipt["modeled_gap_net_mean"])-D(2)-D(receipt["gap_downside"]))
    if legacy:
        receipt["gap_sensitivity"] = {"mode":"SHADOW", "decision":"EXIT"}
    else:
        receipt["gap_inputs"] = dict(schema="rc6.carry-gap-inputs.v1", observed_sessions=len(scenario_nets),
                                     scenario_nets=list(scenario_nets))
    if change:
        change(receipt)
    payload = json.dumps(receipt, sort_keys=True, separators=(",",":"))
    db.execute("INSERT INTO paper_positions(paper_id,source,symbol,asset_class,market,currency,settlement,opened_at,entry_price) VALUES(?,?,?,?,?,?,?,?,?)",
               (key, "PRODUCTION_PAPER", *(identity[k] for k in ("symbol","asset_class","market","currency","settlement","opened_at","entry_price"))))
    db.execute("INSERT INTO paper_spot_carry VALUES(?,?,?,?,?,?,?)",
               (key, receipt["evaluated_at"], receipt["decision"],receipt["resume_at"],receipt["deadline_at"],receipt["reference_net"],payload))
    db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
               (receipt["evaluated_at"],"PRODUCTION_PAPER","PAPER_SPOT_CARRY",key,payload))
    db.commit()


def carry_learning(path):
    with closing(sqlite3.connect(close._reports(path,None)/close.DB_NAME)) as db:
        return db.execute("SELECT paper_id,source_hash,result_json,published_at FROM carry_gap_evaluations ORDER BY paper_id").fetchall()


def test_carry_postclose_materializes_only_current_inputs_and_preserves_source(source):
    path, db = source
    carry_schema(db)
    add_carry(db, "dependency")
    add_carry(db, "single", scenario_nets=("20",))
    add_carry(db, "legacy", legacy=True)
    add_carry(db, "rejected", scenario_nets=("20","30"),
              change=lambda receipt: receipt.update(decision="EXIT",reason="CARRY_CASH_OR_EXPOSURE"))
    add_carry(db, "early", change=lambda receipt: receipt.pop("gap_inputs"))
    before = db.execute("SELECT * FROM paper_spot_carry ORDER BY paper_id").fetchall()
    published = close.materialize(at=NOW)
    assert published["daily_admission"] == "PUBLISHED"
    rows = carry_learning(path)
    from hashlib import sha256
    with closing(sqlite3.connect(close._reports(path,None)/close.DB_NAME)) as ledger:
        for key, raw, hashed in ledger.execute("SELECT paper_id,source_receipt_json,source_hash FROM carry_gap_evaluations"):
            assert raw == db.execute("SELECT receipt_json FROM paper_spot_carry WHERE paper_id=?",(key,)).fetchone()[0]
            assert sha256(raw.encode()).hexdigest() == hashed
    assert [r[0] for r in rows] == ["dependency","rejected","single"]
    dependency, rejected, single = [json.loads(r[2]) for r in rows]
    assert rejected["decision"] == "CARRY" and rejected["paper_decision"] == "EXIT"
    assert dependency["decision"] == "EXIT"
    assert dependency["leave_one_session_out_min_net"] == "0"
    assert dependency["leave_one_session_out_min_advantage"] == "-3"
    assert single["decision"] == "NO_VERIFICADO"
    assert single["flat_gap_minus_immediate"] == "-1"
    assert all(r["decision_effect"]=="OBSERVE_ONLY" for r in (dependency,rejected,single))
    assert db.execute("SELECT * FROM paper_spot_carry ORDER BY paper_id").fetchall() == before
    assert close.materialize(at=NOW + timedelta(minutes=1))["daily_admission"] == "ALREADY_PUBLISHED"
    assert carry_learning(path) == rows


@pytest.mark.parametrize("mutant", ["event", "duplicate", "future", "decimal", "exponent", "identity", "stress"])
def test_carry_postclose_new_input_divergence_blocks_publication(source, mutant):
    path, db = source
    carry_schema(db)
    def change(receipt):
        if mutant == "future":
            receipt["book_at"] = (NOW+timedelta(minutes=1)).isoformat()
        if mutant == "decimal":
            receipt["gap_inputs"]["scenario_nets"][0] = "NaN"
        if mutant == "exponent":
            receipt["gap_inputs"]["scenario_nets"][0] = "1e99999999999999999999999999999"
        if mutant == "stress":
            receipt["gap_downside"] = "-1"
    add_carry(db, "source", change=change)
    if mutant == "event":
        db.execute("UPDATE paper_events SET detail='{}' WHERE paper_id='source'")
    if mutant == "duplicate":
        db.execute("INSERT INTO paper_events SELECT NULL,event_at,source,event_type,paper_id,detail FROM paper_events")
    if mutant == "identity":
        db.execute("UPDATE paper_positions SET symbol='OTHER' WHERE paper_id='source'")
    db.commit()
    with pytest.raises(ValueError, match="CARRY_"):
        close.materialize(at=NOW)
    assert carry_learning(path) == []
    with closing(sqlite3.connect(close._reports(path,None)/close.DB_NAME)) as ledger:
        assert ledger.execute("SELECT count(*) FROM scheduled_daily_receipts").fetchone()[0] == 0


@pytest.mark.parametrize("mutation", ["delete", "rewrite"])
def test_carry_late_reconciliation_never_rewrites_published_result(source, mutation):
    path,db = source
    carry_schema(db)
    add_carry(db,"dependency")
    close.materialize(at=NOW)
    first = carry_learning(path)
    if mutation == "delete":
        db.execute("DELETE FROM paper_spot_carry WHERE paper_id='dependency'")
        db.execute("DELETE FROM paper_events WHERE paper_id='dependency'")
    else:
        db.execute("UPDATE paper_spot_carry SET receipt_json=replace(receipt_json,?,?)", ('"reason":"QUALIFIED"','"reason":"CHANGED"'))
        db.execute("UPDATE paper_events SET detail=(SELECT receipt_json FROM paper_spot_carry WHERE paper_id='dependency')")
    db.commit()
    tomorrow = close.materialize(at=NOW+timedelta(days=1))
    assert tomorrow["daily_admission"] == "PARTIAL_RETRY_DUE"
    assert "CARRY_" in tomorrow["reconciliation_error"]
    assert carry_learning(path) == first


def test_carry_capture_budget_marks_unverified_without_counterfactual(source):
    path, db = source
    carry_schema(db)
    add_carry(db, "budget", change=lambda data: data.update(gap_inputs=dict(
        schema="rc6.carry-gap-inputs.v1",observed_sessions=2,reason="CARRY_GAP_INPUT_BUDGET_EXCEEDED")))
    assert close.materialize(at=NOW)["daily_admission"] == "PUBLISHED"
    result = json.loads(carry_learning(path)[0][2])
    assert result["decision"] == "NO_VERIFICADO"
    assert result["reason"] == "CARRY_GAP_INPUT_BUDGET_EXCEEDED"
    assert "leave_one_session_out_min_net" not in result


def test_carry_source_total_bytes_fail_closed(source, monkeypatch):
    path, db = source
    carry_schema(db)
    add_carry(db,"source")
    monkeypatch.setattr(close,"MAX_CARRY_SOURCE_BYTES",1500)
    with pytest.raises(ValueError, match="CARRY_SOURCE_BYTE_BUDGET"):
        close.materialize(at=NOW)
    assert carry_learning(path) == []


@pytest.mark.parametrize("corruption", ["missing_row", "duplicate_key"])
def test_carry_source_orphan_and_duplicate_json_fail_closed(source, corruption):
    path, db = source
    carry_schema(db)
    add_carry(db, "source")
    if corruption == "missing_row":
        db.execute("DELETE FROM paper_spot_carry")
    else:
        db.execute("UPDATE paper_spot_carry SET receipt_json=replace(receipt_json,'\"decision\":\"CARRY\"','\"decision\":\"EXIT\",\"decision\":\"CARRY\"')")
        db.execute("UPDATE paper_events SET detail=(SELECT receipt_json FROM paper_spot_carry)")
    db.commit()
    with pytest.raises(ValueError, match="CARRY_"):
        close.materialize(at=NOW)
    assert carry_learning(path) == []


def test_carry_source_clock_uses_actual_art_day_not_lexical_offset(source):
    path,db = source
    carry_schema(db)
    def shift(data):
        data["evaluated_at"] = datetime.fromisoformat(data["evaluated_at"]).astimezone(
            timezone(timedelta(hours=10))).isoformat()
        assert data["evaluated_at"].startswith("2026-12-03")
    add_carry(db, "offset", change=shift)
    assert close.materialize(at=NOW)["daily_admission"] == "PUBLISHED"
    assert carry_learning(path)[0][0] == "offset"
