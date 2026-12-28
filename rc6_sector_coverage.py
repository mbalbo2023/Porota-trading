"""Read-only structural coverage for the deployed scanner, W10 and daily routes.

The entire census reads one SQLite snapshot. An identity is never a live quote
and a successful sector check never authorizes an entry.
"""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import timezone
from hashlib import sha256
from heapq import heapify, heappop, heappush
import json
from pathlib import Path
import re
import sqlite3
import time

FIELDS = ("symbol", "family", "market", "currency", "settlement")
COUNTS = ("physical", "scanner", "mapped", "unmapped", "daily_only",
          "ambiguous", "scanner_ambiguous", "other", "scanner_hold", "requires_live")
SPECIAL = {"FUND_NAV": "NAV_AND_FUND_RULES", "A3_CONTRACT_CLOSE": "A3_BOOK_AND_CLOCK",
           "CAUCION_RATE_AND_TERM": "REPO_BOOK_AND_TERM"}


class _Snapshot:
    """Adapt catalog functions that own their handle to a shared read transaction."""

    def __init__(self, path, connection):
        self.path = str(path)
        self.connection = connection

    def connect(self):
        return self

    def close(self):
        # The outer caller alone owns this connection.
        pass

    def __getattr__(self, name):
        return getattr(self.connection, name)


def _gate(sector):
    import ck_policy_gate_hf6 as gate
    result = gate.evaluate(sectors={"groups": []}, candidate_sector=sector, sector_limit=2)["gates"]["sector"]
    if result["authority"] != "BINDING":
        raise ValueError("W10_POLICY_NOT_BINDING")
    if sector:
        if result["state"] != "PASS" or result["execute_block"]:
            raise ValueError("W10_SECTOR_NOT_EVALUABLE")
    elif not result["execute_block"] or result["execute_reason"] != "SECTOR_UNMAPPED_BINDING":
        raise ValueError("W10_UNMAPPED_NOT_BLOCKED")


def _verified_option_expired(key, record, contract, expiry, now):
    """Only classify the exact PPI description/BYMA-derived expiration as elapsed.

    This is a scheduling hint, not permission to remove a catalogue identity,
    its discovery/market-data scope or any open position from EXIT supervision.
    Alternative, missing or contradictory provenance remains unverified.
    """
    # An unelapsed contract never needs an extra provenance/description parse.
    if expiry is None or expiry > now:
        return False
    from bs_instrument_contracts import aware_datetime
    from bu_instrument_catalog import ppi_option_full_key_evidence_reason
    from rc6_ppi_option_contract_policy import OPTION_DERIVED_SOURCE_REF, parse_ppi_option_description
    from decimal import Decimal

    try:
        raw = record["raw"]
        proof = raw["financial_contract_v17"]["field_provenance"]["expires_at"]
        terms = parse_ppi_option_description(record["description"])
        if (contract.key != key or contract.metadata_source != "CONTRACT_EVIDENCE_V2_BOUND"
                or ppi_option_full_key_evidence_reason(record) or not terms
                or "description" in raw and raw["description"] != record["description"]
                or proof["source_class"] != "DERIVED_OFFICIAL_RULE"
                or proof["source_ref"] != OPTION_DERIVED_SOURCE_REF
                or not re.fullmatch("[0-9a-f]{64}", proof["evidence_hash"])
                or not aware_datetime(proof["observed_at"]) <= now
                or proof.get("effective_at") and aware_datetime(proof["effective_at"]) > now
                or contract.underlying != terms["underlying"] or contract.option_right != terms["option_right"]
                or contract.strike != Decimal(terms["strike"])
                or expiry != aware_datetime(terms["expires_at"])):
            return False
        return True
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        return False


