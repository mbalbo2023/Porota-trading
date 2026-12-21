"""Join the visible contract variants to their observational and PAPER evidence."""
from collections import defaultdict

from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_iol_intraday import FRESH_SECONDS

from rc6_dynamic_universe.common import identity
from rc6_dynamic_universe.routing import strategy_route
from rc6_futures_visor import SOURCE as VISOR_SOURCE

from .components import clock_text
from .projection import JSON_LIMIT, age, freshness

MARKET_KEY = ("symbol", "asset_class", "market", "currency", "settlement")
DECISION_WINDOW = 512
MISSING_PARTS = {"UNKNOWN", "NO_VERIFICADO", "UNVERIFIED", "N/A", "N/D", "NONE", "NULL"}
INCOMPLETE = "Faltan datos de identidad para vincular esta variante por símbolo, familia, mercado, moneda y liquidación."


def _last_decisions(p, keys):
    """Read the same bounded decision window as the wheel audit. Match the PIT, never ticker alone."""
    from .paper_evidence import payload

    store = p.store
    if not {"id", "decision_key", "symbol", "decided_at", "reason", "action", "source"} <= store.columns("paper_decisions"):
        return {}, "El registro de decisiones no publicó las columnas requeridas."
    if not {"decision_key", "payload_sha256", "payload_json"} <= store.columns("decision_evidence_snapshots"):
        return {}, "Falta la tabla de recibos contemporáneos por decisión."
    symbols = sorted({k[0] for k in keys})
    placeholders = ",".join("?" for _ in symbols)
    before = len(store.errors)
    rows = store.query(f"""WITH tail AS MATERIALIZED (
            SELECT id, decision_key, symbol, decided_at, reason, action, source
            FROM paper_decisions ORDER BY id DESC LIMIT ?)
        SELECT d.*, s.payload_sha256,
               CASE WHEN length(CAST(s.payload_json AS BLOB)) <= ? THEN s.payload_json END AS payload_json
        FROM tail d JOIN decision_evidence_snapshots s USING(decision_key)
        WHERE d.source='PRODUCTION_PAPER' AND d.symbol IN ({placeholders}) ORDER BY d.id DESC""",
        (DECISION_WINDOW, JSON_LIMIT, *symbols))
    if len(store.errors) != before:
        return {}, "Falló la lectura de las decisiones o de sus recibos."
    found = {}
    for record in rows:
        snap = payload(record, record["decision_key"])
        quote = snap.get("quote_used")
        if not isinstance(quote, dict) or record["symbol"] != quote.get("symbol"):
            continue
        key = tuple(quote.get(k) for k in MARKET_KEY)
        if key not in keys or key in found:
            continue
        try:
            if not aware_datetime(quote["observed_at"]) <= aware_datetime(record["decided_at"]) <= p.now:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        found[key] = (f"Decisión {record['action']} · {clock_text(record['decided_at'])} · "
                      f"{record['reason']} (recibo contemporáneo por identidad).")
    return found, f"Sin decisión con recibo exacto entre las últimas {DECISION_WINDOW} filas del registro."


def _market(p, key):
    store = p.store
    fields = set(MARKET_KEY) | {"id", "source", "metadata_source", "observed_at", "trade_at", "book_at"}
    columns = store.columns("market_snapshots")
    if not fields <= columns:
        return "La tabla de cotizaciones no acredita todos los campos de identidad, fuente y relojes."
    blocked = "opening_block_reason" if "opening_block_reason" in columns else "NULL"
    visor = key[1:3] == ("FUTUROS", "A3") and getattr(p, "market_provider", None) == "IOL_REST"
    source, label = (VISOR_SOURCE, "Visor A3") if visor else ("IOL_REST", "IOL REST")
    before = len(store.errors)
    # idx_snapshot_identity seeks this exact prefix, including currency and settlement.
    rows = store.query(f"""SELECT observed_at,trade_at,book_at,{blocked} AS purpose FROM market_snapshots
        WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
          AND source='PRODUCTION_PAPER' AND metadata_source=? ORDER BY id DESC LIMIT 1""", (*key, source))
    if before != len(store.errors):
        return f"Falló la lectura de la cotización {label} de esta variante."
    if not rows:
        return f"Sin cotización {'IOL' if not visor else label} persistida para esta variante exacta."
    q = rows[0]
    if visor:
        return (f"{label} · última recepción local del libro sincronizado {clock_text(q['book_at'])} · "
                f"hora de origen del negocio {clock_text(q['trade_at'])}.")
    trade = store.trade_clock_details(key, {**q, "metadata_source": source, "opening_block_reason": q["purpose"]})
    q.update(trade)
    states = {"FRESH": "vigente", "STALE": "vencido"}
    if key[2] == "BYMA" and byma_paper_spot_phase(p.now) != "OPEN":
        states = dict.fromkeys(states, "referencia fuera de rueda PAPER")
    def observed(field):
        label = states.get(freshness(q[field], p.now, FRESH_SECONDS), "reloj no acreditado")
        return f"{clock_text(q[field], missing='sin hora')} ({label})"
    purpose = " · Observación para EXIT" if q["purpose"] == "IOL_EXIT_OBSERVATION_ONLY" else ""
    trade_context = f" · Fuente del negocio {trade['trade_source']} · recepción {clock_text(trade['trade_receipt_at'])}" if trade.get("trade_source") else ""
    return (f"IOL REST · recepción {clock_text(q['observed_at'])} · negocio {observed('trade_at')}"
            f" · libro {observed('book_at')}{purpose}{trade_context}.")


