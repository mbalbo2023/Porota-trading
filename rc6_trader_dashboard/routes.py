"""Authenticated, read-only canonical and legacy surfaces.

Installed last so canonical pages never run an expensive legacy renderer and
discard it. The existing bearer/cookie authorization remains authoritative.
"""
from contextlib import nullcontext
from pathlib import Path
from time import perf_counter
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from . import SCHEMA
from .navigation import CANONICAL_PATHS, LEGACY, desk_query, resolve, view_path
from .projection import Projection, Store
from .shell import render as shell
from . import views_home, views_live, views_trading, views_universe, views_instruments, views_risk, views_analytics, views_system

VIEWS = {"inicio": views_home, "en-vivo": views_live, "trading": views_trading,
         "universo": views_universe, "instrumentos": views_instruments,
         "riesgo": views_risk, "analitica": views_analytics, "sistema": views_system}
FILTERS = {"q", "family", "market", "currency", "settlement", "strategy", "state", "identity", "offset", "channel", "caucion_view", "price_basis", "adjustment_basis"}


def _reject_retired_family_view(value):
    """Retired exact query values cannot fall through to current PAPER data."""
    if value in ("shadow", "motores"):
        raise HTTPException(410, "Vista experimental retirada. Consulte el seguimiento PAPER.")


def build_page(path, params, database_path, *, _store=None):
    destination, tab = resolve(path, params)
    if destination is None or tab is None:
        raise HTTPException(404, "Subview no disponible")
    params = desk_query(view_path(destination, tab), params)
    filters = {k: str(v)[:(512 if k == "identity" else 80)] for k, v in params.items() if k in FILTERS}
    if (destination.key, tab) == ("sistema", "integraciones") and params.get("source_archive") == "1":
        filters["source_archive"] = "1"
    if (destination.key, tab) == ("trading", "resumen") and params.get("inversion") == "cartera":
        filters = {k: str(params[k]).strip().upper()[:81] for k in ("q", "family", "market", "currency", "settlement")
                   if k in filters}
        filters["inversion"] = "cartera"
        filters["horizonte"] = {"1": "1", "3": "3", "12": "12"}.get(params.get("horizonte"), "12")
        filters["history_cursor"] = str(params.get("history_cursor", ""))[:2049]
    if (destination.key, tab) == ("trading", "tesoreria"):
        for key in ("fci_activos", "fci_rescates"):
            value = str(params.get(key, ""))
            if value.isascii() and value.isdigit() and len(value) <= 7 and int(value) % 10 == 0:
                filters[key] = str(int(value))
    if (destination.key, tab) == ("riesgo", "resumen") and params.get("caja") == "cobros":
        filters["caja"] = "cobros"
        if params.get("sale_day"):
            filters["sale_day"] = str(params["sale_day"])[:11]
    if (destination.key, tab) in {("trading", "resumen"), ("universo", "familias")}:
        _reject_retired_family_view(params.get("family_view"))
        if params.get("family_view") == "fuentes":
            filters["family_view"] = "fuentes"
    if destination.key == "analitica" and tab in {"contrafactuales", "cierre-diario"} and params.get("rueda"):
        filters["rueda"] = str(params["rueda"])[:11]
    if destination.key == "analitica" and tab == "contrafactuales":
        if params.get("channel") in {"receipts", "receipt-history"}:
            raise HTTPException(410, "Vista retirada. Consulte la evidencia PAPER y contrafácticos de cierre.")
        if params.get("engine") in ("SPOT", "SCALPING"):
            filters["engine"] = params["engine"]
        for name, limit in (("mes", 7), ("rules", 80), ("revision", 10)):
            if name in params:
                filters[name] = str(params[name])[:limit + 1]
    if destination.key == "analitica" and tab in {"performance", "salidas"}:
        for name in ("desde", "hasta"):
            if name in params:
                filters[name] = str(params[name])[:11]
    if destination.key == "analitica" and tab in {"historico", "anual"}:
        # PPI adjustment keys include the provider plus its complete request-family selector.
        # Keep one excess character so an oversized key can be rejected without matching a prefix.
        from .history import INPUT_LIMITS
        for name, limit in INPUT_LIMITS.items():
            if name in params:
                filters[name] = str(params[name])[:limit + 1]
    # Counterfactual sub-tabs use "channel=exits". It is not a funnel channel;
    # carrying that query to another Analytics tab must not erase its cohort.
    if destination.key == "analitica" and tab != "contrafactuales" and filters.get("channel") in {
            "resultados", "momento", "profiles", "gates", "exits", "receipts", "receipt-history", "rendimiento", "comparaciones"}:
        filters.pop("channel")
    start = perf_counter()
    # The internal same-cut source audit borrows its own fixed-clock RO
    # transaction; ordinary authenticated HTTP never supplies this argument.
    if _store is not None and (not isinstance(_store, Store) or _store.live_clock
            or _store.connection is None or not _store.connection.in_transaction
            or _store.path.resolve() != Path(database_path).resolve()
            or _store.connection.execute("PRAGMA query_only").fetchone()[0] != 1):
        raise ValueError("TRADER_RENDER_SNAPSHOT_UNVERIFIED")
    with (Store(database_path) if _store is None else nullcontext(_store)) as store:
        projection = Projection(store, filters)
        content = VIEWS[destination.key].render(projection, destination, tab)
        if path in {"/observacion", "/testing"}:
            content = "<p class='source-line'>Panel de simulación productiva · compatibilidad read-only.</p>" + content
        document = shell(destination, tab, projection, content)
        count = store.query_count
    return document, {"X-Porota-Projection": SCHEMA, "X-Porota-Read-Queries": str(count),
                      "Server-Timing": (f"projection;dur={(perf_counter() - start) * 1000:.2f}, "
                                        f"store;dur={store.query_seconds * 1000:.2f}")}