class _SameCutDebtReferences:
    """Reuse exactly the native receipt grouping within one catalogue cut.

    Only mapped FI candidates need it; delay the work until the first one.
    The original grouped route includes *all* matching currencies/families.
    Never reduce it to the first matching ticker or cache it across cuts.
    """
    def __init__(self, snapshot, at):
        self.snapshot = snapshot
        self.at = at
        self.groups = None
        self.attempted = False

    def for_key(self, key, at):
        if at != self.at:
            # Defensive: this optimization has no authority at another cut.
            return self.snapshot
        if not self.attempted:
            self.attempted = True
            from rc6_fixed_income_paper_contract import _receipt_groups
            try:
                self.groups = _receipt_groups(self.snapshot, self.at)
            except (AttributeError, ValueError, TypeError, KeyError):
                # Preserve the original per-instrument failure and reason
                # classification; never turn malformed global data into READY.
                return self.snapshot
        if self.groups is None:
            return self.snapshot
        return {"source": self.snapshot.get("source"),
                "records": self.groups.get(tuple(key), ())}


def _contract_block(key, record, now, parents, underlying, debt_input, *, option_contract=None, option_expiry=None):
    """Structural prerequisites only. No substitution between books or currencies."""
    from bu_instrument_catalog import contract_for
    if key[1] == "OPCIONES":
        if _verified_option_expired(key, record, option_contract, option_expiry, now):
            return "OPTION_CONTRACT_EXPIRED", "OPTION_LIFECYCLE_ONLY"
        from rc6_option_paper_strategy import iol_underlying_identity
        from rc6_ppi_option_contract_policy import PPI_OPTION_UNDERLYING_SETTLEMENT
        parent = iol_underlying_identity(underlying, parents.get(underlying, ()))
        if not parent or parent[4] != PPI_OPTION_UNDERLYING_SETTLEMENT:
            return ("OPTION_UNDERLYING_T1_NO_ENTRY_AUTHORITY" if parent else "OPTION_PARENT_UNVERIFIED",
                    "IMMEDIATE_UNDERLYING_CONTRACT")
    if key[1] in {"BONOS", "LETRAS", "OBLIGACIONES"}:
        from rc6_fixed_income_paper_model import nominal_terms
        if key[3] in {"USD_MEP", "USD_CCL", "USD"}:
            return "FI_MODEL_NATIVE_QUOTE_ONLY", "FLOWS_AND_COSTS_IN_CONTRACT_CURRENCY"
        if debt_input is None:
            return "FI_MODEL_REFERENCE_UNAVAILABLE", "ISSUER_TERMS"
        try:
            contract = contract_for(record)
        except (AttributeError, ValueError, TypeError, KeyError):
            return "FI_MODEL_CONTRACT_UNVERIFIED", "NOMINAL_CONTRACT"
        try:
            nominal_terms(key, contract, now, snapshot=(debt_input.for_key(key, now)
                          if isinstance(debt_input, _SameCutDebtReferences) else debt_input))
        except (AttributeError, ValueError, TypeError, KeyError) as exc:
            code = str(exc)
            return (code if re.fullmatch("FI_[A-Z0-9_]{1,90}", code) else "FI_TERMS_UNVERIFIED",
                    "ISSUER_TERMS")
    return None


