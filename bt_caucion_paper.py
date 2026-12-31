"""Cauciones colocadoras y disponibilidad de caja del simulador v17.

Sin acceso al broker. El capital se inmoviliza y sólo vuelve al vencimiento
contractual. No hay stop, venta de la caución ni reinversión automática.
Los términos normalizados deben estar respaldados por datos del instrumento.
"""

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, cash_currency, decimal_value
from bl_candle_engine import fingerprint, stamp
import cd_spot_ledger as spot_ledger
from cf_sale_settlement import modeled_sale_settlement, validated_sale_settlement

ZERO = Decimal("0")
CENT = Decimal("0.01")
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
ADMIN_CANCEL_AUTHORITY_A207 = "ISSUE773_A207_PAPER_ACCOUNTING_REVERSAL_20261030"


def offer_payload(offer):
    values = asdict(offer)
    if values.get("paper_model_evidence") is None:
        values.pop("paper_model_evidence", None)
    for key, value in values.items():
        if isinstance(value, Decimal):
            values[key] = format(value.normalize(), 'f')
    for key in ('quoted_at','maturity_at'):
        values[key] = stamp(values[key])
    return values


def book_key(offer):
    return fingerprint({k:offer_payload(offer)[k] for k in ('instrument_id','currency','quoted_at')})


def book_payload(offer):
    return {k:v for k,v in offer_payload(offer).items() if k not in {'quoted_total_fees','fee_quote_principal'}}


def money(value):
    return decimal_value(value, "importe").quantize(CENT, rounding=ROUND_HALF_UP)


def caucion_cash_amounts(principal, gross_interest, fees, fee_payment):
    """Opening cash debit and realized net interest in the contract currency."""
    upfront = fees if fee_payment == "UPFRONT" else ZERO
    return principal + upfront, gross_interest - fees


