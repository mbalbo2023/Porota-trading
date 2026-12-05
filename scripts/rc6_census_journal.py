"""Compare the selected tablet journal to two read-only SQL projections for the same ART date."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import expect
from rc6_trader_dashboard.components import number


ART = ZoneInfo('America/Argentina/Buenos_Aires')
# Read rendered fields inside the open modal, including fields hidden in the narrow table.
FACTS = r'''nodes => Object.fromEntries(nodes.filter(el => el.checkVisibility()).map(el => {
    const val=el.querySelector('dd').cloneNode(true); val.querySelectorAll('.sr-only').forEach(n=>n.remove());
    return [el.querySelector('dt').textContent.trim(),val.textContent.replace(/\s+/g,' ').trim()];
}))'''


def expected_cohorts(runtime, day):
    scope = runtime['closed_session_audit']
    spot = runtime.get('spot_execution') or {}
    counts = scope.get('session_ledgers', {}).get('spot_exits')
    errors = set(spot.get('states', {}))
    if (counts is None or 'spot_exits' in scope.get('gaps', {}) or
            spot.get('source') != 'PRODUCTION_PAPER' or spot.get('session') != scope.get('session') or
            spot.get('session') != day or 'positions' not in spot or
            errors & {'positions', 'position_id', 'identity', 'denominator', 'fill_detail', 'reconciliation'}):
        raise ValueError('JOURNAL_SQL_DENOMINATOR_UNVERIFIED')
    counted = Counter()
    for _, family, status, source, n in counts:
        if status == 'CLOSED' and source == 'PRODUCTION_PAPER':
            counted[family] += n
    seen = set()
    included = []
    families = Counter()
    cohorts = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    for p in spot['positions']:
        included.extend(f['id'] for f in p['fills'] if f['in_session'])
        if not p.get('closed_at'):
            continue
        stamp = datetime.fromisoformat(p['closed_at'])
        if stamp.tzinfo is None:
            raise ValueError('JOURNAL_SQL_CLOCK_UNVERIFIED')
        if stamp.astimezone(ART).date().isoformat() != day:
            continue
        _, family, _, currency, _ = p['identity']
        strategy, pid = p.get('strategy_version'), p.get('paper_id')
        if (not all((family, currency, strategy, pid)) or pid in seen or
                p.get('status_at_end') != 'CLOSED' or p.get('reconciled') is not True):
            raise ValueError('JOURNAL_SQL_POSITION_UNVERIFIED')
        seen.add(pid)
        families[family] += 1
        bucket = cohorts[(currency, family, strategy)]
        try:
            net, entry, exit_fee = (Decimal(str(p.get(k))) for k in ('net_pnl','entry_cost','exit_cost'))
        except InvalidOperation:
            raise ValueError('JOURNAL_SQL_AMOUNT_UNVERIFIED') from None
        if not all(x.is_finite() for x in (net, entry, exit_fee)):
            raise ValueError('JOURNAL_SQL_AMOUNT_UNVERIFIED')
        bucket[0] += 1
        bucket[1] += net
        bucket[2] += entry + exit_fee
    fills = spot.get('fill_denominator') or {}
    if (counted != families or 'orphan' not in fills or
            not (fills['orphan'] == 0 or fills['orphan'] is None and fills.get('n') == 0) or
            fills.get('n') != fills.get('distinct_ids') or
            fills.get('n') != len(included) or len(included) != len(set(included))):
        raise ValueError('JOURNAL_SQL_DENOMINATOR_MISMATCH')
    return cohorts


def verify_journal(page, runtime, day):
    expected = expected_cohorts(runtime, day)
    report = {'source': 'PRODUCTION_PAPER', 'cohorts_sql': len(expected), 'matched_cohorts': 0,
              'positions_sql': sum(v[0] for v in expected.values()), 'matched_positions': 0,
              'counts_match': True, 'net_match': True, 'costs_match': True, 'by_currency': {}}
    seen = set()
    panel = page.locator('#main-table-panel')
    expect(panel.get_by_role('heading', name='Journal de la rueda · ART', exact=True)).to_be_visible()
    if panel.locator('.source-line [data-status=AVAILABLE]').count() != 1:
        raise ValueError('JOURNAL_TABLE_SOURCE_UNAVAILABLE')
    for offset in range(0, max(1, len(expected)), 10):
        for row in panel.locator('tr[data-row]').all():
            button = row.locator('button[data-detail-dialog]'); button.click()
            dialog = row.get_by_role('dialog'); expect(dialog).to_be_visible()
            facts = dialog.locator('dl.facts > div').evaluate_all(FACTS)
            key = tuple(facts.get(k) for k in ('Moneda', 'Familia', 'Estrategia'))
            if key not in expected or key in seen:
                raise ValueError('JOURNAL_UNEXPECTED_OR_DUPLICATE_COHORT')
            seen.add(key)
            currency = key[0]
            count, net, costs = expected[key]
            checks = (facts.get('Muestra (trades)') == number(count, 2),
                      facts.get('PnL neto') == number(net, 2) + ' ' + currency,
                      facts.get('Costos') == number(costs, 2) + ' ' + currency)
            for name, ok in zip(('counts_match', 'net_match', 'costs_match'), checks):
                report[name] &= ok
            if all(checks):
                report['matched_cohorts'] += 1
                report['matched_positions'] += count
                report['by_currency'][currency] = report['by_currency'].get(currency, 0) + count
            dialog.get_by_role('button', name='Cerrar detalle', exact=True).click()
            expect(button).to_be_focused()
        more = panel.get_by_role('link', name='Mostrar 10 más', exact=True)
        if not more.count():
            break
        target = urlsplit(more.get_attribute('href'))
        if (target.path != '/analitica/cierre-diario' or parse_qs(target.query) !=
                {'rueda': [day], 'offset': [str(offset + 10)]} or len(seen) >= len(expected)):
            raise ValueError('JOURNAL_PAGINATION_UNVERIFIED')
        with page.expect_navigation(wait_until='domcontentloaded') as nav:
            more.click()
        if not nav.value or not nav.value.ok:
            raise ValueError('JOURNAL_PAGINATION_UNVERIFIED')
    report['state'] = 'MATCHED' if seen == set(expected) and report['matched_cohorts'] == len(expected) else 'NO_VERIFICADO'
    return report
