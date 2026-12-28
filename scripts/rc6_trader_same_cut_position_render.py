"""One exact installed-render precursor: SQL-checked position fields to HTML.

The normal dashboard renderer and the independently measured first-page SQL
check borrow one SQLite RO snapshot. This is *not* an authenticated live GET
or Playwright observation; never claim universal SQL, all detail fields, or
financial-lot/exit/PnL coverage. The optional document is transient caller-only
bytes, never part of the sanitized evidence receipt or an artifact.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import re
import sqlite3
import time

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import EVIDENCE, IDENTITY, value_html
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.view_common import POSITIONS, POSITION_DETAIL
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_sql_audit import audit_open_positions, run_check

SCHEMA = "rc6.trader-position-same-cut-render.v1"
SCOPE = "BOUNDED_SQL_CHECKED_VISIBLE_FIELDS_RENDER_ONLY"
ROUTE, TABLE_ID = "/riesgo/posiciones", "main-table"
MAX_DOCUMENT = 2 * 1024**2
BUDGET_S = 5.0
ROW_KEYS = ("symbol", "opened_at", "quantity", "entry_price", "freshness")
IDENTITY_KEYS = ("family", "market", "currency", "settlement")
DETAIL_KEYS = ("entry_cost", "mark", "mark_as_of", "mark_recorded_at", "strategy")
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


class RenderMismatch(ValueError):
    pass


def require(condition):
    if not condition:
        raise RenderMismatch("POSITION_RENDER_PARITY_MISMATCH")


def normalize(text):
    # Same whitespace normalization as Playwright's existing audit_row_details.
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Node:
    tag: str
    attrs: dict
    children: list = field(default_factory=list)

    def elements(self, tag=None):
        return [child for child in self.children if isinstance(child, Node)
                and (tag is None or child.tag == tag)]

    def descendants(self, tag=None):
        for child in self.elements():
            if tag is None or child.tag == tag:
                yield child
            yield from child.descendants(tag)

    def text(self):
        return "".join(child.text() if isinstance(child, Node) else child for child in self.children)

    def signature(self):
        # Display formatting is deliberately shared, not independently
        # recalculated; preserve machine-readable clock/status/amount attrs.
        facts = tuple((n.tag, key, n.attrs[key]) for n in self.descendants()
                      for key in ("datetime", "value", "data-status") if key in n.attrs)
        return normalize(self.text()), facts


class TableParser(HTMLParser):
    """Parse only the exactly named table, fail closed on ambiguous markup."""
    def __init__(self, table_id):
        super().__init__(convert_charrefs=True)
        self.table_id, self.roots, self.stack, self.nodes = table_id, [], [], 0
        self.id_counts = Counter()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("id") is not None:
            self.id_counts[attributes["id"]] += 1
        target = tag == "table" and attributes.get("id") == self.table_id
        if not self.stack and not target:
            return
        require(len(attrs) == len(attributes) and len(self.stack) < 64)
        self.nodes += 1
        require(self.nodes <= 30000)
        node = Node(tag, attributes)
        if target:
            self.roots.append(node)
        if self.stack:
            self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.stack:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.stack:
            require(self.stack[-1].tag == tag)
            self.stack.pop()

    def handle_data(self, data):
        if self.stack:
            self.stack[-1].children.append(data)

    def result(self, document):
        self.feed(document)
        self.close()
        require(not self.stack and len(self.roots) == self.id_counts[self.table_id] == 1)
        return self.roots[0]


def sole(items):
    items = list(items)
    require(len(items) == 1)
    return items[0]


def expected_value(row, spec):
    # `value_html` is the actual display contract; the row values have already
    # passed independent named-column SQL comparisons, unlike a DOM-only test.
    table = TableParser("expected").result("<table id='expected'><tbody><tr><td>" +
                                           value_html(row, spec) + "</td></tr></tbody></table>")
    return sole(table.descendants("td")).signature()


def selected_fields(specs, keys):
    return tuple(sole(spec for spec in specs if spec.key == key) for key in keys)


class CapturingProjection(Projection):
    """Reuse audit_open_positions' independent SELECT, without copying it."""
    checked_page = None

    def positions(self, *args, **kwargs):
        require(self.checked_page is None)
        page = super().positions(*args, **kwargs)
        self.checked_page = page
        return page


