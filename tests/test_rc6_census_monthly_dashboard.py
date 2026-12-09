"""The one-off check must prove values, not merely monthly labels.

Financial figures below reproduce the typed revision-2 values from census122;
all browser/tunnel calls in these unit tests are isolated test doubles.
"""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

import pytest
import yaml

from scripts import rc6_census_monthly_dashboard as probe
from rc6_trader_dashboard import monthly_performance as display


CUT = datetime.fromisoformat("2026-12-09T01:10:23.574453+00:00")


@pytest.fixture
def receipt():
    common = {"currency": "ARS", "return_state": "LEDGER_RECONSTRUCTED", "close_state": "RECONCILED",
              "drawdown_pct": None, "baseline_at": "2026-10-30T20:00:09.711527+00:00",
              "closing_at": "2026-11-30T21:00:11.330967+00:00"}
    nov = common | {"period_state": "COMPLETE", "as_of": "2026-12-01T03:00:00+00:00", "sample_size": "1",
        "wins": "1", "losses": "0", "win_rate": "100", "net_pnl": "217.6360", "costs": "422.52",
        "expectancy": "217.6360", "return_pct": "0.023706733762272751028171800"}
    dec = common | {"period_state": "PARTIAL", "as_of": "2026-12-04T21:23:00+00:00", "sample_size": "21",
        "wins": "5", "losses": "16", "win_rate": "23.80952380952380952380952381", "net_pnl": "-9987.3283",
        "costs": "6789.26", "expectancy": "-475.5870619047619047619047619", "return_pct": "-1.087645502588881963445504700",
        "baseline_at": common["closing_at"], "closing_at": "2026-12-04T21:00:26.381132+00:00"}
    return {"schema": probe.SQL_SCHEMA, "state": "OBSERVED", "read_only": True, "orders_guard": "BLOCKED", "phase": "CLOSED",
        "real_orders_sent": 0, "real_orders_sent_after": 0, "host_db_writes": 0, "provider_requests_generated": 0,
        "monthly_publications_performed": 0, "ppi_watch_queried": False, "browser_used": False,
        "source_sha": "a"*40, "source_tree": "b"*40, "product_sha": "c"*40, "image_id": "sha256:"+"d"*64,
        "release_attempt": "48199859822-1", "dashboard_cid": "e"*64, "observed_at": CUT.isoformat(),
        "financial_values": {"scope": probe.DETAIL, "currency": "ARS", "months": list(probe.MONTHS),
            "as_of_utc": CUT.isoformat(), "dataset_sha256": "f"*64,
            "guard": {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0},
            "benchmark_code_sha256": sha256(Path(display.__file__).read_bytes()).hexdigest(),
            "monthly_benchmarks": [], "monthly_performance": [
                {"month": month, "revision": 2, "digest": str(i)*64, "digest_verified": True,
                 "known_at": "2026-12-09T01:03:41.143134+00:00", "values": values}
                for i, (month, values) in enumerate((("2026-11", nov), ("2026-12", dec)), 1)]}}


def test_latest_native_values_keep_returns_separate_from_winrate_and_partial_ipc(receipt):
    rows = probe.expected_months(receipt)
    nov, dec = [row["values"] for row in rows]
    assert probe.expected_text(nov, "return_pct", "percent") == "0,02 %"
    assert probe.expected_text(nov, "net_pnl", "money") == "217,64 ARS"
    assert probe.expected_text(nov, "win_rate", "percent") == "100,00 % · 1 de 1 cierres"
    assert nov["rem_pct"] == "1.8"
    assert nov.get("ipc_pct") is None and nov["rem_real_pct"].startswith("-1.744885")
    assert probe.expected_text(dec, "return_pct", "percent") == "-1,09 %"
    assert probe.expected_text(dec, "win_rate", "percent") == "23,81 % · 5 de 21 cierres"
    assert dec["rem_pct"] == "1.9" and all(dec.get(key) is None for key in ("ipc_pct", "real_return_pct", "rem_real_pct"))
    assert [row["revision"] for row in rows] == [2, 2]


