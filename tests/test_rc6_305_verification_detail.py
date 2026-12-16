"""Verification vetoes bind to both receipts. No change to admission or account state."""
from datetime import datetime
import hashlib
import json
import sqlite3
import pytest

import be_paper_engine as engine
import rc6_fixed_income_paper_model as model
import rc6_paper_causal_decision_receipt as causal
from tests.test_rc6_302_debt_capacity import POLICY
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway
from tests.test_rc6_native_fixed_income_paper_model import AT, contract, current_quote, model_env


@pytest.mark.parametrize("exc,expected", [
    (ValueError("FI_IOL_ENTRY_BOOK_OR_TRADE_STALE"), "FI_IOL_ENTRY_BOOK_OR_TRADE_STALE"),
    (ValueError("FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION"), "FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION"),
    (ValueError("FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION"), "FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION"),
    (ValueError("FI_MODEL_CHANGED_BEFORE_ADMISSION"), "FI_MODEL_CHANGED_BEFORE_ADMISSION"),
    (ValueError("FI_IOL_ENTRY_BOOK_OR_TRADE_STALE PRIVATE"), "UNCLASSIFIED"),
    (OSError("PRIVATE"), "IO_ERROR"),
    (KeyError("PRIVATE"), "MISSING_FIELD"),
    (TypeError("PRIVATE"), "TYPE_ERROR"),
    (json.JSONDecodeError("PRIVATE", "PRIVATE", 0), "INVALID_JSON"),
])
def test_restricted_verification_fields(exc, expected):
    why = engine._specialized_failure_detail(exc, "FI_SIGNAL", "PRIVATE")
    assert why == dict(stage="FI_SIGNAL", reason=expected, checked_at=None, entry_authority=False)


@pytest.mark.parametrize("primary,expected", [
    (sqlite3.SQLITE_BUSY, "SQLITE_BUSY"), (sqlite3.SQLITE_LOCKED, "SQLITE_LOCKED"),
    (sqlite3.SQLITE_IOERR, "SQLITE_IOERR"), (sqlite3.SQLITE_CORRUPT, "SQLITE_CORRUPT"),
    (sqlite3.SQLITE_FULL, "SQLITE_FULL"), (sqlite3.SQLITE_ERROR, "SQLITE_ERROR"),
])
def test_sqlite_codes_only(primary, expected):
    problem = sqlite3.OperationalError("PRIVATE")
    problem.sqlite_errorcode = primary | 0x100
    why = engine._specialized_failure_detail(problem, "FROZEN_DECISION", None)
    assert why == dict(stage="FROZEN_DECISION", reason=expected, checked_at=None, entry_authority=False)


@pytest.mark.parametrize("fault,expected", [
    ("FI_IOL_ENTRY_BOOK_OR_TRADE_STALE", "FI_IOL_ENTRY_BOOK_OR_TRADE_STALE"),
    ("FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION", "FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION"),
    ("PRIVATE", "UNCLASSIFIED"),
])
def test_verified_hold_persists_cause_in_gate_and_evidence(
        tmp_path, tmp_path_factory, monkeypatch, model_env, fault, expected):
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", POLICY)
    spec = contract("AL30", "BONOS")
    checks = []

    def reject(store, quote, plan, evidence, at, **kwargs):
        checks.append(at)
        raise ValueError(fault)

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        store = engine.PaperStore(str(tmp_path / "verification.sqlite"))
        broker = engine.PaperBroker(store, initial_cash="1000000", risk_pct=".002",
                                    economics_mode="BINDING", clock_fn=lambda: AT.isoformat())
        store.add_quote(q)
        monkeypatch.setattr(model, "verify_admission", reject)
        broker.on_quote(q)
        assert checks == [AT.isoformat()]
        with store.connect() as db:
            row, = db.execute("""SELECT g.final_result,g.reason,g.detail_json,s.payload_json,s.payload_sha256
                FROM trade_gate_evaluations g JOIN decision_evidence_snapshots s USING(decision_key)""")
            assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert not store.open_positions()
        assert tuple(row[:2]) == ("BLOCKED", "PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED")
        assert hashlib.sha256(row[3].encode()).hexdigest() == row[4]
        gate = json.loads(row[2])["specialized_verification"]
        assert gate == json.loads(row[3])["inputs_used"]["specialized_verification"]
        assert gate == dict(stage="FI_MODEL", reason=expected, checked_at=AT.isoformat(), entry_authority=False)
        assert "PRIVATE" not in json.dumps(gate)
        assert datetime.fromisoformat(gate["checked_at"]) == AT
