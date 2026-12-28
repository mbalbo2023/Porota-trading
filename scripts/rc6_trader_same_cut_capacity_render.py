"""Bounded SQL/HTML observation of two capacity aggregates, not admission.

The exact /en-vivo/capacidad source-render path borrows the guarded SQLite
snapshot. Environment/file-derived limits, selection and admission evidence
remain unverified; no table or per-instrument detail sample is claimed here.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import sqlite3
import time

from bs_instrument_contracts import register_exact_time_sql, utc_microseconds
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import clock_text, fields
from rc6_trader_dashboard.projection import Store, TZ, utc_clock
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_same_cut_position_render import (
    TableParser, RenderMismatch, expected_value, normalize, require, sole)
from scripts.rc6_trader_sql_audit import Mismatch, SourceContradiction, Unverified, need

SCHEMA = "rc6.trader-capacity-same-cut-render.v1"
ROUTE, PANEL = "/en-vivo/capacidad", "paper-capacity"
GLOBAL, SECTOR = "current-position-capacity", "sector-position-capacity"
MAX_DOCUMENT, BUDGET_S = 2 * 1024**2, 5.0
GLOBAL_FIELDS = fields("as_of|Corte de consulta|datetime;spot|Spot abiertas|count;"
    "futures|Futuros activos|count;funds|FCI comprometidos o en tenencia/rescate|count;"
    "total|Posiciones registradas que ocupan cupo|count;cap|Tope técnico de emergencia configurado|count;"
    "remaining|Margen técnico respecto del inventario registrado|count")
GLOBAL_UNKNOWN = "El corte no acredita la ocupación global y el techo técnico del release. No se deduce un saldo."
GLOBAL_SCOPE = ("Fuente: paper_positions, paper_future_positions, paper_family_lifecycle y sus eventos FCI, "
    "configuración PAPER común del release. Todas las monedas y familias. "
    "No acredita capacidad financiera ni autorización de otra posición; la admisión transaccional revalida sus guardas.")
SECTOR_UNKNOWN = "Sin inspección acreditada de los bloqueos sectoriales de hoy."
SECTOR_PREFIX = "SECTOR_CONCENTRATION_LIMIT_"
SECTOR_SCOPE = ("Fuente: trade_gate_evaluations vinculada a paper_decisions. "
    "No son posiciones simultáneas ni una prueba de aplicación histórica de la configuración actual.")
UNKNOWN_STATES = ("cap_configuration_state", "sector_configuration_state", "admission_card_source_state",
    "selection_table_source_state", "recent_admission_receipt_state", "universal_sql_state",
    "browser_same_document_state", "runtime_binding_state")


def reject(c, sql, params=()):
    if c.execute(sql, params).fetchone() is not None:
        raise SourceContradiction("CAPACITY_LEDGER_CONTRADICTION")


def global_inventory(c, cut):
    """Independent count: all ledger currencies/families, never free slots."""
    instant = utc_microseconds(cut)
    reject(c, "SELECT 1 FROM paper_positions WHERE source IS NOT 'PRODUCTION_PAPER' AND status='OPEN' LIMIT 1")

    def count(table, active, domain, terminal):
        terminal_params = ",".join("?" for _ in terminal)
        reject(c, f"""SELECT 1 FROM {table} WHERE ({domain}) AND (
          status IS NULL OR status NOT IN (?, {terminal_params}) OR opened_at IS NULL
          OR rc6_instant_us(opened_at)>?
          OR (closed_at IS NOT NULL AND (rc6_instant_us(closed_at)>?
              OR rc6_instant_us(closed_at)<rc6_instant_us(opened_at)))
          OR (status=? AND closed_at IS NOT NULL)
          OR (status IN ({terminal_params}) AND closed_at IS NULL)
          ) LIMIT 1""", (active, *terminal, instant, instant, active, *terminal))
        return c.execute(f"SELECT COUNT(*) FROM {table} WHERE ({domain}) AND status=?", (active,)).fetchone()[0]

    # cd_spot_ledger.cancel_open_paper_position writes CANCELLED_ADMIN and
    # closed_at without a sale. Its terminal parent does not occupy an OPEN
    # slot. This is a capacity count, not evidence of cancellation authority
    # or economics; keep that status confined to the native spot domain.
    spot = count("paper_positions", "OPEN", "source='PRODUCTION_PAPER'", ("CLOSED", "CANCELLED_ADMIN"))
    futures = count("paper_future_positions", "ACTIVE", "1", ("CLOSED",))
    # Match unpaid event-derived occupancy to each specific parent, not merely
    # its aggregate, which could hide cancelling orphan/missing events.
    reject(c, """SELECT 1 FROM paper_family_lifecycle WHERE family='FCI' AND (
      lifecycle_id IS NULL OR state IS NULL OR updated_at IS NULL OR rc6_instant_us(updated_at)>?) LIMIT 1""",
      (instant,))
    reject(c, """SELECT 1 FROM paper_family_lifecycle_events e
      LEFT JOIN paper_family_lifecycle l ON l.lifecycle_id=e.lifecycle_id AND l.family='FCI'
      WHERE e.family='FCI' AND (l.lifecycle_id IS NULL OR e.to_state IS NULL
       OR e.occurred_at IS NULL OR rc6_instant_us(e.occurred_at)>?) LIMIT 1""", (instant,))
    reject(c, """SELECT 1 FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e
      ON e.lifecycle_id=l.lifecycle_id WHERE l.family='FCI' AND e.family IS NOT 'FCI' LIMIT 1""")
    reject(c, """SELECT 1 FROM paper_family_lifecycle WHERE family='FCI'
      GROUP BY lifecycle_id HAVING COUNT(*)<>1 LIMIT 1""")
    event_groups = """WITH event_groups AS (
      SELECT lifecycle_id,
      SUM(CASE WHEN from_state IS NULL AND to_state IN ('SUBSCRIBE_REQUESTED','SUBSCRIBE') THEN 1 ELSE 0 END) opening,
      SUM(CASE WHEN to_state='REDEEMED' THEN 1 ELSE 0 END) paid
      FROM paper_family_lifecycle_events WHERE family='FCI' GROUP BY lifecycle_id) """
    reject(c, event_groups + """SELECT 1 FROM paper_family_lifecycle l
      LEFT JOIN event_groups e ON e.lifecycle_id=l.lifecycle_id
      WHERE l.family='FCI' AND (e.lifecycle_id IS NULL OR e.opening<>1
        OR e.paid NOT IN (0,1) OR (l.state='REDEEMED')<>(e.paid=1)) LIMIT 1""")
    funds = c.execute(event_groups + "SELECT COUNT(*) FROM event_groups WHERE paid=0").fetchone()[0]
    parents = c.execute("SELECT COUNT(*) FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'").fetchone()[0]
    if funds != parents:
        raise SourceContradiction("CAPACITY_FCI_PARENT_EVENT_MISMATCH")
    return dict(spot=spot, futures=futures, funds=funds, total=spot+futures+funds)


def sector_inventory(c, cut):
    """The current ART session's matched PAPER BUY block counts, not occupancy."""
    if not c.execute("""SELECT 1 FROM sqlite_master WHERE type='index'
        AND tbl_name='trade_gate_evaluations' AND name='idx_gate_hold_session'""").fetchone():
        return None
    date = cut.astimezone(TZ).date()
    start = datetime.combine(date, datetime.min.time(), TZ)
    # Julian bounds use the existing bounded index; integer UTC microseconds
    # independently guard the rounding at both session edges.
    domain = """FROM trade_gate_evaluations g INDEXED BY idx_gate_hold_session
      JOIN paper_decisions d ON d.decision_key=g.decision_key
      WHERE g.final_result IN ('HOLD','BLOCKED') AND g.final_result='BLOCKED'
      AND julianday(g.evaluated_at) BETWEEN julianday(?) AND julianday(?)
      AND rc6_instant_us(g.evaluated_at) BETWEEN ? AND ?
      AND d.source='PRODUCTION_PAPER' AND d.action='BUY'
      AND substr(g.reason,1,length(?))=?"""
    args = (utc_clock(start), utc_clock(cut), utc_microseconds(start), utc_microseconds(cut),
            SECTOR_PREFIX, SECTOR_PREFIX)
    query = "SELECT g.reason, COUNT(*) " + domain + " GROUP BY g.reason"
    plan = c.execute("EXPLAIN QUERY PLAN " + query, args).fetchall()
    need(any("SEARCH " in row[3] and "idx_gate_hold_session" in row[3] for row in plan),
         "CAPACITY_SECTOR_INDEX_UNVERIFIED")
    # A native decision key has one source identity; an ambiguous join is not
    # proof of multiple rejected decisions. The matched-domain check also
    # rejects a duplicate decision with different source/action.
    reject(c, "SELECT 1 " + domain + """
      AND (SELECT COUNT(*) FROM paper_decisions x WHERE x.decision_key=g.decision_key)<>1 LIMIT 1""", args)
    reject(c, "SELECT 1 " + domain + " GROUP BY g.decision_key HAVING COUNT(*)<>1 LIMIT 1", args)
    groups = Counter()
    for code, n in c.execute(query, args):
        need(type(code) is str and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", code)
             and code.startswith(SECTOR_PREFIX) and type(n) is int and n > 0,
             "CAPACITY_SECTOR_CODE_UNVERIFIED")
        group = code[len(SECTOR_PREFIX):].removesuffix("_BINDING")
        need(bool(group), "CAPACITY_SECTOR_GROUP_UNVERIFIED")
        groups[group] += n
    return dict(sorted(groups.items()))


