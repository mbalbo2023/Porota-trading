"""Read-only bridge from existing runtime snapshots to read-only PAPER observation plans."""
from datetime import timedelta
import sqlite3
import json
from pathlib import Path
from time import monotonic
from rc6_signal_contracts import CONFIRMED_INTRADAY_PRICE_STATES, CONFIRMED_INTERVAL_VOLUME
from rc6_workspace_identity_contract import exact_paper_ledger_zero
from rc6_operational_market_profile import current_source_scope
from .common import identity, stamp


# The catalogue needs its full safety bound. Observation sources can carry
# tens of thousands of same-day rows, while only the latest bounded slice is
# used for observation planning. A source cap reserves time for the following SQLite stages.
OBSERVATION_SOURCE_CAP = 3000


def read_runtime(database, *, as_of, row_limit=20000, query_budget_seconds=0.5,
                 diagnostics=None, market_provider="PPI", live_selection=False, tenure_quotes=None):
    """No schema/init/writer, history ingestion, provider calls or broker creation.

    Current revisions require last_verified_at at/before cutoff; older values
    cannot be reconstructed from mutable rows. Partial coverage is explicit.
    """
    at = stamp(as_of)
    current_scope = current_source_scope(at)
    legacy_replay = market_provider != "IOL_REST" and not current_scope
    if not 1 <= row_limit <= 50000 or not 0 < query_budget_seconds <= 2:
        raise ValueError("INVALID_READ_BUDGET")
    if type(live_selection) is not bool or (live_selection and market_provider != "IOL_REST"):
        raise ValueError("LIVE_SELECTION_REQUIRES_IOL")
    observation_limit = min(row_limit, OBSERVATION_SOURCE_CAP)
    path = Path(database).resolve(strict=True)
    connection = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.005)
    connection.row_factory = sqlite3.Row
    connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024**2)
    try:
        connection.execute("PRAGMA query_only=ON")
        # One WAL snapshot for all safety, catalogue and observation reads.
        # Release it before the much larger in-memory observation conversion.
        connection.execute("BEGIN")
        deadline = monotonic()+query_budget_seconds
        interrupted_by_deadline = False
        if diagnostics is not None:
            diagnostics.update(budget_ms=round(query_budget_seconds*1000), stages=[])

        def progress():
            nonlocal interrupted_by_deadline
            if monotonic() > deadline:
                interrupted_by_deadline = True
                return 1
            return 0

        def read_rows(stage, sql, parameters=()):
            started = monotonic() if diagnostics is not None else None
            rows = []
            error = None
            try:
                if diagnostics is not None:
                    diagnostics.setdefault("plans", {})[stage] = [
                        str(row[3])[:120] for row in connection.execute(
                            "EXPLAIN QUERY PLAN " + sql, parameters)]
                for row in connection.execute(sql, parameters):
                    rows.append(row)
                return rows
            except sqlite3.Error as exc:
                error = exc
                # Preserve the SQLite class/code while adding only bounded,
                # non-sensitive stage context for the fail-closed status.
                exc.rc6_stage = stage
                exc.rc6_deadline_expired = interrupted_by_deadline
                raise
            finally:
                if diagnostics is not None:
                    detail = {"stage": stage, "elapsed_ms": round((monotonic()-started)*1000, 3),
                              "rows": (rows[0]["packed_rows"] if rows and "packed_rows" in rows[0].keys() else len(rows)),
                              "remaining_ms": round(max(0, deadline-monotonic())*1000, 3),
                              "deadline_elapsed": monotonic() > deadline,
                              "interrupted_by_deadline": interrupted_by_deadline}
                    if error is not None:
                        detail["sqlite_errorname"] = getattr(error, "sqlite_errorname", "SQLITE_UNKNOWN")
                    diagnostics["stages"].append(detail)

        def packed_rows(stage, fields, sql, parameters, maximum):
            # Encode in SQLite once. Decode outside the SQL/WAL transaction:
            # thousands of Python Row allocations used most of the 2s budget
            # before the intraday stage could finish on the single-core host.
            row=read_rows(stage,"SELECT COUNT(*) packed_rows,json_group_array(json_array("+
                fields+")) packed_payload FROM ("+sql+")",parameters)[0]
            if row["packed_rows"]>maximum:
                raise ValueError("FULL_CATALOG_READ_TRUNCATED" if stage=="CATALOG_FULL" else stage+"_READ_TRUNCATED")
            return row["packed_payload"]

        connection.set_progress_handler(progress, 1000)
        if not exact_paper_ledger_zero(connection):
            raise ValueError("PAPER_SAFETY_REQUIRED")
        # The live planner consumes the READY projection. Only the archive
        # uses the full catalogue, so it derives READY from its single read.
        catalog_fields="ticker,instrument_type,market,currency,settlement,status,capability"
        catalog_stage = "CATALOG_READY" if live_selection else "CATALOG_FULL"
        catalog_filter = (" WHERE status='AVAILABLE' AND substr(upper(capability),1,11)='READY_PAPER'"
                          if live_selection else "")
        catalog_payload = packed_rows(catalog_stage, catalog_fields, "SELECT "+catalog_fields+
            " FROM financial_instrument_catalog" + catalog_filter +
            " ORDER BY instrument_type,market,currency,ticker,settlement LIMIT ?",
            (row_limit+1,),row_limit)
        opened_rows = read_rows("OPEN_POSITIONS", """SELECT symbol,asset_class,market,currency,settlement
            FROM paper_positions WHERE status='OPEN' ORDER BY paper_id LIMIT ?""", (row_limit+1,))
        if len(opened_rows) > row_limit:
            raise ValueError("OPEN_POSITION_READ_TRUNCATED")
        tables = {r[0] for r in read_rows("SCHEMA_TABLES", "SELECT name FROM sqlite_master WHERE type='table'")}
        contracts_rows = []
        contracts_payload = None
        intraday_rows = []
        snapshot_rows = []
        iol_windows = {}
        iol_capacity_cycles = []
        if market_provider == "IOL_REST":
            from .iol_capacity import read_cycles, safe_iol_capacity

            iol_capacity_cycles = read_cycles(connection, through=at)
        if market_provider == "IOL_REST" and "market_snapshots" in tables:
            from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
            from rc6_iol_intraday import FRESH_SECONDS, inputs, quote_matches, read_windows
            from rc6_signal_contracts import event_window_contract
            capacity = safe_iol_capacity(iol_capacity_cycles, as_of=at)
            identities = capacity.get("measured_identities")
            if live_selection and identities is None:
                # No identity can enter the live selector using an
                # unaccredited capacity cut. Keep the catalogue and reasons
                # visible without a wholesale trade archive read.
                identities = ()
            for key, window in read_windows(connection, at, identities=identities).items():
                points, _ = inputs(window)
                if not event_window_contract(points, at)["passed"]:
                    continue
                if (at - stamp(points[-1]["event_at"])).total_seconds() > FRESH_SECONDS:
                    continue
                row = latest_quote_row(connection,
                    dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), key)))
                if row:
                    quote = quote_from_snapshot(row)
                    if (quote_matches(quote, window) and not quote.opening_block_reason
                            and not quote.time_error(at.isoformat(), require_trade=True)
                            and 0 < quote.bid <= quote.ask and min(quote.bid_size, quote.ask_size) > 0):
                        iol_windows[key] = {"samples": [p["event_at"] for p in points],
                            "book_at": quote.book_at, "received_at": quote.observed_at}
        if legacy_replay and "ppi_intraday_points" in tables:
            if "ppi_intraday_contract_state" in tables:
                contract_fields="symbol,asset_class,market,currency,settlement,state,last_source_at,checked_at"
                contracts_payload = packed_rows("INTRADAY_CONTRACTS",contract_fields,
                    "SELECT "+contract_fields+" FROM ppi_intraday_contract_state LIMIT ?",
                    (row_limit+1,),row_limit)
            intraday_fields="symbol,asset_class,market,currency,settlement,event_at,first_received_at,last_verified_at,price,volume,source"
            intraday_payload = packed_rows("INTRADAY_POINTS", intraday_fields, """SELECT symbol,asset_class,market,currency,settlement,
                event_at,first_received_at,last_verified_at,price,volume,source FROM ppi_intraday_points
                WHERE julianday(event_at)>=julianday(?) AND julianday(event_at)<=julianday(?)
                  AND julianday(first_received_at)<=julianday(?)
                  AND julianday(last_verified_at)<=julianday(?)
                ORDER BY julianday(event_at) DESC LIMIT ?""", (at.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
                                                    at.isoformat(), at.isoformat(), at.isoformat(), observation_limit+1),observation_limit+1)
        if "market_snapshots" in tables:
            day_start = at.replace(hour=0, minute=0, second=0, microsecond=0)
            snapshot_start = max(day_start, at - timedelta(seconds=120)) if live_selection else day_start
            columns = {column["name"] for column in connection.execute("PRAGMA table_info(market_snapshots)")}
            metadata_source = "metadata_source" if "metadata_source" in columns else "NULL"
            # Exclude retired Current/Book observations before LIMIT: a stale
            # provider burst must not starve native IOL rows in the radar.
            # Unknown source rows keep their existing fail-closed semantics.
            source_filter = ("AND substr(metadata_source,1,12) IS NOT 'PPI_CATALOG:'"
                             if current_scope and "metadata_source" in columns else "")
            snapshot_rows = read_rows("MARKET_SNAPSHOTS", f"""SELECT symbol,asset_class,market,currency,settlement,
                last,trade_at,book_at,observed_at,bid,ask,bid_size,ask_size,last_kind,
                {metadata_source} AS metadata_source, id AS receipt_id FROM market_snapshots NOT INDEXED
                WHERE id >= (SELECT MIN(id) FROM market_snapshots
                    WHERE julianday(observed_at)<=julianday(?)
                      AND julianday(observed_at)>=julianday(?))
                  AND julianday(observed_at)<=julianday(?)
                  AND julianday(observed_at)>=julianday(?)
                  {source_filter}
                ORDER BY id DESC LIMIT ?""", (at.isoformat(),
                    snapshot_start.isoformat(), at.isoformat(), snapshot_start.isoformat(),
                    observation_limit+1))
            if tenure_quotes is not None and market_provider == "IOL_REST":
                from co_market_sessions_hf6 import byma_paper_spot_open
                if byma_paper_spot_open(at) and {"contract_json", "iol_trade_evidence", "opening_block_reason"} <= columns:
                    books = {}
                    try:
                        _read_tenure_books(connection, snapshot_rows[:observation_limit], at, books)
                    except sqlite3.Error as exc:
                        # This optional measurement must not discard a completed
                        # selection or publish a partially read batch.
                        if diagnostics is not None:
                            diagnostics["tenure_error"] = getattr(exc, "sqlite_errorname", "SQLITE_UNKNOWN")
                    else:
                        tenure_quotes.update(books)
        connection.rollback()
        if diagnostics is not None:
            diagnostics["sql_elapsed_ms"] = round((monotonic() - (deadline-query_budget_seconds))*1000, 3)
            diagnostics["sql_remaining_ms"] = round(max(0, deadline-monotonic())*1000, 3)
        transform_started = monotonic()
        transform_deadline = transform_started + 2.0

        def transform_guard(stage):
            if monotonic() > transform_deadline:
                if diagnostics is not None:
                    diagnostics["transform_elapsed_ms"] = round((monotonic()-transform_started)*1000, 3)
                    diagnostics["transform_expired_stage"] = stage
                exc = ValueError("RUNTIME_TRANSFORM_BUDGET_EXCEEDED")
                exc.rc6_stage = stage
                raise exc
        # Transform only after all SQL cursors have finished. In the previous
        # layout, thousands of timestamp parses consumed the SQLite deadline
        # between queries and interrupted a later, otherwise indexed read.
        catalog_columns = catalog_fields.split(',')
        catalog_rows = [dict(zip(catalog_columns,r)) for r in json.loads(catalog_payload)]
        del catalog_payload
        if legacy_replay and "ppi_intraday_points" in tables:
            intraday_columns = intraday_fields.split(',')
            intraday_rows=[dict(zip(intraday_columns,r)) for r in json.loads(intraday_payload)]
            del intraday_payload
        if contracts_payload is not None:
            # Contracts only annotate the bounded intraday observations below.
            # At the UTC day boundary there may be no points at all: parsing
            # every old contract clock spent the transform budget without a
            # consumer. Preserve the single SQL snapshot and full catalogue,
            # but project conversion to exact five-field observed identities.
            required_contracts = {tuple(r[k] for k in
                ("symbol", "asset_class", "market", "currency", "settlement"))
                for r in intraday_rows[:observation_limit]}
            if required_contracts:
                contract_columns = contract_fields.split(',')
                contracts_rows=[dict(zip(contract_columns,r)) for r in json.loads(contracts_payload)
                                if tuple(r[:5]) in required_contracts]
            del contracts_payload
        catalog = (catalog_rows if live_selection else
                   [row for row in catalog_rows if row["status"] == "AVAILABLE"
                    and row["capability"].upper().startswith("READY_PAPER")])
        transform_guard(catalog_stage)
        opened = [tuple(r) for r in opened_rows]
        observations = []
        if legacy_replay and "ppi_intraday_points" in tables:
            contracts = {}
            for r in contracts_rows:
                k = tuple(r[x] for x in ("symbol", "asset_class", "market", "currency", "settlement"))
                try:
                    source_at = stamp(r["last_source_at"])
                    checked_at = stamp(r["checked_at"])
                    confirmed = (r["state"] in CONFIRMED_INTRADAY_PRICE_STATES and
                        0 <= (at-source_at).total_seconds() <= 120 and
                        0 <= (at-checked_at).total_seconds() <= 120 and source_at <= checked_at)
                except (ValueError, TypeError):
                    confirmed = False
                contracts[k] = (confirmed, r["state"] == CONFIRMED_INTERVAL_VOLUME)
                transform_guard("INTRADAY_CONTRACTS")
            for r in intraday_rows[:observation_limit]:
                key = tuple(r[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
                confirmed, interval_volume = contracts.get(key, (False, False))
                observations.append({"identity": key, "source_at": r["event_at"],
                    "received_at": r["last_verified_at"], "source": r["source"], "useful": True,
                    "endpoint": "intraday", "intraday_confirmed": confirmed,
                    "fields": {"price": r["price"]},
                    "volume_semantics": "INTERVAL_VOLUME" if confirmed and interval_volume else "NO_VERIFICADO",
                    "volume_unit": "NO_VERIFICADO", "entry_authority": False})
                transform_guard("INTRADAY_POINTS")
            truncated = len(intraday_rows) > observation_limit
        else:
            truncated = False
        if "market_snapshots" in tables:
            for r in snapshot_rows[:observation_limit]:
                if not r["trade_at"] or not r["book_at"]:
                    continue
                try:
                    trade_at = stamp(r["trade_at"])
                    current_fresh = 0 <= (at-trade_at).total_seconds() <= 120
                    if current_scope:
                        # Persisted invalid quotes can be tombstones. A last
                        # trade cannot be known before its source event.
                        current_fresh = current_fresh and trade_at <= stamp(r["observed_at"]) <= at
                    book_fresh = (0 <= (at-stamp(r["book_at"])).total_seconds() <= 120 and
                        stamp(r["book_at"]) <= stamp(r["observed_at"]) and
                        0 < float(r["bid"]) <= float(r["ask"]) and
                        min(float(r["bid_size"]), float(r["ask_size"])) > 0)
                except (ValueError, TypeError):
                    continue
                metadata_source = r["metadata_source"] or ""
                if metadata_source == "IOL_REST":
                    source = "IOL_REST"
                elif not current_scope and metadata_source.startswith("PPI_CATALOG:"):
                    source = "PPI_MARKETDATA_CURRENT"
                else:
                    source = "NO_VERIFICADO"
                is_trade = r["last_kind"] == "TRADE"
                known_origin = source != "NO_VERIFICADO"
                key = tuple(r[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
                observations.append({"identity": key, "source_at": r["trade_at"], "received_at": r["observed_at"],
                    "source": source, "endpoint": "current", "useful": current_fresh and known_origin and is_trade,
                    "book_at": r["book_at"], "book_useful": book_fresh and known_origin,
                    "is_trade": is_trade,
                    "fields": {"price": r["last"], **({"spread_bps":
                        (float(r["ask"])/float(r["bid"])-1)*10000} if book_fresh else {})},
                    "entry_authority": False})
                transform_guard("MARKET_SNAPSHOTS")
            truncated |= len(snapshot_rows) > observation_limit
        transform_guard("COMPLETE")
        if diagnostics is not None:
            diagnostics["transform_elapsed_ms"] = round((monotonic()-transform_started)*1000, 3)
        return {"catalog": catalog, "full_catalog": None if live_selection else catalog_rows,
                "opened": opened, "observations": observations,
                "iol_windows": iol_windows, "iol_capacity_cycles": iol_capacity_cycles,
                "catalog_view": "ALL_READY_PAPER_IDENTITIES; financial catalogue unchanged",
                "observation_read_truncated": truncated,
                "safety": {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0,
                           "real_routes": "NOT_CALLED"}, "source_database_effect": "READ_ONLY"}
    finally:
        connection.close()

def _read_tenure_books(connection, rows, at, target):
    """Price observations require a native current pair, independent of scalping.

    Rows are the bounded, newest-first market slice on this same WAL snapshot.
    The indexed latest-ID check rejects a superseding unusable/future quote.
    Never backfill from an older receipt or add these keys to intraday eligibility.
    """
    from rc6_quote_snapshot_read_contract import quote_from_snapshot
    from rc6_iol_intraday import FAMILIES, FRESH_SECONDS
    from rc6_paper_admission_gate import iol_market_quote_reason
    ids, seen = [], set()
    for r in rows:
        key = tuple(r[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
        if key in seen or key[1] not in FAMILIES or key[2] != "BYMA":
            continue
        seen.add(key)
        try:
            if (r["metadata_source"] == "IOL_REST" and r["last_kind"] == "TRADE" and
                    0 <= (at - stamp(r["observed_at"])).total_seconds() <= FRESH_SECONDS):
                ids.append(r["receipt_id"])
        except (TypeError, ValueError, OverflowError):
            continue
    if not ids:
        return
    # One bounded statement, no provider call. Verify the most recent response
    # before filtering on its validity, including when a prior book was usable.
    sql = """SELECT q.symbol,q.asset_class,q.market,q.currency,q.settlement,
               q.last,q.trade_at,q.book_at,q.observed_at,q.bid,q.ask,q.bid_size,q.ask_size,
               q.last_kind,q.metadata_source,q.contract_json,q.iol_trade_evidence,q.opening_block_reason
             FROM market_snapshots q
             WHERE q.id IN (SELECT value FROM json_each(?))
               AND q.id=(SELECT x.id FROM market_snapshots x WHERE x.symbol=q.symbol
                    AND x.asset_class=q.asset_class AND x.settlement=q.settlement
                    AND x.currency=q.currency AND x.market=q.market ORDER BY x.id DESC LIMIT 1)
               AND length(q.contract_json)<=65536 AND length(q.iol_trade_evidence)<=65536"""
    for record in connection.execute(sql, (json.dumps(ids),)):
        try:
            quote = quote_from_snapshot(record)
            key = tuple(record[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
            if quote.contract and quote.contract.key == key and not iol_market_quote_reason(quote, at):
                target[key] = quote
        except (TypeError, KeyError, ArithmeticError, ValueError, OverflowError, AttributeError, RecursionError):
            continue
