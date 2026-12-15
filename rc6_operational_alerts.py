from __future__ import annotations
import hashlib,re
from contextlib import closing
from datetime import timedelta

from bn_telegram_bus import enqueue
from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ, byma_paper_spot_open

IOL_AUTH = 'IOL_REST_AUTH'
IOL_MARKET = 'IOL_REST_MARKETDATA'
# Same freshness horizon as open_market_findings in ops_introspection_rc6.
_FRESH = timedelta(seconds=300)

CRITICAL_COMPONENTS={'PPI_PRODUCTION_AUTH','PPI_PRODUCTION_MARKETDATA','PPI_PRODUCTION_HISTORY'}
MATERIAL_BAD={'ROJO','ERROR','COOLDOWN','RATE_LIMIT'}; GOOD={'VERDE','OK','READY'}
def _clean(text):
    s=str(text or ''); s=re.sub(r'(?i)(token|secret|password|authorization|cookie)\s*[:=]\s*\S+',r'\1=[OFUSCADO]',s); s=re.sub(r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}','[JWT_OFUSCADO]',s); return s[:600]
def _class(s):
    s=str(s or '').upper(); return 'BAD' if s in MATERIAL_BAD else ('GOOD' if s in GOOD else 'OTHER')


_CAUSES = {
    "IOL_HTTP_401": "IOL rechazó la autenticación de una consulta (HTTP 401).",
    "IOL_HTTP_403": "IOL rechazó el acceso a una consulta (HTTP 403).",
    "IOL_HTTP_429": "IOL indicó límite de consultas (HTTP 429).",
    "IOL_TRADE_STREAM_NOT_READY": "El flujo de negocios no estaba listo para los instrumentos consultados.",
    "IOL_TRADE_SAMPLE_ABSENT": "Faltó una operación reciente en la muestra.",
    "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED": "Faltó verificar la plaza en dólares de la especie.",
    "IOL_HTTP_404_ASSET": "IOL no encontró la especie consultada (HTTP 404).",
    "IOL_LAST_TRADE_STALE": "El último negocio de la muestra estaba vencido.",
    "IOL_GATEWAY_UNAVAILABLE": "El lector perdió la conexión con el Gateway local.",
    "IOL_GATEWAY_METRICS_UNVERIFIED": "No se pudo verificar la respuesta del Gateway local.",
    "SCANNER_SQLITE_ERROR": "El escáner encontró un error local de SQLite.",
}
_ASSET_MISSES = frozenset(("IOL_HTTP_404_ASSET", "IOL_LAST_TRADE_STALE",
                           "IOL_TRADE_SAMPLE_ABSENT", "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"))


def single_asset_gap(evidence, previous, last_success, checked):
    """One asset-level miss following a live success cannot prove a service outage."""
    if previous != "VERDE" or evidence not in _ASSET_MISSES or not last_success:
        return False
    try:
        last = aware_datetime(last_success).astimezone(TZ)
        at = aware_datetime(checked).astimezone(TZ)
        from rc6_iol_intraday import FRESH_SECONDS
        return last.date() == at.date() and 0 < (at - last).total_seconds() <= FRESH_SECONDS
    except (TypeError, ValueError, OverflowError):
        return False


def sample_cause(outcomes, *, limited=False):
    """Classify only dispatched observations. Never interpolate a provider's error string."""
    if limited:
        return "IOL_HTTP_429"
    codes = [r.get("reason") for r in outcomes if r.get("read_started") is True]
    for reason in ("IOL_HTTP_401", "IOL_HTTP_403", "IOL_HTTP_429", "IOL_GATEWAY_UNAVAILABLE",
                   "IOL_TRADE_STREAM_NOT_READY", "SCANNER_SQLITE_ERROR"):
        if reason in codes:
            return reason
    return codes[0] if len(codes) == 1 and codes[0] in _ASSET_MISSES else None


def report_admission_recovery(store, now):
    """Resolve an actual opening HOLD once, only with a subsequent verified live GO."""
    from rc6_paper_admission_gate import RECOVERY_PHASE, paper_admission_check
    at = aware_datetime(now).astimezone(TZ)
    if not byma_paper_spot_open(at):
        return False
    day = at.date().isoformat()
    key = "session-phase:OPEN:" + day
    resolved = "session-admission:GO:" + day
    with closing(store.connect()) as c:
        c.execute("PRAGMA busy_timeout=100")
        initial = c.execute("""SELECT created_at,body,state FROM paper_notification_outbox
            WHERE event_key=? AND kind='SESSION_PHASE'""", (key,)).fetchone()
        if (not initial or "Admisión PAPER HOLD · " not in initial[1]
                or initial[2] not in {"PENDING", "SENDING", "SENT"}
                or c.execute("SELECT 1 FROM paper_notification_outbox WHERE event_key=?", (resolved,)).fetchone()):
            return True
        check = paper_admission_check(now=at)
        if (check.allowed is not True or check.source != RECOVERY_PHASE or check.receipt_at is None
                or check.reason != "PAPER_INTRADAY_PREOPEN_RECOVERED"):
            return False
        opened = aware_datetime(initial[0]).astimezone(TZ)
        issued = aware_datetime(check.receipt_at).astimezone(TZ)
        if not (opened.date() == at.date() and opened < issued <= at):
            return False
        # Keep the original message and its ACK. A restart or a publisher race
        # must not send a second resolution for this session.
        body = ("🟢 POROTA — ADMISIÓN PAPER RECUPERADA\n"
                f"El HOLD de apertura pasó a GO a las {issued:%H:%M:%S} ART.\n"
                f"{check.reason}\nCada instrumento conserva sus controles. Sólo simulación.")
        with c:
            enqueue(c, resolved, "PAPER_ADMISSION_CHANGE", body, at.isoformat(), priority=15)
        return True


