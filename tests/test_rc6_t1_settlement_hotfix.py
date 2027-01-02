import json
import os
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from be_paper_engine import D, PaperBroker, PaperStore, Quote
from bt_caucion_paper import pending_proceeds
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors
from cf_sale_settlement import (
    conservative_unconfirmed_availability,
    modeled_sale_settlement,
    modeled_sale_settlement_date,
    t1_full_date_release_enabled,
    validated_sale_settlement,
)


def quote(at, *, price="100", settlement="A-24HS", bid_size="1000", ask_size="1000"):
    price = D(price)
    return Quote(
        symbol="GGAL",
        asset_class="ACCIONES",
        settlement=settlement,
        last=price,
        bid=price - D("0.10"),
        ask=price + D("0.10"),
        bid_size=D(bid_size),
        ask_size=D(ask_size),
        observed_at=at,
        currency="ARS",
        market="BYMA",
        metadata_source="TEST_FIXTURE",
        book_at=at,
        trade_at=at,
        last_kind="TRADE",
    )


def closed_t1_broker(tmp_path, opened_at, closed_at):
    broker = PaperBroker(
        PaperStore(str(tmp_path / (opened_at[:10] + ".db"))),
        initial_cash="10000",
        daily_loss_pct="100",
    )
    opening = quote(opened_at, price="100")
    opened, reason, _ = broker._open(opening, D("0.8"), {})
    assert opened, reason
    position = broker.store.open_positions()[0]
    closing = quote(closed_at, price="110", bid_size="10000", ask_size="10000")
    assert broker._close(position, closing, "TEST_T1")
    with broker.store.connect() as c:
        receipt = dict(c.execute("SELECT * FROM paper_sale_receivables").fetchone())
    assert receipt["available_at"] is None
    assert receipt["basis"] == "PENDING_CONFIRMATION"
    return broker, receipt


def test_t1_policy_is_fail_closed_by_default_and_ambiguous(monkeypatch):
    monkeypatch.delenv("PAPER_T1_FULL_DATE_RELEASE", raising=False)
    assert t1_full_date_release_enabled() is False
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "garbage")
    assert t1_full_date_release_enabled() is False
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    assert t1_full_date_release_enabled() is True
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "false")
    assert t1_full_date_release_enabled() is False


def test_t1_date_and_boundary_do_not_invent_broker_hour(monkeypatch):
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    traded = "2026-09-03T16:10:56+00:00"  # jueves 13:10 AR
    assert modeled_sale_settlement_date("A-24HS", traded) == "2026-09-04"
    assert modeled_sale_settlement("A-24HS", traded) is None
    boundary = conservative_unconfirmed_availability("A-24HS", traded)
    assert boundary.isoformat() == "2026-09-05T00:00:00-03:00"
    assert validated_sale_settlement("A-24HS", traded, None, "PENDING_CONFIRMATION") == boundary


def test_t1_weekend_and_byma_holiday_are_respected(monkeypatch):
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    # Viernes 04/09 -> T+1 BYMA lunes 07/09; se libera recién martes 08/09 00:00 AR.
    friday = "2026-09-04T16:00:00+00:00"
    assert modeled_sale_settlement_date("T+1", friday) == "2026-09-07"
    assert conservative_unconfirmed_availability("T+1", friday).isoformat() == "2026-09-08T00:00:00-03:00"
    # Viernes 09/10 -> lunes 12/10 es no operativo BYMA; T+1 pasa al martes 13/10.
    before_holiday = "2026-10-09T16:00:00+00:00"
    assert modeled_sale_settlement_date("A-24HS", before_holiday) == "2026-10-13"
    assert conservative_unconfirmed_availability("A-24HS", before_holiday).isoformat() == "2026-10-14T00:00:00-03:00"


