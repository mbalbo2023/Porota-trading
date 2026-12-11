"""Shared shell; only eight primary links on every trader page."""
from .components import PAGE_REASONS, Field, badge, clock, clock_text, e, operator_text, unverified, value_html
from .design_system import CSS, SCRIPT
from .navigation import DESTINATIONS, desk_query, view_path
from .projection import UNKNOWN
from urllib.parse import urlencode


def _real_order_receipt(state, release=None):
    """The local counter and the physical postflight refer to different cuts."""
    value = state.get("real_orders_sent")
    if type(value) is int and value > 0:
        return (f"real_orders_sent={value} · ALERTA: valor registrado en BD local",
                "Alerta de seguridad: contador de órdenes reales distinto de cero.")
    marker, failure = release or ({}, "Este panel consulta solamente el estado local de SQLite.")
    if marker:
        cut = clock_text(marker["recorded_at"])
        proof = f"Deploy V2 acreditó PAPER/0 al instalar · {cut} · imagen {marker['image_id']}"
    else:
        proof = PAGE_REASONS.get(failure, failure)
    if value is None:
        return f"SQLite observer_state no publicó real_orders_sent · {proof}", ""
    if type(value) is not int or value < 0:
        return (f"SQLite observer_state publicó un contador de órdenes reales inválido · {proof}",
                "Alerta de integridad: contador de órdenes reales inválido.")
    heartbeat = clock_text(state.get("heartbeat_at"), missing="observer_state sin reloj de heartbeat válido")
    return (f"real_orders_sent=0 en SQLite · heartbeat {heartbeat} · {proof}"
            " · Falta un recibo independiente para el corte actual.", "")


def _selector_capacity(projection, *, iol_profile):
    live = getattr(projection, "live_selection", {"state": "UNAVAILABLE"})
    if iol_profile:
        from co_market_sessions_hf6 import byma_paper_spot_phase
        from .datasets import iol_capacity_gaps

        phase = byma_paper_spot_phase(projection.now)
        if phase != "OPEN":
            return "La capacidad SHADOW se mide durante OPEN."
        if live["state"] != "LIVE_SELECTION":
            return unverified(PAGE_REASONS.get(live.get("reason"), "Falta una selección IOL vigente."))
        gaps = iol_capacity_gaps(projection, live["report"])
        if not any(gaps):
            return badge("SHADOW_RECOMMENDATION")
        return unverified(" ".join(dict.fromkeys(gap for gap in gaps if gap)))

    active_report = live["report"] if live["state"] == "LIVE_SELECTION" else projection.shadow["report"]
    policy = active_report.get("capacity_policy", {})
    selector = policy.get("status", UNKNOWN) if isinstance(policy, dict) else UNKNOWN
    if selector not in {"OFF", "OFF_BASELINE", "SHADOW", "SHADOW_BASELINE",
                        "APPROVED_DYNAMIC", "ACTIVATION_BLOCKED_EXIT_CAPACITY",
                        "BASELINE_FAIL_CLOSED"}:
        selector = UNKNOWN
    # The coherent generation has a measured liveness budget; a fixed 30 s
    # clock incorrectly hides a fresh selector during normal native cycles.
    if live["state"] != "LIVE_SELECTION" and (getattr(projection, "selection_due", False) or not projection.shadow_fresh or not active_report.get("as_of")):
        selector = UNKNOWN
    if selector == "BASELINE_FAIL_CLOSED":
        return "<span data-status='BASELINE_FAIL_CLOSED'>Cupo base · ampliación dinámica bloqueada</span>"
    if selector == UNKNOWN:
        return unverified(PAGE_REASONS.get(projection.shadow.get("reason"),
                          "El corte SHADOW no publica una política de capacidad vigente."))
    return e(selector)


def _operational_strip(projection):
    state = projection.runtime
    iol_profile = getattr(projection, "market_provider", "PPI") == "IOL_REST"
    selector_html = _selector_capacity(projection, iol_profile=iol_profile)
    real_order_count = state.get("real_orders_sent")
    if type(real_order_count) is int and real_order_count >= 0:
        order_status = str(real_order_count)
        order_class = " badge-blocked" if real_order_count else ""
    else:
        order_status = ("SQLite observer_state no publicó real_orders_sent" if real_order_count is None
                        else "Contador SQLite inválido")
        order_class = " badge-blocked"
    orders = (f"<span class='order-status'><span class='badge{order_class}'>{e(order_status)}</span>"
              "<a href='/sistema/evidencia#evidencia-ordenes-reales' "
              "aria-label='Evidencia de órdenes reales'>Evidencia</a></span>")
    auth = projection.iol_authentication if iol_profile else {"state": state.get("ppi_auth"),
            "reason": "El registro del observer no aporta estado de autenticación PPI."}
    market_clock = state.get("last_market_data_at")
    market_age = state.get("market_age")
    market_freshness = state["market_freshness"]
    market_gap = "El observer no publica un reloj de mercado utilizable para este corte."
    market_check_html = ""
    if iol_profile:
        from .projection import freshness
        row = projection.store.one("api_health", "component=?", ("IOL_REST_MARKETDATA",))
        check = freshness(row.get("checked_at"), projection.now, 180)
        control = row.get("state")
        check_gap = ("Venció el chequeo IOL REST de mercado (180 s)." if check == "STALE"
                     else "Falta un chequeo de mercado de IOL REST vigente con estado publicado.")
        market_check_html = (" · Control IOL " +
                             (badge(control) if check == "FRESH" and control in {"VERDE", "AMARILLO", "ROJO"}
                              else unverified(check_gap)))
        if check == "FRESH" and control in {"AMARILLO", "ROJO"} and row.get("detail"):
            market_check_html += " " + unverified(f"IOL REST · chequeo de mercado · {row['detail']}")
        market_freshness = freshness(market_clock, projection.now, 120)
    def clock_value(label, timestamp, seconds, state, reason):
        if clock(timestamp) == UNKNOWN or seconds is None:
            return unverified(reason)
        return (f"{e(clock(timestamp))} · {value_html({'age': seconds}, Field('age', label, 'number'))} s · " +
                badge(state, reason=reason))
    values = (
        ("Modo runtime", value_html(state, Field("mode", "Modo runtime"))),
        ("Sesión", value_html(state, Field("session_state", "Fase de rueda"))),
        ("Selector / capacidad", selector_html),
        ("Autenticación IOL REST" if iol_profile else "Autenticación PPI", badge(auth["state"], reason=auth.get("reason"))),
        ("Órdenes reales", orders),
        ("Heartbeat", clock_value("Antigüedad del heartbeat", state.get("heartbeat_at"), state.get("heartbeat_age"),
                                  state["heartbeat_freshness"], "El observer no aporta un heartbeat utilizable para este corte.")),
        ("Última recepción de mercado del scanner" if iol_profile else "Último reloj de mercado registrado",
         clock_value("Antigüedad de la recepción de mercado", market_clock, market_age, market_freshness,
                     market_gap) + market_check_html),
        ("Hora del corte", e(clock(projection.now.isoformat()))),
    )
    strip_parts = []
    for label, value in values:
        aria = " role='status' aria-live='polite'" if label == "Órdenes reales" else ""
        strip_parts.append(f"<div class='strip-item'{aria}><b>{e(label)}</b><span>{value}</span></div>")
    return "<div class='status-strip' id='operational-strip'>" + "".join(strip_parts) + "</div>"


