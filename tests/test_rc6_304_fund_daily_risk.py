"""Native PAPER redemptions must use the same opening value as daily equity."""
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from be_paper_engine import PaperBroker, PaperStore
from cg_paper_workspace import identity_from_connection
from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
from rc6_fund_nav_history import observed_iol_redemption_terms
import rc6_fund_paper_runtime as funds
from rc6_paper_family_lifecycle import PaperFundTerms, fund_risk_snapshot, fund_subscription_detail


OPEN = "2026-12-09T13:00:00-03:00"
ALLOCATED = "2026-12-10T10:00:00-03:00"
PRIOR = "2026-12-11T11:00:00-03:00"
REQUESTED = "2026-12-14T11:00:00-03:00"
PAID = "2026-12-14T19:20:00-03:00"
NEXT_OPEN = "2026-12-15T10:00:00-03:00"


class FundFixtureBook(PaperStore):
    """Real WAL ledger; the fixture retains only its own seed/read connection.

    Production ``connect()`` returns a fresh owned handle. Reusing a single
    in-memory handle would let a correctly closed risk preview destroy the
    entire fixture, concealing the production ownership contract.
    """
    def __init__(self, path):
        super().__init__(str(path))
        self.db = self.connect()


def seed(book, symbol, prior, payout, *, intraday="9.91", mark_at=REQUESTED):
    """Synthetic ARS 1,000 subscription for exactly 100 units."""
    db = book.db
    policy = funds.NATIVE_PAPER_POLICY
    key = funds.PREFIX + OPEN[:10] + ":" + symbol
    entry = dict(schema=funds.NATIVE_SCHEMA, symbol=symbol, currency="ARS", market="BCBA",
                 dataset_id=identity_from_connection(db)["dataset_id"], real_routes_used=[],
                 paper_policy=policy, paper_policy_sha256=funds.digest(policy),
                 redemption_terms=observed_iol_redemption_terms(symbol, "ARS", OPEN))
    terms = PaperFundTerms(symbol, "FCI", "ARS", "BCBA", "INMEDIATA", "IOL_NATIVE_SYMBOL_PAPER_V2",
                           paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT",
                           paper_subscription_min=policy["subscription_min_ars"],
                           paper_amount_unit=policy["subscription_amount_unit_ars"])

    def mark(day, price):
        return dict(valuation_date=day, nav=price, provider_bar_at=day + "T19:06:00-03:00",
                    known_at=day + "T19:08:00-03:00", reference="a"*64 + ":" + symbol + ":" + day)

    initial = mark(OPEN[:10], "10")
    allocation = funds._native_allocation(Decimal(1000), initial, policy)
    events = [(OPEN, "SUBSCRIBE_REQUESTED", "-1000",
               dict(fund_subscription_detail(terms, Decimal(1000)), fci_entry_v1=entry))]

    def add(at, state, amount="0", **detail):
        events.append((at, state, amount, funds._native_event_detail(entry, **detail)))

    add(ALLOCATED, "PENDING")
    add(ALLOCATED, "NAV_APPLIED", mark=initial)
    add(ALLOCATED, "SETTLED", mark=initial, **allocation)
    if prior is not None:
        add(PRIOR, "NAV_MARKED", mark=mark("2026-12-10", prior))
    add(mark_at, "NAV_MARKED", mark=mark("2026-12-11", intraday))
    if payout is not None:
        payment = {0: PAID, 1: NEXT_OPEN}[entry["redemption_terms"]["business_days"]]
        add(REQUESTED, "REDEEM_REQUESTED", units=allocation["units"], due_date=payment[:10])
        add(payment, "REDEEMED", str(Decimal(payout) * 100), mark=mark(REQUESTED[:10], payout),
            units=allocation["units"], redemption_fee_ars="0", rounding_cash_ars="0", due_date=payment[:10])
    with db:
        db.execute("INSERT INTO paper_family_lifecycle VALUES(?, 'FCI', ?, 'ARS', ?, ?, ?, '{}')",
                   (key, symbol, events[-1][1], events[-1][0], str(sum(Decimal(e[2]) for e in events))))
        previous = None
        for i, (at, state, amount, detail) in enumerate(events):
            db.execute("INSERT INTO paper_family_lifecycle_events VALUES(?, ?, 'FCI', ?, ?, ?, ?, ?)",
                       (key + ":" + str(i), key, previous, state, amount, at, json.dumps(detail)))
            previous = state


