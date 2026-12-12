"""Projection of committed monthly PAPER evidence and public benchmark versions."""
from datetime import datetime
from decimal import Decimal
import re
import sqlite3

from rc6_monthly_learning import FIRST_MONTH, month_index, read_benchmarks, read_snapshots
from .projection import TZ, decimal_amount

SOURCE = "Cierre mensual PAPER ARS · ledger y valuaciones de cierre · REM BCRA e IPC INDEC"
BCRA = "https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/informes/"
INDEC = "https://www.indec.gob.ar/ftp/cuadros/publicaciones/calendario_2sem2026.pdf"
MONTH = re.compile(r"\d{4}-\d{2}\Z")
MAX_MONTHS = 120
PAGE_MONTHS = 10


def _dated(publication_day):
    # These REM releases specify the publication day and a variable closing
    # hour. After local midnight the whole published day has elapsed.
    return datetime.fromisoformat(publication_day + "T00:00:00-03:00")


REM = (
    ("2026-11", "1.7", "REM-2026-10", _dated("2026-11-06"), BCRA + "relevamiento-expectativas-mercado-2026-10.pdf"),
    ("2026-12", "1.8", "REM-2026-10", _dated("2026-11-06"), BCRA + "relevamiento-expectativas-mercado-2026-10.pdf"),
    ("2026-11", "1.8", "REM-2026-11", _dated("2026-12-05"), BCRA + "relevamiento-expectativas-mercado-2026-11.pdf"),
    ("2026-12", "1.9", "REM-2026-11", _dated("2026-12-05"), BCRA + "relevamiento-expectativas-mercado-2026-11.pdf"),
)
REM_RELEASE_DATES = {"REM-2026-10": "2026-11-05", "REM-2026-11": "2026-12-04"}
# Optional immutable archived releases. New official IPC observations come
# automatically from the versioned receipts of the existing macro worker.
IPC = ()
IPC_SCHEDULE = {
    "2026-11": ("2026-12-15T16:00:00-03:00", "INDEC-CALENDARIO-2026-S2-2026-10-01", _dated("2026-10-02"), INDEC),
}
REASONS = {
    "MONTHLY_CLOSE_READ_BUDGET": "El cierre superó el límite de lectura del ledger.",
    "MONTHLY_CLOSE_SCHEMA_OR_READ_BUDGET": "La lectura acotada del ledger mensual quedó incompleta.",
    "ARS_CLOSE_RECEIPTS_UNVERIFIED": "Algunos cierres quedaron fuera de la cohorte por falta de conciliación.",
    "NO_CLOSED_POSITION": "Sin posiciones cerradas y conciliadas en el período.",
    "ARS_CERTIFIED_BOUNDARY_MARK_MISSING": "Falta una marca ARS de cierre vigente al inicio o al final del período.",
    "ARS_TRADING_CALENDAR_UNVERIFIED": "El período requiere un calendario de ruedas auditado.",
    "ARS_CAPITAL_BASIS_UNVERIFIED": "Falta acreditar la base de capital ARS de las valuaciones.",
    "ARS_EQUITY_SOURCE_OR_READ_BUDGET": "La lectura acotada de valuaciones ARS quedó incompleta.",
    "ARS_DAILY_EQUITY_SERIES_INCOMPLETE": "Faltan valuaciones ARS de cierre en una o más ruedas del período.",
}


def _last_known(observations, month, cutoff):
    candidates = (item for item in observations if item[0] == month and item[3] <= cutoff)
    return max(candidates, key=lambda item: item[3], default=None)


def _data(row, tag, item, state):
    if item:
        _, value, version, known_at, source = item
        row.update({f"{tag}_pct": value, f"{tag}_version": version, f"{tag}_known_at": known_at.isoformat(),
                    f"{tag}_source": source, f"{tag}_state": state})


def _real(nominal, inflation):
    return str(Decimal(100) * ((1 + nominal/100) / (1 + inflation/100) - 1))


