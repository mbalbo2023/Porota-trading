"""Read-only IOL inventory evidence. No execution or catalog write authority.

The scanner stores native receipts for selected keys. Scheduled collectors can
corroborate other keys from an asset response with an explicit default term.
Neither cache publication nor a quote timestamp is an asset receipt clock.
"""
from __future__ import annotations
from rc6_iol_observation_paths import observation_root
from rc6_reference_observation_status import CURRENT_REFERENCE_READ_STATES

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from bs_instrument_contracts import aware_datetime
from iol_rest_readonly_rc6 import IOLRestError, SOURCE, SYMBOL
from rc6_market_publication import publish_market_json
from rc6_readonly_unix_transport import _sha

# Match the scanner's one allowed wire alias. A native USD primary or a
# second venue continues to veto the key, including a STALE contradictory row.
IOL_CATALOG_UNAMBIGUOUS = """NOT EXISTS (
    SELECT 1 FROM financial_instrument_catalog c WHERE c.ticker=i.ticker
        AND c.instrument_type=i.instrument_type AND c.status IN ('AVAILABLE', 'STALE')
        AND c.market NOT IN ('', 'UNKNOWN', 'NO_VERIFICADO') AND c.currency NOT IN ('', 'UNKNOWN', 'NO_VERIFICADO')
        AND (c.market<>i.market OR c.currency<>i.currency)
        AND NOT (i.market='BYMA' AND i.currency IN ('USD_MEP','USD_CCL')
                 AND EXISTS(SELECT 1 FROM financial_instrument_catalog p
                    WHERE (p.ticker,p.instrument_type,p.market,p.currency,p.settlement)=
                          (i.ticker,i.instrument_type,i.market,i.currency,i.settlement)
                      AND p.status='AVAILABLE' AND p.settlement_source IN ('PPI_FIELD','REQUEST_CANDIDATE'))
                 AND c.market=i.market AND c.currency='USD'
                 AND c.settlement_source IN ('IOL_COMPLEMENTARY','BYMA_PUBLIC_COMPLEMENTARY')))"""
SCHEMA = "rc6.iol-asset-inventory.v1"
MAX_BUCKET_BYTES = 512 * 1024
ERRORS = (KeyError, TypeError, ValueError, ArithmeticError, OSError, sqlite3.Error)


def _bucket(root, symbol):
    # Fixed number of atomic files. A paged view reads only relevant buckets.
    number = hashlib.sha256(symbol.encode()).digest()[0]
    return Path(root) / f"iol_inventory_{number:02x}.json"


def _load(path):
    try:
        if path.is_symlink():
            return {}
        with path.open("rb") as stream:
            raw = stream.read(MAX_BUCKET_BYTES + 1)
        if len(raw) > MAX_BUCKET_BYTES:
            return {}
        body = json.loads(raw)
        if (isinstance(body, dict) and body.get("schema") == SCHEMA and isinstance(body.get("receipts"), dict)):
            return body["receipts"]
    except ERRORS:
        pass
    return {}


def native_receipt(receipt, symbol):
    """Recheck the complete reference RPC proof, not only a success label."""
    if (not isinstance(receipt, dict) or not SYMBOL.fullmatch(symbol)
            or receipt.get("provider") != SOURCE or receipt.get("consumer") != "collector"
            or receipt.get("method") not in {"get_asset_info", "get_fci_asset_info"}
            or receipt.get("arguments") != {"symbol": symbol, "market": "BCBA"}
            or not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("session_generation", "")))
            or not isinstance(receipt.get("payload"), dict)
            or receipt.get("receipt_sha256") != _sha({k: v for k, v in receipt.items() if k != "receipt_sha256"})):
        raise ValueError("IOL_CATALOG_RECEIPT_INVALID")
    return aware_datetime(receipt["received_at"]), receipt["payload"]


