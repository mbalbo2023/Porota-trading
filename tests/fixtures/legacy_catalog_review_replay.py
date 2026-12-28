"""Passive USD catalog review for IOL. The durable PPI row never changes.

One regular discovery slot can read an asset even if the scanner cannot yet
select it. A matching receipt permits a fresh scanner observation only. Trade,
depth, costs, funding and the family model remain independent PAPER gates.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime
from cp_contract_evidence_v2_hf6 import evidence_hash, material_evidence, normalize_family
from iol_rest_readonly_rc6 import IOLRestError, SOURCE, SYMBOL
from rc6_contract_reconciliation_guard import IDENTITY_FIELDS, same_legacy_on_identity
import rc6_iol_reference_inventory as inventory
from rc6_iol_reference_inventory import (IOL_CATALOG_UNAMBIGUOUS, family_catalog_assessments, native_receipt, visible)

BA = ZoneInfo("America/Argentina/Buenos_Aires")
FILE = "iol_catalog_review_latest.json"
SCHEMA = "rc6.iol-passive-catalog.v1"
VENUES = ("USD_MEP", "USD_CCL")
DEBT = ("BONOS", "LETRAS", "OBLIGACIONES")
MISSING = "NEEDS_NOMINAL_UNITS"
CHANGED = "CONTRACT_EVIDENCE_REVIEW_REQUIRED"
PPI = "PPI_STRUCTURED_API"
RULE = "DERIVED_OFFICIAL_RULE"
SOURCES = {PPI: "PPI_API:/api/1.0/marketdata/searchinstrument",
           RULE: "PPI_QUOTE_BASIS+POROTA_PAPER_NOMINAL_POLICY:v1"}
READ_ERRORS = (ValueError, ArithmeticError, TypeError, KeyError, OSError, AttributeError, sqlite3.Error)


class Hold(ValueError):
    """One ineligible key must never suppress unrelated observations."""


def _require(ok, code):
    if not ok:
        raise Hold(code)


def _basis(value):
    try:
        number = Decimal(str(value))
        if number.is_finite() and number in (1, 100):
            return number
    except (ArithmeticError, ValueError, TypeError):
        pass
    raise Hold("NOMINAL_BASIS_UNVERIFIED")


def _verify_transition(connection, key, basis, required, cutoff):
    """Accept only a paired PPI 1→100 and reciprocal simulator 1→0.01.

    Never clear a change flag. Both snapshots and current pointers are re-read
    on admission. Missing tables, an orphan change or a third delta fail shut.
    """
    from rc6_contract_bridge import normalize_group

    args = (normalize_family(key[1]), key[0], *key[2:])
    changes = connection.execute("""SELECT source_class,previous_hash,current_hash,detected_at
        FROM contract_evidence_v2_changes
        WHERE (family,ticker,market,currency,settlement)=(?,?,?,?,?)
          AND status='CHANGED_REVIEW_REQUIRED'""", args).fetchall()
    current = connection.execute("""SELECT s.*, c.evidence_hash AS latest_hash, c.observed_at AS latest_at
        FROM contract_evidence_v2_current c LEFT JOIN contract_evidence_v2_snapshots s
          USING(family,ticker,market,currency,settlement,source_class,snapshot_id)
        WHERE (c.family,c.ticker,c.market,c.currency,c.settlement)=(?,?,?,?,?)""", args).fetchall()
    if not current and not changes and not required:
        return {}
    rows = []
    for row in current:
        item = dict(row)
        data = json.loads(item["evidence_json"])
        _require(isinstance(data, dict), "NOMINAL_V2_SOURCE_INVALID")
        source = item["source_class"]
        _require(source in SOURCES and item["source_ref"] == SOURCES[source]
                 and evidence_hash(data) == item["evidence_hash"] == item["latest_hash"]
                 and aware_datetime(item["latest_at"]) <= cutoff, "NOMINAL_V2_SOURCE_UNVERIFIED")
        if source == PPI:
            _require(_basis(data.get("ppi_nominal_in_price")) == _basis(data.get("price_quote_unit")) == basis
                     and (data.get("market"), data.get("currency"), data.get("settlement")) == key[2:],
                     "NOMINAL_V2_PPI_CONFLICT")
        rows.append({**item, "evidence": data})
    latest = {r["source_class"]: r for r in rows}
    _require(latest.keys() == SOURCES.keys(), "NOMINAL_V2_PAIR_INCOMPLETE")
    reviewed = {}
    for source, old_hash, new_hash, detected in changes:
        _require(source in latest and source not in reviewed and aware_datetime(detected) <= cutoff,
                 "NOMINAL_V2_OTHER_CHANGE")
        old = connection.execute("""SELECT evidence_json,source_ref,observed_at
            FROM contract_evidence_v2_snapshots
            WHERE (family,ticker,market,currency,settlement,source_class,evidence_hash)=(?,?,?,?,?,?,?)""",
            (*args, source, old_hash)).fetchone()
        _require(old and old[1] == SOURCES[source] and aware_datetime(old[2]) <= cutoff
                 and new_hash == latest[source]["latest_hash"], "NOMINAL_V2_CHANGE_UNBOUND")
        prior = json.loads(old[0])
        _require(evidence_hash(prior) == old_hash, "NOMINAL_V2_PREVIOUS_HASH_INVALID")
        before, after = (material_evidence(d) for d in (prior, latest[source]["evidence"]))
        delta = {"ppi_nominal_in_price": (1, 100), "price_quote_unit": (1, 100)} if source == PPI else {
            "paper_cash_multiplier": (1, Decimal("0.01"))}
        for field, (a, b) in delta.items():
            _require(Decimal(str(before.pop(field))) == a and Decimal(str(after.pop(field))) == b,
                     "NOMINAL_V2_TRANSITION_UNVERIFIED")
        _require(evidence_hash(before) == evidence_hash(after), "NOMINAL_V2_OTHER_CHANGE")
        reviewed[source] = new_hash
    _require((required and basis == 100 and reviewed.keys() == SOURCES.keys())
             or (not required and not changes), "NOMINAL_V2_CHANGE_PAIR_REQUIRED")
    normalized = normalize_group(rows, now=cutoff)
    contract = normalized["financial_contract_v17"]
    _require(contract and Decimal(str(contract["cash_multiplier"])) * basis == 1
             and Decimal(str(contract["minimum_quantity"])) == Decimal(str(contract["quantity_step"])) == 1,
             "NOMINAL_V2_ECONOMICS_CONFLICT")
    return reviewed


def _primary(connection, key):
    from bu_instrument_catalog import _iol_spot_primary

    rows = connection.execute("""SELECT f.*,p.can_simulate AS ledger_allowed,p.status AS ledger_status,
                 p.detail AS ledger_detail
        FROM financial_instrument_catalog f LEFT JOIN candidate_identity_v2 p
        USING(ticker,instrument_type,market,currency,settlement)
        WHERE f.ticker=? AND f.status IN ('AVAILABLE','STALE')""", (key[0],))
    active = alias = None
    for row in rows:
        record = dict(row)
        identity = tuple(record[field] for field in IDENTITY_FIELDS)
        if identity == key:
            active = record
        elif identity == (key[0], "ON", *key[2:]) and key[1] == "OBLIGACIONES":
            alias = record
        elif (identity[1:3] == key[1:3] and identity[3] in {"USD","UNKNOWN","NO_VERIFICADO",""}
              and record["settlement_source"] in {"IOL_COMPLEMENTARY", "BYMA_PUBLIC_COMPLEMENTARY"}):
            continue
        elif identity[1:4] != key[1:4]:
            raise Hold("PPI_WIRE_IDENTITY_AMBIGUOUS")
    _require(active and active["status"] == "AVAILABLE", "PPI_CATALOG_NOT_AVAILABLE")
    raw = active["raw"] = json.loads(active.pop("metadata_json"))
    _require(_iol_spot_primary(active) and active["settlement_source"] == "REQUEST_CANDIDATE",
             "PPI_DOLLAR_IDENTITY_UNVERIFIED")
    _require(not raw.get("_contract_conflicts") and not any(
        raw.get(field) is False for field in ("operable", "isActive", "isTradable")), "PPI_PROVIDER_VETO")
    if alias:
        alias["raw"] = json.loads(alias["metadata_json"])
        # Pre-provenance ON rows may lack a discovery label. They never
        # provide an economic term or current availability. In that case
        # require the literal legacy instrument, market, currency and symbol
        # to match in addition to the ISIN, basis and all negative flags.
        old = alias["raw"]
        origin = old.get("_discovery_source")
        from bs_instrument_contracts import cash_currency
        from rc6_multisource_discovery import canonical_family, canonical_market
        prelabel = (origin in (None, "") and alias["settlement_source"] == "REQUEST_CANDIDATE"
                    and old.get("settlement") in (None, "")
                    and (old.get("ticker") or old.get("symbol")) == key[0]
                    and canonical_family(old.get("type") or old.get("instrumentType")) == key[1]
                    and canonical_market(old.get("market")) == key[2]
                    and cash_currency(old.get("currency")) == key[3])
        _require((origin == "PPI_PRIMARY" or prelabel) and same_legacy_on_identity(active, alias),
                 "PPI_LEGACY_ON_ALIAS_UNVERIFIED")
    return active, alias


def _verify_ledger(connection, key, record, alias):
    retry = []
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='complementary_contract_retry'").fetchone():
        retry = [tuple(r) for r in connection.execute("""SELECT state,reason FROM complementary_contract_retry
            WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)""", key)]
    _require(not retry or (alias and retry == [("PENDING_SPECIAL", "COMPLEMENTARY_IDENTITY_AMBIGUOUS:matches=2")]),
             "RETRY_IDENTITY_UNRESOLVED")
    flags = str(record["ledger_detail"]).split(";")
    if key[1] == "OBLIGACIONES":
        wrapper = ("ON_IDENTITY_AMBIGUOUS" if "RETRY_IDENTITY_AMBIGUOUS" in flags else "ON_CONTRACT_UNRESOLVED")
        _require(record["ledger_status"] == "PAUSED_EXPLICIT"
                 and flags.pop(0) == "PAUSED_EXPLICIT:" + wrapper, "PAPER_OPERATOR_OR_LEDGER_HOLD")
    else:
        _require(record["ledger_status"] == "AVAILABLE", "PAPER_OPERATOR_OR_LEDGER_HOLD")
    cap = record["capability"]
    mandatory = {"CAPABILITY:" + cap, "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"}
    replaceable = mandatory | {"PPI_FRESHNESS_STALE"}
    if retry and alias:
        replaceable.add("RETRY_IDENTITY_AMBIGUOUS")
    _require(cap in (MISSING, CHANGED) and record["ledger_allowed"] == 0
             and mandatory <= set(flags) <= replaceable, "PAPER_UNRELATED_LEDGER_HOLD")


def _project(connection, key, receipt, now):
    """Ephemeral, scope-limited projection. No UPDATEs, including STALE aliases."""
    from rc6_iol_market_data import validate_asset_identity
    from rc6_fixed_income_iol_evidence import iol_contract_reason
    from bu_instrument_catalog import contract_for

    _require(len(key) == 5 and SYMBOL.fullmatch(key[0]) and key[2] == "BYMA"
             and key[3] in VENUES and key[4] == "A-24HS", "IOL_REVIEW_SCOPE_UNVERIFIED")
    observed, asset = native_receipt(receipt, key[0])
    _require(receipt["method"] == "get_asset_info", "IOL_CATALOG_REVIEW_METHOD_INVALID")
    _require(observed <= now and observed.astimezone(BA).date() == now.astimezone(BA).date(),
             "IOL_CATALOG_REVIEW_NOT_CURRENT")
    validate_asset_identity(asset, key)
    _require(asset.get("term") == "T1", "IOL_CATALOG_TERM_UNVERIFIED")
    record, alias = _primary(connection, key)
    _require(key[1] in DEBT, "IOL_NON_DEBT_MANUAL_REVIEW")
    _require(aware_datetime(record["last_seen_at"]) <= observed, "PPI_LINEAGE_NEWER_THAN_REVIEW")
    _verify_ledger(connection, key, record, alias)
    contrary = connection.execute("""SELECT rejected_at FROM iol_catalog_receipts
        WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)""", key).fetchone()
    _require(not contrary or not contrary[0] or aware_datetime(contrary[0]) < observed, "IOL_NEWER_NATIVE_REJECTION")
    raw = record["raw"]
    basis = _basis(raw.get("nominalInPrice"))
    _require(_basis(asset.get("units_per_lot")) == basis, "PPI_IOL_QUOTE_BASIS_CONFLICT")
    info = asset.get("provider_trading_info", {})
    _require(isinstance(info, dict) and "minimum_investment" not in info and all(
        Decimal(str(info.get(f, 1))) == 1 for f in ("minimum_quantity", "lot_size")), "IOL_QUANTITY_GRID_CONFLICT")
    changed = record["capability"] == CHANGED
    bridge = raw.get("_contract_bridge")
    _require((changed and isinstance(bridge, dict) and bridge.get("status") == "BLOCKED"
              and bridge.get("gaps") == ["CHANGE_REVIEW_REQUIRED"]) or (not changed and not bridge),
             "PPI_UNRELATED_CONTRACT_HOLD")
    reviewed = _verify_transition(connection, key, basis, changed, observed)
    if raw.get("financial_contract_v17"):
        from bs_instrument_contracts import contract_from_metadata
        spec = contract_from_metadata(key[0], key[1], raw["financial_contract_v17"])
        _require(spec.key == key and spec.cash_multiplier * basis == 1
                 and spec.minimum_quantity == spec.quantity_step == 1, "NOMINAL_PREVIOUS_CONTRACT_CONFLICT")
    review = {"asset_sha256": receipt["receipt_sha256"], "received_at": receipt["received_at"],
              "basis": str(basis), "change_hashes": reviewed, "legacy_alias": bool(alias),
              "original_capability": record["capability"], "original_bridge": raw.pop("_contract_bridge", None)}
    # One simulated VN is the existing PAPER quantity policy. It is not
    # inferred from units_per_lot or asserted as the broker's minimum size.
    raw["financial_contract_v17"] = {"family": key[1], "market": key[2], "currency": key[3], "settlement": key[4],
        "cash_multiplier": str(Decimal(1) / basis), "quantity_step": "1", "minimum_quantity": "1",
        "metadata_source": "PPI_QUOTE_BASIS+IOL_T1+POROTA_PAPER_NOMINAL_POLICY:v1"}
    record.update(capability="READY_PAPER_SPOT", iol_contract_review=review)
    _require(not iol_contract_reason(key, contract_for(record)), "IOL_NOMINAL_CONTRACT_INVALID")
    return record


def _load(root):
    path = Path(root) / FILE
    try:
        with path.open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            return {}
        stored = json.loads(data)
        if (isinstance(stored, dict) and stored.get("schema") == SCHEMA
                and isinstance(stored.get("reviews"), dict)):
            # Release coordinates describe a local verdict, never the native
            # market clock. A prior negative must not consume today's turn
            # after a fix. Keep its proof available for local re-evaluation.
            current = inventory._release()
            for row in stored["reviews"].values():
                if (isinstance(row, dict) and row.get("reason") != "RECHECK_NATIVE_BOOK"
                        and any(row.get(k) != current.get(k) for k in ("source_sha", "source_tree"))):
                    row.update(reason="IOL_REVIEW_RELEASE_CHANGED", deferred=True)
            return stored["reviews"]
    except READ_ERRORS:
        pass
    return {}


def _current_projection(connection, key, receipt, now, root, buckets):
    """A later native asset from another collector turn supersedes the review."""
    observed, _ = native_receipt(receipt, key[0])
    _require(receipt["method"] == "get_asset_info" and observed <= now
             and observed.astimezone(BA).date() == now.astimezone(BA).date(),
             "IOL_CATALOG_REVIEW_NOT_CURRENT")
    path = inventory._bucket(root, key[0])
    if path not in buckets:
        buckets[path] = inventory._load(path)
    latest = buckets[path].get(key[0])
    if latest is not None and latest != receipt:
        stamp, asset = native_receipt(latest, key[0])
        if latest["method"] == "get_asset_info" and stamp >= observed:
            _require(stamp != observed or asset == receipt["payload"], "IOL_NATIVE_RECEIPT_CONFLICT")
            # Re-run every identity, term, nominal and ledger check against
            # this actual proof. No combining clocks or fields across reads.
            receipt = latest
    return _project(connection, key, receipt, now)


def reviewed_candidates(connection, store, now, identity):
    """A failed or missing witness never falls back to yesterday's contract."""
    if not getattr(store, "path", None) or (identity and identity[3] not in VENUES):
        return {}
    root = Path(os.getenv("POROTA_IOL_OBSERVATION_ROOT", Path(store.path).parent.parent / "market"))
    references = _load(root)
    selected, buckets = {}, {}
    for label in ("|".join(identity),) if identity else references:
        row = references.get(label)
        if not isinstance(row, dict) or row.get("reason") not in ("RECHECK_NATIVE_BOOK", "IOL_REVIEW_RELEASE_CHANGED"):
            continue
        key = tuple(label.split("|"))
        try:
            selected[key] = _current_projection(connection, key, row["receipt"], now, root, buckets)
        except READ_ERRORS + (IOLRestError,):
            continue
    return selected


