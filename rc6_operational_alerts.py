from __future__ import annotations
import hashlib,os,re
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta

from bn_telegram_bus import enqueue
from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ, byma_paper_spot_open

IOL_AUTH = 'IOL_REST_AUTH'
IOL_MARKET = 'IOL_REST_MARKETDATA'
LOCAL_RENEWAL_DUE = "IOL_LOCAL_RENEWAL_DUE"
# Same freshness horizon as open_market_findings in ops_introspection_rc6.
_FRESH = timedelta(seconds=300)

CRITICAL_COMPONENTS={'PPI_PRODUCTION_AUTH','PPI_PRODUCTION_MARKETDATA','PPI_PRODUCTION_HISTORY'}
MATERIAL_BAD={'ROJO','ERROR','COOLDOWN','RATE_LIMIT'}; GOOD={'VERDE','OK','READY'}
def _clean(text):
    s=str(text or ''); s=re.sub(r'(?i)(token|secret|password|authorization|cookie)\s*[:=]\s*\S+',r'\1=[OFUSCADO]',s); s=re.sub(r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}','[JWT_OFUSCADO]',s); return s[:600]
def _class(s):
    s=str(s or '').upper(); return 'BAD' if s in MATERIAL_BAD else ('GOOD' if s in GOOD else 'OTHER')


