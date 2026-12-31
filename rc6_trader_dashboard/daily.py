"""Session-level PAPER journal details for the visible currency/strategy cohorts."""
from collections import Counter
from contextlib import closing
from itertools import groupby
from datetime import datetime
import re

from rc6_action4_audit import published_audit_is_safe
from rc6_performance.metrics import RealizedDrawdown
from .primitives import JSON_LIMIT, TZ, age, json_object, utc_clock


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




def _cohort(item):
    return item["currency"], item["asset_class"], item["strategy_version"]


def _resolve_sales(store, sales, reasons, fi_exit_cause):
    if not sales:
        return
    ids = [item["identifier"] for item in sales]
    intents = {x["paper_id"]: x for x in store.by_keys("paper_exit_intents", "paper_id", ids)}
    originals = {x["paper_id"]: x for x in store.by_keys("paper_exit_assessments", "paper_id", ids)
                 if x.get("phase") == "ORIGINAL"}
    for item in sales:
        key = item["identifier"]
        position = dict(paper_id=key, asset_class=item["asset_class"], opened_at=item["opened"],
                        closed_at=item["closed"], source="PRODUCTION_PAPER")
        cause = fi_exit_cause(position, intents.get(key), originals.get(key), store.now)
        if str(cause or "").strip():
            reasons[str(cause).strip()] += 1
    sales.clear()


def _summarize(store, items, row, fi_settlement, fi_exit_cause):
    count = clocks = 0
    reasons = Counter()
    sales = []
    trajectory = RealizedDrawdown()
    drawdown_valid = bool(row and row["currency"] and row["currency"] not in {"UNKNOWN", "NO_VERIFICADO"}
                          and row["invalid_amounts"] == 0)
    drawdown_error = None

    def durations():
        nonlocal count, clocks, drawdown_valid, drawdown_error
        for item in items:
            count += 1
            if item["reason"] == fi_settlement:
                sales.append(item)
                if len(sales) == 100:  # by_keys permits 2 assessments per position
                    _resolve_sales(store, sales, reasons, fi_exit_cause)
            elif str(item["reason"] or "").strip():
                reasons[str(item["reason"]).strip()] += 1
            drawdown_valid = drawdown_valid and bool(item["closed"] and item["identifier"])
            if drawdown_valid and drawdown_error is None:
                try:
                    trajectory.add(item["net_pnl"])
                except (ValueError, ArithmeticError) as exc:
                    # Defer errors until the complete sample is accredited, just
                    # as the prior list-based drawdown did after its checks.
                    drawdown_error = exc
            if item["opened"] and item["closed"] and item["opened"] <= item["closed"]:
                clocks += 1
                yield (datetime.fromisoformat(item["closed"]) -
                       datetime.fromisoformat(item["opened"])).total_seconds()

    # Preserve Python's sum and its evaluation order, including float precision.
    holding_total = sum(durations())
    _resolve_sales(store, sales, reasons, fi_exit_cause)
    return count, clocks, holding_total, reasons, drawdown_valid, trajectory.value, drawdown_error


def journal_details(store, groups, condition, params):
    if not groups:
        return
    cohorts = [(r["currency"], r["family"], r["strategy"]) for r in groups]
    cohort_rows = dict(zip(cohorts, groups))
    columns = store.columns("paper_positions")
    def column(name):
        return name if name in columns else "NULL"

    values = ",".join("(?,?,?)" for _ in cohorts)
    before = len(store.errors)
    summaries = {}
    from rc6_paper_retrospective import FI_SETTLEMENT, fi_exit_cause
    # One snapshot, one complete ordered scan: group boundaries avoid retaining
    # all CLOSED positions, their durations or duplicate per-cohort row lists.
    # Preserve the prior close-clock/identifier order *inside* every cohort.
    # Native FI sales retain their original intent/assessment lookup semantics,
    # with an independently bounded batch and no dropped closures.
    with closing(store.iter_query(f"""WITH visible(ccy,family,strategy) AS (VALUES {values})
        SELECT currency,asset_class,strategy_version,{column('paper_id')} AS identifier,
          utc_clock({column('opened_at')}) AS opened,utc_clock(closed_at) AS closed,
          {column('close_reason')} AS reason, net_pnl
        FROM paper_positions JOIN visible ON currency IS ccy AND asset_class IS family
          AND strategy_version IS strategy WHERE {condition}
        ORDER BY currency COLLATE BINARY,asset_class COLLATE BINARY,strategy_version COLLATE BINARY,
          closed,identifier""", (*[key for cohort in cohorts for key in cohort], *params))) as closed:
        for cohort, items in groupby(closed, _cohort):
            summary = _summarize(store, items, cohort_rows.get(cohort), FI_SETTLEMENT, fi_exit_cause)
            if cohort in cohort_rows:
                summaries[cohort] = summary

    # Publish only after the whole read succeeds; a late SQLite or receipt
    # read error invalidates all affected details as before.
    for row, cohort in zip(groups, cohorts):
        count, clocks, holding_total, reasons, drawdown_valid, drawdown, error = summaries.get(
            cohort, (0, 0, 0, Counter(), bool(row["currency"] and
                row["currency"] not in {"UNKNOWN", "NO_VERIFICADO"} and row["invalid_amounts"] == 0), 0, None))
        size = row["sample_size"]
        if before != len(store.errors) or count != size:
            reason = "La lectura de los cierres individuales no concuerda con la muestra agrupada."
            row.update(holding_time_reason=reason, drawdown_reason=reason, exit_reasons_reason=reason)
            continue
        row.update(holding_time=holding_total / clocks if clocks else None,
                   clock_coverage=f"{clocks}/{size} cierres con apertura y cierre ordenados",
                   holding_time_reason="Ningún cierre de la muestra tiene ambos relojes válidos y ordenados.",
                   exit_reasons=" · ".join(f"{reason} ({n}/{size})" for reason, n in sorted(reasons.items())),
                   exit_reasons_reason="Ninguno de los cierres de esta cohorte tiene un motivo registrado.",
                   reason_coverage=f"{sum(reasons.values())}/{size} cierres con causa registrada")
        if drawdown_valid:
            if error is not None:
                raise error
            row["drawdown"] = str(drawdown)
        else:
            row["drawdown_reason"] = "El cálculo requiere moneda, PnL neto, hora e ID de cada cierre para ordenar la trayectoria realizada."
