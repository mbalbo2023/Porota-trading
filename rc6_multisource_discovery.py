"""RC6 dynamic multi-source discovery plan.

Universe authority is not a checked-in ticker list. PPI is queried first with
programmatically generated prefixes; IOL and BYMA caches can add identities or
fill metadata. Discovery does not itself authorize PAPER execution.
"""
from __future__ import annotations
import json, os
import unicodedata
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any

from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
from bs_instrument_contracts import cash_currency, family_name

FAMILY_SOURCE_RECORD = Path(__file__).resolve().parent / "docs/audit/RC6_FAMILY_SOURCES_2026-12-04.json"
FAMILY_SOURCE_RECORD_SHA256 = "d17e5945e0040e9e4b64f7c46369e19c5363aefe979fbf0f575572a5100ea661"


@lru_cache(maxsize=2)
def dated_family_source_record(path, digest):
    """Read the immutable observation shared by the dashboard and cold-start discovery."""
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("FAMILY_SOURCE_DIGEST_MISMATCH")
    data = json.loads(raw)
    if (data["schema"] != "porota.rc6.family-source-evidence.v1"
            or data["operational_admission_changed"] is not False):
        raise ValueError("FAMILY_SOURCE_RECORD_INVALID")
    return data

PREFIXES=tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
PPI_QUERY_TYPES={
    "ACCIONES":"ACCIONES",
    "CEDEARS":"CEDEARS",
    "ETFS":"ETF",
    "BONOS":"BONOS",
    "LETRAS":"LETRAS",
    "OBLIGACIONES":"ON",
    "OPCIONES":"OPCIONES",
    "FUTUROS":"FUTUROS",
    "CAUCIONES":"CAUCIONES",
    "FCI":"FCI",
}
PPI_MARKETS={
    "ACCIONES":("BYMA",),"CEDEARS":("BYMA",),"ETFS":("BYMA",),
    "BONOS":("BYMA",),"LETRAS":("BYMA",),"OBLIGACIONES":("BYMA",),
    "OPCIONES":("BYMA",),"FUTUROS":("ROFEX","A3"),
    "CAUCIONES":("BYMA",),"FCI":("BYMA",),"INDICES":("BYMA",),
}
DEFAULT_SETTLEMENT={
    "ACCIONES":"A-24HS","CEDEARS":"A-24HS","ETFS":"A-24HS",
    "BONOS":"A-24HS","LETRAS":"A-24HS","OBLIGACIONES":"A-24HS",
    "OPCIONES":"INMEDIATA","FUTUROS":"INMEDIATA",
    "CAUCIONES":"INMEDIATA","FCI":"INMEDIATA",
}
MARKET_ALIAS={"BCBA":"BYMA","BYMA":"BYMA","ROFEX":"A3","A3":"A3"}
TERM_ALIAS={"T1":"A-24HS","24HS":"A-24HS","A-24HS":"A-24HS",
            "T0":"INMEDIATA","CI":"INMEDIATA","INMEDIATA":"INMEDIATA"}
_ACCENTS = str.maketrans("ÁÉÍÓÚ", "AEIOU")

def canonical_family(value: Any) -> str:
    # Only complete known provider labels. Preserve an unrecognized label
    # literally instead of guessing from a partial word or a ticker.
    original = str(value or "").strip().upper()
    key = " ".join(unicodedata.normalize("NFC", original).split())
    key = key.translate(_ACCENTS)
    try:return family_name(key)
    except ValueError:
        aliases={"TIT. PUBLICOS":"BONOS","OBL.NEG.":"OBLIGACIONES",
                 "OBL.PYME":"OBLIGACIONES","FONDO COMUN DE INVERSION":"FCI",
                 "OBLIGACION":"OBLIGACIONES", "OBLIGACION NEGOCIABLE":"OBLIGACIONES",
                 "FDOS.INV":"FCI","FONDOS COTIZ.":"ETFS","LETRA / NOTA":"LETRAS",
                 "INDICE":"INDICES","INDICES":"INDICES"}
        return aliases.get(key,original)