def publish(client, root):
    """Consume only gateway-verified native assets already read in this cycle."""
    items = getattr(client, "catalog_asset_receipts", {})
    if not isinstance(items, dict) or not items:
        return
    pending = {}
    for symbol, receipt in items.items():
        when, _ = native_receipt(receipt, symbol)
        path = _bucket(root, symbol)
        if path not in pending:
            pending[path] = _load(path)
        entries = pending[path]
        if symbol in entries:
            try:
                prior, _ = native_receipt(entries[symbol], symbol)
                if prior >= when:
                    continue
            except ERRORS:
                pass
        entries[symbol] = receipt
    for path, receipts in pending.items():
        document = {"schema": SCHEMA, "receipts": receipts}
        if len(json.dumps(document).encode()) > MAX_BUCKET_BYTES:
            raise ValueError("IOL_CATALOG_INVENTORY_CAPACITY")
        publish_market_json(path, document)
    items.clear()


def _assessment(connection, key, receipt, now):
    from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
    from rc6_iol_market_data import TERMS, validate_asset_identity

    symbol, family, market, _, term = key
    received, asset = native_receipt(receipt, symbol)
    if received > now:
        raise ValueError("IOL_CATALOG_CLOCK_INVALID")
    fields = {"checked_at": received.isoformat(), "source": "IOL_REST", "state": "NO_VERIFICADO"}
    if market != "BYMA" or family in {"FUTUROS", "CAUCIONES"}:
        return {**fields, "reason": "NATIVE_FAMILY_IDENTITY_REQUIRED"}
    if (family == "FCI") != (receipt["method"] == "get_fci_asset_info"):
        return {**fields, "reason": "IOL_CATALOG_FAMILY_SOURCE_UNVERIFIED"}
    try:
        validate_asset_identity(asset, key)
    except IOLRestError as exc:
        return {**fields, "state": "BLOCKED", "reason": str(exc)}
    if term not in TERMS or asset.get("term") != TERMS[term]:
        # The provider's default T1 cannot validate or invalidate a T0 key.
        return {**fields, "reason": "IOL_CATALOG_TERM_UNVERIFIED"}
    current = connection.execute(f"""SELECT i.status,i.last_seen_at,{IOL_CATALOG_UNAMBIGUOUS}
        FROM financial_instrument_catalog i
        WHERE (i.ticker,i.instrument_type,i.market,i.currency,i.settlement)=(?,?,?,?,?)""", key).fetchone()
    if not current or current[0] not in CURRENT_REFERENCE_READ_STATES:
        return {**fields, "reason": "PPI_CATALOG_NOT_AVAILABLE"}
    if not current[2]:
        return {**fields, "state": "BLOCKED", "reason": "PPI_WIRE_IDENTITY_AMBIGUOUS"}
    if aware_datetime(current[1]) > received:
        return {**fields, "reason": "PPI_LINEAGE_NEWER_THAN_REVIEW"}
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='iol_catalog_receipts'").fetchone():
        veto = connection.execute("""SELECT rejected_at FROM iol_catalog_receipts
            WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)""", key).fetchone()
        if veto and veto[0] and aware_datetime(veto[0]) >= received:
            return {**fields, "state": "BLOCKED", "reason": "IOL_NEWER_NATIVE_REJECTION"}
    fresh = (now - received).total_seconds() <= PAPER_PPI_IDENTITY_LKG_SECONDS
    return {**fields, "asset_received_at": received.isoformat(), "settlement_received_at": received.isoformat(),
            "state": "FRESH" if fresh else "STALE", "reason": "IOL_ASSET_EXACT" if fresh else "IOL_ASSET_EXPIRED"}


def visible(connection, root, now, keys):
    if len(keys) > 10:
        raise ValueError("IOL_CATALOG_PAGE_TOO_LARGE")
    result, buckets = {}, {}
    for key in keys:
        if len(key) != 5 or not isinstance(key[0], str):
            continue
        path = _bucket(root, key[0])
        if path not in buckets:
            buckets[path] = _load(path)
        receipt = buckets[path].get(key[0])
        if not receipt:
            continue
        try:
            result[key] = _assessment(connection, key, receipt, now)
        except ERRORS:
            result[key] = {"state": "NO_VERIFICADO", "reason": "IOL_CATALOG_RECEIPT_INVALID", "source": "IOL_REST"}
    return result


# Native scanner and collector inventory use the existing fourteen-day
# instrument identity lifetime. This policy is independent of any archived
# provider source label. Native clocks, not cache publication, own the age.
IOL_NATIVE_IDENTITY_MAX_AGE_SECONDS = 14 * 86400
NATIVE_T1_MAX_ROWS = 20_000


