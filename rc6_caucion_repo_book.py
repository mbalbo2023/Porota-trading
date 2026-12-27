"""PAPER intake for a colocadora book attested by an independent publisher.

The IOL reference cache and HTTP envelope have no book clock. The publisher
must have independent access to a native book and exact costs. This consumer
only reads a scoped attestation; it has no producer, API client or order route.
"""
from __future__ import annotations

import os
import re
import sqlite3
import stat
from collections import Counter
from contextlib import closing
from hashlib import sha256

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ak_byma_calendar import es_dia_habil_operativo
from bs_instrument_contracts import aware_datetime
from bt_caucion_paper import CaucionOffer, TZ
from cg_paper_workspace import artifact_root
from rc6_cauciones_contract import parse_ticker
from rc6_release_identity import release_coordinates
from rc6_readonly_unix_transport import _canonical_bytes


SCHEMA = "rc6.caucion-repo-book.v1"
AUTHORITY_SCHEMA = "rc6.caucion-repo-book-authority.v1"
AUTHORITY_NAME = "paper-caucion-repo-book-authority-v1.json"
RECEIPT_NAME = "caucion-repo-book-v1.json"
CLOCK_UNVERIFIED = "IOL_REPO_BOOK_CLOCK_UNVERIFIED"
AUTHORITY_MISSING = "CAUCION_REPO_BOOK_AUTHORITY_MISSING"
RECEIPT_MISSING = "CAUCION_REPO_BOOK_RECEIPT_MISSING"
NATIVE_MODEL = "rc6.caucion-iol-reference-paper-model.v1"
NATIVE_FILL_POLICY = "IOL_REFERENCE_BID_PARTICIPATION_MODEL"
NATIVE_FEE_AUTHORITY = "IOL_PUBLIC_COLOCADORA_MODEL_V1"
NATIVE_SOURCE_PREFIX = "IOL_REST_REFERENCE+PAPER_MODEL:"
COUNTERPARTY_FILL_UNVERIFIED = "CAUCION_REPO_BOOK_COUNTERPARTY_FILL_UNVERIFIED"
MAX_BOOK_AGE_SECONDS = 90
_SOURCES = {"IOL_REST", "BYMA_STRUCTURED_API"}
_BOOK_COUNT = 32
_MAX_RECEIPT_BYTES = 32768
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_SIGNATURE = re.compile(r"[0-9a-f]{128}\Z")
_PROVIDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,95}\Z")
_BOOK_FIELDS = {
    "identity", "provider_instrument_id", "provider_payload_sha256", "side", "term_days",
    "freshness_basis", "provider_book_at", "received_at", "maturity_at", "annual_rate_fraction",
    "available_principal", "minimum_principal", "principal_step", "day_count_basis", "fee_payment",
    "quoted_total_fees", "fee_quote_principal",
}
_OFFER_FIELDS = (
    "annual_rate_fraction", "available_principal", "minimum_principal", "principal_step",
    "day_count_basis", "fee_payment", "quoted_total_fees", "fee_quote_principal",
)
_REQUALIFY = {
    "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED", "PPI_NATIVE_SETTLEMENT_RECEIPT_INVALID",
    "CAPABILITY:NEEDS_CAUCION_TERMS",
}


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _read_signed_books(store):
    from scripts.rc6_operator_paper_rearm import (
        OPERATOR_DIR_RUNTIME, _root_owned_receipt, _strict_object,
    )

    # The PAPER data owner can publish the file, but cannot grant its signer
    # authority. Only the release owner writes the separate operator pin.
    try:
        pin = _root_owned_receipt(OPERATOR_DIR_RUNTIME, receipt_name=AUTHORITY_NAME)
    except FileNotFoundError:
        raise ValueError(AUTHORITY_MISSING) from None
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("CAUCION_REPO_BOOK_AUTHORITY_INVALID") from exc
    try:
        root = artifact_root(store.path)
        with os.fdopen(os.open(root / RECEIPT_NAME,
                              os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not 0 < info.st_size <= _MAX_RECEIPT_BYTES):
                raise ValueError("CAUCION_REPO_BOOK_RECEIPT_INVALID")
            raw = stream.read(_MAX_RECEIPT_BYTES + 1)
            if len(raw) != info.st_size:
                raise ValueError("CAUCION_REPO_BOOK_RECEIPT_INVALID")
        receipt = _strict_object(raw)
    except FileNotFoundError:
        raise ValueError(RECEIPT_MISSING) from None
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("CAUCION_REPO_BOOK_RECEIPT_INVALID") from exc

    release = release_coordinates()
    if (set(pin) != {"schema", "release", "provider", "signer_sha256"}
            or pin["schema"] != AUTHORITY_SCHEMA or not release or pin["release"] != release
            or not isinstance(pin["provider"], str) or pin["provider"] not in _SOURCES
            or not _matches(_HEX, pin["signer_sha256"])):
        raise ValueError("CAUCION_REPO_BOOK_AUTHORITY_INVALID")
    if (set(receipt) != {"claims", "public_key_hex", "signature_hex"}
            or not _matches(_HEX, receipt["public_key_hex"])
            or not _matches(_SIGNATURE, receipt["signature_hex"])):
        raise ValueError("CAUCION_REPO_BOOK_RECEIPT_INVALID")
    claims = receipt["claims"]
    if (not isinstance(claims, dict) or set(claims) != {"schema", "release", "provider", "books"}
            or claims["schema"] != SCHEMA or claims["release"] != release
            or claims["provider"] != pin["provider"] or not isinstance(claims["books"], list)
            or not 0 < len(claims["books"]) <= _BOOK_COUNT):
        raise ValueError("CAUCION_REPO_BOOK_RECEIPT_INVALID")
    public = bytes.fromhex(receipt["public_key_hex"])
    if sha256(public).hexdigest() != pin["signer_sha256"]:
        raise ValueError("CAUCION_REPO_BOOK_SIGNER_UNVERIFIED")
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            bytes.fromhex(receipt["signature_hex"]), _canonical_bytes(claims))
    except (InvalidSignature, TypeError, ValueError, RecursionError):
        raise ValueError("CAUCION_REPO_BOOK_SIGNATURE_INVALID") from None
    return claims


