"""Dashboard compatibility reader consumes only a committed postclose generation."""
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

import rc6_counterfactual_close as close
import rc6_counterfactual_learning as counterfactual
import rc6_counterfactual_profiles as evaluator
from rc6_decision_evidence_report import build, write
from tests.test_rc6_counterfactual_close import FIRST, NOW, add, native_spot_clock, source


def test_missing_closure_is_fail_closed(source, tmp_path):
    view = counterfactual.read(tmp_path)
    assert view["available"] is False
    assert view["counts"] == {} and view["rows"] == []
    page = counterfactual.read_bounded(root=tmp_path, as_of=NOW)
    assert page["state"] == "NO_VERIFICADO"
    assert page["total"] is None and page["decision_total"] is None
    assert page["counts"] == {} and page["rows"] == []
    assert not (tmp_path / close.DB_NAME).exists()


def test_requires_contemporaneous_native_frozen_evidence(source, tmp_path):
    _, db = source

    # A self-asserted comparison flag cannot replace the causal clock and
    # frozen inputs. The postclose writer must preserve the reason why.
    def late_book(data):
        native_spot_clock(data)
        data["quote_used"]["book_at"] = (FIRST + timedelta(seconds=2)).isoformat()
        data["comparable"] = True

    add(db, "late-book", change=late_book, signed=True)
    add(db, "unsigned", change=lambda data: data.update(comparable=True))
    db.commit()
    cut = close.materialize(at=NOW, root=tmp_path)
    assert cut["decisions"] == 2
    page = counterfactual.read_bounded(root=tmp_path, as_of=NOW)
    assert page["counts"]["INSUFFICIENT_EVIDENCE"] == 6
    assert {r["decision_key"]: r["reason"] for r in page["rows"]} == {
        "late-book": "DECISION_QUOTE_AFTER_RECEIPT",
        "unsigned": "COUNTERFACTUAL_CAPTURE_NOT_CURRENT",
    }
    assert all(r["entry_authority"] is False for r in page["rows"])


def test_keeps_committed_counterfactual_observational(source, tmp_path, monkeypatch):
    _, db = source
    add(db, "native", signed=True)
    db.commit()
    before = tuple(db.execute("SELECT * FROM decision_evidence_snapshots"))
    receipt = close.materialize(at=NOW, root=tmp_path)
    assert receipt["decisions"] == 1
    assert receipt["rules"] == close.RULES
    # Reading this committed generation cannot evaluate any live profiles.
    monkeypatch.setattr(evaluator, "evaluate_profiles", lambda *a, **k: pytest.fail("reader computed a profile"))
    assert counterfactual.read_bounded(root=tmp_path, as_of=FIRST)["state"] == "NO_VERIFICADO"
    page = counterfactual.read_bounded(root=tmp_path, as_of=NOW)
    assert page["state"] == "HISTORICAL_OBSERVABLE" and page["total"] == 3
    assert page["manifest"] == receipt["manifest"]
    assert page["counts"]["WOULD_WARN"] == 2
    assert all(r["original_decision"] == "HOLD" and r["entry_authority"] is False for r in page["rows"])
    monkeypatch.setattr(counterfactual, "datetime", SimpleNamespace(now=lambda _: NOW))
    view = counterfactual.read(tmp_path)
    assert view["available"] is True and view["rows"] == page["rows"]
    assert view["policy"] == "READ_ONLY_NO_DECISION_OR_PARAMETER_CHANGE"
    assert tuple(db.execute("SELECT * FROM decision_evidence_snapshots")) == before
    assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_never_falls_back_to_legacy_or_factual_decision_publication(source, tmp_path, monkeypatch):
    _, db = source
    add(db, "native", signed=True)
    db.commit()
    report = build(as_of=FIRST)
    assert report["decisions"][0]["state"] == "VERIFIED"
    assert "profiles" not in report["decisions"][0]
    # The two old standalone projections and a valid factual report with
    # injected profile hints do not constitute a committed closure.
    report["decisions"][0]["profiles"] = [{
        "name": "SHADOW_BALANCED_V1", "state": "EVALUATED",
        "action": "CANDIDATE_OPEN", "reason": "PROFILE_ENTRY_CRITERIA_MET",
    }]
    write(report, root=tmp_path)
    (tmp_path / "decision_evidence_counterfactual_latest.json").write_text(json.dumps(report))
    (tmp_path / "counterfactual_learning_rc6.json").write_text(json.dumps({
        "entries": [{"candidate_id": "legacy", "symbol": "GGAL",
                     "original_decision": "HOLD", "comparable": True,
                     "evidence_at": FIRST.isoformat(), "compared_at": FIRST.isoformat(),
                     "outcome": "WOULD_CONFIRM"}]
    }))
    monkeypatch.setattr(evaluator, "evaluate_profiles", lambda *a, **k: pytest.fail("reader computed a profile"))
    view = counterfactual.read(tmp_path)
    assert view["available"] is False and view["rows"] == [] and view["counts"] == {}
    assert counterfactual.read_bounded(root=tmp_path, as_of=NOW)["total"] is None
    assert not (tmp_path / close.DB_NAME).exists()
    assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
