"""Independent, sanitized SQL/source reconciliation using local synthetic DBs."""
import hashlib
import json
import sqlite3
import subprocess
import sys
from urllib.parse import urlsplit

import pytest

from scripts import porota_actions_host as host
from scripts import rc6_dashboard_playwright_postdeploy as browser
from scripts import rc6_trader_sql_audit as audit
from rc6_trader_dashboard.projection import Projection, Store
from tests import test_ws_dash_trader_terminal_08 as fixture
from tests import test_rc6_dashboard_current_capacity as capacity_fixture
from tests import test_porota_actions_host as host_fixture


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = fixture.database.__wrapped__(tmp_path)
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    with sqlite3.connect(path) as c:
        # More than one page, repeated ticker but distinct ledger identity;
        # a different source is excluded from the PAPER SQL cohort.
        for i in range(12):
            c.execute("""INSERT INTO paper_positions SELECT ?,symbol,asset_class,market,currency,settlement,
                source,strategy_version,status,quantity,entry_price,entry_cost,stop_price,target_price,
                opened_at,closed_at,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,max_favorable,max_adverse
                FROM paper_positions WHERE paper_id='open-1'""", (f"open-extra-{i:02d}",))
            c.execute("INSERT INTO paper_position_marks VALUES(?,?,?,?)",
                      (f"open-extra-{i:02d}", "103", fixture.STAMP, fixture.STAMP))
        c.execute("""INSERT INTO paper_positions SELECT 'other-source',symbol,asset_class,market,currency,settlement,
                'FIXTURE_OTHER',strategy_version,status,quantity,entry_price,entry_cost,stop_price,target_price,
                opened_at,closed_at,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,max_favorable,max_adverse
                FROM paper_positions WHERE paper_id='open-1'""")
        c.execute("""CREATE TABLE paper_equity_reconciliation(currency TEXT PRIMARY KEY,
                    equity_id INTEGER, futures_unrealized_pnl TEXT)""")
        c.executemany("INSERT INTO paper_equity_by_currency VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
            (1, fixture.STAMP, "ARS", "100", "40", "10", "5", "1", "0", "0", "160"),
            (2, fixture.STAMP, "ARS", "100", "40", "10", "5", "1", "0", "0", "156"),
            (3, fixture.STAMP, "USD", "10", "2", "1", "0", "0", "0", "0", "15"),
            (4, fixture.STAMP, "USD_MEP", "2", "0", "0", "0", "0", "0", "0", "2"),
        ])
        c.executemany("INSERT INTO paper_equity_reconciliation VALUES(?,?,?)",
                      [("ARS", 2, "0"), ("USD", 3, "1"), ("USD_MEP", 99, "0")])
    return path