def _offer(book, *, at, provider):
    if not isinstance(book, dict) or set(book) != _BOOK_FIELDS:
        raise ValueError("CAUCION_REPO_BOOK_FIELDS_INVALID")
    if book["freshness_basis"] != "PROVIDER_BOOK_TIMESTAMP":
        raise ValueError(CLOCK_UNVERIFIED)
    key = book["identity"]
    if (not isinstance(key, list) or len(key) != 5 or not isinstance(key[0], str)
            or key[1:] != ["CAUCIONES", "BYMA", "ARS", "INMEDIATA"]
            or not re.fullmatch(r"PESOS[1-9][0-9]{0,2}", key[0])
            or not _matches(_PROVIDER_ID, book["provider_instrument_id"])
            or not _matches(_HEX, book["provider_payload_sha256"]) or book["side"] != "COLOCADORA"):
        raise ValueError("CAUCION_REPO_BOOK_IDENTITY_OR_SIDE_INVALID")
    tenor = parse_ticker(key[0]).term_days
    if type(book["term_days"]) is not int or book["term_days"] != tenor:
        raise ValueError("CAUCION_TERM_IDENTITY_MISMATCH")
    try:
        quoted, received = (aware_datetime(book[field]) for field in (
            "provider_book_at", "received_at"))
    except ValueError:
        raise ValueError(CLOCK_UNVERIFIED) from None
    if not quoted <= received <= at or (at - quoted).total_seconds() > MAX_BOOK_AGE_SECONDS:
        raise ValueError("CAUCION_REPO_BOOK_STALE_OR_FUTURE")
    try:
        maturity = aware_datetime(book["maturity_at"])
    except ValueError:
        raise ValueError("CAUCION_REPO_BOOK_MATURITY_UNVERIFIED") from None
    start = quoted.astimezone(TZ).date()
    due = maturity.astimezone(TZ).date()
    if (start != at.astimezone(TZ).date() or (due - start).days != tenor
            or not es_dia_habil_operativo(due)):
        raise ValueError("CAUCION_REPO_BOOK_MATURITY_UNVERIFIED")
    if book["quoted_total_fees"] is None or book["fee_quote_principal"] is None:
        raise ValueError("CAUCION_REPO_BOOK_EXACT_FEE_REQUIRED")
    digest = sha256(_canonical_bytes({"provider": provider, **book})).hexdigest()
    return CaucionOffer(
        instrument_id=key[0], currency=key[3], start_date=start.isoformat(),
        maturity_at=maturity.isoformat(), quoted_at=quoted.isoformat(),
        metadata_source=f"{SCHEMA}:{provider}:{digest}:{book['provider_payload_sha256']}",
        **{field: book[field] for field in _OFFER_FIELDS},
    )


