"""Off-host, same-day #304 receipt chain for debt. Never fill a missing book or change an order."""
from collections import Counter
from decimal import Decimal as D
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile
import hashlib
import json
import re
import sys

from audit_replay_20261216 import read, verified
from rueda_20261216 import KEY, dec_key, write
from sensibilidad_20261216 import DT, cash, mark, verify_source, risk_at, spot_reserves, alternative, MAX_QUANTITY

FI = ("BONOS", "LETRAS", "OBLIGACIONES")


def unique(rows):
    out = {row["id"]: row for row in rows}
    assert len(out) == len(rows) and all(type(k) is int and k > 0 for k in out)
    return out


def signature(g):
    assert re.fullmatch(r"[a-f0-9]{64}", g["proof"]) and len(g["key"]) == 5
    return [g["id"], g["at"], g["key"], g["proof"], g["gate"], g["reason"]]


def terminal_mark(x, f):
    """Stale is a final lack of evidence only when both native clocks prove it."""
    m = x["mark"]
    review = DT(x["review"])
    if review > DT(f["asof"]):
        return False
    if m["status"] in ("SHADOW_MARK", "NO_RECENT_RECEIPT"):
        return True
    if m["status"] != "STALE_OR_UNVERIFIED_CLOCK" or m.get("error") != "BOOK_STALE":
        return False
    if (m.get("consumer") not in {"SCANNER", "EXIT_READER"}
            or not re.fullmatch("[a-f0-9]{64}", m.get("digest") or "")
            or "net_at_bid" in m or "price" in m or "fee_out" in m):
        return False
    try:
        book, received, start = DT(m["book"]), DT(m["received"]), DT(x["t"])
        limit = timedelta(seconds=120)
        return (f["age"] == 120 and start < book <= received <= review
                and review == start + timedelta(minutes=30)
                and review-received <= limit < review-book)
    except (KeyError, ValueError, TypeError):
        return False


def test_native_clock():
    row = dict(t="2026-12-16T17:27:32.001455+00:00", review="2026-12-16T17:57:32.001455+00:00",
               mark=dict(status="STALE_OR_UNVERIFIED_CLOCK", error="BOOK_STALE",
                         consumer="SCANNER", digest="1"*64, book="2026-12-16T17:55:29.485328+00:00",
                         received="2026-12-16T17:55:32.608024+00:00"))
    cap = dict(asof=row["review"], age=120)
    assert terminal_mark(row, cap)
    assert not terminal_mark(row, dict(cap, asof=row["t"]))
    assert not terminal_mark(row, dict(cap, age=123))
    for key, val in [("book", "2026-12-16T17:55:32.001455+00:00"), ("book", "naive"),
                     ("received", "2026-12-16T17:55:32.001454+00:00"),
                     ("received", "2026-12-16T17:57:32.001456+00:00"),
                     ("consumer", "WS"), ("error", "BOOK_TIME_FUTURE"),
                     ("price", 1), ("net_at_bid", 0), ("digest", "")]:
        assert not terminal_mark(dict(row, mark={**row["mark"], key: val}), cap)


def same_rejection(saved, bound):
    g, x, _, _, f = saved
    assert bound["binding_only"] is True and signature(g) == signature(bound)
    assert bound["gate"] == "BLOCKED" and x["gate"] == "BLOCKED" and not x.get("actual")
    assert terminal_mark(x, f)


def check_mutations(saved, bound):
    same_rejection(saved, bound)
    for field in ("id", "at", "key", "proof", "gate", "reason", "binding_only"):
        trial = {**bound, field: ((["OTHER"] + bound["key"][1:]) if field == "key" else
                                  ("0" if bound["proof"][0] != "0" else "1") + bound["proof"][1:]
                                  if field == "proof" else str(bound[field]) + "x")}
        try:
            same_rejection(saved, trial)
        except AssertionError:
            continue
        raise AssertionError(field)


