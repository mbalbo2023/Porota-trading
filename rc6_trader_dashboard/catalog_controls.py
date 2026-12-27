"""Read-only presentation of independent inventory, candidate and native clocks."""
from datetime import timedelta

from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
from rc6_family_readiness import active_family_role, normalize_family
from rc6_iol_catalog_receipt import KEY, CLOCKS, DIGESTS
from rc6_iol_reference_inventory import IOL_CATALOG_UNAMBIGUOUS
from rc6_reference_observation_status import is_observed_reference, CURRENT_REFERENCE_READ_STATES

from .components import clock_text
from .projection import UNKNOWN, age, utc_clock

PRIVATE_CIRCUITS = {
    "FCI": "Tesorería controla clase, fecha de cuotaparte y rescate por símbolo y moneda.",
    "FUTUROS": "El Visor A3 controla el contrato, vencimiento y libro de la serie.",
    "CAUCIONES": "Cauciones controla plazo, vencimiento y libro de cada colocación.",
    "INDICES": "Referencia histórica de mercado; benchmark, sin admisión PAPER.",
    "ACCIONES_USA": "Referencia transfronteriza; sin admisión PAPER.",
    "FCI_EXTERIOR": "Referencia transfronteriza; sin admisión PAPER.",
}
WINDOW = timedelta(seconds=PAPER_PPI_IDENTITY_LKG_SECONDS)
CATALOG_CLOCK_NOTE = ("El inventario y la evaluación original de candidatos conservan sus fechas. "
                      "Cada confirmación de identidad dura hasta " + str(WINDOW.days) + " días desde la ficha. "
                      "El precio, la apertura de rueda y la admisión PAPER se verifican aparte.")


def reference_family(value):
    """Resolve only explicit exploratory namespaces, before execution aliases."""
    normalized = normalize_family(value)
    # Legacy inventory spelling has the same namespace but no PAPER authority.
    normalized = {"ACCIONESUSA": "ACCIONES_USA", "FCIEXTERIOR": "FCI_EXTERIOR"}.get(normalized, normalized)
    role, _ = active_family_role(normalized)
    return normalized if role in {"BENCHMARK_REFERENCE_ONLY", "CROSS_BORDER_REFERENCE_ONLY"} else None


def _valid(value, now):
    stamp = utc_clock(value)
    return stamp if stamp and stamp <= utc_clock(now) else None