# A verified reference is a bootstrap witness, never a quote or an order.
# Preserve the original catalog rows and the old ledger. The exact native
# projection is recomputed from the current receipt + SQLite vetoes.
NATIVE_SPOT_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
NATIVE_SPOT_SOURCE = "IOL_REST_ASSET + BYMA_SPOT_UNIT_CONVENTION"
_NATIVE_SPOT_LEDGER_REASONS = frozenset({"PPI_PRIMARY_IDENTITY_NOT_VERIFIED", "PPI_FRESHNESS_STALE"})


def native_spot_receipt(key, receipt, now, lineage):
    from rc6_iol_market_data import TERMS, validate_asset_identity, _one_rest_lot

    seen, asset = native_receipt(receipt, key[0])
    if (receipt["method"] != "get_asset_info" or key[1] not in NATIVE_SPOT_FAMILIES
            or key[2] != "BYMA" or key[4] not in TERMS
            or asset.get("term") != TERMS[key[4]] or not _one_rest_lot(asset.get("units_per_lot"))
            or not aware_datetime(lineage) <= seen <= now
            or (now - seen).total_seconds() > IOL_NATIVE_IDENTITY_MAX_AGE_SECONDS):
        raise ValueError("IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED")
    validate_asset_identity(asset, key)
    return seen


# Cache compact structural witnesses only for bulk scanner/scope planning.
# No full payloads are retained. SQLite ledger, ambiguity, rejection, time,
# and single-key exact quote admission are never served from this cache.
from collections import OrderedDict
import stat

_NATIVE_SPOT_WITNESSES = OrderedDict()
_NATIVE_SPOT_CACHE_LIMIT = 20_000


def _native_bucket_token(path):
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_size <= MAX_BUCKET_BYTES:
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except OSError:
        pass
    return None


def _remember_native_witness(key, value):
    _NATIVE_SPOT_WITNESSES[key] = value
    _NATIVE_SPOT_WITNESSES.move_to_end(key)
    if len(_NATIVE_SPOT_WITNESSES) > _NATIVE_SPOT_CACHE_LIMIT:
        _NATIVE_SPOT_WITNESSES.popitem(last=False)


def _native_raw_allowed(raw, source):
    from rc6_contract_bridge import hard_blocked_bridge
    origin = "IOL_COMPLEMENTARY" if source == "IOL_COMPLEMENTARY" else "PPI_PRIMARY"
    return (isinstance(raw, dict) and raw.get("_discovery_source") == origin
            and not raw.get("_contract_conflicts") and not hard_blocked_bridge(raw.get("_contract_bridge"))
            and not raw.get("financial_contract_v17") and not raw.get("paper_family_contract_v1"))


