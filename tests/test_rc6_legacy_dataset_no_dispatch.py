"""Legacy GET denial must precede DB/provider work, retaining ASGI auth.

Exercise exact checked-out handlers and middleware in an isolated FastAPI app;
only unrelated projection/provider functions are replaced. Real SQLite uses an
empty temporary legacy path, never a production DB. No full legacy module boot.
"""
from contextlib import ExitStack
from datetime import date, datetime, timedelta
import ast
import importlib.util
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import ModuleType, SimpleNamespace
from typing import Optional
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import (HTMLResponse, JSONResponse, RedirectResponse,
                               PlainTextResponse, Response, FileResponse, StreamingResponse)
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-token-for-route-regression-" + "T" * 40
ROUTES = {
    "/api/dashboard": "dashboard_json",
    "/api/learning-logs": "learning_logs",
    "/api/observation-instruments": "observation_instruments",
    "/api/failed-notifications": "failed_notifications",
    "/api/v16/estado": "estado_detallado",
    "/api/v15/estado": "estado_v15",
    "/reports/monthly": "download_monthly_report",
}
DENIAL = {"error": "LEGACY_DATASET_NOT_AVAILABLE_IN_PRODUCTION_PAPER",
          "detail": "Este endpoint pertenece al motor legacy y no describe el estado operativo RC6. Usar /api/observer/state.",
          "mode": "PRODUCTION_PAPER"}


def _functions(file, names, scope, *, optional=()):
    tree = ast.parse((ROOT / file).read_bytes(), filename=file)
    selected = [f for f in tree.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                and f.name in set(names) | set(optional)]
    assert set(names) <= {f.name for f in selected}
    exec(compile(ast.Module(body=selected, type_ignores=[]), file, "exec"), scope)