def _scan_row(key, record, mapping, now, parents, debt_input, *, expiry_candidates=None):
    from bu_instrument_catalog import contract_for
    from es_policy_context_rc6 import _candidate_mapping, sector_reason
    candidate = dict(zip(FIELDS, key))
    option_contract = option_expiry = None
    if key[1] == "OPCIONES":
        from bs_instrument_contracts import aware_datetime
        try:
            option_contract = contract_for(record)
            candidate["underlying"] = option_contract.underlying
        except (AttributeError, KeyError, TypeError, ValueError):
            candidate["underlying"] = None
        else:
            # Expiry is an optional priority hint. A missing/unparseable
            # clock must not invalidate independently resolved underlying.
            try:
                option_expiry = aware_datetime(option_contract.expires_at)
            except (AttributeError, TypeError, ValueError, OverflowError):
                pass
    resolved = _candidate_mapping(mapping, candidate)
    sector = (resolved or {}).get("sector")
    _gate(sector)
    if not sector:
        reason = sector_reason(mapping, candidate)
        missing = reason
        if reason == "SECTOR_EVIDENCE_MISSING":
            raw = record.get("raw") or {}
            if all(str(raw.get(field) or "").strip().upper() in {"", "0", "UNKNOWN", "NO_VERIFICADO"}
                   for field in ("isin", "cajaValoresCode", "issuer_cuit", "cuitEmisor")):
                missing = "SECTOR_PRIMARY_ID_OR_REVIEWED_PRODUCT"
        return dict(sector=None, resolution=reason, entry="HOLD",
                    reason="SECTOR_UNMAPPED_BINDING", missing=missing)
    block = _contract_block(key, record, now, parents, candidate.get("underlying"), debt_input,
                            option_contract=option_contract, option_expiry=option_expiry)
    if block:
        return dict(sector=sector, resolution=resolved["resolution"], entry="HOLD",
                    reason=block[0], missing=block[1])
    # This is the structural gate only. Live identity, terms, depth, price,
    # exposure, opportunity and execution still belong to the runtime.
    missing = "CURRENT_IOL_IDENTITY_AND_BOOK"
    if key[1] == "OPCIONES":
        missing = "OPTION_TRADE_AND_UNDERLYING_BOOK"
        # Schedule only a candidate which passed the structural gates; its
        # future expiry clock is a wake-up hint, never an authority on its own.
        if expiry_candidates is not None and option_expiry is not None and option_expiry > now:
            expiry_candidates.append((option_expiry, key))
    elif key[1] in {"LETRAS", "OBLIGACIONES", "BONOS", "ON"}:
        missing = "ISSUER_TERMS_AND_CURRENT_BOOK"
    return dict(sector=sector, resolution=resolved["resolution"], entry="REQUIRES_LIVE_GATES",
                reason="PENDING_LIVE_EVALUATION", missing=missing)


def _stream_holds(scanner):
    """Match IOLMarketGateway.refresh_scope using only scanner identities."""
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_data import iol_trade_stream_key

    by_transport, blocked = defaultdict(list), {}
    for key in scanner:
        try:
            by_transport[iol_trade_stream_key(key)].append(key)
        except IOLRestError:
            blocked[key] = ("IOL_MARKET_IDENTITY_UNSUPPORTED", "EXACT_PRIMARY_IDENTITY")
    for keys in by_transport.values():
        if len(keys) > 1:
            for key in keys:
                blocked[key] = ("IOL_STREAM_AMBIGUOUS_IDENTITY", "UNIQUE_STREAM_IDENTITY")
    return blocked


