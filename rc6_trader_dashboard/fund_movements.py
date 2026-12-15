"""Read the native FCI ledger at the page cut, separately from catalogue and scenarios."""
import json
import sqlite3
from datetime import datetime
from urllib.parse import urlencode

from .components import clock, e, notice, number
from .projection import TZ

STATES = {
    "SUBSCRIBE_REQUESTED": "Suscripción solicitada", "PENDING": "Pendiente de valuación",
    "NAV_APPLIED": "Cuotaparte aplicada", "SETTLED": "Suscripción liquidada",
    "NAV_MARKED": "Valuación actualizada", "REDEEM_REQUESTED": "Rescate solicitado",
    "REDEEMED": "Rescate acreditado",
}


def _rejected_nav(attempt, key, event_at, now):
    """Use only a failed read of this cycle's exact subscription or redemption date."""
    from bs_instrument_contracts import aware_datetime
    from co_market_sessions_hf6 import byma_eod_publication_floor
    from rc6_fund_nav_history import NAV_CLOCK_REJECTED, SAME_DAY_NAV_CONFLICT
    from rc6_iol_daily_bar import MAX_DAILY_SOURCE_ROWS

    try:
        day = aware_datetime(event_at).astimezone(TZ).date()
        floor = byma_eod_publication_floor(day)
        reason = attempt.get("nav_attempt_reason")
        if ((attempt.get("lifecycle_id"), attempt.get("nav_attempt_valuation_date"),
             attempt.get("nav_attempt_stage"), attempt.get("nav_attempt_state")) !=
                (key, day.isoformat(), "DAILY_BARS", "READ_FAILED")
                or reason not in (NAV_CLOCK_REJECTED, SAME_DAY_NAV_CONFLICT)
                or not floor <= aware_datetime(attempt["nav_attempt_at"]) <= now):
            return ""
        when = floor.strftime("%d/%m a las %H:%M ART")
        count = attempt.get("nav_attempt_preliminary_rows")
        if reason == SAME_DAY_NAV_CONFLICT:
            return f"IOL informó cuotapartes incompatibles para el {day:%d/%m}."
        if type(count) is int and 0 < count <= MAX_DAILY_SOURCE_ROWS:
            rows = f"Los {count} registros de IOL son anteriores" if count > 1 else "El único registro de IOL es anterior"
            return f"{rows} al inicio de consultas de cierre de Porota del {when}. Falta confirmar el valor diario."
        if "nav_attempt_provider_at" in attempt:
            native = aware_datetime(attempt["nav_attempt_provider_at"]).astimezone(TZ)
            if native.date() == day and native < floor:
                return (f"IOL fechó la cuotaparte a las {native:%H:%M:%S} ART. Porota inicia las consultas de cierre "
                        f"el {when}. Falta otra lectura del mismo día de valuación que confirme el dato.")
        return f"La hora de origen de IOL no acredita el cierre del {day:%d/%m}."
    except (KeyError, ValueError, TypeError, OverflowError):
        return ""


def _valuation_clocks(mark):
    lines = [("Fecha del valor diario", mark["valuation_date"]),
             ("Hora de origen en IOL", clock(mark["provider_bar_at"], include_year=True))]
    if "nav_confirmation" in mark:
        lines.append(("Primera lectura del valor", clock(mark["nav_confirmation"]["first_received_at"], include_year=True)))
    lines.append(("Valor confirmado en Porota", clock(mark["known_at"], include_year=True)))
    return lines