def _catalog_reason(connection, key, *, at, pending):
    """Qualify inventory AFTER exact provider identity/side/clock proof.

    A signed independently authorized book or the validated native reference
    row supplies the source identity; this catalog check never grants fill
    authority. Retained inventory may be an identity hint, but its historical
    provider label is neither a requirement nor evidence of executable depth.
    """
    from bu_instrument_catalog import _candidate_retry_ambiguities
    from bs_instrument_contracts import cash_currency
    from rc6_contract_bridge import hard_blocked_bridge
    from rc6_multisource_discovery import canonical_family, canonical_market, canonical_settlement
    from scripts.rc6_operator_paper_rearm import _strict_object

    if (key[1], key[0], *key[2:]) in pending:
        return "CHANGED_REVIEW_REQUIRED"
    candidates = connection.execute("""SELECT * FROM financial_instrument_catalog
      WHERE ticker=? AND status IN ('AVAILABLE','STALE')""", (key[0],)).fetchall()
    if len(candidates) != 1 or tuple(candidates[0][field] for field in (
            "ticker", "instrument_type", "market", "currency", "settlement")) != key:
        return "CAUCION_REPO_BOOK_CATALOG_IDENTITY_NOT_UNIQUE"
    record = dict(candidates[0])
    record["raw"] = _strict_object(record["metadata_json"])
    raw = record["raw"]
    if (record["status"] != "AVAILABLE" or not isinstance(raw, dict)
            or aware_datetime(record["last_seen_at"]) > at
            or raw.get("_contract_conflicts")
            or hard_blocked_bridge(raw.get("_contract_bridge"))
            or any(raw.get(name) is False for name in ("operable", "isActive", "isTradable"))):
        return "CAUCION_REPO_BOOK_CATALOG_IDENTITY_UNVERIFIED"
    # An absent archival field is not an identity veto after independent
    # exact source proof. A conflicting explicit field is always a veto.
    try:
        checks = (
            (("ticker", "symbol"), lambda value: str(value).strip().upper(), key[0]),
            (("type", "instrumentType"), canonical_family, key[1]),
            (("market",), canonical_market, key[2]),
            (("currency",), cash_currency, key[3]),
            (("settlement",), canonical_settlement, key[4]),
        )
        if any(normalize(raw[name]) != expected
               for names, normalize, expected in checks for name in names
               if raw.get(name) not in (None, "")):
            return "CAUCION_REPO_BOOK_CATALOG_IDENTITY_CONFLICT"
    except (TypeError, ValueError):
        return "CAUCION_REPO_BOOK_CATALOG_IDENTITY_CONFLICT"
    if key in _candidate_retry_ambiguities(connection, key[:2]):
        return "RETRY_IDENTITY_AMBIGUOUS"
    ledger = connection.execute("""SELECT can_simulate,status,detail FROM candidate_identity_v2
      WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=?""", key).fetchone()
    if ledger and ledger["status"] == "AVAILABLE":
        if ledger["can_simulate"] == 1 and record["capability"] == "READY_PAPER_CAUCION_PLACING":
            return ""
        reasons = set(ledger["detail"].split(";"))
        if ledger["can_simulate"] == 0 and reasons and reasons <= _REQUALIFY:
            return ""
    return "CAUCION_REPO_BOOK_CANDIDATE_BLOCKED"


