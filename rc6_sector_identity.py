"""Read-only sector evidence. A risk group never grants instrument eligibility.

The local reference is release-pinned. Only the native catalog can identify a
new variant by ISIN or Caja de Valores code. Complementary feeds, ticker
suffixes, company descriptions and free-form sector fields are not authorities.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

from bs_instrument_contracts import aware_datetime, cash_currency
from rc6_multisource_discovery import canonical_family, canonical_market, canonical_settlement

REFERENCE = Path(__file__).with_name("POROTA_SECTOR_IDENTITIES_V2.json")
REFERENCE_SHA256 = "e24d8800f30c96cedf8dd4bb5cd8b81196a09e49624ea28676c6ad4c8ab5aece"
_CURRENCIES = {"ARS", "USD", "USD_MEP", "USD_CCL"}
_FAMILIES = {"ACCIONES", "CEDEARS", "BONOS", "OBLIGACIONES", "LETRAS", "ETFS"}
_SOURCES = {"PPI_FIELD", "REQUEST_CANDIDATE"}
_PUBLIC_RISK = {"SOBERANO_ARGENTINA", "SUBSOBERANO_ARGENTINA"}


def _isin(value):
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
        return False
    digits = "".join(str(int(c, 36)) for c in value)
    return sum(sum(divmod(int(c) * (1 + i % 2), 10)) for i, c in enumerate(digits[::-1])) % 10 == 0


def _required(condition):
    if not condition:
        raise ValueError("SECTOR_REFERENCE_INVALID")


def sector_clock(at=None):
    """Use one cutoff for the CSV and registry, keeping legacy UTC replay clocks."""
    if at is None:
        return datetime.now(timezone.utc)
    when = at if isinstance(at, datetime) else datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when


def _load_registry(as_of=None):
    payload = REFERENCE.read_bytes()
    if sha256(payload).hexdigest() != REFERENCE_SHA256:
        raise ValueError("SECTOR_REFERENCE_DIGEST")
    doc = json.loads(payload)
    _required(doc["schema"] == "rc6.sector-identities.v2" and doc["reviewed"] is True
              and doc["purpose"] == "PAPER_SECTOR_EXPOSURE_ONLY" and doc["entry_authority"] is False
              and doc["author"] and doc["market"] == "BYMA"
              and doc["record_columns"] == ["ticker", "issuer_cuit_or_exposure", "cajaValoresCode", "isin"])
    start = aware_datetime(doc["effective_at"])
    revisions = {start}
    sources = doc["sources"]
    _required(all(url.startswith("https://") for url in sources.values()))
    receipt = doc["identity_receipt"]
    _required(receipt["provider"] == "PPI_PRIMARY" and
              receipt["source"].startswith("https://github.com/mbalbo2023/Porota-trading/actions/runs/") and
              re.fullmatch("[a-f0-9]{64}", receipt["archive_sha256"]))
    direct, codes, issuers = {}, {}, {}
    for cuit, (group, authority) in doc["issuers"].items():
        _required(re.fullmatch(r"[0-9]{11}", cuit) and authority in sources
                  and sum(int(x) * w for x, w in zip(cuit, (5, 4, 3, 2, 7, 6, 5, 4, 3, 2, 1))) % 11 == 0)
        issuers[cuit] = dict(sector=group, source=sources[authority], issuer_cuit=cuit, author=doc["author"],
                             effective_at=doc["effective_at"], reference_sha256=REFERENCE_SHA256)
    for batch in doc["batches"]:
        family, currency = batch["family"], batch["currency"]
        _required(family in _FAMILIES and currency in _CURRENCIES and batch["records"])
        effective_at = batch.get("effective_at", doc["effective_at"])
        effective = aware_datetime(effective_at)
        _required(effective >= start)
        revisions.add(effective)
        # Filter before indexing. A future Caja/ISIN must not resolve or
        # create an ambiguity for a different symbol in an earlier replay.
        if as_of is not None and effective > as_of:
            continue
        source = sources[batch["source"]]
        for ticker, target, caja, isin in batch["records"]:
            identity = ticker, family, doc["market"], currency
            _required(identity not in direct and re.fullmatch(r"[A-Z0-9.\-]{1,24}", ticker))
            _required(not isin or _isin(isin))
            _required(not caja or re.fullmatch(r"[1-9][0-9]{0,9}", caja))
            _required(isin or caja or family == "ETFS")
            if target.isdigit():
                sector, group_source = issuers[target]["sector"], issuers[target]["source"]
            else:
                sector, group_source = target, sources.get(batch["economic_source"], source)
                _required(not batch["economic_source"] or batch["economic_source"] in sources)
            _required(re.fullmatch(r"[A-Z][A-Z0-9_]{1,40}", sector))
            evidence = dict(sector=sector, source=source, sector_source=group_source,
                            author=doc["author"], effective_at=effective_at,
                            reference_sha256=REFERENCE_SHA256, reference_identity=identity)
            if target.isdigit():
                evidence["issuer_cuit"] = target
            for field, value in (("cajaValoresCode", caja), ("isin", isin)):
                if value:
                    index_key = family, doc["market"], field, value
                    # A local and an international line can share the ISIN
                    # (e.g. GD38 and Caja 71090). Never choose the first line.
                    aliases = codes.setdefault(index_key, {})
                    _required(not aliases or field == "isin" and caja and all(
                        a.get("cajaValoresCode") and a["sector"] == sector for a in aliases.values()))
                    aliases[identity] = evidence
                    evidence[field] = value
            direct[identity] = evidence
    if as_of is None:
        _required({key[1] for key in direct} == _FAMILIES)
    return sorted(revisions), direct, codes, issuers


# Cache by reference revision, never by individual decision or query time.
_registry = lru_cache(maxsize=2)(_load_registry)


def validate_registry() -> dict[str, int]:
    """Read bytes anew for preflight. Counts are references, never READY counts."""
    _, direct, _, _ = _load_registry()
    return dict(sorted(Counter(key[1] for key in direct).items()))


class SectorMap(dict):
    """Bounded lookup by four-key or by exact underlying within its venue."""

    def __init__(self, rows):
        super().__init__(rows)
        self.by_contract = defaultdict(dict)
        self.by_underlying = defaultdict(dict)
        for key, value in self.items():
            self.by_contract[key[:4]][key] = value
            self.by_underlying[key[0], key[2]][key] = value


def _put(rows, key, item):
    previous = rows.setdefault(key, item)
    if previous["sector"] != item["sector"]:
        rows[key] = {"sector": None}


def _text(value):
    return str(value or "").strip().upper()


def _native_record(key, raw, direct, codes, issuers):
    """Resolve only on the provider's identity, never use descriptive strings."""
    _, family, market, _, settlement = key
    exact = direct.get(key[:4])
    if _text(raw.get("_discovery_source")) != "PPI_PRIMARY":
        return None
    try:
        identity = (_text(raw.get("ticker") or raw.get("symbol")),
                    canonical_family(raw.get("type") or raw.get("instrumentType")),
                    canonical_market(raw.get("market")), cash_currency(raw.get("currency")))
    except (TypeError, ValueError):
        return {"sector": None}
    if (identity != key[:4] or
            raw.get("settlement") and canonical_settlement(raw["settlement"], family) != settlement):
        return {"sector": None}
    hits = {key[:4]: exact} if exact else None
    basis = "REVIEWED_PRODUCT"
    fields = {}
    cuits = {_text(raw[field]) for field in ("issuer_cuit", "cuitEmisor") if raw.get(field)}
    if len(cuits) > 1:
        return {"sector": None}
    cuit = next(iter(cuits), None)
    for field, method in (("isin", "REVIEWED_PPI_ISIN"), ("cajaValoresCode", "REVIEWED_PPI_CAJA")):
        value = _text(raw.get(field))
        if value in {"", "0", "UNKNOWN", "NO_VERIFICADO"}:
            continue
        if field == "cajaValoresCode":
            value = value.lstrip("0")
            if not re.fullmatch("[1-9][0-9]{0,9}", value):
                return {"sector": None}
        if field == "isin" and not _isin(value):
            return {"sector": None}
        fields[field] = value
        matches = codes.get((family, market, field, value))
        if matches:
            hits = matches if hits is None else {k: v for k, v in hits.items() if k in matches}
            basis = method
    if hits is not None:
        if len(hits) != 1:
            return {"sector": None}
        entry = next(iter(hits.values()))
        if any(entry.get(name) and entry[name] != value for name, value in fields.items()):
            return {"sector": None}
        if cuit and entry.get("issuer_cuit") and cuit != entry["issuer_cuit"]:
            return {"sector": None}
        if basis == "REVIEWED_PRODUCT" and family != "ETFS":
            # A reused ticker is not proof of an issuer or a program.
            if not cuit or cuit != entry.get("issuer_cuit"):
                return None
            basis = "REVIEWED_PPI_ISSUER"
        return dict(entry, basis=basis)
    if family in {"BONOS", "LETRAS", "OBLIGACIONES"} and cuit in issuers:
        if (family == "OBLIGACIONES") == (issuers[cuit]["sector"] in _PUBLIC_RISK):
            return {"sector": None}
        return dict(issuers[cuit], basis="REVIEWED_PPI_ISSUER")
    return None


