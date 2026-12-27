"""The native IOL source has no dependency on the experimental worker."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

from rc6_dynamic_universe.common import digest
from rc6_shadow_runtime.persistence import LIVE_SELECTION_SCHEMA
from rc6_shadow_runtime.worker import VERSION

AT = datetime(2026, 12, 21, 21, 36, tzinfo=timezone.utc)
LEGACY_ROOT = "POROTA_IOL_SHADOW_ROOT"


def state(path, doc):
    path.mkdir(parents=True, exist_ok=True)
    (path / "iol_family_reference_latest.json").write_text(json.dumps(doc))


def test_native_family_receipts_are_not_shadow_selection_envelopes(tmp_path, monkeypatch):
    from rc6_fund_paper_runtime import _reference
    from rc6_fixed_income_paper_model import reference_snapshot
    from rc6_shadow_runtime.debt_execution import _receipt_groups, _provider_schedule
    from rc6_caucion_repo_book import _native_reference_offers

    root = tmp_path / "dynamic-shadow"
    store = SimpleNamespace(path=tmp_path / "observer_v17.db")
    monkeypatch.setenv(LEGACY_ROOT, str(root))
    # Copy the exact experimental data shape under the wrong native filename.
    report = {"schema": VERSION, "mode": "SHADOW", "status": "SHADOW_OBSERVING",
              "as_of": AT.isoformat(), "engines": {}, "factual_execution": "NOT_CALLED",
              "provider_requests": 0, "real_orders_sent": 0, "real_routes": "NOT_CALLED"}
    envelope = {"schema": LIVE_SELECTION_SCHEMA, "report": report,
                "sha256": digest(report), "source_sha": "a" * 40, "source_tree": "b" * 40,
                "retained_receipt": {"status": "RETENTION_UNAVAILABLE"}}
    for shadow_doc in (envelope, report):
        state(root, shadow_doc)
        with pytest.raises(ValueError, match="FCI_NATIVE_REFERENCE_UNVERIFIED"):
            _reference(store)
        # The FI reader only sees raw JSON; the economic selector extracts no
        # native rows from either experimental envelope or inner report.
        groups = _receipt_groups(reference_snapshot(store), AT)
        assert groups == {}
        key = ("SYNTH", "BONOS", "BYMA", "ARS", "A-24HS")
        with pytest.raises(ValueError, match="FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED"):
            _provider_schedule(groups.get(key, ()), shadow_doc.get("source"), key, None, AT)
        # Caucion checks native source/schema before consulting its DB.
        assert _native_reference_offers(store, None, AT) == (
            [], ["IOL_REPO_REFERENCE_SOURCE_UNVERIFIED"])

    # The legacy variable's name alone is not a source discriminator:
    # a native collector receipt still passes the FCI source gate.
    native = {"schema": "rc6-iol-family-reference-v1", "source": "IOL_REST",
              "real_money_authorized": False, "decision_effect": "OBSERVE_ONLY"}
    native_root = tmp_path / "market"
    monkeypatch.setenv(LEGACY_ROOT, str(native_root))
    state(native_root, native)
    assert _reference(store)[0] == native


def test_paper_operational_owner_rejects_legacy_root_in_dynamic_shadow(tmp_path, monkeypatch):
    from cg_paper_workspace import artifact_root
    from rc6_paper_selection_contract import root
    from rc6_shadow_runtime.worker import ShadowRuntime

    db = tmp_path / "observer_v17.db"
    db.touch()
    shadow = artifact_root(db) / "dynamic-shadow"
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv(LEGACY_ROOT, str(shadow))
    with pytest.raises(ValueError, match="PAPER_SELECTION_SHADOW_ANALYTICS_SOURCE_FORBIDDEN"):
        ShadowRuntime(db, evidence_root=root(db), paper_selection_owner=True)
