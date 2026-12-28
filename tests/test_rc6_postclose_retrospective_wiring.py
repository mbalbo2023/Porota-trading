"""The existing postclose producer, not only deployment, publishes P7/P8."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

import pytest

from cg_paper_workspace import artifact_root, runtime_store
import cf_intraday_scalping as scalping
import rc6_decision_evidence_report as publisher
import rc6_paper_retrospective as paper
import rc6_scalping_retrospective as scalp
from rc6_postclose_source_contract import PENDING


AT = datetime(2026, 12, 4, 21, 24, tzinfo=timezone.utc)


@pytest.fixture
def native_close(tmp_path, monkeypatch):
    source = tmp_path / "paper.sqlite"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(source))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000")
    monkeypatch.setenv("POROTA_BUILD_SHA", "d"*40)
    monkeypatch.setattr(publisher, "DEFAULT_ROOT", tmp_path / "legacy-reports")
    store = runtime_store(source)
    scalping.init_schema(store)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET mode='PRODUCTION_PAPER',real_orders_sent=0,session_state='MARKET_CLOSED'")
        db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,asset_class,market,currency,
            currency_source,settlement,status,quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
            exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json)
            VALUES('native','PRODUCTION_PAPER','TEST','GGAL','ACCIONES','BYMA','ARS','IOL_REST','INMEDIATA','CLOSED',
            '1','100','1','90','110','2026-12-04T18:00:00+00:00','2026-12-04T20:00:00+00:00','105','1','5','3','EOD_PAPER','{}')""")
        db.execute("INSERT INTO paper_fills VALUES(NULL,'native','PRODUCTION_PAPER','BUY_SIMULATED','2026-12-04T18:00:00+00:00','1','100','1','0')")
        db.execute("INSERT INTO paper_fills VALUES(NULL,'native','PRODUCTION_PAPER','SELL_SIMULATED','2026-12-04T20:00:00+00:00','1','105','1','0')")
        keys = [(symbol, "ACCIONES", "BYMA", "ARS", "A-24HS") for symbol in ("GGAL", "YPFD")]
        evaluated = AT-timedelta(hours=3)
        for key in keys:
            db.execute("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scalping._stamp(evaluated), *key, "HOLD", "0.8", "100", "1", 15, "NATIVE_TEST", "{}"))
        db.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?,?)",
            (scalping._stamp(evaluated), scalping._stamp(evaluated+timedelta(seconds=1)), 2,
             json.dumps({"evaluated_at": scalping._stamp(evaluated), "evaluated": keys, "evaluated_count": 2})))
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({"phase": "postclose", "generated_at": AT.isoformat(), "status": PENDING,
        "mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "urgent_alerts": [], "paper_safety_status": "VERIFIED",
        "postclose_eod_source": {}}))
    return source, store, snapshot


def native_rows(store):
    with store.connect() as db:
        return {table: [tuple(row) for row in db.execute("SELECT * FROM " + table)] for table in
            ("paper_positions", "paper_fills", "scalping_candidates", "intraday_scalping_iol_cycles")}


