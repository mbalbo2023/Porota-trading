from datetime import datetime
from decimal import Decimal
from copy import deepcopy
import pytest
from caucion_ask_counterparty_poc import scenario, TZ

AT=datetime(2026,12,18,16,tzinfo=TZ)
TERM=dict(term_id=10,term_days=3,due_date="2026-12-21",min_amount=1000)
TOP=dict(position=1,bid=dict(rate=30,amount=1000000),ask=dict(rate=31,amount=50000))

def infer(levels):
    return scenario(levels,term=TERM,at=AT,cash_after_reserve=100000)

def test_ask_only_hypothetical_principal_not_same_side_and_no_fill():
    r=infer([TOP])
    assert r["hypothetical_principal"]=="5000" and r["state"]=="HYPOTHETICAL_ECONOMICS_NO_FILL"
    assert not r["entry_authority"] and not r["execution_verified"] and r["projected_fill"] is None
    different=deepcopy(TOP);different["bid"]["amount"]=500000000
    assert infer([different])["hypothetical_principal"]==r["hypothetical_principal"]
    assert infer([different])["hypothetical_net"]==r["hypothetical_net"]

@pytest.mark.parametrize("side,mutation,reason", [
    ("ask",None,"REPO_BOTH_SIDES_REQUIRED"),
    ("ask",dict(rate=31,amount=1),"REPO_ASK_SCENARIO_BELOW_MINIMUM"),
    ("ask",dict(rate=29,amount=50000),"REPO_CROSSED_BID_ASK"),
])
def test_synthetic_invalid_top_not_candidate(side,mutation,reason):
    other=deepcopy(TOP)
    if mutation is None: other.pop(side)
    else:other[side]=mutation
    r=infer([other])
    assert r["state"]=="HOLD" and r["reason"]==reason and r["projected_fill"] is None

def test_same_position_conflicts_never_select_or_sum():
    other=deepcopy(TOP);other["bid"]["rate"]=29
    assert infer([TOP,other])["reason"]=="REPO_FIRST_LEVEL_BID_CONFLICT"
    other=deepcopy(TOP);other["ask"]["amount"]=50001
    assert infer([TOP,other])["reason"]=="REPO_FIRST_LEVEL_ASK_CONFLICT"
    assert infer([TOP,TOP])["hypothetical_principal"]=="5000"
