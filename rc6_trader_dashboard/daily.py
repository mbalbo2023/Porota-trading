"""Session-level PAPER journal details for the visible currency/strategy cohorts."""
from collections import Counter, defaultdict
from datetime import datetime
import re

from rc6_action4_audit import published_audit_is_safe
from rc6_performance.metrics import realized_drawdown
from .projection import JSON_LIMIT, TZ, age, json_object, utc_clock


def report_session(p, publication):
    """Return the ART date independently attested by the PAPER report and its own clocks."""
    payload, state = publication
    if state != "AVAILABLE" or not published_audit_is_safe(payload) or payload.get("status") != "PAPER_READ_ONLY":
        return None
    daily = json_object(payload.get("dashboard_daily_report"))
    window = json_object(payload.get("window"))
    start, end, created = (utc_clock(t) for t in (window.get("from_local"), window.get("to_local"),
                                                   payload.get("generated_at_utc")))
    if not all((start, end, created)) or not start <= end <= created or age(created, p.now) is None:
        return None
    dates = {datetime.fromisoformat(t).astimezone(TZ).date() for t in (start, end, created)}
    day = datetime.fromisoformat(start).astimezone(TZ).date()
    if (len(dates) != 1 or daily.get("periodo") != day.isoformat() or
            daily.get("scope") != "ALL_CONTRACT_FAMILIES_PAPER" or daily.get("closure_state") != "POSTCLOSE_VERIFIED" or
            payload["safety"].get("observer_session_state") != "MARKET_CLOSED" or
            json_object(daily.get("scope_evidence")).get("position_source") != "PRODUCTION_PAPER"):
        return None
    return day


def current_close(p, publication, session=None):
    day = session or p.now.astimezone(TZ).date()
    if report_session(p, publication) != day:
        return False
    release = p.release_evidence[0]
    origin = json_object(publication[0].get("origin"))
    return bool(release and origin.get("deployment_sha") == release["deployment_sha"]
                and origin.get("commit") == release["candidate_sha"])


def hold_reasons(p, session=None):
    """Factual gate ledger, all families; no attribution to the closed cohorts."""
    store = p.store
    columns = store.columns("trade_gate_evaluations")
    if not {"evaluated_at", "final_result", "detail_json"} <= columns:
        return "El ledger de gates no ofrece hora, decisión y detalle para esta consulta."
    day, params = p.daily_where("evaluated_at", session)
    before = len(store.errors)
    groups = store.query(f"""WITH causes AS (
        SELECT final_result, CASE WHEN length(CAST(detail_json AS BLOB)) <= {JSON_LIMIT} AND json_valid(detail_json)
               THEN json_extract(detail_json,'$.reason_code') END AS code
        FROM trade_gate_evaluations WHERE {day} AND julianday(evaluated_at)<=julianday(?)
          AND final_result IN ('HOLD','BLOCKED')
    ), totals AS (SELECT code,count(*) AS n,SUM(final_result='BLOCKED') AS blocked FROM causes GROUP BY code)
        SELECT code,n,SUM(n) OVER () AS total,SUM(blocked) OVER () AS blocked
        FROM totals ORDER BY n DESC,code LIMIT 5""",
        (*params, p.now.isoformat()))
    if len(store.errors) != before:
        return "Falló la lectura de las decisiones HOLD/BLOCKED de la rueda."
    motor = "HOLD del motor sin medición verificable."
    if {"source", "action", "decided_at"} <= store.columns("paper_decisions"):
        window, times = p.daily_where("decided_at", session)
        counts = store.query(f"""SELECT COUNT(*) AS n FROM paper_decisions
            WHERE source='PRODUCTION_PAPER' AND action='HOLD' AND {window}
            AND julianday(decided_at)<=julianday(?)""", (*times, p.now.isoformat()))
        if counts:
            motor = f"HOLD del motor PAPER {counts[0]['n']}."
    if not groups:
        return motor + " El ledger registró 0 decisiones finales HOLD/BLOCKED en esta rueda."
    total, blocked = groups[0]["total"], groups[0]["blocked"]
    parts = []
    for item in groups:
        code = item["code"]
        label = code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code) else "Sin código PIT publicable"
        parts.append(f"{label} {item['n']}/{total}")
    return (f"{motor} Gates de admisión · BLOCKED {blocked} · HOLD {total - blocked}. "
            f"Principales motivos de los {total} gates sin admisión · " + " · ".join(parts))