def _excluded(connection):
    """Include cold STALE rows for diagnosis. Never turn them into AVAILABLE."""
    rows = connection.execute("""SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,
            f.status,f.capability FROM financial_instrument_catalog f
        WHERE f.instrument_type IN ('ACCIONES','CEDEARS','OBLIGACIONES','BONOS','LETRAS')
          AND f.market='BYMA' AND f.currency IN ('USD_MEP','USD_CCL') AND f.settlement='A-24HS'
          AND f.status IN ('AVAILABLE','STALE') AND f.settlement_source='REQUEST_CANDIDATE'
          AND (f.status='STALE' OR f.capability<>'READY_PAPER_SPOT'
              OR f.ticker GLOB '*[^A-Z0-9._-]*' OR EXISTS (
                SELECT 1 FROM financial_instrument_catalog g WHERE g.ticker=f.ticker AND g.instrument_type=f.instrument_type
                  AND g.status IN ('AVAILABLE','STALE') AND g.currency<>f.currency
                  AND g.currency NOT IN ('','UNKNOWN','NO_VERIFICADO')
                  AND NOT (g.currency='USD' AND g.settlement_source IN
                          ('IOL_COMPLEMENTARY','BYMA_PUBLIC_COMPLEMENTARY'))))""")
    return {"|".join(r[:5]): tuple(r[5:]) for r in rows}


