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




def profile_decisions(p):
    """Three published profiles per factual decision; no replay on GET."""
    cut = _profile_page(p)
    if not cut.get("close_store"):
        return Page("Contrafactuales de cierre PAPER", reason="No hay cierre contrafactual verificado para la consulta.")
    page = Page(cut["source"], cut["decision_rows"], cut["decision_total"], cut["state"], p.offset,
                cut.get("as_of"), cut["reason"])
    page.learning_session = cut.get("session")
    page.learning_rules = cut.get("rules")
    page.learning_revision = cut.get("revision")
    return page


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
    """Project recorded native gate votes and factual ledger values only.

    Hypothetical monetary effects require an immutable postclose publication.
    A dashboard request must not create a new "if binding" scenario by pairing
    live votes with the latest balance, even though the inputs are read-only.
    """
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
                'outcome_closed':0,'outcome_pending':0,'unlinked':0,'open_cases':0,'unmeasured':0,
                '_actual':Decimal(0),'as_of':row.get('evaluated_at'),
                'entry_authority':False,'automatic_promotion':False,'economic_edge_validated':False})
            group['evaluated']+=1;group['would_block' if block else 'would_allow']+=1
            if net is None:
                group['outcome_pending']+=1
                group['unlinked' if not row.get("paper_id") else
                      'open_cases' if position.get('status') == 'OPEN' else 'unmeasured']+=1
            else:
                group['outcome_closed']+=1;group['_actual']+=net
    result=[]
    for group in groups.values():
        actual = group.pop('_actual')
        group['actual_paper_pnl']=str(actual) if group['outcome_closed'] else None
        # An absent postclose gate cut is unknown, not a zero hypothetical return.
        group['counterfactual_if_bound'] = None
        group['losses_avoided'] = group['gains_removed'] = None
        group['counterfactual_if_bound_reason'] = 'SIN_PUBLICACION_CONTRAFACTICA_GATE_DE_CIERRE'
        if not group['outcome_closed']:
            reason = f"Sin cierres comparables entre las {group['evaluated']} evaluaciones de este grupo."
            group['actual_paper_pnl_reason'] = reason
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
    """Do not substitute a retired experimental source for verified postclose evidence."""
    return Page("Contrafactuales de salida", reason="No hay publicación autónoma de alternativas de salida verificada.")