def exact_panel(document):
    parser = TableParser(PANEL, target_tag="section")
    parser.feed(document)
    parser.close()
    require(not parser.stack)
    if not parser.id_counts[PANEL]:
        require(not parser.id_counts[GLOBAL] and not parser.id_counts[SECTOR])
        return None, None
    require(len(parser.roots) == parser.id_counts[PANEL] == 1)
    root = parser.roots[0]
    require(parser.id_counts[GLOBAL] == parser.id_counts[SECTOR] == 1)
    return (sole(n for n in root.descendants() if n.attrs.get("id") == GLOBAL),
            sole(n for n in root.descendants() if n.attrs.get("id") == SECTOR))


def compare_global(panel, counts, cut):
    if panel is None:
        return None
    if panel.tag == "p":
        require("source-line" in panel.attrs.get("class", "").split()
                and normalize(panel.text()) == GLOBAL_UNKNOWN and not panel.elements())
        return None
    require(counts is not None and panel.tag == "section"
            and [n.tag for n in panel.elements()] == ["h4","dl","p"])
    require(normalize(sole(panel.elements("h4")).text()) ==
            "Ocupación global PAPER · inventario actual del ledger")
    dl = sole(panel.elements("dl"))
    require("facts" in dl.attrs.get("class", "").split())
    facts = dl.elements()
    require(len(facts) == len(GLOBAL_FIELDS) and all(f.tag == "div" for f in facts))
    for fact, spec in zip(facts, GLOBAL_FIELDS):
        require([n.tag for n in fact.elements()] == ["dt","dd"]
                and normalize(sole(fact.elements("dt")).text()) == spec.label)
    scope = sole(panel.elements("p"))
    require("source-line" in scope.attrs.get("class", "").split()
            and normalize(scope.text()).endswith(GLOBAL_SCOPE)
            and not list(panel.descendants("dialog")) and not list(panel.descendants("button")))
    # The last two fields are configuration-derived, not checked or counted.
    row = {"as_of": utc_clock(cut), **counts}
    for fact, spec in zip(facts[:5], GLOBAL_FIELDS[:5]):
        require(sole(fact.elements("dd")).signature() == expected_value(row, spec))
    return 5


