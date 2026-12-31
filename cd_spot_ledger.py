"""Ventas parciales PAPER: lotes económicos sin alterar la entrada original.

Una posición sigue siendo una muestra de estrategia. Los fills realizan PnL
y producen créditos por separado; sólo el último cierre etiqueta la muestra.
Lecturas históricas reconstruyen cantidades/costos al instante solicitado.
"""
from decimal import Decimal, ROUND_HALF_UP
import json
import sqlite3
from collections import defaultdict

from bs_instrument_contracts import aware_datetime, decimal_value, cash_currency
from cf_sale_settlement import validated_sale_settlement

ZERO = Decimal(0)
ADMIN_CANCEL_REASON = 'ADMIN_CANCEL_NO_MARKET_EXECUTION'
ADMIN_CANCEL_AUTHORITY = 'ISSUE624_OPERATOR_REQUEST_20261019'
# The A205 authority is deliberately distinct from the one-off SUPV incident.
# A live operator approval must still be checked by the privileged workflow.
ADMIN_CANCEL_AUTHORITY_A205 = 'ISSUE773_PAPER_ADMIN_CLOSE_OPERATOR_20261030'
ADMIN_CANCEL_AUTHORITY_A207 = 'ISSUE773_A207_PAPER_ACCOUNTING_REVERSAL_20261030'
ADMIN_CANCEL_AUTHORITIES = frozenset({ADMIN_CANCEL_AUTHORITY, ADMIN_CANCEL_AUTHORITY_A205,
                                      ADMIN_CANCEL_AUTHORITY_A207})