def _byma_explicit_fields(row):
    """Read economic labels only, never derive them from prices or suffixes."""
    currencies = set()
    for field in ("currency", "moneda", "currency_code"):
        if row.get(field) in (None, ""):
            continue
        try:
            currencies.add(cash_currency(row[field]))
        except ValueError:
            currencies.add(None)
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    # Opaque numeric settlement codes are not settlement witnesses.
    terms = {canonical_settlement(row[k]) for k in ("term", "settlement") if row.get(k)}
    code = canonical_settlement(row.get("settlement_code"))
    if code in TERM_ALIAS.values():
        terms.add(code)
    term = next(iter(terms)) if len(terms) == 1 else ("UNKNOWN" if terms else None)
    return currency, term, len(terms) > 1 or len(currencies) > 1 or None in currencies

def canonical_market(value: Any) -> str:
    raw=str(value or "").strip().upper()
    return MARKET_ALIAS.get(raw,raw)

def canonical_settlement(value: Any, family: str="") -> str:
    raw=str(value or "").strip().upper()
    if raw:return TERM_ALIAS.get(raw,raw)
    return DEFAULT_SETTLEMENT.get(canonical_family(family),"")

def ppi_query_plan(*, day: date|None=None, prefixes_per_family: int|None=None,
                   include_reference_indices=False):
    """Rotate on audited trading sessions, matching the catalog scheduler.

    Prefixes are generated code, never a ticker allowlist. A record returned by
    PPI is authoritative evidence of existence; the query prefix is not.
    """
    day=day or date.today()
    if not es_dia_habil_operativo(day):
        return []
    width=prefixes_per_family or int(os.getenv("PPI_DISCOVERY_PREFIXES_PER_FAMILY","4"))
    width=max(1,min(width,len(PREFIXES)))
    calendar_start = date(min(ANIOS_AUDITADOS), 1, 1)
    session_index = sum(
        es_dia_habil_operativo(calendar_start + timedelta(days=offset))
        for offset in range((day - calendar_start).days)
    )
    start = (session_index * width) % len(PREFIXES)
    out=[]
    families=(*PPI_QUERY_TYPES,"INDICES") if include_reference_indices else tuple(PPI_QUERY_TYPES)
    for offset,family in enumerate(families):
        # PPI's documented/read-only caucion adapter uses the family alias
        # CAUCION and expands it to the exact PESOS{días}/DOLAR{días} set.
        # Rotating one-character prefixes bypass that adapter and let the ten
        # exact identities age to STALE even though the specialized probe can
        # still see them.
        if family == "CAUCIONES":
            for market in PPI_MARKETS[family]:
                out.append(("CAUCION", PPI_QUERY_TYPES[family],
                            DEFAULT_SETTLEMENT[family], market, True, family))
            continue
        base=(start+offset*3)%len(PREFIXES)
        chosen=[PREFIXES[(base+i)%len(PREFIXES)] for i in range(width)]
        for market in PPI_MARKETS[family]:
            for prefix in chosen:
                out.append((prefix,PPI_QUERY_TYPES.get(family,family),
                            DEFAULT_SETTLEMENT.get(family,""),market,True,family))
    return out

