"""Architecture regression: preserve native behavior while cutting runtime import cycles."""
import hashlib
from datetime import datetime, timezone

import pytest


def test_storage_ports_preserve_identity_and_fail_closed(tmp_path, monkeypatch):
    from rc6_workspace_path_policy import artifact_root, database_path
    from cg_paper_workspace import artifact_root as old_root, database_path as old_db
    from rc6_sqlite_snapshot_contract import SnapshotError
    from rc6_audit_evidence.sqlite_scratch import SnapshotError as old_error
    from rc6_learning_storage import clock
    assert old_root is artifact_root and old_db is database_path
    assert old_error is SnapshotError
    assert database_path({"DATA_DIR": str(tmp_path)}) == tmp_path / "paper_v17/observer_v17.db"
    target = database_path({"PAPER_V17_DB_PATH": str(tmp_path / "active.db"),
                            "PAPER_DB_PATH": str(tmp_path / "legacy.db")})
    assert target == tmp_path / "active.db"
    assert artifact_root(target) == target.parent / "artifacts" / target.name
    with pytest.raises(ValueError, match="PAPER_V17_LEGACY_PATH_FORBIDDEN"):
        artifact_root(tmp_path / "observer_production.db")
    with pytest.raises(old_error, match="DECISION_TIMEZONE_MISSING"):
        clock("2026-12-27T12:00:00")

    # Configured scratch must use the exact neutral path resolver; never even
    # import the writer/bootstrap facade. Keep limits and alias checks intact.
    import builtins
    import os
    from rc6_audit_evidence import sqlite_scratch as scratch
    for key in tuple(os.environ):
        if key.startswith(scratch.ENV_PREFIX):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(target))
    configured_root = artifact_root(target) / "sqlite-read-scratch"
    monkeypatch.setenv(scratch.ENV_PREFIX + "ROOT", str(configured_root))
    monkeypatch.setenv(scratch.ENV_PREFIX + "MAX_BYTES", str(scratch.DEFAULT_BYTES))
    monkeypatch.setenv(scratch.ENV_PREFIX + "RESERVE_BYTES", str(scratch.RESERVE_BYTES))
    monkeypatch.setenv(scratch.ENV_PREFIX + "MIN_FREE_INODE_PERCENT",
                       str(scratch.MIN_FREE_INODE_PERCENT))
    original_import = builtins.__import__
    def reject_writer_import(name, *args, **kwargs):
        assert name not in {"cg_paper_workspace", "be_paper_engine"}
        return original_import(name, *args, **kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(builtins, "__import__", reject_writer_import)
        assert scratch._configuration(None, None, None, None) == (
            configured_root,
            (scratch.DEFAULT_BYTES, scratch.RESERVE_BYTES, scratch.MIN_FREE_INODE_PERCENT))
        with pytest.raises(SnapshotError, match="SCRATCH_CANONICAL_ROOT_REQUIRED"):
            scratch._configuration(tmp_path / "foreign", None, None, None)
        with pytest.raises(SnapshotError, match="SCRATCH_RUNTIME_BUDGET_WEAKENING_FORBIDDEN"):
            scratch._configuration(None, scratch.DEFAULT_BYTES + 1, None, None)
        alias = tmp_path / "alias.db"
        alias.symlink_to(target)
        scoped.setenv("PAPER_V17_DB_PATH", str(alias))
        with pytest.raises(SnapshotError, match="SCRATCH_CANONICAL_ROOT_REQUIRED"):
            scratch._configuration(None, None, None, None)
    assert not target.exists() and not configured_root.exists()


def test_serialization_contract_preserves_exact_historical_receipts():
    from bl_candle_engine import canonical as old_json, fingerprint as old_fp, stamp as old_stamp
    from rc6_receipt_primitives import canonical, fingerprint, stamp
    assert old_json is canonical and old_fp is fingerprint and old_stamp is stamp
    witness = {"settlement": "A-24HS", "symbol": "BÁ", "quantity": "10"}
    expected = '{"quantity":"10","settlement":"A-24HS","symbol":"BÁ"}'
    assert canonical(witness) == expected
    assert fingerprint(witness) == hashlib.sha256(expected.encode()).hexdigest()
    assert stamp("2026-12-27T12:00:00-03:00") == "2026-12-27T15:00:00.000000+00:00"
    with pytest.raises((ValueError, TypeError)):
        canonical({"quantity": float("nan")})


def test_debt_acquisition_and_paper_share_pinned_terms_one_owner():
    import rc6_fixed_income_paper_contract as paper
    import rc6_iol_debt_asset_capture as capture
    import rc6_fixed_income_terms_contract as terms
    from rc6_iol_family_reference import iol_payment_currency as legacy_currency
    from iol_rest_readonly_rc6 import SYMBOL as legacy_symbol
    from rc6_iol_identity_primitives import SYMBOL, iol_payment_currency
    assert legacy_currency is iol_payment_currency
    assert legacy_symbol is SYMBOL
    assert not SYMBOL.fullmatch("AL30\n")
    assert iol_payment_currency("CCL") == "USD_CCL"
    assert iol_payment_currency("unsupported") is None
    for name in ("_market", "_source_date", "_coverage_at", "_receipt_groups",
                 "_key", "_archived_schedule", "_schedule"):
        assert getattr(paper, name) is getattr(capture, name) is getattr(terms, name)
    for path, digest in ((terms.MARKET_FILE, terms.MARKET_SHA256),
                         (terms.SCHEDULE_FILE, terms.SCHEDULE_SHA256), *terms.SUPPLEMENTS):
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    cut = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    assert terms._coverage_at(cut) == paper._coverage_at(cut)

def test_scalping_reason_map_has_one_presentation_owner():
    from rc6_trader_dashboard import paper_reason_labels, views_trading
    assert views_trading.SCALPING_REASONS is paper_reason_labels.SCALPING_REASONS
    assert set(paper_reason_labels.SCALPING_REASONS) == {
        "IOL_SCALPING_WINDOW_WARMING", "IOL_INTERVAL_VOLUME_UNVERIFIED",
        "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE", "IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES",
        "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE", "IOL_SCALPING_REST_CONFIRMATION_PENDING",
        "IOL_SCALPING_EVALUATING",
    }
