"""Historical, bounded learning lanes; no live authority or replay execution."""
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
import time
import re

from rc6_sector_evidence import sector_would_block

from .projection import Page, UNKNOWN, age, decimal_amount, json_object

PROFILE_REASONS = {
    "SIN_PUBLICACION": "No se encontró el archivo de comparaciones ni una publicación de perfiles.",
    "PUBLISHED_EMPTY_SAMPLE": "La lectura del productor acreditó cero decisiones en la muestra.",
    "PUBLISHED_SAMPLE_SCOPE_UNVERIFIED": "Existe una publicación vacía. Su recibo no acredita cuántas decisiones se inspeccionaron.",
    "PUBLICATION_SAMPLE_TRUNCATED": "El límite de tamaño de la publicación dejó fuera comparaciones. Falta su detalle.",
    "NO_COMPARABLE_PROFILES_IN_SAMPLE": "El productor inspeccionó decisiones, pero no publicó pares comparables en este corte.",
    "PAPER_PRIVATE_SOURCE_UNAVAILABLE": "El productor no pudo leer la fuente privada de decisiones PAPER.",
    "PUBLICATION_CLOCK_UNVERIFIED": "El reloj de la publicación falta, carece de zona o es posterior al corte.",
    "PUBLICATION_SHAPE": "El archivo de comparaciones no contiene una lista válida.",
    "PUBLICATION_REJECTED": "El archivo no superó la validación de lectura, tamaño o formato.",
}


def _profile_page(p):
    from rc6_counterfactual_learning import read_bounded
    if not hasattr(p, "_counterfactual_page"):
        from rc6_counterfactual_close import VARIANTS
        revision = p.filters.get("revision")
        p._counterfactual_page = read_bounded(
            as_of=p.now, offset=p.offset,
            db_path=p.store.path, session=p.filters.get("rueda") or None,
            rules=p.filters.get("rules") or None, revision=p.integer(revision, 0) if revision else None,
            filters={key: p.filters.get(key) for key in VARIANTS})
    return p._counterfactual_page


def current_profiles(p):
    """Page the indexed source, validating only the current ten envelopes. Never run a model."""
    from cg_paper_workspace import identity_from_connection
    from rc6_counterfactual_close import ART, MAX_INPUT_BYTES, inspect_live_decision
    source = "Recibos nativos de hoy · decision_evidence_snapshots"
    store = p.store
    try:
        if store.connection is None:
            raise ValueError
        identity_from_connection(store.connection)
    except ValueError:
        return Page(source, reason="La fuente PAPER no pudo verificarse.")
    state = store.one("observer_state")
    if state.get("mode") != "PRODUCTION_PAPER" or state.get("real_orders_sent") != 0:
        return Page(source, reason="El observador no acredita PAPER con cero órdenes reales.")
    if not store.query("SELECT 1 FROM sqlite_master WHERE type='index' AND tbl_name='decision_evidence_snapshots' "
                       "AND name='idx_decision_evidence_captured'"):
        return Page(source, reason="La fuente aún no publicó el índice de capturas.")
    today = p.now.astimezone(ART).date()
    # The producers use ART or UTC. Read the indexed day and verify each instant
    # in ART before disclosing it. The denominator always counts source envelopes.
    tomorrow = (today + timedelta(days=1)).isoformat()
    bounds = (today.isoformat(), tomorrow + "T03:00:00", today.isoformat() + "T03:00:00", tomorrow)
    index = (" FROM decision_evidence_snapshots INDEXED BY idx_decision_evidence_captured"
             " WHERE captured_at >= ? AND captured_at < ?"
             " AND ((substr(captured_at,-6) IN ('+00:00','-00:00') OR substr(captured_at,-1)='Z')"
             " AND captured_at >= ? OR substr(captured_at,-6)='-03:00' AND captured_at < ?)")
    count = store.query("SELECT COUNT(*) AS n" + index, bounds)
    errors = len(store.errors)
    raw = store.query("SELECT decision_key,captured_at,payload_sha256,"
                      "CASE WHEN length(CAST(payload_json AS BLOB))<=? THEN payload_json END AS payload_json"
                      + index + " ORDER BY captured_at DESC,decision_key DESC LIMIT 10 OFFSET ?",
                      (MAX_INPUT_BYTES, *bounds, p.offset))
    if not count or len(store.errors) != errors:
        return Page(source, reason="No se pudo leer la página de recibos nativos.")
    rows, excluded = [], Counter()
    for item in raw:
        try:
            row, error = inspect_live_decision(item, p.now)
            if row and _clock(row["as_of"]).astimezone(ART).date() == today:
                rows.append(row)
            else:
                excluded[error or "DECISION_NATIVE_SESSION_MISMATCH"] += 1
        except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
            excluded["NATIVE_PROFILE_INPUT_INVALID"] += 1
    comparable = sum(all(row.get(k + "_state") == "VERIFIED" for k in
                         ("aggressive", "balanced", "conservative")) for row in rows)
    reason = (f"Esta página incluye {len(raw)} capturas y {len(rows)} recibos nativos. "
              f"Hay {comparable} decisiones con los tres perfiles evaluados y {len(rows) - comparable} "
              "con evidencia insuficiente.")
    if excluded:
        reason += " Capturas excluidas por causa · " + " · ".join(f"{k} ({v})" for k, v in sorted(excluded.items()))
    if "DEFERRED_UNTIL_POSTCLOSE" in excluded:
        reason += " Las capturas PAPER con evaluación diferida se procesan después del cierre; no son comparaciones faltantes por error."
    if not rows:
        reason = "Sin comparaciones nativas verificadas en esta página de la rueda actual. " + reason
    page = Page(source, rows, count[0]["n"], "AVAILABLE" if rows else UNKNOWN, p.offset,
                p.now.isoformat(), reason)
    page.source_page_size = len(raw)
    return page