def native_spot_candidates(connection, store, now, identity=None, *, compact=False):
    """Current native one-unit asset proof with mandatory SQLite veto checks.

    Bulk planning considers new IOL hints only. Existing archived hints are
    requalified on the single exact read without scanning historic inventory
    a second time. Neither raw provenance nor ledger rows are rewritten.
    Compact planning carries only hashes, never executable contract proof.
    """
    from rc6_performance.costs import local_etf_reference_keys

    if not getattr(store, "path", None) or (identity and identity[1] not in NATIVE_SPOT_FAMILIES):
        return {}
    local_etfs = set(local_etf_reference_keys(now))
    root = observation_root(Path(store.path).parent.parent / "market")
    scope = "" if identity is None else "AND (f.ticker,f.instrument_type,f.market,f.currency,f.settlement)=(?,?,?,?,?)"
    sources = "'IOL_COMPLEMENTARY'" if identity is None else "'IOL_COMPLEMENTARY','PPI_FIELD','REQUEST_CANDIDATE'"
    has_rejections = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='iol_catalog_receipts'").fetchone()
    rejected_column = "r.rejected_at" if has_rejections else "NULL"
    receipt_join = "LEFT JOIN iol_catalog_receipts r USING(ticker,instrument_type,market,currency,settlement)" if has_rejections else ""
    rows = connection.execute(f"""SELECT f.*, p.detail AS native_ledger_detail,
        p.can_simulate AS native_ledger_allowed, {rejected_column} AS native_rejected_at
        FROM financial_instrument_catalog f JOIN candidate_identity_v2 p
        USING(ticker,instrument_type,market,currency,settlement) {receipt_join}
        WHERE f.settlement_source IN ({sources})
          AND f.instrument_type IN ('ACCIONES','CEDEARS','ETFS')
          AND f.market='BYMA' AND f.currency IN ('ARS','USD','USD_MEP','USD_CCL')
          AND f.settlement IN ('INMEDIATA','A-24HS') AND f.status='AVAILABLE'
          AND f.capability='READY_PAPER_SPOT' AND p.status='AVAILABLE'
          AND NOT EXISTS (SELECT 1 FROM financial_instrument_catalog c
            WHERE c.ticker=f.ticker AND c.status IN ('AVAILABLE','STALE')
              AND c.market NOT IN ('','UNKNOWN','NO_VERIFICADO')
              AND c.currency NOT IN ('','UNKNOWN','NO_VERIFICADO')
              AND (c.instrument_type<>f.instrument_type OR c.market<>f.market OR c.currency<>f.currency))
          {scope} LIMIT ?""", (*(() if identity is None else tuple(identity)), NATIVE_T1_MAX_ROWS + 1)).fetchall()
    if len(rows) > NATIVE_T1_MAX_ROWS:
        return {}
    rows.sort(key=lambda row: hashlib.sha256(row["ticker"].encode()).digest()[0])
    result, active_bucket, token, bucket_contents = {}, None, None, None
    for row in rows:
        key = tuple(row[name] for name in ("ticker", "instrument_type", "market", "currency", "settlement"))
        reasons = set(str(row["native_ledger_detail"]).split(";"))
        source = row["settlement_source"]
        if source == "IOL_COMPLEMENTARY":
            eligible = (row["native_ledger_allowed"] == 0 and reasons <= _NATIVE_SPOT_LEDGER_REASONS
                        and "PPI_PRIMARY_IDENTITY_NOT_VERIFIED" in reasons)
        else:
            eligible = (row["native_ledger_allowed"] == 1 and reasons == {"READY_PAPER_SPOT"}
                        or row["native_ledger_allowed"] == 0 and reasons and reasons <= {
                            "PPI_FRESHNESS_STALE", "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"})
        if key in local_etfs or not eligible or not SYMBOL.fullmatch(key[0]):
            continue
        try:
            record = dict(row)
            metadata = record.pop("metadata_json")
            metadata_hash = hashlib.sha256(metadata.encode()).hexdigest()
            bucket = _bucket(root, key[0])
            if bucket != active_bucket:
                active_bucket, token, bucket_contents = bucket, _native_bucket_token(bucket), None
            if token is None:
                continue
            cache_key = (bucket, key)
            basis = (token, metadata_hash, source, record["last_seen_at"])
            prior = _NATIVE_SPOT_WITNESSES.get(cache_key) if compact else None
            if prior is not None and prior[0] == basis:
                witness = prior[1]
            else:
                witness, receipt, raw = None, None, None
                try:
                    raw = json.loads(metadata)
                    if not _native_raw_allowed(raw, source):
                        raise ValueError("IOL_NATIVE_CATALOG_CONTRACT_VETO")
                    if bucket_contents is None:
                        bucket_contents = _load(bucket)
                        if _native_bucket_token(bucket) != token:
                            # Publication raced the read; fail closed this pass.
                            bucket_contents, token = {}, None
                            continue
                    receipt = bucket_contents.get(key[0])
                    cutoff = aware_datetime(receipt["received_at"]) if compact else now
                    seen = native_spot_receipt(key, receipt, cutoff, record["last_seen_at"])
                    witness = (seen, receipt["receipt_sha256"])
                except ERRORS + (IOLRestError,):
                    pass
                if compact:
                    _remember_native_witness(cache_key, (basis, witness))
            if witness is None:
                continue
            seen, receipt_hash = witness
            if not seen <= now or (now - seen).total_seconds() > IOL_NATIVE_IDENTITY_MAX_AGE_SECONDS:
                continue
            if record["native_rejected_at"] and aware_datetime(record["native_rejected_at"]) >= seen:
                continue
            if compact:
                record["raw"] = {"catalog_metadata_sha256": metadata_hash}
                record["iol_native_spot_witness"] = {"receipt_sha256": receipt_hash, "received_at": seen.isoformat()}
            else:
                record["raw"] = raw
                record["iol_native_spot_receipt"] = receipt
            result[key] = record
        except ERRORS + (IOLRestError,):
            continue
    return result


