"""Frozen 15 Dec DLR score comparison. Run from the clean #1410 checkout.

python3 -I -B /path/to/replay_dlr_20261215.py /path/to/check240.zip

Reconstruct only scoring, with one shared set of dependencies. Preserve
contract and book evidence checked in audit #240. No socket replay, no
execution authority and no live or durable database. The only input is the
exact public-to-this-repository sanitized archive of Actions run 49686296496.
"""
import hashlib
import importlib.util
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import types
import zipfile
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

CANDIDATE = "0b2dc2e64e09787456e8f998cda58499df98b2f0"
ENGINES = {
    "wheel_298": ("6468dfc60eb33c9adc89bf7d6e84cfc6c37f7168", "9cf8323198d62e96879170138ca4e6b23636e5bf4429b7fbb42d30d5018b87cc"),
    "base_301": ("53c27c250cb1684becd2a279b96a0d1e1ee6ea10", "272aa14e96c7d8fc12fb2242d048f501d09ec61dbac232e79f70538e64af39ed"),
    "candidate": (CANDIDATE, "66b5139c37f79f24e060ceae3bfcef2306d12ee51ddfc9baf9f35d018c155f0a"),
}
ARCHIVE = "2ece39c4a51552a6ce06773f73cbbc3a00f5ba427a6a5ac1fecb7e9f3546dbe7"


def git(*args):
    return subprocess.check_output(["git", *args])


def engine(name, directory, db, threshold):
    commit, digest = ENGINES[name]
    source = git("show", commit + ":be_paper_engine.py")
    assert hashlib.sha256(source).hexdigest() == digest
    path = Path(directory) / (name + ".py")
    path.write_bytes(source)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    instance = module.PaperBroker.__new__(module.PaperBroker)
    instance.store = module.PaperStore.__new__(module.PaperStore)
    instance.store.connect = lambda: db
    instance.threshold = lambda at: threshold
    instance.quote_max_age_seconds = 120
    # The dated book was checked by the producer. Socket state is unknowable.
    instance._future_market_source_error = lambda q, at: ""
    return instance


def main():
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("Use a non-optimized interpreter and the exact #240 ZIP")
    assert git("rev-parse", "HEAD").decode().strip() == CANDIDATE
    assert not git("status", "--porcelain", "--untracked-files=no")
    raw = Path(sys.argv[1]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == ARCHIVE
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        root = json.loads(archive.read("inspect.json"))
    assert root["read_only"] and root["chunks"][0]["real_orders_sent"] == 0
    ev = root["chunks"][0]["report"]["futures_replay"]
    assert not sum(ev["missing"].values()) and ev["unit"] == "us"
    assert ev["origin"] == "2026-12-15T13:00:00+00:00"
    origin = datetime.fromisoformat(ev["origin"])
    threshold = Decimal(ev["threshold_at_probe"])
    assert threshold == Decimal(".62")
    sys.path.insert(0, str(Path.cwd()))
    from rc6_futures_visor import CONTRACTS, SOURCE
    from rc6_ppi_future_contract_policy import paper_session_state
    from rc6_signal_contracts import register_exact_time

    def clock(us):
        return (origin + timedelta(microseconds=us)).isoformat()

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    register_exact_time(db)
    db.executescript("""
        CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source,observed_at,symbol,
          asset_class,settlement,currency,market,last,last_kind,trade_at,metadata_source,
          book_at,opening_block_reason,contract_json);
        CREATE INDEX idx_snapshot_trade_window ON market_snapshots(
          symbol,asset_class,settlement,currency,market,julianday(trade_at),
          julianday(substr(trade_at,1,10)),id) WHERE trade_at IS NOT NULL;
    """)
    for symbol, series in ev["series"].items():
        for rid, trade, rec, px, status in series["snapshots"]:
            assert status == 0 and 0 <= trade <= rec
            db.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                rid, "PRODUCTION_PAPER", clock(rec), symbol, "FUTUROS", "INMEDIATA", "ARS",
                "A3", px, "TRADE", clock(trade), SOURCE, clock(rec), "",
                json.dumps(asdict(CONTRACTS[symbol]), default=str)))
    db.commit()
    db.execute("PRAGMA query_only=ON")
    with tempfile.TemporaryDirectory() as folder:
        engines = {k: engine(k, folder, db, threshold) for k in ENGINES}
    totals = {k: Counter() for k in ENGINES}
    reasons = {k: Counter() for k in ENGINES}
    maxima = {k: Decimal(0) for k in ENGINES}
    ids_seen = set()
    for sym, series in ev["series"].items():
        for row in series["decisions"]:
            i, reason, cut, obs, trade, sub, bid, ask, last, minimum, window, gap, n, original = row
            assert i not in ids_seen and sub <= trade <= obs <= cut < 16200000000
            assert not paper_session_state(clock(obs)) and cut - obs <= 120000000
            assert cut - trade <= gap * 1000000
            ids_seen.add(i)
            q = types.SimpleNamespace(
                symbol=sym, asset_class="FUTUROS", market="A3", currency="ARS",
                settlement="INMEDIATA", contract=CONTRACTS[sym], metadata_source=SOURCE,
                last_kind="TRADE", last=Decimal(last), bid=Decimal(bid), ask=Decimal(ask),
                a3_book_evidence={"subscribed_at": clock(sub)}, observed_at=clock(obs),
                trade_at=clock(trade), monetary_identity=lambda: ("ARS", "A3"),
                time_error=lambda *a, **kw: "")
            comparison = {}
            for label, broker in engines.items():
                broker.signal_min_samples = minimum
                broker.signal_window_minutes = window
                broker.trade_max_age_seconds = gap
                action, score, why, features = broker._future_score(q, clock(cut), {}, {})
                samples = features["entry_signal_inputs"]["price_samples"]
                vector = [p["source_row_id"] for p in samples]
                digest = hashlib.sha256(json.dumps(vector, separators=(",", ":")).encode()).hexdigest()
                assert action == "HOLD" and score < threshold
                if label == "wheel_298":
                    assert (digest, len(vector), why) == (original, n, ev["reasons"][reason])
                if label == "base_301":
                    native = broker.store.signal_prices(q, clock(cut), limit=max(20, minimum), window_minutes=window)
                    assert all(x["visor_snapshot_matches"] for x in native.observations)
                if score:
                    totals[label][sym] += 1
                maxima[label] = max(maxima[label], score)
                reasons[label][why] += 1
                comparison[label] = (score, vector)
            score, vector = comparison["base_301"]
            assert vector[-1] == comparison["candidate"][1][-1]
            if score:
                assert (score, vector) == comparison["candidate"]
    assert len(ids_seen) == 452
    assert [sum(x.values()) for x in totals.values()] == [14, 395, 413]
    print(json.dumps(dict(archive=ARCHIVE, scope="SHADOW_SCORE_ONLY", cases=len(ids_seen),
                          reasons=reasons, scored=totals, maxima=maxima, buys=0,
                          real_orders_sent=0), default=str, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