def init_schema(store):
    with store.connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS paper_sale_receivables(
          paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
          currency TEXT NOT NULL, net_proceeds TEXT NOT NULL,
          available_at TEXT, basis TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_cauciones(
          paper_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
          request_fingerprint TEXT NOT NULL, source TEXT NOT NULL,
          instrument_id TEXT NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL,
          principal TEXT NOT NULL, annual_rate_fraction TEXT NOT NULL,
          interest_days INTEGER NOT NULL, day_count_basis INTEGER NOT NULL,
          gross_interest TEXT NOT NULL, total_fees TEXT NOT NULL,
          fee_payment TEXT NOT NULL, opened_at TEXT NOT NULL, maturity_at TEXT NOT NULL,
          settled_at TEXT, terms_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_caucion_allocations(
          request_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL,
          evaluated_at TEXT NOT NULL, decision_json TEXT NOT NULL,
          paper_id TEXT UNIQUE REFERENCES paper_cauciones(paper_id));
        CREATE TABLE IF NOT EXISTS paper_caucion_admin_cancellations(
          paper_id TEXT PRIMARY KEY REFERENCES paper_cauciones(paper_id),
          cancelled_at TEXT NOT NULL, authority TEXT NOT NULL,
          principal TEXT NOT NULL, total_fees TEXT NOT NULL,
          request_fingerprint TEXT NOT NULL, terms_sha256 TEXT NOT NULL,
          reason TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS paper_caucion_admin_cancel_no_update
          BEFORE UPDATE ON paper_caucion_admin_cancellations
          BEGIN SELECT RAISE(ABORT,'PAPER_CAUCION_ADMIN_RECEIPT_IMMUTABLE'); END;
        CREATE TRIGGER IF NOT EXISTS paper_caucion_admin_cancel_no_delete
          BEFORE DELETE ON paper_caucion_admin_cancellations
          BEGIN SELECT RAISE(ABORT,'PAPER_CAUCION_ADMIN_RECEIPT_IMMUTABLE'); END;
        CREATE TABLE IF NOT EXISTS paper_equity_by_currency(
          id INTEGER PRIMARY KEY AUTOINCREMENT, measured_at TEXT NOT NULL,
          currency TEXT NOT NULL, cash TEXT NOT NULL, exposure TEXT NOT NULL,
          pending_proceeds TEXT NOT NULL, caucion_principal TEXT NOT NULL,
          caucion_accrued TEXT NOT NULL, unrealized_pnl TEXT NOT NULL,
          realized_pnl TEXT NOT NULL, equity TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_paper_equity_currency_latest
          ON paper_equity_by_currency(currency,id DESC);
        CREATE TABLE IF NOT EXISTS paper_equity_reconciliation(
          currency TEXT PRIMARY KEY,
          equity_id INTEGER NOT NULL REFERENCES paper_equity_by_currency(id) ON DELETE CASCADE,
          futures_unrealized_pnl TEXT NOT NULL) WITHOUT ROWID;
        """)
        # Migración aditiva. Cada recibo se crea una sola vez, sin reescribir
        # una fecha que luego haya sido conciliada contra una fuente mejor.
        closed = c.execute("""SELECT p.* FROM paper_positions p
          LEFT JOIN paper_sale_receivables r USING(paper_id)
          WHERE p.status='CLOSED' AND r.paper_id IS NULL""").fetchall()
        from rc6_fixed_income_paper_market_sale import REASON as fi_sale_reason
        for p in closed:
            # Native FI sales have a receipt per fill. Maturities are issuer
            # cash, not spot sales. Mirror the split in pending_proceeds.
            if "close_reason" in p.keys() and p["close_reason"] in ("FI_NATIVE_MATURITY_REVIEWED", fi_sale_reason):
                continue
            if spot_ledger.sales(c,p['paper_id']):
                continue
            try:
                proceeds = spot_ledger.single_close_proceeds(p,c.execute(
                    "SELECT * FROM paper_fills WHERE paper_id=? AND side='SELL_SIMULATED'",(p['paper_id'],)).fetchall())
            except (ValueError,TypeError,ArithmeticError):
                # Sin evidencia conciliada no crear un recibo. La caja sigue
                # bloqueada, sin impedir supervisar otras posiciones válidas.
                continue
            record_sale(c, p["paper_id"], p["settlement"], p["closed_at"],
                        proceeds,
                        currency=p["currency"])


def record_sale(c, paper_id, settlement, traded_at, net_proceeds, currency="ARS"):
    try:
        available = modeled_sale_settlement(settlement, traded_at)
    except (ValueError, TypeError):
        available = None
    c.execute("INSERT OR IGNORE INTO paper_sale_receivables VALUES(?,?,?,?,?)",
              (paper_id, cash_currency(currency), str(net_proceeds), available,
               "PAPER_CONSERVATIVE_CALENDAR" if available else "PENDING_CONFIRMATION"))


def pending_proceeds(store, as_of, currency="ARS", *, connection=None):
    at = aware_datetime(as_of)
    if connection is None:
        with store.connect() as c:
            c.execute('BEGIN')
            return pending_proceeds(store, at, currency, connection=c)
    currency = cash_currency(currency)
    return sale_balances(connection, at, (currency,))[currency][1]


def sale_balances(connection, at, currencies):
    """Return native proceeds and all receivables at the same ledger cut."""
    from rc6_fixed_income_paper_market_sale import sale_cash_by_currency
    native = sale_cash_by_currency(connection, currencies, at)
    return {unit: (amounts[None], _pending_from_sales(connection, at, unit, amounts[True]))
            for unit, amounts in native.items()}


def _pending_from_sales(connection, at, currency, native_pending):
    pinned = connection.in_transaction
    changes = connection.total_changes
    rows = connection.execute("""SELECT p.*,r.paper_id AS receipt_id,r.currency AS receipt_currency,
        r.net_proceeds,r.available_at,r.basis FROM paper_positions p
        LEFT JOIN paper_sale_receivables r USING(paper_id) WHERE p.currency=? AND p.status='CLOSED'""",
        (cash_currency(currency),)).fetchall()
    from rc6_fixed_income_paper_market_sale import REASON
    pending = spot_ledger.pending(connection,at,currency) + native_pending
    for row in rows:
        if row['close_reason'] in ('FI_NATIVE_MATURITY_REVIEWED', REASON):
            # spot_ledger.pending above validates *every* position in this
            # currency, including each terminal receipt at this cutoff. Reuse
            # that proof only on the same pinned SQLite transaction without
            # any local mutation; unpinned callers retain the independent check.
            if not (pinned and connection.in_transaction and connection.total_changes == changes):
                spot_ledger.partition(connection, row, at)
            continue
        if spot_ledger.sales(connection,row['paper_id']):
            continue
        if aware_datetime(row['closed_at']) > at:
            continue
        if row['receipt_id'] is None or row['receipt_currency'] != currency:
            raise ValueError('Venta sin recibo de liquidación en su moneda')
        amount = decimal_value(row['net_proceeds'], 'producido de venta')
        expected = spot_ledger.single_close_proceeds(row,connection.execute(
            "SELECT * FROM paper_fills WHERE paper_id=? AND side='SELL_SIMULATED'",(row['paper_id'],)).fetchall())
        if amount != expected:
            raise ValueError('Producido del recibo no concilia con el fill')
        fields = set(row.keys())
        available = validated_sale_settlement(
            row['settlement'], row['closed_at'], row['available_at'], row['basis'],
            family=row['asset_class'] if 'asset_class' in fields else None,
            market=row['market'] if 'market' in fields else None,
            currency=row['currency'] if 'currency' in fields else None)
        if amount > 0 and (available is None or available > at):
            pending += amount
    return pending


@dataclass(frozen=True)
class CaucionOffer:
    instrument_id: str
    currency: str
    annual_rate_fraction: Decimal
    start_date: str
    maturity_at: str
    quoted_at: str
    available_principal: Decimal
    minimum_principal: Decimal
    principal_step: Decimal
    day_count_basis: int
    fee_payment: str  # UPFRONT o MATURITY; no inferirlo del ticker.
    metadata_source: str
    # Costo total del contrato, no una tasa. None usa el modelo heredado en ARS.
    quoted_total_fees: Decimal | None = None
    fee_quote_principal: Decimal | None = None
    # PAPER policy terms are not broker terms.  They are accepted only as an
    # explicitly named conservative cap with versioned fee provenance.
    paper_fill_policy: str | None = None
    fee_authority: str | None = None
    paper_model_evidence: dict | None = None

    def __post_init__(self):
        if not self.instrument_id.strip() or not self.metadata_source.strip():
            raise ValueError("Falta identificación o fuente del contrato de caución")
        object.__setattr__(self, "currency", cash_currency(self.currency))
        if self.fee_payment not in {"UPFRONT", "MATURITY"}:
            raise ValueError("Falta momento de cobro de los costos")
        if self.day_count_basis not in {360, 365}:
            raise ValueError("Base anual no soportada; debe confirmarse con el contrato")
        for field in ("annual_rate_fraction", "available_principal", "minimum_principal", "principal_step"):
            value = decimal_value(getattr(self, field), field, nonnegative=True,
                                  positive=field != "annual_rate_fraction")
            object.__setattr__(self, field, value)
        if self.quoted_total_fees is not None:
            object.__setattr__(self, "quoted_total_fees", decimal_value(self.quoted_total_fees, "costos cotizados", nonnegative=True))
            object.__setattr__(self, "fee_quote_principal", decimal_value(self.fee_quote_principal, "capital del presupuesto", positive=True))
        from rc6_caucion_repo_book import NATIVE_FILL_POLICY, NATIVE_FEE_AUTHORITY, NATIVE_SOURCE_PREFIX, NATIVE_MODEL
        native_model = self.paper_fill_policy == NATIVE_FILL_POLICY
        if native_model and self.fee_authority != NATIVE_FEE_AUTHORITY:
            raise ValueError("CAUCION_IOL_PAPER_MODEL_FEE_REQUIRED")
        if self.paper_fill_policy not in {None, "CONSERVATIVE_NOTIONAL_CAP", "LIVE_PPI_BID_PARTICIPATION_CAP", NATIVE_FILL_POLICY}:
            raise ValueError("Política PAPER de caución no soportada")
        if (self.paper_fill_policy is not None
                and not (self.metadata_source.startswith("CONTRACT_EVIDENCE_V2:")
                         or self.metadata_source.startswith("PPI_PRIMARY_LIVE_BOOK+PAPER_POLICY:")
                         or native_model and self.metadata_source.startswith(NATIVE_SOURCE_PREFIX))):
            raise ValueError("Falta provenance v2 o PPI live+policy verificable de la política PAPER de caución")
        if self.fee_authority is not None:
            if native_model:
                if (self.currency != "ARS" or self.fee_authority != NATIVE_FEE_AUTHORITY
                        or self.quoted_total_fees is not None or not isinstance(self.paper_model_evidence, dict)
                        or self.paper_model_evidence.get("schema") != NATIVE_MODEL
                        or self.paper_model_evidence.get("provider_book_clock_verified") is not False
                        or self.paper_model_evidence.get("account_tariff_verified") is not False
                        or self.paper_model_evidence.get("real_routes_used") != []):
                    raise ValueError("CAUCION_IOL_PAPER_MODEL_INVALID")
                from rc6_readonly_unix_transport import _canonical_bytes
                if self.metadata_source != NATIVE_SOURCE_PREFIX + hashlib.sha256(_canonical_bytes(self.paper_model_evidence)).hexdigest():
                    raise ValueError("CAUCION_IOL_PAPER_MODEL_DIGEST_MISMATCH")
            else:
                # Sealed historical allocations keep their tariff authority;
                # native IOL offers never import the retired tariff module.
                from au_fee_schedule import CAUCION_PAPER_FEE_AUTHORITY
                from rc6_caucion_fee_model import PAPER_FEE_AUTHORITY_V2
                if (self.currency != "ARS" or self.quoted_total_fees is not None
                        or self.paper_fill_policy not in {"CONSERVATIVE_NOTIONAL_CAP", "LIVE_PPI_BID_PARTICIPATION_CAP"}
                        or self.fee_authority not in {CAUCION_PAPER_FEE_AUTHORITY, PAPER_FEE_AUTHORITY_V2}
                        or (self.fee_authority == PAPER_FEE_AUTHORITY_V2
                            and self.paper_fill_policy != "LIVE_PPI_BID_PARTICIPATION_CAP")):
                    raise ValueError("Autoridad de costos PAPER incompatible")
        if self.paper_model_evidence is not None and not native_model:
            raise ValueError("CAUCION_IOL_PAPER_MODEL_POLICY_REQUIRED")
        if self.currency != "ARS" and self.quoted_total_fees is None:
            raise ValueError("Caución en moneda extranjera requiere costos explícitos en esa moneda/plaza")
        start = date.fromisoformat(self.start_date)
        maturity = aware_datetime(self.maturity_at, "vencimiento").astimezone(TZ)
        aware_datetime(self.quoted_at, "cotización")
        if maturity.date() <= start:
            raise ValueError("El vencimiento debe ser posterior a la fecha de inicio")

    @property
    def placement_limit(self):
        evidence = self.paper_model_evidence or {}
        if "provider_maximum_principal" in evidence:
            return min(self.available_principal, decimal_value(
                evidence["provider_maximum_principal"], "máximo de caución", positive=True))
        return self.available_principal

    @property
    def interest_days(self):
        # Días corridos reales entre fechas; un viernes a lunes devenga 3,
        # aunque el mercado identifique el plazo como un día hábil.
        return (aware_datetime(self.maturity_at).astimezone(TZ).date() - date.fromisoformat(self.start_date)).days

    def economics(self, principal):
        principal = decimal_value(principal, "capital", positive=True)
        if principal != money(principal) or principal % self.principal_step:
            raise ValueError("Capital incompatible con centavos o paso mínimo")
        if not self.minimum_principal <= principal <= self.placement_limit:
            raise ValueError("Capital fuera del mínimo o de la profundidad disponible")
        interest = money(principal * self.annual_rate_fraction * self.interest_days / self.day_count_basis)
        if self.quoted_total_fees is not None:
            if principal != self.fee_quote_principal:
                raise ValueError("El costo presupuestado corresponde a otro capital")
            fees = money(self.quoted_total_fees)
        elif self.paper_fill_policy == "IOL_REFERENCE_BID_PARTICIPATION_MODEL":
            # Freeze the public assumptions inside the lot. A later deployed
            # tariff must not reprice an already placed PAPER contract.
            terms = self.paper_model_evidence["fee_provenance"]
            if (terms.get("cost_model") != "IOL_PUBLIC_COLOCADORA_CEILING_V1"
                    or terms.get("commission_basis") != "PRINCIPAL_ACT_365"
                    or terms.get("market_rights_basis") != "MODELED_MATURITY_VALUE_ACT_90"
                    or terms.get("vat_basis") != "COMMISSION_AND_MARKET_RIGHTS"):
                raise ValueError("CAUCION_IOL_PAPER_FEE_MODEL_INVALID")
            commission = principal * decimal_value(terms["commission_annual_percent"], "commission", nonnegative=True) / 100 * self.interest_days / 365
            rights = (principal + interest) * decimal_value(terms["market_rights_90_day_percent"], "rights", nonnegative=True) / 100 * self.interest_days / 90
            vat = decimal_value(terms["vat_percent"], "VAT", nonnegative=True) / 100
            fees = money((commission + rights) * (1 + vat))
        elif self.fee_authority is not None and self._is_new_public_fee_model():
            from rc6_caucion_fee_model import conservative_public_modeled_fee
            # A public, conservative PAPER *scenario*; neither PPI account
            # tariff nor actual BYMA pass-through is authenticated here.
            # Unsupported 91+ day terms fail closed instead of falling back
            # to the cheaper historical approximation.
            fees = max(conservative_public_modeled_fee(principal, interest, self.interest_days),
                       self._historical_paper_fee(principal))
        else:
            fees = self._historical_paper_fee(principal)
        return interest, fees, interest - fees

    def _historical_paper_fee(self, principal):
        """Preserve old receipts and retain any stricter configured PAPER fee."""
        import au_fee_schedule as tariff
        fee = tariff.arancel_de("CAUCIONES")
        vat = decimal_value(tariff.IVA_PCT, "IVA", nonnegative=True)
        commission = decimal_value(fee.comision, "comisión anual", nonnegative=True)
        rights = decimal_value(fee.derecho, "derechos anuales", nonnegative=True)
        rate = commission * (1 + vat if fee.comision_iva else 1)
        rate += rights * (1 + vat if fee.derecho_iva else 1)
        # El arancel heredado define base 365. La tasa de interés puede tener
        # otra base: no trasladar una convención a la otra.
        return money(principal * rate * self.interest_days / 365)

    def _is_new_public_fee_model(self):
        from rc6_caucion_fee_model import PAPER_FEE_AUTHORITY_V2
        return self.fee_authority == PAPER_FEE_AUTHORITY_V2


def automatic_liquidity_cap(offer, participation):
    """Return the applicable cap without relabelling PAPER policy as depth."""
    participation = decimal_value(participation, "participación", positive=True)
    if participation > 1:
        raise ValueError("Participación fuera de rango")
    if offer.paper_fill_policy == "CONSERVATIVE_NOTIONAL_CAP":
        return offer.available_principal
    # Exact live PPI depth stays provider evidence; PAPER participates
    # only up to the configured conservative fraction.
    return min(offer.available_principal * participation, offer.placement_limit)


def _runtime_caucion_market_error(at):
    """Conservative *internal PAPER* market floor, not a broker cutoff."""
    from ak_byma_calendar import es_dia_habil_operativo
    from co_market_sessions_hf6 import BYMA_PAPER_SPOT_OPEN, BYMA_PAPER_SPOT_CLOSE

    local = aware_datetime(at).astimezone(TZ)
    if not es_dia_habil_operativo(local.date()):
        return "CAUCION_RUNTIME_MARKET_CLOSED_OR_CALENDAR_UNKNOWN"
    clock = local.time().replace(tzinfo=None)
    cutoff = (datetime.combine(local.date(), BYMA_PAPER_SPOT_CLOSE)
              - timedelta(minutes=5)).time()
    if not BYMA_PAPER_SPOT_OPEN <= clock < cutoff:
        return "CAUCION_RUNTIME_OUTSIDE_CONSERVATIVE_MARKET_WINDOW"
    return ""


def _runtime_iol_caucion_book_error(store, connection, offer, at, *, request_id, reserve,
                                    principal, available_cash, participation, max_age):
    from di_caucion_cash_sweep_runtime_hf6 import (
        configured_paper_schedule, daily_sweep_request_id, obligation_snapshot_from_ledger,
        paper_sweep_enabled, required_reserve,
    )
    from rc6_caucion_repo_book import iol_offers_from_store, COUNTERPARTY_FILL_UNVERIFIED, NATIVE_FILL_POLICY

    if not paper_sweep_enabled():
        return "CAUCION_REPO_BOOK_SWEEP_DISABLED"
    schedule = configured_paper_schedule(at)
    if (schedule is None or not schedule["sweep_start_at"] <= at < schedule["order_cutoff_at"]
            or request_id != daily_sweep_request_id(at)):
        return "CAUCION_REPO_BOOK_OUTSIDE_SWEEP"
    verified, errors = iol_offers_from_store(store, at=at, connection=connection)
    if offer not in verified:
        if offer.paper_fill_policy == NATIVE_FILL_POLICY and COUNTERPARTY_FILL_UNVERIFIED in errors:
            return COUNTERPARTY_FILL_UNVERIFIED
        return "CAUCION_REPO_BOOK_OR_TERMS_UNVERIFIED"
    deadline = schedule["liquidity_deadline"]
    if aware_datetime(offer.maturity_at) > deadline:
        from rc6_caucion_horizon import native_review
        if offer.paper_fill_policy != NATIVE_FILL_POLICY:
            return "CAUCION_REPO_BOOK_MATURITY_OUTSIDE_LIQUIDITY_WINDOW"
        # Re-evaluate the whole term set, not just the selected bid. A
        # revised competing book or new commitment can change the decision.
        try:
            import os
            from porota_mode_manager import PAPER_DEFAULTS

            # The allocator must have qualified the same ARS capital at this
            # clock. A direct placement cannot supply its own smaller base.
            risk = connection.execute("""SELECT c.initial_capital,r.state,r.evaluated_at
                FROM paper_daily_risk r JOIN paper_risk_capital c USING(currency)
                WHERE r.currency='ARS' AND r.day=?""", (at.astimezone(TZ).date().isoformat(),)).fetchone()
            setting = os.getenv("PAPER_INITIAL_CAPITAL_ARS", PAPER_DEFAULTS["PAPER_INITIAL_CAPITAL_ARS"])
            if (not risk or risk[1] != "READY" or aware_datetime(risk[2]) != at
                    or decimal_value(risk[0], "capital", positive=True) != decimal_value(setting, "capital")):
                return "CAUCION_REPO_BOOK_CAPITAL_UNVERIFIED"
            locked = obligation_snapshot_from_ledger(
                store, observed_at=at, liquidity_deadline=deadline, connection=connection)
            cash = available_cash(offer.currency, at, connection)
            plan, _ = native_review(verified, at=at, schedule=schedule, snapshot=locked, cash=cash,
                                    participation=participation, max_age=max_age)
            if (plan is None or plan.instrument_id != offer.instrument_id
                    or plan.maturity_at != offer.maturity_at or principal != plan.principal
                    or reserve < plan.required_reserve):
                return "CAUCION_REPO_BOOK_TERM_OR_RESERVE_CHANGED"
        except (ValueError, ArithmeticError):
            return "CAUCION_REPO_BOOK_CASH_RESERVE_UNVERIFIED"
        # native_review already re-read the same obligations through
        # maturity plus the protected working allocation in this lock.
        return ""
    snapshot = obligation_snapshot_from_ledger(
        store, observed_at=at, liquidity_deadline=deadline, connection=connection)
    try:
        if reserve < required_reserve(snapshot, currency=offer.currency, liquidity_deadline=deadline):
            return "CAUCION_REPO_BOOK_CASH_RESERVE_CHANGED"
    except ValueError:
        return "CAUCION_REPO_BOOK_CASH_RESERVE_UNVERIFIED"
    return ""


def _runtime_caucion_book_error(store, connection, offer, at, *, request_id, reserve,
                                principal, available_cash, participation, max_age):
    """Rebind the exact catalog, supply and original quote under lock.

    The IOL profile checks the independent signed receipt. The PPI profile
    reconstructs the terms from the collector's matching current/history rows.
    """
    from rc6_iol_market_gateway import iol_primary_enabled

    if iol_primary_enabled():
        return _runtime_iol_caucion_book_error(
            store, connection, offer, at, request_id=request_id, reserve=reserve,
            principal=principal, available_cash=available_cash, participation=participation, max_age=max_age)

    from rc6_caucion_fee_model import PAPER_FEE_AUTHORITY_V2
    from bu_instrument_catalog import (lookup, _candidate_has_ppi_primary,
                                       _candidate_timestamp_is_fresh)
    from di_caucion_cash_sweep_runtime_hf6 import offers_from_store
    from dj_caucion_live_ppi_rc6 import SOURCE as PPI_LIVE_SOURCE

    if (offer.paper_fill_policy != "LIVE_PPI_BID_PARTICIPATION_CAP"
            or offer.fee_authority != PAPER_FEE_AUTHORITY_V2
            or offer.currency != "ARS"
            or not offer.metadata_source.startswith(
                "PPI_PRIMARY_LIVE_BOOK+PAPER_POLICY:v1;")):
        return "CAUCION_RUNTIME_PPI_LIVE_CONTRACT_REQUIRED"
    try:
        reconstructed, _ = offers_from_store(store, now=at)
        matching = [item for item in reconstructed
                    if item.instrument_id == offer.instrument_id and item.currency == offer.currency]
        if len(matching) != 1 or asdict(matching[0]) != asdict(offer):
            return "CAUCION_RUNTIME_PPI_LIVE_BOOK_OR_TERMS_UNVERIFIED"
        source_rows = connection.execute("""SELECT f.market,f.settlement,f.settlement_source,
                f.last_seen_at,f.metadata_json,b.quoted_at,b.tna_fraction,
                b.available_principal,b.term_days,b.state,b.source,b.observed_at
            FROM financial_instrument_catalog f JOIN paper_caucion_live_book b
              ON b.ticker=f.ticker AND b.market=f.market
             AND b.currency=f.currency AND b.settlement=f.settlement
            WHERE f.ticker=? AND f.instrument_type='CAUCIONES' AND f.currency='ARS'
              AND f.market='BYMA' AND f.status='AVAILABLE'
              AND f.capability='READY_PAPER_CAUCION_PLACING'""",
            (offer.instrument_id,)).fetchall()
        valid = []
        for row in source_rows:
            if (row["source"] != PPI_LIVE_SOURCE or row["state"] != "BOOK_READY"
                    or not _candidate_has_ppi_primary(row["settlement_source"],
                                                      row["metadata_json"])
                    or not _candidate_timestamp_is_fresh(row["last_seen_at"],
                                                         aware_datetime(at).isoformat(), 86400)):
                continue
            quote_at = aware_datetime(row["quoted_at"], "book caución")
            received_at = aware_datetime(row["observed_at"], "recepción book caución")
            age = (aware_datetime(at) - received_at).total_seconds()
            if not (quote_at <= received_at <= aware_datetime(at) and 0 <= age <= 90):
                continue
            # The collector writes a historical receipt alongside the current
            # book. Reject an isolated current row or a mismatching revision.
            receipt = connection.execute("""SELECT quoted_at,tna_fraction,
                    available_principal,term_days,state,source,observed_at
                FROM paper_caucion_live_book_history
                WHERE ticker=? AND market=? AND currency='ARS' AND settlement=?
                ORDER BY id DESC LIMIT 1""",
                (offer.instrument_id, row["market"], row["settlement"])).fetchone()
            if (receipt is None or any(receipt[field] != row[field] for field in (
                    "quoted_at", "tna_fraction", "available_principal", "term_days",
                    "state", "source", "observed_at"))):
                continue
            contract = lookup(store, offer.instrument_id, "CAUCIONES", row["settlement"],
                              market=row["market"], currency="ARS")
            if (not contract or contract.get("_admission_reason")
                    or contract.get("capability") != "READY_PAPER_CAUCION_PLACING"):
                continue
            valid.append(row)
        return "" if len(valid) == 1 else "CAUCION_RUNTIME_PPI_IDENTITY_OR_RECEIPT_UNVERIFIED"
    except (ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
        return "CAUCION_RUNTIME_PPI_LIVE_BOOK_OR_TERMS_UNVERIFIED"


def validate_caucion_admin_receipt(p, receipt):
    """Require a sealed, immutable journal before accepting a canceled row."""
    if receipt is None or p['status'] != 'CANCELLED_ADMIN':
        raise ValueError('CAUCION_ADMIN_RECEIPT_REQUIRED')
    cancelled = aware_datetime(receipt['cancelled_at'], 'cancelación caución')
    opened = aware_datetime(p['opened_at'], 'apertura caución')
    if (receipt['paper_id'] != p['paper_id']
            or receipt['authority'] != ADMIN_CANCEL_AUTHORITY_A207
            or receipt['reason'] != 'ADMIN_CANCEL_NO_MARKET_EXECUTION'
            or receipt['principal'] != p['principal']
            or receipt['total_fees'] != p['total_fees']
            or receipt['request_fingerprint'] != p['request_fingerprint']
            or receipt['terms_sha256'] != hashlib.sha256(p['terms_json'].encode()).hexdigest()
            or cancelled < opened or p['settled_at'] is not None):
        raise ValueError('CAUCION_ADMIN_RECEIPT_MISMATCH')
    return cancelled


def cancel_open_caucion_admin(connection, paper_id, at, authority):
    """Neutralize one unliquidated PAPER placement without fabricating yield.

    This is a caller-owned BEGIN IMMEDIATE operation; the deploy coordinator
    verifies an exact frozen snapshot, exclusive host lock and stopped Docker
    before invoking it. Allocation/contract terms remain immutable.
    """
    if authority != ADMIN_CANCEL_AUTHORITY_A207 or not connection.in_transaction:
        raise ValueError('CAUCION_ADMIN_AUTHORITY_OR_TRANSACTION_REQUIRED')
    at = aware_datetime(at)
    row = connection.execute('SELECT * FROM paper_cauciones WHERE paper_id=?',
                             (str(paper_id),)).fetchone()
    if row is None or row['status'] != 'OPEN' or row['settled_at'] is not None:
        raise ValueError('CAUCION_ADMIN_UNSETTLED_OPEN_REQUIRED')
    validate_position(row)
    if at < aware_datetime(row['opened_at']):
        raise ValueError('CAUCION_ADMIN_CLOCK_BEFORE_PLACEMENT')
    if connection.execute('''SELECT 1 FROM paper_events WHERE paper_id=?
        AND event_type IN ('PAPER_CAUCION_MATURED','PAPER_CAUCION_ADMIN_CANCELLED_NO_EXECUTION')
        LIMIT 1''', (str(paper_id),)).fetchone():
        raise ValueError('CAUCION_ADMIN_SETTLEMENT_EVENT_PRESENT')
    original_events = connection.execute('''SELECT * FROM paper_events
        WHERE paper_id=? ORDER BY id''', (str(paper_id),)).fetchall()
    if (len(original_events) != 1
            or original_events[0]['event_type'] != 'PAPER_CAUCION_PLACED'
            or original_events[0]['source'] != 'PRODUCTION_PAPER'
            or aware_datetime(original_events[0]['event_at']) != aware_datetime(row['opened_at'])):
        raise ValueError('CAUCION_ADMIN_ORIGINAL_PLACEMENT_EVENT_REQUIRED')
    allocation = connection.execute('''SELECT * FROM paper_caucion_allocations
        WHERE paper_id=?''', (str(paper_id),)).fetchone()
    if allocation is not None:
        try:
            from cb_caucion_audit import _validated
            decision, placement = _validated(allocation, connection)
        except (TypeError, ValueError, KeyError, sqlite3.Error) as exc:
            raise ValueError('CAUCION_ADMIN_ALLOCATION_INVALID') from exc
        if (decision.get('status') != 'PLACED_SIMULATED'
                or placement is None or placement['paper_id'] != str(paper_id)):
            raise ValueError('CAUCION_ADMIN_ALLOCATION_NOT_PLACED')
    connection.execute('''CREATE TABLE IF NOT EXISTS paper_caucion_admin_cancellations(
      paper_id TEXT PRIMARY KEY REFERENCES paper_cauciones(paper_id),
      cancelled_at TEXT NOT NULL, authority TEXT NOT NULL,
      principal TEXT NOT NULL, total_fees TEXT NOT NULL,
      request_fingerprint TEXT NOT NULL, terms_sha256 TEXT NOT NULL,
      reason TEXT NOT NULL)''')
    connection.execute('''CREATE TRIGGER IF NOT EXISTS paper_caucion_admin_cancel_no_update
      BEFORE UPDATE ON paper_caucion_admin_cancellations
      BEGIN SELECT RAISE(ABORT,'PAPER_CAUCION_ADMIN_RECEIPT_IMMUTABLE'); END''')
    connection.execute('''CREATE TRIGGER IF NOT EXISTS paper_caucion_admin_cancel_no_delete
      BEFORE DELETE ON paper_caucion_admin_cancellations
      BEGIN SELECT RAISE(ABORT,'PAPER_CAUCION_ADMIN_RECEIPT_IMMUTABLE'); END''')
    reason = 'ADMIN_CANCEL_NO_MARKET_EXECUTION'
    connection.execute('''INSERT INTO paper_caucion_admin_cancellations
        VALUES (?,?,?,?,?,?,?,?)''',
        (paper_id, at.isoformat(), authority, row['principal'], row['total_fees'],
         row['request_fingerprint'], hashlib.sha256(row['terms_json'].encode()).hexdigest(),
         reason))
    affected = connection.execute('''UPDATE paper_cauciones SET status='CANCELLED_ADMIN'
        WHERE paper_id=? AND status='OPEN' AND settled_at IS NULL''', (paper_id,)).rowcount
    if affected != 1:
        raise ValueError('CAUCION_ADMIN_CONCURRENT_CHANGE')
    connection.execute('''INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)''',
                       (at.isoformat(), 'PRODUCTION_PAPER',
                        'PAPER_CAUCION_ADMIN_CANCELLED_NO_EXECUTION', str(paper_id),
                        'Reversión administrativa PAPER: colocación sin liquidación verificable'))
    closed = connection.execute('SELECT * FROM paper_cauciones WHERE paper_id=?',
                                (paper_id,)).fetchone()
    receipt = connection.execute('''SELECT * FROM paper_caucion_admin_cancellations
        WHERE paper_id=?''', (paper_id,)).fetchone()
    validate_position(closed, cancel_receipt=receipt)
    return {'status': 'CANCELLED_ADMIN', 'paper_id': str(paper_id),
            'principal_released': row['principal'], 'upfront_fee_reversed':
            row['total_fees'] if row['fee_payment'] == 'UPFRONT' else '0',
            'real_routes_used': []}


def validate_position(p, *, cancel_receipt=None):
    """Concordancia interna antes de reconocer caja, profundidad o un crédito.

    No consulta PPI ni revaloriza comisiones antiguas con el tarifario actual.
    El costo legado ya contabilizado permanece fijo; un presupuesto explícito
    sí debe coincidir. Un registro inválido requiere conciliación, no reparación.
    """
    try:
        offer = CaucionOffer(**json.loads(p['terms_json']))
        principal = decimal_value(p['principal'],'principal',positive=True)
        fees = decimal_value(p['total_fees'],'costos',nonnegative=True)
        interest = decimal_value(p['gross_interest'],'interés',nonnegative=True)
        rate = decimal_value(p['annual_rate_fraction'],'tasa',nonnegative=True)
        if any(value != money(value) for value in (principal,fees,interest)):
            raise ValueError('Importes incompatibles con centavos')
        if (principal % offer.principal_step or
                not offer.minimum_principal <= principal <= offer.available_principal):
            raise ValueError('Capital incompatible con el contrato')
        if (not p['paper_id'] or not p['request_id'] or p['source']!='PRODUCTION_PAPER'
                or p['instrument_id']!=offer.instrument_id or p['currency']!=offer.currency
                or p['fee_payment']!=offer.fee_payment or rate!=offer.annual_rate_fraction
                or p['interest_days']!=offer.interest_days or p['day_count_basis']!=offer.day_count_basis):
            raise ValueError('Términos no concuerdan con el contrato')
        expected = money(principal*offer.annual_rate_fraction*offer.interest_days/offer.day_count_basis)
        if interest!=expected or interest<=fees:
            raise ValueError('Interés o neto incompatible con la colocación')
        if offer.quoted_total_fees is not None and (
                principal!=offer.fee_quote_principal or fees!=money(offer.quoted_total_fees)):
            raise ValueError('Costo no concuerda con el presupuesto exacto')
        if (offer.paper_fill_policy == "IOL_REFERENCE_BID_PARTICIPATION_MODEL"
                and fees != offer.economics(principal)[1]):
            raise ValueError('Costo no concuerda con el modelo PAPER conservado')
        digest = hashlib.sha256((p['terms_json']+'|'+format(principal.normalize(),'f')).encode()).hexdigest()
        if digest!=p['request_fingerprint']:
            raise ValueError('Huella de términos/capital inconsistente')
        opened, maturity = map(aware_datetime,(p['opened_at'],p['maturity_at']))
        settled = aware_datetime(p['settled_at']) if p['settled_at'] is not None else None
        cancelled = (validate_caucion_admin_receipt(p, cancel_receipt)
                     if p['status'] == 'CANCELLED_ADMIN' else None)
        if (opened.astimezone(TZ).date().isoformat()!=offer.start_date
                or aware_datetime(offer.quoted_at)>opened or maturity!=aware_datetime(offer.maturity_at)
                or maturity<=opened or p['status'] not in {'OPEN','MATURED','CANCELLED_ADMIN'}
                or (p['status']=='MATURED')!=(settled is not None)
                or (settled is not None and settled<maturity)
                or (cancelled is not None and cancelled < opened)):
            raise ValueError('Cronología de caución inválida')
        return offer
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError) as exc:
        raise ValueError('CAUCION_LEDGER_INVALID: '+str(exc)) from exc


def paper_caucion_economic_projection(connection, positions, *, as_of=None):
    """Project booked or separately restated PAPER costs from one DB snapshot.

    A historical BYMA/PPI public cost model is not a broker tariff.  The
    restatement reader proves all six append-only receipts, original ledger
    fingerprints and model seals *before* any caller sees a revised amount.
    A missing, partial or altered restatement fails closed for every consumer.
    No historical row is modified, and no real-order permission is conferred.
    ``connection`` must use sqlite3.Row and an already-established snapshot.
    """
    from scripts.rc6_caucion_fee_restatement_apply import read_verified_restated_fees

    try:
        reference = aware_datetime(as_of) if as_of is not None else None
        restated = read_verified_restated_fees(connection)
        output = []
        for original in positions:
            p = dict(original)
            cancel_receipt = None
            if p['status'] == 'CANCELLED_ADMIN':
                has_table = connection.execute('''SELECT 1 FROM sqlite_master
                    WHERE type='table' AND name='paper_caucion_admin_cancellations' ''').fetchone()
                if not has_table:
                    raise ValueError('CAUCION_ADMIN_RECEIPT_TABLE_REQUIRED')
                cancel_receipt = connection.execute('''SELECT * FROM paper_caucion_admin_cancellations
                    WHERE paper_id=?''', (p['paper_id'],)).fetchone()
                p['admin_cancelled_at'] = validate_caucion_admin_receipt(p, cancel_receipt).isoformat()
                p['admin_cancel_receipt_verified'] = True
            receipt = restated.get(p['paper_id'])
            if receipt is None:
                validate_position(p, cancel_receipt=cancel_receipt)
                p['fee_evidence_scope'] = 'BOOKED_PAPER_CONTRACT'
            else:
                if p['status'] != 'MATURED' or p['currency'] != 'ARS':
                    raise ValueError('RESTATEMENT_UNEXPECTED_POSITION')
                p['original_total_fees'] = p['total_fees']
                known_at = aware_datetime(receipt['known_at_utc'])
                if reference is not None and reference < known_at:
                    # Point-in-time cash/valuation cannot know a later
                    # restatement. This does not erase the sealed receipt.
                    p['fee_evidence_scope'] = 'HISTORICAL_BOOKED_BEFORE_RESTATEMENT'
                else:
                    p['total_fees'] = receipt['effective_total_fees']
                    p['fee_evidence_scope'] = 'PUBLIC_MODEL_PAPER_ONLY_ACCOUNT_UNVERIFIED'
                p['fee_model'] = receipt['model']
                p['fee_known_at_utc'] = receipt['known_at_utc']
                p['broker_account_fees_verified'] = False
            output.append(p)
        return output
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError('CAUCION_LEDGER_INVALID: '+str(exc)) from exc


class CaucionBook:
    def __init__(self, store):
        self.store = store

    def positions(self, *, currency=None, status=None, connection=None, as_of=None):
        if connection is None:
            with self.store.connect() as c:
                # Pin the original rows and all six append-only receipts to
                # one WAL snapshot; implicit per-SELECT reads could otherwise
                # mix generations while a writer commits a restatement.
                c.execute('BEGIN')
                return self.positions(currency=currency, status=status, connection=c, as_of=as_of)
        # External callers sometimes pass an autocommit connection. A bounded
        # read-only SAVEPOINT pins the row set and all six receipts to the
        # same WAL generation without committing someone else's transaction.
        # Validate BEFORE filtering: an altered ARS debit cannot disappear.
        own_snapshot = not connection.in_transaction
        if own_snapshot:
            connection.execute('SAVEPOINT rc6_caucion_fee_snapshot')
        try:
            # The canonical restatement guard rejects oversized ledgers before
            # consuming this cursor. The same pinned snapshot binds both reads.
            with closing(connection.execute('SELECT * FROM paper_cauciones')) as originals:
                rows = paper_caucion_economic_projection(connection, originals, as_of=as_of)
        finally:
            if own_snapshot:
                connection.execute('RELEASE SAVEPOINT rc6_caucion_fee_snapshot')
        return [p for p in rows if (currency is None or p['currency']==currency)
                and (status is None or p['status']==status)]

    def used_principal(self, offer, *, connection):
        """La misma fotografía de liquidez no se repone por otro request_id."""
        used = ZERO
        # Validate the entire ledger and all six historical fee receipts in the
        # caller's transaction before considering available depth. A retired
        # PAPER fee authority can only be read as a sealed historical position;
        # it must never become an authority for a new placement.
        for p in self.positions(connection=connection):
            if p['instrument_id'] != offer.instrument_id or p['currency'] != offer.currency:
                continue
            if p.get('fee_evidence_scope') == 'PUBLIC_MODEL_PAPER_ONLY_ACCOUNT_UNVERIFIED':
                from scripts.rc6_caucion_fee_ro_provenance import LEGACY_AUTHORITY
                try:
                    terms = json.loads(p['terms_json'])
                    if (not isinstance(terms, dict) or terms.get('fee_authority') != LEGACY_AUTHORITY
                            or p.get('broker_account_fees_verified') is not False):
                        raise ValueError('HISTORICAL_FEE_SCOPE_MISMATCH')
                    previous = CaucionOffer(**(terms | {'fee_authority': None}))
                except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
                    raise ValueError('CAUCION_LEDGER_INVALID: HISTORICAL_TERMS_INVALID') from exc
            else:
                if p['status'] == 'CANCELLED_ADMIN':
                    if p.get('admin_cancel_receipt_verified') is not True:
                        raise ValueError('CAUCION_ADMIN_RECEIPT_REQUIRED')
                    previous = CaucionOffer(**json.loads(p['terms_json']))
                else:
                    previous = validate_position(p)
            if aware_datetime(previous.quoted_at) > aware_datetime(offer.quoted_at):
                raise ValueError('CAUCION_OLDER_BOOK')
            if book_key(previous) == book_key(offer):
                if book_payload(previous) != book_payload(offer):
                    raise ValueError('CAUCION_CONFLICTING_BOOK')
                if self.state_at(p, aware_datetime(offer.quoted_at)) == 'OPEN':
                    used += decimal_value(p['principal'],'capital consumido',positive=True)
        return used

    @staticmethod
    def state_at(p, at):
        at = aware_datetime(at)
        opened, maturity = map(aware_datetime, (p['opened_at'], p['maturity_at']))
        settled = aware_datetime(p['settled_at']) if p['settled_at'] else None
        cancelled = None
        if p['status'] == 'CANCELLED_ADMIN':
            if p.get('admin_cancel_receipt_verified') is not True:
                raise ValueError('CAUCION_ADMIN_RECEIPT_REQUIRED')
            cancelled = aware_datetime(p['admin_cancelled_at'])
        if (p['status'] not in {'OPEN','MATURED','CANCELLED_ADMIN'}
                or (p['status']=='MATURED') != bool(settled)
                or maturity <= opened or (settled and settled < maturity)):
            raise ValueError('Cronología de caución inválida')
        return ('FUTURE' if opened > at else
                'CANCELLED_ADMIN' if cancelled is not None and cancelled <= at else
                'MATURED' if settled and settled <= at else 'OPEN')

    def cash_effect(self, currency, as_of, *, connection=None):
        at = aware_datetime(as_of)
        rows = self.positions(currency=currency, connection=connection, as_of=as_of)
        return self._cash_effect_from_positions(rows, at)

    def _cash_effect_from_positions(self, rows, at):
        result = ZERO
        for p in rows:
            state = self.state_at(p, at)
            if state in {'FUTURE','CANCELLED_ADMIN'}:
                continue
            debit, net = caucion_cash_amounts(Decimal(p["principal"]), Decimal(p["gross_interest"]),
                                               Decimal(p["total_fees"]), p["fee_payment"])
            if state == "MATURED":
                result += net
            else:
                result -= debit
        return result

    def valuation(self, as_of, currency="ARS", *, connection=None):
        at = aware_datetime(as_of).astimezone(TZ)
        rows = self.positions(currency=currency, connection=connection, as_of=as_of)
        return self._valuation_from_positions(rows, at)

    def _valuation_from_positions(self, rows, at):
        principal = accrued = unrealized = realized = ZERO
        for p in rows:
            state = self.state_at(p, at)
            if state in {'FUTURE','CANCELLED_ADMIN'}:
                continue
            fees, interest = Decimal(p["total_fees"]), Decimal(p["gross_interest"])
            if state == "MATURED":
                realized += interest - fees
                continue
            amount = Decimal(p["principal"])
            elapsed = max(0, min(p["interest_days"], (at.date() - aware_datetime(p["opened_at"]).astimezone(TZ).date()).days))
            earned = money(amount * Decimal(p["annual_rate_fraction"]) * elapsed / p["day_count_basis"])
            principal += amount
            # Se reconoce el costo comprometido completo; no se presenta
            # como ganancia el interés bruto de una colocación con gastos.
            accrued += earned - (fees if p["fee_payment"] == "MATURITY" else ZERO)
            # Los costos UPFRONT ya redujeron caja al abrir. Restarlos otra
            # vez en el PnL no realizado duplicaba el gasto en el reporte.
            unrealized += earned - (fees if p["fee_payment"] == "MATURITY" else ZERO)
        return {"principal": principal, "accrued": accrued, "unrealized": unrealized, "realized": realized}

    def cash_and_valuation_by_currency(self, currencies, as_of, *, connection):
        """One fully validated caucion ledger for one pinned equity cut.

        All historical rows/receipts are checked before any currency filter,
        exactly as for the standalone cash and valuation projections. Never
        retain these rows beyond the caller's transaction or use them for a
        later execution/admission check.
        """
        if not connection.in_transaction:
            raise ValueError("CAUCION_PROJECTION_TRANSACTION_REQUIRED")
        at = aware_datetime(as_of)
        buckets = {cash_currency(currency): [] for currency in currencies}
        for row in self.positions(connection=connection, as_of=as_of):
            if row['currency'] in buckets:
                buckets[row['currency']].append(row)
        return {currency: (self._cash_effect_from_positions(rows, at),
                           self._valuation_from_positions(rows, at.astimezone(TZ)))
                for currency, rows in buckets.items()}

    def place(self, offer, principal, request_id, as_of, available_cash, *, reserve=ZERO,
              participation=Decimal("0.10"), max_quote_age_seconds=60, admission=None, connection=None):
        if connection is None:
            with self.store.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                return self.place(offer,principal,request_id,as_of,available_cash,reserve=reserve,
                    participation=participation,max_quote_age_seconds=max_quote_age_seconds,
                    admission=admission,connection=c)
        return self._place_locked(offer,principal,request_id,as_of,available_cash,reserve=reserve,
            participation=participation,max_quote_age_seconds=max_quote_age_seconds,
            admission=admission,connection=connection)

    def _place_locked(self, offer, principal, request_id, as_of, available_cash, *, reserve,
                      participation, max_quote_age_seconds, admission, connection):
        at = aware_datetime(as_of)
        principal = decimal_value(principal, "capital", positive=True)
        reserve = decimal_value(reserve, "reserva de caja", nonnegative=True)
        participation = decimal_value(participation, "participación", positive=True)
        max_quote_age_seconds = decimal_value(max_quote_age_seconds, 'antigüedad de caución', nonnegative=True)
        if participation > 1:
            raise ValueError("Límite de liquidez o frescura inválido")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("Falta clave idempotente de la colocación")
        interest, fees, net = offer.economics(principal)
        stored_terms = asdict(offer)
        if stored_terms.get("paper_model_evidence") is None:
            stored_terms.pop("paper_model_evidence", None)
        terms = json.dumps(stored_terms, sort_keys=True, default=str)
        request_fingerprint = hashlib.sha256((terms + "|" + format(principal.normalize(), "f")).encode()).hexdigest()
        c = connection
        previous = c.execute("SELECT * FROM paper_cauciones WHERE request_id=?", (request_id,)).fetchone()
        if previous:
            if previous['status'] == 'CANCELLED_ADMIN':
                proof = c.execute('''SELECT * FROM paper_caucion_admin_cancellations
                    WHERE paper_id=?''', (previous['paper_id'],)).fetchone()
                validate_position(previous, cancel_receipt=proof)
            else:
                validate_position(previous)
            if previous["request_fingerprint"] != request_fingerprint:
                raise ValueError("Clave de colocación reutilizada con términos diferentes")
            return dict(previous)
        # Both explicit placement and allocation converge here, inside the
        # SQLite transaction. A replay above does not open a new PAPER position.
        # The workspace resolver identifies the actual PAPER runtime database,
        # including an explicit path override. Synthetic books remain isolated
        # even when their tests run inside an image with POROTA_BUILD_SHA set.
        from rc6_paper_runtime_safety import runtime_admission_context
        runtime_book, safety_error = runtime_admission_context(self.store, connection=c)
        if safety_error:
            raise ValueError(safety_error)
        if runtime_book:
            from rc6_paper_admission_gate import admission_status
            allowed, reason = admission_status()
            if not allowed:
                raise ValueError(reason or "NO_GO_PAPER_SCALPING")
            market_error = _runtime_caucion_market_error(at)
            if market_error:
                raise ValueError(market_error)
            source_error = _runtime_caucion_book_error(
                self.store, c, offer, at, request_id=request_id, reserve=reserve,
                principal=principal, available_cash=available_cash, participation=participation,
                max_age=max_quote_age_seconds)
            if source_error:
                raise ValueError(source_error)
        age = (at - aware_datetime(offer.quoted_at)).total_seconds()
        if age < 0 or age > max_quote_age_seconds:
            raise ValueError("Cotización de caución vencida o futura")
        if at.astimezone(TZ).date().isoformat() != offer.start_date or at >= aware_datetime(offer.maturity_at):
            raise ValueError("Inicio o vencimiento incompatible con el reloj de la operación")
        if principal + self.used_principal(offer,connection=c) > automatic_liquidity_cap(offer, participation):
            raise ValueError("Capital supera la participación permitida en la profundidad")
        if net <= 0:
            raise ValueError("La caución no tiene retorno neto positivo con estos costos")
        required = principal + (fees if offer.fee_payment == "UPFRONT" else ZERO)
        # Validate ledger/cash before a risk evaluation that may persist state.
        # A malformed pending receipt must fail without rewriting DailyRisk.
        cash = decimal_value(available_cash(offer.currency, at, c), 'caja disponible')
        if required + reserve > cash:
            raise ValueError("Caja liquidada insuficiente después de reservar fondos")
        if admission:
            error = admission(c,offer.currency,at,fees)
            if error:
                # Existing latch/state is intentionally preserved when the
                # financial gate itself rejects an otherwise valid request.
                c.commit()
                raise ValueError(error)
        paper_id = "PAPER-CAUCION-" + uuid.uuid4().hex
        c.execute("""INSERT INTO paper_cauciones VALUES(
          ?,?,?,'PRODUCTION_PAPER',?,?,'OPEN',?,?,?,?,?,?,?,?,?,NULL,?)""",
          (paper_id, request_id, request_fingerprint, offer.instrument_id, offer.currency,
           str(principal), str(offer.annual_rate_fraction), offer.interest_days,
           offer.day_count_basis, str(interest), str(fees), offer.fee_payment,
           at.isoformat(), offer.maturity_at, terms))
        c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                  (at.isoformat(), "PRODUCTION_PAPER", "PAPER_CAUCION_PLACED", paper_id,
                   f"Colocadora simulada {principal} {offer.currency}; vence {offer.maturity_at}; neto estimado {net}"))
        return dict(c.execute("SELECT * FROM paper_cauciones WHERE paper_id=?", (paper_id,)).fetchone())

    def settle_due(self, as_of):
        at = aware_datetime(as_of)
        # Full-ledger/fee-receipt validation remains mandatory even when no
        # OPEN position has matured. In the usual no-due case avoid reserving
        # the SQLite writer lock on every observer tick (including BYMA T+1).
        read = self.store.connect()
        try:
            with read:
                read.execute("BEGIN")
                pending = self.positions(status='OPEN', connection=read)
                if not any(aware_datetime(p["maturity_at"]) <= at for p in pending):
                    return []
        finally:
            read.close()

        # Precheck is only an optimization. Re-read under the write lock:
        # another contender may have settled the same PAPER maturity meanwhile.
        settled = []
        with self.store.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = self.positions(status='OPEN',connection=c)
            for p in rows:
                if aware_datetime(p["maturity_at"]) > at:
                    continue
                c.execute("UPDATE paper_cauciones SET status='MATURED',settled_at=? WHERE paper_id=? AND status='OPEN'",
                          (at.isoformat(), p["paper_id"]))
                c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                          (at.isoformat(), "PRODUCTION_PAPER", "PAPER_CAUCION_MATURED", p["paper_id"],
                           f"Capital e interés neto acreditados en simulación; vencimiento contractual {p['maturity_at']}"))
                settled.append(p["paper_id"])
        return settled