def _inventory_age(row, now):
    delta = age(row.get("last_seen_at"), now)
    if delta is None:
        return "Reloj de origen ausente, inválido o posterior al corte."
    days = int(delta // 86400)
    age_text = f"{days} días" if days != 1 else "1 día"
    return age_text + (" · fuera del plazo del inventario de origen" if row["freshness"] == "STALE"
                       else " · dentro del plazo del inventario de origen")


def annotate(p, row, native, review):
    """Resolve only comparable, dated receipts. Rejections win temporal ties."""
    row["origin_age"] = _inventory_age(row, p.now)
    reference = reference_family(row.get("family"))
    if reference:
        row["catalog_scope_reason"] = PRIVATE_CIRCUITS[reference]
    if p.market_provider != "IOL_REST":
        return
    row["catalog_provider"] = p.market_provider
    family = row["family"]
    row["catalog_scope_reason"] = PRIVATE_CIRCUITS.get(reference or family, CATALOG_CLOCK_NOTE)
    if is_observed_reference(row.get("status")):
        row["catalog_scope_reason"] += " Variante de referencia del catálogo. La ficha no otorga admisión PAPER."
    if (row.get("readiness") == "CATALOG_AMBIGUOUS" or "AMBIG" in str(row.get("catalog_reason")).upper()):
        row["identity_check"] = "Identidad ambigua · revisar variante"
        return
    if not row.get("identity") or any(row.get(field) in {UNKNOWN, "UNKNOWN", "UNVERIFIED", "N/A"}
                                      for field in KEY):
        row["identity_check"] = "Datos de identidad incompletos"
        return
    if row.get("status") not in CURRENT_REFERENCE_READ_STATES:
        row["identity_check"] = "Registro histórico · revisar estado de origen"
        return
    if not _valid(row.get("last_seen_at"), p.now):
        row["identity_check"] = "Reloj de origen sin verificar"
        return

    checked = _valid(review.get("checked_at"), p.now)
    if checked:
        row.update(reviewed_at=checked, review_reason=review.get("reason"),
                   review_contract_reason=review.get("contract_reason"))
    row.update(native)
    control = _valid(native.get("iol_asset_received_at"), p.now)
    rejection = _valid(native.get("iol_catalog_rejected_at"), p.now)
    if checked and review.get("state") == "BLOCKED" and (not rejection or checked >= rejection):
        rejection = checked
    if checked and review.get("state") in {"FRESH", "STALE"}:
        asset = _valid(review.get("asset_received_at"), p.now)
        term = _valid(review.get("settlement_received_at"), p.now)
        if asset and term and asset <= term <= checked and (not control or asset > control):
            control = asset
            row.update(p.iol_catalog_fields(asset, term), catalog_control_source="Colector IOL · ficha con plazo explícito")
    if rejection and (not control or rejection >= control):
        row.update(iol_catalog_rejected_at=rejection, iol_catalog_freshness="BLOCKED",
                   catalog_control_source=("Colector IOL" if rejection == checked else "Escáner IOL"),
                   identity_check="Identidad con conflicto · revisar variante")
        return
    if control and control < utc_clock(row["last_seen_at"]):
        row.update(iol_catalog_freshness=UNKNOWN, identity_check="Confirmación IOL anterior a la ficha de origen")
        return
    if control:
        row.pop("iol_catalog_rejected_at", None)
        row.setdefault("catalog_control_source", "Escáner IOL · ficha y plazo")
        row["identity_check"] = ("Ficha corroborada por IOL" if row["iol_catalog_freshness"] == "FRESH"
                                 else "Confirmación IOL anterior al plazo de vigencia")
    elif reference:
        row["identity_check"] = "Referencia de mercado · sin admisión PAPER"
    elif family in PRIVATE_CIRCUITS:
        row["identity_check"] = {"FCI": "Control por cuotaparte", "FUTUROS": "Control por serie A3",
                                 "CAUCIONES": "Control por colocación", "INDICES": "Referencia de mercado"}[family]
    elif is_observed_reference(row.get("status")):
        row["identity_check"] = "Referencia de mercado · sin confirmación IOL exacta"
    elif row.get("iol_catalog_freshness") == UNKNOWN or review.get("state") == UNKNOWN:
        row["identity_check"] = "Confirmación IOL sin verificar"
    else:
        label = "Inventario histórico" if row["freshness"] == "STALE" else "Inventario de origen"
        row["identity_check"] = label + " · sin confirmación IOL exacta"


def _scanner_summary(p):
    """Group the exact SQLite scanner receipts only. No credit for other sources."""
    s = p.store
    table = "iol_catalog_receipts"
    if not (set(KEY + CLOCKS + DIGESTS) <= s.columns(table)
            and set(KEY + ("status", "settlement_source", "last_seen_at")) <= s.columns("financial_instrument_catalog")):
        return None
    rejection = "i.rejected_at" if "rejected_at" in s.columns(table) else "NULL"
    exact = ",".join(KEY)
    ledger, verified = "", ""
    if set(KEY + ("detail",)) <= s.columns("candidate_identity_v2"):
        ledger = f"LEFT JOIN candidate_identity_v2 d USING({exact})"
        verified = "AND UPPER(COALESCE(d.detail,'')) NOT LIKE '%AMBIG%'"
    statuses = {f"ref_status_{i}": value for i, value in enumerate(CURRENT_REFERENCE_READ_STATES)}
    status_slots = ",".join(":" + name for name in statuses)
    query = f"""WITH scoped AS (
        SELECT i.instrument_type, utc_clock(i.asset_received_at) asset,
               utc_clock(i.settlement_received_at) term,
               COUNT(*) OVER (PARTITION BY {','.join('i.' + k for k in KEY)}) n,
               ({rejection} IS NULL OR utc_clock({rejection}) < utc_clock(i.asset_received_at)) unrejected,
               (typeof(i.asset_sha256)='text' AND typeof(i.settlement_sha256)='text'
                AND length(i.asset_sha256)=64 AND i.asset_sha256 NOT GLOB '*[^a-f0-9]*'
                AND length(i.settlement_sha256)=64 AND i.settlement_sha256 NOT GLOB '*[^a-f0-9]*') digests
          FROM iol_catalog_receipts i
          JOIN financial_instrument_catalog f USING({exact}) {ledger}
         WHERE f.status IN ({status_slots}) AND utc_clock(f.last_seen_at)<=utc_clock(i.asset_received_at)
           AND i.currency IN ('ARS','USD','USD_MEP','USD_CCL') AND i.market='BYMA'
           AND i.settlement IN ('INMEDIATA','A-24HS') {verified}
           AND {IOL_CATALOG_UNAMBIGUOUS}
    )
    SELECT instrument_type, MAX(asset) latest, COUNT(*) proofs, SUM(asset>=:since) current_count
      FROM scoped WHERE n=1 AND digests AND unrejected AND asset<=term AND term<=:at
      GROUP BY instrument_type"""
    before = len(s.errors)
    rows = s.query(query, {**statuses, "at": utc_clock(p.now), "since": utc_clock(p.now - WINDOW)})
    return None if before != len(s.errors) else {r["instrument_type"]: r for r in rows}


def family_controls(p, counts):
    """Independent denominators. A single current key never refreshes a family."""
    if getattr(p, "market_provider", None) != "IOL_REST":
        return
    from rc6_iol_catalog_review import family_catalog_assessments

    scanner = _scanner_summary(p)
    assessments = family_catalog_assessments(p.store.path, p.now)
    for family, group in counts.items():
        if family in PRIVATE_CIRCUITS:
            group["identity_controls"] = PRIVATE_CIRCUITS[family]
            group["catalog_check"] = "Circuito especializado"
            continue
        summary = (scanner or {}).get(family)
        if scanner is None:
            message = "Escáner IOL sin registro verificable de confirmaciones."
        elif not summary:
            message = "Sin confirmaciones exactas en el registro del escáner IOL."
        else:
            message = (f"Escáner IOL · confirmaciones vigentes {summary['current_count']} de {summary['proofs']}. "
                       f"Última ficha {clock_text(summary['latest'])}.")
        if family in {"BONOS", "LETRAS", "OBLIGACIONES"}:
            message += " El detalle de cada variante comprueba además los recibos del libro nativo de deuda."
        group["catalog_check"] = ("Escáner IOL · " + clock_text(summary["latest"]) if summary
                                  else "Sin ficha IOL acreditada")
        assessment = assessments.get(family)
        if assessment and _valid(assessment.get("assessment_at"), p.now):
            group["catalog_check"] = "Revisión IOL · " + clock_text(assessment["assessment_at"])
            message += (f" Revisión de catálogo IOL {clock_text(assessment['assessment_at'])} · "
                        f"{assessment['checked']} revisadas, {assessment['corroborated']} corroboradas, "
                        f"{assessment['contract_verified']} con contrato estático verificado al corte. "
                        "La revisión incluye al escáner. Los conteos se superponen.")
            if _valid(assessment.get("source_as_of"), p.now):
                message += f" Última ficha de la revisión {clock_text(assessment['source_as_of'])}."
            if assessment.get("reason"):
                message += f" Motivo predominante · {assessment['reason']}."
        group["identity_controls"] = message