def _merge_benchmarks(row, now, ipc_observations=()):
    month = row["month"]
    row.update(ipc_state="PENDING", ipc_reason="Falta la publicación oficial del IPC para este mes.",
               rem_state="NO_VERIFICADO", rem_reason="Falta una edición REM publicada para este mes.")
    if _last_known(REM, month, datetime.fromisoformat(month + "-01T00:00:00-03:00")) is None:
        for key in ("rem_open_pct", "rem_open_version", "rem_open_known_at"):
            row[key + "_reason"] = "Sin estimación REM acreditada al inicio del mes."
    rem = _last_known(REM, month, now)
    _data(row, "rem", rem, "ESTIMATE")
    if rem:
        open_month = datetime.fromisoformat(month + "-01T00:00:00-03:00")
        forecast_at_open = _last_known(REM, month, open_month)
        row.update(rem_reason="", rem_released_on=REM_RELEASE_DATES.get(rem[2]),
                   rem_known_at_period_open=rem == forecast_at_open,
                   rem_open_pct=forecast_at_open[1] if forecast_at_open else None,
                   rem_open_version=forecast_at_open[2] if forecast_at_open else None,
                   rem_open_known_at=forecast_at_open[3].isoformat() if forecast_at_open else None)
    if row["period_state"] == "PARTIAL":
        row.update(real_return_reason="El IPC y el REM mensuales requieren un período completo comparable.",
                   rem_real_reason="El retorno del mes está en curso.")
        return row
    schedule = IPC_SCHEDULE.get(month)
    if schedule and schedule[2] <= now:
        release_at, version, known_at, source = schedule
        row.update(ipc_scheduled_at=release_at, ipc_version=version, ipc_schedule_known_at=known_at.isoformat(), ipc_source=source)
        if now < datetime.fromisoformat(release_at):
            row["ipc_release_at"] = release_at
        else:
            row.update(ipc_state="NO_VERIFICADO", ipc_reason="Falta acreditar el dato de la publicación de INDEC.")
    observed = _last_known((*IPC, *ipc_observations), month, now)
    _data(row, "ipc", observed, "OBSERVED")
    if observed:
        row.update(ipc_reason="", ipc_release_at=None)
    if row["period_state"] == "AWAITING_FINAL_CUT":
        reason = "Falta publicar el cierre mensual completo del patrimonio PAPER ARS."
        row.update(real_return_reason=reason, rem_real_reason=reason)
        return row
    nominal, ipc, estimate = (decimal_amount(row.get(key)) for key in ("return_pct", "ipc_pct", "rem_pct"))
    if nominal is None:
        row.update(real_return_reason="Falta el retorno neto de cartera.", rem_real_reason="Falta el retorno neto de cartera.")
    elif ipc is not None and ipc > -100:
        row.update(real_return_pct=_real(nominal, ipc), rem_real_reason="El mes tiene IPC observado.")
    elif estimate is not None and estimate > -100:
        row.update(real_return_reason=row["ipc_reason"], rem_real_pct=_real(nominal, estimate), rem_gap_pp=str(nominal-estimate))
    else:
        row.update(real_return_reason=row["ipc_reason"], rem_real_reason=row["rem_reason"])
    return row


def _compound(rows, field):
    factor = Decimal(1)
    for row in rows:
        value = decimal_amount(row.get(field))
        if value is None or value <= -100:
            return None
        factor *= 1 + value/100
    return 100 * (factor - 1) if rows else None


def _cumulative(rows):
    complete = [row for row in rows if row["period_state"] != "PARTIAL"]
    nominal = (_compound(complete, "return_pct")
               if all(row["period_state"] == "COMPLETE" for row in complete) else None)
    ipc = _compound(complete, "ipc_pct")
    result = {"periods": len(complete), "currency": "ARS",
              "return_pct": str(nominal) if nominal is not None else None,
              "return_reason": "Falta retorno certificado para uno o más meses completos." if complete else "Aún no hay meses completos.",
              "ipc_pct": str(ipc) if ipc is not None else None,
              "ipc_reason": "Falta IPC oficial para uno o más meses completos." if complete else "Aún no hay meses completos.",
              "real_return_pct": _real(nominal, ipc) if nominal is not None and ipc is not None else None,
              "real_return_reason": "Falta retorno neto o IPC observado para completar el acumulado."}
    if any(row.get("close_state") not in {"RECONCILED", "NO_SAMPLE", "PARTIAL"} for row in rows):
        return result | {"close_reason": "Faltan publicaciones de cierres en la cohorte desde noviembre."}
    wins = sum(row["wins"] for row in rows)
    count = sum(row["sample_size"] for row in rows)
    return result | {"wins": wins, "sample_size": count, "win_rate": str(100*Decimal(wins)/count) if count else None,
                     "close_reason": "Algunos cierres no tienen recibos conciliados." if any(row.get("unreconciled") for row in rows) else ""}


def monthly_rows(p):
    """Read EOD snapshots only. The dashboard also works before any publication."""
    current = p.now.astimezone(TZ).date()
    months = [month.isoformat()[:7] for month in month_index(current)]
    selection = p.filters.get("mes")
    evidence = {"source": SOURCE, "state": "NO_VERIFICADO"}
    if not months:
        return [], evidence | {"reason": "El rendimiento se publica desde noviembre de 2026."}
    if selection and (not MONTH.fullmatch(selection) or selection not in months):
        return [], evidence | {"reason": "El mes debe estar entre noviembre de 2026 y el mes en curso."}
    if len(months) > MAX_MONTHS:
        return [], evidence | {"reason": "El período excede el límite de lectura de publicaciones mensuales."}
    try:
        saved = read_snapshots(p.store.path, p.now, months, connection=p.store.connection)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
        saved = {}
    try:
        ipc = read_benchmarks(p.store.path, p.now, months, connection=p.store.connection)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
        ipc = ()
    rows = []
    for month in months:
        row = saved.get(month, {"month": month, "currency": "ARS",
                               "period_state": "PARTIAL" if month == current.isoformat()[:7] else "COMPLETE",
                               "return_state": "NO_VERIFICADO", "close_state": "NO_VERIFICADO",
                               "return_reason": "Falta la publicación del cierre PAPER ARS para este mes.",
                               "close_reason": "Falta la publicación de cierres del ledger para este mes."})
        if row["period_state"] == "PARTIAL" and month != current.isoformat()[:7]:
            row = row | {"period_state": "AWAITING_FINAL_CUT"}
        for field in ("return_reason", "close_reason", "drawdown_reason"):
            if row.get(field) in REASONS:
                row[field] = REASONS[row[field]]
        rows.append(_merge_benchmarks(row, p.now, ipc))
    visible = [row for row in reversed(rows) if not selection or row["month"] == selection]
    return visible[:PAGE_MONTHS], evidence | {"state": "AVAILABLE" if saved else "NO_VERIFICADO",
            "as_of": max((row["known_at"] for row in saved.values()), default=None), "cumulative": _cumulative(rows)}