def _positions(p, keys):
    """Read the latest position for every visible spot variant with a single ledger scan."""
    required = set(MARKET_KEY) | {"source", "currency_source", "status", "opened_at", "closed_at", "paper_id"}
    missing = "Sin registro de posición PAPER atribuible a los cinco campos."
    if not keys:
        return {}, missing
    store = p.store
    if not required <= store.columns("paper_positions"):
        return {}, "Falta el registro PAPER con los cinco campos y la procedencia de la moneda."
    names = ",".join(MARKET_KEY)
    values = ",".join("(?,?,?,?,?)" for key in keys)
    before = len(store.errors)
    rows = store.query(f"""WITH visible({names}) AS (VALUES {values}), ranked AS (
          SELECT {names},status,COALESCE(closed_at,opened_at) AS stamp,
                 ROW_NUMBER() OVER(PARTITION BY {names}
                     ORDER BY julianday(COALESCE(closed_at,opened_at)) DESC,paper_id DESC) AS rank
          FROM paper_positions JOIN visible USING({names})
          WHERE source='PRODUCTION_PAPER' AND currency_source IS NOT NULL
            AND currency_source NOT IN ('','UNKNOWN','LEGACY_ASSUMED_ARS'))
        SELECT {names},status,stamp FROM ranked WHERE rank=1""", tuple(v for k in keys for v in k))
    if before != len(store.errors):
        return {}, "Falló la lectura del registro de posiciones PAPER."
    found = {}
    for record in rows:
        key = tuple(record[k] for k in MARKET_KEY)
        found[key] = (f"Última posición PAPER · {record['status']} · {clock_text(record['stamp'])}."
                      if age(record["stamp"], p.now) is not None
                      else "La posición PAPER carece de una hora válida para este corte.")
    return found, missing


