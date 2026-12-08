"""A one-shot economic census must preserve native values and never publish."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import yaml

from cg_paper_workspace import mark_new_database
from rc6_monthly_learning import IPC_SERIES, IPC_SOURCE, SNAPSHOT_SCHEMA, VERSION
from scripts import rc6_supervision_readonly as probe


AT = datetime.fromisoformat("2026-12-08T21:00:00+00:00")
KNOWN = "2026-12-08T20:00:00.000000+00:00"
PRODUCT = "a" * 40
TIMER_REQUEST = {"schema": probe.REQUEST, "slot": "2026-12-08T18-00", "detail": probe.TIMER_PROPERTIES_DETAIL,
    "product_sha": "1" * 40, "source_sha": "2" * 40, "source_tree": "3" * 40, "image_id": "sha256:" + "4" * 64}
REQUEST = {"schema": probe.REQUEST, "slot": "2026-12-08T18-00", "detail": probe.FINANCIAL_DETAIL,
           "months": ["2026-11", "2026-12"], "product_sha": PRODUCT}


def publish(path, source, body, revision=1, digest=None, dataset=None):
    meta = source.stat()
    with sqlite3.connect(source) as primary:
        actual = primary.execute("SELECT dataset_id FROM paper_workspace WHERE id=1").fetchone()[0]
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"))
    with sqlite3.connect(path) as saved:
        saved.execute("INSERT INTO monthly_performance VALUES(?,?,?,?,?,?,?,?,?)",
                      (dataset or actual, meta.st_dev, meta.st_ino, body["month"], VERSION,
                       revision, KNOWN, digest or sha256(raw.encode()).hexdigest(), raw))


@pytest.fixture
def databases(tmp_path):
    primary, learning = tmp_path / "paper.sqlite", tmp_path / "learning.sqlite"
    with sqlite3.connect(primary) as db:
        mark_new_database(db)
        db.execute("UPDATE paper_workspace SET initial_capital_json=?", ('{"ARS":"1000000"}',))
        db.executescript("""
        CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode,real_orders_sent,session_state);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,'MARKET_CLOSED');
        CREATE TABLE paper_equity_by_currency(id INTEGER PRIMARY KEY,measured_at,currency,cash,exposure,
            pending_proceeds,caucion_principal,caucion_accrued,unrealized_pnl,realized_pnl,equity);
        CREATE INDEX idx_paper_equity_currency_latest ON paper_equity_by_currency(currency,id DESC);
        INSERT INTO paper_equity_by_currency VALUES(1,'2026-10-30T21:00:00+00:00','ARS','1000000','0','0','0','0','0','0','1000000');
        INSERT INTO paper_equity_by_currency VALUES(2,'2026-11-30T21:00:00+00:00','ARS','950000','0','0','0','0','0','-50000','950000');
        INSERT INTO paper_equity_by_currency VALUES(3,'2026-12-04T20:00:00+00:00','ARS','592901.54','0','315363.29','0','0','0','-91735.17','908264.83');
        CREATE TABLE paper_learning_equity_closes(session TEXT PRIMARY KEY,equity_id,measured_at,quality,basis,release_sha);
        INSERT INTO paper_learning_equity_closes VALUES('2026-11-30',2,'2026-11-30T21:00:00+00:00','CURRENT','PAPER_ARS_FIXED_SEED_V1',NULL);
        CREATE TABLE paper_valuation_quality(currency TEXT PRIMARY KEY,measured_at,state,stale_positions);
        INSERT INTO paper_valuation_quality VALUES('ARS','2026-12-04T20:00:00+00:00','CURRENT',0);
        """)
    with sqlite3.connect(learning) as db:
        db.executescript(SNAPSHOT_SCHEMA)
    body = {"month": "2026-11", "currency": "ARS", "period_state": "COMPLETE", "as_of": "2026-12-01T03:00:00+00:00",
            "close_state": "RECONCILED", "return_state": "CERTIFIED", "return_pct": "-5", "net_pnl": "-50000",
            "sample_size": 4, "wins": 1, "losses": 3, "costs": "1400", "baseline_equity_id": 1,
            "closing_equity_id": 2, "baseline_equity_ars": "1000000", "closing_equity_ars": "950000"}
    publish(learning, primary, body)
    return primary, learning, body


def test_exact_values_missing_ipc_and_no_database_mutation(databases):
    primary, learning, _ = databases
    before = {path: sha256(path.read_bytes()).hexdigest() for path in (primary, learning)}
    result = probe.monthly_financial_values(primary, learning, AT)
    row = result["monthly_performance"][0]
    assert row["values"]["return_pct"] == "-5"
    assert row["values"]["sample_size"] == "4" and row["values"]["net_pnl"] == "-50000"
    assert row["digest_verified"] and result["dataset_sha256"]
    assert result["latest_cash"]["cash"] == "592901.54"
    assert result["latest_cash"]["pending_proceeds"] == "315363.29"
    assert result["latest_cash"]["equity_component_delta"] == "0.00"
    assert result["latest_valuation_quality"]["same_clock_as_latest_cash"]
    assert result["gaps"]["monthly_benchmarks_2026-11"] == "IPC_VERSION_NOT_RECEIVED"
    assert result["gaps"]["monthly_performance_2026-12"] == "MONTHLY_PUBLICATION_NOT_FOUND"
    assert any(row["version"] == "REM-2026-11" and row["pct"] == "1.9" for row in result["rem_versions"])
    assert all(row["kind"] == "ESTIMATE" for row in result["rem_versions"])
    assert len(json.dumps(result).encode()) < probe.FINANCIAL_BYTES
    assert before == {path: sha256(path.read_bytes()).hexdigest() for path in before}
    assert not list(primary.parent.glob("*-wal")) and not list(primary.parent.glob("*-shm"))


@pytest.mark.parametrize("damage", ["digest", "future", "large", "wrong_month"])
def test_invalid_monthly_revision_cannot_be_exported(databases, damage):
    primary, learning, body = databases
    with sqlite3.connect(learning) as db:
        db.execute("DELETE FROM monthly_performance")
    if damage == "future": body["as_of"] = "2027-01-01T00:00:00+00:00"
    if damage == "large": body["private"] = "SECRET" * 2000
    if damage == "wrong_month": body["month"] = "2026-10"
    publish(learning, primary, body, digest="0" * 64 if damage == "digest" else None)
    result = probe.monthly_financial_values(primary, learning, AT)
    assert not result["monthly_performance"]
    assert result["latest_cash"]["equity"] == "908264.83"
    assert "SECRET" not in json.dumps(result)


def test_unknown_private_json_fields_never_leave_census(databases):
    primary, learning, body = databases
    body.update(account="PRIVATE_ACCOUNT_SENTINEL", secret="PRIVATE_TOKEN_SENTINEL")
    body["baseline_evidence"] = {"method": "PAPER_ARS_FLAT_LEDGER_RECONSTRUCTION_V1", "secret": "PRIVATE_NESTED_SENTINEL"}
    publish(learning, primary, body, revision=2)
    result = probe.monthly_financial_values(primary, learning, AT)
    assert len(result["monthly_performance"]) == 2
    assert "PRIVATE_" not in json.dumps(result)


def test_dataset_coordinates_and_revision_limit_are_enforced(databases):
    primary, learning, body = databases
    publish(learning, primary, body, revision=8, dataset="another-dataset")
    for revision in range(2, 8): publish(learning, primary, body, revision=revision)
    result = probe.monthly_financial_values(primary, learning, AT)
    assert [row["revision"] for row in result["monthly_performance"]] == [7, 6, 5, 4]
    assert result["gaps"]["monthly_performance_2026-11_older_revisions"] == "OLDER_REVISIONS_NOT_EXPORTED"
    with sqlite3.connect(learning) as db: db.execute("UPDATE monthly_performance SET source_inode=0")
    assert not probe.monthly_financial_values(primary, learning, AT)["monthly_performance"]


def test_ipc_versions_preserve_receipt_and_never_invent_publication_time(databases):
    primary, learning, _ = databases
    with sqlite3.connect(primary) as db: dataset = db.execute("SELECT dataset_id FROM paper_workspace").fetchone()[0]
    stable = {"month": "2026-11", "indicator": "IPC", "pct": "2.1", "source": IPC_SOURCE, "series_id": IPC_SERIES}
    digest = sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    body = stable | {"version": "INDEC-IPC-NACIONAL-2026-11-R1-" + digest[:12], "source_fetched_at": "2026-12-15T19:05:00+00:00"}
    with sqlite3.connect(learning) as db:
        db.execute("INSERT INTO monthly_benchmarks VALUES(?,?,?,?,?,?,?)", (dataset, "2026-11", "IPC", 1,
                   "2026-12-15T19:06:00.000000+00:00", digest, json.dumps(body)))
    assert not probe.monthly_financial_values(primary, learning, AT)["monthly_benchmarks"]
    result = probe.monthly_financial_values(primary, learning, datetime.fromisoformat("2026-12-16T00:00:00+00:00"))
    assert result["monthly_benchmarks"][0]["pct"] == "2.1"
    assert result["monthly_benchmarks"][0]["released_at"] is None
    assert result["monthly_benchmarks"][0]["source_fetched_at"] == body["source_fetched_at"]


@pytest.mark.parametrize("value", [1, -1, "0", None])
def test_native_guard_requires_integer_zero(databases, value):
    primary, learning, _ = databases
    with sqlite3.connect(primary) as db: db.execute("UPDATE observer_state SET real_orders_sent=?", (value,))
    with pytest.raises(ValueError, match="FINANCIAL_PAPER_GUARD_INVALID"):
        probe.monthly_financial_values(primary, learning, AT)


def test_uncheckpointed_learning_and_expired_budget_are_explicit(databases, monkeypatch):
    primary, learning, _ = databases
    wal = Path(str(learning) + "-wal")
    wal.write_bytes(b"not-empty")
    with pytest.raises(ValueError, match="FINANCIAL_LEARNING_UNCHECKPOINTED"):
        probe.monthly_financial_values(primary, learning, AT)
    wal.unlink()
    monkeypatch.setattr(probe, "FINANCIAL_SQL_SECONDS", 0)
    result = probe.monthly_financial_values(primary, learning, AT)
    assert "FINANCIAL_SQL_BUDGET_EXPIRED" in result["gaps"].values()
    assert not result["monthly_performance"] and not result.get("latest_cash")


@pytest.mark.parametrize("change", [{"months": ["2026-10"]}, {"extra": True}, {"product_sha": "bad"},
                                   {"detail": "CLOSED_ARCHIVE_SOURCE_COUNTS"}, {"months": ["2026-12", "2026-11"]}])
def test_typed_request_rejects_scope_or_identity_drift(change):
    with pytest.raises(ValueError, match="FINANCIAL_REQUEST_INVALID"):
        probe.financial_request(REQUEST | change, {"schema": probe.REQUEST, "slot": REQUEST["slot"]}, PRODUCT)


def test_request_profile_and_source_only_trigger_safety(monkeypatch, tmp_path):
    path = tmp_path / "ops/supervision/requests/2026-12-08T18-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(REQUEST))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *a, **kw: "A\tops/supervision/requests/2026-12-08T18-00.json\n")
    assert probe.request_slot(AT)[1:] == ("19", REQUEST)
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/rc6-supervision-readonly.yml"
    parsed = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert parsed["on"] == {"push": {"branches": ["audit/rc6-session-census-20261203"], "paths": ["ops/supervision/requests/*.json"]}}
    assert parsed["permissions"] == {"contents": "read", "actions": "read"}
    assert parsed["concurrency"] == {"group": "rc6-unified-paper-deploy", "cancel-in-progress": "false"}
    browser_steps = [step for step in parsed["jobs"]["sample"]["steps"] if step.get("name") in {
        "Check out the product renderer at the audited SHA", "Compare the authenticated dashboard with the SQL receipt",
        "Preserve the authenticated browser receipt"}]
    assert len(browser_steps) == 3 and all(probe.FINANCIAL_DETAIL in step["if"] for step in browser_steps)
    assert all(probe.TIMER_PROPERTIES_DETAIL in step["if"] for step in browser_steps)


def test_runner_accepts_byte_transport_with_distinct_build_and_product_sha(monkeypatch, tmp_path):
    from scripts import porota_actions_host as host
    tree, build = "b" * 40, "c" * 40
    output = tmp_path / "receipt.json"
    receipt = {"schema": probe.SCHEMA, "slot": REQUEST["slot"], "state": "OBSERVED", "product_sha": PRODUCT,
        "source_sha": build, "source_tree": tree, "read_only": True, "ppi_watch_queried": False,
        "orders_guard": "BLOCKED", "real_orders_sent": 0, "provider_requests_generated": 0,
        "real_orders_sent_after": 0, "host_db_writes": 0, "monthly_publications_performed": 0,
        "browser_used": False, "financial_values": {"scope": probe.FINANCIAL_DETAIL, "months": list(probe.FINANCIAL_MONTHS)}}
    commands = []
    def transport(ssh, args, **kwargs):
        commands.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt).encode())
    monkeypatch.setattr(host, "connection", lambda env: nullcontext(([], [], "unused")))
    monkeypatch.setattr(host, "ssh_run", transport)
    monkeypatch.setattr(probe, "request_slot", lambda at: (REQUEST["slot"], "19", REQUEST))
    monkeypatch.setattr(probe.sys, "argv", ["probe", PRODUCT, tree, str(output)])
    monkeypatch.setenv("GITHUB_SHA", "d" * 40)
    assert probe.main() == 0
    actual = json.loads(output.read_text())
    assert actual["source_sha"] == build != actual["product_sha"]
    assert actual["audit_commit_sha"] == "d" * 40 and actual["audit_script_sha256"]
    assert commands[0][0][:3] == ("/usr/bin/timeout", "--kill-after=1s", "15s")
    assert commands[0][1]["timeout"] == 20


@pytest.mark.parametrize("drift", [None, "deployment_sha", "source_sha", "source_tree"])
def test_host_reconciles_all_three_release_coordinates_before_reading(monkeypatch, tmp_path, drift):
    import cg_paper_workspace as workspace
    import co_market_sessions_hf6 as sessions
    from scripts import porota_rootless_host as host
    from scripts import porota_rootless_jobs as jobs
    tree, build = "b" * 40, "c" * 40
    database_identity = {"real_orders_sent": 0, "device": 1, "inode": 2, "dataset_sha256": "e" * 64}
    current = {"deployment_sha": PRODUCT, "source_sha": build, "source_tree": tree,
        "image_id": "sha256:" + "f" * 64, "attempt": "test", "database": database_identity,
        "health": {"orders_guard": "BLOCKED"}}
    if drift: current[drift] = "0" * 40
    calls = []
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "locate_installed_source", lambda: (build, tmp_path))
    monkeypatch.setattr(host.Identity, "current", lambda: SimpleNamespace())
    monkeypatch.setattr(host, "database_snapshot", lambda path: dict(database_identity))
    monkeypatch.setattr(host, "no_alias", lambda path: path)
    monkeypatch.setattr(jobs, "scheduler_lock", lambda identity: nullcontext())
    monkeypatch.setattr(jobs, "verified_host", lambda *a: (None, current, None))
    monkeypatch.setattr(sessions, "byma_paper_spot_phase", lambda at: "CLOSED")
    monkeypatch.setattr(workspace, "artifact_root", lambda path: tmp_path)
    def financial(*args):
        calls.append(args)
        return {"scope": probe.FINANCIAL_DETAIL, "months": list(probe.FINANCIAL_MONTHS)}
    monkeypatch.setattr(probe, "monthly_financial_values", financial)
    if drift:
        with pytest.raises(ValueError, match="INSTALLED_RELEASE_OR_PRODUCT_TREE_MISMATCH"):
            probe.financial_values_diagnostic(PRODUCT, tree, REQUEST["slot"], REQUEST)
        assert not calls
    else:
        result = probe.financial_values_diagnostic(PRODUCT, tree, REQUEST["slot"], REQUEST)
        assert result["source_sha"] == build != result["product_sha"]
        assert result["real_orders_sent"] == result["real_orders_sent_after"] == 0
        assert result["provider_requests_generated"] == result["host_db_writes"] == 0
        assert result["browser_used"] is False and len(calls) == 1


def test_timer_properties_keep_literals_and_separate_missing_from_empty():
    commands = []
    literal = "{ OnCalendar=Mon..Fri *-*-* 18:08:00 America/Argentina/Buenos_Aires ; next_elapse=Wed 2026-12-09 21:08:00 UTC }"
    def run(command, **kwargs):
        commands.append((command, kwargs))
        raw = "TimersCalendar=" + literal + "\n"
        if "--all" in command: raw += "TimersMonotonic=\n"
        return SimpleNamespace(returncode=0, stdout=raw.encode())
    result = probe.literal_timer_properties(run=run)
    assert [row["unit"] for row in result["units"]] == list(probe.TIMER_PROPERTY_UNITS)
    assert result["commands"] == len(commands) == 6
    for row in result["units"]:
        assert row["without_all"]["stdout"] == "TimersCalendar=" + literal + "\n"
        assert row["without_all"]["properties"]["TimersCalendar"]["value"] == literal
        assert row["without_all"]["properties"]["TimersMonotonic"] == {"present": False, "empty": False, "value": None,
            "occurrences": 0, "values": []}
        assert row["with_all"]["properties"]["TimersMonotonic"] == {"present": True, "empty": True, "value": "",
            "occurrences": 1, "values": [""]}
    for command, options in commands:
        assert command[:2] == ("/usr/bin/systemctl", "show")
        assert command[2] in probe.TIMER_PROPERTY_UNITS
        assert command[4] == "--property=TimersCalendar,TimersMonotonic"
        assert options["timeout"] == 2 and options["stderr"] == probe.subprocess.DEVNULL
    assert len(json.dumps(result).encode()) < probe.TIMER_PROPERTIES_BYTES


@pytest.mark.parametrize("raw,reason", [("Environment=PRIVATE_TOKEN\n", "TIMER_PROPERTIES_UNEXPECTED_FIELD"),
    ("TimersCalendar=" + "x" * 8193, "TIMER_PROPERTIES_OUTPUT_LIMIT")])
def test_timer_properties_fail_closed_without_exporting_other_fields(raw, reason):
    with pytest.raises(ValueError, match=reason):
        probe.literal_timer_properties(run=lambda *a, **k: SimpleNamespace(returncode=0, stdout=raw.encode()))


def test_timer_vector_occurrences_preserve_two_calendar_and_two_monotonic_structs():
    calendar = ["{ OnCalendar=Mon..Fri *-*-* 17:08:00 America/Argentina/Buenos_Aires ; next_elapse=Wed 2026-12-09 20:08:00 UTC }",
                "{ OnCalendar=Mon..Fri *-*-* 18:08:00 America/Argentina/Buenos_Aires ; next_elapse=Wed 2026-12-09 21:08:00 UTC }"]
    monotonic = ["{ OnBootUSec=1min 30s ; next_elapse=0 }", "{ OnUnitActiveUSec=5min ; next_elapse=0 }"]
    raw = "".join("TimersCalendar=" + value + "\n" for value in calendar)
    raw += "".join("TimersMonotonic=" + value + "\n" for value in monotonic)
    result = probe.literal_timer_properties(run=lambda *a, **k: SimpleNamespace(returncode=0, stdout=raw.encode()))
    for unit in result["units"]:
        for mode in ("without_all", "with_all"):
            assert unit[mode]["stdout"] == raw
            for key, expected in (("TimersCalendar", calendar), ("TimersMonotonic", monotonic)):
                assert unit[mode]["properties"][key] == {"present": True, "empty": False,
                    "occurrences": 2, "values": expected, "value": " ".join(expected)}


def test_timer_total_receipt_limit_is_explicit_without_exporting_partial_output():
    raw = "TimersCalendar=" + "x" * 1000 + "\n"
    assert len(raw.encode()) < 8192
    with pytest.raises(ValueError, match="TIMER_PROPERTIES_RECEIPT_LIMIT"):
        probe.literal_timer_properties(run=lambda *a, **k: SimpleNamespace(returncode=0, stdout=raw.encode()))


def test_timer_request_profile_and_runner_allow_verified_old_installation(monkeypatch, tmp_path):
    from scripts import porota_actions_host as host
    request = tmp_path / "ops/supervision/requests/2026-12-08T18-00.json"
    request.parent.mkdir(parents=True)
    request.write_text(json.dumps(TIMER_REQUEST))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *a, **k: "A\tops/supervision/requests/2026-12-08T18-00.json\n")
    assert probe.request_slot(AT)[1:] == ("20", TIMER_REQUEST)
    tree, output = "b" * 40, tmp_path / "out.json"
    receipt = {"schema": probe.SCHEMA, "slot": TIMER_REQUEST["slot"], "state": "OBSERVED",
        **{key: TIMER_REQUEST[key] for key in ("product_sha", "source_sha", "source_tree", "image_id")},
        "requested_product_sha": PRODUCT, "requested_source_tree": tree, "read_only": True,
        "ppi_watch_queried": False, "orders_guard": "BLOCKED", "real_orders_sent": 0,
        "provider_requests_generated": 0, "real_orders_sent_after": 0, "host_db_writes": 0,
        "browser_used": False, "timer_properties": {"scope": probe.TIMER_PROPERTIES_DETAIL}}
    calls = []
    def transport(ssh, args, **options):
        calls.append((args, options))
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt).encode())
    monkeypatch.setattr(host, "connection", lambda env: nullcontext(([], [], "unused")))
    monkeypatch.setattr(host, "ssh_run", transport)
    monkeypatch.setattr(probe.sys, "argv", ["probe", PRODUCT, tree, str(output)])
    monkeypatch.setattr(probe, "request_slot", lambda _at: (TIMER_REQUEST["slot"], "20", TIMER_REQUEST))
    assert probe.main() == 0
    actual = json.loads(output.read_text())
    assert actual["product_sha"] == TIMER_REQUEST["product_sha"] != actual["requested_product_sha"]
    assert actual["source_sha"] == TIMER_REQUEST["source_sha"]
    assert actual["source_tree"] == TIMER_REQUEST["source_tree"] != actual["requested_source_tree"]
    assert calls[0][0][:3] == ("/usr/bin/timeout", "--kill-after=1s", "25s")
    assert calls[0][1]["timeout"] == 30


@pytest.mark.parametrize("bad", [{"image_id": "oops"}, {"source_sha": "not-a-sha"}, {"extra": True}])
def test_timer_request_requires_exact_installed_coordinates(bad):
    with pytest.raises(ValueError, match="TIMER_PROPERTIES_REQUEST_INVALID"):
        probe.timer_properties_request(TIMER_REQUEST | bad, {"schema": probe.REQUEST, "slot": TIMER_REQUEST["slot"]})