def _rows(path: Path, source: str):
    try:payload=json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError,json.JSONDecodeError):return []
    if source=="IOL":
        values=payload.get("symbols") if isinstance(payload,dict) else []
        out=[]
        for row in values if isinstance(values,list) else []:
            if not isinstance(row,dict):continue
            family=canonical_family(row.get("asset_type") or row.get("family"))
            symbol=str(row.get("symbol") or "").strip().upper()
            if not family or not symbol:continue
            if str(row.get("state") or "").upper() != "READY":
                continue
            quote=row.get("quote") if isinstance(row.get("quote"),dict) else {}
            observed=_provider_timestamp(
                quote.get("provider_observed_at") or row.get("provider_observed_at"))
            if not observed:
                continue
            out.append({
                "ticker":symbol,"instrument_type":family,
                "market":canonical_market(row.get("market") or "BYMA"),
                "currency":row.get("currency"),
                "settlement":canonical_settlement(row.get("term"),family),
                "description":str(row.get("description") or ""),
                "units_per_lot":row.get("units_per_lot"),
                "source":"IOL_COMPLEMENTARY","source_channel":"IOL_OBSERVATION",
                "observed_at":observed,
                "provider_observed_at":quote.get("provider_observed_at"),
                "identity_evidence":{
                    "market_explicit":bool(row.get("market")),
                    "currency_explicit":bool(row.get("currency")),
                    "settlement_explicit":bool(row.get("term")),
                },
                "raw":row,
            })
        return out
    if source=="BYMA":
        out=[]
        for block in payload.get("sources",[]) if isinstance(payload,dict) else []:
            if not isinstance(block,dict) or str(block.get("source") or "").upper()!="BYMA":continue
            if str(block.get("status") or "") not in {"SCRAPED_PUBLIC_DATA", "REACHABLE_STRUCTURED_DATA", "SCRAPED_HTML_DATA"} or block.get("error"):
                continue
            if int(block.get("http_status") or 200) >= 400:
                continue
            for row in block.get("records",[]) if isinstance(block.get("records"),list) else []:
                if not isinstance(row,dict):continue
                provider_observed=_provider_timestamp(
                    row.get("provider_observed_at") or row.get("timestamp"))
                capture_observed=_provider_timestamp(
                    block.get("observed_at") or payload.get("collected_at"))
                # BYMA's public tables often omit a per-row exchange timestamp.
                # The successful structured HTTP capture still dates the
                # observation; keep that distinction explicit instead of
                # silently discarding the whole source as undated.
                # Capture time proves acquisition, not economic quote time.
                # Keep it for provenance, but never let it satisfy dynamic
                # market freshness when the provider omitted its timestamp.
                observed=provider_observed
                family=canonical_family(row.get("family"))
                symbol=str(row.get("symbol") or row.get("ticker") or "").strip().upper()
                if not family or not symbol:continue
                currency, term, conflict = _byma_explicit_fields(row)
                out.append({
                    "ticker":symbol,"instrument_type":family,"market":"BYMA",
                    "currency":currency,
                    "settlement":canonical_settlement(term,family),
                    "description":str(row.get("description") or ""),
                    "source":"BYMA_PUBLIC_COMPLEMENTARY","source_channel":"BYMA_PUBLIC",
                    "observed_at":observed,
                    "provider_observed_at":provider_observed,
                    "capture_observed_at":capture_observed,
                    "freshness_basis":"PROVIDER_TIMESTAMP" if provider_observed else (
                        "STRUCTURED_CAPTURE_TIMESTAMP" if capture_observed else "UNKNOWN"),
                    "identity_evidence":{
                        "market_explicit":True,
                        "currency_explicit":bool(currency),
                        "settlement_explicit":term in TERM_ALIAS.values(),
                        "identity_conflict":conflict,
                    },
                    "raw":row,
                })
        return out
    return []

def _iol_option_observation(raw: dict) -> dict:
    """Read a legacy IOL option sidecar without granting contract authority."""
    row=dict(raw)
    original=row.get("option_chain_evidence")
    detail=dict(original) if isinstance(original,dict) else {}
    if row.get("financial_contract_v17") is not None:
        detail["legacy_financial_contract_unverified"]=row["financial_contract_v17"]
    if "contract_lot" in detail:
        detail["legacy_contract_lot_unverified"]=detail.pop("contract_lot")
    if "contract_lot_source" in detail:
        detail["legacy_contract_lot_source_unverified"]=detail.pop("contract_lot_source")
    if detail.get("series_identity_state") != "EXACT_IOL_ASSET_INFO":
        if row.get("market") is not None:
            detail["legacy_market_unverified"]=row["market"]
        if row.get("currency") is not None:
            detail["legacy_currency_unverified"]=row["currency"]
        row.update(market=None,currency=None)
    detail.update(series_adjustment_state="NO_VERIFICADO",contract_state="NO_VERIFICADO")
    row["option_chain_evidence"]=detail
    row["financial_contract_v17"]=None
    return row


def iol_fund_reference_rows(payload):
    """Preserve the capture and scope of the inventory and of each REST asset."""
    rest = payload.get("source") == "IOL_REST"
    inventory_at = (payload.get("section_observed_at") or {}).get("fci")
    for row in payload.get("fci") or []:
        if isinstance(row, dict):
            yield {**row, "source_method": "get_fci_funds",
                   "observed_at": row.get("observed_at") or inventory_at or
                   (None if rest else payload.get("refreshed_at"))}
    details = payload.get("fci_asset_references")
    if isinstance(details, dict):
        for symbol, row in details.items():
            if (isinstance(row, dict) and row.get("asset") == symbol
                    and row.get("transport") == "IOL_REST" and row.get("observed_at")):
                yield {**row, "source_method": "get_asset_info"}