def comparison_receipts(p):
    """Describe only the SHADOW evidence published for this time slice."""
    cut = p.shadow
    if not cut.get("report") and cut.get("state") == "SHADOW_IDLE_MARKET_CLOSED":
        cut = p.shadow_history
    report = cut.get("report") or {}
    clock = utc_clock(report.get("as_of"))
    if not clock or age(clock, p.now) is None or datetime.fromisoformat(clock).astimezone(TZ).date() != p.now.astimezone(TZ).date():
        return ("Falta una generación SHADOW de esta rueda para medir descubrimientos tardíos y contrastar las pruebas OOS. "
                + str(cut.get("reason") or "Sin reloj de publicación vigente."))
    funnel = json_object(report.get("operational_funnel"))
    outcomes = json_object(funnel.get("late_missed_discovery"))
    measured = outcomes.get("measured") if outcomes.get("status") == "MEASURED_CAUSAL_SUBSET" else None
    allowed = {"TIMELY_DISCOVERY", "LATE_DISCOVERY", "MISSED_DISCOVERY_WITH_VERIFIED_COVERAGE"}
    counts = Counter()
    for item in measured if isinstance(measured, list) else ():
        if not isinstance(item, dict) or item.get("status") not in allowed:
            continue
        event = utc_clock(item.get("event_at"))
        if event and event <= clock and datetime.fromisoformat(event).astimezone(TZ).date() == p.now.astimezone(TZ).date():
            counts[item["status"]] += 1
    n = sum(counts.values())
    discovery = (f"Se acreditaron {n} eventos. A tiempo {counts['TIMELY_DISCOVERY']}/{n}, "
                 f"tardíos {counts['LATE_DISCOVERY']}/{n}, "
                 f"omitidos con cobertura {counts['MISSED_DISCOVERY_WITH_VERIFIED_COVERAGE']}/{n}."
                 if n else "El corte no aporta eventos comparables con plazo y cobertura para esta rueda.")
    lab = json_object(report.get("entry_signal_lab"))
    oos = ("El laboratorio declara que la muestra no es independiente y la ventaja económica sigue sin validarse."
           if lab.get("sample_is_independent") is False and lab.get("economic_edge_validated") is False else
           "Falta una validación económica fuera de muestra vinculada a estas posiciones y a su baseline.")
    return f"Generación SHADOW {report.get('generation_id') or 'sin ID'} · {clock}. {discovery} {oos}"


def journal_details(store, groups, condition, params):
    if not groups:
        return
    cohorts = [(r["currency"], r["family"], r["strategy"]) for r in groups]
    columns = store.columns("paper_positions")
    def column(name):
        return name if name in columns else "NULL"

    values = ",".join("(?,?,?)" for _ in cohorts)
    before = len(store.errors)
    # One read snapshot and one copy of each CLOSED position. Its final amounts
    # already include its prior partial executions (PaperBroker finalization).
    closed = store.query(f"""WITH visible(ccy,family,strategy) AS (VALUES {values})
        SELECT currency,asset_class,strategy_version,{column('paper_id')} AS identifier,
          utc_clock({column('opened_at')}) AS opened,utc_clock(closed_at) AS closed,
          {column('close_reason')} AS reason, net_pnl
        FROM paper_positions JOIN visible ON currency IS ccy AND asset_class IS family
          AND strategy_version IS strategy WHERE {condition}
        ORDER BY closed,identifier""", (*[key for cohort in cohorts for key in cohort], *params))
    from rc6_paper_retrospective import FI_SETTLEMENT, fi_exit_cause
    # Group the initiating decision, not the accounting operation. Keep the
    # closed position in the denominator even when its intent is unavailable.
    sales = [item for item in closed if item["reason"] == FI_SETTLEMENT]
    for offset in range(0, len(sales), 100):
        batch = sales[offset:offset+100]  # by_keys returns at most 200 rows, two phases per position
        ids = [item["identifier"] for item in batch]
        intents = {x["paper_id"]: x for x in store.by_keys("paper_exit_intents", "paper_id", ids)}
        originals = {x["paper_id"]: x for x in store.by_keys("paper_exit_assessments", "paper_id", ids)
                     if x.get("phase") == "ORIGINAL"}
        for item in batch:
            key = item["identifier"]
            position = dict(paper_id=key, asset_class=item["asset_class"], opened_at=item["opened"],
                            closed_at=item["closed"], source="PRODUCTION_PAPER")
            item["reason"] = fi_exit_cause(position, intents.get(key), originals.get(key), store.now)
    records = defaultdict(list)
    for item in closed:
        records[(item["currency"], item["asset_class"], item["strategy_version"])].append(item)
    for row, cohort in zip(groups, cohorts):
        items = records[cohort]
        size = row["sample_size"]
        if before != len(store.errors) or len(items) != size:
            reason = "La lectura de los cierres individuales no concuerda con la muestra agrupada."
            row.update(holding_time_reason=reason, drawdown_reason=reason, exit_reasons_reason=reason)
            continue
        durations = [(datetime.fromisoformat(r["closed"]) - datetime.fromisoformat(r["opened"])).total_seconds()
                     for r in items if r["opened"] and r["closed"] and r["opened"] <= r["closed"]]
        reasons = Counter(str(r["reason"]).strip() for r in items if str(r["reason"] or "").strip())
        row.update(holding_time=sum(durations) / len(durations) if durations else None,
                   clock_coverage=f"{len(durations)}/{size} cierres con apertura y cierre ordenados",
                   holding_time_reason="Ningún cierre de la muestra tiene ambos relojes válidos y ordenados.",
                   exit_reasons=" · ".join(f"{reason} ({n}/{size})" for reason, n in sorted(reasons.items())),
                   exit_reasons_reason="Ninguno de los cierres de esta cohorte tiene un motivo registrado.",
                   reason_coverage=f"{sum(reasons.values())}/{size} cierres con causa registrada")
        if (row["currency"] and row["currency"] not in {"UNKNOWN", "NO_VERIFICADO"}
                and row["invalid_amounts"] == 0 and all(r["closed"] and r["identifier"] for r in items)):
            row["drawdown"] = str(realized_drawdown(r["net_pnl"] for r in items))
        else:
            row["drawdown_reason"] = "El cálculo requiere moneda, PnL neto, hora e ID de cada cierre para ordenar la trayectoria realizada."