def native_t1_reference_keys(connection, root, now, *, candidates=None,
                             max_rows=NATIVE_T1_MAX_ROWS):
    """Exact native IOL T+1 evidence for restricted reference sessions.

    Catalog coordinates are request hints and collision/veto constraints only.
    A catalog source string (of any provider) cannot qualify a native read.
    The scanner persists an exact-key dual receipt, or the collector supplies
    an authenticated-gateway reference receipt with explicit default T1.
    Process one bucket at a time: at most 256 bounded files, no retained
    inventory or authority across refreshes.
    """
    from collections import defaultdict
    from iol_market_collector_rc6 import (exact_t1_observation_phase,
                                           is_verified_t1_reference_window)
    from rc6_iol_catalog_receipt import clocks
    from rc6_iol_market_data import validate_asset_identity

    cutoff = aware_datetime(now)
    if not exact_t1_observation_phase(cutoff):
        return frozenset()
    has_receipts = connection.execute("""SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='iol_catalog_receipts'""").fetchone() is not None
    columns = ("r.asset_received_at,r.settlement_received_at,r.asset_sha256,"
               "r.settlement_sha256,r.rejected_at" if has_receipts
               else "NULL,NULL,NULL,NULL,NULL")
    join = ("LEFT JOIN iol_catalog_receipts r "
            "USING(ticker,instrument_type,market,currency,settlement)"
            if has_receipts else "")
    with closing(connection.cursor()) as cursor:
        cursor.row_factory = None
        rows = cursor.execute(f"""SELECT i.ticker,i.instrument_type,i.market,i.currency,
            i.settlement,i.status,i.last_seen_at,{columns}
            FROM financial_instrument_catalog i {join}
            WHERE i.status IN ('AVAILABLE','STALE') AND i.market='BYMA'
              AND i.settlement='A-24HS' ORDER BY i.ticker LIMIT ?""",
            (max_rows + 1,)).fetchall()
    if len(rows) > max_rows:
        raise ValueError("LATE_CATALOG_CAPACITY_UNVERIFIED")

    # Same native symbol/market/term cannot choose between competing family
    # or currency keys. Even a stale conflicting coordinate remains a veto.
    by_symbol = defaultdict(list)
    for row in rows:
        by_symbol[row[0]].append(row)
    buckets = defaultdict(list)
    for symbol, siblings in by_symbol.items():
        if len(siblings) != 1 or not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
            continue
        row = siblings[0]
        key = tuple(row[:5])
        if (row[5] != "AVAILABLE" or key[3] not in {"ARS", "USD", "USD_MEP", "USD_CCL"}
                or not is_verified_t1_reference_window(cutoff, family=key[1], market=key[2],
                    settlement=key[4], native_receipt=True)
                or (candidates is not None and key not in candidates)):
            continue
        buckets[_bucket(root, symbol) if root is not None else None].append(row)

    verified = set()
    for bucket, matches in buckets.items():
        passive = _load(bucket) if bucket is not None else {}
        for row in matches:
            key = tuple(row[:5])
            try:
                seen = aware_datetime(row[6])
                rejected = aware_datetime(row[11]) if row[11] else None
                if seen > cutoff or rejected is not None and rejected > cutoff:
                    continue
                native = clocks(dict(zip(
                    ("asset_received_at", "settlement_received_at", "asset_sha256", "settlement_sha256"),
                    row[7:11])), cutoff)
                source = native[0] if native else None
                receipt = passive.get(key[0])
                if receipt:
                    stamp, asset = native_receipt(receipt, key[0])
                    if stamp > cutoff:
                        continue
                    if receipt["method"] != "get_asset_info":
                        # A newer contradictory family receipt invalidates the
                        # old exact key; an FCI receipt cannot attest spot T1.
                        if source is None or stamp >= source:
                            continue
                    else:
                        try:
                            validate_asset_identity(asset, key)
                        except IOLRestError:
                            if source is None or stamp >= source:
                                continue
                        else:
                            # A different default term does not invalidate a
                            # scanner's independently proven exact book term.
                            if asset.get("term") == "T1" and (source is None or stamp > source):
                                source = stamp
                if (source is not None and seen <= source <= cutoff
                        and (rejected is None or rejected < source)
                        and (cutoff - source).total_seconds() <= IOL_NATIVE_IDENTITY_MAX_AGE_SECONDS):
                    verified.add(key)
            except ERRORS:
                # Invalid native proof, chronology or veto is never a fallback
                # to a catalog provenance string.
                continue
    return frozenset(verified)