@pytest.mark.parametrize("custom_root", [False, True])
def test_normal_postclose_publishes_causal_reports_and_repeats_without_double_count(native_close, tmp_path, monkeypatch, custom_root):
    source, store, snapshot = native_close
    # Exercise multiple real P8 chunks through the normal postclose entry point.
    monkeypatch.setattr(scalp, "MAX_ROWS", 1)
    root = tmp_path/"explicit-reports" if custom_root else None
    directory = root or artifact_root(source)/"reports"
    before = native_rows(store)
    first = publisher.publish(db_path=source, postclose=True, scheduled=True, source_at=AT, snapshot_path=snapshot, root=root)
    second = publisher.publish(db_path=source, postclose=True, scheduled=True, source_at=AT, snapshot_path=snapshot, root=root)
    assert first["learning_production_state"] == second["learning_production_state"] == "COMPLETE"
    for result in (first, second):
        p7, p8 = result["paper_retrospective"], result["scalping"]
        assert p7["state"] == "COMPLETE" and p8["state"] == "OBSERVED"
        assert Path(p7["path"]) == directory/paper.NAME
        assert Path(p8["path"]) == directory/scalp.FILENAME
        for receipt in (p7, p8):
            data = Path(receipt["path"]).read_bytes()
            assert sha256(data).hexdigest() == receipt["sha256"]
            assert datetime.fromisoformat(json.loads(data)["known_at"]) == AT
            assert len(json.dumps(receipt).encode()) <= publisher.LEARNING_RECEIPT_MAX_BYTES
        assert p7["counts"]["positions"] == 1 and p7["counts"]["fills"] == 2
        assert p8["counts"]["candidate_rows"] == p8["counts"]["exactly_linked_candidates"] == 2
        assert p8["coverage"]["maximum_rows_per_chunk"] == 1 and p8["coverage"]["continuation"]["resumable"] is False
    assert first["counterfactual_closure"]["daily_admission"] == "PUBLISHED"
    assert second["counterfactual_closure"]["daily_admission"] == "ALREADY_PUBLISHED"
    assert first["counterfactual_closure"]["revision"] == second["counterfactual_closure"]["revision"]
    assert first["monthly_performance"]["revisions"] == second["monthly_performance"]["revisions"]
    assert first["paper_retrospective"]["sha256"] == second["paper_retrospective"]["sha256"]
    assert first["scalping"]["counts"] == second["scalping"]["counts"]
    assert first["scalping"]["coverage"]["continuation"] == second["scalping"]["coverage"]["continuation"]
    assert native_rows(store) == before


def test_nonpostclose_does_not_invoke_learning_producers(native_close, tmp_path, monkeypatch):
    source, _, _ = native_close
    def forbidden(*a, **k):
        pytest.fail("nonpostclose invoked a retrospective producer")
    monkeypatch.setattr(paper, "materialize", forbidden)
    monkeypatch.setattr(scalp, "materialize_until_complete", forbidden)
    result = publisher.publish(db_path=source, root=tmp_path/"plain", postclose=False)
    assert "paper_retrospective" not in result and "scalping" not in result
    assert not (tmp_path/"plain"/paper.NAME).exists() and not (tmp_path/"plain"/scalp.FILENAME).exists()


def test_red_snapshot_blocks_retrospectives_before_any_invocation(native_close, tmp_path, monkeypatch):
    source, _, snapshot = native_close
    body = json.loads(snapshot.read_text())
    body["real_orders_sent"] = 1
    snapshot.write_text(json.dumps(body))
    def forbidden(*a, **k):
        pytest.fail("red snapshot invoked a retrospective producer")
    monkeypatch.setattr(paper, "materialize", forbidden)
    monkeypatch.setattr(scalp, "materialize_until_complete", forbidden)
    result = publisher.publish(db_path=source, root=tmp_path/"red", postclose=True, source_at=AT, snapshot_path=snapshot)
    assert result["learning_production_state"] == "BLOCKED"
    assert result["postclose_report_status"] == "INSUFFICIENT_EVIDENCE"
    assert result["paper_retrospective"] == result["scalping"] == {"state":"BLOCKED", "reason":"POSTCLOSE_SNAPSHOT_PAPER_RED"}
    assert not (tmp_path/"red"/paper.NAME).exists() and not (tmp_path/"red"/scalp.FILENAME).exists()