def test_independent_first_page_and_currencies_without_data_export_or_writes(database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    after = hashlib.sha256(database.read_bytes()).hexdigest()
    assert before == after
    assert result["read_only"] is True and result["query_only"] is True and result["real_orders_sent"] == 0
    assert result["provider_requests"] == 0 and result["universal_sql_state"] == "NO_VERIFICADO"
    positions = result["checks"]["open_positions_first_page"]
    assert positions == {"state": "OBSERVED", "total_rows": 13, "sampled_rows": 10,
                         "freshness_counts": {"FRESH": 9, "STALE": 1, "NO_VERIFICADO": 0},
                         "execution_pnl_lot_state": "NO_VERIFICADO"}
    balance = result["checks"]["latest_currency_balances"]
    assert balance == {"state": "OBSERVED", "total_rows": 3, "sampled_rows": 3,
                       "freshness_counts": {"FRESH": 3, "STALE": 0, "NO_VERIFICADO": 0},
                       "currency_coverage": {"allowed": 4, "published": 3, "missing": 1},
                       "reconciliation_counts": {"matched_zero_delta": 1, "matched_nonzero_delta": 1,
                                                  "receipt_missing_or_stale": 1},
                       "financial_reconciliation_state": "BLOQUEADO"}
    assert result["checks"]["global_occupancy_cap"]["state"] == "NO_VERIFICADO"
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == "TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE"
    assert not audit.trader_source_audit_acceptable(result, result)
    exported = json.dumps(result)
    for secret in ("T000", "open-1", "open-extra-", "other-source", '"ARS"', '"USD"', "156"):
        assert secret not in exported


@pytest.mark.parametrize("defect", ["missing_row", "wrong_identity", "wrong_currency", "wrong_quantity",
                                  "wrong_mark_clock", "fake_freshness", "wrong_order"])
def test_independent_source_detects_faulty_position_projection(database, monkeypatch, defect):
    original = Projection.positions
    def faulty(self, *args, **kwargs):
        page = original(self, *args, **kwargs)
        if defect == "missing_row":
            page.rows.pop()
        elif defect == "wrong_identity":
            page.rows[0]["market"] = "OTHER"
        elif defect == "wrong_currency":
            page.rows[0]["currency"] = "USD"
        elif defect == "wrong_quantity":
            page.rows[0]["quantity"] = "999"
        elif defect == "wrong_mark_clock":
            page.rows[0]["mark_as_of"] = fixture.STAMP
        elif defect == "fake_freshness":
            page.rows[0]["freshness"] = "FRESH"
        else:
            page.rows.reverse()
        return page
    monkeypatch.setattr(Projection, "positions", faulty)
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["checks"]["open_positions_first_page"]["state"] == "BLOQUEADO"
    assert result["state"] == "BLOQUEADO"
    assert result["universal_sql_state"] == "NO_VERIFICADO"


@pytest.mark.parametrize("defect", ["wrong_latest", "wrong_currency", "wrong_equity", "fake_delta", "fake_reconciliation"])
def test_independent_source_detects_faulty_balance_projection(database, monkeypatch, defect):
    original = Projection.balances
    def faulty(self):
        page = original(self)
        if defect == "wrong_latest":
            page.rows[0]["id"] = 1
        elif defect == "wrong_currency":
            page.rows[0]["currency"] = "USD"
        elif defect == "wrong_equity":
            page.rows[0]["equity"] = "155"
        elif defect == "fake_delta":
            page.rows[1]["reconciliation_delta"] = "0"
        else:
            page.rows[2]["reconciliation_state"] = "Conciliado"
        return page
    monkeypatch.setattr(Projection, "balances", faulty)
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["checks"]["latest_currency_balances"]["state"] == "BLOQUEADO"
    assert result["state"] == "BLOQUEADO"


def test_absent_source_not_a_measured_zero_and_safety_contradiction_blocks(database):
    with sqlite3.connect(database) as c:
        c.execute("DROP TABLE paper_position_marks")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["checks"]["open_positions_first_page"]["state"] == "NO_VERIFICADO"
    assert "sampled_rows" not in result["checks"]["open_positions_first_page"]
    with sqlite3.connect(database) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == "BLOQUEADO" and result["real_orders_sent"] == 1
    assert all(proof["state"] == "NO_VERIFICADO" for proof in result["checks"].values())


def test_global_capacity_independent_counts_and_fci_parent_occupancy(monkeypatch):
    case = capacity_fixture.CurrentCapacityTests()
    case.setUp()
    try:
        from rc6_trader_dashboard import capacity
        with Store(case.path, now=capacity_fixture.AT) as store:
            projection = case.projection(store)
            correct = audit.run_check(projection, audit.audit_global_capacity)
            assert correct == {"state": "OBSERVED", "counts_compared": 6,
                               "occupancy": {"spot": 3, "futures": 0, "funds": 2, "total": 5, "cap": 10, "remaining": 5},
                               "cap_basis": "DERIVED", "fci_parent_occupancy_compared": True,
                               "financial_admission_state": "NO_VERIFICADO"}
            actual = capacity.current_position_capacity
            monkeypatch.setattr(capacity, "current_position_capacity", lambda p: {**actual(p), "funds": 0, "remaining": 7})
            broken = audit.run_check(projection, audit.audit_global_capacity)
            assert broken == {"state": "BLOQUEADO", "reason": "PROJECTED_GLOBAL_CAPACITY_MISMATCH"}
            assert store.connection.total_changes == 0
    finally:
        case.doCleanups()


def test_source_kind_is_fixed_and_never_accepts_operator_sql():
    target = browser.SEMANTIC_PATH + "?kind=trader_sql_audit"
    assert browser.semantic_request(urlsplit(target)) == ("trader_sql_audit", "")
    for suffix in ("&sql=SELECT+1", "&at=2026-12-27", "&kind=trader_sql_audit"):
        with pytest.raises(ValueError, match="DASHBOARD_SOURCE_REQUEST_SCOPE"):
            browser.semantic_request(urlsplit(target + suffix))


@pytest.mark.parametrize("defect", ["omitted", "mismatch", "forged_universal", "wrong_tree", "provider_traffic",
                                  "fake_observed", "unmeasured_zero", "forged_check_counts"])
def test_promotion_rejects_missing_or_contradictory_sql_receipt(defect):
    case = host_fixture.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    proof = dashboard["trader_source_sql_audit"]
    if defect == "omitted":
        dashboard.pop("trader_source_sql_audit")
    elif defect == "mismatch":
        proof["checks"]["open_positions_first_page"]["state"] = "BLOQUEADO"
    elif defect == "forged_universal":
        proof["universal_sql_state"] = "VALIDADO_RUNTIME"
    elif defect == "wrong_tree":
        proof["source_tree"] = "f" * 40
    elif defect == "provider_traffic":
        proof["provider_requests"] = 1
    elif defect == "fake_observed":
        proof["state"] = "OBSERVED"
    elif defect == "unmeasured_zero":
        proof["checks"]["latest_currency_balances"]["state"] = "OBSERVED"
        proof["real_orders_sent"] = None
    else:
        proof["checks"]["latest_currency_balances"]["state"] = "OBSERVED"
    assert not host.audit_promotion(runtime, dashboard, operation="deploy", host_succeeded=True, dashboard_succeeded=True)
    verdict = runtime["deployment_phases"]["integral_audit"]
    assert verdict["checks"]["dashboard_playwright"] is False
    assert verdict["trader_sql_reconciliation_state"] == "NO_VERIFICADO"

def test_actual_source_probe_readonly_partial_evidence_not_universal(database, monkeypatch):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(database))
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    raw = subprocess.check_output([sys.executable, "-B", "-c", browser.SOURCE_PROBE, "trader_sql_audit", ""],
                                  timeout=12)
    result = json.loads(raw)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert result["state"] == "NO_VERIFICADO" and result["universal_sql_state"] == "NO_VERIFICADO"
    assert result["checks"]["open_positions_first_page"]["sampled_rows"] == 10
    assert result["checks"]["latest_currency_balances"]["reconciliation_counts"]["matched_zero_delta"] == 2
    assert audit.trader_source_audit_acceptable(result, {"source_sha": "a" * 40, "source_tree": "b" * 40})


