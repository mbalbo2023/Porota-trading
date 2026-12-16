"""Synthetic, offline analogues of the observed shared-risk rejections."""
from decimal import Decimal
import hashlib
import json
from zipfile import ZipFile

import pytest

from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
from rc6_performance.costs import paper_cost_contract
from scripts.rc6_family_risk import (
    Scenario, clock, compare, compare_lot, fund_book, minimum_lot, read_member,
)


DAY = "2026-12-15"
AT = DAY + "T13:30:00-03:00"
SCENARIO = Scenario(soft_stop_pct=Decimal("0.7"))


def request(key, when):
    return {"family": "FCI", "event_id": key + "-open", "lifecycle_id": FCI_PARKING_PREFIX + key,
            "occurred_at": when, "amount": "-1000", "from_state": None, "to_state": "SUBSCRIBE_REQUESTED"}


def observation(report):
    return {"state": "OBSERVED", "read_only": True, "orders_guard": "BLOCKED",
            "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION",
            "shadow_isolated": True, "source_sha": "a" * 40,
            "chunks": [{"query_only": True, "real_orders_sent": 0, "report": report,
                        "observed_at_utc": DAY + "T21:00:00Z"}]}


@pytest.fixture
def sample():
    fee = paper_cost_contract("ACCIONES", "ARS", AT, symbol="GGAL", market="BYMA",
                              settlement="A-24HS", market_data_channel="IOL_REST")
    lot = {"ask": "1000", "budget": "3500", "currency": "ARS", "emergency": "4",
           "exit": "READY", "factor": "1", "fee_digest": fee.diagnostic()["policy_sha256"],
           "full_rate": str(fee.linear_leg_rate(decision_at=AT)),
           "loss": "490", "market": "BYMA", "minimum": "1", "open": "3000",
           "reason": "NO_LOT_RIESGO", "remaining": "10", "settlement": "A-24HS",
           "soft_pct": "0.7", "step": "1", "stop": "980.196"}
    row = dict(id=1, art=AT, binding=True, inputs_agree=True, gate="BLOCKED", family="ACCIONES",
               symbol="GGAL", engine="SPOT", mode="SHADOW", passed=False, ratio="1.1", threshold="1.2",
               cash="4", book="1", per_position="8", total="10", size="0", risk="10", max_trade="1000", lot=lot)
    decisions = observation({"twenty": {"risks": [
        [1, DAY, "ACCIONES", "GGAL", "BLOCKED", "NO_LOT_RIESGO", "3000", ["3500", "3000", "490", "10"]]
    ]}})
    events = [request("older", "2026-12-14T11:00:00-03:00"),
              request("second", DAY + "T10:01:01-03:00"),
              request("third", DAY + "T10:01:02-03:00")]
    funds = [{"family": "FCI", "currency": "ARS", "ledger_state": "RECORDED_NATIVE_EVENTS",
              "lifecycle_id": x["lifecycle_id"]} for x in events]
    ledger = {"state": "COMPLETE", "coverage": {"all_retained_rows_read": True},
              "known_at": DAY + "T20:00:00Z", "release_sha": "a" * 40,
              "safety": {"mode": "PRODUCTION_PAPER", "native_real_orders_sent": 0},
              "specialized": {"futures": [], "family_lifecycles": funds, "family_events": events},
              "operations": [{"ledger_state": "RECONCILED", "opened_at": DAY + "T13:29:00-03:00",
                              "closed_at": DAY + "T14:15:00-03:00"}]}
    probe = observation({"causal": {"integrity": {}, "equity": [row]}})
    return probe, ledger, decisions, row


def test_sizing_reserves_both_fees_never_uses_a_discount_or_credits_a_future_close(sample):
    probe, ledger, decisions, row = sample
    quantity, risk, cash = minimum_lot(row, SCENARIO)
    assert quantity == 1 and risk == Decimal("35.78") and cash == Decimal("1008.07")
    report = compare(probe, ledger, decisions, SCENARIO)
    assert report["entry_authority"] is False and not report["real_routes_used"]
    actual, shared, both, raised, capped = report["sessions"][DAY].values()
    assert actual["limited_by_global"] == actual["limited_by_shared_emergency"] == 1
    assert [counts["peak_deferred_requests"] for counts in (actual, shared, both)] == [0, 1, 2]
    assert [counts["passed_sizing_and_exit"] for counts in (actual, shared, both)] == [0, 1, 1]
    assert all(counts["passed_all_observed"] == 0 for counts in (actual, shared, both))
    for counts in (raised, capped):
        assert counts["auto_cap_SPOT"] == 10
        assert counts["passed_sizing_and_exit"] == 1
        assert counts["peak_deferred_requests"] == 0
        assert counts["peak_positions"] == 4
    row.update(ratio="1.3", passed=True)
    assert compare(probe, ledger, decisions, SCENARIO)["sessions"][DAY]["one_shared_unit"]["passed_all_observed"] == 1


