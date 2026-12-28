"""Reconcile catalog observations for native daily reads, never PAPER admission.

The daily wire key has no settlement. An alias is evidence that another
reference already covers this observation. It never supplies a second price,
an executable key, or new fields for the source row.
"""
from collections import defaultdict
from functools import lru_cache
import json
import re

from bs_instrument_contracts import FAMILIES, aware_datetime, cash_currency, decimal_value
from iol_rest_readonly_rc6 import CURRENCIES, SYMBOL
from rc6_iol_market_data import MARKETS, TERMS
from rc6_multisource_discovery import canonical_family, canonical_market, canonical_settlement

from rc6_reference_observation_status import REFERENCE_READ_STATES, CURRENT_REFERENCE_READ_STATES

REFERENCE_STATUSES = frozenset(REFERENCE_READ_STATES)
COMPLEMENTS = {"IOL_COMPLEMENTARY", "BYMA_PUBLIC_COMPLEMENTARY"}
MISSING = {"", "UNKNOWN", "NO_VERIFICADO", None}
DOLLAR_VENUES = {"USD_MEP", "USD_CCL"}


def _daily_coordinates(family, market, currency, term):
    if currency not in CURRENCIES and currency not in MISSING:
        try:
            currency = cash_currency(currency)
        except ValueError:
            pass
    # canonical_settlement can supply family defaults for discovery. A
    # missing field is not a provider term and must not use that fallback.
    return (canonical_family(family), canonical_market(market), currency,
            canonical_settlement(term) if term not in MISSING else term)


# Only the immutable alias *coordinates* are cached, not the symbol, metadata,
# catalog status, source clocks or permission. Existing SQL/review/expiry and
# venue ambiguity rules run on every scope refresh. This is bounded even when
# a catalog contains thousands of repeated unresolved labels.
_cached_daily_coordinates = lru_cache(maxsize=1024)(_daily_coordinates)


def _daily_key(row):
    key = tuple(row[:5])
    symbol, family, market, currency, term = key
    if (family in FAMILIES and market in MARKETS and currency in CURRENCIES and term in TERMS):
        return key
    coordinates = key[1:]
    normalize = (_cached_daily_coordinates if all(v is None or (type(v) is str and len(v) <= 128)
                                                   for v in coordinates) else _daily_coordinates)
    return (symbol, *normalize(*coordinates))

def _same_series(primary, secondary):
    from rc6_ppi_option_contract_policy import parse_ppi_option_description

    terms = parse_ppi_option_description(primary.get("description"))
    detail = secondary.get("option_chain_evidence")
    if not terms or not isinstance(detail, dict):
        return False
    side = str(detail.get("option_type") or "").strip().upper()
    return (terms["underlying"] == detail.get("underlying")
            and terms["option_right"] == {"C": "CALL", "P": "PUT", "CALL": "CALL", "PUT": "PUT"}.get(side)
            and decimal_value(detail.get("strike_price"), "strike", positive=True)
            == decimal_value(terms["strike"], "strike", positive=True)
            and aware_datetime(terms["expires_at"]) == aware_datetime(detail.get("expires_at")))


def _matching_rows(connection, keys):
    """Use bounded indexed batches. The EOD reader has a short SQL deadline."""
    keys = list(keys)
    for start in range(0, len(keys), 100):
        batch = keys[start:start+100]
        slots = ",".join(["(?,?,?,?,?)"] * len(batch))
        query = f"""WITH wanted(ticker,instrument_type,market,currency,settlement) AS (VALUES {slots})
            SELECT ticker,instrument_type,market,currency,settlement,metadata_json,settlement_source,last_seen_at
            FROM wanted JOIN financial_instrument_catalog USING(ticker,instrument_type,market,currency,settlement)"""
        for row in connection.execute(query, [part for key in batch for part in key]):
            yield tuple(row[:5]), tuple(row[5:])


def _native_dollar_families(connection, scan_keys, active, generic):
    """A native four-field instrument can own a daily read without T0/T1 proof."""
    from bu_instrument_catalog import _iol_spot_primary

    primary = {k[:3] for k in scan_keys if k[3] in DOLLAR_VENUES}
    missing = generic - primary
    if not missing:
        return primary
    candidates = (tuple(r[:5]) for r in active if tuple(r[:3]) in missing and r[3] in DOLLAR_VENUES
                  and r[6] in {"PPI_FIELD", "REQUEST_CANDIDATE"} and r[4] in TERMS)
    for key, (metadata, source, _) in _matching_rows(connection, candidates):
        try:
            raw = json.loads(metadata)
        except (ValueError, TypeError):
            continue
        if _iol_spot_primary(dict(ticker=key[0], instrument_type=key[1], market=key[2], currency=key[3],
                                  settlement=key[4], settlement_source=source, raw=raw)):
            primary.add(key[:3])
    return primary


