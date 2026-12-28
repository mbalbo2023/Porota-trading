"""One exact installed-render precursor: SQL-checked position fields to HTML.

The normal dashboard renderer and the independently measured first-page SQL
check borrow one SQLite RO snapshot. This is *not* an authenticated live GET
or Playwright observation; never claim universal SQL, all detail fields, or
full financial-lot/exit/PnL coverage. A conditional ordinary-equity residual
quantity check does not certify the economics of each sale. The optional document is transient caller-only
bytes, never part of the sanitized evidence receipt or an artifact.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import localcontext
import hashlib
import json
import secrets
from html.parser import HTMLParser
import re
import sqlite3
import time

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import EVIDENCE, IDENTITY, number, value_html
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.view_common import POSITIONS, POSITION_DETAIL
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_sql_audit import (
    DECIMAL_BOUND, Mismatch, SourceContradiction, Unverified, audit_open_positions,
    clock, compare_amount, measured_decimal, rows as sql_rows, run_check)
from scripts import rc6_trader_same_cut_coverage as coverage

SCHEMA = "rc6.trader-position-same-cut-render.v1"
SCOPE = "BOUNDED_SQL_CHECKED_VISIBLE_FIELDS_RENDER_ONLY"
ROUTE, TABLE_ID = "/riesgo/posiciones", "main-table"
MAX_DOCUMENT = 2 * 1024**2
BUDGET_S = 5.0
ROW_KEYS = ("symbol", "opened_at", "quantity", "entry_price", "freshness")
IDENTITY_KEYS = ("family", "market", "currency", "settlement")
DETAIL_KEYS = ("entry_cost", "mark", "mark_as_of", "mark_recorded_at", "strategy")
RESIDUAL_FIELD = "remaining_quantity"
RESIDUAL_FAMILIES = frozenset(("ACCIONES", "CEDEARS", "ETFS"))
RESIDUAL_MAX_FILLS = 256
RESIDUAL_SCOPE = "SAMPLED_ORDINARY_EQUITY_SPOT_QUANTITY_ONLY"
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
    def __init__(self, table_id, *, target_tag="table"):
        super().__init__(convert_charrefs=True)
        self.table_id, self.target_tag, self.roots, self.stack, self.nodes = table_id, target_tag, [], [], 0
        self.id_counts = Counter()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("id") is not None:
            self.id_counts[attributes["id"]] += 1
        target = tag == self.target_tag and attributes.get("id") == self.table_id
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
    return sole(sole(sole(table.elements("tbody")).elements("tr")).elements("td")).signature()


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


def residual_facts(connection, page, cut):
    """Independently measure ordinary equity quantity, not the sale economics.

    The parent identity, original quantity/entry and opening clock have
    already passed audit_open_positions. Read bounded exact native fills
    and both directions of the sale-sidecar join; do not call the renderer's
    cd_spot_ledger.partition, derive a price/fee, or certify FI/other families.
    Missing proof (including missing opening fill or a too-large history)
    is not an inferred zero, and does not erase unrelated checked fields.
    """
    limit = RESIDUAL_MAX_FILLS + 1

    def contradiction(ok):
        if not ok:
            raise SourceContradiction("POSITION_RESIDUAL_SOURCE_CONTRADICTION")

    def one(row):
        if row["asset_class"] not in RESIDUAL_FAMILIES:
            return None
        key = row["paper_id"]
        fills = sql_rows(connection, """SELECT id,paper_id,source,side,filled_at,quantity,price,costs
            FROM paper_fills WHERE paper_id=? ORDER BY id LIMIT ?""", (key, limit))
        # Include orphan sidecars claiming this parent, AND sidecars attached
        # to this position's fill IDs but claiming a different parent.
        sidecars = sql_rows(connection, """SELECT fill_id,paper_id FROM paper_spot_sales
            WHERE paper_id=? ORDER BY fill_id LIMIT ?""", (key, limit))
        reverse = sql_rows(connection, """SELECT s.fill_id,s.paper_id FROM paper_fills f
            JOIN paper_spot_sales s ON s.fill_id=f.id
            WHERE f.paper_id=? ORDER BY s.fill_id LIMIT ?""", (key, limit))
        if any(len(group) >= limit for group in (fills, sidecars, reverse)):
            return None
        contradiction(all(type(f["id"]) is int and f["id"] > 0 and
                          f["paper_id"] == key and f["source"] == "PRODUCTION_PAPER"
                          and f["side"] in {"BUY_SIMULATED","SELL_SIMULATED"} for f in fills)
                      and len({f["id"] for f in fills}) == len(fills))
        sellers = [f for f in fills if f["side"] == "SELL_SIMULATED"]
        buyers = [f for f in fills if f["side"] == "BUY_SIMULATED"]
        expected_sales = {(f["id"], key) for f in sellers}
        for group in (sidecars, reverse):
            contradiction(all(type(r["fill_id"]) is int and r["fill_id"] > 0 for r in group)
                          and len(group) == len(expected_sales)
                          and {(r["fill_id"], r["paper_id"]) for r in group} == expected_sales)
        contradiction(len(buyers) <= 1)
        opened = clock(row["opened_at"])
        original = measured_decimal(row["quantity"])
        # These are measured quantities, not SQL REAL (which may round).
        with localcontext() as arithmetic:
            arithmetic.prec = 2 * DECIMAL_BOUND + 12
            sold_total = sold_at_cut = measured_decimal("0")
            missing = False
            for fill in sellers:
                when = clock(fill["filled_at"])
                if when is None:
                    missing = True
                else:
                    contradiction(when >= opened)
                try:
                    amount = measured_decimal(fill["quantity"])
                except Unverified:
                    missing = True
                    continue
                contradiction(amount > 0)
                sold_total += amount
                if when is not None and when <= cut:
                    sold_at_cut += amount
            # Current parent is OPEN, so even its whole recorded sale history
            # cannot exhaust the lot. A historical cut uses only its own fills.
            contradiction(sold_total < original)
            if not buyers:
                return None
            buyer = buyers[0]
            buy_clock = clock(buyer["filled_at"])
            if buy_clock is None:
                missing = True
            else:
                contradiction(buy_clock == opened)
            for fill_key, parent_key in (("quantity","quantity"),("price","entry_price"),("costs","entry_cost")):
                try:
                    contradiction(measured_decimal(buyer[fill_key]) == measured_decimal(row[parent_key]))
                except Unverified:
                    missing = True
            if missing:
                return None
            remaining = original - sold_at_cut
        projected = row.get(RESIDUAL_FIELD)
        if projected is None:
            # The actual projection may redact quantity on a different
            # (unmeasured) economics guard. No independent HTML match then.
            return remaining, False
        try:
            compare_amount(remaining, projected)
        except Mismatch:
            raise Mismatch("POSITION_RESIDUAL_PROJECTION_MISMATCH") from None
        return remaining, True

    facts = []
    for row in page.rows:
        try:
            facts.append(one(row))
        except (sqlite3.OperationalError, Unverified):
            facts.append(None)
    return facts


def _private_field(spec, signature):
    """Serialize source-derived display expectations, not observed DOM values."""
    text, attributes = signature
    return [spec.label, [text, [list(attribute) for attribute in attributes]]]


def compare_render(document, page, residual, *, private_rows=None):
    parser = TableParser(TABLE_ID + "-panel", target_tag="section")
    panel = parser.result(document)
    table = sole(t for t in panel.elements("table") if t.attrs.get("id") == TABLE_ID)
    require(parser.id_counts[TABLE_ID] == 1)
    require("terminal-table" in table.attrs.get("class", "").split())
    rows = sole(table.elements("tbody")).elements("tr")
    available = page.rows
    require(len(residual) == len(available))
    require(page.offset == 0 and type(page.total) is int and page.total >= 0
            and len(available) <= coverage.SAMPLE_LIMIT
            and len(available) == min(coverage.SAMPLE_LIMIT, page.total))
    # A second rendering of the independently checked page must not change
    # its visible denominator, pagination, columns, ordering, or dialogue shape.
    # This is structural/render parity, NOT an independent query of all fields.
    headers = sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require([normalize(h.text()) for h in headers] == [f.label for f in POSITIONS] + ["Detalle"])
    pager = sole(nav for nav in panel.elements("nav") if "pager" in nav.attrs.get("class", "").split())
    require(pager.attrs.get("aria-label") == "Paginación de " + TABLE_ID)
    range_text = f"1–{len(available)}" if available else "0"
    require(normalize(sole(pager.elements("span")).text()) == f"{range_text} de {number(page.total, 0)}")
    links = pager.elements("a")
    if page.total > len(available):
        link = sole(links)
        require(link.attrs.get("aria-controls") == TABLE_ID
                and link.attrs.get("href") == ROUTE + "?offset=10"
                and normalize(link.text()) == "Mostrar 10 más")
    else:
        require(not links)
    metrics = {"page_offset": page.offset, "page_limit": coverage.SAMPLE_LIMIT,
               "visible_rows": len(available), "full_row_field_count": len(POSITIONS),
               "full_detail_field_counts": [], "pager_parity": True,
               "row_projection_field_matches": 0, "dialog_projection_field_matches": 0,
               "residual_quantity_source_rows": sum(fact is not None for fact in residual),
               "residual_quantity_render_matches": 0,
               "residual_quantity_unverified_rows": len(available),
               "residual_quantity_state": "NO_VERIFICADO"}
    if not available:
        empty = sole(rows)
        require(empty.attrs.get("data-row") != "true" and len(empty.elements()) == 1
                and "empty" in sole(empty.elements("td")).attrs.get("class", "").split()
                and not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
        return {**metrics, "row_identity_matches": 0, "dialog_identity_matches": 0,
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
        residual_checked = residual[index] is not None and residual[index][1]
        if residual_checked:
            detail_specs += selected_fields(fields, (RESIDUAL_FIELD,))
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
        all_details = tuple(dict.fromkeys((
            *(f for f in IDENTITY if f.key not in {column.key for column in POSITIONS}),
            *POSITIONS, *fields, *EVIDENCE)))
        require([cell.attrs.get("data-label") for cell in cells]
                == [f.label for f in POSITIONS] + ["Detalle"])
        require([normalize(sole(f.elements("dt")).text()) for f in facts]
                == [spec.label for spec in all_details])
        # All actual visible values/fields must match the checked projection;
        # only the original SQL-validated subset below counts as independent SQL.
        row_expectations, detail_expectations = [], []
        for cell, spec in zip(cells[:-1], POSITIONS):
            expected = expected_value(row, spec)
            require(cell.signature() == expected)
            if private_rows is not None and spec in row_specs:
                row_expectations.append(_private_field(spec, expected))
        for fact, spec in zip(facts, all_details):
            require(sole(fact.elements("dd")).signature() == expected_value(row, spec))
        metrics["row_projection_field_matches"] += len(POSITIONS)
        metrics["dialog_projection_field_matches"] += len(all_details)
        metrics["full_detail_field_counts"].append(len(all_details))
        for spec in detail_specs:
            fact = sole(f for f in facts if normalize(sole(f.elements("dt")).text()) == spec.label)
            expected = expected_value(row, spec)
            require(sole(fact.elements("dd")).signature() == expected)
            detail_matches += 1
            if private_rows is not None:
                detail_expectations.append(_private_field(spec, expected))
        if private_rows is not None:
            require(len(row_expectations) == len(row_specs)
                    and len(detail_expectations) == len(detail_specs)
                    and len({field[0] for field in row_expectations}) == len(row_specs)
                    and len({field[0] for field in detail_expectations}) == len(detail_specs))
            private_rows.append({"row_id": row_id, "row_fields": row_expectations,
                                 "detail_fields": detail_expectations})
        if residual_checked:
            metrics["residual_quantity_render_matches"] += 1
    metrics["residual_quantity_unverified_rows"] = len(rows) - metrics["residual_quantity_render_matches"]
    if metrics["residual_quantity_render_matches"]:
        metrics["residual_quantity_state"] = "OBSERVED"
    return {**metrics, "row_identity_matches": len(rows), "dialog_identity_matches": len(rows),
            "row_field_matches": len(rows) * len(row_specs), "dialog_field_matches": detail_matches}


def _release_sha(value):
    return (type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value) is not None
            and value != "0" * 40)


def _partial_source_records(page, observed, residual, raw, cut, identity, release_sha, release_tree):
    """Construct only incomplete source evidence from an actually checked snapshot.

    Revision is an ephemeral, nonce-blinded fingerprint of the named SQL-checked
    subset and count, not a database-wide stable digest or published identity.
    The expected release is caller-supplied metadata, NOT a verified host binding.
    """
    nonce = secrets.token_bytes(32)

    def fingerprint(domain, value):
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str,
                             allow_nan=False).encode("utf-8")
        return hashlib.sha256(domain + b"\0" + nonce + b"\0" + encoded).hexdigest()

    source_keys = ("paper_id", *ROW_KEYS, *IDENTITY_KEYS, *DETAIL_KEYS, "source")
    residual_matches = [bool(fact is not None and fact[1]) for fact in residual]
    revision = fingerprint(b"bounded-source", [page.total, [
        {key: row.get(key) for key in source_keys} for row in page.rows], [
        fact[0] if matched else None for fact, matched in zip(residual, residual_matches)]])
    cut_digest = fingerprint(b"ro-snapshot", [cut.isoformat(), identity.st_dev, identity.st_ino])
    document = hashlib.sha256(raw).hexdigest()
    capture_digest = fingerprint(b"position-render", [release_sha, release_tree, ROUTE,
                                 TABLE_ID, cut_digest, revision, document])
    capture = {"release_sha": release_sha, "release_tree": release_tree,
               "capture_sha256": capture_digest, "cut_sha256": cut_digest,
               "document_sha256": document}
    detail_count = len((*ROW_KEYS, *IDENTITY_KEYS, *DETAIL_KEYS, "source"))
    require(observed["row_field_matches"] == len(page.rows) * len(ROW_KEYS)
            and observed["dialog_field_matches"] == len(page.rows) * detail_count + sum(residual_matches)
            and observed["residual_quantity_render_matches"] == sum(residual_matches))
    return [{"route": ROUTE, "variant": "default", "viewport": viewport,
             "capture": dict(capture), "complete": False, "truncated": False,
             "tables": [{"table_id": TABLE_ID, "source_kind": "SQL",
                         "source_revision_sha256": revision,
                         "complete": False, "truncated": False,
                         "independent_read_only": True, "total_rows": page.total,
                         "rows": [{"ordinal": i, "row_fields": len(ROW_KEYS),
                                   "detail_fields": detail_count + int(matched)}
                                  for i, matched in enumerate(residual_matches)]}]}
            for viewport in sorted(coverage.VIEWPORTS)]


def capture_position_render(database, *, now=None, expected_release_sha=None,
                            expected_release_tree=None, private_fields_sink=None):
    """Return sanitized receipt plus exact transient HTML bytes only on success.

    Caller must not log/export the HTML; future installed Playwright may bind
    its exact bytes to `document_sha256`. This function neither executes a
    browser nor establishes host/runtime identity, and never returns raw SQL.
    Both optional release values must be supplied together. They bind the
    partial source-only envelope to caller metadata, never authenticate it.
    Even with accurate HTML, the full row/detail SQL contract is incomplete;
    the new validator MUST refuse these records, no browser evidence supplied.

    The explicit private sink is for trusted, transient in-memory use only. It
    receives just the independently SQL-checked display expectations after all
    snapshot/render checks and transaction cleanup succeed; no private values
    enter the public receipt. Both release coordinates are required for this
    opt-in; they do not authenticate the host. Unmeasured fields are omitted.
    """
    result = {"schema": SCHEMA, "scope": SCOPE, "route": ROUTE, "table_id": TABLE_ID,
              "state": "NO_VERIFICADO", "reason": None, "total_rows": None, "sampled_rows": None,
              "row_identity_matches": None, "dialog_identity_matches": None,
              "row_field_matches": None, "dialog_field_matches": None, "document_sha256": None,
              "row_field_keys": list(ROW_KEYS),
              "dialog_field_keys": list((*ROW_KEYS, *IDENTITY_KEYS, *DETAIL_KEYS, "source")),
              "conditional_dialog_field_keys": [RESIDUAL_FIELD],
              "residual_quantity_scope": RESIDUAL_SCOPE, "residual_quantity_state": "NO_VERIFICADO",
              "residual_quantity_source_rows": None, "residual_quantity_render_matches": None,
              "residual_quantity_unverified_rows": None,
              "source_check_state": "NO_VERIFICADO", "observed_at": None,
              "query_only": False, "snapshot_transaction": False, "read_only": True, "real_orders_sent": None,
              "universal_sql_state": "NO_VERIFICADO", "browser_same_document_state": "NO_VERIFICADO",
              "financial_lots_exit_pnl_state": "NO_VERIFICADO", "runtime_binding_state": "NO_VERIFICADO",
              "coverage_contract_schema": coverage.SCHEMA, "coverage_source_evidence": None,
              "source_coverage_state": "NO_VERIFICADO", "source_scope_complete": False,
              "pager_parity": False, "page_offset": None, "page_limit": None, "visible_rows": None,
              "full_row_field_count": None, "full_detail_field_counts": None,
              "row_projection_field_matches": None, "dialog_projection_field_matches": None}
    cut = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + BUDGET_S
    try:
        if ((expected_release_sha is not None or expected_release_tree is not None
             or private_fields_sink is not None)
                and not (_release_sha(expected_release_sha) and _release_sha(expected_release_tree))):
            raise ValueError("RELEASE_METADATA_UNVERIFIED")
        if private_fields_sink is not None and not callable(private_fields_sink):
            raise ValueError("PRIVATE_SINK_UNVERIFIED")
        private_rows = [] if private_fields_sink is not None else None
        if not isinstance(cut, datetime) or cut.utcoffset() is None:
            raise ValueError("CUT_UNVERIFIED")
        result["observed_at"] = cut.astimezone(timezone.utc).isoformat()
        database = checked_path(database)
        identity = database.stat()
        with Store(database, now=cut) as store:
            c = store.connection
            if c is None or not c.in_transaction or store.errors:
                raise ValueError("SNAPSHOT_UNVERIFIED")
            # The shared Store guard owns the authorizer, sticky connection
            # binding, and encompassing deadline. Local producer callbacks
            # can no longer clear the audit-wide SQLite progress handler.
            with store.guard_snapshot(deadline) as guard:
                result["query_only"] = True
                if not exact_paper_ledger_zero(c):
                    return {**result, "state": "BLOQUEADO", "reason": "PAPER_LEDGER_ZERO_UNVERIFIED"}, None
                if not guard.valid():
                    raise ValueError("SNAPSHOT_UNVERIFIED")
                result["snapshot_transaction"], result["real_orders_sent"] = True, 0
                projection = CapturingProjection(store)
                measured = run_check(projection, audit_open_positions)
                if not guard.intact():
                    raise ValueError("SNAPSHOT_UNVERIFIED")
                result["source_check_state"] = measured["state"]
                if measured["state"] != "OBSERVED" or projection.checked_page is None:
                    return {**result, "state": measured["state"], "reason": "POSITION_SOURCE_CHECK_INCOMPLETE"}, None
                if not guard.valid():
                    raise ValueError("AUDIT_BUDGET_UNVERIFIED")
                page = projection.checked_page
                residual = residual_facts(c, page, cut)
                if not guard.valid():
                    raise ValueError("AUDIT_BUDGET_UNVERIFIED")
                errors_before_render = len(store.errors)
                document, _headers = routes.build_page(ROUTE, {}, database, _store=store)
                if type(document) is not str or len(document) > MAX_DOCUMENT:
                    raise ValueError("DOCUMENT_UNVERIFIED")
                raw = document.encode("utf-8")
                if (len(raw) > MAX_DOCUMENT or not guard.valid()
                        or len(store.errors) != errors_before_render):
                    raise ValueError("SNAPSHOT_UNVERIFIED")
                current_path = checked_path(database)
                current = current_path.stat()
                if current_path != database or (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                    raise ValueError("SNAPSHOT_UNVERIFIED")
                observed = compare_render(document, page, residual, private_rows=private_rows)
                if expected_release_sha is not None:
                    source_evidence = _partial_source_records(page, observed, residual, raw, cut, identity,
                                                               expected_release_sha, expected_release_tree)
                else:
                    source_evidence = None
                final_path = checked_path(database)
                final_identity = final_path.stat()
                if (not guard.valid() or final_path != database
                        or (final_identity.st_dev, final_identity.st_ino) != (identity.st_dev, identity.st_ino)):
                    raise ValueError("AUDIT_BUDGET_UNVERIFIED")
                if private_rows is not None:
                    require(len(private_rows) == measured["sampled_rows"]
                            and sum(len(row["row_fields"]) for row in private_rows) == observed["row_field_matches"]
                            and sum(len(row["detail_fields"]) for row in private_rows) == observed["dialog_field_matches"])
                proof = {**result, **observed, "coverage_source_evidence": source_evidence,
                         "state": "OBSERVED", "total_rows": measured["total_rows"],
                         "sampled_rows": measured["sampled_rows"], "document_sha256": hashlib.sha256(raw).hexdigest()}
        if private_rows is not None:
            private_fields_sink({TABLE_ID: private_rows})
        return proof, raw
    except RenderMismatch:
        return {**result, "state": "BLOQUEADO", "reason": "POSITION_RENDER_PARITY_MISMATCH"}, None
    except SourceContradiction:
        return {**result, "state": "BLOQUEADO", "reason": "POSITION_RESIDUAL_SOURCE_CONTRADICTION",
                "residual_quantity_state": "BLOQUEADO"}, None
    except Mismatch:
        return {**result, "state": "BLOQUEADO", "reason": "POSITION_RESIDUAL_PROJECTION_MISMATCH",
                "residual_quantity_state": "BLOQUEADO"}, None
    except (OSError, sqlite3.Error, ValueError, TypeError, ArithmeticError, KeyError, RecursionError):
        return {**result, "state": "NO_VERIFICADO", "reason": "POSITION_RENDER_SNAPSHOT_UNAVAILABLE",
                "snapshot_transaction": False, "real_orders_sent": None,
                "source_check_state": "NO_VERIFICADO"}, None
