"""View adapters to existing facts and a coherent future SHADOW cut."""
import json
import os
import re
import stat
from pathlib import Path
import hashlib
from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_scheduler_snapshot import freshness_budget, instant, scheduled_export_published, systemd_clock

from .projection import Page, UNKNOWN, age, freshness, json_object, contract_labels, validated_metrics


def current_open_capacity(p, plan, capacity):
    """Display only an unexpired SHADOW recommendation from the live OPEN cut."""
    return not open_capacity_gap(p, plan, capacity)


def open_capacity_gap(p, plan, capacity):
    phase = byma_paper_spot_phase(p.now)
    if phase != "OPEN":
        return f"La fase spot PAPER es {phase}. La capacidad ejecutable se mide durante OPEN."
    if plan.get("phase") != "OPEN":
        return "El plan SHADOW pertenece a otro tramo de la rueda."
    if capacity.get("status") != "SHADOW_RECOMMENDATION":
        return "El motor SHADOW no publicó una recomendación OPEN para este plan."
    if (capacity.get("mode") != "SHADOW" or type(capacity.get("real_orders_sent")) is not int
            or capacity["real_orders_sent"] != 0
            or capacity.get("real_routes") != "NOT_CALLED"
            or capacity.get("production_limit_modified") is not False):
        return "La recomendación no acredita SHADOW, cero órdenes reales y límite productivo intacto."
    limit = capacity.get("safe_limit")
    if type(limit) is not int or limit <= 0:
        return "La recomendación OPEN no acredita un límite positivo."
    if any(not isinstance(capacity.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", capacity[key])
           for key in ("evidence_digest", "configuration_fingerprint")):
        return "La recomendación OPEN no aporta hash de evidencia o de configuración válido."
    grade = freshness(capacity.get("validated_as_of"), p.now, 120)
    if grade != "FRESH":
        return ("La medición OPEN venció (120 s)." if grade == "STALE" else
                "La medición OPEN carece de un reloj de validación utilizable.")
    expires = instant(capacity.get("expires_at"))
    if expires is None:
        return "La recomendación OPEN carece de un reloj de expiración válido."
    return "Venció el plazo de la recomendación OPEN." if p.now >= expires else ""


def shadow_rows(p, kind):
    live = None
    if (getattr(p, "market_provider", None) == "IOL_REST"
            and kind in {"opportunities", "discovery", "tradeability", "exclusions", "events", "capacity"}):
        from rc6_shadow_runtime.persistence import read_live_selection
        live = read_live_selection(p.shadow_root, as_of=p.now)
    live_selection = live and live["state"] == "LIVE_SELECTION"
    cut = live if live_selection else p.shadow
    source_scope = "Selección SHADOW en rueda" if live_selection else "committed SHADOW"
    if not live_selection and not p.shadow_fresh:
        return Page("CURRENT.json → committed SHADOW generation", state=UNKNOWN,
                    offset=p.offset, reason=(live or {}).get("reason") or cut.get("reason") or "SHADOW_CUT_NOT_FRESH")
    report = cut["report"]
    if not report:
        return Page("CURRENT.json → read_committed_generation (#466)", state=cut["state"], reason=cut["reason"])
    rows = []
    if kind in {"opportunities", "discovery", "tradeability", "exclusions", "events", "capacity"}:
        engines = report.get("engines", {})
        if not isinstance(engines, dict):
            return Page("committed SHADOW", reason="GENERATION_REPORT_SHAPE_UNAVAILABLE")
        for engine, plan in engines.items():
            if not isinstance(plan, dict):
                continue
            if kind == "capacity":
                discovery = json_object(plan.get("discovery", {}))
                capacity = json_object(plan.get("capacity", {}))
                gap = open_capacity_gap(p, plan, capacity)
                open_verified = not gap
                # The detail must not expose a historical limit as if it were
                # usable now merely because the committed report retains it.
                capacity_detail = (capacity if open_verified else {
                    key: capacity.get(key) for key in ("status", "reason_codes", "evidence_digest",
                                                   "validated_as_of", "expires_at") if key in capacity})
                rows.append({**discovery, "engine": engine, "source": source_scope + " · engines.capacity",
                             "state": "SHADOW_RECOMMENDATION" if open_verified else UNKNOWN, "as_of": report.get("as_of"),
                             "safe_capacity": capacity.get("safe_limit") if open_verified else None, "safe_capacity_reason": gap,
                             "baseline": report.get("capacity_policy", {}).get("baseline"),
                             "endpoint_budgets": capacity.get("slots_by_endpoint") if open_verified else None,
                             "endpoint_budgets_reason": gap,
                             "opened_priority": plan.get("opened_priority"), "capacity": capacity_detail,
                             "planned_revisit": None, "achieved_revisit": None,
                             "hot": plan.get("hot_count"), "warm": plan.get("warm_count"), "discovery": plan.get("discovery_count"),
                             "reason": ("Recomendación SHADOW medida; política de admisión independiente" if open_verified
                                        else gap)})
                continue
            for raw in plan.get("telemetry", []):
                if not isinstance(raw, dict):
                    continue
                identity = raw.get("identity")
                if not isinstance(identity, (tuple, list)) or len(identity) != 5:
                    continue
                # Planner identity order is ticker/family/market/currency/settlement.
                symbol, family, market, currency, settlement = identity
                row = {**raw, "symbol": symbol, "family": family, "market": market, "currency": currency,
                       "settlement": settlement, "identity": json.dumps(identity, separators=(",", ":")),
                       "engine": engine, "entry_authority": False,
                       "as_of": raw.get("strategy_source_at") or raw.get("last_useful_observation_at"),
                       "signal": raw.get("signal_result", "NO_EVAL"), "economics": raw.get("economics_result", "NO_EVAL"),
                       "risk": raw.get("risk_result", "NOT_CALLED"), "warmup": raw.get("warmup_progress"),
                       "tradeability": raw.get("tradeability_score"), "reason": " · ".join(raw.get("rejection_reason", [])),
                       "freshness": freshness(raw.get("strategy_source_at") or raw.get("last_useful_observation_at"), p.now),
                       "generation_id": cut["pointer"]["generation_id"], "configuration_fingerprint": cut["manifest"]["configuration_fingerprint"]}
                reasons = [str(value) for value in raw.get("rejection_reason", []) if value] if isinstance(raw.get("rejection_reason"), list) else []
                row["reason_summary"] = " · ".join(reasons[:2]) + (f" · +{len(reasons) - 2} motivos (ver detalle)" if len(reasons) > 2 else "")
                if row["freshness"] != "FRESH":
                    row["freshness"] = freshness(row["as_of"], p.now)
                if kind == "exclusions" and not raw.get("rejection_reason"):
                    continue
                if kind == "events":
                    if not raw.get("promoted_at") and not raw.get("demoted_at"):
                        continue
                    row["as_of"] = max(str(raw.get("promoted_at") or ""), str(raw.get("demoted_at") or ""))
                if p.filters.get("state") and row.get("state") != p.filters["state"]:
                    continue
                if any(p.filters.get(k) and str(row.get(k, "")).upper() != str(p.filters[k]).upper() for k in ("family", "currency", "market", "strategy", "settlement")):
                    continue
                if p.filters.get("q") and p.filters["q"].upper() not in symbol.upper():
                    continue
                rows.append(row)
        if kind == "events":
            rows.sort(key=lambda row: row.get("as_of") or "", reverse=True)
        elif kind not in {"capacity"}:
            rows.sort(key=lambda row: ({"HOT": 0, "WARM": 1, "DISCOVERY": 2}.get(row.get("state"), 3), row.get("rank") or 10**9, row.get("symbol", "")))
    elif kind in {"signals", "experiments"}:
        entry = report.get("entry_signal_lab")
        if not isinstance(entry, dict):
            return Page("CURRENT.json · entry_signal_lab", state=UNKNOWN,
                        reason="ENTRY_SIGNAL_SUMMARY_NOT_PUBLISHED")
        cohorts = entry.get("cohorts") if isinstance(entry.get("cohorts"), list) else []
        rows = [{"family": row.get("family"), "currency": row.get("currency"),
                 "strategy": row.get("strategy_id"), "registry_version": row.get("registry_sha256"),
                 "state": UNKNOWN, "sample_size": row.get("observations"), "score": None,
                 "entry_authority": False, "as_of": entry.get("as_of"),
                 "observations": row.get("observations"),
                 "reason": "Cohorte SHADOW medida; score no es probabilidad ni edge validado",
                 "cohort_total": entry.get("cohort_total"),
                 "cohorts_truncated": entry.get("cohorts_truncated")}
                for row in cohorts if isinstance(row, dict)]
        return Page("CURRENT.json · entry_signal_lab · top 10 cohortes",
                    rows[p.offset:p.offset + 10], len(rows),
                    "AVAILABLE" if rows else UNKNOWN,
                    p.offset, entry.get("as_of"),
                    "Publicadas " + str(len(rows)) + "/" + str(entry.get("cohort_total")) +
                    " cohortes; registros de evaluador=" + str(entry.get("registry_total")) +
                    "; decisiones nativas observadas=" + str(entry.get("native_decisions_observed")))
    else:
        name = {"families": "family_routing", "experiments": "entry_signal_lab", "signals": "entry_signal_lab",
                "exits": "economic_exit_lab", "event-risk": "event_risk", "strategies": "family_routing"}[kind]
        payload = report.get(name)
        if isinstance(payload, dict):
            groups = [payload[key] for key in ("rows", "families", "evaluations", "registry")
                      if isinstance(payload.get(key), list)]
            payload = next((group for group in groups if group), groups[0] if groups else None)
        if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
            return Page("CURRENT.json · committed SHADOW generation", offset=p.offset,
                        as_of=report.get("as_of"), reason="DATASET_NOT_PUBLISHED")
        rows = [{**row, "entry_authority": False, "as_of": row.get("as_of") or report.get("as_of"),
                 "source": f"committed SHADOW · {name}", "mode": "SHADOW"} for row in payload]
        if not rows:
            return Page("CURRENT.json · committed SHADOW generation", total=0, state="AVAILABLE",
                        offset=p.offset, as_of=report.get("as_of"))
    return Page("live-selection.json.gz · SHADOW en rueda" if live_selection else "CURRENT.json · committed SHADOW generation",
                rows[p.offset:p.offset + 10], len(rows),
                "AVAILABLE" if rows or kind in {"opportunities", "events"} else UNKNOWN,
                p.offset, report.get("as_of"), "SHADOW; entry_authority=false")


def contracts(p):
    instruments = p.catalog()
    if not p.filters.get("identity") or len(instruments.rows) != 1:
        instruments.reason = "SELECT_EXACT_IDENTITY_FOR_CONTRACT"
        return instruments
    row = instruments.rows[0]
    s = p.store
    required = {"family", "ticker", "market", "currency", "settlement", "snapshot_id", "evidence_hash"}
    if not required <= s.columns("contract_evidence_v2_current") or "evidence_json" not in s.columns("contract_evidence_v2_snapshots"):
        return Page("contract_evidence_v2_current", reason="CONTRACT_EVIDENCE_UNAVAILABLE")
    keys = json.loads(row["identity"])
    columns = s.select("contract_evidence_v2_current", "c")
    evidence = s.select("contract_evidence_v2_snapshots", "v")
    errors = len(s.errors)
    page_rows = s.query(f"SELECT {columns},CASE WHEN length(CAST(v.evidence_json AS BLOB))<=32768 THEN v.evidence_json END evidence_json FROM contract_evidence_v2_current c JOIN contract_evidence_v2_snapshots v ON v.snapshot_id=c.snapshot_id AND v.evidence_hash=c.evidence_hash AND v.ticker=c.ticker AND v.family=c.family AND v.market=c.market AND v.currency=c.currency AND v.settlement=c.settlement WHERE c.ticker=? AND c.family=? AND c.market=? AND c.currency=? AND c.settlement=? ORDER BY c.source_class LIMIT 10", keys)
    if len(s.errors) != errors:
        return Page("contract_evidence_v2_current", reason="CONTRACT_EVIDENCE_READ_ERROR")
    if not page_rows:
        return Page("contract_evidence_v2_current", total=0, state="AVAILABLE", reason="EXACT_CONTRACT_NOT_PUBLISHED")
    for evidence_row in page_rows:
        payload = json_object(evidence_row.pop("evidence_json", None))
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        verified = hashlib.sha256(encoded).hexdigest() == evidence_row.get("evidence_hash")
        display_payload = validated_metrics(payload, p.now) if verified else {}
        evidence_row.update(symbol=row["symbol"], contract=display_payload if verified else None,
                            metadata=contract_labels(display_payload) if verified else {}, state=payload.get("state", UNKNOWN) if verified else UNKNOWN,
                            state_reason=("El snapshot con hash válido no publicó un estado contractual." if verified
                                          else "CONTRACT_EVIDENCE_DIGEST_MISMATCH"),
                            reason="DIGEST_VERIFIED_SOURCE_EVIDENCE" if verified else "CONTRACT_EVIDENCE_DIGEST_MISMATCH",
                            as_of=evidence_row.get("observed_at"), source=evidence_row.get("source_class"),
                            freshness=freshness(evidence_row.get("observed_at"), p.now, 14 * 86400),
                            entry_authority=UNKNOWN)
    return Page("contract_evidence_v2_current → exact immutable snapshot", page_rows, len(page_rows), "AVAILABLE")


def instrument_market(p):
    instruments = p.catalog()
    if not p.filters.get("identity") or len(instruments.rows) != 1:
        return Page("market_snapshots", reason="SELECT_EXACT_IDENTITY_FOR_MARKET")
    r = instruments.rows[0]
    cols = p.store.columns("market_snapshots")
    if not {"symbol", "asset_class", "market", "currency", "settlement", "id"} <= cols:
        return Page("market_snapshots", reason="EXACT_QUOTE_IDENTITY_UNAVAILABLE")
    page = p.store.page("market_snapshots", where="symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?",
                        params=(r["symbol"], r["family"], r["market"], r["currency"], r["settlement"]), order="id DESC", limit=1)
    if page.state == "AVAILABLE" and not page.rows:
        page.reason = "EXACT_QUOTE_NOT_PUBLISHED"
    for row in page.rows:
        received_at = row.get("received_at") or row.get("observed_at")
        row.update(family=row.get("asset_class"), as_of=row.get("book_at") or row.get("observed_at"),
                   provider_clock=row.get("book_at"), receipt_clock=received_at,
                   observation_purpose=("Libro para EXIT" if row.get("opening_block_reason") == "IOL_EXIT_OBSERVATION_ONLY"
                                        else "Observación de mercado"),
                   freshness=freshness(row.get("book_at"), p.now, 120),
                   book_freshness=freshness(row.get("book_at"), p.now, 120),
                   trade_freshness=freshness(row.get("trade_at"), p.now, 120),
                   receipt_freshness=freshness(received_at, p.now, 120), entry_authority=UNKNOWN,
                   book_freshness_reason="El snapshot de esta variante no acredita la hora nativa del libro.",
                   trade_freshness_reason="No hay una hora de negocio válida de esta variante en el snapshot.",
                   receipt_freshness_reason="El snapshot de esta variante carece de hora de recepción.")
    return page


def config(p):
    # Only allowlisted non-secret settings; no process-environment dumping.
    names = ("DASHBOARD_REFRESH_SECONDS", "SERVER_TIMEZONE", "PAPER_SCALPING_MODE", "PAPER_ECONOMIC_GATE_MODE",
             "PAPER_ACTIVE_SYMBOL_LIMIT", "PAPER_DAILY_LOSS_LIMIT_PCT", "PAPER_MAX_HOLD_MINUTES")
    rows = [{"setting": name, "value": os.getenv(name, UNKNOWN), "origin": "configured environment" if name in os.environ else UNKNOWN,
             "state": "CONFIGURED" if name in os.environ else UNKNOWN,
             "state_reason": f"{name} no está configurada en el entorno del dashboard.",
             "value_reason": f"El entorno del dashboard no publica {name}.",
             "origin_reason": "No hay un valor de entorno configurado para esta variable."} for name in names]
    return Page("non-secret environment allowlist (configuration, not runtime authority)", rows, len(rows), "AVAILABLE")


def artifact(p, kind):
    files = {"scheduler": "scheduler/systemd_timers.json", "backups": "backup_status.json",
             "system": "ops/CURRENT_STATE_V2.json", "reports": "reports/postclose_review_latest.json"}
    name, root = files[kind], None
    if kind == "scheduler":
        target = Path(os.getenv("POROTA_SCHEDULER_STATE_PATH", "data/scheduler/systemd_timers.json"))
        name, root = target.name, target.parent
    payload, state = p.bounded_file(name, root=root)
    keys = {"scheduler": "timers", "backups": "stores", "system": "checks", "reports": "operations"}
    rows = payload.get(keys[kind], [])
    if isinstance(rows, dict):
        rows = [{"component": k, **v} if isinstance(v, dict) else {"component": k, "state": v} for k, v in rows.items()]
    if not isinstance(rows, list):
        rows = []
    result = []
    captured = (payload.get("recorded_at") if kind == "scheduler" else
                payload.get("captured_at") or payload.get("recorded_at") or payload.get("as_of"))
    capture_time = instant(captured)
    budget = freshness_budget(capture_time, p.now, len(rows)) if kind == "scheduler" else 3600
    snapshot_freshness = freshness(captured, p.now, budget)
    snapshot_fresh = snapshot_freshness == "FRESH"

    for row in rows:
        if not isinstance(row, dict):
            continue
        if kind == "scheduler":
            # A stale snapshot is historical, and an active timer cannot hide
            # a failed service. It proves scheduling, not work completion.
            enabled, active = row.get("enabled_state"), row.get("active_state")
            outcome = row.get("last_result")
            execution = row.get("execution_state")
            current = state == "AVAILABLE" and payload.get("state") == "OK" and snapshot_fresh
            skipped = execution == "SKIPPED_BY_CONDITION" and outcome == "exec-condition"
            if outcome not in {None, "", "success", "unknown"} and not skipped:
                row_state, reason = "SERVICE_FAILED", "Service result: " + str(outcome)[:64]
            elif enabled in {"masked", "disabled"} and active == "inactive":
                row_state, reason = "SUSPENDED", None
            elif skipped:
                row_state, reason = "Omitida por condición", "El timer disparó y la condición omitió el servicio"
            elif enabled == "enabled" and active == "active" and scheduled_export_published(row, capture_time):
                row_state, reason = "Instantánea publicada", "La captura se publicó durante la ejecución del exportador"
            elif execution == "RUNNING":
                row_state, reason = "En ejecución al capturar", None
            elif enabled == "enabled" and active == "active" and outcome == "success":
                row_state, reason = "TIMER_ACTIVE", None
            else:
                row_state, reason = UNKNOWN, "Service result: unknown" if outcome == "unknown" else None
            execution_label = {
                "RUNNING": "En ejecución al capturar",
                "COMPLETED": "Ejecución terminada",
                "NO_EXECUTION_OBSERVED": "Sin ejecución observada",
                "UNIT_UNAVAILABLE": "Unidad de servicio no disponible",
                "SKIPPED_BY_CONDITION": "Ejecución omitida por condición",
            }.get(execution if isinstance(execution, str) else None, "Sin evidencia de ejecución")
            wall_next = systemd_clock(row.get("next_elapse"))
            mono_next = instant(row.get("next_elapse_monotonic_at"))
            deadlines = [stamp for stamp in (wall_next, mono_next) if stamp is not None]
            last_trigger = systemd_clock(row.get("last_trigger"))
            if not current:
                snapshot_reason = ("Venció el snapshot del exportador systemd." if snapshot_freshness == "STALE"
                                   else "El exportador systemd no publicó un snapshot OK con reloj válido.")
                reason = f"{snapshot_reason} Último resultado: {outcome}." if outcome else snapshot_reason
            row = {**row, "state": row_state if current else UNKNOWN,
                   "enabled": enabled, "active": active,
                   "next_run": min(deadlines).isoformat() if deadlines else None,
                   "next_calendar": wall_next.isoformat() if wall_next else None,
                   "next_calendar_reason": ("El timer sólo informa un próximo disparo monotónico."
                                            if mono_next and not wall_next else ""),
                   "next_monotonic": mono_next.isoformat() if mono_next else None,
                   "next_monotonic_reason": ("El timer sólo informa un próximo disparo por calendario."
                                             if wall_next and not mono_next else ""),
                   "last_run": last_trigger.isoformat() if last_trigger else None,
                   "description": row.get("description"),
                   "execution_label": execution_label, "reason": reason}
        # No arbitrary recursive payload dump: detail columns are allowlisted.
        row_clock = captured if kind == "scheduler" else row.get("as_of") or captured
        result.append({**row, "as_of": row_clock, "source": files[kind],
                       "freshness": freshness(row_clock, p.now, budget)})
    page_state = state
    if kind == "scheduler":
        page_state = (snapshot_freshness if state == "AVAILABLE" and payload.get("state") == "OK"
                      else UNKNOWN)
    page_reason = state if state != "AVAILABLE" else ""
    if kind == "scheduler" and not page_reason and page_state != "FRESH":
        page_reason = ("Venció el snapshot del exportador systemd." if page_state == "STALE" else
                       "El exportador systemd no publicó un snapshot OK con reloj válido.")
    return Page(files[kind], result[p.offset:p.offset + 10], len(result) if state == "AVAILABLE" else None,
                page_state, p.offset, captured, page_reason)


def logs(p):
    # Read only the tail of one fixed snapshot, never invoke journalctl/systemd.
    configured = os.getenv("POROTA_SHARED_LOG_DIR") or os.getenv("LOG_DIR")
    root = Path(configured) if configured else Path("data/logs") if Path("data/logs").is_dir() else p.store.path.parent / "logs"
    target = next((root / name for name in ("observer_runtime.log", "bot_runtime.log", "dashboard_runtime.log", "trading_bot.log", "observer.log") if (root / name).is_file() and not (root / name).is_symlink()), root / "observer_runtime.log")
    try:
        with os.fdopen(os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return Page("sanitized log snapshot", reason="LOG_NOT_REGULAR")
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 64 * 1024))
            raw = stream.read(64 * 1024).decode("utf-8", "replace")
        lines = raw.splitlines()[-10:]
        rows = []
        for line in lines:
            clean = "[REDACTED] sensitive log line" if re.search(r"(?i)\b(authorization|bearer|token|api[_-]?key|secret|password|cookie|account[_-]?id|cbu|cuit)\b", line) else line
            rows.append({"line": clean[:1500], "source": "sanitized observer.log tail", "state": "HISTORICAL_LOG"})
        return Page("bounded sanitized log snapshot (10 lines / 64 KiB tail)", rows, len(rows), "AVAILABLE")
    except OSError:
        return Page("sanitized log snapshot", reason="LOG_NOT_PUBLISHED")


def family_summary(p):
    s = p.store
    if not {"instrument_type", "status", "can_simulate", "checked_at"} <= s.columns("candidate_identity_v2"):
        return Page("candidate_identity_v2", reason="CANONICAL_READINESS_NOT_PUBLISHED")
    errors = len(s.errors)
    count = s.query("SELECT COUNT(DISTINCT instrument_type) n FROM candidate_identity_v2")
    rows = s.query("""SELECT instrument_type family,COUNT(*) candidates,
        SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 1 ELSE 0 END) ready,
        MAX(checked_at) as_of FROM candidate_identity_v2 GROUP BY instrument_type
        ORDER BY instrument_type LIMIT 10 OFFSET ?""", (p.offset,))
    if len(s.errors) != errors:
        return Page("candidate_identity_v2", reason="FAMILY_SUMMARY_READ_ERROR")
    for row in rows:
        row.update(source="candidate_identity_v2", scope="Variantes de catálogo agrupadas por familia",
                   reason="Aptitud registrada en candidate_identity_v2")
    return Page("candidate_identity_v2", rows, count[0]["n"] if count else None, "AVAILABLE", p.offset)