def _census(now, inventory, scanner, references, mapping, physical, routes, causes, *, debt_input=None):
    from rc6_iol_market_data import MARKETS
    # EOD has just one label per venue and symbol. Multiple settlements
    # share a close, multiple families or funded currencies cannot.
    wires = defaultdict(set)
    for symbol, family, market, currency, _ in references:
        wires[symbol, MARKETS[market]].add((family, currency))
    ambiguous = {wire for wire, identities in wires.items() if len(identities) > 1}
    stream_holds = _stream_holds(scanner)
    if debt_input is not None:
        debt_input = _SameCutDebtReferences(debt_input, now)
    stats = defaultdict(lambda: dict.fromkeys(COUNTS, 0))
    rows, resolutions, holds, gaps = [], Counter(), Counter(), Counter()
    parents = defaultdict(list)
    for key in scanner:
        if key[1] in {"ACCIONES", "CEDEARS"}:
            parents[key[0]].append(key)
    for key in physical:
        stats[key[1]]["physical"] += 1
    for key in sorted(references | scanner | set(physical)):
        symbol, family, market, currency, _ = key
        scanning = key in scanner
        conflict = key in references and (symbol, MARKETS[market]) in ambiguous
        counts = stats[family]
        if scanning:
            counts["scanner"] += 1
            values = _scan_row(key, inventory[key], mapping, now, parents, debt_input)
            counts["mapped" if values["sector"] else "unmapped"] += 1
            resolutions[values["resolution"]] += 1
            if not values["sector"]:
                gaps[values["missing"]] += 1
            route = "SCANNER_AND_DAILY" if key in references else "SCANNER_ONLY"
        elif key in references:
            counts["daily_only"] += 1
            route = "DAILY_ONLY"
            values = dict(sector=None, resolution="OUT_OF_SCOPE", entry="OUT_OF_SCOPE",
                          reason="DAILY_REFERENCE_ONLY", missing="SCANNER_ELIGIBILITY")
        else:
            counts["other"] += 1
            route, reason = physical[key]
            if (route, reason) == ("NATIVE_OHLCV", "EXACT_REFERENCE"):
                # A normalized label such as ON already has a separate
                # OBLIGACIONES key in references. It is not a second HOLD.
                route, reason = "ALIAS_REFERENCE", "CANONICAL_REFERENCE_ALIAS"
            values = dict(sector=None, resolution="OUT_OF_SCOPE",
                          entry="OUT_OF_SCOPE" if route in SPECIAL or route == "ALIAS_REFERENCE" else "HOLD",
                          reason=reason, missing=("SEE_PRIMARY_KEY" if route == "ALIAS_REFERENCE" else
                                                  SPECIAL.get(route, "EXACT_PRIMARY_IDENTITY")))
        if conflict:
            counts["ambiguous"] += 1
            counts["scanner_ambiguous"] += int(scanning)
            route = "AMBIGUOUS"
            values["daily_hold"] = "EOD_AMBIGUOUS_IDENTITY"
            if not scanning:
                values.update(entry="HOLD", reason=values["daily_hold"], missing="UNIQUE_FAMILY_AND_CURRENCY")
        if scanning:
            if key in stream_holds:
                reason, missing = stream_holds[key]
                values.update(entry="HOLD", reason=reason, missing=missing)
            if values["entry"] == "HOLD":
                counts["scanner_hold"] += 1
                holds[values["reason"]] += 1
            else:
                counts["requires_live"] += 1
        rows.append(dict(zip(FIELDS, key), scanner=scanning, data_route=route, **values))
    totals = {field: sum(row[field] for row in stats.values()) for field in COUNTS}
    if (totals["scanner"] != len(scanner) or totals["mapped"] + totals["unmapped"] != len(scanner)
            or totals["unmapped"] != sum(gaps.values())
            or totals["scanner_hold"] + totals["requires_live"] != len(scanner)
            or totals["physical"] != sum(routes.values()) or sum(causes.values()) != totals["physical"]
            or len(rows) != totals["scanner"] + totals["daily_only"] + totals["other"]):
        raise ValueError("W10_UNIVERSE_PARTITION_INVALID")
    keys_digest = sha256(json.dumps(sorted(scanner), separators=(",", ":")).encode()).hexdigest()
    return dict(observed_at=now.astimezone(timezone.utc).isoformat(), by_family=dict(stats),
                totals=totals, rows=rows, routes=dict(routes), identity_counts=dict(causes),
                resolutions=dict(resolutions), scanner_sha256=keys_digest, ambiguous_groups=len(ambiguous),
                structural_holds=dict(holds), sector_gaps=dict(gaps),
                daily_series=len(wires)-len(ambiguous), paper_entry_authority=False)