def profile_decisions(p):
    """Three published profiles per factual decision; no replay on GET."""
    from cg_paper_workspace import artifact_root
    from rc6_counterfactual_close import VARIANTS, ART
    from rc6_shadow_profiles import comparison_outcome

    cut = _profile_page(p)
    if cut.get("close_store"):
        page = Page(cut["source"], cut["decision_rows"], cut["decision_total"], cut["state"], p.offset,
                    cut.get("as_of"), cut["reason"])
        page.learning_session = cut.get("session")
        page.learning_rules = cut.get("rules")
        page.learning_revision = cut.get("revision")
        return page
    source = "decision_evidence_counterfactual_latest.json · committed SHADOW profiles"
    payload, state = p.bounded_file("reports/decision_evidence_counterfactual_latest.json",
                                    root=artifact_root(p.store.path))
    if state != "AVAILABLE":
        return Page(source, reason="PROFILE_PUBLICATION_" + state)
    generated = _clock(payload.get("generated_at"))
    if (payload.get("compact_projection") is not True or
            payload.get("read_only") is not True or
            payload.get("real_orders_authorized") is not False or
            not generated or generated > p.now or
            not isinstance(payload.get("decisions"), list)):
        return Page(source, reason="PROFILE_PUBLICATION_UNVERIFIED")
    labels = {"SHADOW_BALANCED_V1": "balanced",
              "SHADOW_AGGRESSIVE_V1": "aggressive",
              "SHADOW_CONSERVATIVE_V1": "conservative"}
    sample = [raw for raw in payload["decisions"][:100] if isinstance(raw, dict)
              and isinstance(raw.get("decision_key"), str) and raw["decision_key"].strip()]
    keys = Counter(raw["decision_key"] for raw in sample)
    rows = []
    for raw in sample:
        if raw.get("state") != "VERIFIED" or keys[raw["decision_key"]] != 1:
            continue
        native = raw.get("native_profile") or {}
        if not isinstance(native, dict):
            continue
        captured = _clock(raw.get("evidence_at"))
        stamped = _clock(native.get("decision_at")) if native else captured
        if (not captured or not stamped or not captured <= stamped <= generated or
                captured.astimezone(ART).date() != stamped.astimezone(ART).date() or
                (p.filters.get("rueda") and stamped.astimezone(ART).date().isoformat() != p.filters["rueda"])):
            continue
        profiles = raw.get("profiles")
        if not isinstance(profiles, list):
            profiles = []
        row = {"decision_key": raw["decision_key"], "symbol": raw.get("symbol"), "family": raw.get("asset_class"),
               **{key: raw.get(key) for key in ("market", "currency", "settlement")},
               "factual_decision": raw.get("factual_decision"),
               "as_of": stamped.isoformat(), "evidence_at": raw["evidence_at"], "entry_authority": False,
               "native_profile": native, "source_hash": raw.get("source_hash"),
               "factual_state": "VERIFIED", "conservative": None,
               "conservative_state": "INSUFFICIENT_EVIDENCE",
               "conservative_reason": "LEGACY_FACTUAL_REFERENCE_NOT_EVALUATED"}
        followup = raw.get("paper_followup")
        if isinstance(followup, dict) and (known := _clock(followup.get("as_of"))) and stamped <= known <= generated:
            row["paper_followup"] = followup
        if any(p.filters.get(key) and row.get(key) != p.filters[key] for key in VARIANTS):
            continue
        for profile in profiles[:3]:
            if not isinstance(profile, dict) or profile.get("name") not in labels:
                continue
            key = labels[profile["name"]]
            verified = profile.get("state") == "VERIFIED"
            row[key] = profile.get("action") if verified else None
            row[key + "_state"] = "VERIFIED" if verified else "INSUFFICIENT_EVIDENCE"
            row[key + "_reason"] = profile.get("reason")
            row[key + "_policy"] = profile["name"]
            row[key + "_outcome"] = comparison_outcome(row["factual_decision"], profile, native)
        for key in labels.values():
            row.setdefault(key + "_state", "NO_VERIFICADO")
        rows.append(row)
    empty_measured = (payload.get("projection_status") == "VERIFIED_PRIVATE_SOURCE"
                      and type(payload.get("inspected_decisions")) is int and payload["inspected_decisions"] == 0)
    negative = ("PUBLISHED_EMPTY_SAMPLE" if empty_measured else "PAPER_PRIVATE_SOURCE_UNAVAILABLE"
                if payload.get("projection_reason") == "PAPER_PRIVATE_SOURCE_UNAVAILABLE"
                else "PUBLISHED_SAMPLE_SCOPE_UNVERIFIED")
    rows.sort(key=lambda row: row["decision_key"])
    rows.sort(key=lambda row: _clock(row["as_of"]), reverse=True)
    return Page(source, rows[p.offset:p.offset + 10], len(rows) if rows or empty_measured else None,
                "HISTORICAL_OBSERVABLE" if rows or empty_measured else UNKNOWN, p.offset,
                payload["generated_at"],
                "Muestra de hasta 100 decisiones publicadas" if rows else PROFILE_REASONS[negative])