def collect_review(client, *, db_path, root, now=None):
    """Use at most one existing regular discovery slot, never a new client."""
    from iol_market_collector_rc6 import _atomic_json, is_operational_market_window, exact_t1_observation_phase

    at = now or datetime.now(timezone.utc)
    if not is_operational_market_window(at) or exact_t1_observation_phase(at):
        return False
    path = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True, timeout=.2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        pool = _excluded(db)
        if not pool:
            return False
        prior = _load(root)
        reviews, buckets = {}, {}
        release = inventory._release()
        for label in pool:
            row = prior.get(label)
            if isinstance(row, dict):
                try:
                    stamp = aware_datetime(row["checked_at"])
                    if stamp <= at and stamp.astimezone(BA).date() == at.astimezone(BA).date():
                        reviews[label] = row
                        if row.get("reason") == "IOL_REVIEW_RELEASE_CHANGED" and "receipt" in row:
                            # A repaired evaluator can reuse a same-wheel native
                            # response, including its real timestamp. If it
                            # still fails, retain the normal background retry.
                            try:
                                projected = _current_projection(db, tuple(label.split("|")),
                                                                row["receipt"], at, root, buckets)
                            except READ_ERRORS + (IOLRestError,):
                                continue
                            proof = projected["iol_contract_review"]
                            reviews[label] = {**row, **release, "reason": "RECHECK_NATIVE_BOOK",
                                              "deferred": False, "basis": proof["basis"],
                                              "change_hashes": proof["change_hashes"]}
                except READ_ERRORS:
                    pass
        # Invalid transport keys need no provider slot. Keep them visible.
        for label, (state, cap) in pool.items():
            if not SYMBOL.fullmatch(label.split("|")[0]):
                reviews[label] = {"reason": "IOL_SYMBOL_NOT_ROUTABLE", "checked_at": at.isoformat(),
                                  "catalog_status": state, "capability": cap, **release}
        # A newer native contradiction invalidates this asset receipt.
        # Force re-observation on the next turn without touching the veto.
        for rejected in db.execute("""SELECT ticker,instrument_type,market,currency,settlement,rejected_at
                FROM iol_catalog_receipts WHERE currency IN ('USD_MEP','USD_CCL') AND rejected_at IS NOT NULL"""):
            label = "|".join(rejected[:5])
            previous = reviews.get(label, {})
            if previous.get("reason") == "RECHECK_NATIVE_BOOK":
                try:
                    was_rejected = aware_datetime(rejected[5]) >= aware_datetime(previous["receipt"]["received_at"])
                except READ_ERRORS:
                    was_rejected = True
                if was_rejected:
                    previous["deferred"] = True
        due = [label for label in pool if label not in reviews or reviews[label].get("deferred")]
        if not due:
            if reviews != prior:
                _atomic_json(Path(root) / FILE, {"schema": SCHEMA, "reviews": reviews})
            return False
        label = min(due, key=lambda name: (reviews.get(name, {}).get("checked_at", ""),
                                           pool[name][0] != "AVAILABLE", name))
        key = tuple(label.split("|"))
        state, cap = pool[label]
        row = {"catalog_status": state, "capability": cap, "checked_at": at.isoformat(), **release}
        try:
            client.call("get_asset_info", {"symbol": key[0], "market": "BCBA"})
            row["receipt"] = client.last_reference_receipt
            checked = now or datetime.now(timezone.utc)
            projected = _current_projection(db, key, row["receipt"], checked, root, {})
            row.update(reason="RECHECK_NATIVE_BOOK", basis=projected["iol_contract_review"]["basis"],
                       change_hashes=projected["iol_contract_review"]["change_hashes"])
        except (Hold, IOLRestError) as exc:
            reason = str(exc)
            row["reason"] = reason if re.fullmatch(r"[A-Z0-9_]{1,100}", reason) else "IOL_REVIEW_UNAVAILABLE"
            if isinstance(exc, IOLRestError) and "receipt" not in row and exc.status_code != 404:
                row["deferred"] = True
        except READ_ERRORS:
            row["reason"] = "IOL_CATALOG_REVIEW_SOURCE_INVALID"
        reviews[label] = row
        _atomic_json(Path(root) / FILE, {"schema": SCHEMA, "reviews": reviews})
        return True



def catalog_review_status(connection, path, now, keys):
    """A page of independently corroborated variants. No market or entry grant."""
    root = Path(os.getenv("POROTA_IOL_OBSERVATION_ROOT", Path(path).parent.parent / "market"))
    keys = tuple(tuple(key) for key in keys)
    result = visible(connection, root, now, keys)
    if not any(key[3] in VENUES for key in keys if len(key) == 5):
        return result
    reviews = _load(root)
    for key in keys:
        row = reviews.get("|".join(key))
        if not isinstance(row, dict):
            continue
        try:
            checked = aware_datetime(row["checked_at"])
            if checked > now or not re.fullmatch(r"[A-Z0-9_]{1,100}", row["reason"]):
                continue
            if key in result and result[key].get("state") == "FRESH":
                result[key]["contract_reason"] = row["reason"]
                continue
            if key not in result:
                result[key] = {"state": "NO_VERIFICADO", "reason": row["reason"], "source": SOURCE,
                               "checked_at": checked.isoformat()}
        except READ_ERRORS:
            continue
    return result

