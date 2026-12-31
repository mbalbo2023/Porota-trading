"""Native reports must not publish from a filtered, ambiguous PAPER state."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3
import time

import pytest
import rc6_counterfactual_close as counterfactual
import rc6_monthly_learning as monthly
import rc6_paper_retrospective as retrospective
import rc6_scalping_retrospective as scaling
from test_rc6_counterfactual_close import source as counterfactual_source
from test_rc6_monthly_learning import paper as monthly_source
from test_rc6_paper_retrospective import native as retrospective_source
from test_rc6_scalping_retrospective import setup as scaling_setup, AT as SCALPING_AT

CLOSE = datetime(2026, 12, 2, 21, 25, tzinfo=timezone.utc)


def corrupt(path, kind):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("ALTER TABLE observer_state RENAME TO observer_state_old")
        columns = [row[1] for row in db.execute("PRAGMA table_info(observer_state_old)")]
        db.execute("CREATE TABLE observer_state (" + ",".join(columns) + ")")
        db.execute("INSERT INTO observer_state SELECT * FROM observer_state_old")
        db.execute("DROP TABLE observer_state_old")
        if kind == "extra":
            db.execute("INSERT INTO observer_state SELECT * FROM observer_state")
            db.execute("UPDATE observer_state SET id=2,real_orders_sent=1 WHERE rowid=2")
        else:
            db.execute("UPDATE observer_state SET id=1.0")


@pytest.mark.parametrize("kind", ["extra", "real_id"])
def test_counterfactual_admission_refuses_invalid_proof(counterfactual_source, tmp_path, kind):
    path, _ = counterfactual_source
    corrupt(path, kind)
    with pytest.raises(counterfactual.SnapshotError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
        counterfactual.materialize(at=CLOSE, root=tmp_path / "reports")


@pytest.mark.parametrize("kind", ["extra", "real_id"])
def test_monthly_publication_refuses_invalid_proof(monthly_source, tmp_path, kind):
    path, _ = monthly_source
    corrupt(path, kind)
    with pytest.raises(ValueError, match="MONTHLY_PAPER_STATE_UNVERIFIED"):
        monthly.materialize(at=CLOSE, root=tmp_path / "reports")


@pytest.mark.parametrize("kind", ["extra", "real_id"])
def test_paper_retrospective_refuses_invalid_proof(retrospective_source, tmp_path, kind):
    path, _ = retrospective_source
    corrupt(path, kind)
    with pytest.raises(ValueError, match="RETROSPECTIVE_PAPER_STATE_UNVERIFIED"):
        retrospective.materialize(at=CLOSE, root=tmp_path / "reports")


@pytest.mark.parametrize("kind", ["extra", "real_id"])
def test_scalping_retrospective_refuses_invalid_proof(tmp_path, monkeypatch, kind):
    store = scaling_setup(tmp_path, monkeypatch)
    corrupt(store.path, kind)
    with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED"):
        scaling.materialize(at=SCALPING_AT + timedelta(minutes=1), root=tmp_path / "reports")


@pytest.mark.parametrize("kind", ["extra", "real_id"])
def test_counterfactual_rechecks_same_cut_proof(counterfactual_source, tmp_path, kind):
    path, _ = counterfactual_source
    corrupt(path, kind)
    target = tmp_path / "learning.db"
    with closing(counterfactual._writer(target)) as out:
        day = CLOSE.astimezone(counterfactual.ART).date()
        with pytest.raises(counterfactual.SnapshotError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
            counterfactual._run(path, out, CLOSE, day, time.monotonic() + 10)