def cold_asset(client, *, db_path, root, cycle, now=None):
    """Rotate one unconfirmed key. Skip renewed keys, including other consumers."""
    from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
    from iol_market_collector_rc6 import is_operational_market_window, exact_t1_observation_phase

    at = now or datetime.now(timezone.utc)
    if not is_operational_market_window(at) or exact_t1_observation_phase(at):
        return False
    path = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True, timeout=.2)) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(f"""SELECT i.ticker,i.instrument_type,i.market,i.currency,i.settlement,i.settlement_source,i.last_seen_at
            FROM financial_instrument_catalog i LEFT JOIN iol_catalog_receipts r
            USING(ticker,instrument_type,market,currency,settlement)
            WHERE i.instrument_type IN ('ACCIONES','CEDEARS','ETFS','BONOS','LETRAS','OBLIGACIONES','OPCIONES')
              AND i.status='AVAILABLE' AND i.market='BYMA' AND i.settlement IN ('INMEDIATA','A-24HS')
              AND i.currency IN ('ARS','USD','USD_MEP','USD_CCL')
              AND (i.settlement_source IN ('PPI_FIELD','REQUEST_CANDIDATE') OR
                   (i.settlement_source='IOL_COMPLEMENTARY' AND i.instrument_type IN ('ACCIONES','CEDEARS','ETFS')))
              AND ((julianday(?) - julianday(i.last_seen_at))*86400>? OR i.settlement_source='IOL_COMPLEMENTARY')
              AND (r.asset_received_at IS NULL OR r.rejected_at>=r.asset_received_at
                   OR (julianday(?) - julianday(r.asset_received_at))*86400>?)
              AND {IOL_CATALOG_UNAMBIGUOUS}
            ORDER BY row_number() OVER (PARTITION BY i.instrument_type ORDER BY i.ticker,i.currency,i.settlement),
                     i.instrument_type""", (at.isoformat(), PAPER_PPI_IDENTITY_LKG_SECONDS,
                                             at.isoformat(), PAPER_PPI_IDENTITY_LKG_SECONDS)).fetchall()
        if not rows:
            return False
        start = int(cycle.get("catalog_cursor", 0)) % len(rows)
        # A discovery slot does bounded local work even after most keys
        # have already been corroborated by regular collection.
        for i in range(start, start + min(len(rows), 10)):
            row = rows[i % len(rows)]
            key = tuple(row[:5])
            cycle["catalog_cursor"] = (i + 1) % len(rows)
            if not SYMBOL.fullmatch(key[0]):
                continue
            if row[5] == "IOL_COMPLEMENTARY":
                try:
                    native_spot_receipt(key, _load(_bucket(root, key[0])).get(key[0]), at, row[6])
                except ERRORS + (IOLRestError,):
                    pass
                else:
                    if visible(db, root, at, [key]).get(key, {}).get("state") == "FRESH":
                        continue
            elif visible(db, root, at, [key]).get(key, {}).get("state") == "FRESH":
                continue
            try:
                client.call("get_asset_info", {"symbol": key[0], "market": "BCBA"})
            except IOLRestError:
                # No early retries and no claim that a failed lookup was a renewal.
                pass
            return True
    return False


SUMMARY = "iol_catalog_assessments_latest.json"
SUMMARY_SCHEMA = "rc6.iol-static-catalog-assessment.v1"


def _release():
    result = {}
    for name, variable in (("source_sha", "POROTA_BUILD_SHA"), ("source_tree", "POROTA_CANDIDATE_TREE_SHA")):
        value = os.getenv(variable, "")
        if re.fullmatch("[0-9a-f]{40}", value):
            result[name] = value
    return result