def test_realized_losses_and_all_prior_funds_remain_reserved(sample):
    _, ledger, _, row = sample
    events = ledger["specialized"]["family_events"]
    snapshot = {"events": events, "positions": []}
    result = compare_lot(row, snapshot, SCENARIO, 1)
    assert Decimal(result["risk_remaining_before"]) == 3500 - 490 - 2000
    assert Decimal(result["principal_not_committed"]) == 1000
    for event in events:
        event["occurred_at"] = event["occurred_at"].replace(DAY, "2026-12-14")
    events.sort(key=lambda event: event["occurred_at"])
    assert compare_lot(row, snapshot, SCENARIO, 2)["constraints"] == ["global"]


@pytest.mark.parametrize("key, value, cause", [
    ("book", "0", "liquidity"), ("cash", "0", "cash"), ("max_trade", "12", "per_trade"),
    ("per_position", "0", "per_position"), ("total", "0", "historical_total"),
    ("total", "2", "total_with_fci_principal"),
])
def test_deferring_fci_does_not_override_other_constraints(sample, key, value, cause):
    probe, ledger, decisions, row = sample
    row[key] = value
    counts = compare(probe, ledger, decisions, SCENARIO)["sessions"][DAY]["one_shared_unit"]
    assert counts["passed_sizing"] == 0 and counts["limited_by_" + cause] == 1


def test_unverified_exit_is_not_a_confirmed_veto_or_an_eligible_entry(sample):
    probe, ledger, decisions, row = sample
    row["lot"].pop("exit")
    counts = compare(probe, ledger, decisions, SCENARIO)["sessions"][DAY]["one_shared_unit"]
    assert counts["passed_sizing"] == 1 and counts["passed_sizing_and_exit"] == 0
    assert counts["exit_unverified"] == 1 and counts["exit_blocked"] == 0


def test_only_confirmed_payment_releases_the_fci(sample):
    _, ledger, _, _ = sample
    events = ledger["specialized"]["family_events"]
    prior = "SUBSCRIBE_REQUESTED"
    for i, state in enumerate(("PENDING", "NAV_APPLIED", "SETTLED", "REDEEM_REQUESTED", "REDEEMED")):
        events.append(dict(events[0], event_id=str(i), from_state=prior, to_state=state,
                           amount="1010" if state == "REDEEMED" else "0",
                           occurred_at=DAY + f"T13:{27+i}:00-03:00"))
        prior = state
    held, _ = fund_book(events, clock(AT), SCENARIO, 0)
    assert held[FCI_PARKING_PREFIX + "older"] == 1000
    later = clock(DAY + "T13:31:00-03:00")
    assert FCI_PARKING_PREFIX + "older" not in fund_book(events, later, SCENARIO, 0)[0]
    with pytest.raises(ValueError, match="FCI_EVENT_ORDER"):
        fund_book(events + [events[-1]], later, SCENARIO, 0)


@pytest.mark.parametrize("change, code", [
    (lambda p, l, d, r: r["lot"].update(stop="980"), "STOP_CHANGED"),
    (lambda p, l, d, r: r["lot"].update(fee_digest="0" * 64), "FEE_CHANGED"),
    (lambda p, l, d, r: r.update(passed=True), "ECONOMICS_CHANGED"),
    (lambda p, l, d, r: r.update(symbol="OTHER"), "INVALID_MATCH"),
    (lambda p, l, d, r: r.pop("lot"), "UNVERIFIED_REJECTION"),
    (lambda p, l, d, r: r["lot"].update(remaining="99"), "RISK_CHANGED"),
    (lambda p, l, d, r: d["chunks"][0]["report"]["twenty"]["risks"].clear(), "INCONSISTENT_CENSUS"),
    (lambda p, l, d, r: l["safety"].update(native_real_orders_sent=1), "UNVERIFIED_RECEIPTS"),
    (lambda p, l, d, r: l["operations"][0].update(ledger_state="PARTIAL"), "UNRECONCILED_POSITIONS"),
    (lambda p, l, d, r: l["specialized"]["family_lifecycles"][0].update(lifecycle_id="manual"), "UNMODELED_FUND_BOOK"),
    (lambda p, l, d, r: p.update(orders_guard="UNKNOWN"), "UNVERIFIED_PROBE"),
    (lambda p, l, d, r: l["specialized"]["family_events"][0].update(amount="-900"), "PRINCIPAL_MISMATCH"),
])
def test_replay_rejects_unbound_or_modified_inputs(sample, change, code):
    change(*sample)
    with pytest.raises(ValueError, match=code):
        compare(*sample[:3], SCENARIO)