def _movement(p, item, attempts):
    from rc6_fund_paper_runtime import validate_native_lifecycle, _native_redemption_schedule
    db = p.store.connection
    symbol, state, key = item["instrument"], item["state"], item["lifecycle_id"]
    try:
        result = validate_native_lifecycle(db, key, p.now)
        if result["state"] != state or state not in STATES:
            raise ValueError("FCI_STATE_CHANGED")
        events = list(db.execute("""SELECT occurred_at,to_state,amount,
            CASE WHEN to_state IN ('SUBSCRIBE_REQUESTED','SETTLED') THEN detail_json END AS detail
            FROM paper_family_lifecycle_events WHERE lifecycle_id=?
            AND utc_clock(occurred_at)<=utc_clock(?) ORDER BY rowid""", (key, p.now.isoformat())))
        opened = events[0]
        lines = [("Suscripción", clock(opened["occurred_at"], include_year=True)),
                 ("Importe aplicado al ciclo", number(result["paid"]) + " ARS")]
        allocation = next((v for v in events if v["to_state"] == "SETTLED"), None)
        request = next((v for v in events if v["to_state"] == "REDEEM_REQUESTED"), None)
        if allocation:
            detail = json.loads(allocation["detail"])
            lines.extend([("Suscripción liquidada", clock(allocation["occurred_at"], include_year=True)),
                          ("Cuotapartes", number(detail["units"], 7)),
                          ("Valor de suscripción", number(detail["mark"]["nav"], 6) + " ARS")])
            lines.extend(_valuation_clocks(detail["mark"]))
        if request:
            schedule = _native_redemption_schedule(opened["detail"], request["occurred_at"])
            due = schedule["redemption_due_date"]
            days = result["entry"]["redemption_terms"]["business_days"]
            lines.extend([("Rescate solicitado", clock(request["occurred_at"], include_year=True)),
                          ("Fecha de valuación", schedule["expected_valuation_date"]),
                          ("Plazo registrado", "En el día" if not days else
                           "1 día hábil" if days == 1 else f"{days} días hábiles"),
                          ("Fecha prevista por plazo", due)])
        if state == "REDEEMED":
            lines.extend(_valuation_clocks(result["mark"]))
            lines.extend([("Cuotaparte de rescate", number(result["mark"]["nav"], 6) + " ARS"),
                          ("Acreditación", clock(events[-1]["occurred_at"], include_year=True)),
                          ("Efectivo acreditado", number(events[-1]["amount"]) + " ARS"),
                          ("Resultado realizado", number(result["realized"]) + " ARS")])
        elif state == "REDEEM_REQUESTED":
            rejected = _rejected_nav(attempts.get(symbol, {}), key, request["occurred_at"], p.now)
            text = rejected or "Espera la cuotaparte exacta de la fecha solicitada."
            if p.now.astimezone(TZ).date().isoformat() < due:
                text = f"Espera la fecha prevista del {due} a partir de las {result['entry']['paper_policy']['settlement_hhmm']} ART."
            elif attempts.get(symbol, {}).get("code") == "FCI_NATIVE_PAPER_REDEMPTION_WAITING_WINDOW":
                text = "Espera la ventana de liquidación y una valuación de cierre válida."
            lines.append(("Efectivo sin acreditar", text))
        elif not allocation:
            hint = "Espera el valor de la cuotaparte de la fecha de suscripción."
            if attempts.get(symbol, {}).get("nav_attempt_state") == "READ_FAILED":
                hint = "La consulta de IOL no entregó un valor diario verificable. Se conserva el importe comprometido."
            rejected = _rejected_nav(attempts.get(symbol, {}), key, opened["occurred_at"], p.now)
            if rejected:
                hint = rejected + " Se conserva el importe comprometido."
            lines.append(("Pendiente", hint))
        lines.append(("Secuencia", " → ".join(STATES[v["to_state"]] for v in events)))
    except (ArithmeticError, KeyError, IndexError, TypeError, ValueError, OSError, sqlite3.Error):
        return "<li>" + notice(f"{symbol} · El historial de este ciclo no concilia al corte. No se publican importes.") + "</li>"
    return (f"<li><details data-fund-movement='{e(state)}' data-fund-instrument='{e(symbol)}'>"
            f"<summary class='button'>{e(symbol)} · {e(STATES[state])} · {e(clock(item['updated_at']))}</summary>"
            + "<dl>" + "".join(f"<dt>{e(title)}</dt><dd>{e(value)}</dd>" for title, value in lines)
            + "</dl></details></li>")


def render_movements(p, tick):
    """Two independent ten-row pages, including cycles no longer in the worker's last tick."""
    header = "<section class='panel' data-fund-ledger><h2>Movimientos de FCI · PAPER</h2>"
    attempts = {v.get("symbol"): v for v in (tick or {}).get("instrument_results") or []
                if isinstance(v, dict) and isinstance(v.get("symbol"), str)}
    if not getattr(p.store, "connection", None):
        return header + notice("No hay conexión de lectura al registro de fondos.") + "</section>"
    sections = []
    for field, title, test in (("fci_activos", "Ciclos activos", "<>"), ("fci_rescates", "Rescates acreditados", "=")):
        offset = int(p.filters.get(field, 0))
        where = f"family='FCI' AND state{test}'REDEEMED' AND utc_clock(updated_at)<=utc_clock(?)"
        args = (p.now.isoformat(),)
        counts = p.store.query(f"SELECT count(*) AS n FROM paper_family_lifecycle WHERE {where}", args)
        if not counts:
            return header + notice("Falta el registro de operaciones de fondos para este corte.") + "</section>"
        total = counts[0]["n"]
        rows = p.store.query(f"""SELECT lifecycle_id,instrument,state,updated_at FROM paper_family_lifecycle
            WHERE {where} ORDER BY utc_clock(updated_at) DESC,lifecycle_id LIMIT 10 OFFSET ?""", (*args, offset))
        links = []
        for to, caption in ((offset-10, "Anteriores"), (offset+10, "Siguientes")):
            if 0 <= to < total:
                nav = {k:v for k,v in p.filters.items() if k in {"fci_activos","fci_rescates"}}
                nav[field] = to
                links.append(f"<a class='button' href='/trading/tesoreria?{e(urlencode(nav))}#fondos'>{caption} · {title.lower()}</a>")
        content = "<ul>" + "".join(_movement(p, row, attempts) for row in rows) + "</ul>"
        if not rows:
            content = (notice("No hay movimientos en esta página.") if total else "<p>Sin registros al corte.</p>")
        sections.append(f"<h3 data-fund-count='{total}'>{title} · {total}</h3>" + content + "".join(links))
    return header + "<p id='fondos'>Un ciclo agrupa la suscripción y su eventual rescate. Abrí el fondo para consultar el detalle.</p>" + "".join(sections) + "</section>"