def _evidence_pairs(connection, pairs):
    for start in range(0, len(pairs), 50):
        batch = pairs[start:start+50]
        records = dict(_matching_rows(connection, {k for key, row, _ in batch for k in (key, tuple(row[:5]))}))
        for key, row, option in batch:
            yield key, row, option, records[key], records[tuple(row[:5])]


def _corroborated(connection, now, inventory, references, groups):
    """Require explicit source coordinates plus independent native authority.

    Restrict metadata reads to possible matches. A bare symbol, including
    one with only a single sibling, is never identity evidence.
    """
    from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS, _iol_spot_primary

    aliases = {}
    pairs = []
    available = {tuple(r[:5]):r[6] for r in inventory if r[5] == "AVAILABLE"
                 and r[6] in {"PPI_FIELD", "REQUEST_CANDIDATE"}}
    other_markets = {r[0] for r in inventory if r[1] == "OPCIONES" and r[2] != "BYMA"
                     and r[2] not in MISSING and r[5] in REFERENCE_STATUSES}
    for row in inventory:
        if row[5] not in CURRENT_REFERENCE_READ_STATES or row[6] not in COMPLEMENTS or row[3] not in MISSING:
            continue
        symbol, family, market, _, term = row[:5]
        option = family == "OPCIONES" and row[6] == "IOL_COMPLEMENTARY" and market in MISSING
        if option:
            # Match a specific series independently, never infer its venue,
            # contract lot or adjustment state from the underlying.
            if symbol in other_markets:
                continue
            market = "BYMA"
        elif market != "BYMA" or row[6] != "BYMA_PUBLIC_COMPLEMENTARY":
            continue
        choices = groups.get((symbol, market), set())
        if len(choices) != 1 or term not in TERMS:
            continue
        candidate_family, currency = next(iter(choices))
        key = (symbol, family, market, currency, term)
        if (family != candidate_family or key not in references or key not in available
                or (not option and available[key] != "PPI_FIELD")
                or (option and (currency, term) != ("ARS", "INMEDIATA"))):
            continue
        pairs.append((key, row, option))
    for key, row, option, ppi, complement in _evidence_pairs(connection, pairs):
        symbol, family, market, currency, term = key
        try:
            raw, other = json.loads(ppi[0]), json.loads(complement[0])
            if not isinstance(raw, dict) or not isinstance(other, dict):
                continue
            primary = dict(ticker=symbol, instrument_type=family, market=market, currency=currency,
                           settlement=term, settlement_source=ppi[1], raw=raw)
            if (not _iol_spot_primary(primary) or raw.get("_contract_conflicts")
                    or other.get("_discovery_source") != row[6]
                    or other.get("_contract_conflicts")
                    or any(raw.get(flag) is False for flag in ("isActive", "operable", "isTradable"))
                    or any(not 0 <= (now-aware_datetime(t)).total_seconds() <= PAPER_PPI_IDENTITY_LKG_SECONDS
                           for t in (ppi[2], complement[2]))):
                continue
            evidence = other.get("identity_evidence")
            if (not isinstance(evidence, dict) or evidence.get("identity_conflict")
                    or evidence.get("settlement_explicit") is not True
                    or other.get("ticker") != symbol or other.get("instrument_type") != family
                    or other.get("settlement") != term or other.get("currency") not in MISSING):
                continue
            if option:
                if other.get("market") in MISSING and _same_series(raw, other):
                    aliases[tuple(row[:5])] = "PPI_OPTION_SERIES_ALIAS"
            elif (evidence.get("market_explicit") is True and other.get("market") == market
                    and ppi[1] == "PPI_FIELD" and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", raw.get("isin", ""))
                    and raw["isin"] == other.get("isin")):
                aliases[tuple(row[:5])] = "PPI_CURRENCY_ALIAS"
        except (ValueError, TypeError, KeyError, ArithmeticError):
            continue
    return aliases


def _ambiguity(groups):
    families = len({family for family, _ in groups}) > 1
    currencies = len({currency for _, currency in groups}) > 1
    if families and currencies:
        return "AMBIGUOUS_FAMILY_CURRENCY"
    return "AMBIGUOUS_FAMILY" if families else "AMBIGUOUS_CURRENCY"