def _native_evidence(p, key, family):
    store = p.store
    if family == "FCI":
        roots = {"lifecycle_id", "family", "instrument", "currency", "state", "updated_at"}
        events = {"lifecycle_id", "family", "to_state", "detail_json"}
        if not roots <= store.columns("paper_family_lifecycle") or not events <= store.columns("paper_family_lifecycle_events"):
            return "La fuente nativa de suscripciones y rescates no publicó el contrato de lectura."
        # The mutable root replaces its metadata on each transition. Immutable subscription terms identify the class.
        sql = """WITH subscriptions AS (
                SELECT l.state,l.updated_at,
                       CASE WHEN length(CAST(e.detail_json AS BLOB)) <= ? AND json_valid(e.detail_json)
                            THEN e.detail_json END AS terms
                FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e USING(lifecycle_id)
                WHERE l.instrument=? AND l.family=? AND l.currency=? AND e.family=l.family
                  AND e.to_state='SUBSCRIBE_REQUESTED')
            SELECT state,updated_at AS stamp FROM subscriptions
            WHERE json_extract(terms,'$.mode')='PRODUCTION_PAPER' AND json_extract(terms,'$.execution')='SIMULATION'
              AND json_extract(terms,'$.fund_terms.symbol')=? AND json_extract(terms,'$.fund_terms.market')=?
              AND json_extract(terms,'$.fund_terms.currency')=? AND json_extract(terms,'$.fund_terms.settlement')=?
            ORDER BY julianday(updated_at) DESC LIMIT 1"""
        args = (JSON_LIMIT, key[0], family, key[3], key[0], *key[2:])
        ledger = "suscripción FCI"
    else:  # FUTUROS has a dedicated position ledger.
        required = {"symbol", "market", "currency", "settlement", "status", "opened_at", "closed_at"}
        if not required <= store.columns("paper_future_positions"):
            return "Falta el registro nativo de aperturas y cierres de futuros."
        sql = """SELECT status AS state,COALESCE(closed_at,opened_at) AS stamp FROM paper_future_positions
            WHERE symbol=? AND market=? AND currency=? AND settlement=?
            ORDER BY julianday(COALESCE(closed_at,opened_at)) DESC LIMIT 1"""
        args = (key[0], *key[2:])
        ledger = "posición de futuros"
    before = len(store.errors)
    rows = store.query(sql, args)
    if len(store.errors) != before:
        return f"Falló la lectura del registro de {ledger} PAPER."
    if not rows:
        if family == "FCI" and key[2:] == ("BYMA", "ARS", "INMEDIATA"):
            # Show the other native venue without assigning its identity, state or
            # trading eligibility to this catalogue variant.
            other = store.query(sql, (JSON_LIMIT, key[0], family, key[3], key[0], "BCBA", *key[3:]))
            if other and len(store.errors) == before and age(other[0]["stamp"], p.now) is not None:
                return ("El registro de FCI usa BCBA para este símbolo, moneda y plazo. "
                        "Consultá la operación en Movimientos de FCI. La ficha de catálogo usa BYMA.")
        return f"Sin registro de {ledger} PAPER atribuible a los cinco campos."
    record = rows[0]
    if age(record["stamp"], p.now) is None:
        return f"El registro de {ledger} PAPER carece de una hora válida para este corte."
    return f"Último registro de {ledger} PAPER · {record['state']} · {clock_text(record['stamp'])}."


def add_variant_evidence(p, page, tab):
    if not page.rows:
        return page
    selection = p.paper_selection
    report = selection.get("report") or {}
    lanes = defaultdict(dict)
    if selection.get("state") == "PAPER_OPERATIONAL_SELECTION":
        for name, plan in report.get("engines", {}).items():
            for candidate in plan.get("telemetry") or ():
                key = candidate.get("identity")
                if isinstance(key, (list, tuple)) and len(key) == 5 and all(isinstance(v, str) for v in key):
                    lanes[name][tuple(key)] = candidate
    visible = defaultdict(list)
    for row in page.rows:
        try:
            key = identity(row)
            if MISSING_PARTS.intersection(key) or row.get("readiness") == "CATALOG_AMBIGUOUS":
                raise ValueError("EXACT_IDENTITY_REQUIRED")
            visible[key].append(row)
        except ValueError:
            row.update(routing_evidence=INCOMPLETE, market_evidence=INCOMPLETE, admission_evidence=INCOMPLETE)
    if not visible:
        return page
    routes = {key: strategy_route(key[1], scalping=tab == "scalping") for key in visible}
    positions, missing_position = _positions(p, [key for key in visible if routes[key]["family"] not in {"FUTUROS", "FCI"}])
    decisions, missing = _last_decisions(p, visible)
    for key, contract_rows in visible.items():
        route = routes[key]
        lane = route["engine"]
        item = lanes[lane].get(key)
        if item:
            reasons = item.get("rejection_reason") or ()
            if isinstance(reasons, (list, tuple)):
                reasons = ", ".join(str(reason) for reason in reasons[:8])
            routing = (f"{lane} · {item.get('state') or 'sin etapa publicada'} · "
                       f"{clock_text(report.get('as_of'))}" + (f" · {reasons}" if reasons else ""))
        else:
            routing = (f"Ruta definida {lane} · {route.get('strategy') or 'sin estrategia acreditada'}. "
                       + ("La publicación de rueda no retuvo esta variante para esa ruta."
                          if selection.get("state") == "PAPER_OPERATIONAL_SELECTION"
                          else "Falta una publicación vigente de selección en rueda."))
        if route["family"] == "FCI":
            market = "La cuotaparte, su fecha de valuación y su recepción figuran en el recibo FCI PAPER de Tesorería."
            admission = _native_evidence(p, key, "FCI")
        else:
            market = _market(p, key)
            position = (_native_evidence(p, key, "FUTUROS") if route["family"] == "FUTUROS"
                        else positions.get(key, missing_position))
            admission = decisions.get(key, missing) + " " + position
        for row in contract_rows:
            row.update(routing_evidence=routing, market_evidence=market, admission_evidence=admission)
    return page
