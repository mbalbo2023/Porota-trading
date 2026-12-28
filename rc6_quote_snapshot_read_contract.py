"""Read-only quote snapshot lookup and decode, without ledger initialization.

The caller owns the SQL connection, transaction and deadline. Latest response
wins; this port never creates a store, writes SQL or calls a provider.
"""
import json

from bs_instrument_contracts import InstrumentContract
from rc6_market_quote_contract import D, Quote


def latest_quote_row(connection, position):
    identity = tuple(position.get(k) for k in
                     ("symbol", "asset_class", "settlement", "currency", "market"))
    if any(not value or value == "UNKNOWN" for value in identity):
        return None
    # La última respuesta recibida gana: una respuesta vacía/no válida no
    # permite rescatar silenciosamente una punta anterior que ya desapareció.
    return connection.execute("""SELECT * FROM market_snapshots WHERE symbol=? AND asset_class=?
              AND settlement=? AND currency=? AND market=? ORDER BY id DESC LIMIT 1""",
          identity).fetchone()


def quote_from_snapshot(row):
    if not row:
        return None
    values = dict(row)
    spec = json.loads(values["contract_json"]) if values["contract_json"] else None
    return Quote(**{k: values[k] for k in ("symbol", "asset_class", "settlement", "observed_at", "currency", "market",
                                         "book_at", "trade_at", "last_kind", "metadata_source", "opening_block_reason")},
                 **{k: D(values[k]) for k in ("last", "bid", "ask", "bid_size", "ask_size")},
                 contract=InstrumentContract(**spec) if spec is not None else None,
                 ppi_native_rest_book=json.loads(values["ppi_native_rest_book"])
                 if values.get("ppi_native_rest_book") else None,
                 iol_trade_evidence=json.loads(values["iol_trade_evidence"])
                 if values.get("iol_trade_evidence") else None,
                 iol_native_rest_book=json.loads(values["iol_native_rest_book"])
                 if values.get("iol_native_rest_book") else None)