def test_pending_receivable_releases_only_after_full_t1_date(tmp_path, monkeypatch, reviewed_spot_sectors):
    broker, receipt = closed_t1_broker(
        tmp_path,
        "2026-09-03T15:00:00+00:00",
        "2026-09-03T16:00:00+00:00",
    )
    amount = D(receipt["net_proceeds"])

    # Kill-switch/default histórico: nada se libera sin autoridad explícita.
    monkeypatch.delenv("PAPER_T1_FULL_DATE_RELEASE", raising=False)
    assert pending_proceeds(broker.store, "2026-09-07T13:30:00+00:00") == amount

    # Hotfix PAPER: la venta del jueves ya superó íntegramente su viernes T+1.
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    assert pending_proceeds(broker.store, "2026-09-04T23:59:59-03:00") == amount
    assert pending_proceeds(broker.store, "2026-09-05T00:00:00-03:00") == 0
    closed = broker.store.recent_closed()[0]
    assert broker._cash(as_of="2026-09-07T13:30:00+00:00") == D("10000") + D(closed["net_pnl"])


def test_sale_on_friday_stays_pending_through_monday_settlement_day(tmp_path, monkeypatch, reviewed_spot_sectors):
    broker, receipt = closed_t1_broker(
        tmp_path,
        "2026-09-04T15:00:00+00:00",
        "2026-09-04T16:00:00+00:00",
    )
    amount = D(receipt["net_proceeds"])
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    # Labor Day de EE.UU. no cierra BYMA: lunes 07/09 es T+1 local, pero no liberamos intradía.
    assert pending_proceeds(broker.store, "2026-09-07T20:59:59+00:00") == amount
    assert pending_proceeds(broker.store, "2026-09-08T02:59:59+00:00") == amount
    assert pending_proceeds(broker.store, "2026-09-08T03:00:00+00:00") == 0


def test_pending_confirmation_never_accepts_fabricated_available_at(monkeypatch):
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    with pytest.raises(ValueError, match="acreditación no confirmada"):
        validated_sale_settlement(
            "A-24HS",
            "2026-09-03T16:00:00+00:00",
            "2026-09-04T12:00:00-03:00",
            "PENDING_CONFIRMATION",
        )


def test_unknown_settlement_remains_blocked(monkeypatch):
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    traded = "2026-09-03T16:00:00+00:00"
    assert modeled_sale_settlement_date("PLAZO-DESCONOCIDO", traded) is None
    assert modeled_sale_settlement("PLAZO-DESCONOCIDO", traded) is None
    assert validated_sale_settlement("PLAZO-DESCONOCIDO", traded, None, "PENDING_CONFIRMATION") is None


def test_ci_is_unchanged_by_hotfix(monkeypatch):
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    traded = "2026-09-03T16:00:00+00:00"
    assert modeled_sale_settlement("CI", traded) == "2026-09-03T13:00:00-03:00"


def test_observer_runtime_explicitly_enables_t1_policy(tmp_path, monkeypatch):
    import porota_mode_manager as manager

    monkeypatch.setattr(manager, "DATA", tmp_path)
    (tmp_path / "diagnosticos").mkdir()
    from scripts.porota_rootless_host import runtime_environments

    with pytest.raises(SystemExit) as retired:
        manager.observer_runtime_env()
    assert retired.value.code == 79
    assert not list((tmp_path / "diagnosticos").iterdir())
    observer, dashboard = runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "fixture-not-real"},
                                               "a"*40, "b"*40)
    assert observer["PAPER_T1_FULL_DATE_RELEASE"] == dashboard["PAPER_T1_FULL_DATE_RELEASE"] == "true"
    assert observer["POROTA_RC6_MARKET_PROVIDER"] == "IOL_REST"
    assert observer["REAL_ORDER_CAPABILITY"] == "BLOCKED"