def test_higher_revision_selected_and_unverified_or_ambiguous_evidence_rejected(receipt):
    old = deepcopy(receipt["financial_values"]["monthly_performance"][0])
    old.update(revision=1)
    old["values"].update(return_pct=None, return_state="NO_VERIFICADO")
    receipt["financial_values"]["monthly_performance"].append(old)
    assert probe.expected_months(receipt)[0]["revision"] == 2
    receipt["financial_values"]["monthly_performance"].append(deepcopy(old))
    with pytest.raises(ValueError, match="MONTHLY_REVISION_AMBIGUOUS"):
        probe.expected_months(receipt)


@pytest.mark.parametrize("damage", ["hash", "future", "currency", "mode", "missing_month", "winrate", "unverified"])
def test_source_drift_cannot_be_accepted_as_a_matching_dashboard(receipt, damage):
    data = receipt["financial_values"]
    if damage == "hash": data["benchmark_code_sha256"] = "0"*64
    elif damage == "missing_month": data["monthly_performance"].pop()
    elif damage == "future": data["monthly_performance"][0]["known_at"] = (CUT+timedelta(days=1)).isoformat()
    else:
        row = data["monthly_performance"][0]["values"]
        if damage == "currency": row["currency"] = "USD"
        elif damage == "mode": row["period_state"] = "UNKNOWN"
        elif damage == "winrate": row["win_rate"] = "23"
        else: row["return_state"] = "NO_VERIFICADO"
    with pytest.raises(ValueError, match="MONTHLY_"):
        probe.expected_months(receipt)


def test_native_receipt_bounds_guard_and_cut_are_read_only(receipt, tmp_path):
    path = tmp_path/"sql.json"
    path.write_text(json.dumps(receipt))
    before = path.read_bytes()
    actual, digest = probe.read_input(path, now=CUT+timedelta(minutes=1))
    assert actual == receipt and digest == sha256(before).hexdigest() and path.read_bytes() == before
    with pytest.raises(ValueError, match="CUT_EXPIRED"):
        probe.read_input(path, now=CUT+timedelta(minutes=21))
    receipt["real_orders_sent_after"] = False
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="SAFETY"):
        probe.read_input(path, now=CUT)


@pytest.mark.parametrize("body", ['{"state":0,"state":1}', '{"private":NaN}', ' '* (probe.INPUT_LIMIT+1)])
def test_noncanonical_or_oversize_receipt_never_reaches_tunnel(tmp_path, body):
    path = tmp_path/"bad.json"
    path.write_text(body)
    with pytest.raises(ValueError):
        probe.read_input(path, now=CUT)


def test_visible_number_and_sample_are_required_not_just_labels(receipt):
    nov, dec = [row["values"] for row in probe.expected_months(receipt)]
    assert probe.verify_value(nov, "net_pnl", "money", text="Resultado positivo: 217,64 ARS")["matched"]
    assert probe.verify_value(dec, "win_rate", "percent", text="23,81 % · 5 de 21 cierres")["value"].startswith("23.809")
    for text in ("Retorno neto de cartera PAPER ARS", "0,00 %", "0,02 ARS", "Sin dato"):
        with pytest.raises(ValueError, match="VISIBLE_VALUE_MISMATCH"):
            probe.verify_value(nov, "return_pct", "percent", text=text)
    with pytest.raises(ValueError, match="VISIBLE_VALUE_MISMATCH"):
        probe.verify_value(dec, "win_rate", "percent", text="23,81 % · 5 de 20 cierres")
    with pytest.raises(ValueError, match="VISIBLE_VALUE_MISMATCH"):
        probe.verify_value(nov, "return_pct", "percent", text="0,02 %", unknown_status="NO_VERIFICADO", has_reason=True)
    assert probe.verify_value(nov, "ipc_pct", "percent", text="Publicación pendiente", unknown_status="NO_VERIFICADO", has_reason=True)["available"] is False
    with pytest.raises(ValueError, match="MISSING_VALUE_NOT_EXPLAINED"):
        probe.verify_value(nov, "ipc_pct", "percent", text="0,00 %")