def profiles(p):
    result = _profile_page(p)
    explanation = PROFILE_REASONS.get(result['reason'], result['reason'])
    code = result.get("source_error_code")
    if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", code):
        explanation += " Código del productor " + code + "."
    if result.get("sample_truncated"):
        explanation += " Los conteos corresponden al subconjunto publicado y leído."
    page=Page(result['source'],result['rows'],result['total'],result['state'],p.offset,
              result.get('as_of'),explanation+' · '+result['scope'])
    page.learning_session = result.get("session")
    return page,result['counts']


def _clock(value):
    try:
        at=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return at if at.tzinfo else None
    except (TypeError,ValueError): return None


def _would_block(detail,key):
    if key == 'SECTOR_CONCENTRATION':
        return sector_would_block(detail)
    if key=='ECONOMIC_GATE':
        value=json_object(detail.get('economics')).get('passed')
        return not value if type(value) is bool else None
    evaluation=json_object(detail.get('policy_evaluation') or detail.get('rc4_policy_evaluation'))
    gate=json_object(json_object(evaluation.get('gates')).get({
        'EXPECTANCY':'expectancy','MARKET_REGIME':'regime'}[key]))
    value=gate.get('would_block')
    return value if type(value) is bool else None


def gates(p):
    s=p.store
    required={'id','evaluated_at','symbol','paper_id','detail_json'}
    if not required<=s.columns('trade_gate_evaluations'):
        return Page('trade_gate_evaluations',reason='GATE_LEDGER_NOT_PUBLISHED')
    before=len(s.errors);deadline=time.monotonic()+.25
    try:
        if s.connection is not None:
            s.connection.set_progress_handler(lambda:int(time.monotonic()>deadline),200)
        rows=s.query('SELECT '+s.select('trade_gate_evaluations')+''' FROM trade_gate_evaluations
            WHERE id>COALESCE((SELECT MAX(id) FROM trade_gate_evaluations),0)-1000
            ORDER BY id DESC LIMIT 100''')
        ids=tuple({row['paper_id'] for row in rows if row.get('paper_id')})
        positions=s.by_keys('paper_positions','paper_id',ids) if ids else []
    finally:
        if s.connection is not None: s.connection.set_progress_handler(None,0)
    if len(s.errors)!=before or time.monotonic()>deadline:
        return Page('trade_gate_evaluations',reason='GATE_SAMPLE_READ_BUDGET_OR_SCHEMA')
    by_id={row['paper_id']:row for row in positions}
    groups={};seen=set()
    for row in rows:
        evaluated=_clock(row.get('evaluated_at'))
        if not evaluated or evaluated>p.now: continue
        position=by_id.get(row.get('paper_id')) or {}
        if position and position.get('symbol')!=row.get('symbol'): continue
        opened,closed=_clock(position.get('opened_at')),_clock(position.get('closed_at'))
        if position and (not opened or evaluated>opened or opened>p.now): continue
        currency=position.get('currency') or UNKNOWN
        net=decimal_amount(position.get('net_pnl')) if position.get('status')=='CLOSED' and closed and opened<=closed<=p.now else None
        if currency not in {'ARS','USD','USD_MEP','USD_CCL'}: net=None
        detail=json_object(row.get('detail_json'))
        for policy in ('ECONOMIC_GATE','EXPECTANCY','MARKET_REGIME','SECTOR_CONCENTRATION'):
            block=_would_block(detail,policy)
            key=(policy,row.get('paper_id') or 'gate:'+str(row['id']))
            if block is None or key in seen: continue
            seen.add(key)
            ident=(policy,currency,position.get('asset_class'),position.get('market'),position.get('settlement'))
            group=groups.setdefault(ident,{'policy':policy,'currency':currency,'family':ident[2],
                'market':ident[3],'settlement':ident[4],'evaluated':0,'would_block':0,'would_allow':0,
                'outcome_closed':0,'outcome_pending':0,'unlinked':0,'open_cases':0,'unmeasured':0,'losses_avoided':0,'gains_removed':0,
                '_actual':Decimal(0),'_model':Decimal(0),'as_of':row.get('evaluated_at'),
                'entry_authority':False,'automatic_promotion':False,'economic_edge_validated':False})
            group['evaluated']+=1;group['would_block' if block else 'would_allow']+=1
            if net is None:
                group['outcome_pending']+=1
                group['unlinked' if not row.get("paper_id") else
                      'open_cases' if position.get('status') == 'OPEN' else 'unmeasured']+=1
            else:
                group['outcome_closed']+=1;group['_actual']+=net
                if not block: group['_model']+=net
                group['losses_avoided']+=int(block and net<0)
                group['gains_removed']+=int(block and net>0)
    result=[]
    for group in groups.values():
        actual, modeled = group.pop('_actual'), group.pop('_model')
        group['actual_paper_pnl']=str(actual) if group['outcome_closed'] else None
        group['counterfactual_if_bound']=str(modeled) if group['outcome_closed'] else None
        if not group['outcome_closed']:
            reason = f"Sin cierres comparables entre las {group['evaluated']} evaluaciones de este grupo."
            group['actual_paper_pnl_reason'] = group['counterfactual_if_bound_reason'] = reason
        group.update(source="trade_gate_evaluations × paper_positions", scope="Últimas 100 evaluaciones, por regla y posición",
                     reason=(f"{group['unlinked']} sin ID PAPER, {group['open_cases']} abiertas, "
                             f"{group['unmeasured']} sin resultado conciliable. Una evaluación sin ID no implica una orden."))
        if group["currency"] == UNKNOWN:
            for field in ("currency", "family", "market", "settlement"):
                group[field + "_reason"] = "Sin identidad contractual de posición conciliada en esta muestra."
        group['state']='HISTORICAL_OBSERVABLE'
        result.append(group)
    result.sort(key=lambda row:(row['policy'],row['currency'],str(row['family'])))
    return Page('Latest100 gate records /1000id window → exact paper_id ledger',result[p.offset:p.offset+10],
        len(result) if result else None,'HISTORICAL_OBSERVABLE' if result else UNKNOWN,p.offset,
        rows[0].get('evaluated_at') if rows else None,
        'Muestra de hasta 100 evaluaciones. Una por regla y posición. Sólo cierres conciliados, sin alterar la cartera.')