def _archived_mep_catalog_quote(monkeypatch, fixed_normal_day):
    """Reloj US/BYMA explícito sin sustituir la admisión real PAPER."""
    import bf_production_paper_observer as observer
    import bu_instrument_catalog as catalog

    from am_us_equity_calendar_rc6 import cedear_opening_gate
    assert cedear_opening_gate("CEDEARS", fixed_normal_day)[0]
    real_terms = catalog.quote_terms
    real_block = catalog.rc6_underlying_opening_block
    assert real_block("AAPLD", "CEDEARS", fixed_normal_day) == ""
    fresh_at = fixed_normal_day.isoformat()
    monkeypatch.setattr(observer, "now_iso", lambda: fresh_at)
    monkeypatch.setattr(catalog, "quote_terms",
                        lambda record, *, now=None, **kwargs: real_terms(record, now=now or fixed_normal_day, **kwargs))
    monkeypatch.setattr(catalog, "rc6_underlying_opening_block",
                        lambda ticker, kind, now=None: real_block(ticker, kind, now or fixed_normal_day))

    records = json.loads((ROOT / "tests/fixtures/ppi_catalog_20260827.json").read_text())["records"]
    raw = next(r for r in records if r["ticker"] == "AAPLD")

    def paper_quote(metadata):
        return observer.normalize_quote(
            "AAPLD", "CEDEARS", "INMEDIATA",
            {"price": 100, "date": fresh_at},
            {"bid": 99, "ask": 100, "bidsize": 10000, "asksize": 10000,
             "date": fresh_at},
            metadata=metadata,
        )

    # Request-only legacy fixture is NOT provider settlement attestation.
    unbound = catalog.normalize_record(raw, "INMEDIATA", fresh_at, "fixture-unbound")
    assert paper_quote(unbound).opening_block_reason == "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"

    # Positive USD_MEP fixture explicitly synthesizes the native five-key.
    attested = catalog.normalize_record({**raw, "settlement": "INMEDIATA"},
                                        "INMEDIATA", fresh_at, "fixture-raw-five-key")
    assert attested["settlement_source"] == "PPI_FIELD"
    q = paper_quote(attested)
    assert q.currency == "USD_MEP" and q.contract.currency == "USD_MEP"
    assert q.observed_at == q.book_at == q.trade_at == fresh_at
    return q


def test_mep_catalog_funding_isolated_from_labor_day_policy(tmp_path, monkeypatch):
    """Valida USD_MEP sin debilitar ni depender del bloqueo CEDEAR del 07/09."""
    from rc6_operational_market_profile import current_source_scope

    # Replay PPI histórico únicamente, anterior al corte IOL de 26/12.
    fixed_normal_day = datetime.fromisoformat("2026-12-23T15:00:00-03:00")
    assert not current_source_scope(fixed_normal_day)
    q = _archived_mep_catalog_quote(monkeypatch, fixed_normal_day)
    assert not q.opening_block_reason
    funded = PaperBroker(
        PaperStore(str(tmp_path / "funded-mep-fresh-book.db")),
        initial_cash_by_currency={"USD_MEP": "10000"},
        daily_loss_pct="100",
    )
    opened, reason, _ = funded._open(q, D("0.8"), {})
    assert opened, reason
    assert funded.store.open_positions()[0]["currency"] == "USD_MEP"
    # Consultamos el mismo corte causal que el motor usa para el fill.
    assert funded._cash(currency="USD_MEP", as_of=q.observed_at) < D("10000")
    assert funded._cash(currency="ARS", as_of=q.observed_at) == D("1000000")
    assert funded._cash(currency="USD", as_of=q.observed_at) == D("0")


def test_mep_archived_catalog_after_cutover_cannot_open_even_with_funding(tmp_path, monkeypatch):
    from rc6_operational_market_profile import current_source_scope

    fixed_normal_day = datetime.fromisoformat("2026-12-30T15:00:00-03:00")
    assert current_source_scope(fixed_normal_day)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    q = _archived_mep_catalog_quote(monkeypatch, fixed_normal_day)
    assert q.opening_block_reason == "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED"
    assert q.metadata_source is None
    store = PaperStore(str(tmp_path / "funded-current-mep.db"))
    funded = PaperBroker(store, initial_cash_by_currency={"USD_MEP": "10000"},
                         daily_loss_pct="100")
    currencies = ("ARS", "USD", "USD_MEP", "USD_CCL")
    before = {c: funded._cash(currency=c, as_of=q.observed_at) for c in currencies}
    assert before == {"ARS": D("1000000"), "USD": D("0"),
                      "USD_MEP": D("10000"), "USD_CCL": D("0")}
    opened, reason, _ = funded._open(q, D("0.8"), {})
    assert not opened and reason == q.opening_block_reason
    assert not store.open_positions()
    assert {c: funded._cash(currency=c, as_of=q.observed_at) for c in currencies} == before