class LegacyDatasetNoDispatch(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.database = self.root / "legacy" / "trading_system.db"
        self.events = []
        self.stack.enter_context(patch.dict(os.environ, {
            "DB_PATH": str(self.database), "DASHBOARD_ACCESS_TOKEN": TOKEN,
            "DASHBOARD_SESSION_STORE": str(self.root / "sessions.json"),
            "DASHBOARD_SESSION_HOURS": "0", "ENVIRONMENT": "SANDBOX"}))
        # Auth, legacy SQLite and exact status function remain real, confined
        # to a new temporary root. Only the dotenv loader and risk guardian
        # are simulated; importing no operational provider or legacy engine.
        stub = ModuleType("dotenv")
        stub.load_dotenv = lambda *args, **kwargs: None
        risk = ModuleType("p_risk_guardian")
        risk.is_halted = lambda: False
        risk.halt_reason = lambda: ""
        contract = ModuleType("bs_instrument_contracts")
        contract.CASH_CURRENCIES = ("ARS", "USD", "USD_MEP", "USD_CCL")
        self.stack.enter_context(patch.dict(sys.modules, {
            "dotenv": stub, "p_risk_guardian": risk,
            "bs_instrument_contracts": contract}))
        self.auth = self._load("ay_dashboard_auth", "ay_dashboard_auth.py")
        self.acdb = self._load("ac_db", "ac_db.py")
        self._load("ag_kill_switch_supervisor", "ag_kill_switch_supervisor.py")
        self.navigation = self._load("_legacy_regression_navigation", "rc6_trader_dashboard/navigation.py")
        for module, members in {
            "af_model_registry": ["get_status", "historial"], "ad_macro_history": ["get_macro_context", "estado_fuentes"],
            "at_model_discovery": ["estado"], "av_rofex_client": ["estado"],
            "ae_ppi_api_watch": ["cambios_recientes"], "z_reports_engine": ["generate_monthly_html_report"],
        }.items():
            fake = ModuleType(module)
            for name in members:
                def record(*args, _key=f"{module}.{name}", **kwargs):
                    self.events.append(_key)
                    return "fixture" if _key.startswith("z_reports_engine") else {}
                setattr(fake, name, record)
            self.stack.enter_context(patch.dict(sys.modules, {module: fake}))
        self.headers = {"Authorization": "Bearer " + TOKEN}

    def _load(self, name, file):
        spec = importlib.util.spec_from_file_location(name, ROOT / file)
        module = importlib.util.module_from_spec(spec)
        self.stack.enter_context(patch.dict(sys.modules, {name: module}))
        spec.loader.exec_module(module)
        return module

    def _query(self, sql, params=()):
        self.events.append("legacy_query")
        with self.acdb.connect() as conn:
            try:
                return conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []

    def _app(self, *, managed=True):
        app = FastAPI()
        bg = ModuleType("_legacy_regression_bg")
        common = dict(Request=Request, Header=Header, Query=Query, Optional=Optional,
                      HTMLResponse=HTMLResponse, Response=Response, RedirectResponse=RedirectResponse,
                      HTTPException=HTTPException, JSONResponse=JSONResponse, FileResponse=FileResponse,
                      StreamingResponse=StreamingResponse, PlainTextResponse=PlainTextResponse, urlencode=urlencode)
        pages = {name: lambda *a, **k: "fixture" for name in (
            "home_page", "live_page", "paper_page", "health_page", "scalping_page",
            "history_page", "learning_page", "telegram_page", "logs_page", "config_page")}
        bg.__dict__.update(common, **pages, _installed=False,
                           MODE_INFO={"PRODUCTION_PAPER": ("PAPER", "")},
                           _effective_mode=lambda: "PRODUCTION_PAPER",
                           snapshot=lambda **kw: {"state": "canonical"},
                           _authorize=lambda checker, request, token, authorization: checker(token, authorization))
        _functions("bg_paper_dashboard.py", ["install"], bg.__dict__, optional=("legacy_dataset_unavailable",))
        scope = dict(common, app=app, bg_paper_dashboard=bg, ac_db=self.acdb,
                     _query=self._query, _day_summary=lambda day: self._query("SELECT 1"),
                     date=date, datetime=datetime, timedelta=timedelta, VERSION="fixture",
                     SESSION_COOKIE_NAME="porota_dashboard_session")
        _functions("o_dashboard.py", ["token_inicial_a_sesion", "_check_auth", *ROUTES.values()], scope)
        if managed:
            bg.install(app, scope["_check_auth"])
        # Real canonical final dispatcher (routes/resolve/install), with
        # unrelated presentation replaced by a constant synthetic document.
        nav = self.navigation
        dispatch = dict(common, CANONICAL_PATHS=nav.CANONICAL_PATHS, LEGACY=nav.LEGACY,
                        resolve=nav.resolve, run_in_threadpool=run_in_threadpool,
                        build_page=lambda path, params, db: ("canonical fixture", {"X-Porota-Projection": "fixture"}))
        _functions("rc6_trader_dashboard/routes.py", ["install"], dispatch)
        dispatch["install"](app, scope["_check_auth"], lambda: str(self.root / "paper.sqlite"))
        # Sentinel outside the seven denied paths, proving no broad GET/POST
        # interception and unchanged auth guard on unrelated APIs.
        @app.get("/api/legacy-probe")
        def probe(token: str = Query(default=""), authorization: Optional[str] = Header(default=None)):
            scope["_check_auth"](token, authorization)
            return {"ok": True}
        @app.post("/api/legacy-probe")
        def post_probe(token: str = Query(default=""), authorization: Optional[str] = Header(default=None)):
            scope["_check_auth"](token, authorization)
            return {"ok": True}
        return TestClient(app)

    def _untouched(self):
        self.assertEqual(self.events, [])
        self.assertFalse(self.database.exists())

    def test_retired_authenticated_gets_never_dispatch_to_legacy_work(self):
        with self._app() as client:
            for route in ROUTES:
                with self.subTest(route=route):
                    response = client.get(route, headers=self.headers)
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(response.json(), DENIAL)
                    self.assertIn("no-store", response.headers.get("cache-control", ""))
        self._untouched()

    def test_denied_requests_remain_unauthenticated_and_do_no_work(self):
        with self._app() as client:
            for route in ROUTES:
                with self.subTest(route=route):
                    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Cookie": "porota_dashboard_session=forged"}):
                        self.assertEqual(client.get(route, headers=headers).status_code, 401)
        self._untouched()

    def test_query_validation_preserved_before_business_handler(self):
        with self._app() as client:
            self.assertEqual(client.get("/api/dashboard?days=61", headers=self.headers).status_code, 422)
            self.assertEqual(client.get("/reports/monthly?days=366", headers=self.headers).status_code, 422)
            self.assertEqual(client.get("/api/dashboard?days=bad", headers=self.headers).status_code, 422)
        self._untouched()

    def test_initial_token_redirect_and_opaque_session_survive_denial(self):
        with self._app() as client:
            first = client.get("/api/dashboard", params={"token": TOKEN, "days": 1}, follow_redirects=False)
            self.assertEqual(first.status_code, 303)
            self.assertEqual(first.headers["location"], "/api/dashboard?days=1")
            self.assertIn("HttpOnly", first.headers["set-cookie"])
            self.assertNotIn(TOKEN, first.headers["set-cookie"])
            second = client.get(first.headers["location"])
            self.assertEqual(second.status_code, 409)
            self.assertEqual(second.json(), DENIAL)
            self.assertIn("HttpOnly", second.headers["set-cookie"])
        self._untouched()

    def test_canonical_routes_and_unrelated_methods_unchanged(self):
        with self._app() as client:
            self.assertEqual(client.get("/sistema", headers=self.headers).text, "canonical fixture")
            self.assertEqual(client.get("/api/observer/state", headers=self.headers).json(), {"state":"canonical"})
            self.assertEqual(client.get("/api/legacy-probe").status_code, 401)
            self.assertEqual(client.get("/api/legacy-probe", headers=self.headers).json(), {"ok": True})
            self.assertEqual(client.post("/api/legacy-probe", headers=self.headers).json(), {"ok": True})
            self.assertEqual(client.post("/api/dashboard", headers=self.headers).status_code, 405)
        self._untouched()

    def test_unmanaged_fixture_remains_legacy_without_disabling_guard(self):
        with self._app(managed=False) as client:
            self.assertEqual(client.get("/api/dashboard?days=1", headers=self.headers).status_code, 200)
        self.assertTrue(self.events)
        self.assertTrue(self.database.exists())


if __name__ == "__main__":
    unittest.main()