def _native_counterparty_fill_error():
    # IOL REST OpenAPI /broker/market-data/repos/quotes identifies bid as
    # the colocador's offer and ask as the tomador's request. The existing
    # BID-participation model provides same-side reference economics only,
    # not matched counterparty capacity. The HTTP receipt also has no
    # native book clock or execution evidence. Do not substitute ask
    # without a separately versioned and verified matching model.
    # https://developers.iolinversiones.com/api/llms
    return COUNTERPARTY_FILL_UNVERIFIED


def iol_offers_from_store(store, *, at, connection=None, diagnostic=None):
    """Use the same source and exact catalog checks in planning and placement."""
    if connection is None:
        with closing(store.connect()) as db:
            db.execute("BEGIN")
            native = _native_reference_offers(store, db, aware_datetime(at), diagnostic=diagnostic)
    else:
        native = _native_reference_offers(store, connection, aware_datetime(at), diagnostic=diagnostic)
    if native[0] and (side_error := _native_counterparty_fill_error()):
        # Keep native reference observations and pre-existing rejected rows
        # intact; gate only new placements. Existing positions still parse
        # their frozen v1 economics and settle without a quote reread.
        return [], sorted(set(native[1]) | {side_error})
    if native[1] != ["IOL_REPO_REFERENCE_MISSING"]:
        # The normal model has no dependency on ownership of an unrelated
        # legacy operator directory. An existing invalid/stale source fails
        # as that source; an older signed alternative cannot hide its conflict.
        return native
    try:
        claims = _read_signed_books(store)
    except ValueError as exc:
        if str(exc) == AUTHORITY_MISSING:
            # The normal authenticated REST collector already supplies these
            # observations. PAPER can model them without inventing a separate
            # publisher or relabelling the receive clock as a provider clock.
            return native
        return [], [str(exc)]
    if connection is None:
        with closing(store.connect()) as db:
            db.execute("BEGIN")
            return _qualified_offers(db, claims, aware_datetime(at))
    return _qualified_offers(connection, claims, aware_datetime(at))


def reference_maximum(row, minimum):
    """A published term ceiling constrains the placement, not the quoted depth."""
    from bs_instrument_contracts import decimal_value
    if "maximum_amount" not in row:
        return None  # Earlier receipts did not preserve this field.
    value = row["maximum_amount"]
    if type(value) in (int, float):
        try:
            maximum = decimal_value(value, "max_amount", positive=True)
            if maximum >= minimum:
                return maximum
        except ValueError:
            pass
    raise ValueError("IOL_REPO_REFERENCE_MAXIMUM_INVALID")


