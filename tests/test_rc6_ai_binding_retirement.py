"""Only configured binding AI may run; its receipt belongs to the PAPER gate."""
import json
from decimal import Decimal as D
import sqlite3

import pytest

from be_paper_engine import PaperBroker, PaperStore, Quote


@pytest.mark.parametrize("mode,verdict,expected_calls,expected_attempt", [
    ("OFF", "APPROVE", 0, 1),
    ("BINDING", "APPROVE", 1, 1),
    ("BINDING", "VETO", 1, 0),
    ("BINDING", "ERROR", 1, 0),
    ("BINDING", "MALFORMED", 1, 0),
])
def test_optional_duplicate_is_absent_and_binding_receipt_is_canonical(
    tmp_path, monkeypatch, mode, verdict, expected_calls, expected_attempt
):
    path = tmp_path / "paper.sqlite"
    store = PaperStore(str(path))
    with sqlite3.connect(path) as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_shadow_evaluations'").fetchone()
        conn.execute("CREATE TABLE ai_shadow_evaluations (id INTEGER, marker TEXT)")
        conn.execute("INSERT INTO ai_shadow_evaluations VALUES (1, 'historic')")
    store = PaperStore(str(path))
    calls, attempts = [], []

    class Gate:
        def evaluate(self, *args):
            calls.append(1)
            if verdict == "ERROR":
                raise OSError("synthetic provider unavailable")
            if verdict == "MALFORMED":
                return None
            return {"decision": verdict, "score": 1, "veto": verdict != "APPROVE",
                    "reason": "synthetic result", "model": "fixture", "raw": {"ignored": True}}

    broker = PaperBroker(store, ai_gate=Gate(), ai_mode=mode, economics_mode="BINDING")
    monkeypatch.setattr(broker, "_candidate_economics", lambda *args: {"passed": True})
    monkeypatch.setattr(broker, "_fixed_income_entry_plan", lambda *args: None)
    def admit(*args):
        attempts.append(1)
        return False, "SYNTHETIC_PATRIMONIAL_BLOCK", None
    monkeypatch.setattr(broker, "admit_paper_candidate", admit)
    at = "2026-12-24T15:00:00+00:00"
    q = Quote("GGAL", "ACCIONES", "A-24HS", D(100), D(99), D(101), D(10), D(10),
              at, currency="ARS", market="BYMA", book_at=at, trade_at=at, last_kind="TRADE")
    broker._finish_paper_decision(q, "test-key", "BUY", D(".9"), "synthetic", {}, True, "")
    assert len(calls) == expected_calls and len(attempts) == expected_attempt
    with sqlite3.connect(path) as conn:
        actual, detail = conn.execute("SELECT ai_gate,detail_json FROM trade_gate_evaluations").fetchone()
        assert actual == ("NOT_USED" if mode == "OFF" else "APPROVE" if verdict == "APPROVE" else "VETO")
        if expected_calls:
            assert json.loads(detail)["gemini"]["decision"] == actual
        assert conn.execute("SELECT COUNT(*) FROM decision_evidence_snapshots").fetchone() == (1,)
        assert conn.execute("SELECT * FROM ai_shadow_evaluations").fetchall() == [(1, "historic")]
        assert conn.execute("SELECT real_orders_sent FROM observer_state").fetchone() == (0,)


def test_old_optional_ai_mode_cannot_be_enabled(tmp_path):
    with pytest.raises(ValueError, match="PAPER_AI_GATE_MODE"):
        PaperBroker(PaperStore(str(tmp_path / "paper.sqlite")), ai_mode="SHADOW")
