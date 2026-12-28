"""A next-session exact NAV retry must settle the original PAPER liability once."""
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from cg_paper_workspace import runtime_store
from rc6_fund_nav_history import SAME_DAY_NAV_CONFLICT, frozen_native_assets, observed_iol_redemption_terms
import rc6_fund_paper_runtime as funds
from rc6_iol_family_reference import cash_reference_priority, fund_daily_read_due
import rc6_paper_family_lifecycle as lifecycle
from tests import test_rc6_iol_migration_offhost as migration
from tests.test_rc6_iol_native_fund_history import bar, setup_collector


iol_gateway = migration.iol_gateway

SYMBOL = "ADRDOLA"
OPEN = datetime.fromisoformat("2026-12-15T10:03:45-03:00")
DAY = OPEN.date().isoformat()
FIRST = datetime.fromisoformat("2026-12-16T09:58:06.113588-03:00")
RETRY = FIRST + timedelta(hours=1)
KEY = funds.PREFIX + DAY + ":" + SYMBOL


def _subscribe(store, description):
    """Seed only the existing commitment. The worker owns every subsequent transition."""
    policy = funds.NATIVE_PAPER_POLICY
    terms = lifecycle.PaperFundTerms(
        SYMBOL, "FCI", "ARS", "BCBA", "INMEDIATA", "IOL_NATIVE_SYMBOL_PAPER_V2",
        paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT",
        paper_subscription_min=policy["subscription_min_ars"],
        paper_amount_unit=policy["subscription_amount_unit_ars"])
    with store.connect() as db:
        entry = dict(schema=funds.NATIVE_SCHEMA, symbol=SYMBOL, description=description,
                     market="BCBA", currency="ARS", real_routes_used=[],
                     dataset_id=funds.identity_from_connection(db)["dataset_id"],
                     paper_policy=policy, paper_policy_sha256=funds.digest(policy),
                     redemption_terms=observed_iol_redemption_terms(SYMBOL, "ARS", OPEN))
        detail = lifecycle.fund_subscription_detail(terms, Decimal("1810.41"))
        db.execute("""INSERT INTO paper_family_lifecycle
            (lifecycle_id,family,instrument,currency,state,updated_at,ledger_total)
            VALUES(?,'FCI',?,'ARS','SUBSCRIBE_REQUESTED',?,'-1810.41')""", (KEY, SYMBOL, OPEN.isoformat()))
        db.execute("""INSERT INTO paper_family_lifecycle_events
            (event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
            VALUES('opening',?,'FCI','SUBSCRIBE_REQUESTED','-1810.41',?,?)""",
            (KEY, OPEN.isoformat(), json.dumps(dict(detail, fci_entry_v1=entry))))
        assert funds.validate_native_lifecycle(db, KEY, OPEN)["state"] == "SUBSCRIBE_REQUESTED"


@pytest.mark.parametrize("closes,settles", [
    ([(14, "10.03")], False),
    ([(15, "10.03"), (16, "10.04")], False),
    ([(15, "10.03")], True),
], ids=["before-floor", "conflicting-closes", "exact-close"])
def test_conflicting_preliminary_nav_retries_on_the_original_day(
        tmp_path, monkeypatch, iol_gateway, closes, settles):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    monkeypatch.setenv("PAPER_FCI_TREASURY_POLICY", "ARS_CLASSIC_T0_REVIEW_V1")
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000000")
    monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "0.50")
    monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", "2.0")
    monkeypatch.setattr(funds.operator, "OPERATOR_DIR_RUNTIME", tmp_path / "operator")
    store = runtime_store(path)
    lifecycle.init_schema(store)
    wire, args, collect = setup_collector(iol_gateway, tmp_path, SYMBOL, path)
    description = frozen_native_assets()[SYMBOL]["description"]
    wire.responses[SYMBOL]["name"] = description
    wire.responses["bars"] = dict(args, total_bars=1, bars=[bar(OPEN.replace(day=14, hour=19), "10")])
    prior = collect(OPEN, funds_only=True)["fci_nav_histories"][SYMBOL]["marks"]
    assert set(prior) == {"2026-12-14"}
    _subscribe(store, description)

    def worker(at):
        monkeypatch.setattr(lifecycle, "_now", lambda: at.isoformat())
        return funds.run_tick(runtime_store(path), at)

    def check_hold(at):
        result = worker(at)
        assert (result["state"], result["code"]) == ("HOLD", SAME_DAY_NAV_CONFLICT)
        assert result["instrument_results"][0]["obligation_nav"] == "CONFLICT"
        with store.connect() as db:
            assert funds.validate_native_lifecycle(db, KEY, at)["state"] == "SUBSCRIBE_REQUESTED"
            assert db.execute("SELECT count(*) FROM paper_family_lifecycle_events").fetchone()[0] == 1
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

    preliminary = [bar(OPEN.replace(hour=h), price) for h, price in
                   ((11, "10.01"), (12, "10.02"), (17, "10.02"))]
    iol_gateway[3](86400)
    wire.responses["bars"] = dict(args, total_bars=3, bars=preliminary)
    failed = collect(FIRST, funds_only=True, pending_only=True)
    assert failed["fci_nav_histories"][SYMBOL]["marks"] == prior
    assert failed["fci_nav_reads"][SYMBOL]["requested_valuation_date"] == DAY
    check_hold(FIRST)
    plan = fund_daily_read_due(root=tmp_path, db_path=str(path), pending_only=True,
                               now=RETRY - timedelta(microseconds=1))
    assert not plan["due"] and datetime.fromisoformat(plan["retry_not_before"]) == RETRY
    assert cash_reference_priority(root=tmp_path, db_path=str(path), now=RETRY)

    # The ordinary open-session collector sees padding from the 16th too.
    rows = preliminary + [bar(OPEN.replace(hour=18, minute=m, second=0), p) for m, p in closes]
    rows.append(bar(FIRST.replace(microsecond=0), "99"))
    wire.responses["bars"] = dict(args, total_bars=len(rows), bars=rows)
    iol_gateway[3](3600)
    retried = collect(RETRY)
    history = retried["fci_nav_histories"][SYMBOL]
    assert wire.calls.count("bars") == 3
    assert retried["fci_nav_reads"][SYMBOL]["requested_valuation_date"] == DAY
    if not settles:
        assert history["marks"] == prior
        check_hold(RETRY)
        return

    assert history["requested_from"] == history["requested_to"] == DAY
    assert history["response_selection"]["outside_dates"] == {"2026-12-16": 1}
    assert len(history["provisional_provider_clocks"]) == 3
    assert history["marks"]["2026-12-14"] == prior["2026-12-14"]
    mark = history["marks"][DAY]
    assert mark["nav"] == "10.03" and mark["known_at"] == RETRY.isoformat()
    assert datetime.fromisoformat(mark["provider_bar_at"]) == OPEN.replace(hour=18, minute=15, second=0)
    assert worker(RETRY)["state"] == "SETTLED"
    replay = RETRY + timedelta(seconds=1)
    assert worker(replay)["code"] == "FCI_TREASURY_KEEP_LIQUID"
    with store.connect() as db:
        events = db.execute("""SELECT to_state,amount,detail_json FROM paper_family_lifecycle_events
                               WHERE lifecycle_id=? ORDER BY rowid""", (KEY,)).fetchall()
        assert [e[0] for e in events] == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED"]
        assert json.loads(events[2][2])["mark"] == mark
        assert sum(Decimal(e[1]) for e in events) == Decimal("-1810.41")
        assert funds.validate_native_lifecycle(db, KEY, replay)["mark"] == mark
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
