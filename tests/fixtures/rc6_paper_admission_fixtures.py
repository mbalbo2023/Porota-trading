"""Exact synthetic admission/clock fixture, independent of withdrawn analytics."""
from datetime import datetime, timezone
import json
import bf_production_paper_observer as observer
import rc6_paper_admission_gate as admission

AT = datetime(2026, 11, 24, 14, 30, tzinfo=timezone.utc)
RELEASE = ["a" * 40, "b" * 40]

class ReplayClock(datetime):
    value = AT

    @classmethod
    def now(cls, tz=None):
        return cls.value.astimezone(tz) if tz is not None else cls.value.replace(tzinfo=None)


def _preopen(tmp_path, monkeypatch, *, iol=False):
    receipt_path = tmp_path / "preopen.json"
    state_path = tmp_path / "release-state.json"
    state_path.write_text(json.dumps({
        "candidate_sha": RELEASE[0], "validation_status": "VALIDATED_RUNTIME",
        "mode": "PRODUCTION_PAPER", "real_orders_sent": 0,
    }))
    # Only the modeled operator rearm is injected. Receipt publication, day,
    # clock, release and LIVE PAPER admission use the real implementation.
    monkeypatch.setattr(admission, "evaluate_rearm", lambda **_: (True, "", {}))
    evaluate = admission.admission_status
    monkeypatch.setattr(admission, "admission_status", lambda: evaluate(
        now=ReplayClock.value, candidate_sha=RELEASE[0], receipt_path=receipt_path))
    assert not admission.admission_status()[0]
    preopen = AT.astimezone(admission.TZ).replace(hour=10, minute=21)
    assert observer._market_phase(preopen) == "PREOPEN"
    result = {"status": "GREEN", "phase": "T_MINUS_10"}
    if iol:
        rejected = admission.publish_preopen(result, now=preopen, state_path=state_path, receipt_path=receipt_path)
        assert rejected["reason"] == "PAPER_PREOPEN_PROVIDER_UNAVAILABLE"
        assert not admission.admission_status()[0]
        result["checks"] = {"observer_db": {"market_provider": "PPI"}}
        rejected = admission.publish_preopen(result, now=preopen, state_path=state_path, receipt_path=receipt_path)
        assert rejected["reason"] == "PAPER_PREOPEN_PROVIDER_MISMATCH"
        assert not admission.admission_status()[0]
        result["checks"]["observer_db"]["market_provider"] = "IOL_REST"
    receipt = admission.publish_preopen(result, now=preopen, state_path=state_path, receipt_path=receipt_path)
    assert receipt["status"] == "GO_PAPER_SCALPING"
    assert observer._market_phase(AT.astimezone(admission.TZ)) == "OPEN"
    assert admission.admission_status() == (True, "")