def test_missing_database_is_not_created_and_exhausted_budget_is_not_a_zero(database, tmp_path, monkeypatch):
    absent = tmp_path / "not-created.sqlite"
    result = audit.audit_trader_sql(absent, now=fixture.NOW)
    assert not absent.exists()
    assert result["state"] == "NO_VERIFICADO" and result["real_orders_sent"] is None
    monkeypatch.setattr(audit, "QUERY_BUDGET_S", -1)
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == "NO_VERIFICADO"
    assert all(proof["state"] == "NO_VERIFICADO" and "sampled_rows" not in proof for proof in result["checks"].values())


def test_malformed_scope_receipt_is_rejected_not_promoted():
    case = host_fixture.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    proof = dashboard["trader_source_sql_audit"]
    proof["checks"]["global_occupancy_cap"]["state"] = []
    assert not audit.trader_source_audit_acceptable(proof, runtime)


def test_invalid_stored_spot_terms_are_not_certified_by_matching_projection(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_positions SET quantity='-1' WHERE paper_id='open-1'")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["checks"]["open_positions_first_page"] == {
        "state": "BLOQUEADO", "reason": "SOURCE_POSITION_TERMS_CONTRADICTION"}


@pytest.mark.parametrize("currency", ["ARS", "USD_MEP"])
def test_known_equity_contradiction_survives_unavailable_other_currency(database, currency):
    # The fixture independently measures a nonzero USD delta. A separate
    # missing ledger amount, before OR after USD, cannot erase that RED.
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity=NULL WHERE currency=?", (currency,))
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == "BLOQUEADO"
    assert result["checks"]["latest_currency_balances"]["state"] == "BLOQUEADO"
    assert not audit.trader_source_audit_acceptable(result, result)