class StreamCandidateHints:
    """Bounded, read-only scheduling hints. Never a grant to trade or a filter on EXIT."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.candidates = frozenset()
        self._keys = self._as_of = None
        self._option_expiries = []

    def _expire_candidates(self, inventory, now):
        """On a cache hit, touch only due option identities, not the census."""
        if not self._option_expiries or now < self._option_expiries[0][0]:
            return
        from bs_instrument_contracts import aware_datetime
        from bu_instrument_catalog import contract_for

        removed = set()
        while self._option_expiries and self._option_expiries[0][0] <= now:
            _, key = heappop(self._option_expiries)
            try:
                record = inventory[key]
                contract = contract_for(record)
                expiry = aware_datetime(contract.expires_at)
                if expiry > now:
                    # A current revision changed the date. Revisit the new
                    # cutoff rather than applying the preceding snapshot.
                    heappush(self._option_expiries, (expiry, key))
                elif _verified_option_expired(key, record, contract, expiry, now):
                    removed.add(key)
            except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
                # Unverified timing never manufactures an expired contract.
                # The normal full TTL refresh will re-examine these records.
                continue
        if removed:
            self.candidates = self.candidates.difference(removed)

    def refresh(self, store, inventory, scanner, now):
        from datetime import timedelta, timezone
        from es_policy_context_rc6 import _explicit_sector_map
        from rc6_fixed_income_paper_model import reference_snapshot
        from rc6_iol_market_gateway import SCANNER_ASSET_TTL_SECONDS

        art = timezone(timedelta(hours=-3))
        if (self._keys == scanner and self._as_of is not None
                and self._as_of <= now < self._as_of + timedelta(seconds=SCANNER_ASSET_TTL_SECONDS)
                and now.astimezone(art).date() == self._as_of.astimezone(art).date()):
            self._expire_candidates(inventory, now)
            return
        # Use the catalogue already read by the owner. Close SQLite before
        # resolving any cash flows. No prices, scanner permissions or previous
        # market observations are reused here.
        with closing(store.connect()) as db:
            mapping = _explicit_sector_map(db, at=now)
        try:
            debt_input = reference_snapshot(store)
        except ValueError:
            debt_input = None
        if debt_input is not None:
            debt_input = _SameCutDebtReferences(debt_input, now)
        parents = defaultdict(list)
        for key in scanner:
            if key[1] in {"ACCIONES", "CEDEARS"}:
                parents[key[0]].append(key)
        unambiguous = scanner.difference(_stream_holds(scanner))
        expiries = []
        candidates = frozenset(key for key in unambiguous if
            _scan_row(key, inventory[key], mapping, now, parents, debt_input,
                      expiry_candidates=expiries)["entry"] == "REQUIRES_LIVE_GATES")
        heapify(expiries)
        self._keys, self._as_of, self.candidates, self._option_expiries = scanner, now, candidates, expiries


def snapshot(db_path, now):
    """Census with the same production selectors. No broker, write or order path."""
    from bu_instrument_catalog import iol_spot_catalog
    from bv_paper_runtime import iol_reference_inventory
    from es_policy_context_rc6 import _explicit_sector_map
    if now.utcoffset() is None:
        raise ValueError("COVERAGE_UTC_CLOCK_REQUIRED")
    path = Path(db_path).absolute()
    routes, causes, daily, physical = Counter(), Counter(), set(), {}
    deadline = time.monotonic() + 20
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        db.execute("BEGIN")
        store = _Snapshot(path, db)
        inventory = iol_spot_catalog(store, now=now, include_contracts=True)
        scanner, references, _ = iol_reference_inventory(
            store, now=now, routes=routes, identity_counts=causes, daily_only=daily,
            spot_catalog=inventory, row_causes=physical)
        mapping = _explicit_sector_map(db, at=now)
        count = db.execute("SELECT count(*) FROM financial_instrument_catalog").fetchone()[0]
        if count != len(physical):
            raise ValueError("W10_CATALOG_INCOMPLETE")
    from rc6_fixed_income_paper_model import reference_snapshot
    try:
        debt_input = reference_snapshot(store)
    except ValueError:
        debt_input = None
    return _census(now, inventory, scanner, references | daily, mapping, physical, routes, causes,
                   debt_input=debt_input)