def _repo_observation_diagnostic(snapshot, at):
    """Project only bounded native attempt classifications from the exact
    already-read cache. The cut can predate evaluation; not entry authority.
    """
    states = frozenset(("REST_NO_VERIFIED_REPO_TERMS", "REST_NO_REPO_BOOK",
        "REST_BOOK_REFERENCE_ONLY", "SOURCE_UNAVAILABLE_NO_LKG", "LKG_FRESH_SOURCE_UNAVAILABLE",
        "LKG_STALE_SOURCE_UNAVAILABLE", "EMPTY_UNEXPECTED"))
    book_reasons = frozenset(("REPO_FORMAT_UNVERIFIED", "REPO_EMPTY_RESPONSE", "REPO_FIRST_LEVEL_AMBIGUOUS",
        "REPO_FIRST_LEVEL_METADATA_CONFLICT", "REPO_FIRST_LEVEL_INCOMPLETE", "REPO_FIRST_LEVEL_BID_CONFLICT",
        "REPO_FIRST_LEVEL_ASK_CONFLICT", "REPO_FIRST_LEVEL_MISSING", "REPO_IDENTITY_MISMATCH",
        "REPO_MATURITY_INVALID", "REPO_MATURITY_MISMATCH", "REPO_NO_POSITIVE_RATE_AND_AMOUNT", "REPO_CROSSED_BID_ASK"))
    read_reasons = frozenset(("IOL_GATEWAY_RATE_HOLD", "IOL_GATEWAY_SCHEDULER_HOLD", "IOL_GATEWAY_READ_DEADLINE",
        "IOL_GATEWAY_IPC_UNAVAILABLE", "IOL_GATEWAY_REPO_TERM_UNVERIFIED", "IOL_GATEWAY_RECEIPT_UNVERIFIED",
        "IOL_GATEWAY_MARKET_WINDOW_CLOSED", "IOL_REST_TRANSPORT_UNAVAILABLE", "IOL_REST_RESPONSE_UNVERIFIED",
        "IOL_REST_AUTH_ON_HOLD"))
    output = {"scope": "EXACT_CACHE_FIRST_UNIQUE_COMMERCIAL_OUTCOME", "entry_authority": False,
              "status": "NO_VERIFICADO", "terms": []}
    def allowed(value, choices):
        return isinstance(value, str) and value in choices
    try:
        section = snapshot.get("section_states", {}).get("caucion:ARS")
        output["section_status"] = section if allowed(section, states) else "NO_VERIFICADO"
        observation = snapshot.get("caucion_observations", {}).get("ARS")
        if (not isinstance(observation, dict) or observation.get("currency") != "ARS"
                or observation.get("side") != "COLOCADORA" or observation.get("entry_authority") is not False):
            return output
        cycle_at = aware_datetime(observation["cycle_at"])
        if cycle_at > at or not allowed(observation.get("status"), states):
            return output
        output.update(cycle_at=cycle_at.isoformat(), observation_status=observation["status"],
                      status="OBSERVED" if section == observation["status"] else "CUT_STATUS_DIFFERS")
        failure = observation.get("failure")
        if isinstance(failure, str) and re.fullmatch(r"(?:TERMS|BOOK)_(?:AUTH|RATE_LIMIT|SERVER|UNVERIFIED)", failure):
            output["failure"] = failure
        terms = observation.get("terms")
        if not isinstance(terms, list) or len(terms)>_BOOK_COUNT:
            output["status"] = "NO_VERIFICADO"
            return output
        for term in terms:
            if not isinstance(term, dict):
                output["status"] = "NO_VERIFICADO"
                continue
            days, status = term.get("term_days"), term.get("status")
            if (type(days) is not int or not 1<=days<=999 or not allowed(status,
                    ("READ_FAILED", "TENOR_NOT_FOUND", "BOOK_REFERENCE", "NO_VERIFIED_BOOK"))):
                output["status"] = "NO_VERIFICADO"
                continue
            row = {"term_days": days, "status": status}
            try:
                checked = aware_datetime(term.get("checked_at"))
                if cycle_at <= checked <= at:
                    row["checked_at"] = checked.isoformat()
            except (ValueError, TypeError, OverflowError):
                pass
            for field, choices in (("book_reason", book_reasons), ("read_reason", read_reasons)):
                if allowed(term.get(field), choices):
                    row[field] = term[field]
            output["terms"].append(row)
        return output
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        output["status"] = "NO_VERIFICADO"
        return output