def _classify(row, key, keys, groups, usd_aliases, aliases):
    symbol, family, market, currency, term = key
    if row[5] not in REFERENCE_STATUSES:
        return "OUTSIDE_REFERENCE_STATUS", "OUTSIDE_REFERENCE_STATUS"
    if family == "FCI" and market == "BYMA":
        # Count only symbols accepted by the native NAV adapter. Discovery
        # remains visible, even when there is no safe price request.
        if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
            return "UNVERIFIED_IDENTITY", "SYMBOL_FORMAT"
        if currency not in CURRENCIES:
            return "UNVERIFIED_IDENTITY", "UNKNOWN_CURRENCY"
        return "FUND_NAV", "FUND_NAV"
    if family == "CAUCIONES" and market == "BYMA":
        return "CAUCION_RATE_AND_TERM", "CAUCION_RATE_AND_TERM"
    if family in {"FUTUROS", "OPCIONES"} and market == "A3":
        return "A3_CONTRACT_CLOSE", "A3_CONTRACT_CLOSE"
    group = groups.get((symbol, market), ())
    if key in keys:
        return "NATIVE_OHLCV", _ambiguity(group) if len(group) > 1 else "EXACT_REFERENCE"
    if tuple(row[:5]) in aliases:
        return "ALIAS_REFERENCE", aliases[tuple(row[:5])]
    if market not in MARKETS:
        reason = "UNKNOWN_MARKET_CURRENCY" if currency not in CURRENCIES else "UNKNOWN_MARKET"
    elif currency not in CURRENCIES:
        reason = "UNKNOWN_CURRENCY"
    elif not SYMBOL.fullmatch(symbol):
        reason = "SYMBOL_FORMAT"
    elif term not in TERMS:
        reason = "SETTLEMENT"
    elif key in usd_aliases and len(group) == 1:
        return "ALIAS_REFERENCE", "GENERIC_USD_ALIAS"
    elif len(group) == 1 and (family, currency) in group and row[6] in COMPLEMENTS:
        return "ALIAS_REFERENCE", "OTHER_TERM_ALIAS"
    elif group and not any(f == family for f, _ in group):
        reason = "FAMILY_COLLISION"
    elif group and (family, currency) not in group:
        reason = "CURRENCY_COLLISION"
    else:
        reason = "UNSUPPORTED_IDENTITY"
    return "UNVERIFIED_IDENTITY", reason


def reference_plan(connection, inventory, scan_keys, now, *, routes=None, identity_counts=None,
                   daily_only=None, row_causes=None):
    from rc6_iol_market_gateway import iol_gateway_identities

    active = [r for r in inventory if r[5] in {"AVAILABLE", "STALE"}]
    # Scanner keys already passed the same gateway's stricter intraday
    # identity check. Only additional catalog keys need the daily check.
    base = iol_gateway_identities((key for r in active if (key := tuple(r[:5])) not in scan_keys),
                                  daily_reference=True) | scan_keys
    # A complementary generic USD label is not a second funded venue.
    # Keep any primary USD, competing qualified venues or distinct families.
    normalized = [(_daily_key(row), row) for row in inventory]
    generic = {key[:3] for key, row in normalized if key[3] == "USD" and row[6] in COMPLEMENTS}
    venues = defaultdict(set)
    for key in base:
        if key[:3] in generic:
            venues[key[:3]].add(key[3])
    primary = _native_dollar_families(connection, scan_keys, active, generic)
    qualified = {prefix for prefix in primary & generic if len(venues[prefix] - {"USD"}) == 1
                 and venues[prefix] & DOLLAR_VENUES}
    usd_aliases = {key for key, row in normalized if key[3] == "USD" and row[6] in COMPLEMENTS
                   and key[:3] in qualified and key[4] in TERMS}
    retained = {tuple(r[:5]) for r in active if r[6] not in COMPLEMENTS}
    references = (base - (usd_aliases - retained)) | scan_keys
    if routes is None and identity_counts is None and daily_only is None and row_causes is None:
        return references
    exact = {(k[0], k[2]) for k in references}
    extra = iol_gateway_identities((key for key, row in normalized
        if row[5] in REFERENCE_STATUSES and (key[0], key[2]) not in exact), daily_reference=True)
    if daily_only is not None:
        daily_only.update(extra)
    if routes is not None or identity_counts is not None or row_causes is not None:
        keys = references | extra
        groups = defaultdict(set)
        for symbol, family, market, currency, term in keys:
            groups[symbol, market].add((family, currency))
        aliases = _corroborated(connection, now, inventory, keys, groups)
        for key, row in normalized:
            route, reason = _classify(row, key, keys, groups, usd_aliases, aliases)
            if routes is not None:
                routes[route] += 1
            if identity_counts is not None:
                identity_counts[reason] += 1
            if row_causes is not None:
                row_causes[tuple(row[:5])] = (route, reason)
    return references