def join(cuts):
    last = None
    clock = None
    current = {}
    spots = {}
    for seq, digest, r in cuts:
        f, gates = r["fi_proof"], r["gates_cut"]
        assert f.get("previous_sha256") == last
        assert f["entry_authority"] is False and f["mode"] == "SHADOW" and f["changes"] == f["real_orders_sent"] == 0
        assert f["slip_bps"] == 2 and f["policy"] == "PRE_REVIEW_FULL_PRINCIPAL_V1" and MAX_QUANTITY == 10
        assert f["age"] == 120 and f["depth_pct"] == 10 and not f["book_limit"] and f["after"] == 0
        assert not (gates["truncated"] or gates["issues"] or gates["entry_authority"] or f["truncated"])
        assert clock is None or clock < DT(f["asof"])
        clock, last = DT(f["asof"]), digest
        spots[seq] = spot_reserves(r, f)
        rows, bindings = unique(gates["rows"]), unique(gates.get("prior", []))
        assert not rows.keys() & bindings.keys()
        assert len(bindings) == f.get("previous_blocked", 0)
        entries = unique([x for x in r["decisions_today"]["intents"] if x["action"] == "BUY"])
        assert entries.keys() == rows.keys() | bindings.keys()
        merged = {}
        for i, g in {**bindings, **rows}.items():
            x = entries[i]
            assert (g["at"], g["key"], g["gate"], g["reason"]) == (
                x["at"], dec_key(x["key"])[1:], x["gate"], x["veto"])
            if i in bindings:
                same_rejection(current[i], g)
                merged[i] = current[i]
            else:
                assert g["eq"] is True and g["evaluation_equal"] is True
        if bindings:
            first = min(bindings)
            check_mutations(current[first], bindings[first])
        proofs = unique(f["rows"])
        assert proofs.keys() == {i for i, g in rows.items() if g["key"][1] in FI}
        for i, x in proofs.items():
            assert x["stage"] == "VERIFIED" and bool(x.get("actual")) == (x["gate"] == "OPENED_SIMULATED")
            assert signature(rows[i]) == [i, x["t"], x["key"], x["snapshot"], x["gate"], x["reason"]]
            if i in current:
                assert signature(current[i][0]) == signature(rows[i])
            merged[i] = rows[i], x, seq, digest, f
        assert current.keys() <= merged.keys()
        assert len(merged) == f.get("all_fi", len(f["rows"]))
        current = merged
    return current, spots


def analyze(records, seq, spots):
    counts = Counter()
    data = []
    for i, (g, x, source, digest, f) in sorted(records.items()):
        q = D(x["vn"])
        assert 0 < q <= MAX_QUANTITY and D(x["ask"]) > 0
        assert (D(x["ask"]) * D("1.0002")).quantize(D("0.0001")) == D(x["entry"])
        debit, fee = cash(x, q)
        assert debit == D(x["debit"]) and fee == D(x["entry_fee"])
        free = risk_at(x, f["positions"], f, spots[source])
        status, net, exit_fee = mark(x, q, debit, DT(f["asof"]))
        state = x["gate"]
        counts[state + "." + status] += 1
        if net is not None and net > 0:
            counts[state + ".POSITIVE_AT_30M"] += 1
        sized = alternative(x, f, free, D(0))
        reserve = alternative(x, f, free, D(x["limits"].get("per_trade_risk_budget", 0)))
        data.append([i, x["t"], *x["key"], state, g["reason"], q, debit, fee,
                     x["review"], status, exit_fee, net, source, digest, f["asof"], x["snapshot"],
                     *sized, *reserve])
    columns = ["id", "utc", *KEY, "gate", "reason", "vn", "debit", "entry_fee",
               "review_utc", "status_30m", "exit_fee", "net_30m", "original_cut", "receipt_sha256",
               "observed_at", "proposal_sha256"]
    columns.extend(prefix + "_" + field for prefix in ("monetary", "reserve") for field in
                   ("state", "vn", "debit", "entry_fee", "exit_fee", "net_30m"))
    assert all(len(row) == len(columns) for row in data)
    write(Path("vinculos_20261216_" + seq + ".csv"), columns, data)
    print(json.dumps({"counts": counts, "total": len(data), "separate_scenarios": True,
                      "entry_authority": False, "real_orders_sent": 0}, sort_keys=True))


def main(runtime, *pairs):
    assert __debug__ and pairs and len(pairs) % 2 == 0
    verify_source()
    test_native_clock()
    with ZipFile(runtime) as z:
        run = json.loads(z.read("runtime.json"))
    cuts = []
    for path, digest in zip(pairs[::2], pairs[1::2]):
        seq = Path(path).stem
        assert seq.isdigit() and re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
        packet = read(path, digest)
        r = verified(packet, run)
        assert r["fi_proof"]["asof"] == packet["chunks"][0]["observed_at_utc"]
        cuts.append((seq, digest, r))
    records, spots = join(cuts)
    analyze(records, cuts[-1][0], spots)
    accepted = [signature(g) for g, x, _, _, f in records.values() if x["gate"] == "BLOCKED"
                and terminal_mark(x, f)]
    ids = {x[0] for x in accepted}
    limit = min((i for i, (_, x, *_) in records.items() if x["gate"] == "BLOCKED" and i not in ids),
                default=max(records) + 1)
    prefix = sorted(x for x in accepted if x[0] < limit)
    print(json.dumps([limit, len(prefix), hashlib.sha256(json.dumps(prefix, separators=(",", ":")).encode()).hexdigest()]))


if __name__ == "__main__":
    main(*sys.argv[1:])