def _native_reference_offers(store, connection, at, *, diagnostic=None):
    """Decode legacy *reference scenarios*, not new placement authority."""
    from datetime import datetime
    from decimal import Decimal
    from bs_instrument_contracts import decimal_value
    from cp_contract_evidence_v2_hf6 import pending_material_changes
    from rc6_fixed_income_paper_model import reference_snapshot
    from rc6_cauciones_contract import COLOCADORA_CLOSE, theoretical_liquidity_date
    from rc6_iol_repo_costs import TARIFF_OBSERVED_AT, iol_repo_fees
    try:
        snapshot = reference_snapshot(store)
        if not snapshot:
            return [], ["IOL_REPO_REFERENCE_MISSING"]
        if snapshot.get("schema") != "rc6-iol-family-reference-v1" or snapshot.get("source") != "IOL_REST":
            return [], ["IOL_REPO_REFERENCE_SOURCE_UNVERIFIED"]
        state = snapshot.get("section_states", {}).get("caucion:ARS")
        if diagnostic is not None:
            diagnostic.update(_repo_observation_diagnostic(snapshot, at))
        if state == "REST_NO_VERIFIED_REPO_TERMS":
            return [], ["IOL_REPO_NO_VERIFIED_TERMS"]
        if state == "REST_NO_REPO_BOOK":
            return [], ["IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS"]
        if state != "REST_BOOK_REFERENCE_ONLY":
            return [], ["IOL_REPO_REFERENCE_SOURCE_UNVERIFIED"]
        section = aware_datetime(snapshot.get("section_observed_at", {}).get("caucion:ARS"))
        rows = snapshot.get("cauciones", {}).get("ARS")
        if not isinstance(rows, list) or not 0 < len(rows) <= _BOOK_COUNT:
            return [], ["IOL_REPO_REFERENCE_ROWS_INVALID"]
        if not section <= at or at < TARIFF_OBSERVED_AT:
            return [], ["IOL_REPO_REFERENCE_CLOCK_INVALID"]
        ids = Counter(row.get("term_id") for row in rows if isinstance(row, dict))
        tenors = Counter(row.get("term_days") for row in rows if isinstance(row, dict))
        pending = pending_material_changes(connection, family="CAUCIONES")
        offers, errors = [], set()
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise ValueError("IOL_REPO_REFERENCE_ROWS_INVALID")
                days, term_id = row.get("term_days"), row.get("term_id")
                if (type(days) is not int or not 1 <= days <= 90 or type(term_id) is not int or term_id <= 0
                        or ids[term_id] != 1 or tenors[days] != 1 or row.get("transport") != "IOL_REST"
                        or row.get("reference_only") is not True or row.get("currency") != "ARS"
                        or row.get("side") != "COLOCADORA" or type(row.get("book_position")) is not int
                        or row["book_position"] != 1):
                    raise ValueError("IOL_REPO_REFERENCE_IDENTITY_UNVERIFIED")
                ticker = "PESOS" + str(days)
                key = (ticker, "CAUCIONES", "BYMA", "ARS", "INMEDIATA")
                if any(row.get(field) not in (None, ticker) for field in ("ticker", "instrument")):
                    raise ValueError("IOL_REPO_REFERENCE_IDENTITY_UNVERIFIED")
                received = aware_datetime(row.get("received_at"))
                if (not section <= received <= at or (at - received).total_seconds() > MAX_BOOK_AGE_SECONDS
                        or received.astimezone(TZ).date() != at.astimezone(TZ).date()):
                    raise ValueError("IOL_REPO_REFERENCE_STALE_OR_FUTURE")
                start = received.astimezone(TZ).date()
                due = datetime.fromisoformat(row["due_date"].replace("Z", "+00:00")).date()
                if (due != theoretical_liquidity_date(start, ticker) or (due - start).days != days
                        or not es_dia_habil_operativo(start) or not es_dia_habil_operativo(due)):
                    raise ValueError("IOL_REPO_REFERENCE_MATURITY_UNVERIFIED")
                sides = row.get("provider_book_sides", {})
                if "first_level_comparison" in row:
                    # Only repeated levels with the same sides and equal
                    # economics can carry comparison metadata into an offer.
                    # A valid conflict diagnostic is never a usable quote.
                    from rc6_iol_market_gateway import _valid_repo_comparison
                    proof = row["first_level_comparison"]
                    if (not _valid_repo_comparison(proof) or not isinstance(sides, dict)
                            or set(sides) not in ({"bid"}, {"bid", "ask"})
                            or any(not isinstance(level, dict) for level in sides.values())
                            or any(proof[side + "_count"] != (proof["rows"] if side in sides else 0)
                                   or proof[side + "_diff"] not in ([], ["NUMERIC_TYPE"])
                                   for side in ("bid", "ask"))):
                        raise ValueError("IOL_REPO_REFERENCE_COMPARISON_UNVERIFIED")
                bid = sides.get("bid", {})
                rate = decimal_value(bid.get("rate"), "repo rate", positive=True)
                amount = decimal_value(bid.get("amount"), "repo amount", positive=True)
                minimum = decimal_value(row.get("minimum_amount"), "repo minimum", positive=True)
                maximum = reference_maximum(row, minimum)
                if (decimal_value(row.get("tna"), "repo rate", positive=True) != rate
                        or decimal_value(row.get("available_amount"), "repo amount", positive=True) != amount):
                    raise ValueError("IOL_REPO_REFERENCE_BID_CONFLICT")
                ask = row["provider_book_sides"].get("ask")
                if ask is not None:
                    decimal_value(ask.get("amount"), "repo ask amount", positive=True)
                    if rate > decimal_value(ask.get("rate"), "repo ask rate", positive=True):
                        raise ValueError("IOL_REPO_REFERENCE_CROSSED")
                reason = _catalog_reason(connection, key, at=at, pending=pending)
                if reason:
                    raise ValueError(reason)
                _, fee_provenance = iol_repo_fees("ARS", ticker, minimum, rate, days)
                evidence = {"schema": NATIVE_MODEL, "identity": list(key), "term_id": term_id,
                    "source": "IOL_REST", "route": "/broker/market-data/repos/quotes",
                    "source_receipt_sha256": sha256(_canonical_bytes(row)).hexdigest(),
                    "section_at": section.isoformat(), "received_at": received.isoformat(),
                    "provider_book_at": None, "provider_book_clock_verified": False,
                    "freshness_basis": "LOCAL_HTTP_RECEIPT_PAPER_MODEL", "side": "COLOCADORA",
                    "provider_due_date": row["due_date"], "maturity_clock": "MODEL_BYMA_REGULAR_CLOSE",
                    "day_count_basis": "PAPER_ACT_365", "principal_step": "PAPER_ONE_CURRENCY_UNIT",
                    "fee_payment": "PAPER_AT_MATURITY", "account_tariff_verified": False,
                    "fee_provenance": fee_provenance, "paper_only": True, "real_routes_used": []}
                if maximum is not None:
                    evidence["provider_maximum_principal"] = str(maximum)
                pin = sha256(_canonical_bytes(evidence)).hexdigest()
                offers.append(CaucionOffer(ticker, "ARS", rate / 100, start.isoformat(),
                    datetime.combine(due, COLOCADORA_CLOSE, TZ).isoformat(), received.isoformat(),
                    amount, minimum, Decimal(1), 365, "MATURITY", NATIVE_SOURCE_PREFIX + pin,
                    paper_fill_policy=NATIVE_FILL_POLICY, fee_authority=NATIVE_FEE_AUTHORITY,
                    paper_model_evidence=evidence))
            except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError) as exc:
                code = str(exc)
                errors.add(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,125}", code)
                           else "IOL_REPO_REFERENCE_INPUT_INVALID")
        return offers, sorted(errors)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return [], ["IOL_REPO_REFERENCE_UNAVAILABLE"]


def _qualified_offers(connection, claims, at):
    from cp_contract_evidence_v2_hf6 import pending_material_changes

    offers, rejected = [], set()
    identities = Counter(
        tuple(book["identity"]) for book in claims["books"]
        if isinstance(book, dict) and isinstance(book.get("identity"), list)
        and all(isinstance(part, str) for part in book["identity"])
    )
    try:
        pending = pending_material_changes(connection, family="CAUCIONES")
        for book in claims["books"]:
            try:
                offer = _offer(book, at=at, provider=claims["provider"])
                key = tuple(book["identity"])
                if identities[key] != 1:
                    rejected.add("CAUCION_REPO_BOOK_DUPLICATE_IDENTITY")
                    continue
                reason = _catalog_reason(connection, key, at=at, pending=pending)
                if reason:
                    rejected.add(reason)
                else:
                    offers.append(offer)
            except (TypeError, ValueError, ArithmeticError) as exc:
                code = str(exc)
                rejected.add(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,125}", code)
                             else "CAUCION_REPO_BOOK_FIELDS_INVALID")
    except sqlite3.Error:
        return [], ["CAUCION_REPO_BOOK_CATALOG_UNAVAILABLE"]
    return offers, sorted(rejected)