def exits(p):
    sample = getattr(p, "live_learning", {})
    live = sample.get("state") == "LIVE_LEARNING"
    cut = sample if live else p.shadow_history
    report=cut.get('report') or {}
    if (not live and cut.get('state')!='HISTORICAL_COHERENT_SHADOW') or age(report.get('as_of'),p.now) is None:
        return Page('Committed historical economic_exit_lab',reason=cut.get('reason') or 'HISTORICAL_CUT_NOT_PUBLISHED')
    lab=report.get('economic_exit_lab') or {}
    source=lab.get('rows') if isinstance(lab,dict) else None
    if not isinstance(source,list):
        return Page('Committed historical economic_exit_lab',reason='EXIT_LAB_OBSERVATIONS_NOT_PUBLISHED')
    rows=[]
    for raw in source[:100]:
        if not isinstance(raw,dict): continue
        opened,registered=_clock(raw.get('opened_at')),_clock(raw.get('registered_at'))
        if not opened or not registered or not opened<=registered<=_clock(report.get('as_of')): continue
        if any(p.filters.get(k) and raw.get(k)!=p.filters[k] for k in ('currency','family','market','settlement')): continue
        keys=('paper_id','symbol','currency','family','market','settlement','policy','state','modeled_net',
              'opened_at','registered_at','coverage','path_observations','entry_evidence_sha256',
              'path_sha256','comparison_basis')
        row={key:raw.get(key) for key in keys}
        if (row.get('state')!='EVALUABLE' or decimal_amount(row.get('modeled_net')) is None
                or row.get('currency') not in {'ARS','USD','USD_MEP','USD_CCL'}):
            row['reason'] = ('PATH_COVERAGE_NOT_VERIFIED; sampled points do not certify a complete comparable path'
                             if row.get('coverage') != 'MEDIDO' else
                             'MONETARY_IDENTITY_NOT_VERIFIED' if row.get('currency') not in {'ARS','USD','USD_MEP','USD_CCL'} else
                             'COUNTERFACTUAL_NOT_EVALUABLE' if row.get('state') != 'EVALUABLE' else
                             'MODELED_NET_NOT_VERIFIED')
            row.update(modeled_net=None,state='INSUFFICIENT_EVIDENCE')
        row.update(source='Laboratorio SHADOW en rueda' if live else 'committed retrospective SHADOW; same factual entry',as_of=report['as_of'],
                   entry_authority=False,economic_edge_validated=False)
        rows.append(row)
    source = 'live-learning.json.gz · salidas SHADOW' if live else 'CURRENT.json → committed HISTORICAL economic_exit_lab'
    note = 'Últimas 100 observaciones por política de salida. Los importes modelados no son ejecuciones ni autorizan cambios.'
    if live and lab.get("source_read_truncated") is True:
        note += ' Lectura parcial con registros pendientes.'
    return Page(source,rows[p.offset:p.offset+10],
        len(rows) if rows else None,'HISTORICAL_OBSERVABLE' if rows else UNKNOWN,p.offset,report.get('as_of'), note)