def family_catalog_assessments(path, now):
    """Read one bounded, versioned aggregate. No scanning from a dashboard page."""
    from bs_instrument_contracts import FAMILIES

    root = observation_root(Path(path).parent.parent / "market")
    try:
        with (root / SUMMARY).open("rb") as stream:
            data = stream.read(32 * 1024 + 1)
        if len(data) > 32 * 1024:
            return {}
        doc = json.loads(data)
        groups = doc["families"]
        stamp = aware_datetime(doc["assessment_at"])
        if (doc["schema"] != SUMMARY_SCHEMA or stamp > now or doc["entry_authority"] is not False
                or any(doc.get(field) != value for field, value in _release().items())
                or doc["sha256"] != _sha({k: v for k, v in doc.items() if k != "sha256"})
                or not isinstance(groups, dict) or not groups.keys() <= FAMILIES):
            return {}
        for item in groups.values():
            if (item["assessment_at"] != doc["assessment_at"]
                    or any(type(item[field]) is not int for field in ("contract_verified", "corroborated", "checked"))
                    or not 0 <= item["contract_verified"] <= item["corroborated"] <= item["checked"]
                    or item["source_as_of"] and aware_datetime(item["source_as_of"]) > stamp):
                return {}
        return groups
    except ERRORS:
        return {}


def _prior_debt_witness(connection, key, now):
    """Read the last exact native book from before catalog receipts existed."""
    from rc6_fixed_income_iol_evidence import MAX_BOOK_BYTES, iol_native_book_fields
    raw = connection.execute("""SELECT observed_at,source,metadata_source,
        CASE WHEN length(CAST(iol_native_rest_book AS BLOB))<=? THEN iol_native_rest_book END
        FROM market_snapshots INDEXED BY idx_snapshot_identity
        WHERE (symbol,asset_class,market,currency,settlement)=(?,?,?,?,?)
        ORDER BY id DESC LIMIT 1""", (MAX_BOOK_BYTES + 100, *key)).fetchone()
    if raw and raw[1] == "PRODUCTION_PAPER" and raw[2] == SOURCE and raw[3]:
        book = json.loads(raw[3])
        native = iol_native_book_fields(book, key)
        if aware_datetime(native["observed_at"]) == aware_datetime(raw[0]) <= now:
            return book
    return None


def _assess(connection, row, selected, root, now, cache):
    from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS, quote_terms
    from rc6_iol_catalog_receipt import clocks
    from rc6_fixed_income_iol_evidence import iol_contract_reason

    key = tuple(row[:5])
    family = key[1]
    if family in {"FUTUROS", "CAUCIONES"}:
        return None, False, "NATIVE_FAMILY_IDENTITY_REQUIRED"
    if row["status"] not in CURRENT_REFERENCE_READ_STATES:
        return None, False, "PPI_CATALOG_NOT_AVAILABLE"
    if not row["wire_ok"] or "AMBIG" in str(row["detail"]).upper():
        return None, False, "PPI_WIRE_IDENTITY_AMBIGUOUS"
    record = dict(row)
    native = clocks(record, now)
    source = native[0] if native else None
    rejected = aware_datetime(row["rejected_at"]) if row["rejected_at"] else None
    prior = None
    if (not source and not rejected and not row["asset_received_at"]
            and family in {"BONOS", "LETRAS", "OBLIGACIONES"}):
        prior = _prior_debt_witness(connection, key, now)
        if prior:
            source = aware_datetime(prior["asset_received_at_utc"])
    bucket = _bucket(root, key[0])
    if bucket not in cache:
        cache[bucket] = _load(bucket)
    receipt = cache[bucket].get(key[0])
    if receipt:
        passive = _assessment(connection, key, receipt, now)
        if passive.get("asset_received_at"):
            witnessed = aware_datetime(passive["asset_received_at"])
            if not source or witnessed > source:
                source = witnessed
        elif passive["state"] == "BLOCKED" and (not source or aware_datetime(passive["checked_at"]) >= source):
            return None, False, passive["reason"]
    if rejected and (not source or rejected >= source):
        return None, False, "IOL_NEWER_NATIVE_REJECTION"
    if not source or source < aware_datetime(row["last_seen_at"]):
        return None, False, "IOL_EXACT_ASSET_REQUIRED"
    if (now - source).total_seconds() > PAPER_PPI_IDENTITY_LKG_SECONDS:
        return source, False, "IOL_ASSET_EXPIRED"
    if key not in selected:
        return source, True, "STATIC_CONTRACT_UNVERIFIED"
    terms = quote_terms(selected[key], now=now, iol_live_settlement=True)
    spec = terms.get("contract")
    if terms["opening_block_reason"] or not spec or spec.key != key:
        return source, True, "STATIC_CONTRACT_UNVERIFIED"
    if family in {"BONOS", "LETRAS", "OBLIGACIONES"}:
        if error := iol_contract_reason(key, spec):
            return source, True, error
        asset = None
        if receipt and source == aware_datetime(receipt["received_at"]):
            asset = receipt["payload"]
        elif prior and source == aware_datetime(prior["asset_received_at_utc"]):
            asset = prior["asset"]
        if asset is not None:
            from rc6_fixed_income_iol_evidence import iol_book_contract_units
            if asset.get("units_per_lot") is None:
                return source, True, "IOL_NOMINAL_BASIS_UNVERIFIED"
            try:
                iol_book_contract_units({"asset": asset}, spec)
            except ValueError:
                return source, True, "IOL_NOMINAL_BASIS_UNVERIFIED"
    if spec.expires_at and aware_datetime(spec.expires_at) <= now:
        return source, True, "STATIC_CONTRACT_EXPIRED"
    return source, True, "STATIC_CONTRACT_VERIFIED"