_CAUSES = {
    LOCAL_RENEWAL_DUE: ("Sesión sin vigencia acreditada. El Gateway alcanzó el límite local "
                        "de renovación y todavía no inició el intento."),
    "IOL_HTTP_401": "IOL rechazó la autenticación de una consulta (HTTP 401).",
    "IOL_HTTP_403": "IOL rechazó el acceso a una consulta (HTTP 403).",
    "IOL_HTTP_429": "IOL indicó límite de consultas (HTTP 429).",
    "IOL_AUTH_EXIT_401": ("Sesión sin vigencia acreditada. Durante el ciclo el Gateway registró "
                          "HTTP 401 en una consulta del lector de salidas."),
    "IOL_TRADE_QUOTE_MISMATCH": "No se pudo conciliar el negocio con la cotización de la muestra.",
    "IOL_TRADE_QUOTE_MISMATCH_AND_VENUE": ("La muestra tuvo negocios sin conciliar con la cotización "
                                           "y especies sin plaza en dólares verificada."),
    "IOL_TRADE_STREAM_NOT_READY": "El flujo de negocios no estaba listo para los instrumentos consultados.",
    "IOL_WS_EXIT_401_OAUTH_200": ("El flujo de negocios no estaba listo. En los últimos 60 s se registraron "
                                  "HTTP 401 en el lector de salidas y HTTP 200 en la autenticación."),
    "IOL_WS_401_OAUTH_200": ("El flujo de negocios no estaba listo. En los últimos 60 s el Gateway recibió "
                             "HTTP 401 en una solicitud y HTTP 200 al autenticar."),
    "IOL_WS_RENEWAL_PARTIAL": ("Tras la renovación de sesión, el flujo tiene suscripciones parciales. "
                               "La muestra quedó sin pares útiles."),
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
_ASSET_HOLDS = {reason: reason + "_HOLD" for reason in _ASSET_MISSES}
_CAUSES.update({_ASSET_HOLDS[reason]: _CAUSES[reason] for reason in _ASSET_MISSES})


def single_sample_gap(evidence, previous, last_success, checked):
    """Only the first qualifying miss immediately after a live success is advisory."""
    if (previous != "VERDE" or not last_success
            or (evidence not in _ASSET_MISSES and evidence != "IOL_WS_RENEWAL_PARTIAL")):
        return False
    try:
        last = aware_datetime(last_success).astimezone(TZ)
        at = aware_datetime(checked).astimezone(TZ)
        from rc6_iol_intraday import FRESH_SECONDS
        return last.date() == at.date() and 0 < (at - last).total_seconds() <= FRESH_SECONDS
    except (TypeError, ValueError, OverflowError):
        return False


@dataclass
class _IOLContinuity:
    """One scanner's last commit and at most one undelivered incident opening."""
    scope: tuple
    last_commit: datetime | None = None
    market_success: str | None = None
    pending_red: tuple | None = None

    def interrupted(self, component, state, checked, evidence):
        # Never carry a successful observation through a failed transaction.
        self.last_commit = None
        code = evidence if type(evidence) is str and evidence in _CAUSES else None
        advisory = (component == IOL_MARKET and state == "ROJO" and
                    single_sample_gap(code, "VERDE", self.market_success, checked))
        if component == IOL_MARKET:
            self.market_success = None
        if not self.pending_red and not advisory and _class(state) == "BAD":
            at = aware_datetime(checked).astimezone(TZ)
            if byma_paper_spot_open(at):
                self.pending_red = (component, at, code)

    def committed(self, component, checked, success):
        self.last_commit = aware_datetime(checked)
        if self.pending_red and self.pending_red[1] <= self.last_commit:
            self.pending_red = None
        if component == IOL_MARKET:
            self.market_success = checked if success else None


def iol_continuity(store, checked):
    # A fork, release change, new store or new session must not inherit a
    # pending alert or count its predecessor's pair toward recovery.
    scope = (os.getpid(), os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
             aware_datetime(checked).astimezone(TZ).date())
    cursor = getattr(store, "_iol_alert_continuity", None)
    if cursor is None or cursor.scope != scope:
        cursor = store._iol_alert_continuity = _IOLContinuity(scope)
    return cursor


def sample_cause(outcomes, *, limited=False):
    """Classify only dispatched observations. Never interpolate a provider's error string."""
    if limited:
        return "IOL_HTTP_429"
    codes = [r.get("reason") for r in outcomes if r.get("read_started") is True]
    for reason in ("IOL_HTTP_401", "IOL_HTTP_403", "IOL_HTTP_429", "IOL_GATEWAY_UNAVAILABLE",
                   "IOL_TRADE_STREAM_NOT_READY", "SCANNER_SQLITE_ERROR"):
        if reason in codes:
            return reason
    mismatch, venue = "IOL_TRADE_QUOTE_MISMATCH", "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"
    if mismatch in codes and all(code in (mismatch, venue) for code in codes):
        return "IOL_TRADE_QUOTE_MISMATCH_AND_VENUE" if venue in codes else mismatch
    return codes[0] if len(codes) == 1 and codes[0] in _ASSET_MISSES else None


def _wire_results(status):
    usage = status.get("wire_usage") if isinstance(status, dict) else None
    results = usage.get("http_results") if isinstance(usage, dict) else None
    if not isinstance(results, dict):
        return {}
    # Counts are a rolling 60 s window for the whole owner, not a causal
    # ordering of requests. Route names and raw errors never enter a notice.
    return {key: count for key, count in results.items()
            if type(key) is str and type(count) is int and count > 0}


def _verified_wire_totals(status, results):
    usage = status["wire_usage"]
    return (status["provider"] == "IOL_REST" and isinstance(usage["http_results"], dict)
            and len(results) == len(usage["http_results"])
            and type(usage["attempts_last_minute"]) is type(status["wire_attempts"]) is int
            and sum(results.values()) == usage["attempts_last_minute"] <= status["wire_attempts"])


def auth_failure_cause(abort, before, after):
    """Only a new EXIT rejection from the same owner may annotate an unverified session."""
    if abort:
        return abort if type(abort) is str and abort in _CAUSES and abort != LOCAL_RENEWAL_DUE else None
    if after is None:
        return "IOL_GATEWAY_METRICS_UNVERIFIED"
    try:
        owner = after["session_generation"]
        if (after["authenticated"] is not False or type(owner) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", owner) or before["session_generation"] != owner
                or before["wire_attempts"] >= after["wire_attempts"]):
            return None
        prior, current = _wire_results(before), _wire_results(after)
        if (_verified_wire_totals(before, prior) and _verified_wire_totals(after, current)
                and any(current.get(route, 0) > prior.get(route, 0)
                        for route in ("exit_reader/asset/401", "exit_reader/depth/401"))):
            return "IOL_AUTH_EXIT_401"
    except (KeyError, TypeError):
        pass
    return None


def _healthy_cut(status, results, *, asset_miss):
    cover = status["trade_coverage"]
    held = status["exit_wire_plan"]["position_count"]
    desired = cover["protected_desired"]
    protected = cover["protected_subscribed"]
    cooldown = status["wire_budget"]["cooldown_seconds"]
    return (status["authenticated"] is True
            and status["wire_budget_attached"] is True and status["catalog_scope_state"] == "CURRENT"
            and status["trade_stream_state"] == "SUBSCRIBED"
            and type(cooldown) in (int, float) and cooldown == 0
            and type(held) is type(desired) is type(protected) is int and held == desired == protected >= 0
            and cover["degradation_reason"] in ("", "IOL_WS_ROTATION_CAPACITY")
            and bool(results) and _verified_wire_totals(status, results)
            and all(re.fullmatch(r"[a-z_]+/[a-z_]+/200", k)
                    # A missing independent catalogue reference stays on HOLD
                    # for that asset. No such exception applies to an EXIT book.
                    or k in ("collector/asset/404", "collector/quote/404")
                    or (asset_miss and k == "scanner/asset/404") for k in results))


def local_renewal_transition(before, after):
    """Only an intact scanner link may survive one unattempted renewal boundary."""
    from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer

    try:
        if before["local_renewal_due"] is not False or after["local_renewal_due"] is not True:
            return False
        owner = before["session_generation"]
        pid = os.getpid()
        tick = ReadOnlyUnixFeedServer.process_starttime(pid)
        prior = before["trade_coverage"]
        if (not re.fullmatch("[0-9a-f]{64}", owner) or owner != after["session_generation"]
                or type(before["owner_pid"]) is not int or type(after["owner_pid"]) is not int
                or not before["owner_pid"] == after["owner_pid"] > 0 or not tick
                or before["local_ipc"]["peer_closed"] != after["local_ipc"]["peer_closed"]
                or after["authenticated"] is not False or after["trade_stream_state"] != "WAITING_FOR_BEARER"
                or prior["pool_state"] not in ("SUBSCRIBED", "DEGRADED")
                or not all(type(prior[k]) is int and prior[k] >= 0 for k in (
                    "continuous_subscribed", "rotating_subscribed"))
                or not (prior["continuous_subscribed"] or prior["rotating_subscribed"])
                or not _healthy_cut(before, _wire_results(before), asset_miss=False)):
            return False
        for status in (before, after):
            usage = _wire_results(status)
            budget = status["wire_budget"]
            registration = status["registered_clients"]["scanner"]
            if (status["state"] != "OPEN" or status["trade_stream_configured"] is not True
                    or type(registration["pid"]) is not int or registration != {"pid": pid, "proc_starttime": tick}
                    or not isinstance(status["local_ipc"]["peer_closed"], dict)
                    or status["wire_budget_attached"] is not True or status["catalog_scope_state"] != "CURRENT"
                    or type(status["rate_limited_attempts"]) is not int or status["rate_limited_attempts"] < 0
                    or type(budget["cooldown_seconds"]) not in (int, float) or budget["cooldown_seconds"] != 0
                    or type(budget["available_non_exit"]) is not int or budget["available_non_exit"] <= 0
                    or type(budget["reserved_auth"]) is not int or budget["reserved_auth"] != 1
                    or type(budget["used_last_minute"]) is not int or budget["used_last_minute"] != sum(usage.values())
                    or not usage or not _verified_wire_totals(status, usage)
                    or not all(k in ("collector/asset/404", "collector/quote/404") or re.fullmatch(
                        r"(scanner/(asset|quote|depth)|exit_reader/(asset|depth)|health/asset|"
                        r"collector/(asset|quote|depth|bars|terms|quotes|options))/200", k) for k in usage)):
                return False
        # A changed WS generation means a new bearer was already seen. A
        # longer gap cannot be explained by the rolling minute of wire results.
        cover = after["trade_coverage"]
        held = after["exit_wire_plan"]["position_count"]
        old, new = prior, cover
        return (before["rate_limited_attempts"] == after["rate_limited_attempts"]
                and 0 < after["wire_attempts"] - before["wire_attempts"] <= after["wire_usage"]["attempts_last_minute"]
                and type(old["bearer_generation"]) is type(new["bearer_generation"]) is int
                and old["bearer_generation"] == new["bearer_generation"] > 0
                and type(old["bearer_generation_ms"]) is type(new["bearer_generation_ms"]) is int
                and 0 <= old["bearer_generation_ms"] < new["bearer_generation_ms"] < old["bearer_generation_ms"] + 60000
                and cover["pool_state"] == "WAITING_FOR_BEARER"
                and type(held) is type(cover["protected_desired"]) is int and held == cover["protected_desired"] >= 0
                and cover["degradation_reason"] in ("", "IOL_WS_ROTATION_CAPACITY")
                and all(type(cover[k]) is int and cover[k] == 0 for k in
                        ("continuous_subscribed", "rotating_subscribed", "protected_subscribed")))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def market_sample_cause(outcomes, before, after, *, counted, limited, measured_at, checked_at):
    """Describe a red sample. Never convert a missing pair into evidence of health."""
    reason = sample_cause(outcomes, limited=limited)
    asset_miss = reason in _ASSET_MISSES
    if not asset_miss and reason != "IOL_TRADE_STREAM_NOT_READY":
        return reason
    prior, current = _wire_results(before), _wire_results(after)
    grants = sum(n for k, n in current.items() if k.endswith("/oauth/200"))
    if not asset_miss and grants and any(k.endswith("/401") for k in current):
        if any(k.startswith("exit_reader/") and k.endswith("/401") for k in current):
            return "IOL_WS_EXIT_401_OAUTH_200"
        return "IOL_WS_401_OAUTH_200"
    fallback = _ASSET_HOLDS.get(reason, reason)
    try:
        if (not counted or not _healthy_cut(before, prior, asset_miss=asset_miss)
                or not _healthy_cut(after, current, asset_miss=asset_miss)
                or after["wire_attempts"] <= before["wire_attempts"]):
            return fallback
        if asset_miss:
            return reason
        # Require a real change of bearer in this cycle, not a recent start,
        # a socket reconnect or normal rotation of instruments.
        from rc6_iol_trade_stream import MAX_CONNECTIONS, MAX_TRADES, POOL_POLL_SECONDS, SUBSCRIPTION_SYNC_SECONDS
        cover = after["trade_coverage"]
        old = before["trade_coverage"]["bearer_generation"]
        new = cover["bearer_generation"]
        age = cover["bearer_generation_ms"]
        connections = cover["open_connections"]
        continuous, rotating = cover["continuous_subscribed"], cover["rotating_subscribed"]
        catalog = cover["catalog_transport_keys"]
        lag = (aware_datetime(checked_at) - aware_datetime(measured_at)).total_seconds()
        # Production opens at most one socket per second. Allow a single pass
        # through those slots, one subscription sync and one poll.
        window = MAX_CONNECTIONS * 1.0 + SUBSCRIPTION_SYNC_SECONDS + POOL_POLL_SECONDS
        if (all(type(v) is int and v >= 0 for v in (old, new, age, connections, continuous, rotating, catalog))
                and old > 0 and new == old + 1 and 0 <= lag and age / 1000 + lag <= window
                and grants == 1 and not any(k.endswith("/oauth/200") for k in prior)
                and cover["pool_state"] in ("SUBSCRIBING", "DEGRADED")
                and 0 < connections <= MAX_CONNECTIONS
                and 0 < continuous + rotating <= connections * MAX_TRADES
                and continuous + rotating < min(catalog, MAX_CONNECTIONS * MAX_TRADES)
                and all(row.get("read_started") is True and row.get("reason") == reason for row in outcomes)):
            return "IOL_WS_RENEWAL_PARTIAL"
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        pass
    return fallback


def stream_notice(evidence):
    """The health row and the alert use the same closed description."""
    if evidence in _ASSET_HOLDS.values():
        return _CAUSES[evidence]
    return _CAUSES.get(evidence) if evidence in {
        "IOL_WS_RENEWAL_PARTIAL", "IOL_WS_EXIT_401_OAUTH_200", "IOL_WS_401_OAUTH_200",
        "IOL_AUTH_EXIT_401", LOCAL_RENEWAL_DUE, "IOL_TRADE_QUOTE_MISMATCH", "IOL_TRADE_QUOTE_MISMATCH_AND_VENUE"} else None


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


def _iol_transition(c, *, component, state, checked_at, last_success_at, real_orders_sent, evidence=None,
                    continuity=None):
    """One incident for the scanner. AUTH failure often also breaks MARKETDATA.

    The scanner records AUTH, possibly invalidates it, then records MARKETDATA.
    Only that final event can confirm a cycle. Never relay raw gateway errors.
    """
    checked = aware_datetime(checked_at).astimezone(TZ)
    row = c.execute("""SELECT incident_key,auth_at,first_pair_at,checked_at
                       FROM paper_iol_health_incident WHERE id=1""").fetchone()
    incident, auth, first, latest = row or (None, None, None, None)
    latest = aware_datetime(latest) if latest else None
    if latest and checked <= latest:
        # A duplicate cannot re-establish continuity after a missing cycle.
        # False means a new observation committed without a notification.
        return None if continuity is not None else False
    if continuity is not None and continuity.last_commit != latest:
        auth = first = None

    def recent(stamp):
        if not stamp:
            return False
        at = aware_datetime(stamp).astimezone(TZ)
        return at.date() == checked.date() and timedelta(0) < checked - at <= _FRESH

    outgoing = None
    when = checked.isoformat()
    created = checked_at
    category = _class(state)
    red = (component, checked, evidence) if category == 'BAD' else None
    pending = continuity.pending_red if continuity is not None else None
    if pending and (not latest or latest < pending[1]) and pending[1] <= checked:
        red = pending
    if not byma_paper_spot_open(checked):
        auth = first = None
    elif red:
        auth = first = None
        if not incident:
            failed, observed, code = red
            digest = hashlib.sha256(observed.isoformat().encode()).hexdigest()[:16]
            incident = f'operational-health:{failed}:BAD:{digest}'
            reason = ('Sesión o conexión sin verificar.' if failed == IOL_AUTH
                      else 'El ciclo no obtuvo cotizaciones útiles.')
            reason = _CAUSES.get(code, reason)
            if red is pending:
                created = observed.isoformat()
            body = (f'POROTA · ALERTA OPERATIVA IOL REST · {observed:%H:%M:%S} ART\n{failed} · {reason}\n'
                    f'Órdenes reales enviadas {int(real_orders_sent or 0)}')
            outgoing = (incident, 'OPERATIONAL_HEALTH_RED', body, 5)
        # This transaction can also contain the first live AUTH after a gap.
        if component == IOL_AUTH and category == 'GOOD' and last_success_at == checked_at:
            auth = when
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
            return enqueue(c, key, kind, body, created, priority=priority)
        return False
    except Exception:
        c.execute('ROLLBACK TO iol_health_notice')
        raise
    finally:
        c.execute('RELEASE iol_health_notice')


def enqueue_transition(c,*,component,previous_state,state,detail,checked_at,last_success_at=None,source='',real_orders_sent=0,evidence=None,continuity=None):
    component=str(component or '').upper()
    if component in (IOL_AUTH, IOL_MARKET) and source == 'IOL REST':
        return _iol_transition(c, component=component, state=state, checked_at=checked_at,
                               last_success_at=last_success_at, real_orders_sent=real_orders_sent, evidence=evidence,
                               continuity=continuity)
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
