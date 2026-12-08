"""Three fixed monthly boundaries, native fee clocks and one void authority."""
from contextlib import nullcontext
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest
import yaml

from cg_paper_workspace import runtime_store
from rc6_monthly_learning import _close_window
from cd_spot_ledger import ADMIN_CANCEL_AUTHORITY, cancel_open_paper_position
from scripts import rc6_supervision_readonly as probe


AT = datetime.fromisoformat("2026-12-08T23:59:00+00:00")
REQUEST = {"schema": probe.REQUEST, "slot": "2026-12-08T20-59", "detail": probe.MONTHLY_BOUNDARY_DETAIL,
           "product_sha": "1" * 40, "source_sha": "2" * 40, "source_tree": "3" * 40,
           "image_id": "sha256:" + "4" * 64}


@pytest.fixture
def native_boundaries(tmp_path, monkeypatch):
    path = tmp_path / "paper.sqlite"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000")
    store = runtime_store(path)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET mode='PRODUCTION_PAPER',real_orders_sent=0,session_state='MARKET_CLOSED'")
        for day in probe.MONTHLY_BOUNDARY_DATES:
            close, _ = _close_window(datetime.fromisoformat(day).date())
            for offset in (30, 90):
                at = close+timedelta(seconds=offset)
                db.execute("INSERT INTO paper_equity_by_currency VALUES(NULL,?,'ARS','900','0','100','0','0','0','0','1000')", (at.isoformat(),))
        db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,asset_class,settlement,
            status,quantity,entry_price,entry_cost,stop_price,target_price,opened_at,features_json,currency,market,currency_source)
            VALUES(?,'PRODUCTION_PAPER','TEST','SUPV','ACCIONES','A-24HS','OPEN','9','2323.4646','164.47','1','9999',
            '2026-10-19T18:51:58+00:00','{}','ARS','BYMA','PPI_CATALOG')""", (probe.MONTHLY_ADMIN_CASE,))
        db.execute("""INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage)
            VALUES(?,'PRODUCTION_PAPER','BUY_SIMULATED','2026-10-19T18:51:58+00:00','9','2323.4646','164.47','0')""", (probe.MONTHLY_ADMIN_CASE,))
        db.execute("INSERT INTO paper_exit_intents VALUES(?,'EXIT_PENDING_MARKET_CLOSED','EOD_PAPER',"
                   "'2026-10-19T21:00:00+00:00','OUTSIDE_PAPER_EXECUTION_WINDOW','2026-10-19T21:00:00+00:00',0)", (probe.MONTHLY_ADMIN_CASE,))
        cancel_open_paper_position(db, probe.MONTHLY_ADMIN_CASE, "2026-10-20T04:34:28+00:00", ADMIN_CANCEL_AUTHORITY)
    return path, store


def test_fixed_three_windows_and_native_void_proof_without_source_mutation(native_boundaries):
    path, store = native_boundaries
    with store.connect() as db:
        before = [tuple(row) for row in db.execute("SELECT * FROM paper_equity_by_currency ORDER BY id")]
    result = probe.monthly_boundary_values(path, AT)
    assert [row["session"] for row in result["windows"]] == list(probe.MONTHLY_BOUNDARY_DATES)
    assert all(row["rows_observed"] == 2 and len(row["marks"]) == 2 and not row["truncated"] for row in result["windows"])
    assert result["specialized_counts"]["paper_cauciones"]["count"] == 0
    for window in result["windows"]:
        for mark in window["marks"]:
            assert mark["cash"] == "900" and mark["pending_proceeds"] == "100"
            assert mark["caucion_proof"]["cash_effect_ars"] == "0"
            assert mark["caucion_proof"]["all_past_positions_matured"]
    admin = result["administrative_case"]
    assert admin["fill_count"] == admin["event_count"] == 1
    assert admin["receipt"]["original_entry_cost"] == "164.47" and len(admin["receipt_sha256"]) == 64
    assert admin["cuts"][0]["partition_state"] == "OPEN"
    assert all(row["partition_state"] == "VOID_ZERO_CASH" and row["net_cash_effect"] == "0" for row in admin["cuts"][1:])
    assert result["native_equity_receipts_created"] == 0 and result["retrospective_reconstruction_performed"] is False
    with store.connect() as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM paper_equity_by_currency ORDER BY id")] == before
        assert db.execute("SELECT COUNT(*) FROM paper_learning_equity_closes").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["receipt", "buy", "event"])
def test_native_void_diagnostic_never_claims_zero_without_actual_proof(native_boundaries, damage):
    path, store = native_boundaries
    with store.connect() as db:
        if damage == "receipt":
            db.execute("DELETE FROM paper_admin_cancellations")
        elif damage == "buy":
            db.execute("UPDATE paper_fills SET costs='0'")
        else:
            db.execute("DELETE FROM paper_events WHERE event_type='PAPER_ADMIN_CANCELLED_NO_MARKET'")
    result = probe.monthly_boundary_values(path, AT)
    assert all(row["partition_state"] == "NO_VERIFICADO" for row in result["administrative_case"]["cuts"])


@pytest.mark.parametrize("guard", [1, -1, "bad"])
def test_native_boundary_guard_stays_integer_zero(native_boundaries, guard):
    path, store = native_boundaries
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=?", (guard,))
    with pytest.raises(ValueError, match="MONTHLY_BOUNDARY_PAPER_GUARD_INVALID"):
        probe.monthly_boundary_values(path, AT)


@pytest.mark.parametrize("bad", [{"dates": ["2026-10-29"]}, {"paper_id": "arbitrary"}, {"sql": "SELECT secret"}, {"image_id": "bad"}])
def test_request_does_not_accept_user_selected_dates_case_or_sql(bad):
    with pytest.raises(ValueError, match="MONTHLY_BOUNDARY_REQUEST_INVALID"):
        probe.monthly_boundary_request(REQUEST | bad, {"schema": probe.REQUEST, "slot": REQUEST["slot"]})


def test_profile23_no_browser_and_exact_existing_mutex(monkeypatch, tmp_path):
    request = tmp_path / "ops/supervision/requests/2026-12-08T20-59.json"
    request.parent.mkdir(parents=True)
    request.write_text(json.dumps(REQUEST))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *a, **k: "A\tops/supervision/requests/2026-12-08T20-59.json\n")
    assert probe.request_slot(AT)[1:] == ("23", REQUEST)
    parsed = yaml.load((Path(__file__).resolve().parents[1]/".github/workflows/rc6-supervision-readonly.yml").read_text(), Loader=yaml.BaseLoader)
    assert parsed["on"] == {"push": {"branches": ["audit/rc6-session-census-20261203"], "paths": ["ops/supervision/requests/*.json"]}}
    assert parsed["concurrency"] == {"group": "rc6-unified-paper-deploy", "cancel-in-progress": "false"}
    steps = [row for row in parsed["jobs"]["sample"]["steps"] if row.get("name") in {
        "Check out the product renderer at the audited SHA", "Compare the authenticated dashboard with the SQL receipt", "Preserve the authenticated browser receipt"}]
    assert len(steps) == 3 and all(probe.MONTHLY_BOUNDARY_DETAIL in row["if"] for row in steps)


def test_bounded_transport_and_request_coordinate_proof(monkeypatch, tmp_path):
    from scripts import porota_actions_host as host
    product, tree, output = "a"*40, "b"*40, tmp_path/"out.json"
    receipt = {"schema": probe.SCHEMA, "slot": REQUEST["slot"], "state": "OBSERVED",
        **{key: REQUEST[key] for key in ("product_sha", "source_sha", "source_tree", "image_id")},
        "requested_product_sha": product, "requested_source_tree": tree, "read_only": True, "ppi_watch_queried": False,
        "orders_guard": "BLOCKED", "real_orders_sent": 0, "real_orders_sent_after": 0, "host_db_writes": 0, "browser_used": False,
        "provider_requests_generated": 0, "monthly_boundary_proof": {"scope": probe.MONTHLY_BOUNDARY_DETAIL,
            "native_equity_receipts_created": 0, "retrospective_reconstruction_performed": False}}
    calls = []
    def transport(ssh, args, **options):
        calls.append((args, options))
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt).encode())
    monkeypatch.setattr(host, "connection", lambda env: nullcontext(([], [], "unused")))
    monkeypatch.setattr(host, "ssh_run", transport)
    monkeypatch.setattr(probe, "request_slot", lambda at: (REQUEST["slot"], "23", REQUEST))
    monkeypatch.setattr(probe.sys, "argv", ["probe", product, tree, str(output)])
    assert probe.main() == 0
    assert calls[0][0][:3] == ("/usr/bin/timeout", "--kill-after=1s", "15s") and calls[0][1]["timeout"] == 20
    assert json.loads(output.read_text())["audit_script_sha256"]


def test_financial_snapshot_allowlist_preserves_new_proof_without_unknown_fields():
    result = probe.financial_fields({"matured_cauciones": 6, "caucion_net_ars": "1985.19", "caucion_ledger_sha256": "a"*64,
        "administrative_voids": 1, "administrative_void_net_cash_ars": "0", "administrative_void_sha256": "b"*64,
        "private": "PRIVATE_SENTINEL"})
    assert result["matured_cauciones"] == "6" and result["administrative_voids"] == "1"
    assert result["caucion_ledger_sha256"] == "a"*64 and result["administrative_void_sha256"] == "b"*64
    assert "PRIVATE" not in json.dumps(result)
