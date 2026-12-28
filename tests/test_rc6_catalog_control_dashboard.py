"""Exact native controls can supplement the ledger without refreshing it."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import sqlite3

from bs4 import BeautifulSoup
import pytest

from rc6_iol_reference_inventory import SCHEMA, SUMMARY, SUMMARY_SCHEMA, _bucket
from rc6_ppi_shared_feed import _sha
from rc6_trader_dashboard import datasets, views_instruments, views_trading, views_universe
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store


NOW = datetime.fromisoformat("2026-12-12T17:32:51.095610+00:00")
CHECKED = "2026-11-26T23:44:19.645870+00:00"
ORIGIN = "2026-11-26T23:43:43.314615+00:00"
LAST = "2026-12-11T19:56:40.028960+00:00"
STOCK = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
BOND = ("AE38", "BONOS", "BYMA", "ARS", "A-24HS")
FUND = ("MERV", "ETFS", "BYMA", "ARS", "INMEDIATA")


def add(db, key, *, seen=ORIGIN, ledger=CHECKED, status="AVAILABLE", source="PPI_FIELD"):
    db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (*key, source, "", seen, status, "READY_PAPER_SPOT", '{"_discovery_source":"PPI_PRIMARY"}'))
    if ledger:
        db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                   (*key, 0, "PAUSED_EXPLICIT", "PPI_FRESHNESS_STALE", ledger))


def receipt(db, key, at=LAST, *, rejected=None):
    db.execute("INSERT INTO iol_catalog_receipts VALUES(?,?,?,?,?,?,?,?,?,?)",
               (*key, at, at, "a" * 64, "b" * 64, rejected))


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    file = tmp_path / "paper.db"
    with sqlite3.connect(file) as db:
        db.executescript("""
            CREATE TABLE financial_instrument_catalog(ticker,instrument_type,market,currency,settlement,
                settlement_source,description,last_seen_at,status,capability,metadata_json,
                PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
            CREATE TABLE candidate_identity_v2(ticker,instrument_type,market,currency,settlement,
                can_simulate,status,detail,checked_at);
            CREATE TABLE iol_catalog_receipts(ticker,instrument_type,market,currency,settlement,
                asset_received_at,settlement_received_at,asset_sha256,settlement_sha256,rejected_at);
            CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, symbol,asset_class,market,currency,settlement,
                observed_at,book_at,trade_at,metadata_source,source,bid,ask,last);
            CREATE TABLE contract_evidence_v2_current(family,ticker,market,currency,settlement,
                source_class,snapshot_id,evidence_hash,observed_at);
            CREATE TABLE contract_evidence_v2_snapshots(snapshot_id,family,ticker,market,currency,settlement,
                source_class,observed_at,evidence_hash,evidence_json,effective_at);
        """)
        add(db, STOCK)
        add(db, BOND)
        add(db, FUND, ledger=None, seen="2026-12-03T13:46:37.587051+00:00", status="OBSERVED_SHADOW")
        add(db, ("GGAL", "ACCIONES", "BYMA", "ARS", "INMEDIATA"))
        add(db, ("YMCIO", "OBLIGACIONES", "BYMA", "ARS", "A-24HS"))
        add(db, ("YMCIO", "ON", "BYMA", "ARS", "A-24HS"), status="STALE")
        add(db, ("GGALX", "OPCIONES", "BYMA", "ARS", "INMEDIATA"))
        add(db, ("TEST", "FCI", "BYMA", "ARS", "INMEDIATA"))
        add(db, ("DLR", "FUTUROS", "A3", "ARS", "INMEDIATA"))
        add(db, ("CAUCION", "CAUCIONES", "BYMA", "ARS", "INMEDIATA"))
        receipt(db, BOND)
        db.execute("INSERT INTO market_snapshots VALUES(1,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*STOCK, LAST, LAST, LAST, "IOL_REST", "PRODUCTION_PAPER", 99, 101, 100))
    return file


def _render(p, desk, tab):
    view = {"instrumentos": views_instruments, "trading": views_trading, "universo": views_universe}[desk]
    return BeautifulSoup(view.render(p, BY_KEY[desk], tab), "html.parser").get_text(" ", strip=True)


def _collector(path, *, day=LAST, term="T1"):
    receipt = dict(provider="IOL_REST", consumer="collector", method="get_asset_info",
                   arguments={"symbol": "GGAL", "market": "BCBA"}, session_generation="a" * 64, received_at=day,
                   payload=dict(symbol="GGAL", market="BCBA", currency="ARS", type="ACCIONES", term=term))
    receipt["receipt_sha256"] = _sha(receipt)
    _bucket(path.parent, "GGAL").write_text(json.dumps({"schema": SCHEMA, "receipts": {"GGAL": receipt}}))


def test_full_key_coexistence_and_unmodified_original_clocks(path):
    _collector(path)
    before = path.read_bytes()
    with Store(path, now=NOW) as store:
        rows = Projection(store, {"q": "GGAL", "family": "ACCIONES"}).catalog().rows
        regular, immediate = sorted(rows, key=lambda row: row["settlement"])
        assert regular["identity_check"] == "Ficha corroborada por IOL"
        assert regular["last_seen_at"] == ORIGIN and regular["readiness_as_of"] == CHECKED
        assert regular["freshness"] == "STALE" and regular["iol_catalog_freshness"] == "FRESH"
        assert regular["entry_authority"] == "NO_VERIFICADO"
        assert immediate["identity_check"] == "Confirmación IOL sin verificar"
        assert immediate["review_reason"] == "IOL_CATALOG_TERM_UNVERIFIED"
        assert "iol_asset_received_at" not in immediate
        html = _render(Projection(store, {"identity": json.dumps(STOCK)}), "instrumentos", "ficha")
        assert "Colector IOL" in html and "26/11/2026" in html and "11/12/2026" in html
        assert "14 días" in html and "PPI_FRESHNESS_STALE" in html
    assert path.read_bytes() == before


def test_rejection_proof_age_and_sha_are_not_check_times(path):
    _collector(path)
    with sqlite3.connect(path) as db:
        receipt(db, STOCK, rejected=NOW.isoformat())
        db.execute("UPDATE iol_catalog_receipts SET asset_sha256='wrong' WHERE ticker='AE38'")
    with Store(path, now=NOW) as store:
        row, = Projection(store, {"identity": json.dumps(STOCK)}).catalog().rows
        assert row["iol_catalog_freshness"] == "BLOCKED"
        assert "conflicto" in row["identity_check"]
        bond, = Projection(store, {"identity": json.dumps(BOND)}).catalog().rows
        assert bond["iol_catalog_freshness"] == "NO_VERIFICADO"
        checks = datasets.family_catalog_counts(Projection(store))
        assert "Sin confirmaciones exactas" in checks["ACCIONES"]["identity_controls"]
        assert "Sin confirmaciones exactas" in checks["BONOS"]["identity_controls"]


def test_native_age_boundary_is_strict_and_not_refreshed_by_settlement(path):
    day = datetime.fromisoformat(LAST)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE iol_catalog_receipts SET settlement_received_at=?", (NOW.isoformat(),))
    at = day + timedelta(days=14)
    for dt, expected in ((at, "FRESH"), (at + timedelta(microseconds=1), "STALE")):
        with Store(path, now=dt) as store:
            row, = Projection(store, {"identity": json.dumps(BOND)}).catalog().rows
            assert row["iol_catalog_freshness"] == expected
            assert row["iol_asset_received_at"] == LAST
            message = datasets.family_catalog_counts(Projection(store))["BONOS"]["identity_controls"]
            assert ("vigentes 1 de 1" if expected == "FRESH" else "vigentes 0 de 1") in message


def test_only_complementary_usd_may_coexist_with_attested_mep(path):
    key = ("AL30D", "BONOS", "BYMA", "USD_MEP", "A-24HS")
    with sqlite3.connect(path) as db:
        add(db, key)
        add(db, (*key[:3], "USD", key[-1]), source="IOL_COMPLEMENTARY")
        receipt(db, key)
    with Store(path, now=NOW) as store:
        row, = Projection(store, {"identity": json.dumps(key)}).catalog().rows
        assert row["identity_check"] == "Ficha corroborada por IOL"
    with sqlite3.connect(path) as db:
        add(db, (*key[:3], "USD_CCL", key[-1]), status="STALE")
    with Store(path, now=NOW) as store:
        row, = Projection(store, {"identity": json.dumps(key)}).catalog().rows
        assert "iol_asset_received_at" not in row
        assert "vigentes 1 de 1" in datasets.family_catalog_counts(Projection(store))["BONOS"]["identity_controls"]


@pytest.fixture
def release_assessment(monkeypatch):
    # The Docker image always provides both coordinates. Bind the same pair
    # in a source checkout and make the receipt independently verifiable.
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    stamp = NOW.isoformat()
    return dict(schema=SUMMARY_SCHEMA, assessment_at=stamp, entry_authority=False,
                source_sha="a" * 40, source_tree="b" * 40,
                families={"BONOS": dict(checked=1, corroborated=1, contract_verified=0,
                                        source_as_of=LAST, assessment_at=stamp, reason="STATIC_CONTRACT_UNVERIFIED")})


@pytest.mark.parametrize("coordinate", ["source_sha", "source_tree"])
@pytest.mark.parametrize("replacement", [None, "c" * 40])
def test_other_release_cannot_advance_review_clock(path, release_assessment, coordinate, replacement):
    doc = release_assessment
    if replacement is None:
        del doc[coordinate]
    else:
        doc[coordinate] = replacement
    # Recompute a valid hash. Only the binding to this build must reject it.
    (path.parent / SUMMARY).write_text(json.dumps({**doc, "sha256": _sha(doc)}))
    with Store(path, now=NOW) as store:
        shown = datasets.family_catalog_counts(Projection(store))["BONOS"]["catalog_check"]
        assert "Escáner IOL" in shown and "11/12" in shown and "12/12" not in shown


def test_distinct_inventory_ledger_scanner_and_aggregate_clocks(path, release_assessment):
    doc = release_assessment
    doc["sha256"] = _sha(doc)
    (path.parent / SUMMARY).write_text(json.dumps(doc))
    with Store(path, now=NOW) as store:
        p = Projection(store)
        inventory = datasets.family_catalog_counts(p)
        assert inventory["ETFS"]["catalog_variants"] == 1 and inventory["ETFS"]["ledger_rows"] == 0
        assert inventory["OBLIGACIONES"]["inventory_labels"] == "OBLIGACIONES 1 · ON 1"
        assert "12/12" in inventory["BONOS"]["catalog_check"]
        for desk, tab in (("universo", "resumen"), ("universo", "familias"), ("trading", "resumen")):
            html = _render(p, desk, tab)
            assert "Último chequeo de aptitud" not in html
            assert "Evaluación original de candidatos" in html and "26/11/2026" in html
            assert "Escáner IOL" in html and "11/12" in html and "Revisión IOL · 12/12" in html
            assert "STATIC_CONTRACT_UNVERIFIED" in html and "OBLIGACIONES 1 · ON 1" in html
            assert "cuotaparte" in html and "Visor A3" in html and "colocación" in html


@pytest.mark.parametrize(("desk", "tab"), [
    ("trading", "equity-spot"), ("trading", "scalping"), ("trading", "tesoreria"),
    ("trading", "derivados"), ("trading", "renta-fija"), ("instrumentos", "buscador"),
    ("instrumentos", "ficha"), ("instrumentos", "contrato"), ("instrumentos", "evidencia"),
])
def test_catalog_views_and_details_do_not_conflate_origin_with_iol(path, desk, tab):
    with Store(path, now=NOW) as store:
        html = _render(Projection(store), desk, tab)
        assert "Ficha de catálogo vencida" not in html
        assert "Antigüedad del inventario de origen" in html and "26/11/2026" in html
        if tab in ("renta-fija", "buscador", "ficha", "contrato", "evidencia"):
            assert "Ficha corroborada por IOL" in html
            assert "Recepción de la ficha IOL" in html and "11/12/2026" in html


def test_closed_market_is_a_historical_quote_even_if_identity_is_current(path):
    _collector(path)
    with Store(path, now=NOW) as store:
        p = Projection(store, {"identity": json.dumps(STOCK)})
        assert "Ficha corroborada por IOL" in _render(p, "instrumentos", "ficha")
        market = _render(p, "instrumentos", "mercado")
        assert "Referencia fuera de rueda PAPER" in market and "STALE" not in market
        assert "referencia fuera de rueda PAPER" in _render(p, "trading", "equity-spot")


def test_contract_document_has_independent_effective_clock_not_catalog_ttl(path):
    body = '{"state":"AVAILABLE"}'
    digest = sha256(body.encode()).hexdigest()
    key = (BOND[1], BOND[0], *BOND[2:], "PPI")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO contract_evidence_v2_current VALUES(?,?,?,?,?,?,?,?,?)", (*key, 1, digest, LAST))
        db.execute("INSERT INTO contract_evidence_v2_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (1, *key, ORIGIN, digest, body, ORIGIN))
    with Store(path, now=NOW) as store:
        p = Projection(store, {"identity": json.dumps(BOND)})
        for tab in ("contrato", "evidencia"):
            html = _render(p, "instrumentos", tab)
            assert "26/11/2026" in html and "11/12/2026" in html
            assert "STALE" not in html and "Fecha de efecto" in html
    with sqlite3.connect(path) as db:
        db.execute("UPDATE contract_evidence_v2_snapshots SET effective_at='2027-01-10T12:00:00Z'")
    with Store(path, now=NOW) as store:
        row, = datasets.contracts(Projection(store, {"identity": json.dumps(BOND)})).rows
        assert row["state"] == "NO_VERIFICADO" and row["contract"] is None
        assert row["reason"] == "CONTRACT_EVIDENCE_CLOCK_INVALID"


def test_exact_contract_and_evidence_have_different_purpose_and_preserve_identity(path):
    from urllib.parse import parse_qs, urlsplit

    payload = {"state": "AVAILABLE", "nominal_unit": "VN 100", "maturity": "2029-03-15"}
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = sha256(body.encode()).hexdigest()
    key = (BOND[1], BOND[0], *BOND[2:], "PPI")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO contract_evidence_v2_current VALUES(?,?,?,?,?,?,?,?,?)", (*key, 1, digest, LAST))
        db.execute("INSERT INTO contract_evidence_v2_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (1, *key, ORIGIN, digest, body, ORIGIN))
    identity = json.dumps(BOND)
    with Store(path, now=NOW) as store:
        p = Projection(store, {"identity": identity})
        contract = BeautifulSoup(views_instruments.render(p, BY_KEY["instrumentos"], "contrato"), "html.parser")
        evidence = BeautifulSoup(views_instruments.render(p, BY_KEY["instrumentos"], "evidencia"), "html.parser")
    assert "Condiciones del contrato por fuente" in contract.text
    assert "Convención nominal" in contract.text and "VN 100" in contract.text
    assert "Datos del recibo contractual" in contract.text and "Hash de evidencia" not in contract.text
    assert "Evidencia por fuente y versión" in evidence.text and digest in evidence.text
    assert "Autoridad de entrada" in evidence.text and "no acredita" in evidence.text.lower()
    assert "Convención nominal" not in evidence.text and "VN 100" not in evidence.text
    assert "Fecha de efecto" in contract.text and "Fecha de efecto" in evidence.text
    for view, target in ((contract, "evidencia"), (evidence, "contrato")):
        link = view.select_one(f"a[href^='/instrumentos/{target}?identity=']")
        assert link and json.loads(parse_qs(urlsplit(link["href"]).query)["identity"][0]) == list(BOND)
    # A digest-invalid receipt cannot reveal any of the unverified conditions
    # in either projection. Evidence retains the reason for rejection.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE contract_evidence_v2_snapshots SET evidence_json='{}'")
    with Store(path, now=NOW) as store:
        p = Projection(store, {"identity": identity})
        contract = _render(p, "instrumentos", "contrato")
        evidence = _render(p, "instrumentos", "evidencia")
    assert "VN 100" not in contract and "VN 100" not in evidence
    assert "difiere del hash publicado" in evidence


def test_catalog_reference_and_parent_classification_never_use_historical_report_roles(path, monkeypatch):
    import rc6_family_readiness as readiness
    from rc6_trader_dashboard import catalog_controls as controls

    def historical_role(*args, **kwargs):
        pytest.fail("The dashboard must not query historical report roles")

    monkeypatch.setattr(readiness, "family_role", historical_role)
    monkeypatch.setattr(controls, "family_role", historical_role, raising=False)
    assert [controls.reference_family(name) for name in ("INDICES", "ACCIONESUSA", "FCIEXTERIOR")] == [
        "INDICES", "ACCIONES_USA", "FCI_EXTERIOR"]
    assert controls.reference_family("LEBAC") is None
    assert controls.reference_family("ACCIONES") is None
    with sqlite3.connect(path) as db:
        for symbol, family in (("I", "INDICES"), ("U", "ACCIONESUSA"), ("F", "FCIEXTERIOR"),
                               ("L", "LEBAC"), ("N", "NOBAC")):
            add(db, (symbol, family, "BYMA", "ARS", "INMEDIATA"))
    with Store(path, now=NOW) as store:
        view = Projection(store)
        references = datasets.family_catalog_counts(view, reference_only=True)
        native = datasets.family_catalog_counts(view)
        assert set(references) == {"INDICES", "ACCIONES_USA", "FCI_EXTERIOR"}
        assert all(row["catalog_variants"] == 1 for row in references.values())
        assert native["LETRAS"]["catalog_variants"] == 2
        assert not set(references).intersection(native)
        assert "LEBAC 1" in native["LETRAS"]["inventory_labels"]
        assert "NOBAC 1" in native["LETRAS"]["inventory_labels"]