def test_known_negative_spot_term_survives_missing_earlier_position(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_positions SET quantity=NULL WHERE paper_id='open-1'")
        c.execute("UPDATE paper_positions SET quantity='-1' WHERE paper_id='open-extra-00'")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["checks"]["open_positions_first_page"] == {
        "state": "BLOQUEADO", "reason": "SOURCE_POSITION_TERMS_CONTRADICTION"}


def test_known_negative_spot_term_survives_unrelated_projection_error(database, monkeypatch):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_positions SET entry_price='-1' WHERE paper_id='open-1'")
    original = Projection.positions
    def extra_query_error(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        self.store.errors.append("QUERY_UNAVAILABLE")
        return result
    monkeypatch.setattr(Projection, "positions", extra_query_error)
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["checks"]["open_positions_first_page"] == {
        "state": "BLOQUEADO", "reason": "SOURCE_POSITION_TERMS_CONTRADICTION"}


def test_known_real_order_contradiction_is_not_hidden_by_extra_observer_row(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
        c.execute("INSERT INTO observer_state(id,mode,real_orders_sent) VALUES (2,'PRODUCTION_PAPER',0)")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == "BLOQUEADO" and result["real_orders_sent"] == 1


def test_no_transaction_or_prior_store_failure_cannot_claim_same_cut(database, monkeypatch):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    original = Store.__enter__
    def failed_begin(self):
        store = original(self)
        store.connection.rollback()
        store.errors.append("DATABASE_READ_UNAVAILABLE")
        return store
    monkeypatch.setattr(Store, "__enter__", failed_begin)
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == "NO_VERIFICADO"
    assert result["snapshot_transaction"] is False
    assert all(check["state"] == "NO_VERIFICADO" for check in result["checks"].values())


def test_missing_canonical_currency_rows_do_not_certify_complete_financial_state(database):
    with sqlite3.connect(database) as c:
        c.execute("DELETE FROM paper_equity_by_currency WHERE currency<>'ARS'")
        c.execute("DELETE FROM paper_equity_reconciliation WHERE currency<>'ARS'")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    balance = result["checks"]["latest_currency_balances"]
    assert balance["state"] == "OBSERVED"
    assert balance["currency_coverage"] == {"allowed": 4, "published": 1, "missing": 3}
    assert balance["financial_reconciliation_state"] == "NO_VERIFICADO"


@pytest.mark.parametrize("mutation", ["unknown_extra_red", "unknown_no_reason", "invalid_snapshot", "future_clock"])
def test_consumer_rejects_contradictory_unverified_and_impossible_claims(mutation):
    case = host_fixture.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    proof = dashboard["trader_source_sql_audit"]
    proof["snapshot_transaction"] = True
    for check in proof["checks"].values():
        check["reason"] = "TRADER_SOURCE_SAFETY_UNVERIFIED"
    if mutation == "unknown_extra_red":
        proof["checks"]["latest_currency_balances"]["financial_reconciliation_state"] = "BLOQUEADO"
    elif mutation == "unknown_no_reason":
        proof["checks"]["latest_currency_balances"].pop("reason")
    elif mutation == "invalid_snapshot":
        proof["snapshot_transaction"] = "yes"
    else:
        proof["observed_at"] = "2999-01-01T00:00:00+00:00"
    assert not audit.trader_source_audit_acceptable(proof, runtime)


def test_known_equity_delta_plus_unrelated_missing_amount_blocks_integral_receipt(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET realized_pnl=NULL WHERE currency='USD'")
    proof = audit.audit_trader_sql(database, now=fixture.NOW)
    assert proof["state"] == "BLOQUEADO"
    case = host_fixture.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    dashboard["trader_source_sql_audit"] = proof
    assert not host.audit_promotion(runtime, dashboard, operation="deploy", host_succeeded=True,
                                    dashboard_succeeded=True)
    assert runtime["deployment_phases"]["integral_audit"]["state"] == "BLOQUEADO"


def test_mid_read_transaction_loss_erases_observed_same_cut_claims(database, monkeypatch):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    original = Projection.positions
    def lose_snapshot(self, *args, **kwargs):
        page = original(self, *args, **kwargs)
        self.store.connection.rollback()
        return page
    monkeypatch.setattr(Projection, "positions", lose_snapshot)
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["snapshot_transaction"] is False
    assert all(proof["state"] == "NO_VERIFICADO" for proof in result["checks"].values())
    assert result["state"] == "NO_VERIFICADO"


def test_exact_decimal_delta_cannot_round_away_small_difference(database):
    # Both ledger and dashboard use decimals, but the default 28-digit
    # context rounds away a cent alongside a large yet finite amount.
    with sqlite3.connect(database) as c:
        c.execute("""UPDATE paper_equity_by_currency
            SET cash='1000000000000000000000000000000',equity='1000000000000000000000000000000',
                exposure='0.01',pending_proceeds='0',caucion_principal='0',caucion_accrued='0'
            WHERE currency='USD'""")
        c.execute("UPDATE paper_equity_reconciliation SET futures_unrealized_pnl='0' WHERE currency='USD'")
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == "BLOQUEADO"
    assert not audit.trader_source_audit_acceptable(result, result)


@pytest.mark.parametrize("other_equity,expected", [("14", "NO_VERIFICADO"), ("15", "BLOQUEADO")])
def test_out_of_bound_numeric_is_unknown_not_zero_and_preserves_known_delta(database, other_equity, expected):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='1e999999999' WHERE currency='ARS'")
        c.execute("UPDATE paper_equity_by_currency SET equity=? WHERE currency='USD'", (other_equity,))
    result = audit.audit_trader_sql(database, now=fixture.NOW)
    assert result["state"] == expected
    assert result["checks"]["latest_currency_balances"]["state"] == expected


@pytest.mark.parametrize("mutant", ["valid-partial", "red", "forged-nested", "missing-safety"])
def test_native_fci_bounded_receipt_participates_in_integral_gate(database,monkeypatch,mutant):
    from scripts import rc6_trader_fci_source_audit as fci
    # Isolate this new producer seam; actual native lifecycle runs separately.
    receipt={"schema":fci.SCHEMA,"state":"NO_VERIFICADO","full_fci_ledger_state":"NO_VERIFICADO",
             "snapshot_transaction":True,
             "active":{"total":1,"sampled":1,"matched":0,"blocked":0,"unknown":1},
             "redeemed":{"total":0,"sampled":0,"matched":0,"blocked":0,"unknown":0}}
    if mutant=="red":
        receipt["state"]="BLOQUEADO"
        receipt["active"].update(blocked=1,unknown=0)
    elif mutant=="forged-nested":
        receipt["active"]["blocked"]=1
    monkeypatch.setattr(fci,"audit_fci_source",lambda *_,**__: receipt)
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    proof=audit.audit_trader_sql(database,now=fixture.NOW)
    if mutant=="red":
        assert proof["state"]=="BLOQUEADO"
        assert proof["checks"]["native_fci_first_pages"]["reason"]=="NATIVE_FCI_SOURCE_CONTRADICTION"
    elif mutant=="missing-safety":
        proof["real_orders_sent"]=None
    assert audit.trader_source_audit_acceptable(proof,proof)==(mutant=="valid-partial")


@pytest.mark.parametrize("mutant", ["valid", "unknown", "forged-authority", "missing-safety"])
def test_family_census_bound_to_same_cut_and_no_runtime_authority(database, monkeypatch, mutant):
    from scripts import rc6_family_source_readiness as family
    from tests import test_rc6_family_source_readiness as synthetic
    fixture_db = synthetic.db.__wrapped__()
    conn = next(fixture_db)
    try:
        if mutant == "unknown":
            conn.execute("UPDATE candidate_refresh_state SET state='RUNNING'")
        receipt = synthetic.observe(conn)
    finally:
        fixture_db.close()
    if mutant == "forged-authority":
        receipt["runtime_entry_authority"] = True
    monkeypatch.setattr(family, "audit_family_readiness", lambda *_, **__: receipt)
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    proof = audit.audit_trader_sql(database, now=fixture.NOW)
    assert proof["checks"]["canonical_family_readiness"]["family_readiness"] == receipt
    if mutant == "missing-safety":
        proof["real_orders_sent"] = None
    assert audit.trader_source_audit_acceptable(proof, proof) == (mutant in {"valid", "unknown"})


@pytest.mark.parametrize("mutant", ["valid-unknown", "over", "over-after-query-error", "source-red", "producer-red", "forged", "missing-safety"])
def test_fci_budget_entire_principal_outer_gate(database, monkeypatch, mutant):
    from scripts import rc6_trader_fci_budget_audit as budget
    receipt=budget.proof()
    receipt.update(query_only=True,snapshot_transaction=True)
    if mutant in {"over", "over-after-query-error"}:
        receipt.update(state="BLOQUEADO",ceiling_state="OVER_CEILING_LOWER_BOUND")
    elif mutant=="source-red":
        receipt.update(state="BLOQUEADO",reserve_source_state="BLOQUEADO")
    elif mutant=="producer-red":
        receipt.update(state="BLOQUEADO",budget_projection_state="MISMATCH")
    elif mutant=="forged":
        receipt["admission_authority"]=True
    def read(p, **_):
        if mutant == "over-after-query-error":
            p.store.errors.append("synthetic-query-error")
        return receipt
    monkeypatch.setattr(budget,"audit_fci_budget",read)
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    result=audit.audit_trader_sql(database,now=fixture.NOW)
    check=result["checks"]["automatic_ars_fci_capital_budget"]
    if mutant.startswith("over"):
        assert check["state"]=="BLOQUEADO" and result["reason"]=="FCI_CAPITAL_CEILING_EXCEEDED"
    elif mutant=="source-red":
        assert result["reason"]=="FCI_CAPITAL_SOURCE_CONTRADICTION"
    elif mutant=="producer-red":
        assert result["reason"]=="FCI_CAPITAL_PROJECTION_MISMATCH"
    elif mutant=="missing-safety":
        result["real_orders_sent"]=None
    assert audit.trader_source_audit_acceptable(result,result)==(mutant=="valid-unknown")


@pytest.mark.parametrize("drift", ["rollback_rebegin", "query_only_toggle", "replace_restore",
                                  "authorizer_clear", "savepoint", "attach", "isolation", "close"])
def test_caught_transient_snapshot_drift_invalidates_audit_checks(database, monkeypatch, drift):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='14' WHERE id=3")
    original = Projection.positions

    def attempted(self, *args, **kwargs):
        page = original(self, *args, **kwargs)
        c = self.store.connection
        try:
            if drift == "rollback_rebegin":
                c.rollback()
                c.execute("BEGIN")
            elif drift == "query_only_toggle":
                c.execute("PRAGMA query_only=OFF")
                c.execute("PRAGMA query_only=ON")
            elif drift == "replace_restore":
                with Store(database, now=fixture.NOW) as replacement:
                    try:
                        self.store.connection = replacement.connection
                    finally:
                        self.store.connection = c
            elif drift == "authorizer_clear":
                c.set_authorizer(None)
            elif drift == "savepoint":
                c.execute("SAVEPOINT transient_cut")
            elif drift == "attach":
                c.execute("ATTACH DATABASE ':memory:' AS transient_cut")
            elif drift == "isolation":
                c.execute("PRAGMA read_uncommitted=ON")
            else:
                c.close()
        except sqlite3.Error:
            pass
        return page

    monkeypatch.setattr(Projection, "positions", attempted)
    proof = audit.audit_trader_sql(database, now=fixture.NOW)
    assert proof["snapshot_transaction"] is False
    assert proof["state"] != "OBSERVED"
    assert not any(check["state"] == "OBSERVED" for check in proof["checks"].values())


@pytest.mark.parametrize("phase", ["child_active", "child_cleared", "child_interrupted"])
def test_snapshot_deadline_survives_nested_progress_handler(database, monkeypatch, phase):
    # The dashboard's book-window reader installs its own callback and clears
    # it in finally. An audit-wide budget must survive both operations.
    import time
    ticks = [100.]
    monkeypatch.setattr(time, "monotonic", lambda: ticks[0])
    expensive = """WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL
        SELECT x+1 FROM n WHERE x<10000) SELECT SUM(x) FROM n"""
    with Store(database, now=fixture.NOW) as store:
        c = store.connection
        with store.guard_snapshot(101.) as guard:
            if phase == "child_interrupted":
                c.set_progress_handler(lambda: 1, 100)
                with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                    c.execute(expensive).fetchone()
                c.set_progress_handler(None, 0)
                # A shorter producer-local budget alone didn't break the cut.
                assert guard.valid()
                assert c.execute(expensive).fetchone()[0] == 50005000
            else:
                c.set_progress_handler(lambda: 0, 100)
                if phase == "child_cleared":
                    c.set_progress_handler(None, 0)
            ticks[0] = 102.
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                c.execute(expensive).fetchone()
            assert not guard.valid()
        # No persistent callback or authorizer leaks outside the audit.
        assert c.execute(expensive).fetchone()[0] == 50005000
        c.rollback()


def test_known_independent_financial_red_survives_snapshot_violation(database, monkeypatch):
    original = Projection.balances

    def attempted(self, *args, **kwargs):
        page = original(self, *args, **kwargs)
        try:
            self.store.connection.rollback()
            self.store.connection.execute("BEGIN")
        except sqlite3.Error:
            pass
        return page

    monkeypatch.setattr(Projection, "balances", attempted)
    proof = audit.audit_trader_sql(database, now=fixture.NOW)
    assert proof["state"] == "BLOQUEADO"
    assert proof["snapshot_transaction"] is False
    assert proof["checks"]["latest_currency_balances"]["state"] == "BLOQUEADO"
    assert not any(check["state"] == "OBSERVED" for check in proof["checks"].values())


def test_failed_second_paper_safety_read_invalidates_snapshot(database, monkeypatch):
    original = audit.rows

    def attempted(c, sql, *args):
        if sql == "SELECT id,mode,real_orders_sent FROM observer_state LIMIT 2":
            c.rollback()
        return original(c, sql, *args)

    monkeypatch.setattr(audit, "rows", attempted)
    proof = audit.audit_trader_sql(database, now=fixture.NOW)
    assert proof["snapshot_transaction"] is False
    assert proof["real_orders_sent"] is None
    assert all(check["state"] == "NO_VERIFICADO" for check in proof["checks"].values())


def test_check_finishing_past_parent_deadline_cannot_publish_observed(database, monkeypatch):
    import time
    ticks = [100.]
    monkeypatch.setattr(time, "monotonic", lambda: ticks[0])
    original = audit.audit_open_positions

    def late(projection):
        proof = original(projection)
        ticks[0] += audit.QUERY_BUDGET_S + 1
        return proof

    monkeypatch.setattr(audit, "audit_open_positions", late)
    proof = audit.audit_trader_sql(database, now=fixture.NOW)
    assert proof["state"] == "NO_VERIFICADO"
    assert proof["checks"]["open_positions_first_page"] == {
        "state": "NO_VERIFICADO", "reason": "TRADER_SOURCE_QUERY_BUDGET"}
    assert not any(check["state"] == "OBSERVED" for check in proof["checks"].values())