def init_schema(store):
    with store.connect() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS paper_spot_sales(
          fill_id INTEGER PRIMARY KEY REFERENCES paper_fills(id),
          paper_id TEXT NOT NULL REFERENCES paper_positions(paper_id),
          entry_cost TEXT NOT NULL, gross_pnl TEXT NOT NULL, net_pnl TEXT NOT NULL,
          net_proceeds TEXT NOT NULL, available_at TEXT, basis TEXT NOT NULL,
          reason TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS idx_spot_sales_position ON paper_spot_sales(paper_id);
          CREATE INDEX IF NOT EXISTS idx_spot_fills_position_side ON paper_fills(paper_id,side);
          CREATE TABLE IF NOT EXISTS paper_admin_cancellations(
            paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
            cancelled_at TEXT NOT NULL, authority TEXT NOT NULL,
            original_quantity TEXT NOT NULL, original_entry_price TEXT NOT NULL,
            original_entry_cost TEXT NOT NULL, reason TEXT NOT NULL);''')


def sales(c, paper_id):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='paper_spot_sales'").fetchone():
        return []
    return [dict(r) for r in c.execute('''SELECT s.*,f.quantity,f.price,f.costs,f.filled_at,
        f.side,f.paper_id AS fill_paper_id,f.source AS fill_source FROM paper_spot_sales s
        LEFT JOIN paper_fills f ON f.id=s.fill_id WHERE s.paper_id=?
        ORDER BY julianday(f.filled_at),s.fill_id''',(paper_id,))]


def has_fi_sidecar(c, paper_id):
    """Treat even an unliquidated FI seed as economic exposure, not a voidable buy."""
    for table in ('paper_fi_lots', 'paper_fi_economic_events',
                  'paper_fi_cash_entries'):
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                     (table,)).fetchone() and c.execute(
                f'SELECT 1 FROM {table} WHERE paper_id=? LIMIT 1',
                (paper_id,)).fetchone():
            return True
    return False


def entry_terms(p):
    """Unidades/costos históricos explícitos; no consulta un tarifario actual."""
    if cash_currency(p['currency']) != p['currency']:
        raise ValueError('Moneda de posición no canónica; no reinterpretar el ledger')
    qty = decimal_value(p['quantity'],'cantidad original',positive=True)
    fee = decimal_value(p['entry_cost'],'costo original',nonnegative=True)
    price = decimal_value(p['entry_price'],'precio original',positive=True)
    features = json.loads(p['features_json'] or '{}')
    if not isinstance(features,dict):
        raise ValueError('Contrato de posición debe ser un objeto')
    factor = decimal_value(features.get('contract_cash_multiplier','1'),'factor',positive=True)
    return qty, fee, price, factor


def allocated_entry_cost(original_qty, original_cost, sold_qty, allocated_cost, sell_qty):
    """Regla PAPER única para escritura y lectura de costos de entrada.

    Prorratea el costo histórico por cantidad original, redondea en centavos
    HALF_UP y asigna el residuo exacto al último fill. No consulta ni recalcula
    comisiones. El tope conserva costos subcentavo de entradas importadas.
    """
    original_qty = decimal_value(original_qty, 'cantidad original', positive=True)
    original_cost = decimal_value(original_cost, 'costo original', nonnegative=True)
    sold_qty = decimal_value(sold_qty, 'cantidad ya vendida', nonnegative=True)
    allocated_cost = decimal_value(allocated_cost, 'costo ya asignado', nonnegative=True)
    sell_qty = decimal_value(sell_qty, 'cantidad a vender', positive=True)
    if sold_qty >= original_qty or sell_qty > original_qty - sold_qty or allocated_cost > original_cost:
        raise ValueError('Reparto parcial excede la cantidad o costo original')
    remaining_cost = original_cost - allocated_cost
    if sell_qty == original_qty - sold_qty:
        return remaining_cost
    portion = (original_cost * sell_qty / original_qty).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    return min(remaining_cost, portion)


def single_close_proceeds(p, fills):
    """Concordancia del cierre completo con un único SELL_SIMULATED.

    Valida contra la entrada almacenada; no certifica origen de esa entrada,
    arancel histórico, ejecución PPI ni modificaciones coordinadas del ledger.
    """
    qty, entry_fee, entry_price, factor = entry_terms(p)
    if p['status']!='CLOSED' or not p['closed_at'] or len(fills)!=1:
        raise ValueError('Cierre simple sin un único fill de venta')
    end, start = aware_datetime(p['closed_at']), aware_datetime(p['opened_at'])
    fill = fills[0]
    price = decimal_value(p['exit_price'],'precio de cierre',positive=True)
    fee = decimal_value(p['exit_cost'],'costo de cierre',nonnegative=True)
    if (end < start or fill['paper_id']!=p['paper_id'] or fill['source']!=p['source']
            or fill['side']!='SELL_SIMULATED' or aware_datetime(fill['filled_at'])!=end
            or decimal_value(fill['quantity'],'cantidad del fill',positive=True)!=qty
            or decimal_value(fill['price'],'precio del fill',positive=True)!=price
            or decimal_value(fill['costs'],'costo del fill',nonnegative=True)!=fee):
        raise ValueError('Cierre simple incompatible con su fill')
    gross = (price-entry_price)*qty*factor
    if (decimal_value(p['gross_pnl'],'PnL bruto')!=gross
            or decimal_value(p['net_pnl'],'PnL neto')!=gross-entry_fee-fee):
        raise ValueError('Importes del cierre simple no concilian')
    return price*qty*factor-fee


def _single_buy_candidates(c, paper_id):
    # Both administrative paths require exactly one original fill. Do not
    # hydrate an unbounded invalid history just to reject its cardinality.
    return c.execute('SELECT * FROM paper_fills WHERE paper_id=? LIMIT 2',
                     (paper_id,)).fetchall()


def _admin_cancel_partition(c, p, at):
    """An administrative PAPER void has no sale, settlement or trade label."""
    if has_fi_sidecar(c, p['paper_id']):
        # No generic FI bypass: only the dedicated untouched-native-ON
        # receipt reconciles the retained seed, original BUY and zero economics.
        if p['asset_class'] != 'OBLIGACIONES' or not c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_fi_admin_cancellations'").fetchone():
            raise ValueError('Anulación PAPER con exposición FI persistente')
        from rc6_fixed_income_admin_cancel import validate_cancellation
        checked = validate_cancellation(c, p['paper_id'])
        if at is None or at >= aware_datetime(checked['cancelled_at']) or at < aware_datetime(p['opened_at']):
            return None, []
        return dict(p, status='OPEN', closed_at=None, close_reason=None), []
    receipt = c.execute('SELECT * FROM paper_admin_cancellations WHERE paper_id=?',
                        (p['paper_id'],)).fetchone()
    if (not receipt or receipt['reason'] != ADMIN_CANCEL_REASON
            or receipt['authority'] not in ADMIN_CANCEL_AUTHORITIES):
        raise ValueError('Anulación PAPER sin autoridad/recibo')
    start, end = aware_datetime(p['opened_at']), aware_datetime(p['closed_at'])
    if (end < start or aware_datetime(receipt['cancelled_at']) != end
            or p['close_reason'] != ADMIN_CANCEL_REASON
            or any(p[field] is not None for field in
                   ('exit_price', 'exit_cost', 'gross_pnl', 'net_pnl'))):
        raise ValueError('Anulación PAPER incompatible con la posición')
    qty, cost, price, _ = entry_terms(p)
    if (decimal_value(receipt['original_quantity'], 'cantidad anulada', positive=True) != qty
            or decimal_value(receipt['original_entry_price'], 'precio original', positive=True) != price
            or decimal_value(receipt['original_entry_cost'], 'costo original', nonnegative=True) != cost):
        raise ValueError('Anulación PAPER alteró los términos originales')
    # Exactly one buy is valid; a second row is an overflow witness.
    fills = _single_buy_candidates(c, p['paper_id'])
    if (len(fills) != 1 or fills[0]['side'] != 'BUY_SIMULATED'
            or fills[0]['source'] != p['source']
            or decimal_value(fills[0]['quantity'], 'cantidad comprada', positive=True) != qty
            or decimal_value(fills[0]['price'], 'precio comprado', positive=True) != price
            or decimal_value(fills[0]['costs'], 'costo comprado', nonnegative=True) != cost
            or aware_datetime(fills[0]['filled_at']) != start
            or sales(c, p['paper_id'])
            or c.execute('SELECT 1 FROM paper_sale_receivables WHERE paper_id=?',
                         (p['paper_id'],)).fetchone()):
        raise ValueError('Anulación PAPER con venta o compra no conciliada')
    label = c.execute('SELECT label_timestamp FROM paper_learning_samples WHERE paper_id=?',
                      (p['paper_id'],)).fetchone()
    if label and label[0] is not None:
        raise ValueError('Anulación PAPER no puede borrar etiqueta de aprendizaje')
    intent = c.execute('SELECT state,cause FROM paper_exit_intents WHERE paper_id=?',
                       (p['paper_id'],)).fetchone()
    if not intent or intent['state'] != 'CANCELLED_ADMIN' or intent['cause'] != 'EOD_PAPER':
        raise ValueError('Anulación PAPER sin intención EOD conciliada')
    events = c.execute('''SELECT detail FROM paper_events
      WHERE paper_id=? AND event_type='PAPER_ADMIN_CANCELLED_NO_MARKET' LIMIT 2''',
      (p['paper_id'],)).fetchall()
    if len(events) != 1 or receipt['authority'] not in events[0]['detail']:
        raise ValueError('Anulación PAPER sin evento auditable')
    if at is None or at >= end:
        return None, []
    if at < start:
        return None, []
    return dict(p, status='OPEN', closed_at=None, close_reason=None), []


def plan_open_paper_admin_cancel(c, paper_id, at):
    """Read-only eligibility proof for a complete, never sold PAPER spot lot.

    A successful plan is NOT authorization to mutate the host.  The caller
    must separately prove an exclusively stopped observer, operator approval,
    and a matching preflight snapshot before invoking the writer.
    """
    at = aware_datetime(at)
    row = c.execute('SELECT * FROM paper_positions WHERE paper_id=?', (paper_id,)).fetchone()
    if not row or row['status'] != 'OPEN':
        raise ValueError('Posición PAPER no está abierta')
    p = dict(row)
    remaining, realized = partition(c, p)
    if not remaining or realized or remaining['quantity'] != p['quantity']:
        raise ValueError('Anulación PAPER rechaza ventas parciales')
    if at < aware_datetime(p['opened_at']):
        raise ValueError('Reloj de anulación anterior a apertura')
    intent = c.execute('SELECT cause,state FROM paper_exit_intents WHERE paper_id=?',
                       (paper_id,)).fetchone()
    if (not intent or intent['cause'] != 'EOD_PAPER'
            or intent['state'] != 'EXIT_PENDING_MARKET_CLOSED'):
        raise ValueError('Anulación PAPER exige intención EOD pendiente')
    if (c.execute("SELECT 1 FROM paper_fills WHERE paper_id=? AND side!='BUY_SIMULATED'",
                  (paper_id,)).fetchone() or sales(c, paper_id)
            or c.execute('SELECT 1 FROM paper_sale_receivables WHERE paper_id=?',
                         (paper_id,)).fetchone()):
        raise ValueError('Anulación PAPER rechaza venta/recibo existente')
    buy = _single_buy_candidates(c, paper_id)
    if (len(buy) != 1 or buy[0]['side'] != 'BUY_SIMULATED'
            or buy[0]['source'] != p['source']
            or aware_datetime(buy[0]['filled_at']) != aware_datetime(p['opened_at'])
            or Decimal(buy[0]['quantity']) != Decimal(p['quantity'])
            or Decimal(buy[0]['price']) != Decimal(p['entry_price'])
            or Decimal(buy[0]['costs']) != Decimal(p['entry_cost'])):
        raise ValueError('Anulación PAPER exige compra original íntegra')
    # A nominally intact spot lot may already own fixed-income cashflows or
    # an immutable FI economic seed. Voiding only its BUY would orphan that
    # sidecar and could leave fictional coupon cash (even with no payout yet).
    # A207 does not implement FI economics reversal; preserve it fail-closed.
    if has_fi_sidecar(c, paper_id):
        raise ValueError('Anulación PAPER requiere conciliación FI separada')
    sample = c.execute('SELECT label_timestamp FROM paper_learning_samples WHERE paper_id=?',
                       (paper_id,)).fetchone()
    if sample and sample[0] is not None:
        raise ValueError('Anulación PAPER no borra muestra etiquetada')
    if c.execute('SELECT 1 FROM paper_admin_cancellations WHERE paper_id=?',
                 (paper_id,)).fetchone():
        raise ValueError('Anulación PAPER ya registrada')
    return p


def cancel_open_paper_position(c, paper_id, at, authority):
    """Void one reconciled PAPER entry atomically, never synthesize a sale.

    The caller owns BEGIN IMMEDIATE and must independently prove that the old
    runtime is stopped before using this against a running environment.
    """
    if not c.in_transaction or authority not in ADMIN_CANCEL_AUTHORITIES:
        raise ValueError('Anulación PAPER requiere transacción y autoridad exacta')
    at = aware_datetime(at)
    p = plan_open_paper_admin_cancel(c, paper_id, at)
    when = at.isoformat()
    c.execute('''INSERT INTO paper_admin_cancellations
      (paper_id,cancelled_at,authority,original_quantity,original_entry_price,
       original_entry_cost,reason) VALUES(?,?,?,?,?,?,?)''',
      (paper_id, when, authority, p['quantity'], p['entry_price'],
       p['entry_cost'], ADMIN_CANCEL_REASON))
    c.execute('''UPDATE paper_positions SET status='CANCELLED_ADMIN',closed_at=?,
      close_reason=?,exit_price=NULL,exit_cost=NULL,gross_pnl=NULL,net_pnl=NULL
      WHERE paper_id=? AND status='OPEN' ''', (when, ADMIN_CANCEL_REASON, paper_id))
    if c.execute('SELECT changes()').fetchone()[0] != 1:
        raise ValueError('Posición PAPER cambió durante anulación')
    c.execute('''UPDATE paper_exit_intents SET state='CANCELLED_ADMIN',
      blocked_reason='OPERATOR_ADMIN_CANCELLATION_NO_EXECUTION',supervised_at=?
      WHERE paper_id=?''', (when, paper_id))
    c.execute('INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)',
              (when, 'PRODUCTION_PAPER', 'PAPER_ADMIN_CANCELLED_NO_MARKET', paper_id,
               f'{authority}; no SELL_SIMULATED, no market price, no realized PnL'))
    after = c.execute('SELECT * FROM paper_positions WHERE paper_id=?',
                      (paper_id,)).fetchone()
    if partition(c, after) != (None, []):
        raise ValueError('Anulación PAPER no conciliada')
    return {'paper_id': paper_id, 'state': 'CANCELLED_ADMIN', 'at': when,
            'authority': authority, 'real_orders_sent': 0,
            'sell_simulated_created': False}


def partition(c, p, at=None):
    """Retorna remanente y realizaciones; no cambia filas ni etiqueta parciales."""
    return _partition(c, p, at)


def _partition(c, p, at=None, *, _batch_inputs=None):
    p = dict(p)
    at = aware_datetime(at) if at is not None else None
    if p['status'] == 'CANCELLED_ADMIN':
        return _admin_cancel_partition(c, p, at)
    if p.get('close_reason') == 'FI_NATIVE_MATURITY_REVIEWED':
        # No SELL/receivable is fabricated for already booked issuer cash.
        from rc6_fixed_income_native_exit import terminal_at
        receipt = terminal_at(c, p['paper_id'])
        if receipt is None or sales(c, p['paper_id']):
            raise ValueError('FI_TERMINAL_RECEIPT_REQUIRED')
        if at is not None and at < aware_datetime(p['opened_at']):
            return None, []
        if at is not None and at < aware_datetime(receipt['closed_at']):
            return dict(p, status='OPEN', closed_at=None, exit_price=None,
                        exit_cost=None, gross_pnl=None, net_pnl=None, close_reason=None), []
        return None, [p]
    if p['asset_class'] in {'BONOS', 'LETRAS', 'OBLIGACIONES', 'ON'}:
        from rc6_fixed_income_paper_market_sale import REASON, _sales, native_partition
        if p['close_reason'] == REASON or _sales(c, p['paper_id']):
            return native_partition(c, p, at)
    start = aware_datetime(p['opened_at'])
    end = aware_datetime(p['closed_at']) if p['closed_at'] else None
    if (p['status'] not in {'OPEN','CLOSED'} or (p['status']=='CLOSED') != bool(end)
            or (end and end < start)):
        raise ValueError('Cronología de posición inválida')
    original_qty, original_cost, entry_price, factor = entry_terms(p)
    if _batch_inputs is None:
        rows = sales(c,p['paper_id'])
        # No allocations implies a single simple-close fill at most. When
        # allocations exist the exact unique fill-ID set must agree: one
        # additional row proves disagreement, without truncating valid sales.
        fills = c.execute("SELECT * FROM paper_fills WHERE paper_id=? AND side='SELL_SIMULATED' LIMIT ?",
                          (p['paper_id'], max(2, len(rows) + 1))).fetchall()
    else:
        rows, fills = _batch_inputs
    if not rows:
        if (p['status']=='OPEN' and fills) or len(fills)>1:
            raise ValueError('Ventas sin asignación de cantidad/costo')
        if end:
            single_close_proceeds(p,fills)
        if at is not None and start > at:
            return None, []
        if end and (at is None or end <= at):
            return None, [p]
        p.update(status='OPEN',closed_at=None,exit_price=None,exit_cost=None,
                 gross_pnl=None,net_pnl=None,close_reason=None)
        return p, []
    if {r['fill_id'] for r in rows} != {r['id'] for r in fills}:
        raise ValueError('Ventas sin asignación de cantidad/costo')
    sold = costs = seen_qty = seen_cost = ZERO
    realized = []
    for r in rows:
        if (r['side'] != 'SELL_SIMULATED' or r['fill_paper_id'] != p['paper_id']
                or r['fill_source'] != p['source']):
            raise ValueError('Venta parcial sin fill compatible')
        when = aware_datetime(r['filled_at'])
        qty = decimal_value(r['quantity'],'cantidad vendida',positive=True)
        cost = decimal_value(r['entry_cost'],'costo asignado',nonnegative=True)
        if cost != allocated_entry_cost(original_qty, original_cost, sold, costs, qty):
            raise ValueError('Costo de entrada parcial no concilia con su cantidad histórica')
        sold += qty
        costs += cost
        if when < start or (end and when > end) or sold > original_qty or costs > original_cost:
            raise ValueError('Venta parcial incompatible con la entrada')
        for key in ('gross_pnl','net_pnl','net_proceeds'):
            decimal_value(r[key],key)
        price = decimal_value(r['price'],'precio de venta',positive=True)
        fee = decimal_value(r['costs'],'costo de venta',nonnegative=True)
        gross = (price-entry_price)*qty*factor
        if (Decimal(r['gross_pnl'])!=gross or Decimal(r['net_pnl'])!=gross-cost-fee
                or Decimal(r['net_proceeds'])!=price*qty*factor-fee):
            raise ValueError('Importes parciales no concilian con el fill')
        if at is not None and when > at:
            continue
        seen_qty += qty
        seen_cost += cost
        realized.append(dict(p,status='CLOSED',quantity=str(qty),entry_cost=str(cost),
            closed_at=r['filled_at'],exit_price=r['price'],exit_cost=r['costs'],
            gross_pnl=r['gross_pnl'],net_pnl=r['net_pnl'],close_reason=r['reason'],
            sale_fill_id=r['fill_id']))
    if (p['status']=='CLOSED') != (sold==original_qty) or (sold==original_qty and costs!=original_cost):
        raise ValueError('Remanente parcial incompatible con estado/costos')
    if end and (end!=aware_datetime(rows[-1]['filled_at']) or any(
            decimal_value(p[target],target)!=sum((Decimal(r[source]) for r in rows),ZERO)
            for target,source in (('net_pnl','net_pnl'),('gross_pnl','gross_pnl'),('exit_cost','costs')))):
        raise ValueError('Cierre agregado no concilia con sus fills')
    if end:
        # Misma operación Decimal que el ejecutor: último fill + anteriores.
        # No inferir un precio desde el PnL, que incluye costos y factor nominal.
        average = (Decimal(rows[-1]['price']) * Decimal(rows[-1]['quantity']) + sum(
            (Decimal(r['price']) * Decimal(r['quantity']) for r in rows[:-1]), ZERO)) / original_qty
        if decimal_value(p['exit_price'], 'precio agregado de cierre', positive=True) != average:
            raise ValueError('Precio agregado de cierre no concilia con sus fills')
    if at is not None and start > at:
        return None, []
    remaining = original_qty-seen_qty
    if not remaining:
        return None, realized
    p.update(status='OPEN',quantity=str(remaining),entry_cost=str(original_cost-seen_cost),
             closed_at=None,exit_price=None,exit_cost=None,gross_pnl=None,net_pnl=None,
             close_reason=None,original_quantity=str(original_qty),sold_quantity=str(seen_qty),
             realized_net_pnl=str(sum((Decimal(r['net_pnl']) for r in realized),ZERO)))
    return p, realized


# Query batching is a transport optimization, not a financial row limit.
# Bound each group and preserve every position, every sale and every fill.
_PROJECTION_BATCH = 256
# If auxiliary histories in a batch are unusually large, discard the
# optimization and run the original per-lot readers, never a partial walk.
_PROJECTION_AUX_ROW_BUDGET = 8192


def _batch_ordinary(row):
    # All administrative and specialized native-FI proof paths retain their
    # original readers (including the case of a missing native sidecar).
    return (row['status'] != 'CANCELLED_ADMIN'
            and row['close_reason'] != 'FI_NATIVE_MATURITY_REVIEWED'
            and row['asset_class'] not in {'BONOS', 'LETRAS', 'OBLIGACIONES', 'ON'})


def _ordinary_rows_at_cut(c, identities, sale_table):
    # Join against the exact selected roots to preserve the source schema's
    # comparison semantics and distinguish a missing fill in the LEFT JOIN.
    marks = ','.join('?' for _ in identities)
    by_sales, by_fills = defaultdict(list), defaultdict(list)
    count = 0
    budget = _PROJECTION_AUX_ROW_BUDGET
    if sale_table:
        for row in c.execute(f"""SELECT s.*,f.quantity,f.price,f.costs,f.filled_at,
              f.side,f.paper_id AS fill_paper_id,f.source AS fill_source,
              p.paper_id AS _projection_root FROM paper_positions p
              JOIN paper_spot_sales s ON s.paper_id=p.paper_id
              LEFT JOIN paper_fills f ON f.id=s.fill_id
              WHERE p.paper_id IN ({marks})
              ORDER BY p.paper_id,julianday(f.filled_at),s.fill_id
              LIMIT {budget + 1}""", identities):
            count += 1
            if count > budget:
                return None
            row = dict(row)
            by_sales[row.pop('_projection_root')].append(row)
    for row in c.execute(f"""SELECT f.*,p.paper_id AS _projection_root
            FROM paper_positions p JOIN paper_fills f ON f.paper_id=p.paper_id
            WHERE p.paper_id IN ({marks}) AND f.side='SELL_SIMULATED'
            LIMIT {budget + 1}""", identities):
        count += 1
        if count > budget:
            return None
        row = dict(row)
        by_fills[row.pop('_projection_root')].append(row)
    return by_sales, by_fills


def positions_at(c, at=None):
    opened, closed = [], []
    rows = c.execute('SELECT * FROM paper_positions ORDER BY opened_at,paper_id')
    if not c.in_transaction:
        # No proof of one shared cut; keep the independent original reads.
        for row in rows:
            remaining, realized = partition(c, row, at)
            if remaining:
                opened.append(remaining)
            closed.extend(realized)
        return opened, closed
    changes = c.total_changes
    sale_table = c.execute("SELECT 1 FROM sqlite_master WHERE name='paper_spot_sales'").fetchone() is not None
    batch_size = max(1, min(_PROJECTION_BATCH, c.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)))
    while batch := rows.fetchmany(batch_size):
        identities = tuple(row['paper_id'] for row in batch if _batch_ordinary(row)
                           and row['paper_id'] is not None)
        batched = (_ordinary_rows_at_cut(c, identities, sale_table) if identities
                   else ({}, {}))
        for row in batch:
            if not c.in_transaction or c.total_changes != changes:
                raise ValueError('PAPER_POSITION_PROJECTION_CHANGED')
            if batched is not None and _batch_ordinary(row):
                key = row['paper_id']
                by_sales, by_fills = batched
                remaining, realized = _partition(c, row, at,
                    _batch_inputs=(by_sales.get(key, []), by_fills.get(key, [])))
            else:
                remaining, realized = partition(c, row, at)
            if remaining:
                opened.append(remaining)
            closed.extend(realized)
        if not c.in_transaction or c.total_changes != changes:
            raise ValueError('PAPER_POSITION_PROJECTION_CHANGED')
    return opened, closed


def pending(c, at, currency):
    at = aware_datetime(at)
    amount = ZERO
    for row in c.execute('SELECT * FROM paper_positions WHERE currency=?',(currency,)):
        partition(c,row,at)  # valida también la concordancia del ledger
        fields = set(row.keys())
        contract = {
            'family': row['asset_class'] if 'asset_class' in fields else None,
            'market': row['market'] if 'market' in fields else None,
            'currency': row['currency'] if 'currency' in fields else None,
        }
        for sale in sales(c,row['paper_id']):
            if aware_datetime(sale['filled_at']) > at:
                continue
            value = decimal_value(sale['net_proceeds'],'producido de venta')
            available = validated_sale_settlement(row['settlement'],sale['filled_at'],
                                                 sale['available_at'],sale['basis'],
                                                 **contract)
            if value > 0 and (available is None or available > at):
                amount += value
    return amount