def test_real_incomplete_producers_remain_partial_instead_of_complete(native_close, tmp_path, monkeypatch):
    source, store, snapshot = native_close
    with store.connect() as db:
        db.execute("DROP TABLE intraday_scalping_iol_cycles")
    monkeypatch.setattr(paper, "MAX_POSITIONS", 0)
    result = publisher.publish(db_path=source, root=tmp_path/"partial", postclose=True, scheduled=True, source_at=AT, snapshot_path=snapshot)
    assert result["paper_retrospective"]["state"] == "NO_VERIFICADO"
    assert result["paper_retrospective"]["coverage"]["all_retained_rows_read"] is False
    assert result["scalping"]["state"] == "PARTIAL" and result["scalping"]["counts"]["candidate_linkage_not_assessed"] == 2
    assert result["learning_production_state"] == "PARTIAL"


def test_native_nonzero_order_guard_blocks_reports_even_with_a_safe_snapshot(native_close, tmp_path):
    source, store, snapshot = native_close
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1")
    result = publisher.publish(db_path=source, root=tmp_path/"unsafe", postclose=True, source_at=AT, snapshot_path=snapshot)
    assert result["learning_production_state"] == "BLOCKED"
    assert result["paper_retrospective"]["state"] == result["scalping"]["state"] == "BLOCKED"
    assert not (tmp_path/"unsafe"/paper.NAME).exists() and not (tmp_path/"unsafe"/scalp.FILENAME).exists()


def test_oversized_summary_cannot_bloat_postclose_receipt(native_close, tmp_path, monkeypatch):
    source, _, snapshot = native_close
    monkeypatch.setattr(scalp, "materialize_until_complete", lambda **kwargs: {
        "state": "OBSERVED", "sha256": "a"*64, "counts": {"bad": "PRIVATE_SENTINEL"*2000}})
    result = publisher.publish(db_path=source, root=tmp_path/"large", postclose=True, source_at=AT, snapshot_path=snapshot)
    assert result["scalping"] == {"state":"BLOCKED", "reason":"POSTCLOSE_LEARNING_RECEIPT_BYTE_BUDGET"}
    assert result["learning_production_state"] == "BLOCKED" and "PRIVATE_SENTINEL" not in json.dumps(result)


@pytest.fixture
def scheduled_cli(monkeypatch):
    # Keep real scheduler admission: 18:23 ART on audited Friday Dec 4.
    # The normal fixture AT is 18:24 within the audited closing slot.
    due = AT.replace(minute=23)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return due.astimezone(tz) if tz is not None else due.replace(tzinfo=None)

    monkeypatch.setattr(publisher, "datetime", Clock)
    calls = []

    def publish_result(result):
        def publish(**kwargs):
            calls.append(kwargs)
            assert kwargs == {"postclose": True, "scheduled": True}
            return result
        monkeypatch.setattr(publisher, "publish", publish)

    return publish_result, calls


@pytest.mark.parametrize("key", publisher.LEARNING_PRODUCERS)
def test_cli_blocks_any_failed_learning_producer_and_prints_summaries(scheduled_cli, capsys, key):
    publish_result, calls = scheduled_cli
    publish_result({
        "postclose_report_status": "VERIFIED", "decisions": [], "learning_production_state": "BLOCKED",
        key: {"state": "BLOCKED", "reason": "TEST_FAILURE"}})
    assert publisher.main() == 2
    assert calls == [{"postclose": True, "scheduled": True}]
    result = json.loads(capsys.readouterr().out)
    assert result[key]["state"] == "BLOCKED" and result["learning_state"] == "BLOCKED"


def test_cli_distinguishes_a_partial_bounded_scope_from_a_blocked_producer(scheduled_cli, capsys):
    publish_result, calls = scheduled_cli
    publish_result({
        "postclose_report_status": PENDING, "decisions": [], "learning_production_state": "PARTIAL",
        "paper_retrospective": {"state": "COMPLETE", "sha256": "a"*64},
        "scalping": {"state": "PARTIAL", "sha256": "b"*64}})
    assert publisher.main() == 0
    assert calls == [{"postclose": True, "scheduled": True}]
    result = json.loads(capsys.readouterr().out)
    assert result["learning_state"] == "PARTIAL" and result["scalping"]["state"] == "PARTIAL"