def test_read_member_rejects_zip_digest_mismatch(tmp_path):
    path = tmp_path / "evidence.zip"
    with ZipFile(path, "w") as z:
        z.writestr("inspect.json", json.dumps({"mode": "SHADOW"}))
    checked = (path, hashlib.sha256(path.read_bytes()).hexdigest())
    assert read_member(checked, "inspect.json") == {"mode": "SHADOW"}
    with pytest.raises(ValueError, match="ARTIFACT_DIGEST"):
        read_member((path, "0" * 64), "inspect.json")


@pytest.mark.parametrize("engine, old, new, stop, trade", [
    ("SPOT", 8, 10, "980.196", "1000"),
    ("SCALPING", 15, 20, "992.1984", "500"),
])
def test_higher_soft_budget_derives_auto_cap_without_expanding_per_trade(sample, engine, old, new, stop, trade):
    _, ledger, _, row = sample
    row.update(engine=engine, max_trade=trade)
    row["lot"].update(emergency=str(old), stop=stop, soft_pct="1.5", budget="7500", open="7000")
    events = [request(str(i), f"2026-12-{14 if i < 4 else 15}T10:01:0{i}-03:00") for i in range(7)]
    position = ledger["operations"][0]
    books = {"events": events, "positions": [(clock(position["opened_at"]), clock(position["closed_at"]))]}

    actual = compare_lot(row, books, Scenario(), 0)
    raised = compare_lot(row, books, Scenario(), 0, raised=True)
    protected = compare_lot(row, books, Scenario(), 0, raised=True, limit_funds=True)
    assert [v["cap"] for v in (actual, raised, protected)] == [old, new, new]
    assert actual["open_count"] == raised["open_count"] == 8
    assert "global" in actual["constraints"]
    assert ("shared_emergency" in actual["constraints"]) == (engine == "SPOT")
    assert raised["constraints"] == protected["constraints"] == []
    assert Decimal(raised["risk_remaining_before"]) == 10000 - 7000 - 490
    # Exactly 50% of 2% is allowed, even with carry. Never sell prior funds.
    assert protected["open_count"] == 6 and protected["deferred"] == 2
    assert Decimal(protected["risk_remaining_before"]) == 10000 - 5000 - 490

    events[0].update(amount="-1000.01")
    row["lot"].update(open="7000.01", remaining="9.99")
    row.update(risk="9.99", max_trade="12")
    extra_cent = compare_lot(row, books, Scenario(), 0, raised=True, limit_funds=True)
    assert extra_cent["deferred"] == 3 and extra_cent["constraints"] == ["per_trade"]
    assert Decimal(extra_cent["risk_remaining_before"]) == Decimal("5509.99")
    assert extra_cent["min_risk"] == actual["min_risk"]


def test_fci_overhang_above_new_cap_stays_on_the_books(sample):
    _, _, _, row = sample
    events = [request("earlier", "2026-12-14T11:00:00-03:00"), request("new", DAY + "T12:00:00-03:00")]
    events[0]["amount"] = "-6000"
    row["lot"].update(emergency="8", soft_pct="1.5", budget="7500", open="7000")
    result = compare_lot(row, {"events": events, "positions": []}, Scenario(), 0,
                         raised=True, limit_funds=True)
    assert result["funds_over_limit"] and result["deferred"] == result["open_count"] == 1
    assert Decimal(result["risk_remaining_before"]) == 10000 - 6000 - 490


def test_auto_and_hard_stop_evidence_must_agree(sample):
    _, _, _, row = sample
    with pytest.raises(ValueError, match="SCENARIO_POLICY"):
        compare_lot(row, {}, Scenario(soft_stop_pct=Decimal("0.7"), hard_stop_pct=Decimal("2")),
                    0, raised=True)
    row["lot"]["emergency"] = "2"
    with pytest.raises(ValueError, match="AUTO_CAP_MISMATCH"):
        compare_lot(row, {"positions": [], "events": []}, SCENARIO, 0, raised=True)