def compare_render(document, page):
    parser = TableParser(TABLE_ID)
    table = parser.result(document)
    require("terminal-table" in table.attrs.get("class", "").split())
    rows = sole(table.elements("tbody")).elements("tr")
    available = page.rows
    require(len(available) <= 10 and len(available) == min(10, page.total))
    if not available:
        empty = sole(rows)
        require(empty.attrs.get("data-row") != "true" and len(empty.elements()) == 1
                and "empty" in sole(empty.elements("td")).attrs.get("class", "").split()
                and not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
        return {"row_identity_matches": 0, "dialog_identity_matches": 0,
                "row_field_matches": 0, "dialog_field_matches": 0}
    require(len(rows) == len(available))
    row_specs = selected_fields(POSITIONS, ROW_KEYS)
    identities = set()
    detail_matches = 0
    for index, (tr, raw) in enumerate(zip(rows, available)):
        require(tr.attrs.get("data-row") == "true")
        row = {**raw, "_dataset": page.source, "_read_reason": page.reason}
        fields = POSITION_DETAIL(row) if callable(POSITION_DETAIL) else POSITION_DETAIL
        detail_specs = (*row_specs, *selected_fields(IDENTITY, IDENTITY_KEYS),
                        *selected_fields(fields, DETAIL_KEYS), *selected_fields(EVIDENCE, ("source",)))
        row_id = TABLE_ID + "-" + hashlib.sha256(f"{row['paper_id']}:{page.offset + index}".encode()).hexdigest()[:12]
        dialog_id = row_id + "-dialog"
        require(tr.attrs.get("id") == row_id and row_id not in identities
                and parser.id_counts[row_id] == parser.id_counts[dialog_id] == 1)
        identities.add(row_id)
        cells = tr.elements("td")
        button = sole(b for b in tr.descendants("button") if "data-detail-dialog" in b.attrs)
        dialog = sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog") == button.attrs.get("aria-controls") == dialog_id
                and dialog.attrs.get("id") == dialog_id)
        body = sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class", "").split())
        facts = sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class", "").split()).elements("div")
        for spec in row_specs:
            cell = sole(cell for cell in cells if cell.attrs.get("data-label") == spec.label)
            require(cell.signature() == expected_value(row, spec))
        for spec in detail_specs:
            fact = sole(f for f in facts if normalize(sole(f.elements("dt")).text()) == spec.label)
            require(sole(fact.elements("dd")).signature() == expected_value(row, spec))
            detail_matches += 1
    return {"row_identity_matches": len(rows), "dialog_identity_matches": len(rows),
            "row_field_matches": len(rows) * len(row_specs), "dialog_field_matches": detail_matches}


def capture_position_render(database, *, now=None):
    """Return sanitized receipt plus exact transient HTML bytes only on success.

    Caller must not log/export the HTML; future installed Playwright may bind
    its exact bytes to `document_sha256`. This function neither executes a
    browser nor establishes host/runtime identity, and never returns raw SQL.
    """
    result = {"schema": SCHEMA, "scope": SCOPE, "route": ROUTE, "table_id": TABLE_ID,
              "state": "NO_VERIFICADO", "reason": None, "total_rows": None, "sampled_rows": None,
              "row_identity_matches": None, "dialog_identity_matches": None,
              "row_field_matches": None, "dialog_field_matches": None, "document_sha256": None,
              "row_field_keys": list(ROW_KEYS),
              "dialog_field_keys": list((*ROW_KEYS, *IDENTITY_KEYS, *DETAIL_KEYS, "source")),
              "source_check_state": "NO_VERIFICADO", "observed_at": None,
              "query_only": False, "snapshot_transaction": False, "read_only": True, "real_orders_sent": None,
              "universal_sql_state": "NO_VERIFICADO", "browser_same_document_state": "NO_VERIFICADO",
              "financial_lots_exit_pnl_state": "NO_VERIFICADO", "runtime_binding_state": "NO_VERIFICADO"}
    cut = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + BUDGET_S
    try:
        if not isinstance(cut, datetime) or cut.utcoffset() is None:
            raise ValueError("CUT_UNVERIFIED")
        result["observed_at"] = cut.astimezone(timezone.utc).isoformat()
        database = checked_path(database)
        identity = database.stat()
        with Store(database, now=cut) as store:
            c = store.connection
            if c is None or not c.in_transaction or store.errors:
                raise ValueError("SNAPSHOT_UNVERIFIED")
            result["query_only"] = c.execute("PRAGMA query_only").fetchone()[0] == 1
            if not result["query_only"]:
                raise ValueError("SNAPSHOT_UNVERIFIED")
            c.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            if not exact_paper_ledger_zero(c):
                return {**result, "state": "BLOQUEADO", "reason": "PAPER_LEDGER_ZERO_UNVERIFIED"}, None
            result["snapshot_transaction"], result["real_orders_sent"] = True, 0
            projection = CapturingProjection(store)
            measured = run_check(projection, audit_open_positions)
            result["source_check_state"] = measured["state"]
            if measured["state"] != "OBSERVED" or projection.checked_page is None:
                return {**result, "state": measured["state"], "reason": "POSITION_SOURCE_CHECK_INCOMPLETE"}, None
            page = projection.checked_page
            errors_before_render = len(store.errors)
            document, _headers = routes.build_page(ROUTE, {}, database, _store=store)
            if type(document) is not str or len(document) > MAX_DOCUMENT:
                raise ValueError("DOCUMENT_UNVERIFIED")
            raw = document.encode("utf-8")
            if (len(raw) > MAX_DOCUMENT or not c.in_transaction or time.monotonic() >= deadline
                    or c.execute("PRAGMA query_only").fetchone()[0] != 1
                    or len(store.errors) != errors_before_render):
                raise ValueError("SNAPSHOT_UNVERIFIED")
            current_path = checked_path(database)
            current = current_path.stat()
            if current_path != database or (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                raise ValueError("SNAPSHOT_UNVERIFIED")
            observed = compare_render(document, page)
            if time.monotonic() >= deadline:
                raise ValueError("AUDIT_BUDGET_UNVERIFIED")
            return {**result, **observed, "state": "OBSERVED", "total_rows": measured["total_rows"],
                    "sampled_rows": measured["sampled_rows"], "document_sha256": hashlib.sha256(raw).hexdigest()}, raw
    except RenderMismatch:
        return {**result, "state": "BLOQUEADO", "reason": "POSITION_RENDER_PARITY_MISMATCH"}, None
    except (OSError, sqlite3.Error, ValueError, TypeError, ArithmeticError, KeyError, RecursionError):
        return {**result, "state": "NO_VERIFICADO", "reason": "POSITION_RENDER_SNAPSHOT_UNAVAILABLE",
                "snapshot_transaction": False, "real_orders_sent": None,
                "source_check_state": "NO_VERIFICADO"}, None
