"""Retired experiment producers cannot become a dashboard authority."""
import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from rc6_trader_dashboard.navigation import CANONICAL_PATHS
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.routes import build_page
from rc6_trader_dashboard import counterfactuals as cf

NOW = datetime(2026, 12, 27, 15, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    path = tmp_path / "observer.db"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE paper_decisions (
          id INTEGER PRIMARY KEY,source TEXT,strategy_version TEXT,decision_key TEXT,
          decided_at TEXT,symbol TEXT,action TEXT,score TEXT,reason TEXT,features_json TEXT)""")
        conn.execute("INSERT INTO paper_decisions VALUES (1,'PRODUCTION_PAPER','BASE','p',?,'PAPER-FIXTURE','HOLD','20','TEST','{}')", (NOW.isoformat(),))
        conn.execute("INSERT INTO paper_decisions VALUES (2,'SHADOW','REMOVED','s',?,'RETIRED-FIXTURE','BUY','90','TEST','{}')", (NOW.isoformat(),))
    return path


@pytest.mark.parametrize("path,params,status", [
    ("/trading", {"family_view": "shadow"}, 410),
    ("/trading", {"family_view": "motores"}, 410),
    ("/universo/familias", {"family_view": "shadow"}, 410),
    ("/universo/familias", {"family_view": "motores"}, 410),
    ("/analitica/experimentos", {}, 404),
    ("/riesgo/event-risk", {}, 404),
    ("/validacion", {}, 404),
    ("/sistema/validacion", {}, 404),
    ("/analitica/contrafactuales", {"channel": "receipts"}, 410),
    ("/analitica/contrafactuales", {"channel": "receipt-history"}, 410),
])
def test_retired_view_cannot_fall_back_to_a_legacy_renderer(db, path, params, status):
    with pytest.raises(HTTPException) as exc:
        build_page(path, params, db)
    assert exc.value.status_code == status


def test_paper_decisions_exclude_retired_source(db):
    with Store(db, now=NOW) as store:
        page = Projection(store).decisions()
    assert page.state == "AVAILABLE"
    assert page.total == 1
    assert [row["symbol"] for row in page.rows] == ["PAPER-FIXTURE"]
    assert page.rows[0]["decision_source"] == "PRODUCTION_PAPER"


def test_all_active_pages_do_not_consume_old_artifacts(db, monkeypatch, tmp_path):
    retired = tmp_path / "retired"
    retired.mkdir()
    (retired / "CURRENT.json").write_text('{"generation_id":"CANARY-RETIRED"}')
    monkeypatch.setenv("POROTA_SHADOW_RUNTIME_ROOT", str(retired))
    real_open = Path.open

    def no_retired_open(self, *args, **kwargs):
        assert retired not in self.parents and self != retired
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_retired_open)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    variants = [(path, {}) for path in CANONICAL_PATHS]
    variants += [("/trading", {"family_view": "fuentes"}),
                 ("/universo/familias", {"family_view": "fuentes"}),
                 ("/trading", {"inversion": "cartera"})]
    variants += [("/analitica/contrafactuales", {"channel": channel})
                 for channel in ("profiles", "gates", "exits", "rendimiento", "momento")]
    for path, query in variants:
        html, _ = build_page(path, query, db)
        assert "PAPER ONLY" in html, (path, query)
        for forbidden in ("CANARY-RETIRED", "RETIRED-FIXTURE", "PAPER / SHADOW ONLY",
                          "family_view=motores", "family_view=shadow", "Aprendizaje SHADOW",
                          "Archivo integral SHADOW", "Experimentos SHADOW", "M0–M11", "Recibos M0 a M11", "validation-M0-dialog"):
            assert forbidden not in html, (path, query, forbidden)
    assert before == hashlib.sha256(db.read_bytes()).hexdigest()


def test_cf_profile_page_does_not_fallback_to_old_publication(db, monkeypatch):
    monkeypatch.setattr(cf, "_profile_page", lambda p: {"close_store": False})

    def unexpected(*args, **kwargs):
        raise AssertionError("No fallback to a legacy artifact")

    monkeypatch.setattr(Projection, "bounded_file", unexpected)
    with Store(db, now=NOW) as store:
        page = cf.profile_decisions(Projection(store))
    assert page.state == "NO_VERIFICADO"
    assert page.total is None and not page.rows


def test_cf_profile_page_preserves_verified_closure_and_its_receipt(db, monkeypatch):
    rows = [{"decision_key": "p", "factual_decision": "HOLD"}]
    cut = dict(close_store=True, source="counterfactual_learning.sqlite",
               decision_rows=rows, decision_total=1, state="AVAILABLE", as_of=NOW.isoformat(),
               reason="VERIFIED", session="2026-12-24", rules="v2", revision=1)
    monkeypatch.setattr(cf, "_profile_page", lambda p: cut)
    with Store(db, now=NOW) as store:
        page = cf.profile_decisions(Projection(store))
    assert page.rows == rows and page.total == 1 and page.state == "AVAILABLE"
    assert (page.learning_session, page.learning_rules, page.learning_revision) == ("2026-12-24", "v2", 1)


def test_legacy_decision_provenance_not_counted_in_factual_signal_scope(db):
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO paper_decisions VALUES (3,'LEGACY_IMPORT','LEGACY','l',?,'LEGACY-FIXTURE','HOLD','20','TEST','{}')", (NOW.isoformat(),))
    with Store(db, now=NOW) as store:
        projection = Projection(store)
        assert {row["symbol"] for row in projection.decisions().rows} == {"PAPER-FIXTURE", "LEGACY-FIXTURE"}
        assert {row["symbol"] for row in projection.decisions(paper_only=True).rows} == {"PAPER-FIXTURE"}


def test_active_terminal_has_no_import_edge_to_retired_renderers_or_producers():
    import ast
    package = Path(__file__).resolve().parents[1] / "rc6_trader_dashboard"
    retired = {"rc6_shadow_runtime", "rc6_shadow_profiles", "generation", "deferred",
               "experiments", "family_execution", "ez_iol_shadow_validation_view_rc6"}
    for file in package.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imports = {name.name.split(".")[0] for name in node.names}
            elif isinstance(node, ast.ImportFrom):
                imports = {(node.module or "").split(".")[0]}
            else:
                continue
            assert not (imports & retired), (file.name, node.lineno, imports)

def test_campaign_routes_are_not_registered_or_rendered_and_paper_safety_remains(db):
    import o_dashboard
    from rc6_trader_dashboard.navigation import CANONICAL_PATHS, LEGACY
    assert '/validacion' not in LEGACY
    assert '/sistema/validacion' not in CANONICAL_PATHS
    assert {route.path for route in o_dashboard.app.routes}.isdisjoint({'/validacion', '/sistema/validacion'})
    html, _ = build_page('/sistema/evidencia', {}, db)
    assert 'evidencia-ordenes-reales' in html and 'evidencia-selector-paper' in html
    assert 'PAPER ONLY' in html
    assert 'M0–M11' not in html
    assert '/sistema/validacion' not in html
    for channel in ('resultados','profiles','gates','exits','rendimiento'):
        html, _ = build_page('/analitica/contrafactuales', {'channel': channel}, db)
        assert 'PAPER ONLY' in html
        assert 'channel=receipts' not in html and 'channel=receipt-history' not in html