def test_actual_ui_cut_cannot_precede_sql_or_come_from_the_future():
    assert probe.ui_cut("08/12 22:10:24 ART", CUT, now=CUT+timedelta(seconds=2)).endswith("22:10:24-03:00")
    for text in ("08/12 22:10:22 ART", "09/12 22:10:24 ART", "clock private"):
        with pytest.raises(ValueError, match="MONTHLY_UI_CLOCK"):
            probe.ui_cut(text, CUT, now=CUT+timedelta(seconds=2))


def test_failed_browser_receipt_never_exports_exception_or_raw_content(tmp_path, monkeypatch):
    source, output = tmp_path/"sql.json", tmp_path/"result.json"
    source.write_text("PRIVATE_SQL_SENTINEL")
    monkeypatch.setattr(probe.sys, "argv", ["probe", str(source), str(output)])
    assert probe.main() == 1
    body = output.read_text()
    assert "PRIVATE" not in body and "Traceback" not in body and len(body) < probe.OUTPUT_LIMIT
    result = json.loads(body)
    assert result["state"] == "NO_VERIFICADO" and not result["raw_html_exported"] and not result["credentials_exported"]


def test_success_uses_existing_release_tunnel_and_only_exports_typed_proof(receipt, tmp_path, monkeypatch):
    from scripts import rc6_dashboard_playwright_postdeploy as product
    source, output = tmp_path/"sql.json", tmp_path/"result.json"
    script = Path(probe.__file__).with_name("rc6_supervision_readonly.py")
    receipt.update(audit_commit_sha="9"*40, audit_script_sha256=sha256(script.read_bytes()).hexdigest())
    source.write_text(json.dumps(receipt))
    monkeypatch.setenv("PRODUCT_SHA", receipt["product_sha"])
    monkeypatch.setenv("GITHUB_SHA", receipt["audit_commit_sha"])
    monkeypatch.setattr(probe, "read_input", lambda path: (deepcopy(receipt), sha256(path.read_bytes()).hexdigest()))
    seen = []
    def tunnel(expected, env):
        seen.append(expected)
        return nullcontext("http://127.0.0.1:1234")
    def inspect(url, expected, result):
        assert len(expected) == 2 and url == "http://127.0.0.1:1234"
        result["checks"] = [{"viewport_width": width, "months": []} for width in (1440, 800)]
    monkeypatch.setattr(product, "dashboard_tunnel", tunnel)
    monkeypatch.setattr(probe, "inspect", inspect)
    monkeypatch.setattr(probe.sys, "argv", ["probe", str(source), str(output)])
    assert probe.main() == 0 and seen[0]["dashboard_cid"] == receipt["dashboard_cid"]
    result = json.loads(output.read_text())
    assert result["state"] == "OBSERVED" and result["real_orders_sent"] == result["host_db_writes"] == 0
    assert "dashboard_cid" not in result["release"] and not result["raw_html_exported"]


def test_workflow_adds_browser_only_for19_and_preserves20_through23():
    path = Path(__file__).resolve().parents[1]/".github/workflows/rc6-supervision-readonly.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    assert workflow["concurrency"] == {"group": "rc6-unified-paper-deploy", "cancel-in-progress": "false"}
    steps = {row["name"]: row for row in workflow["jobs"]["sample"]["steps"]}
    checkout = steps["Check out the product renderer at the audited SHA"]
    def enabled(step, detail):
        expression = step["if"].replace("steps.plan.outputs.detail", repr(detail)).replace("&&", "and").replace("||", "or").replace("always()", "True")
        return eval(expression, {"__builtins__": {}}, {})
    assert enabled(checkout, probe.DETAIL)
    for detail in ("SYSTEMD_TIMER_PROPERTIES_READONLY", "LOCK_CUSTODY_READONLY", "NATIVE_SOURCE_STATE_READONLY", "MONTHLY_BOUNDARY_PROOF_READONLY"):
        assert not enabled(checkout, detail)
        assert not enabled(steps["Compare November and December cards with their native monthly SQL values"], detail)
    assert enabled(steps["Compare November and December cards with their native monthly SQL values"], probe.DETAIL)
    assert not enabled(steps["Compare the authenticated dashboard with the SQL receipt"], probe.DETAIL)
