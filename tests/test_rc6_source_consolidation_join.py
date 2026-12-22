"""Exact legacy consolidation output parity, including unbound identity conflicts."""
from datetime import datetime
import json
import random

import pytest

from rc6_dynamic_universe.common import digest
import rc6_source_consolidation as consolidation


AT = "2026-10-29T15:00:02+00:00"
SOURCE = "2026-10-29T15:00:00+00:00"
RECEIPT = "2026-10-29T15:00:01+00:00"


def original_join(groups, references):
    # Incumbent #314 quadratic join; use the rest of the real pipeline
    # unchanged as the reference implementation.
    for base, sources in references.items():
        for key, bound in groups.items():
            if (key[0], key[1], key[2], key[4]) == base:
                for source, records in bound.items():
                    sources.setdefault(source, []).extend(records)


def row(symbol, source, **changes):
    return {"family":"ACCIONES", "symbol":symbol, "market":"BYMA",
            "currency":"ARS", "settlement":"A-24HS", "source":source,
            "source_at":SOURCE, "book_at":SOURCE, "received_at":RECEIPT,
            "last":100, "bid":99, "ask":101, "bid_size":3, "ask_size":3,
            **changes}


@pytest.mark.parametrize("seed", [None, 0, 1, 31])
def test_indexed_join_preserves_entire_report_and_digest(seed, monkeypatch):
    ppi = [row("AAA","PPI"), row("AAA","PPI",last=105),
           row("AAA","PPI",currency="USD"), row("AAA","PPI",currency="USD_CCL"),
           row("AAA","PPI",settlement="INMEDIATA"), row("AAA","PPI",family="CEDEARS"),
           row("BBB","PPI",currency=None), row("CCC","PPI",market="A3"),
           row("ONLYPPI","PPI"), row("NAN","PPI",last=float("nan"))]
    iol = [row("AAA","IOL_REST",last=102), row("AAA","IOL_REST",last=102),
           row("AAA","IOL_REST",currency="USD",last=101),
           row("AAA","IOL_REST",currency=None,last=120),
           row("AAA","IOL_REST",settlement="INMEDIATA"),
           row("AAA","IOL_REST",ticker="DIFFERENT"),  # identity ambiguity
           row("AAA","IOL_REST",market="A3"),
           row("BBB","IOL_REST",currency="UNVERIFIED"), row("ONLYIOL","IOL_REST")]
    official = [row("AAA","BYMA",currency=None,last=110), row("AAA","BYMA",currency=None,last=111),
                row("AAA","BYMA",currency="USD"), row("AAA","BYMA",settlement="INMEDIATA",currency=None),
                row("AAA","BYMA",family="CEDEARS",currency=None), row("BBB","BYMA",currency=None),
                row("UNMATCHED","BYMA",currency=None), row("ONLYBYMA","BYMA"), None, {}]
    if seed is not None:
        rng = random.Random(seed)
        for records in (ppi, iol, official):
            rng.shuffle(records)

    original_age = consolidation._age_status
    monkeypatch.setattr(consolidation, "_age_status", lambda value, **kw: original_age(value, now=datetime.fromisoformat(AT), **kw))
    with monkeypatch.context() as baseline:
        baseline.setattr(consolidation, "_attach_bound_references", original_join)
        expected = consolidation.consolidate(ppi,iol,official,as_of=AT)

    actual = consolidation.consolidate(ppi,iol,official,as_of=AT)
    assert actual == expected
    assert json.dumps(actual, ensure_ascii=False, allow_nan=False) == json.dumps(expected, ensure_ascii=False, allow_nan=False)
    assert digest(actual) == digest(expected)
    assert len(actual["identity_reviews"]) >= 5
    assert any(r["review_status"]=="CONFLICT_REVIEW_REQUIRED" for r in actual["rows"])
    assert any(r["identity"]["symbol"]=="UNMATCHED" and r["canonical_identity"] is None for r in actual["rows"])
    for r in actual["rows"]:
        assert r["entry_authority"] is False
        if r["canonical_identity"] is None:
            assert r["selection_eligible"] is False


def test_join_single_pass_and_original_duplicate_order():
    class CountingGroups(dict):
        passes = 0
        def items(self):
            self.passes += 1
            return super().items()

    exact = CountingGroups({
        ("ACCIONES",f"X{i:04}","BYMA",currency,"A-24HS"):{"PPI":[(i,currency),(i,currency)]}
        for i in range(1200) for currency in ("USD","ARS","USD_CCL")})
    unresolved = {("ACCIONES",f"X{i:04}","BYMA","A-24HS"):{"PPI":[("unbound",i)]} for i in range(1200)}
    consolidation._attach_bound_references(exact, unresolved)
    assert exact.passes == 1
    for base, records in unresolved.items():
        i = int(base[1][1:])
        assert records["PPI"] == [("unbound",i)] + [(i,c) for c in ("USD","ARS","USD_CCL") for _ in range(2)]
    consolidation._attach_bound_references(exact,{})
    assert exact.passes == 1