def compare_sector(panel, groups, cut):
    if panel is None:
        return None
    require(panel.tag == "section" and [n.tag for n in panel.elements()] == ["h4","p","p"])
    require(normalize(sole(panel.elements("h4")).text()) ==
            "Concentración sectorial PAPER · independiente del tope global")
    # First paragraph is current env policy, not a SQL-verifiable history.
    history = panel.elements("p")[1]
    if normalize(history.text()) == SECTOR_UNKNOWN:
        require(not history.elements() and not history.attrs.get("class"))
        return None
    require(groups is not None and "source-line" in history.attrs.get("class", "").split()
            and not history.elements())
    detail = " · ".join(f"{name.replace('_',' ')}: {n}" for name, n in groups.items())
    expected = (f"Fecha ART {cut.astimezone(TZ).date().isoformat()} · hasta {clock_text(utc_clock(cut))} · "
        f"Decisiones BUY PAPER con último resultado registrado BLOCKED por límite de concentración: {sum(groups.values())}. "
        + (detail + ". " if detail else "") + SECTOR_SCOPE)
    require(normalize(history.text()) == normalize(expected))
    return len(groups)


def capture_capacity_render(database, *, now=None):
    """Sanitized aggregate observations; transient private HTML only on both parities."""
    result = {"schema": SCHEMA, "route": ROUTE, "variant": "default", "panel_id": PANEL,
              "state": "NO_VERIFICADO", "reason": None, "source_kind": "SQL_AGGREGATES_ONLY",
              "observed_at": None, "read_only": True, "query_only": False, "snapshot_transaction": False,
              "real_orders_sent": None, "provider_requests": 0, "source_scope_complete": False,
              "admission_authority": False, "detail_rows_applicable": False, "sampled_detail_rows": None,
              "global_inventory": None, "sector_blocks": None, "sector_group_count": None,
              "global_sql_render_matches": None, "sector_sql_render_group_matches": None,
              "cut_sha256": None, "source_revision_sha256": None, "document_sha256": None, "capture_sha256": None}
    for key in (*UNKNOWN_STATES, "global_source_state", "sector_source_state", "global_render_state", "sector_render_state"):
        result[key] = "NO_VERIFICADO"
    cut = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + BUDGET_S
    try:
        need(isinstance(cut, datetime) and cut.utcoffset() is not None, "CAPACITY_CUT_UNVERIFIED")
        result["observed_at"] = cut.astimezone(timezone.utc).isoformat()
        database = checked_path(database)
        identity = database.stat()
        with Store(database, now=cut) as store:
            need(not store.errors and store.connection is not None, "CAPACITY_CUT_UNVERIFIED")
            c = store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"] = True
                if not exact_paper_ledger_zero(c):
                    return dict(result, state="BLOQUEADO", reason="PAPER_LEDGER_ZERO_UNVERIFIED"), None
                need(guard.valid(), "CAPACITY_CUT_UNVERIFIED")
                result.update(real_orders_sent=0, snapshot_transaction=True)
                register_exact_time_sql(c)
                # Missing schema or a rejected clock/index does not imply zero
                # and need not erase an independent, still-pinned other source.
                # A measured contradiction is not caught and blocks both.
                try:
                    counts = global_inventory(c, cut)
                except (sqlite3.OperationalError, Unverified):
                    counts = None
                need(guard.valid(), "CAPACITY_CUT_UNVERIFIED")
                if counts is not None:
                    result.update(global_inventory=counts, global_source_state="OBSERVED")
                try:
                    groups = sector_inventory(c, cut)
                except (sqlite3.OperationalError, Unverified):
                    groups = None
                if groups is not None:
                    result.update(sector_blocks=sum(groups.values()), sector_group_count=len(groups),
                                  sector_source_state="OBSERVED")
                need(guard.valid(), "CAPACITY_CUT_UNVERIFIED")
                error_count = len(store.errors)
                document, _headers = routes.build_page(ROUTE, {}, database, _store=store)
                need(type(document) is str and len(document) <= MAX_DOCUMENT, "CAPACITY_DOCUMENT_UNVERIFIED")
                raw = document.encode("utf-8")
                need(len(raw) <= MAX_DOCUMENT and guard.valid() and len(store.errors) == error_count,
                     "CAPACITY_CUT_UNVERIFIED")
                gp, sp = exact_panel(document)
                gm, sm = compare_global(gp, counts, cut), compare_sector(sp, groups, cut)
                if gm is not None:
                    result.update(global_render_state="OBSERVED", global_sql_render_matches=gm)
                if sm is not None:
                    result.update(sector_render_state="OBSERVED", sector_sql_render_group_matches=sm)
                current = checked_path(database).stat()
                need(guard.valid() and (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino),
                     "CAPACITY_CUT_UNVERIFIED")
                if gm is None or sm is None:
                    return dict(result, reason="CAPACITY_RENDER_OR_SOURCE_INCOMPLETE"), None
                nonce = secrets.token_bytes(32)

                def digest(domain, value):
                    return hashlib.sha256(domain + b"\0" + nonce + b"\0" +
                        json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()

                completed = dict(result, state="OBSERVED",
                    cut_sha256=digest(b"capacity-cut", [cut.isoformat(), identity.st_dev, identity.st_ino]),
                    source_revision_sha256=digest(b"capacity-aggregate", [counts, groups]),
                    document_sha256=hashlib.sha256(raw).hexdigest())
                completed["capture_sha256"] = digest(b"capacity-capture", [ROUTE, PANEL,
                    completed["cut_sha256"], completed["source_revision_sha256"], completed["document_sha256"]])
                need(guard.valid(), "CAPACITY_CUT_UNVERIFIED")
                return completed, raw
    except (RenderMismatch, SourceContradiction, Mismatch):
        state, reason = "BLOQUEADO", "CAPACITY_SOURCE_OR_RENDER_MISMATCH"
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        state, reason = "NO_VERIFICADO", "CAPACITY_CUT_OR_SOURCE_UNAVAILABLE"
    # A lost cut or contradiction must not leave apparently observed partial
    # quantities/digests which a consumer might mistake for a valid snapshot.
    result.update(state=state, reason=reason, snapshot_transaction=False, real_orders_sent=None,
                  global_inventory=None, sector_blocks=None, sector_group_count=None,
                  global_sql_render_matches=None, sector_sql_render_group_matches=None)
    for key in ("global_source_state","sector_source_state","global_render_state","sector_render_state"):
        result[key] = "NO_VERIFICADO"
    return result, None