def _family_reference_rows(path: Path):
    payload=_load(path)
    out=[]
    for raw in payload.get("records",[]) if isinstance(payload,dict) else []:
        if not isinstance(raw,dict): continue
        family=canonical_family(raw.get("instrument_type") or raw.get("family"))
        ticker=str(raw.get("ticker") or raw.get("symbol") or "").strip().upper()
        if not family or not ticker: continue
        row=_iol_option_observation(raw) if family=="OPCIONES" else dict(raw)
        explicit_market=bool(row.get("market"))
        explicit_currency=bool(row.get("currency"))
        explicit_settlement=bool(row.get("settlement") or row.get("term"))
        row["ticker"]=ticker
        row["instrument_type"]=family
        row["market"]=canonical_market(
            row.get("market") or ("UNKNOWN" if family=="OPCIONES" else "BYMA"))
        row["settlement"]=canonical_settlement(row.get("settlement") or row.get("term"),family)
        row["source"]="IOL_COMPLEMENTARY"
        row["source_channel"]="IOL_FAMILY_REFERENCE"
        row["observed_at"]=row.get("observed_at") or payload.get("refreshed_at")
        row["identity_evidence"]={
            "market_explicit":explicit_market,
            "currency_explicit":explicit_currency,
            "settlement_explicit":explicit_settlement,
        }
        out.append(row)
    # FCI inventory is discovery evidence, not a complete trading contract.
    for raw in iol_fund_reference_rows(payload) if isinstance(payload,dict) else ():
        metadata = raw["source_method"] == "get_asset_info"
        if not metadata and (not raw.get("operable") or
                             (payload.get("source") == "IOL_REST" and not raw["observed_at"])): continue
        ticker=str(raw.get("asset") or "").strip().upper()
        if not ticker: continue
        out.append({
            "ticker":ticker,"instrument_type":"FCI",
            "market":canonical_market(raw.get("market") or "BYMA"),
            "currency":raw.get("currency"),
            "settlement":canonical_settlement(raw.get("term") or "T0","FCI"),
            "description":str(raw.get("description") or ""),
            "source":"IOL_COMPLEMENTARY","source_channel":"IOL_FAMILY_REFERENCE",
            "observed_at":raw["observed_at"],
            "identity_evidence":{
                "market_explicit":bool(raw.get("market")),
                "currency_explicit":bool(raw.get("currency")),
                "settlement_explicit":metadata and bool(raw.get("term")),
            },
            "fci_type":raw.get("fciType"),
            "raw":dict(raw),
        })
    return out

def _provider_timestamp(value):
    """Accept only an explicit provider datetime as liveness evidence."""
    if not value:
        return None
    try:
        parsed=datetime.fromisoformat(str(value).replace("Z","+00:00"))
    except (TypeError,ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.isoformat()


def _load(path: Path):
    try:
        value=json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError,json.JSONDecodeError):
        return {}

def complementary_discovery(root: Path|str="/app/data/market"):
    """Return complements in strict source order: IOL first, BYMA last.

    PPI is not in this list because the persistent financial catalog is the
    primary identity authority.  We intentionally keep both IOL and BYMA rows
    for the same identity instead of collapsing them to one winner: IOL gets
    the first chance to fill a missing field/contract and BYMA can only fill
    what is still missing afterwards.
    """
    root=Path(root)
    values=(
        _rows(root/"iol_observation_latest.json","IOL")
        + _family_reference_rows(root/"iol_family_reference_latest.json")
        + _rows(root/"rc6_public_sources_latest.json","BYMA")
    )
    source_rank={"IOL_COMPLEMENTARY":1,"BYMA_PUBLIC_COMPLEMENTARY":2}
    channel_rank={"IOL_OBSERVATION":1,"IOL_FAMILY_REFERENCE":2,"BYMA_PUBLIC":3}
    indexed=list(enumerate(values))
    indexed.sort(key=lambda item:(
        source_rank.get(str(item[1].get("source") or ""),99),
        channel_rank.get(str(item[1].get("source_channel") or ""),99),
        item[0],
    ))
    return [row for _,row in indexed]