class TestFundDailyRisk(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.book = FundFixtureBook(Path(directory.name) / "funds.db")
        self.addCleanup(self.book.db.close)
        self.broker = PaperBroker(self.book, daily_loss_pct="2.5", daily_soft_stop_pct="2")

    def test_paid_loss_matches_daily_mark_without_rewriting_cash_or_history(self):
        # Same prices as test_classic_treasury_reviews_daily_without_churning_or_anticipating_the_nav.
        seed(self.book, "PRCPPEB", "10.07", "9.93")
        before = "2026-12-14T19:19:59.999999-03:00"
        original_events = [tuple(row) for row in self.book.db.execute(
            "SELECT * FROM paper_family_lifecycle_events ORDER BY rowid")]
        preview = portfolio_capacity(self.broker, "ARS", before)
        # The known 10.07 opening NAV is 1007 on the same daily basis;
        # today's 9.91 mark and a requested redemption cannot release it.
        self.assertEqual(preview.baseline_equity, 1000007)
        self.assertEqual((preview.open_stop_risk, preview.realized_loss_consumed), (1007, 0))
        self.assertEqual(self.broker._cash(before, "ARS"), 999000)
        after = fund_risk_snapshot(self.book, "ARS", PAID, connection=self.book.db)
        self.assertEqual((after["cash_effect"], after["realized"]), (-7, -7))
        self.assertEqual(self.broker._cash(PAID, "ARS"), 999993)
        for broker in (self.broker, PaperBroker(self.book, daily_loss_pct="2.5", daily_soft_stop_pct="2")):
            row = broker.daily_risk.evaluate(PAID)["ARS"]
            self.assertEqual(Decimal(row["daily_pnl"]), -14)
            risk = portfolio_capacity(broker, "ARS", PAID)
            self.assertEqual((risk.open_stop_risk, risk.realized_loss_consumed), (0, 14))
            self.assertEqual(risk.remaining_before_candidate, risk.soft_stop_budget - 14)
        self.assertEqual(portfolio_capacity(self.broker, "ARS", NEXT_OPEN).realized_loss_consumed, 0)
        self.assertEqual(self.book.db.execute(
            "SELECT count(*) FROM paper_family_lifecycle_events WHERE to_state='REDEEMED'").fetchone()[0], 1)
        self.assertEqual([tuple(row) for row in self.book.db.execute(
            "SELECT * FROM paper_family_lifecycle_events ORDER BY rowid")], original_events)
        self.assertEqual(self.book.db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0], 0)

    def test_daily_losing_fund_is_not_offset_by_a_winning_fund(self):
        seed(self.book, "PRCPPEB", "10.40", "10.20")
        seed(self.book, "ADRDOLA", "10.00", "10.50")
        row = self.broker.daily_risk.evaluate(PAID)["ARS"]
        self.assertEqual(Decimal(row["daily_pnl"]), 30)
        risk = portfolio_capacity(self.broker, "ARS", PAID)
        self.assertEqual(risk.realized_loss_consumed, 20)
        self.assertFalse(portfolio_capacity(self.broker, "ARS", PAID,
                                            candidate_risk=risk.soft_stop_budget - 19).admitted)

    def test_recovery_of_an_older_loss_does_not_consume_today_or_latch(self):
        seed(self.book, "PRCPPEB", "9.60", "9.80")
        broker = PaperBroker(self.book, initial_cash="2500", daily_loss_pct="0.5")
        row = broker.daily_risk.evaluate(PAID)["ARS"]
        self.assertEqual(Decimal(row["daily_pnl"]), 20)
        self.assertEqual(row["state"], "READY")
        self.assertEqual(portfolio_capacity(broker, "ARS", PAID).realized_loss_consumed, 0)

    def test_realized_gap_latches_even_when_an_open_fund_recovers(self):
        seed(self.book, "PRCPPEB", "10.40", "10.20")
        seed(self.book, "ADRDOLA", "10", None, intraday="10.50")
        broker = PaperBroker(self.book, initial_cash="2500", daily_loss_pct="0.5")
        row = broker.daily_risk.evaluate(PAID)["ARS"]
        self.assertEqual(Decimal(row["daily_pnl"]), 30)
        self.assertEqual(row["state"], "LATCHED")
        self.assertEqual(broker.daily_risk.evaluate(PAID)["ARS"]["latched_at"], row["latched_at"])

    def test_intraday_mark_does_not_change_opening_basis(self):
        seed(self.book, "PRCPPEB", None, "9.93")
        self.assertEqual(portfolio_capacity(self.broker, "ARS", PAID).realized_loss_consumed, 7)

    def test_mark_at_art_midnight_is_not_in_opening_equity(self):
        seed(self.book, "PRCPPEB", "10.07", "9.93", mark_at="2026-12-14T03:00:00+00:00")
        risk = portfolio_capacity(self.broker, "ARS", "2026-12-15T01:00:00+00:00")
        self.assertEqual((risk.baseline_equity, risk.realized_loss_consumed), (1000007, 14))

    def test_next_day_payment_uses_value_while_redeeming(self):
        seed(self.book, "ADBAICA", "10.07", "9.93")
        original_events = [tuple(row) for row in self.book.db.execute(
            "SELECT * FROM paper_family_lifecycle_events ORDER BY rowid")]
        before = portfolio_capacity(self.broker, "ARS", PAID)
        # Pending T+1 redemption is still an unpaid lot. Retain the 1007
        # opening-day reserve and unchanged cash even after the 991 mark.
        self.assertEqual(before.baseline_equity, 1000007)
        self.assertEqual((before.open_stop_risk, before.realized_loss_consumed), (1007, 0))
        self.assertEqual(self.broker._cash(PAID, "ARS"), 999000)
        # The 991 mark was recorded before the payment day. Paying 993 recovers 2.
        after = portfolio_capacity(self.broker, "ARS", NEXT_OPEN)
        self.assertEqual((after.baseline_equity, after.open_stop_risk, after.realized_loss_consumed), (999991, 0, 0))
        self.assertEqual(Decimal(self.broker.daily_risk.evaluate(NEXT_OPEN)["ARS"]["daily_pnl"]), 2)
        self.assertEqual(self.broker._cash(NEXT_OPEN, "ARS"), 999993)
        self.assertEqual([tuple(row) for row in self.book.db.execute(
            "SELECT * FROM paper_family_lifecycle_events ORDER BY rowid")], original_events)
        self.assertEqual(self.book.db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0], 0)