def assess_families(db_path, root, *, now=None):
    """Re-evaluate available evidence without renewing PPI or changing the candidate ledger."""
    from collections import Counter
    from types import SimpleNamespace
    from bs_instrument_contracts import family_name
    from bu_instrument_catalog import iol_spot_catalog

    at = now or datetime.now(timezone.utc)
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"

    def readonly():
        db = sqlite3.connect(uri, uri=True, timeout=.2)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

    store = SimpleNamespace(path=db_path, connect=readonly)
    grouped, counts, cache = {}, {}, {}
    outside_scope = 0
    with closing(readonly()) as db:
        version = db.execute("PRAGMA schema_version").fetchone()[0]
        selected = iol_spot_catalog(store, now=at, include_contracts=True)
        rows = db.execute(f"""SELECT i.ticker,i.instrument_type,i.market,i.currency,i.settlement,
            i.status,i.last_seen_at,p.detail,r.asset_received_at,r.settlement_received_at,
            r.asset_sha256,r.settlement_sha256,r.rejected_at,{IOL_CATALOG_UNAMBIGUOUS} wire_ok
            FROM financial_instrument_catalog i
            LEFT JOIN candidate_identity_v2 p USING(ticker,instrument_type,market,currency,settlement)
            LEFT JOIN iol_catalog_receipts r USING(ticker,instrument_type,market,currency,settlement)""")
        for row in rows:
            try:
                family = family_name("FCI" if row[1] == "FCI_LOCAL" else row[1])
            except ValueError:
                outside_scope += 1
                continue
            group = grouped.setdefault(family, {"checked": 0, "corroborated": 0, "contract_verified": 0,
                                                "assessment_at": at.isoformat(), "source_as_of": None})
            group["checked"] += 1
            try:
                observed, fresh, reason = _assess(db, row, selected, root, at, cache)
            except ERRORS:
                observed, fresh, reason = None, False, "IOL_CATALOG_RECEIPT_INVALID"
            if observed and (not group["source_as_of"] or observed > aware_datetime(group["source_as_of"])):
                group["source_as_of"] = observed.isoformat()
            group["corroborated"] += int(fresh)
            group["contract_verified"] += int(reason == "STATIC_CONTRACT_VERIFIED")
            counts.setdefault(family, Counter())[reason] += 1
        if version != db.execute("PRAGMA schema_version").fetchone()[0]:
            raise ValueError("IOL_CATALOG_SCHEMA_CHANGED")
    for family, item in grouped.items():
        item["reason"] = counts[family].most_common(1)[0][0]
        item["reasons"] = dict(counts[family])
    results = {"schema": SUMMARY_SCHEMA, "assessment_at": at.isoformat(), "entry_authority": False,
               "families": grouped, "outside_family_scope": outside_scope, **_release()}
    publish_market_json(Path(root) / SUMMARY, {**results, "sha256": _sha(results)})
    return grouped