def install(app, check_auth, database_path):
    if getattr(app.state, "trader_terminal_installed", False):
        return
    app.state.trader_terminal_installed = True
    import ay_dashboard_auth as auth

    # Inventory includes every canonical subview even though the middleware
    # handles the request before legacy route handlers/middlewares execute.
    existing = {route.path for route in app.routes}
    def endpoint(request: Request):
        raise HTTPException(503, "Terminal dispatcher unavailable")
    for path in sorted(CANONICAL_PATHS.keys() | LEGACY.keys() | {"/api/trader/logs/download"}):
        if path not in existing:
            app.add_api_route(path, endpoint, methods=["GET"], name="trader_terminal_" + path.replace("/", "_"))

    @app.middleware("http")
    async def trader_terminal(request, call_next):
        path = request.url.path
        destination, tab = resolve(path, request.query_params)
        download = path == "/api/trader/logs/download"
        if request.method != "GET" or (destination is None and not download):
            return await call_next(request)
        base_headers = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache", "Expires": "0",
                        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        token = request.query_params.get("token", "")
        cookie = request.cookies.get("porota_dashboard_session")
        if token and auth.token_valido(token):
            session = auth.crear_sesion_desde_token(token, origen=request.client.host if request.client else "local")
            values = [(k, v) for k, v in request.query_params.multi_items() if k != "token"]
            response = RedirectResponse(path + ("?" + urlencode(values) if values else ""), status_code=303, headers=base_headers)
            response.set_cookie("porota_dashboard_session", session, max_age=auth.COOKIE_MAX_AGE_SECONDS,
                                httponly=True, secure=auth.ENTORNO == "PRODUCTION", samesite="lax", path="/")
            return response
        try:
            check_auth(token, request.headers.get("authorization"), cookie)
            if not download and tab is None:
                raise HTTPException(404, "Subview no disponible")
            if download:
                def log_body():
                    from .datasets import logs
                    with Store(database_path()) as store:
                        page = logs(Projection(store))
                        return "\n".join(row["line"] for row in page.rows) or "NO_VERIFICADO"
                content = await run_in_threadpool(log_body)
                response = PlainTextResponse(content + "\n", headers={**base_headers, "Content-Disposition": 'attachment; filename="porota-sanitized-log-tail.txt"'})
            else:
                content, headers = await run_in_threadpool(build_page, path, dict(request.query_params), database_path())
                response = HTMLResponse(content, headers={**base_headers, **headers})
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=base_headers)
        if auth.sesion_valida(cookie) and auth.SESION_SIN_VENCIMIENTO:
            response.set_cookie("porota_dashboard_session", cookie, max_age=auth.COOKIE_MAX_AGE_SECONDS,
                                httponly=True, secure=auth.ENTORNO == "PRODUCTION", samesite="lax", path="/")
        return response