def render(destination, tab, projection, content):
    state = projection.runtime

    def current(active):
        return "aria-current='page'" if active else ""

    links = "".join(f"<a href='{item.path}' {current(item.key == destination.key)}><span class='nav-icon' aria-hidden='true'>{item.icon}</span>{item.label}</a>" for item in DESTINATIONS)

    def tab_href(key):
        params = {k: v for k, v in projection.filters.items() if v and k not in {"offset", "history_cursor"}}
        path = view_path(destination, key)
        if destination.key == "analitica" and key not in {"performance", "salidas"}:
            params.pop("desde", None)
            params.pop("hasta", None)
        if destination.key == "riesgo" and key != tab and "exposicion" in (key, tab):
            params.pop("currency", None)
        params = desk_query(path, params)
        return path + ("?" + urlencode(params) if params else "")

    tabs = "".join(f"<a href='{e(tab_href(key))}' {current(key == tab)}>{label}</a>"
                   for key, label in destination.visible_tabs)
    strip = _operational_strip(projection) if (destination.key, tab) == ("en-vivo", "resumen") else ""
    _, real_order_alert = _real_order_receipt(state)
    warning = (f"<div class='notice critical' role='alert'>{e(real_order_alert)}</div>"
               if real_order_alert else "")
    title = dict(destination.tabs)[tab]
    mode_label = ("MODO SIMULACIÓN PRODUCTIVA" if state.get("mode") == "PRODUCTION_PAPER" else
                  "Modo runtime " + operator_text(str(state["mode"])) if state.get("mode") else
                  "observer_state no publicó el modo runtime")
    return ("<!doctype html><html lang='es-AR'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta name='referrer' content='no-referrer'><title>{e(destination.label)} · {e(title)} — POROTA TRADING RC6</title><style id='trader-terminal-tokens'>{CSS}</style></head><body>"
            "<a class='skip-link' href='#terminal-content'>Ir al contenido</a>"
            f"<aside class='sidebar' id='terminal-sidebar' aria-label='Menú principal'><div class='brand'>POROTA TRADING<small>RC6 · TRADER TERMINAL</small></div>"
            "<button class='button sidebar-close' id='terminal-menu-close' type='button' aria-label='Cerrar menú'>Cerrar menú</button>"
            f"<nav class='primary-nav' id='porota-canonical-nav' aria-label='Destinos principales'>{links}</nav>"
            "<div class='sidebar-footer'>PAPER / SHADOW ONLY<br>PRODUCTION_PAPER / SIMULATION<br>Objetivo: real_orders_sent=0</div></aside>"
            "<div class='workspace'><header class='global-header' id='terminal-header'><div class='title-row'>"
            f"<strong>POROTA TRADING RC6 <span class='muted'>/ {e(destination.label)}</span></strong><span id='porota-paper-mode' aria-label='{e(mode_label)}'>{badge('PAPER / SHADOW ONLY')}<span class='sr-only'>{e(mode_label)}</span></span>"
            "<div class='header-actions'><button class='button menu-button' id='terminal-menu' aria-expanded='false' aria-controls='terminal-sidebar'>Menú</button>"
            "<button class='button' id='refresh-data'>Actualizar datos</button><button class='button' id='auto-refresh' aria-pressed='false'>Activar actualización</button></div></div>"
            f"{strip}</header><nav class='subnav' aria-label='Subvistas de {e(destination.label)}'>{tabs}</nav>"
            f"<main class='content' id='terminal-content' tabindex='-1' data-view='{destination.key}/{tab}'><div class='page-heading'><h1>{e(destination.label)} <span class='muted'>/ {e(title)}</span></h1><p>{e(destination.question)}</p></div>{warning}{content}</main>"
            "<footer class='footer'><span id='refresh-status' role='status' aria-live='polite'>Actualización manual · pausa durante interacción.</span><a href='#terminal-content'>Arriba</a></footer></div>"
            f"<script>{SCRIPT}</script></body></html>")