def add_sector_evidence(connection, rows, *, symbols=None, at=None):
    """Augment only the current SQLite snapshot. No network or catalog writes."""
    if not connection.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                                 AND name='financial_instrument_catalog'""").fetchone():
        return
    columns = {field[0] for field in connection.execute(
        "SELECT * FROM financial_instrument_catalog LIMIT 0").description}
    if not {"ticker", "instrument_type", "market", "currency", "settlement",
            "status", "settlement_source", "metadata_json"} <= columns:
        # Legacy projections do not constitute provider identity evidence.
        return
    revisions, direct, codes, issuers = _registry()
    when = sector_clock(at)
    if when < revisions[0]:
        return
    if when < revisions[-1]:
        _, direct, codes, issuers = _registry(max(t for t in revisions if t <= when))
    # MERV may arrive through IOL's independently checked product record. The
    # ETF is a local index exposure, not the financial sector of its manager.
    for four, item in direct.items():
        if four[1] == "ETFS" and (symbols is None or four[0] in symbols):
            _put(rows, (*four, "A-24HS"), dict(item, basis="REVIEWED_INDEX_PRODUCT"))
    parameters = sorted(symbols or ())
    if symbols is not None and not parameters:
        return
    scope = " AND ticker IN (" + ",".join("?" for _ in parameters) + ")" if parameters else ""
    query = """SELECT ticker,instrument_type,market,currency,settlement,settlement_source,metadata_json
               FROM financial_instrument_catalog WHERE status='AVAILABLE' AND market='BYMA'
               AND instrument_type IN ('ACCIONES','CEDEARS','BONOS','LETRAS','OBLIGACIONES','ETFS')
               AND settlement_source IN ('PPI_FIELD','REQUEST_CANDIDATE')""" + scope
    for ticker, family, market, currency, settlement, source, payload in connection.execute(query, parameters):
        key = ticker, family, market, currency, settlement
        if (not all(key) or source not in _SOURCES or currency not in _CURRENCIES
                or settlement not in {"INMEDIATA", "A-24HS"}):
            continue
        try:
            raw = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        evidence = _native_record(key, raw, direct, codes, issuers)
        if evidence:
            _put(rows, key, evidence)
