"""Replay the #251 USD identity gap against a later IOL connector snapshot.

On source db75e9d5, set PYTHONPATH to that checkout, and pass the original
Actions #251 zip. No network, ledger or trade paths. The normalized fixture is
a counterfactual REST payload, not a claim of REST or scanner availability.
"""
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

from iol_rest_readonly_rc6 import IOLRestReadOnly, IOLRestError
from rc6_iol_market_data import validate_asset_identity
from scripts.rc6_family_risk import read_member, require

ZIP = "f0879664c40b875faa384999ddd8dfba955132974eca4e0cccf588efe168d8cb"
REFERENCE = "af9bb03811561a06d621d7acbe5969e1fb6268365a112db1b821339e504a156a"
SOURCE = "db75e9d5721b9788bffb7c8568c47d098a664d0e"
VENUE = {"USD_MEP": "dollar", "USD_CCL": "cable"}


class Fixture:
    def __init__(self, data):
        self.data = data

    def _get(self, path, params):
        require(path == "/broker/assets/" + self.data["symbol"] and params == {"market": "BCBA"}, "ENDPOINT")
        return self.data


def check(row, key, links, expected=None):
    # Invoke the actual adapter with no HTTP session, then the deployed validator.
    data = {k: row[k] for k in ("market", "symbol", "currency", "type")}
    if links is not None:
        data["related_symbols"] = links
    asset = IOLRestReadOnly._asset(Fixture(data), key[0], "BCBA")
    try:
        validate_asset_identity(asset, key)
    except IOLRestError as exc:
        require(expected and "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED" in str(exc), "UNEXPECTED_FAILURE")
        require(exc.scanner_evidence == {"venue_field": VENUE[key[3]], "venue_reason": expected}, "CAUSE")
    else:
        require(expected is None, "UNSAFE_ACCEPTANCE")


def match(rows, key, as_of, known):
    if as_of < known:
        return None
    usd = rows[key[0]]
    links = usd["links"]
    pesos = rows[links["ars"]]
    field = VENUE[key[3]]
    legs = [s for s in links.values() if s is not None]
    require(len(legs) == len(set(legs)) and links[field] == usd["symbol"], "AMBIGUOUS")
    require(pesos["links"] == links and pesos["symbol"] == links["ars"], "INVERSE")
    require(pesos["currency"] == "ARS" and usd["currency"] == "USD", "CURRENCY")
    require(pesos["market"] == usd["market"] == "BCBA" and pesos["type"] == usd["type"], "MARKET_OR_TYPE")
    require(pesos["lot"] == usd["lot"] and usd["lot"] > 0, "LOT_DISAGREEMENT")
    check(pesos, (pesos["symbol"], key[1], key[2], "ARS", key[4]), links)
    return links


def audit(path):
    host = read_member((path, ZIP), "inspect.json")
    require(host["source_sha"] == SOURCE and host["operating_mode"] == "PRODUCTION_PAPER", "SOURCE")
    require(host["orders_guard"] == "BLOCKED" and host["execution_mode"] == "SIMULATION"
            and host["postflight"]["orders"] == 0, "GUARD")
    funnel = host["chunks"][0]["report"]["dollar_funnel"]
    require(funnel["cycles"] == 120 and funnel["entry_authority"] is False, "SCOPE")
    require(funnel["link_reasons"] == {"cycle_paper_family_scan.cable.LINKS_ABSENT": 4,
            "cycle_paper_family_scan.dollar.LINKS_ABSENT": 46}, "SAMPLE")
    ref = Path(__file__).with_name("venue_links_20261216.json").read_bytes()
    require(hashlib.sha256(ref).hexdigest() == REFERENCE, "REFERENCE_DIGEST")
    snapshot = json.loads(ref)
    require(snapshot["scope"] == "OFFLINE_SHADOW_NO_ENTRY", "SCOPE")
    known = datetime.fromisoformat(snapshot["knowledge_cutoff_utc"])
    last = datetime.fromisoformat(funnel["last"])
    require(last < datetime.fromisoformat(host["chunks"][0]["observed_at_utc"]) < known, "LOOKAHEAD")
    rows = {row["symbol"]: row for row in snapshot["observations"]}
    require(len(rows) == len(snapshot["observations"]) == 68, "DUPLICATE")
    totals, sample, bases = Counter(), set(), set()
    for currency, keys in funnel["failed_ids"].items():
        for key in keys:
            symbol, family, market, unit, term = key
            require(market == "BYMA" and unit == currency and term == "A-24HS" and symbol not in sample, "KEY")
            sample.add(symbol)
            # Upper bound on every historical admission clock.
            require(match(rows, key, last, known) is None, "FUTURE_REFERENCE")
            check(rows[symbol], key, None, "LINKS_ABSENT")
            links = match(rows, key, known, known)
            check(rows[symbol], key, links)
            field = VENUE[unit]
            check(rows[symbol], key, dict(links, ars=symbol), "LINK_DUPLICATE")
            check(rows[symbol], key, {**links, field: None}, "LINK_MISSING")
            check(rows[symbol], key, {**links, field: links["ars"]}, "LINK_MISMATCH")
            check(rows[symbol], key, [], "LINKS_INVALID")
            bases.add(links["ars"])
            totals[unit + "." + family] += 1
    require(len(bases) == 33 and len(sample) == 35 and sample | bases == set(rows), "COVERAGE")
    return {"mode": snapshot["scope"], "cycles": funnel["cycles"], "last_decision_bound": funnel["last"],
            "available_as_of": known.isoformat(), "entry_authority": False, "rejected_without_links": len(sample),
            "identity_only_with_later_reference": totals, "reciprocal_ars": len(bases),
            "excluded_future_references": len(sample), "rejected_bad_links": 4 * len(sample)}


if __name__ == "__main__":
    print(json.dumps(audit(sys.argv[1]), sort_keys=True))