def _iol_transition(c, *, component, state, checked_at, last_success_at, real_orders_sent, evidence=None):
    """One incident for the scanner. AUTH failure often also breaks MARKETDATA.

    The scanner records AUTH, possibly invalidates it, then records MARKETDATA.
    Only that final event can confirm a cycle. Never relay raw gateway errors.
    """
    checked = aware_datetime(checked_at).astimezone(TZ)
    row = c.execute("""SELECT incident_key,auth_at,first_pair_at,checked_at
                       FROM paper_iol_health_incident WHERE id=1""").fetchone()
    incident, auth, first, latest = row or (None, None, None, None)
    if latest and checked <= aware_datetime(latest):
        return False

    def recent(stamp):
        if not stamp:
            return False
        at = aware_datetime(stamp).astimezone(TZ)
        return at.date() == checked.date() and timedelta(0) < checked - at <= _FRESH

    outgoing = None
    when = checked.isoformat()
    category = _class(state)
    if not byma_paper_spot_open(checked):
        auth = first = None
    elif category == 'BAD':
        auth = first = None
        if not incident:
            digest = hashlib.sha256(when.encode()).hexdigest()[:16]
            incident = f'operational-health:{component}:BAD:{digest}'
            reason = ('Sesión o conexión sin verificar.' if component == IOL_AUTH
                      else 'El ciclo no obtuvo cotizaciones útiles.')
            reason = _CAUSES.get(evidence, reason)
            body = (f'POROTA · ALERTA OPERATIVA IOL REST · {checked:%H:%M:%S} ART\n{component} · {reason}\n'
                    f'Órdenes reales enviadas {int(real_orders_sent or 0)}')
            outgoing = (incident, 'OPERATIONAL_HEALTH_RED', body, 5)
    elif not incident or category != 'GOOD' or last_success_at != checked_at:
        # AMARILLO, cached successes and gateway attachment are not evidence.
        auth = first = None
    elif component == IOL_AUTH:
        if auth:  # Previous cycle never supplied its MARKETDATA result.
            first = None
        auth = when
    else:
        if not recent(auth):
            first = None
        elif not recent(first):
            first = when
        else:
            key = incident.replace(':BAD:', ':GOOD:')
            body = (f'POROTA · RECUPERACIÓN OPERATIVA IOL REST · {checked:%H:%M:%S} ART\n'
                    'Dos ciclos consecutivos con sesión verificada y cotizaciones útiles '
                    'en la muestra.\n'
                    f'Órdenes reales enviadas {int(real_orders_sent or 0)}\n'
                    'La recuperación no habilita producción real automáticamente.')
            outgoing = (key, 'OPERATIONAL_HEALTH_RECOVERY', body, 8)
            incident = first = None
        auth = None

    # _health catches bridge errors to preserve the api_health update. Keep the
    # incident and the outbox insert atomic even in that case.
    c.execute('SAVEPOINT iol_health_notice')
    try:
        c.execute("""INSERT INTO paper_iol_health_incident VALUES(1,?,?,?,?)
                     ON CONFLICT(id) DO UPDATE SET incident_key=excluded.incident_key,
                     auth_at=excluded.auth_at,first_pair_at=excluded.first_pair_at,
                     checked_at=excluded.checked_at""", (incident, auth, first, when))
        if outgoing:
            key, kind, body, priority = outgoing
            return enqueue(c, key, kind, body, checked_at, priority=priority)
        return False
    except Exception:
        c.execute('ROLLBACK TO iol_health_notice')
        raise
    finally:
        c.execute('RELEASE iol_health_notice')


def enqueue_transition(c,*,component,previous_state,state,detail,checked_at,last_success_at=None,source='',real_orders_sent=0,evidence=None):
    component=str(component or '').upper()
    if component in (IOL_AUTH, IOL_MARKET) and source == 'IOL REST':
        return _iol_transition(c, component=component, state=state, checked_at=checked_at,
                               last_success_at=last_success_at, real_orders_sent=real_orders_sent, evidence=evidence)
    if component not in CRITICAL_COMPONENTS:return False
    before,after=_class(previous_state),_class(state)
    if after=='OTHER' or before==after:return False
    if after=='GOOD' and before!='BAD':return False
    if after=='BAD' and before=='BAD':return False
    incident=hashlib.sha256(f'{component}|{after}|{last_success_at or "NEVER"}'.encode()).hexdigest()[:16]
    key=f'operational-health:{component}:{after}:{incident}'; state=str(state or '').upper()
    if after=='BAD':
        body=f'POROTA · ALERTA OPERATIVA\n{component}: {state}\nCausa: {_clean(detail)}\nÚltimo OK: {last_success_at or "sin registro"}\nFuente: {_clean(source)}\nÓrdenes reales enviadas: {int(real_orders_sent or 0)}\nAcción: mantener fail-closed y revisar la fuente sin forzar reintentos.'; kind='OPERATIONAL_HEALTH_RED'; priority=5
    else:
        body=f'POROTA · RECUPERACIÓN OPERATIVA\n{component}: {state}\nDetalle: {_clean(detail)}\nFuente: {_clean(source)}\nÓrdenes reales enviadas: {int(real_orders_sent or 0)}\nLa recuperación no habilita producción real automáticamente.'; kind='OPERATIONAL_HEALTH_RECOVERY'; priority=8
    return enqueue(c,key,kind,body,checked_at,priority=priority)
