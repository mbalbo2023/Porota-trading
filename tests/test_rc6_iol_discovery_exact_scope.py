"""A COLD substitution consumes only its existing funded native request."""
from copy import deepcopy
from rc6_dynamic_universe.iol_coverage import follow_fresh_discovery
from rc6_dynamic_universe.iol_dispatch import Dispatch


def key(symbol, currency="ARS"):
    return symbol, "ACCIONES", "BYMA", currency, "A-24HS"


def request(key):
    return key[0], key[1], key[4]


def plan(*reads, discovered=(), not_selected=()):
    cold,*others=reads
    coverage={"priority":reads,"discovery":discovered}
    active={"cold":[request(cold)],"warm":[],"pinned":[],"opening_identities":[],"next_iol_subscriptions":[],
        "read_scopes":[{"request":request(k),"identity":k,"priority":"DISCOVERY" if k==cold else "WARM"} for k in reads],
        "iol_ws_not_selected":[{"identity":k,"priority":"WARM","reason":"IOL_WS_OUTSIDE_FUNDED_BATCH"} for k in not_selected]}
    return active,coverage


def test_owner_stream_outside_exact_catalog_cannot_take_funded_cold_read():
    cold,retired,valid=key("COLD"),key("RETIRED"),key("VALID")
    active,coverage=plan(cold,discovered=(valid,))
    assert follow_fresh_discovery(active,coverage,{retired:"TRADE_FRESH",valid:"TRADE_FRESH"})==(request(cold),request(valid))
    assert coverage["rest_followed_trade"]==valid
    assert active["opening_identities"]==[]


def test_candidate_currency_sibling_cannot_duplicate_another_funded_request():
    cold,ordinary,alias,valid=key("COLD"),key("LIVE"),key("LIVE","USD_MEP"),key("VALID")
    active,coverage=plan(cold,ordinary,discovered=(alias,valid))
    assert request(ordinary)==request(alias)
    result=follow_fresh_discovery(active,coverage,{alias:"TRADE_FRESH",valid:"TRADE_FRESH"})
    assert result==(request(cold),request(valid))
    scans=tuple(tuple(row["request"]) for row in active["read_scopes"])
    assert len(scans)==len(set(scans))==2
    scopes={tuple(row["request"]):row for row in active["read_scopes"]}
    assert len(Dispatch(scans,scopes,active,"owner").rows)==len(scans)


def test_previous_filtered_slice_remains_eligible_without_extra_slot():
    cold,previous=key("COLD"),key("PREV")
    active,coverage=plan(cold)
    assert follow_fresh_discovery(active,coverage,{previous:"TRADE_FRESH"},previous=(previous,))==(request(cold),request(previous))
    assert len(active["read_scopes"])==1 and active["opening_identities"]==[]


def test_current_trace_exact_unselected_key_remains_eligible():
    cold,ranked=key("COLD"),key("RANKED")
    active,coverage=plan(cold,not_selected=(ranked,))
    assert follow_fresh_discovery(active,coverage,{ranked:"TRADE_FRESH"})==(request(cold),request(ranked))
    assert not active["iol_ws_not_selected"] and active["opening_identities"]==[]


def test_no_verified_replacement_preserves_original_plan_and_budget():
    active,coverage=plan(key("COLD"))
    baseline=deepcopy((active,coverage))
    assert follow_fresh_discovery(active,coverage,{key("UNSCOPED"):"TRADE_FRESH"}) is None
    assert (active,coverage)==baseline
